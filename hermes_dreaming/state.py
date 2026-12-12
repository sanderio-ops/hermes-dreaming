from __future__ import annotations

import json
import logging
import os
import tempfile
import uuid
from contextlib import contextmanager
from functools import wraps
from datetime import datetime, timezone
from typing import Any, Callable, Iterator
from threading import local
from filelock import FileLock

from .paths import STATE_JSON, RUNS_DIR

logger = logging.getLogger(__name__)

_STATE_LOCK_TIMEOUT = 10
_ABANDONED_RUN_AGE_SECONDS = 6 * 60 * 60
_lock_context = local()


def _state_lock() -> FileLock:
    return FileLock(str(STATE_JSON) + ".lock", timeout=_STATE_LOCK_TIMEOUT)


@contextmanager
def locked_state() -> Iterator[None]:
    """Hold the single lock guarding every state.json read-modify-write.

    ``start_run`` / ``finish_run`` / ``record_session_pointer`` serialize on
    this lock. ``apply_memory_op._apply_live`` must acquire the *same* lock
    (not a private ``memory_mutations.lock``) so its counter updates cannot
    race a concurrent finalize and lose an update.
    """
    STATE_JSON.parent.mkdir(parents=True, exist_ok=True)
    path = str(STATE_JSON)
    if getattr(_lock_context, "path", None) == path:
        yield
        return
    with _state_lock():
        previous = getattr(_lock_context, "path", None)
        _lock_context.path = path
        try:
            yield
        finally:
            _lock_context.path = previous


def _serialized(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with locked_state():
            return fn(*args, **kwargs)
    return wrapped

RUN_SCHEMA_VERSION = 1

ERROR_TYPES = frozenset({
    "timeout",
    "internal_error",
    "tool_error",
    "input_too_large",
    "invalid_state",
    "user_canceled",
})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_datetime() -> datetime:
    return datetime.now(timezone.utc)


def _run_record_path(run_ts: str):
    return RUNS_DIR / f"{run_ts.replace(':', '-')}.json"


def _sections_sidecar_path(run_ts: str):
    return RUNS_DIR / f"{run_ts.replace(':', '-')}.sections.json"


def _start_guard_path():
    return STATE_JSON.with_name(STATE_JSON.name + ".start-uncertain")


def _check_start_guard() -> None:
    try:
        _start_guard_path().lstat()
    except FileNotFoundError:
        return
    raise RuntimeError("Dreaming start requires manual recovery: uncertainty marker exists")


def _atomic_json(path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, indent=2)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        dirfd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _write_run_record(run_ts: str, record: dict[str, Any]) -> None:
    _atomic_json(_run_record_path(run_ts), record)


def _recover_abandoned_run(state: dict[str, Any]) -> dict[str, Any]:
    """Fail and clear only a verified, old running run while holding state lock."""
    current = state.get("current_run")
    if current is None:
        return state
    if not isinstance(current, dict) or current.get("status") != "running":
        raise RuntimeError("Dreaming run is pending or invalid; manual recovery required")
    run_id = current.get("id")
    started_at = current.get("started_at")
    if (not isinstance(run_id, str) or not run_id or not isinstance(started_at, str)
            or not isinstance(current.get("owner_session_id"), str) or not current["owner_session_id"]):
        raise RuntimeError("Dreaming run ownership/timestamp is invalid; manual recovery required")
    try:
        started = datetime.fromisoformat(started_at)
        if started.tzinfo is None:
            raise ValueError("timestamp lacks timezone")
        age = (_now_datetime() - started.astimezone(timezone.utc)).total_seconds()
    except (ValueError, TypeError) as exc:
        raise RuntimeError("Dreaming run timestamp is invalid; manual recovery required") from exc
    if age < _ABANDONED_RUN_AGE_SECONDS:
        raise RuntimeError("an active Dreaming run already exists")

    path = _run_record_path(run_id)
    try:
        record = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("Dreaming run record is missing or corrupt; manual recovery required") from exc
    recovery_error = {
        "type": "interrupted", "message": "abandoned run exceeded the six-hour recovery threshold"
    }
    if (not isinstance(record, dict) or record.get("id") != run_id
            or record.get("owner_session_id") != current["owner_session_id"]):
        raise RuntimeError("Dreaming run record does not match active state; manual recovery required")
    if record.get("status") == "running":
        record.update(status="failed", ended_at=_now_iso(), error=recovery_error)
        _write_run_record(run_id, record)
    elif record.get("status") == "failed" and record.get("error") == recovery_error:
        # The record write succeeded previously; retry only the state update.
        pass
    else:
        raise RuntimeError("Dreaming run record does not match active state; manual recovery required")
    state.pop("current_run", None)
    state["last_run"] = started_at
    state["last_summary"] = {"success": False, "dry_run": bool(current.get("dry_run")),
                              "instructions": current.get("instructions", ""), "error": record["error"]}
    write(state)
    return state


def _read_sections_for_run(run_ts: str) -> dict[str, str]:
    path = _sections_sidecar_path(run_ts)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("dreaming: failed to read sections sidecar %s: %s", path, exc)
    return {}


def _consume_sections_for_run(run_ts: str) -> dict[str, str]:
    """Read and delete the sections sidecar for a run."""
    sections = _read_sections_for_run(run_ts)
    path = _sections_sidecar_path(run_ts)
    if path.exists():
        try:
            path.unlink()
        except OSError as exc:
            logger.warning("dreaming: failed to remove sections sidecar %s: %s", path, exc)
    return sections


def append_section(run_ts: str, section: str, markdown: str) -> None:
    """Append a phase section to the run's sidecar (overwrites same-name section)."""
    sections = _read_sections_for_run(run_ts)
    sections[section] = markdown
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    _sections_sidecar_path(run_ts).write_text(json.dumps(sections, indent=2))


def read() -> dict[str, Any]:
    try:
        data = json.loads(STATE_JSON.read_text())
        if not isinstance(data, dict):
            raise ValueError(f"invalid Dreaming state object in {STATE_JSON}")
        return data
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"malformed Dreaming state file {STATE_JSON}: {exc}") from exc
    except OSError:
        logger.exception("dreaming: failed to read state file %s", STATE_JSON)
        raise


def resolve_run_owner(session_id: str | None) -> tuple[dict[str, Any] | None, str | None]:
    """Validate the active run's ownership without mutating state.

    Returns ``(current_run, None)`` when an active run exists, carries an
    ``owner_session_id``, and ``session_id`` matches it. Otherwise returns
    ``(None, reason)``, failing closed for:
      - no active run,
      - an ownerless run (legacy state or a stale ``current_run`` left by a
        crashed cycle), or
      - a caller whose session id differs from (or is absent against) the
        recorded owner.

    Callers that write sidecars, finalize a run, or mutate durable memory must
    use this (or ``authorize_live_mutation``) instead of bootstrapping a fresh
    run — no tool may fabricate an ownerless ``current_run``.
    """
    try:
        _check_start_guard()
    except RuntimeError as exc:
        return None, str(exc)
    state = read()
    current = state.get("current_run")
    if not isinstance(current, dict) or not current.get("started_at"):
        return None, "no active Dreaming run"
    if current.get("status") != "running":
        return None, "Dreaming run is not running; manual recovery may be required"
    owner = current.get("owner_session_id")
    if not owner:
        return None, "run has no owning session"
    if not session_id or session_id != owner:
        return None, "session is not authorized for this run"
    return current, None


def write(data: dict[str, Any]) -> None:
    _atomic_json(STATE_JSON, data)


@_serialized
def record_session_pointer(session_id: str) -> None:
    """Append a lightweight session pointer from on_session_finalize hook."""
    state = read()
    pointers: list[str] = state.get("recent_session_ids", [])
    if session_id not in pointers:
        pointers.append(session_id)
    state["recent_session_ids"] = pointers[-50:]
    write(state)


@_serialized
def start_run(
    dry_run: bool = False,
    instructions: str = "",
    owner_session_id: str | None = None,
    open_diary: Callable[[], None] | None = None,
) -> str:
    """Record run start and return an opaque run ID.

    ``owner_session_id`` binds the run to the Hermes session that started it,
    so a tool dispatched from any other session cannot ride the run's live
    (mutating) permissions.
    """
    _check_start_guard()
    ts = _now_iso()
    run_id = str(uuid.uuid4())
    current = {
        "id": run_id,
        "status": "running",
        "dry_run": dry_run,
        "instructions": instructions,
        "created_at": ts,
        "owner_session_id": owner_session_id,
    }
    state = read()
    if state.get("current_run") is not None:
        state = _recover_abandoned_run(state)
    # Persist a conservative guard before any state can become running.
    _atomic_json(_start_guard_path(), {"run_id": run_id, "created_at": ts})
    state["current_run"] = {**current, "status": "pending", "started_at": ts}
    write(state)

    initial = {
        "schema_version": RUN_SCHEMA_VERSION,
        **current,
        "ended_at": None,
        "error": None,
        "summary": {},
        "sections": {},
    }
    _write_run_record(run_id, initial)
    if open_diary is not None:
        open_diary()
    state["current_run"]["status"] = "running"
    write(state)
    # A crash may resurrect the un-fsynced unlink, safely blocking recovery.
    _start_guard_path().unlink()
    return run_id


@_serialized
def finish_run(
    run_ts: str,
    summary: dict[str, Any],
    error: dict[str, Any] | None = None,
) -> None:
    """Persist run record and update state after a completed run."""
    _check_start_guard()
    state = read()
    current = state.get("current_run") or {}
    if current.get("status") != "running":
        raise ValueError("non-running Dreaming run requires manual recovery")
    if (current.get("id") or current.get("started_at")) != run_ts:
        raise ValueError("run mismatch: refusing to finalize a different or absent run")
    success = bool(summary.get("success")) and error is None

    summary_payload = {
        "changes_applied": int(summary.get("changes_applied", 0) or 0),
        "candidates_staged": int(summary.get("candidates_staged", 0) or 0),
        "candidates_rejected": int(summary.get("candidates_rejected", 0) or 0),
        "notes": summary.get("notes", "") or "",
    }

    record = {
        "schema_version": RUN_SCHEMA_VERSION,
        "id": run_ts,
        "status": "completed" if success else "failed",
        "dry_run": bool(current.get("dry_run", summary.get("dry_run", False))),
        "instructions": current.get("instructions", "") or "",
        "created_at": current.get("created_at", run_ts),
        "ended_at": _now_iso(),
        "error": error,
        "summary": summary_payload,
        "sections": _consume_sections_for_run(run_ts),
    }
    _write_run_record(run_ts, record)

    state.pop("current_run", None)
    state["last_run"] = current.get("started_at", run_ts)
    if success:
        state["last_successful_run"] = current.get("started_at", run_ts)
    state["last_summary"] = {
        **summary_payload,
        "success": success,
        "dry_run": record["dry_run"],
        "instructions": record["instructions"],
        "error": error,
    }
    write(state)


def resolve_run_invocation(session_id: str | None, run_id: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Resolve an invocation while the caller holds the lifecycle lock."""
    current, error = resolve_run_owner(session_id)
    if error or current is None:
        return None, error or "no active Dreaming run"
    if not isinstance(run_id, str) or not run_id or run_id != (current.get("id") or current.get("started_at")):
        return None, "run identifier missing or does not match active run"
    return current, None


def authorize_live_mutation(session_id: str | None) -> tuple[bool, str | None]:
    """Decide whether ``session_id`` may mutate durable memory for the active run.

    Live (non-dry-run) mutation is authorized only when the current run has a
    recorded ``owner_session_id`` and ``session_id`` matches it. A run with no
    owner (legacy state, a run created without session context, or a stale
    ``current_run`` left behind by a crashed cycle) fails closed; so does a
    caller with no session id at all.
    """
    current, err = resolve_run_owner(session_id)
    if current is None or err is not None:
        return False, err or "no active Dreaming run"
    if current.get("dry_run") is True:
        return False, "run is dry-run"
    return True, None
