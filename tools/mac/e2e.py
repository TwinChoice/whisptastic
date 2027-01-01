"""Every supported agent in Terminal on a hosted Mac: the dictation key, Space, the spoken sentence, Return, and the
words standing unsent in the agent's input. The agents talk to a local stand-in that counts what arrives.
Usage: e2e.py OUTDIR [AGENT...]"""
import http.server
import json
import os
from pathlib import Path
import shutil
import socketserver
import subprocess
import sys
import threading
import time

if os.environ.get('GITHUB_ACTIONS') != 'true':
    raise SystemExit('These checks run only on a hosted GitHub Mac.')

HOME = Path.home()
OUT = Path(sys.argv[1]).resolve()
KEY = 'sk-ant-test-000000000000000000000000'
AGENTS = {
    'claude': 'whisptastic-agent claude',
    'codex': 'codex-voice',
    'opencode': 'opencode-voice',
    'aider': 'aider-voice --no-git --model openai/gpt-4o --no-check-update --no-analytics --no-show-model-warnings '
             '--no-show-release-notes',
    'pi': 'pi',  # its extension, without the relay
    'pi-voice': 'pi-voice',
    'omp': 'omp',
    'omp-voice': 'omp-voice',
}
requests = []
failures = []


class Server(http.server.ThreadingHTTPServer):
    def server_bind(self):
        # the base class looks up the host's name, which makes macOS ask about local network access
        socketserver.TCPServer.server_bind(self)


class Api(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get('content-length') or 0)
        if b'login page' in self.rfile.read(length).lower():
            requests.append(self.path)  # the dictated words were sent
        self.send_error(500)

    def do_GET(self):
        self.send_error(404)

    def log_message(self, *_):
        pass


def run(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=60).stdout


def pane():
    return run('tmux', 'capture-pane', '-p', '-t', 'check')


def windows():
    return run(str(HOME / '.local/bin/windows')).splitlines()


def ours():
    return [line for line in windows()[1:] if '| Python |' in line]


def wait(condition, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.5)
    return False


def note(text):
    print(text, flush=True)


def check(agent, what, condition, detail=''):
    note(f'{"ok    " if condition else "FAILED"} {agent}: {what} {detail}')
    if not condition:
        failures.append(f'{agent}: {what}')
    return condition


def press(code, using=''):
    run('osascript', '-e', f'tell application "System Events" to key code {code}{using}')


def look(name):
    run('screencapture', '-x', str(OUT / f'{name}.png'))
    note(f'--- windows at {name}\n' + '\n'.join(windows()))


def stop_session():
    subprocess.run(['tmux', 'kill-session', '-t', 'check'], capture_output=True)
    run('pkill', '-f', 'start_voice.py|/voice.py')


def dictate(agent):
    project = HOME / 'project'
    run('tmux', 'new-session', '-d', '-s', 'check', '-x', '110', '-y', '32', '-c', str(project),
        f'{AGENTS[agent]} 2>{OUT / f"{agent}-errors.txt"}; echo agent ended; sleep 600')
    run('tmux', 'switch-client', '-t', 'check')
    run('open', '-a', 'Terminal')
    time.sleep(20)  # no input line looks like another agent's, so give each one the time of a cold start
    if agent == 'omp':  # leave its first-run setup
        run('tmux', 'send-keys', '-t', 'check', 'C-c')
        time.sleep(5)
    note(f'--- {agent} before the key\n{pane().rstrip()}')
    if not check(agent, 'runs', 'agent ended' not in pane()):
        look(f'{agent}-start')
        return
    run('tmux', 'send-keys', '-t', 'check', 'C-M-v')
    pressed = time.monotonic()
    if not check(agent, 'window opens on the key', wait(ours, 30), f'{time.monotonic() - pressed:.1f} s'):
        note(pane().rstrip())
        look(f'{agent}-no-window')
        return
    time.sleep(2)
    check(agent, 'window floats and has the keyboard', ours() and ours()[0].startswith('level 3 ')
          and windows()[0] == 'active Python', f'{windows()[:3]}')
    press(49)  # Space: record
    if not check(agent, 'Space records', wait(lambda: run('pgrep', '-f', 'mac/recorder record'), 15)):
        look(f'{agent}-no-recording')
        return
    run('open', '-a', 'Terminal')
    time.sleep(1)
    check(agent, 'window stays above Terminal', ours() and ours()[0].startswith('level 3 '), f'{windows()[:3]}')
    run('afplay', str(OUT / 'sentence.wav'))
    run('open', '-a', 'Python')
    run('osascript', '-e', 'tell application "System Events" to set frontmost of (first process whose name is '
        '"Python") to true')
    time.sleep(1)
    look(f'{agent}-recording')
    press(36)  # Return: recognize and hand over
    check(agent, 'words in the input line', wait(lambda: 'login page' in pane().lower(), 90))
    time.sleep(5)
    note(f'--- {agent} after\n{pane().rstrip()}')
    check(agent, 'Terminal has the keyboard again', windows()[0] == 'active Terminal', windows()[0])
    check(agent, 'window is gone', not ours())
    check(agent, 'nothing was sent', not requests, str(requests))
    look(f'{agent}-after')
    requests.clear()


def configure(port):
    project = HOME / 'project'
    project.mkdir(exist_ok=True)
    subprocess.run(['git', 'init', '-q', str(project)], check=True)
    (HOME / '.claude.json').write_text(json.dumps({
        'hasCompletedOnboarding': True, 'theme': 'dark', 'customApiKeyResponses': {'approved': [KEY[-20:]]},
        'projects': {str(project.resolve()): {'hasTrustDialogAccepted': True}}}))
    (HOME / '.codex').mkdir(mode=0o700, exist_ok=True)
    (HOME / '.codex/config.toml').write_text(
        'model_provider = "stand"\nmodel = "stand-model"\ncheck_for_update_on_startup = false\n'
        '[model_providers.stand]\nname = "stand"\n'
        f'base_url = "http://127.0.0.1:{port}/v1"\nenv_key = "OPENAI_API_KEY"\nwire_api = "responses"\n'
        f'[projects."{project.resolve()}"]\ntrust_level = "trusted"\n')
    base = f'http://127.0.0.1:{port}'
    os.environ.update({'ANTHROPIC_API_KEY': KEY, 'ANTHROPIC_BASE_URL': base, 'OPENAI_API_KEY': KEY,
                       'OPENAI_API_BASE': f'{base}/v1', 'OPENAI_BASE_URL': f'{base}/v1',
                       'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1', 'DISABLE_AUTOUPDATER': '1',
                       'PI_OFFLINE': '1', 'LANG': 'en_US.UTF-8'})


def main():
    server = Server(('127.0.0.1', 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    configure(server.server_address[1])
    run('say', '-o', str(OUT / 'sentence.wav'), '--data-format=LEI16@16000', 'Please add a test for the login page.')
    # the Terminal window that shows whichever agent is checked
    run('tmux', 'new-session', '-d', '-s', 'home', '-x', '110', '-y', '32', 'sleep 3600')
    attach = OUT.parent / 'attach.command'
    attach.write_text(f'#!/bin/bash\nexec {shutil.which("tmux")} attach -t home\n')
    attach.chmod(0o755)
    run('open', '-a', 'Terminal', str(attach))
    check('Terminal', 'attached', wait(lambda: run('tmux', 'list-clients').strip(), 30))
    for agent in sys.argv[2:] or AGENTS:
        note(f'=== {agent}')
        try:
            dictate(agent)
        except Exception as exc:  # noqa: BLE001 - one broken agent must not hide the others
            check(agent, 'check ran', False, repr(exc))
        stop_session()
    note(f'{len(failures)} failed: {"; ".join(failures)}' if failures else 'all passed')


try:
    main()
finally:
    subprocess.run(['tmux', 'kill-server'], capture_output=True)
sys.exit(bool(failures))
