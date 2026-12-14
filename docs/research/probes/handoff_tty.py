"""Real TUI Ctrl+B/Escape probes with a local-only Messages stub. Requires tmux."""
import argparse
import gzip
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def wait(test, name, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = test()
        if value:
            return value
        time.sleep(.05)
    raise RuntimeError('timed out: ' + name)


def probe(root, case):
    work = root / 'work'; work.mkdir()
    log = work / 'heartbeats'; release = work / 'finish'
    # The launch record is append-only, so restarting the worker cannot hide a prior run.
    worker = work / 'beat.sh'
    worker.write_text('echo "start $$" >> heartbeats\necho "begin $$"\nfor ((i=1;i<=300;i++)); do echo "$$ $i" >> heartbeats; if [[ -e finish ]]; then echo "done $$"; exit 0; fi; sleep .05; done\nexit 8\n')
    receipts = []; notices = []; gate = threading.Event(); used = threading.Event()

    class Stub(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers['Content-Length']))
            if self.headers.get('Content-Encoding') == 'gzip':
                raw = gzip.decompress(raw)
            if self.path.split('?')[0] != '/v1/messages':
                self.send_error(404); return
            req = json.loads(raw)
            messages = req['messages']; last = messages[-1]['content']
            command = any(t['name'] == 'Bash' for t in req.get('tools', []))
            block = {'type': 'text', 'text': 'local ack'}
            if command and not used.is_set():
                used.set(); block = dict(type='tool_use', name='Bash', id='toolu_beat', input={'command': 'bash beat.sh', 'description': 'local heartbeat'})
            elif command and isinstance(last, list):
                for item in last:
                    if item.get('tool_use_id') == 'toolu_beat':
                        receipts.append(str(item['content']))
                        if case == 'after':
                            gate.wait(8)  # leave a real foreground model turn for Escape to interrupt
                    elif '<task-notification>' in item.get('text', ''):
                        notices.append(item['text'])
            tool = block['type'] == 'tool_use'; reason = 'tool_use' if tool else 'end_turn'
            msg = dict(type='message', id='msg_beat_' + str(time.monotonic_ns()), role='assistant', model=req['model'], content=[], stop_reason=None, stop_sequence=None, usage=dict(input_tokens=10, output_tokens=1))
            events = [('message_start', dict(message=msg)), ('content_block_start', dict(index=0, content_block=dict(block, input={}) if tool else dict(block, text=''))), ('content_block_delta', dict(index=0, delta=dict(type='input_json_delta', partial_json=json.dumps(block['input'])) if tool else dict(type='text_delta', text=block['text']))), ('content_block_stop', dict(index=0)), ('message_delta', dict(delta=dict(stop_reason=reason, stop_sequence=None), usage=msg['usage'])), ('message_stop', {})]
            if req.get('stream'):
                body = ''.join(f'event: {k}\ndata: {json.dumps(dict(v, type=k))}\n\n' for k, v in events).encode(); mime = 'text/event-stream'
            else:
                body = json.dumps(dict(msg, content=[block], stop_reason=reason)).encode(); mime = 'application/json'
            try:
                self.send_response(200); self.send_header('Content-Type', mime); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
            except (ConnectionResetError, BrokenPipeError):
                pass  # expected when the TUI interrupts a pending response

    def rows():
        return log.read_text().splitlines() if log.exists() else []

    config = dict(hasCompletedOnboarding=True, lastOnboardingVersion='2.1.341', theme='dark', projects={str(work): {'hasTrustDialogAccepted': True}})
    (root / '.claude.json').write_text(json.dumps(config))
    with ThreadingHTTPServer(('127.0.0.1', 0), Stub) as api:
        threading.Thread(target=api.serve_forever, daemon=True).start()
        env = dict(HOME=str(root), TMPDIR=str(root), CLAUDE_CONFIG_DIR=str(root), PATH=os.environ['PATH'], SHELL='/bin/bash', TERM='xterm-256color', ANTHROPIC_API_KEY='local-stub', ANTHROPIC_BASE_URL=f'http://127.0.0.1:{api.server_port}', DISABLE_AUTOUPDATER='1', CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
        tmux = [shutil.which('tmux'), '-f', '/dev/null', '-S', str(root / 'mux')]

        def mux(*args, check=True):
            return subprocess.run(tmux + list(args), cwd=work, env=env, capture_output=True, text=True, check=check).stdout

        def screen():
            return mux('capture-pane', '-p', check=False)

        try:
            cmd = [shutil.which('claude'), '--model', 'sonnet', '--strict-mcp-config', '--setting-sources', '', '--tools', 'Bash', '--allowedTools', 'Bash(bash beat.sh)', '--permission-mode', 'default']
            cmd += ['--', 'local handoff probe']
            mux('new-session', '-d', '-x', '115', '-y', '36', '-c', str(work), 'exec ' + shlex.join(cmd))
            wait(lambda: 'Do you want to use this API key?' in screen() or rows(), 'local stub approval')
            if 'Do you want to use this API key?' in screen():
                mux('send-keys', 'Up', 'Enter')
            wait(lambda: len(rows()) >= 12, 'foreground worker')
            before = rows(); print('before key:', before[0], before[-1]); assert not receipts
            if case == 'before':
                mux('send-keys', 'Escape'); time.sleep(.7); end = rows(); time.sleep(.6)
                assert rows() == end and not receipts, (rows()[-1], receipts)
                print('foreground Esc: last heartbeat', end[-1], 'no handoff receipt')
            elif case in ('adjacent', 'pending'):
                if case == 'pending':
                    mux('send-keys', 'C-b')
                    wait(lambda: 'will move to the background if it can' in screen(), 'pending banner')
                    assert not receipts, 'handoff already acknowledged'
                    mux('send-keys', 'Escape')
                else:
                    mux('send-keys', 'C-b', 'Escape')
                time.sleep(.6)
                a = rows()[-1]; time.sleep(.5); b = rows()[-1]
                print(case, 'keys:', a, '->', b, 'receipts:', receipts, 'screen:', screen().strip())
                if a != b:
                    release.touch(); wait(lambda: notices, 'completion after adjacent keys'); print('notification:', notices[-1])
            else:
                mux('send-keys', 'C-b')  # send to pane, not to the tmux prefix handler
                wait(lambda: receipts, 'Bash handoff result'); print('handoff:', receipts[0])
                m = re.search(r'(/[^\s]+/tasks/([a-z0-9]+)\.output)', receipts[0]); assert m, receipts
                output = Path(m[1]); tid = m[2]
                if case == 'after':
                    mux('send-keys', 'Escape'); wait(lambda: 'Interrupted' in screen(), 'foreground turn interrupted'); print('after Esc:', screen().strip()); gate.set()
                last = rows()[-1]; time.sleep(.5); assert last != rows()[-1]
                release.touch(); wait(lambda: output.is_file() and 'done ' in output.read_text(), 'worker finish')
                wait(lambda: any(f'<task-id>{tid}</task-id>' in n and '<status>completed</status>' in n for n in notices), 'matching completion', 8)
                seq = rows(); pid = before[0].split()[1]
                assert seq == ['start ' + pid] + [f'{pid} {i}' for i in range(1, len(seq))], seq
                data = output.read_text(); assert data.count('begin ' + pid) == 1 and data.count('done ' + pid) == 1
                print('verified:', tid, 'one PID', pid, 'contiguous ticks', len(seq)-1, 'task file:', repr(data), 'completion received')
        except Exception:
            print('last screen:', screen(), file=sys.stderr); raise
        finally:
            gate.set(); release.touch(); mux('kill-server', check=False); api.shutdown()


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__); p.add_argument('case', choices=['normal', 'before', 'after', 'adjacent', 'pending'])
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix='lookout-handoff-') as folder:
        probe(Path(folder).resolve(), args.case)
