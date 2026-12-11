from __future__ import annotations

"""
Read, parse, and write Hermes durable memory files (MEMORY.md, USER.md).

Reads ignore one leading UTF-8 BOM, like Hermes. Writes use UTF-8 and retain
an existing leading BOM; files without one stay BOM-free. Interior U+FEFF
characters are user text and are not stripped. Counts exclude the BOM.

Write helpers are used exclusively by tools/apply_memory_op.py, which
handles the filelock, backup, run-limit tracking, and sidecar logging.
"""

import hashlib
import os
import stat
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from .paths import MEMORY_MD, USER_MD, MEMORY_MD_LIMIT, USER_MD_LIMIT


class TargetLockTimeout(TimeoutError):
    """The cooperating target lock was not available before the deadline."""


@contextmanager
def hermes_target_lock(path: Path, *, timeout: float = 5.0):
    """Lock Hermes's persistent per-target inode; never unlink or nest this lock."""
    # Fail closed where flock is unavailable rather than perform an unsafe write.
    import fcntl

    if not getattr(os, "O_NOFOLLOW", 0):
        raise RuntimeError("O_NOFOLLOW is required for target locks")
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(lock_path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(f"Target lock is not a regular file: {lock_path}")
        if info.st_uid != os.geteuid():
            raise OSError(f"Target lock owner does not match effective user: {lock_path}")
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TargetLockTimeout(f"Timed out acquiring target lock: {lock_path}")
                time.sleep(min(0.05, remaining))
        try:
            current = os.stat(lock_path, follow_symlinks=False)
            if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                raise OSError(f"Target lock inode changed: {lock_path}")
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


class MemoryFile(NamedTuple):
    target: str          # "memory" or "user"
    path: Path
    raw: str             # full file text
    target_hash: str     # SHA-256 of exact bytes read for this snapshot
    target_exists: bool  # distinguishes absent from an existing empty file
    entries: list[str]   # parsed Hermes entries
    char_count: int
    char_limit: int

    @property
    def free(self) -> int:
        return max(0, self.char_limit - self.char_count)

    @property
    def usage_pct(self) -> float:
        return round(100 * self.char_count / self.char_limit, 1)

    @property
    def near_capacity(self) -> bool:
        return self.usage_pct >= 80

    def summary_line(self) -> str:
        return (
            f"{self.target.upper()}.md  "
            f"{self.char_count}/{self.char_limit} chars "
            f"({self.usage_pct}%)  —  {len(self.entries)} entries"
        )


def _parse_entries(text: str) -> list[str]:
    """
    Extract durable-memory entries from a memory file.

    Hermes uses the exact delimiter newline-section-newline in both files.
    Undelimited text, including multiple bullet lines, is one entry.
    """
    return [chunk.strip() for chunk in text.split("\n§\n") if chunk.strip()]


def read(target: str) -> MemoryFile:
    """Read and parse a memory file. target is 'memory' or 'user'."""
    if target == "memory":
        path, limit = MEMORY_MD, MEMORY_MD_LIMIT
    elif target == "user":
        path, limit = USER_MD, USER_MD_LIMIT
    else:
        raise ValueError(f"Unknown target: {target!r}. Use 'memory' or 'user'.")

    exists = path.exists()
    data = path.read_bytes() if exists else b""
    raw = data.decode("utf-8-sig")
    return MemoryFile(
        target=target,
        path=path,
        raw=raw,
        target_hash=hashlib.sha256(data).hexdigest(),
        target_exists=exists,
        entries=_parse_entries(raw),
        char_count=len(raw),
        char_limit=limit,
    )


def read_both() -> dict[str, MemoryFile]:
    """Return {'memory': MemoryFile, 'user': MemoryFile}."""
    return {"memory": read("memory"), "user": read("user")}


def content_hash(path: Path) -> str:
    """SHA-256 of exact target bytes (missing files hash as empty bytes)."""
    return hashlib.sha256(path.read_bytes() if path.exists() else b"").hexdigest()


@dataclass
class MutationResult:
    ok: bool
    new_text: str = ""   # full file text after mutation
    char_delta: int = 0  # chars added (negative = removed)
    error: str = ""


def _write_atomic(path: Path, content: str) -> None:
    """Write *content* to *path* via a temp file + os.replace for atomicity."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".drm_tmp_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _resolve_line(lines: list[str], old_text: str, path: Path) -> tuple[int | None, str]:
    """Resolve a complete Hermes entry, rejecting partial or duplicate matches."""
    anchor = old_text.strip()
    if not anchor:
        return None, f"old_text is required for {path.name}"

    exact_matches = [
        i for i, line in enumerate(lines)
        if line.strip() == anchor
    ]
    if len(exact_matches) == 1:
        return exact_matches[0], ""
    if len(exact_matches) > 1:
        return None, f"old_text is ambiguous in {path.name}: {old_text!r}"

    partial_matches = [i for i, line in enumerate(lines) if anchor in line.strip()]
    if partial_matches:
        return None, (
            f"old_text must exactly match one entry in {path.name}; "
            f"partial anchor matched {len(partial_matches)} entry/entries: {old_text!r}"
        )
    return None, f"old_text not found in {path.name}: {old_text!r}"


def _find_line(lines: list[str], old_text: str) -> int:
    """Return the exact matching line index, or -1 if absent or ambiguous."""
    idx, _ = _resolve_line(lines, old_text, Path(""))
    return -1 if idx is None else idx


def _safe_result(raw: str, updated: str, expected: list[str]) -> MutationResult:
    # Preview lacks BOM metadata; refuse even with a BOM to avoid data loss.
    if updated.startswith("\ufeff"):
        return MutationResult(ok=False, error="leading U+FEFF would be ambiguous with a UTF-8 BOM")
    if _parse_entries(updated) != expected:
        return MutationResult(ok=False, error="delimiter boundary would change entries")
    return MutationResult(ok=True, new_text=updated, char_delta=len(updated) - len(raw))


def preview_add(raw: str, new_text: str) -> MutationResult:
    """Return the add result without writing it."""
    if "\r" in raw or "\r" in new_text:
        return MutationResult(ok=False, error="carriage returns require manual review")
    if not new_text.strip():
        return MutationResult(ok=False, error="new_text is required for add")
    if "\n§\n" in new_text:
        return MutationResult(ok=False, error="new_text must be a single entry")
    updated = raw + ("\n§\n" if raw else "") + new_text.strip()
    return _safe_result(raw, updated, _parse_entries(raw) + [new_text.strip()])


def preview_replace(raw: str, path: Path, old_text: str, new_text: str) -> MutationResult:
    """Return the replace result without writing it."""
    if "\r" in raw or "\r" in new_text:
        return MutationResult(ok=False, error="carriage returns require manual review")
    if not new_text.strip() or "\n§\n" in new_text:
        return MutationResult(ok=False, error="new_text must be a nonempty single entry")
    chunks = raw.split("\n§\n")
    idx, error = _resolve_line(chunks, old_text, path)
    if idx is None:
        return MutationResult(ok=False, error=error)
    chunk = chunks[idx]
    start = len(chunk) - len(chunk.lstrip())
    end = len(chunk.rstrip())
    chunks[idx] = chunk[:start] + new_text.strip() + chunk[end:]
    updated = "\n§\n".join(chunks)
    expected = _parse_entries(raw)
    entry_idx = sum(bool(c.strip()) for c in raw.split("\n§\n")[:idx])
    expected[entry_idx] = new_text.strip()
    return _safe_result(raw, updated, expected)


def preview_remove(raw: str, path: Path, old_text: str) -> MutationResult:
    """Return the remove result without writing it."""
    if "\r" in raw:
        return MutationResult(ok=False, error="carriage returns require manual review")
    chunks = raw.split("\n§\n")
    idx, error = _resolve_line(chunks, old_text, path)
    if idx is None:
        return MutationResult(ok=False, error=error)
    expected = _parse_entries(raw)
    entry_idx = sum(bool(c.strip()) for c in chunks[:idx])
    del expected[entry_idx]
    del chunks[idx]
    updated = "\n§\n".join(chunks)
    return _safe_result(raw, updated, expected)


def apply_add(path: Path, new_text: str) -> MutationResult:
    """Append *new_text* as a new Hermes entry."""
    data = path.read_bytes() if path.exists() else b""
    raw = data.decode("utf-8-sig")
    result = preview_add(raw, new_text)
    if result.ok:
        _write_atomic(path, ("\ufeff" if data.startswith(b"\xef\xbb\xbf") else "") + result.new_text)
    return result


def apply_replace(path: Path, old_text: str, new_text: str) -> MutationResult:
    """Replace the single entry exactly matching *old_text* with *new_text*."""
    data = path.read_bytes() if path.exists() else b""
    raw = data.decode("utf-8-sig")
    result = preview_replace(raw, path, old_text, new_text)
    if result.ok:
        _write_atomic(path, ("\ufeff" if data.startswith(b"\xef\xbb\xbf") else "") + result.new_text)
    return result


def apply_remove(path: Path, old_text: str) -> MutationResult:
    """Remove the single entry exactly matching *old_text*."""
    data = path.read_bytes() if path.exists() else b""
    raw = data.decode("utf-8-sig")
    result = preview_remove(raw, path, old_text)
    if result.ok:
        _write_atomic(path, ("\ufeff" if data.startswith(b"\xef\xbb\xbf") else "") + result.new_text)
    return result


def format_for_prompt(mf: MemoryFile) -> str:
    """Render a MemoryFile for inclusion in an orchestration prompt."""
    header = (
        f"### {mf.target.upper()}.md  "
        f"[{mf.char_count}/{mf.char_limit} chars, {mf.usage_pct}% used"
        + (", NEAR CAPACITY" if mf.near_capacity else "")
        + "]\n"
    )
    if not mf.raw.strip():
        return header + "(empty)\n"
    return header + mf.raw + "\n"
