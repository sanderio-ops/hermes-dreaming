"""Tool calls must not silently bootstrap a Dreaming run."""
import importlib

import pytest


@pytest.mark.parametrize("name,params", [
    ("get_state", {}),
    ("stage_candidates", {"candidates": []}),
    ("record_decisions", {"decisions": []}),
    ("write_dream_report", {"section": "Summary", "markdown": "test"}),
    ("finalize_run", {"success": True, "dry_run": True}),
])
def test_tools_reject_absent_run_without_bootstrap(name, params, tmp_path, monkeypatch):
    from hermes_dreaming import state
    monkeypatch.setattr(state, "STATE_JSON", tmp_path / "state.json")
    module = importlib.import_module(f"hermes_dreaming.tools.{name}")
    result = module.handler(params, session_id="owner")
    assert "error" in result
    assert not state.STATE_JSON.exists()


@pytest.mark.parametrize("name,params", [
    ("get_state", {}),
    ("stage_candidates", {"candidates": []}),
    ("record_decisions", {"decisions": []}),
    ("write_dream_report", {"section": "Summary", "markdown": "test"}),
    ("finalize_run", {"success": True, "dry_run": True}),
])
@pytest.mark.parametrize("caller", [None, "other"])
def test_tools_reject_nonowner_without_side_effects(name, params, caller, tmp_path, monkeypatch):
    from hermes_dreaming import state
    monkeypatch.setattr(state, "STATE_JSON", tmp_path / "state.json")
    monkeypatch.setattr(state, "RUNS_DIR", tmp_path / "runs")
    state.start_run(dry_run=True, owner_session_id="owner")
    before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    module = importlib.import_module(f"hermes_dreaming.tools.{name}")
    result = module.handler(params, session_id=caller)
    assert result == {"error": "session is not authorized for this run"}
    assert {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before
