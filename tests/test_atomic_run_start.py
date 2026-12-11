import uuid

from hermes_dreaming import state


def test_run_ids_are_unique_when_clock_does_not_advance(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "STATE_JSON", tmp_path / "state.json")
    monkeypatch.setattr(state, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(state, "_now_iso", lambda: "2026-01-01T00:00:00+00:00")
    first = state.start_run(owner_session_id="owner")
    state.finish_run(first, {"success": True})
    second = state.start_run(owner_session_id="owner")
    assert first != second
    assert uuid.UUID(first).version == 4
    assert state.read()["current_run"]["started_at"] == "2026-01-01T00:00:00+00:00"
    assert len(list((tmp_path / "runs").glob("*.json"))) == 2
    assert state.resolve_run_invocation("owner", first)[0] is None
    assert state.resolve_run_invocation("owner", second)[0]["id"] == second


def test_legacy_timestamp_run_can_be_resolved_and_finished(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "STATE_JSON", tmp_path / "state.json")
    monkeypatch.setattr(state, "RUNS_DIR", tmp_path / "runs")
    timestamp = "2026-01-01T00:00:00+00:00"
    state.write({"current_run": {"id": timestamp, "started_at": timestamp,
                                 "created_at": timestamp, "owner_session_id": "owner", "status": "running"}})
    assert state.resolve_run_invocation("owner", timestamp)[0] is not None
    state.finish_run(timestamp, {"success": True})
    assert state.read()["last_run"] == timestamp
    assert state._run_record_path(timestamp).exists()
