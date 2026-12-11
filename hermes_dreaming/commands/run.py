from __future__ import annotations
from ..paths import guarded_entrypoint

"""
/dreaming run — full Dreaming cycle (live mode).

Returns the orchestration prompt that drives the agent through
Light → Deep → REM using the dreaming_* tools.
"""

from ..orchestration import build


@guarded_entrypoint
def handle(args: str = "", *, session_id: str = "") -> str:
    return build(dry_run=False, instructions=args, owner_session_id=session_id or None)
