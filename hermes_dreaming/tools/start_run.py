from __future__ import annotations

from typing import Any
from ..orchestration import build
from ..paths import guarded_entrypoint

SCHEMA = {
    "name": "dreaming_start_run",
    "description": "Start a Dreaming run for this Hermes session and return its run_id and complete orchestration prompt. Call once at the beginning of a cycle.",
    "parameters": {"type": "object", "properties": {
        "dry_run": {"type": "boolean", "description": "Explicitly choose dry-run mode; false permits live mutation."},
        "instructions": {"type": "string"},
    }, "required": ["dry_run"]},
}

@guarded_entrypoint
def handler(params: dict[str, Any], **ctx) -> dict[str, Any]:
    session_id = ctx.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return {"error": "a runtime session_id is required to start a run"}
    dry_run = params.get("dry_run")
    if not isinstance(dry_run, bool):
        return {"error": "dry_run must be explicitly true or false"}
    try:
        prompt = build(dry_run=dry_run, instructions=str(params.get("instructions", "")), owner_session_id=session_id)
        from ..state import read
        current = read().get("current_run") or {}
        run_id = current.get("id") or current.get("started_at")
        if not run_id:
            return {"error": "run started but its identifier could not be read"}
        return {"run_id": run_id, "dry_run": dry_run, "prompt": prompt}
    except Exception as exc:
        return {"error": str(exc)}
