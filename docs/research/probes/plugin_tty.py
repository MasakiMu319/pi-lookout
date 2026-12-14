"""Exercise an isolated interactive Claude CLI; requires tmux. No real API endpoint."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import time


def main(root):
    plugin = root / 'plugin'
    (plugin / '.claude-plugin').mkdir(parents=True)
    work = root / 'workspace'
    work.mkdir()
    data = root / 'ticks'
    watcher = root / 'watch.sh'
    watcher.write_text('echo "start $$ $PWD" >> "$1"\nfor ((i=0;i<300;i++)); do echo "tick $$" >> "$1"; sleep .1; done\n')
    watch = shlex.join(['/bin/bash', str(watcher), str(data)])
    manifest = plugin / '.claude-plugin/plugin.json'
    entry = {'name': 'ticker', 'description': 'local ticker', 'command': watch}
    spec = {'name': 'lookout-probe', 'experimental': {'monitors': [entry]}}
    manifest.write_text(json.dumps(spec))
    (root / '.claude.json').write_text(json.dumps({'hasCompletedOnboarding': True, 'lastOnboardingVersion': '2.1.341', 'theme': 'dark', 'projects': {str(work): {'hasTrustDialogAccepted': True}}}))
    env = dict(HOME=str(root), CLAUDE_CONFIG_DIR=str(root), PATH=os.environ['PATH'], SHELL='/bin/bash', TERM='xterm-256color', ANTHROPIC_API_KEY='local-stub', ANTHROPIC_BASE_URL='http://127.0.0.1:1', DISABLE_AUTOUPDATER='1', CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
    env['TMPDIR'] = str(root)
    prefix = [shutil.which('tmux'), '-f', '/dev/null', '-S', str(root / 'mux')]

    def mux(*args, check=True):
        return subprocess.run(prefix + list(args), cwd=work, env=env, text=True, capture_output=True, check=check).stdout

    def panel():
        return mux('capture-pane', '-p').strip()

    def lines():
        return data.read_text().splitlines() if data.exists() else []

    def summary(label):
        print(label, 'lines', len(lines()), 'launches', [x for x in lines() if x.startswith('start ')])

    cli = [shutil.which('claude'), '--plugin-dir', str(plugin), '--strict-mcp-config', '--setting-sources', '']
    try:
        mux('new-session', '-d', '-x', '110', '-y', '32', '-c', str(work), 'exec ' + shlex.join(cli))
        for _ in range(24):
            time.sleep(.25)
            screen = panel()
            if lines() and ('❯' in screen or 'shortcuts' in screen):
                break
            if 'trust this folder' in screen.lower() or 'use this api key' in screen.lower():
                mux('send-keys', 'Enter')
        print(panel()); summary('startup')
        if not lines():
            raise RuntimeError('startup heartbeat absent')
        second = root / 'second'
        spec['experimental']['monitors'].append(dict(entry, name='second', command=shlex.join(['/bin/bash', str(watcher), str(second)])))
        manifest.write_text(json.dumps(spec))
        mux('send-keys', '-l', '/reload-plugins'); time.sleep(.2); mux('send-keys', 'Enter')
        time.sleep(2); print(panel()); summary('reload')
        if 'Reloaded: 1 plugin' not in panel():
            raise RuntimeError('reload was not acknowledged')
        print('added on reload:', second.read_text().splitlines()[:2] if second.exists() else 'not started')
        if not second.exists() or second.stat().st_size == 0:
            raise RuntimeError('new declaration not armed')
        before = len(lines()); time.sleep(.5)
        if len(lines()) == before or sum(x.startswith('start ') for x in lines()) != 1:
            raise RuntimeError('expected one live instance')
        # Remove a declaration, not the plugin: does reload reconcile live processes?
        spec['experimental']['monitors'].pop(0)
        manifest.write_text(json.dumps(spec))
        mux('send-keys', '-l', '/reload-plugins'); time.sleep(.2); mux('send-keys', 'Enter')
        time.sleep(1); print(panel()); before = len(lines()); time.sleep(.5)
        print('removed declaration ticks:', before, '->', len(lines()))
        mux('send-keys', '-l', '/exit'); time.sleep(.2); mux('send-keys', 'Enter')
        for _ in range(30):
            if subprocess.run(prefix + ['has-session'], env=env, capture_output=True).returncode:
                break
            time.sleep(.1)
        else:
            raise RuntimeError('interactive exit not observed: ' + panel())
        before = len(lines()); time.sleep(.7); summary('after exit')
        if second.exists():
            size = second.stat().st_size; time.sleep(.5)
            print('new monitor after exit:', size, '->', second.stat().st_size)
            if size != second.stat().st_size:
                raise RuntimeError('new monitor heartbeat continued')
        if len(lines()) != before:
            raise RuntimeError('heartbeat continued after exit')
    finally:
        mux('kill-server', check=False)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lookout-tty-') as d:
        main(Path(d).resolve())
