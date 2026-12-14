"""TaskStop identity controls, using only tasks created in a temporary workspace."""
import argparse
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

from local_messages import respond


def session(home, tools, decide):
    failures = []
    sid = str(uuid.uuid4())

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path.split('?')[0] != '/v1/messages':
                self.send_error(404); return
            body = self.rfile.read(int(self.headers['Content-Length']))
            if self.headers.get('Content-Encoding') == 'gzip':
                body = gzip.decompress(body)
            req = json.loads(body)
            try:
                block = decide(req['messages'][-1]['content'])
            except Exception as exc:
                failures.append(exc); block = None
            respond(self, req, block or dict(type='text', text='local ack'), time.monotonic_ns())

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = dict(PATH=os.environ['PATH'], HOME=str(home), TMPDIR=str(home), CLAUDE_CONFIG_DIR=str(home),
                   SHELL='/bin/bash', ANTHROPIC_API_KEY='local-stub', CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1',
                   DISABLE_AUTOUPDATER='1', ANTHROPIC_BASE_URL=f'http://127.0.0.1:{server.server_port}')
        if (home / 'bin/ps').exists():
            env['PATH'] = str(home / 'bin') + os.pathsep + env['PATH']
        cmd = [shutil.which('claude'), '-p', '--model', 'sonnet', '--session-id', sid, '--strict-mcp-config',
               '--setting-sources', '', '--no-session-persistence', '--tools', tools, '--allowedTools', tools,
               '--verbose', '--output-format', 'stream-json', '--', 'identity probe']
        try:
            p = subprocess.run(cmd, cwd=home, env=env, text=True, capture_output=True, timeout=35)
        finally:
            server.shutdown()
        if failures:
            raise failures[0]
        if p.returncode:
            raise RuntimeError(p.stderr or p.stdout[-1000:])
        events = [json.loads(line) for line in p.stdout.splitlines()]
        return [(e['task_id'], e['status']) for e in events if e.get('subtype') == 'task_notification']


def probe(home, tool, observe_ps):
    def mark(label):
        if observe_ps:
            with (home / 'ps.log').open('a') as f:
                print('---', label, file=f)

    if observe_ps:
        # Observe argv only; execute the system utility without changing its stdout/status.
        (home / 'bin').mkdir()
        wrapper = home / 'bin/ps'
        wrapper.write_text('#!/bin/sh\nprintf "ppid=%s argv=%s\\n" "$PPID" "$*" >> "$HOME/ps.log"\nexec /bin/ps "$@"\n')
        wrapper.chmod(0o700)
        mark('session start')
    # Identical command AND description on both launches; sentinel only controls whether the first exits.
    calibration = 'ps -p $$ -o pid= >/dev/null\n' if observe_ps else ''
    (home / 'worker.sh').write_text(calibration + 'if [[ ! -e first ]]; then touch first; sleep .4; exit 0; fi\n'
                                   'for ((i=0;i<400;i++)); do printf . >> live; sleep .05; done\n')
    ticks = home / 'live'
    state = {}; observed = {}

    def call(tag, name, **args):
        return dict(type='tool_use', id='toolu_' + tag, name=name, input=args)

    def start(tag):
        options = dict(run_in_background=True) if tool == 'Bash' else dict(timeout_ms=20000)
        return call(tag, tool, command='bash worker.sh', description='identical job', **options)

    def stop(tag, task):
        return call(tag, 'TaskStop', task_id=task)

    def capture(tag, item):
        content = str(item['content']); error = bool(item.get('is_error', False))
        print(tag, 'is_error:', error, content, flush=True)
        observed[tag] = error
        return content

    def growth(tag):
        a = ticks.stat().st_size; time.sleep(.3); b = ticks.stat().st_size
        print(tag, 'heartbeat', a, '->', b, flush=True)
        assert b > a, 'current task did not keep running'
        mark(tag)

    def other(content):
        if 'foreign_sent' not in state:
            state['foreign_sent'] = True
            return stop('foreign', state['new'])
        for item in content:
            if isinstance(item, dict) and item.get('tool_use_id') == 'toolu_foreign':
                capture('foreign', item)

    def owner(content):
        if 'started' not in state:
            state['started'] = True
            return start('old')
        for item in content:
            if not isinstance(item, dict):
                continue
            tag = item.get('tool_use_id', '').removeprefix('toolu_')
            if tag in ('old', 'new'):
                msg = capture(tag, item)
                state[tag] = re.search(r'(?:ID: |task )([a-z0-9]+)', msg)[1]
            if tag == 'new':
                assert state['old'] != state['new']
                end = time.monotonic() + 2
                while not ticks.exists() and time.monotonic() < end:
                    time.sleep(.02)
                growth('before stale stop')
                return stop('stale', state['old'])
            if tag == 'stale':
                capture(tag, item); growth('after stale stop')
                session(home, 'TaskStop', other)
                growth('after foreign stop')
                return stop('current', state['new'])
            if tag == 'current':
                capture(tag, item)
                mark('owner stop returned')
                return stop('repeat', state['new'])
            if tag == 'repeat':
                capture(tag, item); time.sleep(.3)
                a = ticks.stat().st_size; time.sleep(.4); b = ticks.stat().st_size
                print('after owner stop heartbeat', a, '->', b); assert a == b
            notice = item.get('text', '')
            if ('old' in state and f"<task-id>{state['old']}</task-id>" in notice
                    and '<status>completed</status>' in notice and 'second_sent' not in state):
                state['second_sent'] = True
                return start('new')

    terms = session(home, tool + ',TaskStop', owner)
    print('owner SDK terminal records:', terms)
    if observe_ps:
        print('PATH-resolved ps trace (not a system-wide syscall trace):\n' + (home / 'ps.log').read_text())
        assert (home / 'ps.log').read_text().count(' -o pid=') >= 2, 'missing ps positive controls'
    assert observed == dict(old=False, new=False, stale=True, foreign=True, current=False, repeat=True), observed
    assert terms == [(state['old'], 'completed'), (state['new'], 'stopped')], terms


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('tool', choices=['Bash', 'Monitor'])
    parser.add_argument('--observe-ps', action='store_true')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='lookout-ids-') as d:
        probe(Path(d).resolve(), args.tool, args.observe_ps)
