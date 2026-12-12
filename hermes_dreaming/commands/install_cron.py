"""Install the recurring Dreaming job using Hermes' scheduler."""
from __future__ import annotations
from ..paths import guarded_entrypoint

_JOB_NAME = "hermes-dreaming"
_PROMPT = "Start a live Dreaming cycle with dreaming_start_run(dry_run=false). Follow its returned orchestration prompt exactly, then finalize using the returned run_id."

@guarded_entrypoint
def handle(schedule: str | None = None) -> str:
    try:
        from cron.jobs import create_job, list_jobs
        from ..config import load
        schedule = (schedule or load().schedule).strip()
        for job in list_jobs(include_disabled=True):
            if job.get("name") == _JOB_NAME:
                existing_schedule = job.get("schedule")
                existing_expr = (existing_schedule.get("expr") if isinstance(existing_schedule, dict)
                                 else existing_schedule)
                if (job.get("enabled") is True and job.get("prompt") == _PROMPT
                        and existing_expr == schedule):
                    return f"Already installed: job `{job['id']}`, schedule {job.get('schedule_display', existing_schedule)}."
                differences = []
                if existing_expr != schedule:
                    differences.append(f"schedule {existing_expr!r} (requested {schedule!r})")
                if job.get("prompt") != _PROMPT:
                    differences.append("prompt differs")
                if job.get("enabled") is not True:
                    differences.append("job is disabled")
                return f"Existing `{_JOB_NAME}` job `{job['id']}` mismatch: {', '.join(differences)}. No changes made."
        job = create_job(prompt=_PROMPT, schedule=schedule, name=_JOB_NAME, deliver="local", enabled_toolsets=["dreaming"])
        return f"Installed `{_JOB_NAME}` ({job['id']}) on {job.get('schedule_display', schedule)}. Output is local."
    except Exception as exc:
        return f"Could not install Dreaming cron job: {exc}"
