"""Profile overrides must be rejected at the real plugin dispatch boundaries."""
import os
import subprocess
import sys
from pathlib import Path
import pytest


def test_entry_points_reject_context_switch_without_touching_profiles(tmp_path):
    modules = tmp_path / 'modules'
    modules.mkdir()
    (modules / 'hermes_constants.py').write_text('''\
from contextvars import ContextVar
import os
_override = ContextVar('home', default=None)
def get_hermes_home():
    return _override.get() or os.environ['HERMES_HOME']
def set_hermes_home_override(path):
    return _override.set(path)
def reset_hermes_home_override(token):
    _override.reset(token)
''')
    env = os.environ.copy()
    env.update(HOME=str(tmp_path / 'home'), HERMES_HOME=str(tmp_path / 'startup'),
               PYTHONPATH=os.pathsep.join([str(modules), str(Path(__file__).resolve().parents[1])]))
    script = r'''
import argparse, importlib, json, os, sys
from pathlib import Path
from hermes_constants import set_hermes_home_override, reset_hermes_home_override
import hermes_dreaming as plugin
from hermes_dreaming.cli import handle_cli

class Context:
    def __init__(self): self.tools = {}; self.hooks = {}; self.injected = []
    def register_command(self, name, handler, **kw): self.command = handler
    def register_cli_command(self, **kw): self.cli = kw['handler_fn']
    def register_tool(self, name, handler, **kw): self.tools[name] = handler
    def register_hook(self, name, handler): self.hooks[name] = handler
    def inject_message(self, msg): self.injected.append(msg)

check_for_update = plugin._check_for_update
plugin._check_for_update = lambda: None
ctx = Context()
plugin.register(ctx)
startup = Path(os.environ['HERMES_HOME'])
other = startup.parent / 'other'
# Existing data must neither be read into output nor changed.
for root, marker in [(startup, 'SECRET_STARTUP'), (other, 'SECRET_OTHER')]:
    (root / 'memories').mkdir(parents=True, exist_ok=True)
    (root / 'memories/MEMORY.md').write_text(marker)
before = {str(p): p.read_bytes() for root in (startup, other) for p in root.rglob('*') if p.is_file()}
accesses = []
watch = [False]
def audit(event, args):
    if watch[0] and event in ('open', 'sqlite3.connect'):
        path = str(args[0])
        if path.startswith(str(startup) + os.sep) or path.startswith(str(other) + os.sep):
            accesses.append((event, path))
sys.addaudithook(audit)
token = set_hermes_home_override(other)
try:
    watch[0] = True
    for sub in ('help', 'status', 'run', 'review', 'compact', 'install-cron'):
        result = ctx.command(sub)
        assert 'profile' in result.lower() and 'SECRET' not in result, result
    for name, handler in ctx.tools.items():
        result = handler({})
        assert 'profile' in str(result).lower() and 'SECRET' not in str(result), (name, result)
    direct = [(importlib.import_module('hermes_dreaming.commands.' + name).handle, ())
              for name in ('status', 'run', 'review', 'compact', 'install_cron')]
    direct += [(importlib.import_module('hermes_dreaming.tools.' + name).handler, ({},))
               for name in ('get_state', 'stage_candidates', 'record_decisions',
                            'apply_memory_op', 'write_dream_report', 'finalize_run')]
    for fn, args in direct:
        try: fn(*args)
        except Exception as exc: assert 'profile' in str(exc).lower()
        else: raise AssertionError('direct entry point did not deny')
    for sub in ('status', 'run', 'review', 'compact', 'install-cron'):
        try: ctx.cli(argparse.Namespace(dreaming_command=sub))
        except Exception as exc: assert 'profile' in str(exc).lower()
        else: raise AssertionError('CLI did not deny ' + sub)
    ctx.hooks['on_session_end'](session_id='unsafe')
    assert not ctx.injected
    try: plugin.register(Context())
    except Exception as exc: assert 'profile' in str(exc).lower()
    else: raise AssertionError('register did not deny')
    try: check_for_update()
    except Exception as exc: assert 'profile' in str(exc).lower()
    else: raise AssertionError('background update did not deny')
    assert not accesses, accesses
finally:
    watch[0] = False
    reset_hermes_home_override(token)
after = {str(p): p.read_bytes() for root in (startup, other) for p in root.rglob('*') if p.is_file()}
assert before == after
assert 'profile' not in ctx.command('help').lower()
# A real worker must inherit the initiating context rather than silently fall
# back to the process home in a fresh thread. No network is used.
import threading
import hermes_constants
done = threading.Event()
seen = []
plugin._read_update_cache = lambda: None
def fetch():
    seen.append(hermes_constants._override.get())
    done.set()
    return None
plugin._fetch_and_cache_latest = fetch
token = set_hermes_home_override(startup)
try:
    check_for_update()
    assert done.wait(3)
    assert seen == [startup]
finally:
    reset_hermes_home_override(token)
original_resolver = hermes_constants.get_hermes_home
def broken_resolver(): raise RuntimeError('unavailable')
hermes_constants.get_hermes_home = broken_resolver
try:
    assert 'profile' in ctx.command('status').lower()
finally:
    hermes_constants.get_hermes_home = original_resolver
'''
    subprocess.run([sys.executable, '-c', script], env=env, check=True)


def test_real_hermes_context_override_when_available(tmp_path):
    source = Path('/opt/hermes')
    if not (source / 'hermes_constants.py').exists():
        pytest.skip('Hermes source is not available')
    env = os.environ.copy()
    env.update(HOME=str(tmp_path / 'home'), HERMES_HOME=str(tmp_path / 'startup'),
               PYTHONPATH=os.pathsep.join([str(source), str(Path(__file__).resolve().parents[1])]))
    script = r'''
import os
from pathlib import Path
from hermes_constants import set_hermes_home_override, reset_hermes_home_override
import hermes_dreaming as plugin
class Context:
    def register_command(self, name, handler, **kw): self.command = handler
    def register_cli_command(self, **kw): pass
    def register_tool(self, **kw): pass
    def register_hook(self, *args): pass
plugin._check_for_update = lambda: None
ctx = Context()
plugin.register(ctx)
root = Path(os.environ['HERMES_HOME'])
assert (root / 'dreaming').is_dir()
other = root.parent / 'other'
token = set_hermes_home_override(other)
try:
    assert 'profile' in ctx.command('status').lower()
    assert not other.exists()
finally:
    reset_hermes_home_override(token)
assert 'profile' not in ctx.command('help').lower()
'''
    subprocess.run([sys.executable, '-c', script], env=env, check=True)
