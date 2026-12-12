"""Dreaming cron installation uses Hermes' real scheduler store."""
import os, subprocess, sys
import pytest

@pytest.mark.parametrize('surface', ['direct','cli','slash'])
def test_installation_is_idempotent_in_real_cron_store(tmp_path, surface):
    script = r'''import os
from cron import jobs
from hermes_dreaming.commands.install_cron import handle
first=handle('0 3 * * *')
second=handle('0 3 * * *')
assert 'Installed' in first, first
assert 'Already installed' in second, second
assert len([j for j in jobs.list_jobs(include_disabled=True) if j['name']=='hermes-dreaming']) == 1
job=jobs.list_jobs(include_disabled=True)[0]
assert 'dreaming_start_run' in job['prompt']
assert job['enabled_toolsets'] == ['dreaming']
assert 'Start a live Dreaming cycle' in job['prompt']
assert 'isolated synthetic data' not in job['prompt']
'''
    env=os.environ.copy(); env.update(HOME=str(tmp_path), HERMES_HOME=str(tmp_path/'hermes'))
    subprocess.run([sys.executable,'-c',script],env=env,check=True,capture_output=True,text=True,timeout=60)

def test_cron_prompt_explicitly_starts_run():
    from hermes_dreaming.commands.install_cron import _PROMPT
    assert 'dreaming_start_run(dry_run=false)' in _PROMPT
    assert 'run_id' in _PROMPT
