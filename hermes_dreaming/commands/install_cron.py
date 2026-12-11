"""Cron installation is disabled in this experimental fork."""
from __future__ import annotations

from ..paths import guarded_entrypoint


@guarded_entrypoint
def handle(schedule: str | None = None) -> str:
    return (
        "## hermes dreaming install-cron\n\n"
        "**Disabled:** This experimental fork cannot install cron jobs. "
        "No job was created or changed. Existing jobs are not disabled or removed "
        "and may still run; inspect and manage them using Hermes cron. "
        "Live Dreaming is unsafe; use only isolated synthetic data."
    )
