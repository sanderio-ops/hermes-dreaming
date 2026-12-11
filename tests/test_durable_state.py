import json
import os
import subprocess
import sys

import pytest

from hermes_dreaming import state


@pytest.fixture(autouse=True)
def paths(tmp_path, monkeypatch):
    monkeypatch.setattr(state, 'STATE_JSON', tmp_path / 'state.json')
    monkeypatch.setattr(state, 'RUNS_DIR', tmp_path / 'runs')


def test_malformed_state_blocks_start_and_preserves_bytes(tmp_path):
    state.STATE_JSON.write_bytes(b'{broken')
    with pytest.raises(ValueError):
        state.start_run(owner_session_id='owner')
    assert state.STATE_JSON.read_bytes() == b'{broken'
    assert not state.RUNS_DIR.exists()


def test_failed_replace_preserves_previous_state(monkeypatch):
    state.write({'old': 'intact'})
    before = state.STATE_JSON.read_bytes()
    def fail(*args):
        raise OSError('injected replace failure')
    monkeypatch.setattr('os.replace', fail)
    with pytest.raises(OSError, match='injected'):
        state.write({'new': 'data'})
    assert state.STATE_JSON.read_bytes() == before


def test_fsync_failure_before_replace_preserves_previous_state(monkeypatch):
    state.write({'old': 'intact'})
    before = state.STATE_JSON.read_bytes()
    def fail(_fd):
        raise OSError('fsync failure')
    monkeypatch.setattr(os, 'fsync', fail)
    with pytest.raises(OSError, match='fsync failure'):
        state.write({'new': 'data'})
    assert state.STATE_JSON.read_bytes() == before


def test_failed_record_leaves_pending_run_that_cannot_mutate(monkeypatch):
    def fail(*args):
        raise OSError('record failure')
    monkeypatch.setattr(state, '_write_run_record', fail)
    with pytest.raises(OSError, match='record failure'):
        state.start_run(owner_session_id='owner')
    current = state.read()['current_run']
    assert current['status'] == 'pending'
    assert state.authorize_live_mutation('owner')[0] is False
    with pytest.raises(ValueError, match='pending'):
        state.finish_run(current['id'], {'success': True})
    with pytest.raises(RuntimeError, match='active'):
        state.start_run(owner_session_id='owner')


@pytest.mark.parametrize('boundary', ['pending', 'record', 'diary', 'running'])
def test_process_kill_at_start_boundaries_preserves_recoverable_state(tmp_path, boundary):
    script = r'''
import os, signal, sys
from pathlib import Path
from hermes_dreaming import state
root = Path(sys.argv[1]); boundary = sys.argv[2]
state.STATE_JSON = root / 'state.json'; state.RUNS_DIR = root / 'runs'
def kill(): os.kill(os.getpid(), signal.SIGKILL)
write = state.write
def wrapped_write(data):
    write(data)
    if data['current_run']['status'] == boundary: kill()
state.write = wrapped_write
record = state._write_run_record
def wrapped_record(*args):
    record(*args)
    if boundary == 'record': kill()
state._write_run_record = wrapped_record
def diary():
    (root / 'diary').write_text('header')
    if boundary == 'diary': kill()
state.start_run(owner_session_id='owner', open_diary=diary)
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path), boundary],
                            env={**os.environ, 'HOME': str(tmp_path)})
    assert result.returncode == -9
    current = state.read()['current_run']
    assert current['status'] == ('running' if boundary == 'running' else 'pending')
    assert state.authorize_live_mutation('owner')[0] == (boundary == 'running')
    with pytest.raises(RuntimeError, match='active'):
        state.start_run(owner_session_id='owner')
    if boundary != 'pending':
        record = json.loads(state._run_record_path(current['id']).read_text())
        assert record['id'] == current['id']
