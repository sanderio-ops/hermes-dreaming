"""Exercise profile paths in fresh processes without touching a real home."""
import os
import subprocess
import sys
from pathlib import Path


def run_isolated(tmp_path, script, *, profile=True):
    home = tmp_path / 'home'
    home.mkdir()
    env = os.environ.copy()
    env['HOME'] = str(home)
    env.pop('HERMES_HOME', None)
    if profile:
        env['HERMES_HOME'] = str(tmp_path / 'profile')
    subprocess.run([sys.executable, '-c', script], env=env, check=True)


def test_profile_memory_backup_and_state_are_isolated(tmp_path):
    run_isolated(tmp_path, '''
from pathlib import Path
import os
root = Path(os.environ['HERMES_HOME'])
default = Path.home() / '.hermes'
for base, text in [(root, 'profile'), (default, 'default')]:
    (base / 'memories').mkdir(parents=True)
    (base / 'memories' / 'MEMORY.md').write_text('- ' + text + '\\n')
    (base / 'memories' / 'USER.md').write_text('- ' + text + ' user\\n')
from hermes_dreaming import memory_io, state
from hermes_dreaming.tools.apply_memory_op import handler
assert 'profile' in memory_io.read('memory').raw
state.write({'recent_session_ids': ['profile-session']})
assert state.read()['recent_session_ids'] == ['profile-session']
run_id = state.start_run(dry_run=False, instructions='', owner_session_id='owner')
import hashlib
result = handler({'run_id': run_id, 'op': 'add', 'target': 'memory', 'target_hash': hashlib.sha256((root / 'memories' / 'MEMORY.md').read_bytes()).hexdigest(), 'target_exists': True, 'new_text': '- added', 'reason': 'useful', 'sources': ['s'], 'score': 0.99}, session_id='owner')
assert result['applied'], result
assert '- added' in (root / 'memories' / 'MEMORY.md').read_text()
backup = next((root / 'dreaming' / 'backups').iterdir())
assert (backup / 'MEMORY.md').read_text() == '- profile\\n'
assert (backup / 'USER.md').read_text() == '- profile user\\n'
assert (default / 'memories' / 'MEMORY.md').read_text() == '- default\\n'
assert (default / 'memories' / 'USER.md').read_text() == '- default user\\n'
assert not (default / 'dreaming').exists()
''')


def test_sqlite_fallback_respects_profile_without_hermes_constants(tmp_path):
    run_isolated(tmp_path, '''
import sys
from pathlib import Path
import os
import sqlite3
sys.modules['hermes_constants'] = None
from hermes_dreaming.session_reader import _read_via_sqlite
root = Path(os.environ['HERMES_HOME'])
root.mkdir()
with sqlite3.connect(root / 'state.db') as db:
    db.executescript("""CREATE TABLE sessions (id TEXT, title TEXT, started_at REAL,
        message_count INTEGER, source TEXT, parent_session_id TEXT, end_reason TEXT);
        CREATE TABLE messages (id INTEGER, session_id TEXT, role TEXT, content TEXT, timestamp REAL);
        INSERT INTO sessions VALUES ('profile-session', 'profile title', 1, 1, 'test', NULL, NULL);
        INSERT INTO messages VALUES (1, 'profile-session', 'user', 'profile user message', 1);""")
sessions = _read_via_sqlite(5)
assert len(sessions) == 1
assert sessions[0].session_id == 'profile-session'
assert sessions[0].user_turns == ['profile user message']
assert not (Path.home() / '.hermes').exists()
''')


def test_sqlite_resolver_failure_does_not_fall_back(tmp_path):
    run_isolated(tmp_path, '''
import sys, types
module = types.ModuleType('hermes_constants')
def broken(): raise RuntimeError('resolver failed')
module.get_hermes_home = broken
sys.modules['hermes_constants'] = module
from hermes_dreaming.session_reader import _read_via_sqlite
try:
    _read_via_sqlite(5)
except RuntimeError as exc:
    assert 'resolver failed' in str(exc)
else:
    raise AssertionError('resolver failure silently fell back')
''')


def test_standalone_changed_home_is_rejected(tmp_path):
    run_isolated(tmp_path, '''
import os, sys
sys.modules['hermes_constants'] = None
from hermes_dreaming.paths import require_active_profile, ProfileMismatchError
require_active_profile()
os.environ['HERMES_HOME'] += '-other'
try:
    require_active_profile()
except ProfileMismatchError:
    pass
else:
    raise AssertionError('changed standalone profile accepted')
''')


def test_default_home_when_profile_unset(tmp_path):
    run_isolated(tmp_path, '''
from pathlib import Path
from hermes_dreaming import paths
assert paths.MEMORY_MD == Path.home() / '.hermes/memories/MEMORY.md'
assert paths.STATE_JSON == Path.home() / '.hermes/dreaming/state.json'
''', profile=False)
