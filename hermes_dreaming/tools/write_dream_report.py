from __future__ import annotations
from ..paths import guarded_entrypoint

"""
dreaming_write_dream_report — append a section to DREAMS.md.

Call once per phase with the phase name and the markdown content
for that phase's section. The section is also captured into the
current run record so DREAMS.md can be regenerated from runs/.
"""

from typing import Any

from ..dreams_md import write_section
from ..state import append_section, resolve_run_invocation, _serialized

SCHEMA = {
    "name": "dreaming_write_dream_report",
    "description": (
        "Append a section to the DREAMS.md audit diary. "
        "Call once per phase: after Light, after Deep, after REM, and for the Summary. "
        "The section name must be one of: 'Light Sleep', 'Deep Sleep', 'REM Sleep', 'Summary'."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "run_id": {"type": "string", "description": "Exact run identifier from this invocation's prompt."},
            "section": {
                "type": "string",
                "enum": ["Light Sleep", "Deep Sleep", "REM Sleep", "Summary"],
                "description": "Which section of the dream report to write.",
            },
            "markdown": {
                "type": "string",
                "description": "Markdown content for this section.",
            },
        },
        "required": ["run_id", "section", "markdown"],
    },
}


@guarded_entrypoint
@_serialized
def handler(params: dict[str, Any], **ctx) -> dict[str, Any]:
    section = params.get("section", "")
    markdown = params.get("markdown", "")

    if not section:
        return {"error": "'section' is required"}
    if not markdown:
        return {"error": "'markdown' is required"}

    current, error = resolve_run_invocation(ctx.get("session_id"), params.get("run_id"))
    if error:
        return {"error": error}

    try:
        markdown = write_section(section, markdown)
    except ValueError as e:
        return {"error": str(e)}

    run_ts = current.get("id") or current.get("started_at")
    if run_ts:
        append_section(run_ts, section, markdown)

    return {"written": True, "section": section}
