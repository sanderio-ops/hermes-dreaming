from __future__ import annotations
from ..paths import guarded_entrypoint

"""
/dreaming review — dry-run mode.

Identical to /dreaming run but dry_run=True, which:
  - disables dreaming_apply_memory_op mutations
  - flags the DREAMS.md entry as dry-run
"""

from ..orchestration import build


@guarded_entrypoint
def handle(args: str = "", *, session_id: str = "") -> str:
    return build(dry_run=True, instructions=args, owner_session_id=session_id or None)
