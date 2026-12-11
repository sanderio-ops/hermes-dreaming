import json
import os
import stat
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


@pytest.mark.parametrize('status', [None, 'unknown', 'completed', 42])
def test_invalid_run_status_denies_owner(status):
    current = {'started_at': 'time', 'owner_session_id': 'owner', 'dry_run': False}
    if status is not None:
        current['status'] = status
    state.write({'current_run': current})
    assert state.authorize_live_mutation('owner')[0] is False


def test_dangling_marker_blocks_authorization_start_and_finalize(tmp_path):
    state.write({'current_run': {'id': 'id', 'started_at': 'time', 'status': 'running',
                                 'owner_session_id': 'owner', 'dry_run': False}})
    before = state.STATE_JSON.read_bytes()
    marker = state._start_guard_path()
    marker.symlink_to(tmp_path / 'missing-target')
    allowed, reason = state.authorize_live_mutation('owner')
    assert allowed is False
    assert reason is not None and 'manual recovery' in reason
    with pytest.raises(RuntimeError, match='manual recovery'):
        state.start_run(owner_session_id='owner')
    with pytest.raises(RuntimeError, match='manual recovery'):
        state.finish_run('id', {'success': True})
    assert state.STATE_JSON.read_bytes() == before
    assert marker.is_symlink()
    assert not state.RUNS_DIR.exists()


def test_marker_lookup_errors_propagate(monkeypatch):
    from pathlib import Path

    def denied(_path):
        raise PermissionError('marker lookup denied')
    monkeypatch.setattr(Path, 'lstat', denied)
    with pytest.raises(PermissionError, match='marker lookup denied'):
        state.authorize_live_mutation('owner')
    with pytest.raises(PermissionError, match='marker lookup denied'):
        state.start_run(owner_session_id='owner')
    with pytest.raises(PermissionError, match='marker lookup denied'):
        state.finish_run('id', {'success': True})


def test_invalid_status_cannot_be_finalized():
    state.write({'current_run': {'id': 'id', 'started_at': 'time', 'status': 'unknown'}})
    before = state.STATE_JSON.read_bytes()
    with pytest.raises(ValueError, match='manual recovery'):
        state.finish_run('id', {'success': True})
    assert state.STATE_JSON.read_bytes() == before
    assert not state.RUNS_DIR.exists()


@pytest.mark.parametrize('boundary', ['marker_directory', 'record_file', 'record_directory'])
def test_start_fsync_boundaries_leave_visible_guard(monkeypatch, boundary):
    atomic = state._atomic_json
    fsync = os.fsync
    active = None
    diary_calls = []

    def tracked_atomic(path, data):
        nonlocal active
        active = ('marker' if path == state._start_guard_path() else
                  'record' if path.parent == state.RUNS_DIR else 'state')
        try:
            return atomic(path, data)
        finally:
            active = None

    def fault(fd):
        kind = 'directory' if stat.S_ISDIR(os.fstat(fd).st_mode) else 'file'
        if f'{active}_{kind}' == boundary:
            raise OSError(f'{boundary} fsync failure')
        fsync(fd)

    monkeypatch.setattr(state, '_atomic_json', tracked_atomic)
    monkeypatch.setattr(os, 'fsync', fault)
    with pytest.raises(OSError, match=boundary):
        state.start_run(owner_session_id='owner', open_diary=lambda: diary_calls.append(True))
    marker = state._start_guard_path()
    assert marker.is_file()
    assert not diary_calls
    current = state.read().get('current_run')
    if boundary == 'marker_directory':
        assert current is None
    else:
        assert current['status'] == 'pending'
        assert state._run_record_path(current['id']).exists() is (boundary == 'record_directory')
    assert state.authorize_live_mutation('owner')[0] is False
    with pytest.raises(RuntimeError, match='manual recovery'):
        state.start_run(owner_session_id='owner')
    with pytest.raises(RuntimeError, match='manual recovery'):
        state.finish_run(current['id'] if current else 'id', {'success': True})


def test_marker_unlink_failure_leaves_running_state_blocked(monkeypatch):
    from pathlib import Path
    unlink = Path.unlink

    def fault(path, *args, **kwargs):
        if path == state._start_guard_path():
            raise OSError('marker unlink failure')
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', fault)
    with pytest.raises(OSError, match='marker unlink failure'):
        state.start_run(owner_session_id='owner')
    current = state.read()['current_run']
    assert current['status'] == 'running'
    assert state._start_guard_path().is_file()
    assert state._run_record_path(current['id']).is_file()
    assert state.authorize_live_mutation('owner')[0] is False
    with pytest.raises(RuntimeError, match='manual recovery'):
        state.start_run(owner_session_id='owner')
    with pytest.raises(RuntimeError, match='manual recovery'):
        state.finish_run(current['id'], {'success': True})


def test_process_death_after_marker_unlink_leaves_running_unguarded(tmp_path):
    script = r'''
import os, sys
from pathlib import Path
from hermes_dreaming import state
root = Path(sys.argv[1])
state.STATE_JSON = root / 'state.json'; state.RUNS_DIR = root / 'runs'
unlink = Path.unlink
def stop_after_unlink(path, *args, **kwargs):
    result = unlink(path, *args, **kwargs)
    if path == state._start_guard_path(): os._exit(73)
    return result
Path.unlink = stop_after_unlink
state.start_run(owner_session_id='owner')
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path)],
                            env={**os.environ, 'HOME': str(tmp_path)})
    assert result.returncode == 73
    assert state.read()['current_run']['status'] == 'running'
    assert not state._start_guard_path().exists()
    assert state.authorize_live_mutation('owner') == (True, None)


def test_start_directory_fsync_failure_after_running_rename_denies_mutation(monkeypatch):
    replace = os.replace
    fsync = os.fsync
    renamed_running = False

    def track_replace(src, dst):
        nonlocal renamed_running
        replace(src, dst)
        if str(dst) == str(state.STATE_JSON):
            renamed_running = json.loads(state.STATE_JSON.read_text())['current_run']['status'] == 'running'

    def fail_directory(fd):
        if renamed_running:
            raise OSError('running directory fsync failure')
        fsync(fd)

    monkeypatch.setattr(os, 'replace', track_replace)
    monkeypatch.setattr(os, 'fsync', fail_directory)
    with pytest.raises(OSError, match='running directory fsync failure'):
        state.start_run(owner_session_id='owner')
    assert state.read()['current_run']['status'] == 'running'
    current = state.read()['current_run']
    assert json.loads(state._start_guard_path().read_text())['run_id'] == current['id']
    assert state._run_record_path(current['id']).exists()
    assert state.authorize_live_mutation('owner')[0] is False
    script = '''
import sys
from pathlib import Path
from hermes_dreaming import state
state.STATE_JSON = Path(sys.argv[1]) / 'state.json'
assert state.authorize_live_mutation('owner')[0] is False
'''
    subprocess.run([sys.executable, '-c', script, str(state.STATE_JSON.parent)], check=True)
    with pytest.raises(RuntimeError, match='manual recovery'):
        state.finish_run(current['id'], {'success': True})
    with pytest.raises(RuntimeError):
        state.start_run(owner_session_id='owner')


def test_running_file_fsync_failure_before_rename_preserves_pending(monkeypatch):
    original_write = state.write

    def write_with_fault(data):
        if data['current_run']['status'] == 'running':
            monkeypatch.setattr(os, 'fsync', lambda fd: (_ for _ in ()).throw(OSError('file fsync failure')))
        return original_write(data)

    monkeypatch.setattr(state, 'write', write_with_fault)
    with pytest.raises(OSError, match='file fsync failure'):
        state.start_run(owner_session_id='owner')
    assert state.read()['current_run']['status'] == 'pending'
    assert state._start_guard_path().exists()
    assert state.authorize_live_mutation('owner')[0] is False


def test_diary_exception_preserves_guard_and_evidence():
    def fail():
        raise OSError('diary failed')
    with pytest.raises(OSError, match='diary failed'):
        state.start_run(owner_session_id='owner', open_diary=fail)
    current = state.read()['current_run']
    assert state._run_record_path(current['id']).exists()
    assert state._start_guard_path().exists()
    assert state.authorize_live_mutation('owner')[0] is False
    with pytest.raises(RuntimeError, match='manual recovery'):
        state.finish_run(current['id'], {'success': True})


def test_failed_record_leaves_pending_run_that_cannot_mutate(monkeypatch):
    def fail(*args):
        raise OSError('record failure')
    monkeypatch.setattr(state, '_write_run_record', fail)
    with pytest.raises(OSError, match='record failure'):
        state.start_run(owner_session_id='owner')
    current = state.read()['current_run']
    assert current['status'] == 'pending'
    assert state.authorize_live_mutation('owner')[0] is False
    with pytest.raises(RuntimeError, match='manual recovery'):
        state.finish_run(current['id'], {'success': True})
    with pytest.raises(RuntimeError, match='manual recovery'):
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
    assert state.authorize_live_mutation('owner')[0] is False
    with pytest.raises(RuntimeError, match='manual recovery'):
        state.start_run(owner_session_id='owner')
    if boundary != 'pending':
        record = json.loads(state._run_record_path(current['id']).read_text())
        assert record['id'] == current['id']
