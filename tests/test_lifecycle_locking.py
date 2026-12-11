"""Authorization and writes must serialize with lifecycle changes."""
import importlib
import threading

import pytest


@pytest.mark.parametrize("name,params", [
    ("stage_candidates", {"candidates": []}),
    ("record_decisions", {"decisions": []}),
    ("write_dream_report", {"section": "Summary", "markdown": "test"}),
    ("finalize_run", {"success": True, "dry_run": True}),
    ("apply_memory_op", {"op": "add", "target": "memory", "new_text": "test", "score": 1}),
])
def test_authorization_waits_for_lifecycle_lock(name, params, tmp_path, monkeypatch):
    from hermes_dreaming import state, dreams_md
    monkeypatch.setattr(dreams_md, "DREAMS_MD", tmp_path / "DREAMS.md")
    monkeypatch.setattr(state, "STATE_JSON", tmp_path / "state.json")
    monkeypatch.setattr(state, "RUNS_DIR", tmp_path / "runs")
    run_id = state.start_run(dry_run=True, owner_session_id="owner")
    module = importlib.import_module(f"hermes_dreaming.tools.{name}")
    reached = threading.Event()
    started = threading.Event()
    original = module.resolve_run_invocation
    def observed(session_id, expected_run_id):
        reached.set()
        return original(session_id, expected_run_id)
    monkeypatch.setattr(module, "resolve_run_invocation", observed)
    result = []
    def invoke():
        started.set()
        result.append(module.handler({**params, "run_id": run_id}, session_id="owner"))
    with state.locked_state():
        thread = threading.Thread(target=invoke)
        thread.start()
        assert started.wait(2)
        assert not reached.wait(0.3), "authorization ran outside lifecycle lock"
    thread.join(5)
    assert not thread.is_alive()
    assert reached.is_set()
    assert result
