import json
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


def test_start_recovers_abandoned_running_run_and_preserves_audit(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "STATE_JSON", tmp_path / "state.json")
    monkeypatch.setattr(state, "RUNS_DIR", tmp_path / "runs")
    now = "2026-01-01T10:00:00+00:00"
    monkeypatch.setattr(state, "_now_iso", lambda: now)
    old_id = state.start_run(owner_session_id="old-session")
    old = state.read()["current_run"]
    old["started_at"] = "2026-01-01T00:00:00+00:00"
    state.write({"current_run": old, "durable": "keep"})
    monkeypatch.setattr(state, "_now_datetime", lambda: state.datetime(2026, 1, 1, 10, tzinfo=state.timezone.utc))

    new_id = state.start_run(owner_session_id="new-session")

    assert new_id != old_id
    assert state.read()["current_run"]["id"] == new_id
    assert state.read()["durable"] == "keep"
    record = json.loads(state._run_record_path(old_id).read_text())
    assert record["status"] == "failed"
    assert record["error"]["type"] == "interrupted"
    assert record["ended_at"] == now


def test_recovery_retries_after_state_write_failure(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setattr(state, "STATE_JSON", tmp_path / "state.json")
    monkeypatch.setattr(state, "RUNS_DIR", tmp_path / "runs")
    now = "2026-01-01T10:00:00+00:00"
    monkeypatch.setattr(state, "_now_iso", lambda: now)
    run_id = state.start_run(owner_session_id="old-session")
    current = state.read()["current_run"]
    current["started_at"] = "2026-01-01T00:00:00+00:00"
    state.write({"current_run": current})
    monkeypatch.setattr(state, "_now_datetime", lambda: state.datetime(2026, 1, 1, 10, tzinfo=state.timezone.utc))
    original_write = state.write
    fail_once = True

    def fail_recovery_state_write(data):
        nonlocal fail_once
        if fail_once and "current_run" not in data and data.get("last_run") == current["started_at"]:
            fail_once = False
            raise OSError("injected state write failure")
        original_write(data)

    monkeypatch.setattr(state, "write", fail_recovery_state_write)
    with pytest.raises(OSError, match="injected"):
        state.start_run(owner_session_id="new-session")
    recovered = json.loads(state._run_record_path(run_id).read_text())
    assert recovered["status"] == "failed"
    ended_at = recovered["ended_at"]

    new_id = state.start_run(owner_session_id="new-session")
    assert state.read()["current_run"]["id"] == new_id
    retried = json.loads(state._run_record_path(run_id).read_text())
    assert retried["ended_at"] == ended_at
    assert retried["error"] == {"type": "interrupted", "message": "abandoned run exceeded the six-hour recovery threshold"}
    with pytest.raises(ValueError, match="run mismatch"):
        state.finish_run(run_id, {"success": True})
    assert state.read()["current_run"]["id"] == new_id


def test_recovery_threshold_includes_exact_boundary(tmp_path, monkeypatch):
    from datetime import timedelta

    monkeypatch.setattr(state, "STATE_JSON", tmp_path / "state.json")
    monkeypatch.setattr(state, "RUNS_DIR", tmp_path / "runs")
    now = state.datetime(2026, 1, 1, 10, tzinfo=state.timezone.utc)
    monkeypatch.setattr(state, "_now_datetime", lambda: now)
    monkeypatch.setattr(state, "_now_iso", lambda: now.isoformat())
    run_id = state.start_run(owner_session_id="owner")
    current = state.read()["current_run"]
    current["started_at"] = (now - timedelta(hours=6)).isoformat()
    state.write({"current_run": current})

    new_id = state.start_run(owner_session_id="next")

    assert state.read()["current_run"]["id"] == new_id
    assert json.loads(state._run_record_path(run_id).read_text())["status"] == "failed"


def test_recovery_fails_closed_for_unmarked_failed_record(tmp_path, monkeypatch):
    from datetime import timedelta

    import pytest

    monkeypatch.setattr(state, "STATE_JSON", tmp_path / "state.json")
    monkeypatch.setattr(state, "RUNS_DIR", tmp_path / "runs")
    now = state.datetime(2026, 1, 1, 10, tzinfo=state.timezone.utc)
    monkeypatch.setattr(state, "_now_datetime", lambda: now)
    run_id = state.start_run(owner_session_id="owner")
    current = state.read()["current_run"]
    current["started_at"] = (now - timedelta(hours=6)).isoformat()
    state.write({"current_run": current})
    record = json.loads(state._run_record_path(run_id).read_text())
    record.update(status="failed", error={"type": "timeout", "message": "other"})
    state._write_run_record(run_id, record)

    with pytest.raises(RuntimeError, match="does not match"):
        state.start_run(owner_session_id="next")
    assert state.read()["current_run"]["id"] == run_id


def test_start_does_not_recover_young_or_pending_run(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "STATE_JSON", tmp_path / "state.json")
    monkeypatch.setattr(state, "RUNS_DIR", tmp_path / "runs")
    frozen = "2026-01-01T10:00:00+00:00"
    monkeypatch.setattr(state, "_now_iso", lambda: frozen)
    old_id = state.start_run(owner_session_id="owner")
    current = state.read()["current_run"]
    current["started_at"] = "2026-01-01T09:00:00+00:00"
    state.write({"current_run": current})
    monkeypatch.setattr(state, "_now_datetime", lambda: state.datetime(2026, 1, 1, 10, tzinfo=state.timezone.utc))
    import pytest
    with pytest.raises(RuntimeError, match="active Dreaming run"):
        state.start_run(owner_session_id="next")
    assert state.read()["current_run"]["id"] == old_id
    current["status"] = "pending"
    current["started_at"] = "2026-01-01T00:00:00+00:00"
    state.write({"current_run": current})
    with pytest.raises(RuntimeError, match="pending"):
        state.start_run(owner_session_id="next")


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
