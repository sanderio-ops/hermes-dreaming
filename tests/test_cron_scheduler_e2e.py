"""Execute a real Hermes cron job through the Dreaming tools on loopback only."""
import os
import subprocess
from pathlib import Path


SCRIPT = r'''
import json, os, threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
root = Path(os.environ['HOME'])
profile = Path(os.environ['HERMES_HOME']); profile.mkdir(parents=True)
(profile / 'config.yaml').write_text('model:\n  default: fake\nplugins:\n  enabled:\n    - hermes-dreaming\ntools:\n  tool_search:\n    enabled: off\n')
(profile / 'memories').mkdir()
(profile / 'memories' / 'MEMORY.md').write_text('Synthetic memory.\n')
(profile / 'memories' / 'USER.md').write_text('Synthetic user.\n')
import hermes_dreaming as dreaming
dreaming._check_for_update = lambda: None
from hermes_cli.plugins import discover_plugins, get_plugin_toolsets
discover_plugins()
assert any(name == 'dreaming' for name, *_ in get_plugin_toolsets())
from cron import jobs, scheduler
from hermes_dreaming.commands.install_cron import handle
installed = handle('0 3 * * *')
assert 'Installed' in installed, installed
assert 'Already installed' in handle('0 3 * * *')
matching = [j for j in jobs.list_jobs(include_disabled=True) if j['name'] == 'hermes-dreaming']
assert len(matching) == 1, matching
job = matching[0]
run_id = None
calls = []
class Provider(BaseHTTPRequestHandler):
 def log_message(self, *args): pass
 def do_POST(self):
  global run_id
  req = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
  if 'messages' not in req:
   data=b'{}'; self.send_response(200); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data); return
  names = {t['function']['name'] for t in req.get('tools',[]) if t.get('type')=='function'}
  assert {'dreaming_start_run','dreaming_get_state','dreaming_apply_memory_op','dreaming_finalize_run'} <= names, names
  tool_msgs = [m for m in req['messages'] if m.get('role') == 'tool']
  if not tool_msgs:
   name,args='dreaming_start_run',{'dry_run':False}
  else:
   previous=json.loads(tool_msgs[-1]['content']); calls.append(previous)
   step=len(tool_msgs)
   if step == 1:
    assert previous.get('run_id'), previous
    run_id=previous['run_id']; name,args='dreaming_get_state',{'run_id':run_id}
   elif step == 2:
    snapshot=previous.get('memory_md', {})
    assert snapshot.get('target_hash') and snapshot.get('target_exists') is True, previous
    name,args='dreaming_apply_memory_op',{'run_id':run_id,'op':'add','target':'memory','target_hash':snapshot['target_hash'],'target_exists':snapshot['target_exists'],'new_text':'- Synthetic cron integration fact.','reason':'Verify scheduler mutation.','sources':['synthetic-test'],'score':0.99}
   elif step == 3:
    assert previous.get('applied') is True, previous
    name,args='dreaming_finalize_run',{'run_id':run_id,'success':True,'dry_run':False,'changes_applied':1,'candidates_staged':1,'candidates_rejected':0}
   else:
    assert previous.get('finalized') is True, previous
    msg={'role':'assistant','content':'Cron Dreaming cycle complete.'}
    data=json.dumps({'id':'fake','object':'chat.completion','created':1,'model':'fake','choices':[{'index':0,'message':msg,'finish_reason':'stop'}],'usage':{'prompt_tokens':1,'completion_tokens':1,'total_tokens':2}}).encode()
    self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data); return
  assert name in names, name
  msg={'role':'assistant','content':None,'tool_calls':[{'id':'cron'+str(len(tool_msgs)),'type':'function','function':{'name':name,'arguments':json.dumps(args)}}]}
  data=json.dumps({'id':'fake','object':'chat.completion','created':1,'model':'fake','choices':[{'index':0,'message':msg,'finish_reason':'tool_calls'}],'usage':{'prompt_tokens':1,'completion_tokens':1,'total_tokens':2}}).encode()
  if req.get('stream'):
   delta=dict(msg); delta.pop('role',None)
   if 'tool_calls' in delta: delta['tool_calls'][0]['index']=0
   event={'id':'fake','object':'chat.completion.chunk','created':1,'model':'fake','choices':[{'index':0,'delta':delta,'finish_reason': 'tool_calls' if 'tool_calls' in msg else 'stop'}]}
   data=('data: '+json.dumps(event)+'\n\ndata: [DONE]\n\n').encode(); ctype='text/event-stream'
  else: ctype='application/json'
  self.send_response(200); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
server=ThreadingHTTPServer(('127.0.0.1',0),Provider); threading.Thread(target=server.serve_forever,daemon=True).start()
from gateway.session_cron import bind_execution
bind_execution(SimpleNamespace(persistence=None),'synthetic-cron-session',job['id'],None)
scheduler._resolve_cron_agent_setup=lambda *args: scheduler._CronAgentSetup(model='fake',runtime={'api_key':'fake','base_url':f'http://127.0.0.1:{server.server_port}/v1','provider':'custom','api_mode':'chat_completions'},max_iterations=20)
scheduler._open_cron_session_db=lambda job: None
try:
 result=scheduler.run_job(job)
 assert result, repr(result)
 memory=(profile/'memories'/'MEMORY.md').read_text()
 assert '- Synthetic cron integration fact.' in memory, memory
 from hermes_dreaming import state
 persisted=state.read()
 assert persisted.get('current_run') is None, persisted
 assert run_id and any(x.get('finalized') is True for x in calls), calls
 print('PASS scheduler.run_job executed start, state lookup, live memory add, and finalization; run='+run_id)
finally:
 server.shutdown(); server.server_close()
'''


def test_real_cron_scheduler_executes_dreaming_mutation_and_finalization(tmp_path):
    env = os.environ.copy()
    env.update(HOME=str(tmp_path), HERMES_HOME=str(tmp_path / '.hermes'),
               HERMES_ROOT='/opt/hermes', HERMES_SOURCE='/opt/hermes',
               DREAMING_TEST_DEPS='/opt/data/cache/scratch/dreaming-test-deps',
               PYTHONPATH=os.pathsep.join(['/opt/hermes', '/opt/hermes/.venv/lib/python3.14/site-packages', str(Path(__file__).resolve().parents[1])]))
    python = '/opt/data/cache/scratch/dreaming-test-venv/bin/python'
    result = subprocess.run([python, '-c', SCRIPT], env=env, text=True, capture_output=True, timeout=180)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    assert 'PASS scheduler.run_job' in result.stdout
