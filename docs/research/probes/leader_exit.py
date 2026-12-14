"""macOS only: compare wrapper exit, worker exit and CC's task completion.
Usage: python3 -B leader_exit.py Bash inherit   # or Monitor / private
"""
import argparse
from contextlib import closing
import stat
import json
import os
from pathlib import Path
import re
import select
import shlex
import subprocess
import sys
import tempfile
import threading
import time

from stop_identity import session


def wait_for(predicate, label, seconds=5):
    end = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > end:
            raise RuntimeError('timed out: ' + label)
        time.sleep(.01)


def child(root):
    fd = os.fstat(1)
    (root / 'stdout.json').write_text(json.dumps([stat.filemode(fd.st_mode), fd.st_dev, fd.st_ino]))
    with (root / 'beats').open('w', buffering=1) as f:
        for i in range(14 if (root / 'joined').exists() else 100):  # finite even on failure
            print(i, os.getpid(), os.getppid(), file=f)
            if (root / 'finish').exists():
                break
            time.sleep(.05)
        print('natural', file=f)
    print('child output at EOF', flush=True)
    if (root / 'joined').exists():
        sys.exit(7)  # deliberate failing worker in the wait/propagate control


def launcher(root, mode):
    cmd = [sys.executable, '-B', str(Path(__file__).resolve()), 'child', str(root)]
    target = subprocess.DEVNULL if mode == 'private' else None
    p = subprocess.Popen(cmd, stdout=target, stderr=target)
    tmp = root / 'ids.tmp'; tmp.write_text(json.dumps([os.getpid(), p.pid])); tmp.rename(root / 'ids')
    wait_for(lambda: (root / 'release-parent').exists(), 'kernel observers armed')
    if mode == 'join':
        sys.exit(p.wait(timeout=5))
    print('launcher exiting', flush=True)


def probe(root, tool, mode, stop_after):
    if mode == 'join':
        (root / 'joined').touch()
    clock = time.monotonic(); log_lock = threading.Lock(); seen = {}; errors = []
    def record(label, *detail):
        with log_lock:
            seen[label] = time.monotonic() - clock
            print(f'{seen[label]:6.3f}s', label, *detail, flush=True)

    def sample():
        beats = root / 'beats'
        return beats.read_text().splitlines()[-1:] if beats.exists() else []

    def observe():
        try:
            wait_for(lambda: (root / 'ids').exists() and sample(), 'initial heartbeat')
            pids = dict(zip(json.loads((root / 'ids').read_text()), ['launcher exit', 'child exit']))
            with closing(select.kqueue()) as kq:
                changes = [select.kevent(pid, filter=select.KQ_FILTER_PROC,
                                         flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                         fflags=select.KQ_NOTE_EXIT) for pid in pids]
                kq.control(changes, 0, 0)
                record('armed', list(pids), sample()); (root / 'release-parent').touch()
                while pids:
                    events = kq.control(None, len(pids), 9)
                    if not events:
                        raise RuntimeError('missing kernel exit: ' + str(pids))
                    for ev in events:
                        assert ev.fflags & select.KQ_NOTE_EXIT and not ev.flags & select.KQ_EV_ERROR, ev
                        record(pids.pop(ev.ident), ev.ident, sample())
        except Exception as exc:
            errors.append(exc); (root / 'release-parent').touch()

    thread = threading.Thread(target=observe); thread.start()
    calls = []; tid = None; output = None; stop_result = None
    cmd = shlex.join([sys.executable, '-B', str(Path(__file__).resolve()), 'launcher', str(root), mode])
    def decide(content):
        nonlocal tid, output, stop_result
        if not calls:
            calls.append(True)
            options = {'run_in_background': True} if tool == 'Bash' else {'timeout_ms': 15000}
            return dict(type='tool_use', name=tool, id='toolu_leader', input=dict(command=cmd, description='finite two-process job', **options))
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get('tool_use_id') == 'toolu_leader':
                tid = re.search(r'(?:ID: |task )([a-z0-9]+)', block['content'])[1]
            if block.get('tool_use_id') == 'toolu_stale':
                stop_result = block
                record('stop result', block.get('is_error'), block['content'], sample())
            text = block.get('text', '')
            if '<status>' in text and tid and f'<task-id>{tid}</task-id>' in text:
                record('model terminal', re.search(r'<status>(.*?)</status>', text)[1], sample())
                # Hold CC open, separating any task cleanup from teardown of its host.
                time.sleep(.45); record('owner still open', sample())
                file = re.search(r'<output-file>(.*?)</output-file>', text)
                if file:
                    output = Path(file[1]); print('terminal log:', repr(output.read_bytes()[:500]), flush=True)
                    kind, dev, ino = json.loads((root / 'stdout.json').read_text())
                    dst = output.stat(); print('child stdout mode:', kind, 'same file as task log:', (dev, ino) == (dst.st_dev, dst.st_ino))
                if stop_after and not stop_result:
                    return dict(type='tool_use', name='TaskStop', id='toolu_stale', input=dict(task_id=tid))
    try:
        terms = session(root, tool + (',TaskStop' if stop_after else ''), decide)
        record('owner returned', terms, sample()); time.sleep(.5); record('after return', sample())
    finally:
        (root / 'finish').touch(); thread.join(12)
    if errors:
        raise errors[0]
    assert not thread.is_alive() and {'armed', 'launcher exit', 'child exit', 'model terminal'} <= seen.keys()
    status = 'failed' if mode == 'join' else 'completed'
    assert terms == [(tid, status)], terms
    if stop_after:
        assert stop_result and stop_result.get('is_error'), stop_result
    if mode == 'join':
        assert seen['child exit'] < seen['model terminal']
    else:
        assert seen['after return'] < seen['child exit'] and sample() == ['natural']
    print('log after both exits:', repr(output.read_bytes()[:500]) if output and output.exists() else 'unavailable')


if __name__ == '__main__':
    if sys.argv[1:2] == ['child']:
        child(Path(sys.argv[2]))
    elif sys.argv[1:2] == ['launcher']:
        launcher(Path(sys.argv[2]), sys.argv[3])
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('tool', choices=['Bash', 'Monitor']); parser.add_argument('mode', choices=['inherit', 'private', 'join'])
        parser.add_argument('--stop-after', action='store_true', help='try TaskStop on the just-reported terminal ID')
        args = parser.parse_args()
        with tempfile.TemporaryDirectory(prefix='lookout-leader-') as d:
            probe(Path(d).resolve(), args.tool, args.mode, args.stop_after)
