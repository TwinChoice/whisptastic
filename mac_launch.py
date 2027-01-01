# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The launchers on macOS: what bin/whisptastic, bin/agent-voice, bin/whisptastic-agent and bin/codex-voice do.

Those are Linux shell scripts (flock, findmnt, /proc), and a Mac has only bash 3.2. install-macos.sh writes the
commands of the same names, which run this file.
  mac_launch.py window [ARGS...]  the dictation window (--version, --key-test)
  mac_launch.py opencode|aider|agy|pi|omp|grok|claude [ARGS...]  the agent behind the terminal relay
  mac_launch.py herdr|codex [ARGS...]
"""
import contextlib
import fcntl
import itertools
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import stat
import string
import subprocess
import sys

import macos

SHARE = Path(__file__).resolve().parent
PYTHON = [sys.executable, '-EsB']
DRAFT_AGENTS = ('opencode', 'aider', 'agy', 'pi', 'omp', 'grok')
NAMES = (*DRAFT_AGENTS, 'claude', 'herdr', 'codex')
MARK = '# Whisptastic launcher for macOS'  # second line of every command the installer writes
FOLDER_ALPHABET = string.ascii_letters + string.digits  # draft-editor accepts only these after the dot


class Refused(Exception):
    """A launch that must not happen. The message is for the user, the exit status 1 (127: not found)."""

    def __init__(self, message, status=1):
        super().__init__(message)
        self.status = status


def own_command(path):
    """True for a command of Whisptastic's own: the installer's launchers, or a link to one."""
    try:
        with open(path, 'rb') as f:
            return MARK.encode() in f.read(256)
    except OSError:
        return False


def find_program(name, path=None):
    """The program from PATH, never a launcher of Whisptastic's own, which would start itself."""
    for folder in (os.environ.get('PATH', '') if path is None else path).split(os.pathsep):
        candidate = os.path.join(folder, name)
        if (folder.startswith('/') and os.path.isfile(candidate) and os.access(candidate, os.X_OK)
                and not own_command(candidate)):
            return candidate
    raise Refused(f'{name} not found in PATH.', 127)


def private_folder(path):
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def take_lock(folder, name='.lock'):
    """An exclusive lock that every program the agent starts inherits. None while somebody holds it."""
    fd = os.open(folder / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def remove_unused(folder, pending=None):
    """Remove a draft folder no process holds any more, and the undelivered texts named after it."""
    lock = folder / '.lock'
    if not private_folder(folder) or lock.is_symlink() or not lock.is_file():
        return  # no lock file: a launcher that has not taken its lock yet
    fd = take_lock(folder)
    if fd is None:
        return
    try:
        for root, folders, _files in os.walk(folder):
            for name in folders:  # a tool may leave a folder without write permission behind
                inner = os.path.join(root, name)
                if not os.path.islink(inner):
                    with contextlib.suppress(OSError):  # another user's folder stays, the launch goes on
                        os.chmod(inner, 0o700)
        shutil.rmtree(folder, ignore_errors=True)
        if pending is not None:
            shutil.rmtree(pending, ignore_errors=True)
    finally:
        os.close(fd)


def draft_folder(runtime, name):
    """A new private draft folder and its held lock."""
    for old in runtime.glob(f'whisptastic-{name}.*'):
        remove_unused(old, runtime / 'whisptastic-pending' / old.name)
    work = runtime / f'whisptastic-{name}.{"".join(secrets.choice(FOLDER_ALPHABET) for _ in range(8))}'
    os.mkdir(work, 0o700)
    # locked under another name first: a parallel launcher's clean-up only looks at ".lock"
    fd = take_lock(work, '.lock.new')
    os.rename(work / '.lock.new', work / '.lock')
    return work, fd


def user_editor(env):
    """The editor the user had, for the user's own editor key. Inside another launcher $VISUAL is already ours."""
    user = env.get('VISUAL') or env.get('EDITOR') or ''
    first = user.split()[0] if user.split() else ''
    if os.path.basename(first) not in ('agent-editor', 'codex-editor', 'draft-editor'):
        env['WHISPTASTIC_USER_EDITOR'] = user


def set_editor(env, command):
    env['VISUAL'] = env['EDITOR'] = command


def relay(args, lock=None):
    """Run the terminal relay and wait, while a closing terminal ends the agent and not this launcher."""
    child = subprocess.Popen([*PYTHON, str(SHARE / 'start_relay.py'), *args],
                             pass_fds=() if lock is None else (lock,))
    for number in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: None)
    status = child.wait()
    return status if status >= 0 else 128 - status


def opencode_config(env):
    """OpenCode's external editor also on Ctrl+Alt+G: a single key never types a letter."""
    try:
        config = json.loads(env.get('OPENCODE_CLI_CONFIG_CONTENT') or '{}')
        keys = config.setdefault('keybinds', {})
        own = keys.get('prompt.editor', '<leader>e')
        if not isinstance(keys, dict) or not isinstance(own, str):
            raise ValueError
        keys['prompt.editor'] = own if 'ctrl+alt+g' in own.split(',') else own + ',ctrl+alt+g'
        env['OPENCODE_CLI_CONFIG_CONTENT'] = json.dumps(config)
    except (ValueError, AttributeError):
        print('OPENCODE_CLI_CONFIG_CONTENT could not be extended, dictation may not reach the draft.', file=sys.stderr)


def start_draft_agent(name, args):
    """opencode, aider, agy, pi, omp, grok and claude: the agent writes its draft into a private $TMPDIR."""
    env = os.environ
    program = find_program(name)
    mark = f' {env.get("WHISPTASTIC_AGENT_VOICE", "")} '
    if name != 'claude':
        if f' {name} ' in mark:
            raise Refused(f'{name}-voice is already running here. Use a new terminal, or remove a copy of it that '
                          f'PATH finds as {name}.')
    else:
        # A wrapper of the user's may call this launcher, which would then call itself forever. Counted, because a
        # real Claude may start another one from its own shell.
        match = re.fullmatch(r'([1-3]):(.*)', env.get('WHISPTASTIC_AGENT_STARTS', ''))
        starts = int(match[1]) if match and match[2] == program else 0
        if starts == 3:
            raise Refused(f'whisptastic-agent would call itself: {program} starts it again.')
        env['WHISPTASTIC_AGENT_STARTS'] = f'{starts + 1}:{program}'
    runtime = Path(env['XDG_RUNTIME_DIR']).resolve()
    if name == 'opencode':
        try:
            version = subprocess.run([program, '--version'], capture_output=True, text=True, timeout=3).stdout
        except (OSError, subprocess.SubprocessError):
            version = ''
        if re.search(r'(^|[^0-9.])1\.[0-9]', version.split('\n')[0]):
            without_relay(name, program, args, 'OpenCode 2 or newer is needed')
    if name == 'grok' and '--fullscreen' in itertools.takewhile(lambda arg: arg != '--', args):
        without_relay(name, program, args, 'Grok has no editor key in the full screen (--fullscreen)')
    # OpenCode splits $VISUAL at spaces and Aider runs it through the shell
    if not all(re.fullmatch(r'[A-Za-z0-9._/+@:,-]+', str(path)) for path in (SHARE, runtime)):
        without_relay(name, program, args, 'your home or temporary folder path would need quoting in an editor command')
    if not private_folder(runtime):
        without_relay(name, program, args, 'no private runtime folder')
    work, lock = draft_folder(runtime, name)
    os.set_inheritable(lock, True)
    try:
        env['TMPDIR'] = str(work)
        user_editor(env)
        if name == 'claude':
            # macOS Claude Code would otherwise keep its draft in the shared /tmp
            env['CLAUDE_CODE_TMPDIR'] = env['WHISPTASTIC_CLAUDE_TMP'] = str(work)
            set_editor(env, str(SHARE / 'agent-editor'))
        else:
            env['WHISPTASTIC_AGENT_TMP'] = str(work)
            env['WHISPTASTIC_AGENT_VOICE'] = f'{env.get("WHISPTASTIC_AGENT_VOICE", "")} {name}'
            set_editor(env, f'{SHARE / "draft-editor"} --agent={name}')
        if name == 'opencode':
            opencode_config(env)
            # its background service would outlive the session and keep this environment
            if not any(a in ('--server', '--standalone') or a.startswith('--server=') for a in args):
                args = ['--standalone', *args]
        if name == 'grok' and '--minimal' not in itertools.takewhile(lambda arg: arg != '--', args):
            args = ['--minimal', *args]  # its editor key works in minimal mode only
        return relay(['--agent', name, '--', program, *args], lock)
    finally:
        os.close(lock)
        remove_unused(work, runtime / 'whisptastic-pending' / work.name)


def without_relay(name, program, args, reason):
    print(f'whisptastic: {reason}, so {name} starts without dictation. `command {name}` '
          'skips Whisptastic.', file=sys.stderr)
    os.environ['WHISPTASTIC_AGENT_VOICE'] = f'{os.environ.get("WHISPTASTIC_AGENT_VOICE", "")} {name}'
    os.environ['WHISPTASTIC_NO_RELAY'] = '1'
    os.execv(program, [program, *args])


def start_codex(args):
    env = os.environ
    program = find_program('codex')
    if env.get('WHISPTASTIC_CODEX_VOICE'):
        raise Refused('codex-voice is already running here. Use a new terminal.')
    env['WHISPTASTIC_CODEX_VOICE'] = '1'
    # Codex creates its draft folder with the caller's umask, codex-editor only accepts a private one
    drafts = Path(env.get('CODEX_HOME') or Path.home() / '.codex') / 'editor'
    if not drafts.exists():
        drafts.mkdir(mode=0o700, parents=True, exist_ok=True)
    elif drafts.is_dir() and not drafts.is_symlink() and drafts.stat().st_uid == os.getuid():
        drafts.chmod(0o700)
    user_editor(env)
    set_editor(env, str(SHARE / 'codex-editor'))
    return relay(['--agent', 'codex', '--', program, *args])


def start_window(args):
    if args[:1] == ['--version']:
        values = {}
        for name in ('VERSION', 'COMMIT'):
            try:
                values[name] = (SHARE / name).read_text().split('\n')[0]
            except OSError:
                values[name] = ''
        commit = f' (commit {values["COMMIT"]})' if values['COMMIT'] else ''
        print(f'Whisptastic {values["VERSION"] or "unknown"}{commit}')
        return 0
    script = 'keytest.py' if args[:1] == ['--key-test'] else 'start_voice.py'
    args = [] if script == 'keytest.py' else args
    os.execv(sys.executable, [*PYTHON, str(SHARE / script), *args])


def main(argv):
    if not argv:
        print('Usage: mac_launch.py window|' + '|'.join(NAMES) + ' [ARGS...]', file=sys.stderr)
        return 2
    macos.ensure_runtime_dir()
    name, args = argv[0], argv[1:]
    try:
        if name == 'window':
            return start_window(args)
        if name == 'codex':
            return start_codex(args)
        if name == 'herdr':
            return relay(['--herdr', '--', find_program(name), *args])
        if name in NAMES:
            return start_draft_agent(name, args)
    except Refused as exc:
        print(exc, file=sys.stderr)
        return exc.status
    print(f'Unknown launcher: {name}', file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
