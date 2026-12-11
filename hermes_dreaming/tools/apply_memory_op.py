from __future__ import annotations
from ..paths import guarded_entrypoint

"""
dreaming_apply_memory_op — the only tool that may mutate MEMORY.md / USER.md.

Dry-run mode (started via /dreaming review):
  Validates thresholds, records proposal to decisions.jsonl, returns proposed=True.

Live mode (started via /dreaming run):
  1. Acquires filelock.
  2. Creates timestamped backup (once per run).
  3. Enforces run-level limits from config.
  4. Checks idempotence via promotions.jsonl hash.
  5. Validates score thresholds via scoring.validate_op.
  6. Applies mutation atomically (memory_io.apply_*).
  7. Records to promotions.jsonl.
  8. Updates current_run counters in state.json.
"""

import hashlib
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import load as load_config
from ..memory_io import (
    MutationResult,
    hermes_target_lock,
    TargetLockTimeout,
    apply_add,
    apply_remove,
    apply_replace,
    preview_add,
    preview_remove,
    preview_replace,
    read as read_memory,
    content_hash,
)
from ..paths import (
    BACKUPS_DIR,
    MEMORY_MD,
    USER_MD,
    ensure_dirs,
)
from ..scoring import ProposedOp, validate_op, thresholds_for_prompt
from ..sidecar import append_decisions, append_promotion, existing_promotion_hashes
from ..state import (
    authorize_live_mutation,
    _serialized,
    locked_state,
    read as read_state,
    resolve_run_invocation,
    write as write_state,
)

logger = logging.getLogger(__name__)

SCHEMA = {
    "name": "dreaming_apply_memory_op",
    "description": (
        "Propose or apply a durable memory operation (add / replace / remove). "
        "In dry-run mode (started via /dreaming review) this records the proposal "
        "without touching MEMORY.md or USER.md. "
        "In live mode (started via /dreaming run) this mutates the file after "
        "validating score thresholds and run-level limits."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "run_id": {"type": "string", "description": "Exact run identifier from this invocation's prompt."},
            "op": {
                "type": "string",
                "enum": ["add", "replace", "remove"],
                "description": "Memory operation to perform.",
            },
            "target": {
                "type": "string",
                "enum": ["memory", "user"],
                "description": "Which file to modify: 'memory' (MEMORY.md) or 'user' (USER.md).",
            },
            "target_hash": {
                "type": "string",
                "description": "Exact lowercase SHA-256 from dreaming_get_state for this target.",
            },
            "target_exists": {
                "type": "boolean",
                "description": "Whether the target file existed in the dreaming_get_state snapshot.",
            },

            "old_text": {
                "type": "string",
                "description": (
                    "Exact complete existing Hermes entry to replace or remove, including any '- ' prefix. "
                    "Required for 'replace' and 'remove'."
                ),
            },
            "new_text": {
                "type": "string",
                "description": (
                    "New memory entry text. Required for 'add' and 'replace'. "
                    "Should be a single compact bullet-list line starting with '- '."
                ),
            },
            "reason": {
                "type": "string",
                "description": "One sentence explaining why this operation is warranted.",
            },
            "sources": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Session IDs or turn references that ground this operation.",
            },
            "score": {
                "type": "number",
                "description": "Composite future-usefulness score (0.0–1.0) from REM scoring.",
            },
            "supersession_confidence": {
                "type": "number",
                "description": (
                    "Confidence that old_text is truly superseded or obsolete (0.0–1.0). "
                    "Required for 'replace' and 'remove'."
                ),
            },
        },
        "required": ["run_id", "op", "target", "target_hash", "target_exists", "reason", "sources", "score"],
    },
}

def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _op_hash(op: str, target: str, old_text: str | None, new_text: str | None) -> str:
    sig = f"{op}:{target}:{old_text or ''}:{new_text or ''}"
    return _content_hash(sig)


def _make_backup(run_ts: str) -> None:
    """Snapshot MEMORY.md and USER.md into backups/<run_ts>/."""
    safe_ts = run_ts.replace(":", "-")
    backup_dir = BACKUPS_DIR / safe_ts
    backup_dir.mkdir(parents=True, exist_ok=True)
    for src in (MEMORY_MD, USER_MD):
        if src.exists():
            shutil.copy2(src, backup_dir / src.name)
        else:
            (backup_dir / src.name).write_text("", encoding="utf-8")
    logger.info("dreaming: backup created at %s", backup_dir)


def _preview_mutation(proposed: ProposedOp, current_raw: str, path: Path) -> MutationResult:
    if proposed.op == "add":
        return preview_add(current_raw, proposed.new_text or "")
    if proposed.op == "replace":
        return preview_replace(
            current_raw,
            path,
            proposed.old_text or "",
            proposed.new_text or "",
        )
    if proposed.op == "remove":
        return preview_remove(current_raw, path, proposed.old_text or "")
    return MutationResult(ok=False, error=f"unknown op: {proposed.op!r}")


@guarded_entrypoint
@_serialized
def handler(params: dict[str, Any], **ctx) -> dict[str, Any]:
    ensure_dirs()
    state = read_state()
    cfg = load_config()
    session_id = (ctx.get("session_id") or "").strip() or None

    run_info = state.get("current_run")
    if not isinstance(run_info, dict) or not run_info.get("started_at"):
        # Never bootstrap a run from a bare tool call: that is the primary
        # "stale/live current_run permits unintended mutation" vector. Fail
        # closed and require an explicitly started cycle.
        return {
            "applied": False,
            "dry_run": False,
            "error": "no active run: start a cycle with /dreaming run or /dreaming review",
        }
    dry_run = bool(run_info.get("dry_run", False))
    run_id = run_info.get("id") or run_info.get("started_at", "unknown")

    # Ownership gate — applies to dry-run proposals too, since they write the
    # decisions sidecar. An ownerless run or a mismatched/absent session fails
    # closed before any state is touched.
    _, owner_err = resolve_run_invocation(session_id, params.get("run_id"))
    if owner_err:
        return {
            "applied": False,
            "dry_run": dry_run,
            "error": f"authorization failed: {owner_err}",
        }

    op_str = params.get("op", "")
    target = params.get("target", "")
    target_hash = params.get("target_hash")
    target_exists = params.get("target_exists")
    old_text = params.get("old_text") or None
    new_text = params.get("new_text") or None
    reason = params.get("reason", "")
    sources = params.get("sources", [])
    score = float(params.get("score", 0.0))
    supersession_confidence = float(params.get("supersession_confidence", 0.0))

    if target not in ("memory", "user"):
        return {
            "applied": False,
            "dry_run": dry_run,
            "error": f"unknown target: {target!r}. Use 'memory' or 'user'.",
        }

    if (not isinstance(target_hash, str) or len(target_hash) != 64
            or any(c not in "0123456789abcdef" for c in target_hash)
            or not isinstance(target_exists, bool)):
        return {"applied": False, "dry_run": dry_run, "error": "target_hash must be 64 lowercase hex characters and target_exists must be boolean from dreaming_get_state"}

    op_hash = _op_hash(op_str, target, old_text, new_text)

    proposed = ProposedOp(
        op=op_str,  # type: ignore[arg-type]
        target=target,  # type: ignore[arg-type]
        old_text=old_text,
        new_text=new_text,
        reason=reason,
        sources=sources,
        score=score,
        supersession_confidence=supersession_confidence,
    )
    validation = validate_op(proposed)
    if not validation.ok:
        return {
            "applied": False,
            "dry_run": dry_run,
            "error": f"score gate failed: {validation.error}",
            "thresholds": thresholds_for_prompt(),
        }

    if dry_run:
        target_path = MEMORY_MD if target == "memory" else USER_MD
        if (target_path.exists() != target_exists
                or content_hash(target_path) != target_hash):
            return {"applied": False, "dry_run": True, "conflict": True,
                    "error": f"{target_path.name} changed since dreaming_get_state; re-read state and reassess"}
        append_decisions([{
            "hash": op_hash,
            "op": op_str,
            "target": target,
            "old_text": old_text,
            "new_text": new_text,
            "reason": reason,
            "sources": sources,
            "score": score,
            "supersession_confidence": supersession_confidence,
            "decision": "proposed",
            "phase": "REM",
        }], run_id=run_id)
        return {
            "applied": False,
            "dry_run": True,
            "proposed": True,
            "op": op_str,
            "target": target,
            "old_text": old_text,
            "new_text": new_text,
            "score": score,
            "reason": reason,
            "hash": op_hash,
        }

    try:
        return _apply_live(proposed, op_hash, session_id, run_id, cfg, target_hash, target_exists)
    except TargetLockTimeout as exc:
        return {"applied": False, "dry_run": False, "error": str(exc)}


def _apply_live(
    proposed: ProposedOp,
    op_hash: str,
    session_id: str | None,
    expected_run_id: str,
    cfg: Any,
    expected_target_hash: str,
    expected_target_exists: bool,
) -> dict[str, Any]:
    max_changes = getattr(cfg, "max_changes_per_run", 3)
    max_adds = getattr(cfg, "max_adds_per_run", 1)
    max_new_chars = getattr(cfg, "max_new_chars_per_run", 250)

    # Serialize on the *state.json* lock (not a private mutation lock) so the
    # read-modify-write of ``current_run`` counters cannot lose an update to a
    # concurrent ``finish_run``. Re-authorize under the lock to close the
    # TOCTOU window between the handler's check and the actual mutation.
    # Lock order: lifecycle/state, then the exact Hermes target lock. The latter
    # spans preview, backup and write, and is never reacquired by memory_io.
    target_path = MEMORY_MD if proposed.target == "memory" else USER_MD
    with locked_state(), hermes_target_lock(target_path):
        authorized, auth_err = authorize_live_mutation(session_id)
        if not authorized:
            return {"applied": False, "dry_run": False, "error": f"authorization failed: {auth_err}"}

        state = read_state()
        run_info = state.get("current_run", {})
        run_id = run_info.get("id") or run_info.get("started_at", "unknown")
        if run_id != expected_run_id:
            return {"applied": False, "dry_run": False, "error": "authorization failed: run changed"}
        # Idempotence must be checked under the mutation lock so concurrent calls
        # cannot apply the same operation before either records a promotion.
        if op_hash in existing_promotion_hashes():
            return {
                "skipped": True,
                "reason": "already applied in a previous run (idempotent)",
                "hash": op_hash,
            }

        if (target_path.exists() != expected_target_exists
                or content_hash(target_path) != expected_target_hash):
            return {
                "applied": False,
                "dry_run": False,
                "conflict": True,
                "error": f"{target_path.name} changed since dreaming_get_state; re-read dreaming_get_state and reassess the operation before retrying (do not replay this decision blindly)",
            }
        changes_applied = run_info.get("changes_applied", 0)
        adds_applied = run_info.get("adds_applied", 0)
        new_chars_added = run_info.get("new_chars_added", 0)

        # Run-level limits
        if changes_applied >= max_changes:
            return {
                "applied": False,
                "error": f"run limit reached: max_changes_per_run={max_changes} already applied",
            }
        if proposed.op == "add" and adds_applied >= max_adds:
            return {
                "applied": False,
                "error": f"run limit reached: max_adds_per_run={max_adds} already applied",
            }
        current = read_memory(proposed.target)
        path = current.path
        preview = _preview_mutation(proposed, current.raw, path)
        if not preview.ok:
            return {"applied": False, "error": preview.error}
        incoming_chars = max(0, preview.char_delta)
        if proposed.op in ("add", "replace") and new_chars_added + incoming_chars > max_new_chars:
            return {
                "applied": False,
                "error": (
                    f"run limit reached: adding {incoming_chars} chars would exceed "
                    f"max_new_chars_per_run={max_new_chars} "
                    f"({new_chars_added} already added this run)"
                ),
            }
        if len(preview.new_text) > current.char_limit:
            return {
                "applied": False,
                "error": (
                    f"{path.name} capacity exceeded: mutation would produce "
                    f"{len(preview.new_text)}/{current.char_limit} chars"
                ),
            }

        # Backup once per run (first mutation)
        if not run_info.get("backup_created"):
            _make_backup(run_id)
            run_info["backup_created"] = True

        # Apply mutation
        result: MutationResult
        if proposed.op == "add":
            result = apply_add(path, proposed.new_text or "")
        elif proposed.op == "replace":
            result = apply_replace(
                path,
                proposed.old_text or "",
                proposed.new_text or "",
            )
        elif proposed.op == "remove":
            result = apply_remove(path, proposed.old_text or "")
        else:
            return {"applied": False, "error": f"unknown op: {proposed.op!r}"}

        if not result.ok:
            return {"applied": False, "error": result.error}

        # Update run counters in state
        changes_applied += 1
        if proposed.op == "add":
            adds_applied += 1
        if proposed.op in ("add", "replace") and result.char_delta > 0:
            new_chars_added += result.char_delta

        run_info.update({
            "changes_applied": changes_applied,
            "adds_applied": adds_applied,
            "new_chars_added": new_chars_added,
        })
        state["current_run"] = run_info
        write_state(state)

        # Record to promotions sidecar inside the lock for idempotent concurrency.
        now_iso = datetime.now(timezone.utc).isoformat()
        append_promotion({
            "hash": op_hash,
            "op": proposed.op,
            "target": proposed.target,
            "old_text": proposed.old_text,
            "new_text": proposed.new_text,
            "reason": proposed.reason,
            "sources": proposed.sources,
            "score": proposed.score,
            "supersession_confidence": proposed.supersession_confidence,
            "status": "active",
            "promoted_at": now_iso,
            "run_id": run_id,
        })
        append_decisions([{
            "hash": op_hash,
            "op": proposed.op,
            "target": proposed.target,
            "old_text": proposed.old_text,
            "new_text": proposed.new_text,
            "reason": proposed.reason,
            "sources": proposed.sources,
            "score": proposed.score,
            "supersession_confidence": proposed.supersession_confidence,
            "decision": "applied",
            "phase": "REM",
        }], run_id=run_id)

    logger.info(
        "dreaming: applied %s on %s (score=%.2f, hash=%s)",
        proposed.op, proposed.target, proposed.score, op_hash,
    )

    return {
        "applied": True,
        "dry_run": False,
        "op": proposed.op,
        "target": proposed.target,
        "old_text": proposed.old_text,
        "new_text": proposed.new_text,
        "score": proposed.score,
        "reason": proposed.reason,
        "char_delta": result.char_delta,
        "changes_applied_this_run": changes_applied,
        "hash": op_hash,
    }
