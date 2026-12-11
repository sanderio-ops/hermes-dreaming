"""Run identifiers bind write requests to the invocation that created them."""
import os
import subprocess
import sys
import pytest


def test_prompt_exposes_invocation_id(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), HERMES_HOME=str(tmp_path / 'profile'))
    subprocess.run([sys.executable, '-c', '''
from hermes_dreaming import state, orchestration
prompt = orchestration.build(dry_run=True, owner_session_id='owner')
run_id = state.read()['current_run']['id']
assert run_id in prompt
assert 'run_id' in prompt
'''], env=env, check=True)


def test_dedicated_start_tool_returns_bound_id_and_prompt(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), HERMES_HOME=str(tmp_path / 'profile'))
    subprocess.run([sys.executable, '-c', '''
from hermes_dreaming import state
from hermes_dreaming.tools.start_run import handler
result = handler({'dry_run': True, 'instructions': 'synthetic'}, session_id='runtime-session')
assert result['run_id'] == state.read()['current_run']['id']
assert state.read()['current_run']['owner_session_id'] == 'runtime-session'
assert result['dry_run'] is True and result['run_id'] in result['prompt']
assert 'Light Sleep' in result['prompt'] and 'dreaming_finalize_run' in result['prompt']
assert handler({'dry_run': False})['error']
'''], env=env, check=True)


@pytest.mark.parametrize('name,params', [
    ('stage_candidates', {'candidates': []}),
    ('record_decisions', {'phase': 'Deep', 'decisions': []}),
    ('apply_memory_op', {'op': 'add', 'target': 'memory', 'new_text': '- item', 'reason': 'useful', 'sources': ['s'], 'score': .99}),
    ('write_dream_report', {'section': 'Summary', 'markdown': 'stale'}),
])
def test_stale_writes_same_session_are_rejected(tmp_path, name, params):
    import json
    env = dict(os.environ, HOME=str(tmp_path), HERMES_HOME=str(tmp_path / 'profile'))
    subprocess.run([sys.executable, '-c', '''
import importlib, json, os
from pathlib import Path
from hermes_dreaming import state
name, params = json.loads(os.environ['CASE'])
module = importlib.import_module('hermes_dreaming.tools.' + name)
old = state.start_run(dry_run=False, owner_session_id='owner')
state.finish_run(old, {'success': True})
new = state.start_run(dry_run=False, owner_session_id='owner')
root = Path(os.environ['HERMES_HOME'])
def snapshot(): return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file() and not p.name.endswith('.lock')}
before = snapshot()
result = module.handler({**params, 'run_id': old}, session_id='owner')
assert result.get('error'), result
assert snapshot() == before
assert 'run_id' in module.SCHEMA['parameters']['required']
for bad_id, caller in [(None, 'owner'), ('', 'owner'), (new, 'other'), (new, None)]:
    result = module.handler({**params, 'run_id': bad_id}, session_id=caller)
    assert result.get('error'), result
    assert snapshot() == before
'''], env={**env, 'CASE': json.dumps([name, params])}, check=True)


def test_stale_finalization_same_session_is_rejected(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), HERMES_HOME=str(tmp_path / 'profile'))
    subprocess.run([sys.executable, '-c', '''
from hermes_dreaming import state
from hermes_dreaming.tools.finalize_run import handler
old = state.start_run(dry_run=True, owner_session_id='owner')
state.finish_run(old, {'success': True})
new = state.start_run(dry_run=True, owner_session_id='owner')
assert old != new
before = state.read()
result = handler({'run_id': old, 'success': True, 'dry_run': True}, session_id='owner')
assert result.get('error'), result
assert state.read() == before
for bad_id, caller in [(None, 'owner'), ('', 'owner'), (new, 'other'), (new, None)]:
    result = handler({'run_id': bad_id, 'success': True, 'dry_run': True}, session_id=caller)
    assert result.get('error'), result
    assert state.read() == before
'''], env=env, check=True)
