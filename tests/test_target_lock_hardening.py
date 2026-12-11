import fcntl
import os
import subprocess
import sys

import pytest

from hermes_dreaming import memory_io


@pytest.mark.parametrize('name', ['MEMORY.md', 'USER.md'])
def test_contended_target_times_out_without_mutating_lock(tmp_path, name):
    target = tmp_path / name
    target.write_text('original')
    lock = target.with_suffix('.md.lock')
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o640)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        before = lock.stat()
        code = '''from pathlib import Path
import sys
from hermes_dreaming.memory_io import hermes_target_lock
try:
    with hermes_target_lock(Path(sys.argv[1]), timeout=0.1):
        raise AssertionError('acquired held lock')
except TimeoutError as e:
    assert 'timed out' in str(e).lower()
'''
        result = subprocess.run([sys.executable, '-c', code, str(target)], capture_output=True, text=True, timeout=3)
        assert result.returncode == 0, result.stderr
        assert target.read_text() == 'original'
        assert lock.stat().st_ino == before.st_ino
        assert lock.stat().st_mode == before.st_mode
    finally:
        os.close(fd)


def test_fails_closed_without_nofollow(tmp_path, monkeypatch):
    monkeypatch.delattr(os, 'O_NOFOLLOW')
    with pytest.raises(RuntimeError, match='O_NOFOLLOW'):
        with memory_io.hermes_target_lock(tmp_path / 'MEMORY.md'):
            pytest.fail('must not acquire')
    assert list(tmp_path.iterdir()) == []


def test_fifo_lock_rejected_without_modification(tmp_path):
    lock = tmp_path / 'MEMORY.md.lock'
    os.mkfifo(lock)
    before = lock.stat()
    with pytest.raises(OSError, match='regular'):
        with memory_io.hermes_target_lock(tmp_path / 'MEMORY.md'):
            pytest.fail('must not acquire')
    assert lock.stat() == before


def test_symlink_is_not_followed(tmp_path):
    victim = tmp_path / 'victim'
    victim.write_text('safe')
    lock = tmp_path / 'MEMORY.md.lock'
    lock.symlink_to(victim)
    with pytest.raises(OSError):
        with memory_io.hermes_target_lock(tmp_path / 'MEMORY.md'):
            pytest.fail('must not acquire symlink')
    assert victim.read_text() == 'safe' and lock.is_symlink()


def test_flock_error_propagates_and_closes_descriptor(tmp_path, monkeypatch):
    seen = []
    def fail(fd, op):
        seen.append(fd)
        raise OSError('synthetic flock failure')
    monkeypatch.setattr(fcntl, 'flock', fail)
    with pytest.raises(OSError, match='synthetic flock failure'):
        with memory_io.hermes_target_lock(tmp_path / 'MEMORY.md'):
            pass
    with pytest.raises(OSError):
        os.fstat(seen[0])


def test_body_error_releases_lock(tmp_path):
    target = tmp_path / 'USER.md'
    with pytest.raises(ValueError, match='body'):
        with memory_io.hermes_target_lock(target):
            raise ValueError('body')
    fd = os.open(target.with_suffix('.md.lock'), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(fd)


def test_wrong_owner_rejected(tmp_path, monkeypatch):
    real_fstat = os.fstat
    def fake_fstat(fd):
        info = list(real_fstat(fd))
        info[4] = os.geteuid() + 1
        return os.stat_result(info)
    monkeypatch.setattr(os, 'fstat', fake_fstat)
    with pytest.raises(OSError, match='owner'):
        with memory_io.hermes_target_lock(tmp_path / 'USER.md'):
            pytest.fail('must not acquire')


def test_replaced_inode_rejected_after_acquisition(tmp_path, monkeypatch):
    target = tmp_path / 'USER.md'
    lock = target.with_suffix('.md.lock')
    real_flock = fcntl.flock
    def replace_before_lock(fd, op):
        if op & fcntl.LOCK_EX:
            lock.rename(tmp_path / 'old-lock')
            lock.touch()
        return real_flock(fd, op)
    monkeypatch.setattr(fcntl, 'flock', replace_before_lock)
    with pytest.raises(OSError, match='changed'):
        with memory_io.hermes_target_lock(target):
            pytest.fail('must not acquire replaced inode')
    fd = os.open(tmp_path / 'old-lock', os.O_RDWR)
    try:
        real_flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(fd)
