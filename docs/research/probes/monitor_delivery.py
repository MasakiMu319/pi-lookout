"""Measure real CC Monitor deliveries against deterministic, bounded source bytes.
Example: python3 -B monitor_delivery.py 500 8 --batches 1
"""
import argparse
from collections import Counter
import html
import json
from pathlib import Path
import re
import shlex
import sys
import tempfile
import time

from stop_identity import session


def units(text):
    return {'points': len(text), 'utf16': len(text.encode('utf-16-le', 'surrogatepass')) // 2,
            'bytes': len(text.encode('utf-8', 'surrogatepass'))}


def emit(folder, gap_ms):
    batches = sorted(folder.glob('batch-*.bin'))
    for batch in batches:
        sys.stdout.buffer.write(batch.read_bytes()); sys.stdout.buffer.flush(); time.sleep(gap_ms / 1000)
    print('END-OF-SOURCE', flush=True)


def probe(folder, args):
    n, width = args.count, args.width
    lines = [f'L{i:04d}:' + args.fill * (width - 7) + ';' for i in range(n)]
    if args.original:
        lines = [f'event-{i}' for i in range(n)]
    lines[-1] += args.fill * args.last_extra
    src = ('\n'.join(lines + ['END-OF-SOURCE']) + '\n').encode()
    for b in range(args.batches):
        part = lines[b*n//args.batches:(b+1)*n//args.batches]
        (folder / f'batch-{b:03}.bin').write_bytes(('\n'.join(part) + '\n').encode())
    started = False; bodies = []; deliveries = []; task_id = None; disk = None
    def decide(content):
        nonlocal started, task_id, disk
        if not started:
            started = True
            command = shlex.join([sys.executable, '-B', str(Path(__file__).resolve()), 'emit', str(folder), str(args.gap_ms)])
            return dict(type='tool_use', name='Monitor', id='toolu_lines', input=dict(command=command, description='bounded framing probe', timeout_ms=20000))
        prior = len(bodies)
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get('tool_use_id') == 'toolu_lines':
                task_id = re.search(r'task ([a-z0-9]+)', block['content'])[1]
                if args.hold_ms:
                    time.sleep(args.hold_ms / 1000)  # model turn still active while the source emits
            text = block.get('text', '')
            for notice in re.findall(r'<task-notification>(.*?)</task-notification>', text, re.S):
                assert task_id and f'<task-id>{task_id}</task-id>' in notice
                bodies.extend(html.unescape(x) for x in re.findall(r'<event>(.*?)</event>', notice, re.S))
                dst = re.search(r'<output-file>(.*?)</output-file>', notice)
                if dst:
                    disk = Path(dst[1]).read_bytes()
        if prior != len(bodies):
            deliveries.append(len(bodies)-prior)
    terms = session(folder, 'Monitor', decide)
    assert terms == [(task_id, 'completed')] and disk is not None, terms
    marker = b'\n[exited with code 0]\n'
    raw = disk.removesuffix(marker)
    print('source:', units(src.decode()), 'log source bytes identical:', raw == src, 'log total:', len(disk))
    counts = Counter(line for body in bodies for line in body.split('\n'))
    full = sum(counts[line] > 0 for line in lines)
    for i, body in enumerate(bodies):
        ids = re.findall(r'event-(\d+)' if args.original else r'L(\d{4}):', body)
        print('body', i, units(body), 'ids', len(ids), (ids[:1], ids[-1:]), 'suffix', ascii(body[-90:]))
    print('full source lines delivered:', full, '/', n, 'end marker:', counts['END-OF-SOURCE'])
    print('event bodies per model request:', deliveries)
    if args.check_caps:
        def cap(s, limit, suffix):
            b = s.encode('utf-16-le', 'surrogatepass')
            return s if len(b) <= 2*limit else b[:2*limit].decode('utf-16-le', 'surrogatepass') + suffix
        expected = [cap('\n'.join(cap(line, 500, '...(truncated)') for line in lines[b*n//args.batches:(b+1)*n//args.batches]), 3000, '\n...(truncated)') for b in range(args.batches)]
        assert bodies == expected + ['END-OF-SOURCE'], 'model payload differs from expected framing/caps'
        assert raw == src, 'disk payload differs from source'
    if args.report:
        args.report.write_text(json.dumps({'source_lines': lines, 'events': bodies,
                                           'log': disk.decode(errors='replace')}, ensure_ascii=True, indent=2))
    assert counts['END-OF-SOURCE'] == 1, 'missing/duplicate sentinel; inspect full messages'


if __name__ == '__main__':
    if sys.argv[1:2] == ['emit']:
        emit(Path(sys.argv[2]), int(sys.argv[3]))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('count', type=int); parser.add_argument('width', type=int, help='code points/line, excluding LF')
        parser.add_argument('--fill', choices=['a', '界', '😀'], default='a'); parser.add_argument('--batches', type=int, default=1)
        parser.add_argument('--last-extra', type=int, choices=[0,1,2], default=0)
        parser.add_argument('--original', action='store_true', help='use event-0, event-1, … instead of fixed-width rows')
        parser.add_argument('--hold-ms', type=int, choices=range(0,5001), metavar='0..5000', default=0)
        parser.add_argument('--gap-ms', type=int, choices=range(0,1001), metavar='0..1000', default=800)
        parser.add_argument('--check-caps', action='store_true', help='assert exact payload predicted for separately delivered batches')
        parser.add_argument('--report', type=Path, help='optional JSON including complete event payloads')
        args = parser.parse_args()
        if not (1 <= args.count <= 9999 and 7 <= args.width and args.count*args.width <= 100000 and 1 <= args.batches <= min(10,args.count)):
            parser.error('invalid or unbounded fixture')
        with tempfile.TemporaryDirectory(prefix='lookout-lines-') as d:
            probe(Path(d).resolve(), args)
