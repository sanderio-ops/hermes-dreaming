from __future__ import annotations

import json
import logging
from functools import wraps
from datetime import datetime, timezone
from typing import Any
from filelock import FileLock

from .paths import STATE_JSON, RUNS_DIR

logger = logging.getLogger(__name__)


def _serialized(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        STATE_JSON.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(STATE_JSON) + ".lock", timeout=10):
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


def _run_record_path(run_ts: str):
    return RUNS_DIR / f"{run_ts.replace(':', '-')}.json"


def _sections_sidecar_path(run_ts: str):
    return RUNS_DIR / f"{run_ts.replace(':', '-')}.sections.json"


def _write_run_record(run_ts: str, record: dict[str, Any]) -> None:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    _run_record_path(run_ts).write_text(json.dumps(record, indent=2))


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
    if not STATE_JSON.exists():
        return {}
    try:
        return json.loads(STATE_JSON.read_text())
    except json.JSONDecodeError as exc:
        logger.warning("dreaming: ignoring malformed state file %s: %s", STATE_JSON, exc)
        return {}
    except OSError:
        logger.exception("dreaming: failed to read state file %s", STATE_JSON)
        raise


def ensure_current_run(
    dry_run: bool = False,
    instructions: str = "",
    owner_session_id: str | None = None,
) -> dict[str, Any]:
    """
    Ensure state has an active current_run and return it.

    This is a defensive fallback for environments where `/dreaming run`
    might reach tools directly (e.g. cron-delivered prompt text) without
    first passing through orchestration.build().
    """
    state = read()
    current = state.get("current_run")
    if isinstance(current, dict) and current.get("started_at"):
        return current

    run_ts = start_run(dry_run=dry_run, instructions=instructions, owner_session_id=owner_session_id)
    return {
        "id": run_ts,
        "status": "running",
        "dry_run": dry_run,
        "instructions": instructions,
        "created_at": run_ts,
        "started_at": run_ts,
        "owner_session_id": owner_session_id,
    }


def write(data: dict[str, Any]) -> None:
    STATE_JSON.parent.mkdir(parents=True, exist_ok=True)
    STATE_JSON.write_text(json.dumps(data, indent=2))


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
) -> str:
    """Record run start, return ISO timestamp used as run ID.

    ``owner_session_id`` binds the run to the Hermes session that started it,
    so a tool dispatched from any other session cannot ride the run's live
    (mutating) permissions.
    """
    ts = _now_iso()
    current = {
        "id": ts,
        "status": "running",
        "dry_run": dry_run,
        "instructions": instructions,
        "created_at": ts,
        "owner_session_id": owner_session_id,
    }
    state = read()
    state["current_run"] = {**current, "started_at": ts}
    write(state)

    initial = {
        "schema_version": RUN_SCHEMA_VERSION,
        **current,
        "ended_at": None,
        "error": None,
        "summary": {},
        "sections": {},
    }
    _write_run_record(ts, initial)
    return ts


@_serialized
def finish_run(
    run_ts: str,
    summary: dict[str, Any],
    error: dict[str, Any] | None = None,
) -> None:
    """Persist run record and update state after a completed run."""
    state = read()
    current = state.get("current_run") or {}
    if current.get("started_at") != run_ts:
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
    state["last_run"] = run_ts
    if success:
        state["last_successful_run"] = run_ts
    state["last_summary"] = {
        **summary_payload,
        "success": success,
        "dry_run": record["dry_run"],
        "instructions": record["instructions"],
        "error": error,
    }
    write(state)


def authorize_live_mutation(session_id: str | None) -> tuple[bool, str | None]:
    """Decide whether ``session_id`` may mutate durable memory for the active run.

    Live (non-dry-run) mutation is authorized only when the current run has a
    recorded ``owner_session_id`` and ``session_id`` matches it. A run with no
    owner (legacy state, a run created without session context, or a stale
    ``current_run`` left behind by a crashed cycle) fails closed; so does a
    caller with no session id at all.
    """
    state = read()
    current = state.get("current_run")
    if not isinstance(current, dict) or not current.get("started_at"):
        return False, "no active Dreaming run"
    if current.get("dry_run") is True:
        return False, "run is dry-run"
    owner = current.get("owner_session_id")
    if not owner:
        return False, "run has no owning session"
    if not session_id or session_id != owner:
        return False, "session is not authorized for this run"
    return True, None
