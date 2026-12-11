"""
Tests for dreaming_write_dream_report tool.

Covers:
- Writes the section to DREAMS.md (existing behaviour, regression guard).
- Also appends the section to the per-run sidecar in runs/.
- Rejects calls when current_run is missing.
- Handler returns an error for an unknown section name.
"""
from __future__ import annotations

import json

import pytest

import hermes_dreaming.paths as _paths
import hermes_dreaming.state as _state
import hermes_dreaming.dreams_md as _dreams
import hermes_dreaming.tools.write_dream_report as _wdr


def _handler(params, **ctx):
    current = _state.read().get("current_run") or {}
    return _wdr.handler({"run_id": current.get("started_at"), **params}, **ctx)


@pytest.fixture(autouse=True)
def isolated_paths(tmp_path, monkeypatch):
    dream_dir = tmp_path / "dreaming"
    dream_dir.mkdir()
    (dream_dir / "runs").mkdir()

    for mod in (_paths, _state, _dreams, _wdr):
        if hasattr(mod, "DREAMING_DIR"):
            monkeypatch.setattr(mod, "DREAMING_DIR", dream_dir)
        if hasattr(mod, "STATE_JSON"):
            monkeypatch.setattr(mod, "STATE_JSON", dream_dir / "state.json")
        if hasattr(mod, "RUNS_DIR"):
            monkeypatch.setattr(mod, "RUNS_DIR", dream_dir / "runs")
        if hasattr(mod, "DREAMS_MD"):
            monkeypatch.setattr(mod, "DREAMS_MD", dream_dir / "DREAMS.md")

    yield {"dream_dir": dream_dir}


def _set_current_run(dream_dir, run_ts: str = "2099-01-01T03:00:00+00:00") -> str:
    (dream_dir / "state.json").write_text(
        json.dumps({
            "current_run": {
                "started_at": run_ts,
                "status": "running",
                "id": run_ts,
                "dry_run": False,
                "instructions": "",
                "owner_session_id": "owner",
            }
        })
    )
    return run_ts


# ---------------------------------------------------------------------------
# DREAMS.md is still written (regression guard)
# ---------------------------------------------------------------------------

def test_handler_appends_to_dreams_md(isolated_paths):
    _set_current_run(isolated_paths["dream_dir"])
    # DREAMS.md needs a run header first (normally written by open_run)
    dreams_md = isolated_paths["dream_dir"] / "DREAMS.md"
    dreams_md.write_text("\n## 2099-01-01 03:00 UTC — Dreaming run\n")

    result = _handler({"section": "Light Sleep", "markdown": "scanned 5 sessions"}, session_id="owner")

    assert result == {"written": True, "section": "Light Sleep"}
    assert "### Light Sleep" in dreams_md.read_text()
    assert "scanned 5 sessions" in dreams_md.read_text()


def test_handler_strips_redundant_rem_heading(isolated_paths):
    run_ts = _set_current_run(isolated_paths["dream_dir"])
    dreams_md = isolated_paths["dream_dir"] / "DREAMS.md"
    dreams_md.write_text("\n## 2099-01-01 03:00 UTC — Dreaming run\n")

    _handler({
        "section": "REM Sleep",
        "markdown": (
            "### REM Sleep\n"
            "## REM Sleep — June 4, 2026\n\n"
            "### Scored decisions\n"
            "| Candidate | Score |\n\n"
            "### Summary\n"
            "1 change applied.\n"
        ),
    }, session_id="owner")

    written = dreams_md.read_text()
    assert written.count("### REM Sleep") == 1
    assert "## REM Sleep — June 4, 2026" not in written
    assert "### Summary" not in written
    assert "### Scored decisions" in written
    assert "1 change applied." in written

    sidecar = isolated_paths["dream_dir"] / "runs" / f"{run_ts.replace(':', '-')}.sections.json"
    data = json.loads(sidecar.read_text())
    assert data["REM Sleep"].startswith("### Scored decisions")
    assert "### Summary" not in data["REM Sleep"]


def test_handler_strips_redundant_summary_headings(isolated_paths):
    run_ts = _set_current_run(isolated_paths["dream_dir"])
    dreams_md = isolated_paths["dream_dir"] / "DREAMS.md"
    dreams_md.write_text("\n## 2099-01-01 03:00 UTC — Dreaming run\n")

    _handler({
        "section": "Summary",
        "markdown": (
            "### Summary\n"
            "## Dreaming Summary — June 4, 2026 (LIVE)\n\n"
            "**Sessions reviewed**: June 3 sessions\n"
        ),
    }, session_id="owner")

    written = dreams_md.read_text()
    assert written.count("### Summary") == 1
    assert "Dreaming Summary — June 4, 2026 (LIVE)" not in written
    assert "**Sessions reviewed**: June 3 sessions" in written

    sidecar = isolated_paths["dream_dir"] / "runs" / f"{run_ts.replace(':', '-')}.sections.json"
    data = json.loads(sidecar.read_text())
    assert data["Summary"].startswith("**Sessions reviewed**")


# ---------------------------------------------------------------------------
# Sidecar is written alongside DREAMS.md
# ---------------------------------------------------------------------------

def test_handler_writes_section_to_sidecar(isolated_paths):
    run_ts = _set_current_run(isolated_paths["dream_dir"])
    dreams_md = isolated_paths["dream_dir"] / "DREAMS.md"
    dreams_md.write_text("\n## 2099-01-01 03:00 UTC — Dreaming run\n")

    _handler({"section": "Light Sleep", "markdown": "first section"}, session_id="owner")

    sidecar = isolated_paths["dream_dir"] / "runs" / f"{run_ts.replace(':', '-')}.sections.json"
    assert sidecar.exists()
    data = json.loads(sidecar.read_text())
    assert data["Light Sleep"] == "first section"


def test_handler_accumulates_multiple_sections_in_sidecar(isolated_paths):
    run_ts = _set_current_run(isolated_paths["dream_dir"])
    dreams_md = isolated_paths["dream_dir"] / "DREAMS.md"
    dreams_md.write_text("\n## 2099-01-01 03:00 UTC — Dreaming run\n")

    _handler({"section": "Light Sleep", "markdown": "light content"}, session_id="owner")
    _handler({"section": "Deep Sleep", "markdown": "deep content"}, session_id="owner")
    _handler({"section": "Summary", "markdown": "summary content"}, session_id="owner")

    sidecar = isolated_paths["dream_dir"] / "runs" / f"{run_ts.replace(':', '-')}.sections.json"
    data = json.loads(sidecar.read_text())
    assert data["Light Sleep"] == "light content"
    assert data["Deep Sleep"] == "deep content"
    assert data["Summary"] == "summary content"


def test_handler_rejects_missing_current_run(isolated_paths):
    """A report without an active run leaves report and sidecars alone."""
    dreams_md = isolated_paths["dream_dir"] / "DREAMS.md"
    dreams_md.write_text("\n## 2099-01-01 03:00 UTC — Dreaming run\n")

    before = dreams_md.read_text()
    result = _handler({"section": "Light Sleep", "markdown": "orphan section"}, session_id="owner")

    assert result == {"error": "no active Dreaming run"}
    assert dreams_md.read_text() == before
    runs_dir = isolated_paths["dream_dir"] / "runs"
    sidecars = list(runs_dir.glob("*.sections.json"))
    assert sidecars == []


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def test_handler_returns_error_for_unknown_section(isolated_paths):
    _set_current_run(isolated_paths["dream_dir"])
    result = _handler({"section": "Made Up", "markdown": "some content"}, session_id="owner")
    assert "section" in result["error"].lower()


def test_handler_returns_error_when_section_missing(isolated_paths):
    result = _handler({"markdown": "some content"})
    assert result == {"error": "'section' is required"}


def test_handler_returns_error_when_markdown_missing(isolated_paths):
    result = _handler({"section": "Light Sleep"})
    assert result == {"error": "'markdown' is required"}
