"""Install the recurring Dreaming job using Hermes' scheduler."""
from __future__ import annotations
from ..paths import guarded_entrypoint

_JOB_NAME = "hermes-dreaming"
_PROMPT = "Start a live Dreaming cycle with dreaming_start_run(dry_run=false). Follow its returned orchestration prompt exactly, then finalize using the returned run_id. This job is intended only for isolated synthetic data."

@guarded_entrypoint
def handle(schedule: str | None = None) -> str:
    try:
        from cron.jobs import create_job, list_jobs
        from ..config import load
        schedule = (schedule or load().schedule).strip()
        for job in list_jobs(include_disabled=True):
            if job.get("name") == _JOB_NAME:
                return f"Already installed: job `{job['id']}`, schedule {job.get('schedule_display', job.get('schedule'))}. Remove it via Hermes cron before changing schedule."
        job = create_job(prompt=_PROMPT, schedule=schedule, name=_JOB_NAME, deliver="local", enabled_toolsets=["dreaming"])
        return f"Installed `{_JOB_NAME}` ({job['id']}) on {job.get('schedule_display', schedule)}. Output is local."
    except Exception as exc:
        return f"Could not install Dreaming cron job: {exc}"
