"""Run isolation regressions; execute against a synthetic Hermes home."""
import os
import subprocess
import sys


def test_start_run_waits_for_state_lock(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = {**os.environ, "HOME": str(home), "HERMES_HOME": str(home / ".hermes")}
    script = '''
import threading
from hermes_dreaming import state
started = threading.Event()
done = threading.Event()
def start():
    started.set()
    state.start_run(owner_session_id="owner")
    done.set()
with state.locked_state():
    thread = threading.Thread(target=start)
    thread.start()
    assert started.wait(2)
    assert not done.wait(0.3), "start_run bypassed state lock"
thread.join(2)
assert done.is_set()
'''
    result = subprocess.run([sys.executable, "-c", script], env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
