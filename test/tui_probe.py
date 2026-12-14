"""Offline real-Pi TUI smoke test. Requires tmux, Pi, python3 and npm run build."""
import gzip, json, os, shlex, shutil, subprocess, sys, tempfile, threading, time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

repo = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo/'docs/research/probes'))
from local_messages import respond

calls = []
case = sys.argv[1] if len(sys.argv)>1 else 'run'
assert case in ('run','watch','switch','deny','busy')
busy_checked = threading.Event()
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_POST(self):
        raw = self.rfile.read(int(self.headers['Content-Length']))
        req = json.loads(gzip.decompress(raw) if self.headers.get('Content-Encoding')=='gzip' else raw)
        calls.append(req['messages'])
        if case=='busy' and len(calls)==2:
            time.sleep(1.8)  # worker terminates during a still-open foreground response
            if len(calls)==2: busy_checked.set()
        block = dict(type='text', text='local ack') if len(calls)>1 else dict(type='tool_use', id='toolu_run', name='lookout_run', input=dict(program='/bin/sh', args=['-c','sleep 1; echo probe-ok'],description='local probe'))
        if len(calls)==1 and case=='watch':
            block=dict(type='tool_use',id='toolu_watch',name='lookout_watch',input=dict(path='service.log',containsAny=['READY'],description='tty watch'))
        if len(calls)==1 and case=='switch':
            block['input']['args']=['-c','sleep 3; echo probe-ok']
        respond(self, req, block, len(calls))

def wait(fn, explain):
    for _ in range(100):
        if fn(): return
        time.sleep(.1)
    raise RuntimeError(explain())

with tempfile.TemporaryDirectory() as d, ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
    root=Path(d); agent=root/'agent'; agent.mkdir();work=root/'work';work.mkdir()
    (work/'service.log').write_text('READY historical\n')
    (agent/'models.json').write_text(json.dumps({'providers':{'local-probe':{'baseUrl':f'http://127.0.0.1:{server.server_port}', 'api':'anthropic-messages','apiKey':'dummy','models':[{'id':'probe','name':'probe','contextWindow':64000,'maxTokens':1024}]}}}))
    threading.Thread(target=server.serve_forever,daemon=True).start()
    env=dict(HOME=d,PATH=os.environ['PATH'],TERM='xterm-256color',SHELL='/bin/sh',PI_OFFLINE='1',PI_CODING_AGENT_DIR=str(agent),TMPDIR=d)
    mux=[shutil.which('tmux'),'-f','/dev/null','-S',str(root/'mux')]
    def tm(*args):return subprocess.run(mux+list(args),cwd=work,env=env,capture_output=True,text=True).stdout
    def screen():return tm('capture-pane','-p','-S','-100')
    cmd=[shutil.which('pi'),'--offline','--no-extensions','--no-mcp','--no-skills','--no-context-files','--no-approve','-e',str(repo/'index.ts'),'--model','local-probe/probe','--tui-mode','regular','local probe']
    try:
        tm('new-session','-d','-x','120','-y','40','exec '+shlex.join(cmd));wait(lambda:'批准 Lookout' in screen(),lambda:screen()+str(calls[-1:])[-1500:]);tm('send-keys','Escape' if case=='deny' else 'Enter')
        wait(lambda:len(calls)>=2,screen)
        receipt=json.dumps(calls[1][-1],ensure_ascii=False)
        if case=='deny':
            assert 'not_approved' in receipt,receipt
        else:
            assert ('watching' if case=='watch' else 'running') in receipt,receipt
        if case=='switch':

            wait(lambda:'local ack' in screen(),screen);tm('send-keys','-l','/new');time.sleep(.2);tm('send-keys','Enter')
            wait(lambda:'local ack' not in tm('capture-pane','-p'),screen)
            time.sleep(3.3);assert len(calls)==2,'old task woke the new session'
        elif case!='deny':
            if case=='watch':
                with (work/'service.log').open('a') as f:f.write('ignore\nREADY probe-ok\n')
            wait(lambda:len(calls)>=3,lambda:screen()+str(calls[-1:])[-1800:]);latest=json.dumps(calls[-1][-1],ensure_ascii=False)
            assert 'probe-ok' in latest and '自动任务事件' in latest and 'historical' not in latest,latest
        if case=='busy': assert busy_checked.is_set(), 'unexpected model request during active turn'
        print('PASS: real Pi TUI:',case)
    finally: tm('kill-server');server.shutdown()
