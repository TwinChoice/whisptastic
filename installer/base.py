# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""What every installer module shares: the paths, what install.sh found out, and the options of this run."""
import contextlib
import os
import shlex
import signal
import subprocess
import sys


class Run:
    """One run's settings, filled by setup() before any stage."""


run = Run()

# install.sh reads these from the computer itself and hands them over, so that only it differs between computers.
HANDED_OVER = ('HERE', 'RERUN', 'IN_TARGET', 'IS_CHECKOUT', 'SYSTEM_BIN', 'WSL_OSRELEASE', 'WSLG_PULSE_SOCKET',
               'BWRAP_AA_SRC', 'BWRAP_AA_DST', 'BWRAP_AA_SYSCTL', 'VULKAN_DEPS', 'AMD_CARD', 'LIB_DIR', 'PKG',
               'BASE_PKGS', 'LAYER_PKGS', 'GPU_PKGS', 'OS_ID', 'OS_ID_LIKE', 'WHISPER_TAG', 'WHISPER_COMMIT',
               'LOGIN_SHELL', 'LOCALE')


def flush_output():
    """A closed pipe or terminal must not keep a command from running or a message about the cleanup from ending it."""
    with contextlib.suppress(OSError, ValueError):
        sys.stdout.flush()


def say(text=''):
    sys.stdout.write(text + '\n')
    sys.stdout.flush()


def put_out(text):
    sys.stdout.write(text)
    sys.stdout.flush()


def complain(text):
    flush_output()
    with contextlib.suppress(OSError, ValueError):
        sys.stderr.write(text + '\n')
        sys.stderr.flush()


def stop(text, status=1):
    complain(text)
    raise SystemExit(status)


def join_comma(items):
    return ', '.join(items)


class Interrupted(BaseException):
    """Ctrl+C."""


# Like a shell, a signal waits for the command that is running: that one got it too, and what it did must be known
# before anything is put back.
waiting = {'commands': 0, 'signal': 0}


def act_on(number):
    if number == signal.SIGINT:
        raise Interrupted
    raise SystemExit(128 + number)


def on_signal(number, _frame):
    if waiting['commands']:
        waiting['signal'] = waiting['signal'] or number
    else:
        act_on(number)


def catch_signals(numbers=(signal.SIGINT, signal.SIGHUP, signal.SIGTERM), handler=on_signal):
    for number in numbers:
        if signal.getsignal(number) != signal.SIG_IGN:  # nohup hands an ignored SIGHUP down, and it stays ignored
            signal.signal(number, handler)


@contextlib.contextmanager
def signals_wait():
    waiting['commands'] += 1
    try:
        yield
    finally:
        waiting['commands'] -= 1
    if not waiting['commands'] and waiting['signal']:
        number, waiting['signal'] = waiting['signal'], 0
        act_on(number)


def start(command, **kwargs):
    """subprocess.run that a signal does not cut short."""
    flush_output()
    with signals_wait():
        return subprocess.run(command, **kwargs)


def call(*command, **kwargs):
    """Run a command and return its exit status; a missing program counts as status 127, as in a shell."""
    try:
        status = start(command, **kwargs).returncode
    except OSError:
        return 127
    return status if status >= 0 else 128 - status


def quiet(*command):
    return call(*command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0


def output(*command, **kwargs):
    """(status, standard output without trailing line breaks) of a command; its errors are dropped."""
    kwargs.setdefault('stderr', subprocess.DEVNULL)
    try:
        done = start(command, stdout=subprocess.PIPE, **kwargs)
    except OSError:
        return 127, ''
    return done.returncode, done.stdout.decode('utf-8', 'surrogateescape').rstrip('\n')


def must(*command, **kwargs):
    """A step the install cannot go on without; the command has said what is wrong."""
    status = call(*command, **kwargs)
    if status:
        raise SystemExit(status)


def which(name):
    for folder in os.environ.get('PATH', '').split(os.pathsep):
        path = os.path.join(folder or '.', name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def exists_or_link(path):
    return os.path.lexists(path)


def is_file(path):
    return os.path.isfile(path)


def readable(path):
    return os.access(path, os.R_OK)


def size_of(path):
    try:
        return os.lstat(path).st_size
    except OSError:
        return 0


def own_python(*args):
    # For Whisptastic's own Python files. Their bytecode in __pycache__ holds only a hash of the source, so a changed
    # one would run although the source matches the file list. With this prefix Python finds no bytecode.
    return ['/usr/bin/python3', '-B', '-X', 'pycache_prefix=/dev/null', *args]


def open_closed_streams():
    """Python has None for a stream that was closed at the start, and a file opened later would take its number."""
    for name, mode in (('stdin', 'r'), ('stdout', 'w'), ('stderr', 'w')):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, mode))


def setup(argv):
    for name in HANDED_OVER:
        setattr(run, name, os.environ.pop(f'WT_{name}', ''))
    for name in ('IN_TARGET', 'IS_CHECKOUT', 'VULKAN_DEPS', 'AMD_CARD'):
        setattr(run, name, getattr(run, name) == '1')
    run.HOME = os.environ['HOME']
    home = run.HOME
    run.TARGET = f'{home}/.local/share/whisptastic'
    run.RELEASES = f'{run.TARGET}/releases'
    run.CURRENT = f'{run.TARGET}/current'
    run.MANIFEST = f'{run.TARGET}/.install-manifest.sha256'
    run.OLD_TARGET = f'{home}/.local/share/herdr-voice'  # install folder before 1.7.0
    run.ENGINE_ROOT = f'{run.TARGET}/engine'
    run.ENGINE_CURRENT = f'{run.ENGINE_ROOT}/current'
    run.MODELS_DIR = f'{run.TARGET}/models'
    run.LEGACY_WHISPER = f'{home}/.local/src/whisper.cpp'  # read-only legacy location, never modified or deleted
    run.BUILD_LOG = f'{run.ENGINE_ROOT}/build.log'
    run.STATE_DIR = f'{home}/.local/state/whisptastic'
    run.ANSWER_FILE = f'{run.STATE_DIR}/shell-integration-answer'
    run.SHELL_FILES = f'{run.STATE_DIR}/shell-files'
    run.PARTIAL_DIRS = [f'{run.STATE_DIR}/partial', f'{run.MODELS_DIR}/.partial']  # second: models on another disk

    # An unset TERM counts as dumb, as bash sets it.
    color = sys.stdout.isatty() and not os.environ.get('NO_COLOR') and os.environ.get('TERM', 'dumb') != 'dumb'
    run.KEY_COLOR = color
    parse(argv)


def key_block(label, after=''):
    if run.KEY_COLOR:
        return f'\033[1;7m {label} \033[0m{after}'
    return f'[{label}]'


def parse(argv):
    run.CHECK = run.LIST_MODELS = False
    run.WANTED = []
    run.SHELL_INT = None  # 'on': --shell-integration, 'off': --no-shell-integration, None: keep it as it is
    expect_model = False
    for arg in argv:
        if expect_model:
            run.WANTED.append(arg)
            expect_model = False
        elif arg == '--check':
            run.CHECK = True
        elif arg == '--herdr':
            say(f'Note: --herdr is no longer needed, {key_block("Ctrl+Alt+V")} works in Herdr without a key binding.')
        elif arg == '--list-models':
            run.LIST_MODELS = True
        elif arg == '--model':
            expect_model = True
        elif arg in ('--shell-integration', '--no-shell-integration'):
            want = 'off' if arg.startswith('--no-') else 'on'
            if run.SHELL_INT not in (None, want):
                stop('--shell-integration and --no-shell-integration exclude each other, pass only one of them', 2)
            run.SHELL_INT = want
        elif arg != '--self-test':  # install.sh runs the tests itself
            stop(f'Unknown option: {arg} (allowed: --check, --list-models, --model <id>, --shell-integration, '
                 '--no-shell-integration, --self-test)', 2)
    if expect_model:
        stop(f'--model needs an id, see {run.RERUN} --list-models', 2)

    run.BASE_RERUN = run.RERUN
    action = {'on': ' --shell-integration', 'off': ' --no-shell-integration', None: ''}[run.SHELL_INT]
    action += ''.join(f' --model {shlex.quote(model)}' for model in run.WANTED)
    mode = (' --check' if run.CHECK else '') + action
    run.MODE_ARGS = mode
    run.MODE_PIPE_ARGS = f' -s --{mode}' if mode else ''
    run.APPLY_RERUN = run.BASE_RERUN + action
    run.CHECK_RERUN = f'{run.BASE_RERUN} --check{action}'
    run.RERUN += mode


def disp(text):
    """Paths below the home folder as ~/."""
    home = run.HOME.rstrip('/')
    if home:
        # A path quoted as $'...' keeps HOME in full: the shell expands no ~ inside the quotes.
        text = text.replace(f"$'{home}/", '\x01').replace(f'{home}/', '~/').replace('\x01', f"$'{home}/")
        if text == home:
            text = '~'
    return text
