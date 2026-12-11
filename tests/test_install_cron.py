"""Experimental cron installation must fail closed."""
import os
import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest

from hermes_dreaming.commands.install_cron import handle


@pytest.mark.parametrize("schedule", [None, "0 3 * * *", "--force"])
def test_install_cron_is_disabled_without_touching_scheduler(schedule):
    mock_cron = MagicMock()
    mock_cron.list_jobs.return_value = []
    with patch.dict("sys.modules", {"cron.jobs": mock_cron}):
        result = handle(schedule=schedule)
    assert "disabled" in result.lower()
    assert "existing" in result.lower()
    mock_cron.create_job.assert_not_called()
    mock_cron.list_jobs.assert_not_called()


@pytest.mark.parametrize("surface", ["direct", "cli", "slash"])
@pytest.mark.parametrize("existing", [False, True])
def test_real_cron_store_unchanged_across_entrypoints(tmp_path, surface, existing):
    script = r'''
import argparse, os
from pathlib import Path
from unittest.mock import MagicMock, patch
from cron import jobs
import hermes_dreaming as plugin
from hermes_dreaming.commands.install_cron import handle

if os.environ['EXISTING'] == '1':
    jobs.create_job(prompt='synthetic existing job', schedule='0 3 * * *', name='hermes-dreaming', deliver='local')
store = Path(os.environ['HERMES_HOME']) / 'cron' / 'jobs.json'
before = store.read_bytes() if store.exists() else None
surface = os.environ['SURFACE']
if surface == 'direct':
    result = handle(schedule='0 3 * * *')
elif surface == 'cli':
    from hermes_dreaming.cli import handle_cli
    with patch('builtins.print') as output:
        handle_cli(argparse.Namespace(dreaming_command='install-cron', schedule='0 3 * * *'))
    result = output.call_args.args[0]
else:
    ctx = MagicMock()
    with patch.object(plugin, '_check_for_update'):
        plugin.register(ctx)
    handler = ctx.register_command.call_args.kwargs['handler']
    result = handler('install-cron 0 3 * * *')
assert 'disabled' in result.lower(), result
assert (store.read_bytes() if store.exists() else None) == before
assert len(jobs.list_jobs(include_disabled=True)) == int(os.environ['EXISTING'])
'''
    env = os.environ.copy()
    env.update(HOME=str(tmp_path), HERMES_HOME=str(tmp_path / "hermes"),
               SURFACE=surface, EXISTING=str(int(existing)))
    subprocess.run([sys.executable, "-c", script], env=env, check=True,
                   capture_output=True, text=True, timeout=30)
