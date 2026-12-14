"""Bounded heartbeat fixture. Run via cc_local.py Monitor tree, not standalone."""
import os
from pathlib import Path
import subprocess
import sys
import time

LABELS = ('observer', 'ordinary', 'detached', 'service')


def counts(root):
    return {label: (root / label).stat().st_size if (root / label).exists() else 0 for label in LABELS}


def launch(root, label, separate=False):
    return subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(root), label],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=separate)


if __name__ == '__main__':
    root, label = Path(sys.argv[1]), sys.argv[2]
    assert label in LABELS
    if label == 'observer':
        launch(root, 'ordinary')
        launch(root, 'detached', separate=True)
    (root / (label + '.ids')).write_text(f'pid={os.getpid()} ppid={os.getppid()} pgid={os.getpgrp()} sid={os.getsid(0)}')
    # Stop sentinel plus a lifetime bound, even if CC does not clean up.
    with (root / label).open('ab', buffering=0) as log:
        for _ in range(160):
            if not root.exists() or (root / 'finish').exists():
                break
            if label == 'observer' and not (root / 'service').exists():
                raise RuntimeError('external service missing')
            log.write(b'.'); time.sleep(.05)
