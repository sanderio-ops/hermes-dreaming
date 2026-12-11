"""Hermes runtime seam tests; run with /opt/hermes/.venv/bin/python -m unittest.

Each case is a fresh process with a disposable HOME and HERMES_HOME, a scripted
loopback provider and synthetic state. HERMES_ROOT may override /opt/hermes;
DREAMING_TEST_DEPS can point to installed plugin dependencies. The slash host
and gateway injection are harnesses: the captured prompt and session ID are
passed to a real AIAgent explicitly, not through a full interactive surface.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HERMES = Path(os.environ.get('HERMES_ROOT', '/opt/hermes'))

SCRIPT = r'''
import asyncio, json, os, queue
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
Path(os.environ['HERMES_HOME']).mkdir(parents=True, exist_ok=True)
(Path(os.environ['HERMES_HOME']) / 'config.yaml').write_text('tools:\n  tool_search:\n    enabled: off\n')
from hermes_cli.plugins import PluginManager, PluginContext, PluginManifest
import hermes_cli.plugins as plugins
import hermes_dreaming as dreaming
from hermes_dreaming import state
from tools.registry import registry

manager = PluginManager()
plugins._plugin_manager = manager
manager._discovered = True
ctx = PluginContext(PluginManifest(name='hermes-dreaming'), manager)
# The plugin's background release check is deliberately disabled: no network.
with patch.object(dreaming, '_check_for_update'):
    dreaming.register(ctx)
assert plugins.get_plugin_command_handler('dreaming')
assert registry.get_entry('dreaming_finalize_run')
owner = 'synthetic-owner'

if os.environ['SURFACE'] == 'cli':
    from cli import HermesCLI
    host = SimpleNamespace(session_id=owner, _pending_input=queue.Queue(),
                           _agent_running=False, _clarify_callback=None)
    manager._cli_ref = host
    HermesCLI._run_plugin_slash_command(host, '/dreaming', 'review synthetic')
    prompt = host._pending_input.get_nowait()
else:
    from gateway.run_inbound_hooks import GatewayInboundHooksMixin
    from gateway.session import SessionSource
    from gateway.config import Platform, GatewayConfig
    from gateway.platforms.event import MessageEvent
    from contextlib import nullcontext
    from datetime import datetime, timezone
    source = SessionSource(platform=Platform.TELEGRAM, chat_id='synthetic-chat', user_id='synthetic-user')
    entry = SimpleNamespace(session_id=owner, session_key='synthetic-key',
                            created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc))
    messages = []
    async def lookup(key):
        assert key == 'synthetic-key'
        return entry
    # Capture the outbound message at the injection boundary, after real context dispatch.
    with patch.object(ctx, 'inject_message', side_effect=lambda text: messages.append(text) or True):
        class Host(GatewayInboundHooksMixin):
            config = GatewayConfig()
            session_store = True
            async_session_store = SimpleNamespace(lookup_by_session_key=lookup)
            def _check_slash_access(self, source, command): return None
            def _session_key_for_source(self, source): return 'synthetic-key'
            def _resident_agent_for(self, key): return None
            def _session_env_scope(self, context): return nullcontext()
            async def _run_in_executor_with_context(self, call): return call()
        host = Host()
        event = MessageEvent(text='/dreaming review synthetic', source=source)
        handled, response, command = asyncio.run(host._hm_dispatch_plugin_command(event, source, 'dreaming'))
        assert handled and command == 'dreaming'
        assert 'dry-run' in response, response
    prompt = messages[0]

current = state.read()['current_run']
assert current['owner_session_id'] == owner, current
run_id = current['id']
assert ('Invocation run_id: `' + run_id + '`') in prompt
# A local scripted OpenAI-compatible provider drives the real agent tool loop.
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from run_agent import AIAgent
results = []
class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if 'messages' not in request:
            data = b'{}'
            self.send_response(200); self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)
            return
        tools = [m for m in request['messages'] if m.get('role') == 'tool']
        if not tools:
            assert any(t['function']['name'] == 'dreaming_finalize_run' for t in request.get('tools', []))
            msg = {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'test-call', 'type': 'function', 'function': {'name': 'dreaming_finalize_run', 'arguments': json.dumps({'run_id': run_id, 'success': True, 'dry_run': True})}}]}
            reason = 'tool_calls'
        else:
            results.append(json.loads(tools[-1]['content']))
            msg = {'role': 'assistant', 'content': 'Done.'}
            reason = 'stop'
        if request.get('stream'):
            delta = dict(msg); delta.pop('role', None)
            if 'tool_calls' in delta: delta['tool_calls'][0]['index'] = 0
            event = {'id':'fake', 'object':'chat.completion.chunk', 'created':1, 'model':'fake', 'choices':[{'index':0,'delta':delta,'finish_reason':reason}]}
            data = ('data: ' + json.dumps(event) + '\n\ndata: [DONE]\n\n').encode()
            ctype = 'text/event-stream'
        else:
            data = json.dumps({'id':'fake', 'object':'chat.completion', 'created':1, 'model':'fake', 'choices':[{'index':0,'message':msg,'finish_reason':reason}], 'usage':{'prompt_tokens':1,'completion_tokens':1,'total_tokens':2}}).encode()
            ctype = 'application/json'
        self.send_response(200); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
threading.Thread(target=server.serve_forever, daemon=True).start()
try:
    agent = AIAgent(base_url=f'http://127.0.0.1:{server.server_port}/v1', api_key='fake', provider='custom', api_mode='chat_completions', model='fake', enabled_toolsets=['dreaming'], session_id=owner, max_iterations=4, quiet_mode=True, skip_memory=True, skip_context_files=True, skip_background_review=True)
    agent.run_conversation(prompt)
    assert results and results[-1].get('finalized') is True, results
    assert results[-1].get('run_id') == run_id, results
    assert not state.read().get('current_run')
    old_id = run_id
    new_id = state.start_run(dry_run=True, owner_session_id=owner)
    assert new_id != old_id
    before = state.read()
    results.clear()
    agent.run_conversation('Synthetic stale invocation test')
    assert results and results[-1].get('error'), results
    assert state.read() == before
    run_id = new_id
    results.clear()
    agent.run_conversation('Synthetic current invocation test')
    assert results and results[-1].get('finalized') is True, results
    assert results[-1].get('run_id') == new_id, results
    assert not state.read().get('current_run')
finally:
    server.shutdown(); server.server_close()
print('PASS', os.environ['SURFACE'], 'real agent loop rejected stale same-session run and finalized current invocation')
'''


class HermesDispatchIntegration(unittest.TestCase):
    def run_surface(self, surface):
        with tempfile.TemporaryDirectory(prefix='dreaming-dispatch-') as tmp:
            env = {'HOME': tmp, 'HERMES_HOME': str(Path(tmp) / 'profile'),
                   'PATH': os.defpath, 'PYTHONPATH': os.pathsep.join(filter(None, (str(ROOT), str(HERMES), os.environ.get('DREAMING_TEST_DEPS')))),
                   'SURFACE': surface, 'NO_COLOR': '1'}
            result = subprocess.run([str(HERMES / '.venv/bin/python'), '-c', SCRIPT],
                                    cwd=tmp, env=env, text=True, capture_output=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + '\n' + result.stderr)
            self.assertIn('PASS ' + surface, result.stdout)

    def test_cli(self):
        self.run_surface('cli')

    def test_gateway(self):
        self.run_surface('gateway')


if __name__ == '__main__':
    unittest.main()
