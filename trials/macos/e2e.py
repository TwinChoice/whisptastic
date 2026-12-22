"""macOS trial end to end: Claude Code behind the relay in a terminal on screen, one dictation key press, the test
sentence played into the virtual microphone, and the draft in Claude's input line. Nothing may be sent: Claude talks
to a local stand-in that counts what arrives. Usage: e2e.py OUTDIR"""
import http.server
import json
from pathlib import Path
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
HOME = Path.home()
OUT = Path(sys.argv[1]).resolve()
KEY = 'sk-ant-trial-000000000000000000000000'
requests = []


class Api(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        requests.append(f'POST {self.path}')
        self.send_error(500)

    def do_GET(self):
        requests.append(f'GET {self.path}')
        self.send_error(404)

    def log_message(self, *_):
        pass


def run(*args, **kwargs):
    return subprocess.run(args, capture_output=True, text=True, timeout=60, **kwargs).stdout


def pane():
    return run('tmux', 'capture-pane', '-p', '-t', 'trial')


def wait(what, condition, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.5)
    note(f'FAILED: no {what} within {seconds} s')
    return False


def note(text):
    print(text, flush=True)
    with open(OUT / 'e2e.txt', 'a', encoding='utf-8') as f:
        f.write(text + '\n')


def look(name):
    run('screencapture', '-x', str(OUT / f'{name}.png'))
    note(f'--- windows at {name}\n{run(str(HOME / "bin/windows")).strip()}')


def dictate(attempt, sentence):
    for marker in ('recording', 'played'):
        (HOME / marker).unlink(missing_ok=True)
    pressed = time.monotonic()
    run('tmux', 'send-keys', '-t', 'trial', 'C-M-v')
    note(f'pressed Ctrl+Alt+V, dictation {attempt}')
    time.sleep(8)
    for pid in run('pgrep', '-f', 'window.py').split()[:1]:  # where a slow start spends its time
        run('sample', pid, '3', '-file', str(OUT / f'sample-{attempt}.txt'))
    if not wait('recording', (HOME / 'recording').exists, 60):
        look(f'no-recording-{attempt}')
        return False
    note(f'window records {time.monotonic() - pressed:.1f} s after the key')
    time.sleep(1)
    look(f'window-{attempt}')  # as macOS shows the new window on its own
    run('open', '-a', 'Terminal')  # does it stay above the terminal once the terminal is used again?
    time.sleep(2)
    look(f'terminal-active-{attempt}')
    run('afplay', str(sentence))
    time.sleep(1)
    (HOME / 'played').touch()
    done = time.monotonic()
    arrived = wait('sentence in the input line', lambda: pane().lower().count('login page') >= attempt, 120)
    if arrived:
        note(f'draft in the input line {time.monotonic() - done:.1f} s after the recording ended')
    time.sleep(3)
    look(f'after-{attempt}')
    return arrived


def main():
    python = sys.executable
    for name, script in (('.local/bin/whisptastic', 'window.py'), ('bin/editor', 'editor.py')):
        target = HOME / name
        target.parent.mkdir(parents=True, exist_ok=True)
        renderer = os.environ.get('TRIAL_RENDERER')
        extra = f'export GSK_RENDERER={shlex.quote(renderer)}\n' if renderer and script == 'window.py' else ''
        target.write_text(f'#!/bin/bash\n{extra}exec {shlex.quote(python)} -B {shlex.quote(str(HERE / script))} "$@"\n')
        target.chmod(0o755)
    project = HOME / 'project'
    project.mkdir(exist_ok=True)
    (HOME / '.claude.json').write_text(json.dumps({
        'hasCompletedOnboarding': True, 'theme': 'dark', 'customApiKeyResponses': {'approved': [KEY[-20:]]},
        'projects': {str(project): {'hasTrustDialogAccepted': True}}}))
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ.update({'ANTHROPIC_API_KEY': KEY, 'ANTHROPIC_BASE_URL': f'http://127.0.0.1:{server.server_port}',
                       'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1', 'DISABLE_AUTOUPDATER': '1',
                       'TRIAL_PYTHON': python})
    (HOME / 'trial-auto').touch()
    note(f'claude {run("claude", "--version").strip()}; {run("tmux", "-V").strip()}')
    sentence = OUT / 'sentence.wav'
    run(str(HERE / 'sentence.sh'), str(sentence))
    run('tmux', 'new-session', '-d', '-s', 'trial', '-x', '100', '-y', '30', '-c', str(project),
        f'{shlex.quote(str(HERE / "claude.sh"))} 2>{shlex.quote(str(OUT / "relay-errors.txt"))}; sleep 600')
    attach = OUT.parent / 'attach.command'
    attach.write_text(f'#!/bin/bash\nexec {shutil.which("tmux")} attach -t trial\n')
    attach.chmod(0o755)
    run('open', '-a', 'Terminal', str(attach))
    ready = wait('Claude input line', lambda: '? for shortcuts' in pane() or '❯' in pane(), 90)
    time.sleep(3)
    note(f'--- terminal before the key\n{pane().rstrip()}')
    if not ready:
        look('not-ready')
        return
    for attempt in range(1, int(os.environ.get('TRIAL_DICTATIONS', '2')) + 1):  # later ones find macOS's caches filled
        if not dictate(attempt, sentence):
            break
    note(f'--- terminal at the end\n{pane().rstrip()}')
    note(f'requests to the stand-in API: {requests or "none"}')


try:
    main()
finally:
    for name in ('window.log', 'editor.log'):
        if (HOME / name).exists():
            shutil.copy(HOME / name, OUT / name)
    subprocess.run(['tmux', 'kill-server'], capture_output=True)
