"""Offline CC tool-loop probe. No SDK, API key, plugin, or real model required.
Run: python3 docs/research/probes/cc_local.py Monitor   # or Bash
"""
import gzip
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import shlex
import time
import pulse_tree
from local_messages import respond

TOOL = sys.argv[1] if len(sys.argv) > 1 else 'Monitor'
assert TOOL in ('Monitor', 'Bash')
COMMAND = "printf 'out-1\\n\\nerr-1\\n' ; printf 'stderr-only\\n' >&2; sleep 1; printf 'tail-no-lf'; exit 7"
requests = 0
case = sys.argv[2] if len(sys.argv) > 2 else 'normal'
assert case in ('normal', 'stop', 'expiry', 'burst', 'transfer', 'invalid', 'tree')
assert case != 'transfer' or TOOL == 'Bash'
assert case not in ('expiry', 'burst', 'invalid') or TOOL == 'Monitor'
if case in ('stop', 'expiry'):
    COMMAND = "printf 'armed\\n'; sleep 8; printf 'too-late\\n'"
elif case == 'burst':
    COMMAND = "i=0; while [ $i -lt 500 ]; do echo event-$i; i=$((i+1)); done; sleep 1; echo end"
elif case == 'transfer':
    COMMAND = "printf 'once\\n'; sleep 2; printf 'done\\n'"
import re
seen_logs = set()


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        global requests
        body = self.rfile.read(int(self.headers['Content-Length']))
        if self.headers.get('Content-Encoding') == 'gzip':
            body = gzip.decompress(body)
        if self.path.split('?')[0] != '/v1/messages':
            self.send_error(404)
            return
        req = json.loads(body)
        requests += 1
        if requests == 1:
            names = [x['name'] for x in req['tools']]
            print('offered:', names, flush=True)
            print('schema:', next((x['input_schema'] for x in req['tools'] if x['name'] == TOOL), None))
            args = {'command': COMMAND, 'description': 'lookout local probe'}
            if TOOL == 'Monitor':
                args.update(timeout_ms=1000 if case == 'expiry' else 5000)
                if case == 'invalid':
                    args['ws'] = {'url': 'wss://example.invalid'}
            elif case == 'transfer':
                args.update(timeout=1000)
            else:
                args.update(run_in_background=True)
            block = dict(type='tool_use', id='toolu_local', name=TOOL, input=args)
        else:
            print('model input:', json.dumps(req['messages'][-1], ensure_ascii=False)[:3500], flush=True)
            block = dict(type='text', text='local ack')
            last = json.dumps(req['messages'][-1])
            if case == 'burst':
                hits = set(map(int, re.findall(r'event-(\d+)', last)))
                if hits:
                    print('burst unique ids:', len(hits), 'min/max:', min(hits), max(hits))
            for path in re.findall(r'(/private/tmp/[^<> "\\\\]+?\.output)', last):
                if path not in seen_logs and Path(path).is_file() and '<status>' in last:
                    print('terminal output file:', repr(Path(path).read_bytes()[:500]))
                    seen_logs.add(path)
            if case == 'tree' and requests == 2:
                deadline = time.monotonic() + 2
                while min(pulse_tree.counts(root).values()) < 2 and time.monotonic() < deadline:
                    time.sleep(.05)
                print('before stop:', pulse_tree.counts(root), {p.stem: p.read_text() for p in root.glob('*.ids')})
                if min(pulse_tree.counts(root).values()) < 2:
                    raise RuntimeError('missing pre-stop heartbeat')
            if case == 'tree' and 'Successfully stopped task' in last:
                first = pulse_tree.counts(root); time.sleep(1)
                print('after stop, CC still active:', first, '->', pulse_tree.counts(root))
                ids = [p.read_text().split()[0].split('=')[1] for p in root.glob('*.ids')]
                snapshot = subprocess.run(['ps', '-p', ','.join(ids), '-o', 'pid=,ppid=,pgid=,stat=,comm='], capture_output=True, text=True)
                print('recorded PIDs after stop:', snapshot.stdout.strip())
            if case in ('stop', 'tree') and requests == 2:
                match = re.search(r'(?:task |ID: )([a-z0-9]+)', last)
                if match:
                    block = dict(type='tool_use', id='toolu_stop', name='TaskStop', input={'task_id': match[1]})
        respond(self, req, block, requests)


with tempfile.TemporaryDirectory() as home, ThreadingHTTPServer(('127.0.0.1', 0), Stub) as server:
    Thread(target=server.serve_forever, daemon=True).start()
    env = dict(PATH=os.environ['PATH'], HOME=home, TMPDIR=home, CLAUDE_CONFIG_DIR=home,
               ANTHROPIC_BASE_URL=f'http://127.0.0.1:{server.server_port}', ANTHROPIC_API_KEY='local-stub',
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1', DISABLE_AUTOUPDATER='1',
               CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS='10000', SHELL='/bin/bash')
    cmd = [shutil.which('claude'), '-p', '--model', 'sonnet', '--setting-sources', '', '--strict-mcp-config',
           '--no-session-persistence', '--tools', TOOL, '--allowedTools', TOOL, '--verbose', '--output-format', 'stream-json', '--', 'local probe']
    if case in ('stop', 'tree'):
        cmd = [x + ',TaskStop' if x == TOOL else x for x in cmd]
    service = None
    if case == 'tree':
        root = Path(home).resolve()
        service = pulse_tree.launch(root, 'service', separate=True)
        COMMAND = shlex.join([sys.executable, str(Path(pulse_tree.__file__).resolve()), str(root), 'observer'])
    try:
        p = subprocess.run(cmd, env=env, cwd=home, capture_output=True, text=True, timeout=40)
        if service:
            first = pulse_tree.counts(root); time.sleep(.7)
            print('after CC exit:', first, '->', pulse_tree.counts(root))
    finally:
        if service:
            (root / 'finish').touch()
            service.wait(timeout=2)
    for line in p.stdout.splitlines():
        e = json.loads(line)
        print('host:', e['type'], e.get('subtype', ''), {k: e[k] for k in ('task_id', 'status', 'summary', 'tasks', 'result') if k in e})
    for log in Path(home).rglob('*.output'):
        print('output:', log.name, repr(log.read_bytes()[:500]))
    if p.stderr:
        print(p.stderr[:1000], file=sys.stderr)
    sys.exit(p.returncode or int(requests < 2))
