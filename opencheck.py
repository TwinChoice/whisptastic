#!/usr/bin/python3 -EsB
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The installer's last stage: does the installed Whisptastic really open, and does the dictation key arrive?

Every check opens the real window with `--open-check`, which reports its first painted frame and closes. No
microphone is opened and no text is written.

Usage: opencheck.py running                 exit 0 while a Whisptastic window without a finished text is open
       opencheck.py menu DESKTOP_FILE LOG   start it the way the menu entry does
       opencheck.py rightctrl LOG           through the real relay, with a simulated Right Ctrl
       opencheck.py key LOG PROMPT KEY      through the real relay in this terminal, the user presses KEY
                                            (rightctrl, extra or ctrlaltv; other keys do not count)
       opencheck.py standin MODE DIR ...    (internal) the program behind the relay

Exit 0: opened. 1: it did not open, the reason is on stdout. 3: not tried (Right Ctrl is switched off, or Enter
skipped the key). 5: no dictation key arrived in this terminal.
"""
import fcntl
import os
import pty
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import traceback
import tty
from pathlib import Path

SHOWN = 'whisptastic-open-check: shown'
PAINT_SECONDS = 15  # the window's own limit for its first frame
WINDOW_SECONDS = PAINT_SECONDS + 10  # with the start of Python and GTK
KEY_SECONDS = 20  # how long the user has to press a key
HOST = 'Claude Code'  # any agent the relay serves; the window names it while it is up
SIM_PRESS, SIM_RELEASE = b'\x1b[57448;5u', b'\x1b[57448;5:3u'  # Right Ctrl in the kitty keyboard protocol
OPENED, FAILED, SKIPPED, NO_KEY = 0, 1, 3, 5


def reason_from(text, fallback):
    """The line of a window's error output that says what went wrong: a Python error, else its last line."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    errors = [line for line in lines if line.split(':', 1)[0].endswith(('Error', 'Exception'))]
    return (errors or lines or [fallback])[-1][:200]


def log_since(log, offset):
    try:
        with open(log, 'rb') as handle:
            handle.seek(offset)
            return handle.read().decode('utf-8', 'replace')
    except OSError:
        return ''


def log_size(log):
    try:
        return os.path.getsize(log)
    except OSError:
        return 0


def session_env():
    # a check started inside an agent session must not look like part of it
    return {key: value for key, value in os.environ.items() if key != 'WHISPTASTIC_RELAY'}


def running():
    """A window of this session holds the runtime lock until its text is finished: an open preview does not count."""
    from backend import VoiceError, lock_runtime, runtime_dir
    try:
        path = runtime_dir()
    except VoiceError:
        return False  # no private runtime folder: no window can run either
    try:
        os.close(lock_runtime(path))
    except (VoiceError, OSError):
        return True
    return False


def exec_of(desktop):
    """The program the menu entry starts (install.sh writes one quoted or bare path, % doubled)."""
    for line in Path(desktop).read_text(encoding='utf-8').splitlines():
        if line.startswith('Exec='):
            command = line[len('Exec='):].strip()
            if len(command) > 1 and command[0] == command[-1] == '"':
                command = command[1:-1]
            return command.replace('%%', '%')
    raise OSError(f'no Exec line in {desktop}')


def menu(desktop, log):
    offset = log_size(log)
    try:
        command = exec_of(desktop)
        with open(log, 'ab') as errors:
            result = subprocess.run([command, '--open-check'], env=session_env(), cwd=Path.home(),
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors,
                                    start_new_session=True, timeout=WINDOW_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        print(f'no window after {WINDOW_SECONDS} seconds')
        return FAILED
    except OSError as exc:
        print(exc)
        return FAILED
    if result.returncode == 0 and SHOWN.encode() in result.stdout:
        return OPENED
    print(reason_from(log_since(log, offset), f'exit {result.returncode}'))
    return FAILED


def relay_side(log, work, mode, prompt='', expected='rightctrl'):
    """Run the installed relay with a stand-in agent and only the expected key enabled."""
    import bridge
    import hotkey
    import relay

    class CheckDictation(bridge.Dictation):
        def extra_args(self):
            return ['--open-check']

        def start(self, host, relay=True, right_ctrl=None):
            (work / 'arrived').write_text(right_ctrl or 'key', encoding='utf-8')
            self.offset = log_size(log)
            with open(log, 'ab') as self.stderr:
                try:
                    super().start(host, relay=relay, right_ctrl=right_ctrl)
                except Exception:  # the relay swallows it, and the log is where the reason is read from
                    self.stderr.write(traceback.format_exc().encode('utf-8', 'replace'))
                    raise

        def read_text(self, parent):
            seen, out = bytearray(), self.child.stdout
            deadline = time.monotonic() + WINDOW_SECONDS
            try:
                while time.monotonic() < deadline:
                    if select.select([out], [], [], 0.25)[0]:
                        block = os.read(out.fileno(), 4096)
                        if not block:
                            break
                        seen += block
                code = self.child.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                self.child.kill()
                code = None
            finally:
                out.close()
            shown = code == 0 and SHOWN.encode() in seen
            fallback = f'no window after {WINDOW_SECONDS} seconds' if code is None else f'exit {code}'
            report(work, 'window', 'shown' if shown else reason_from(log_since(log, self.offset), fallback))
            return None

    class CheckRelay(relay.Relay):
        def __init__(self, *args):
            super().__init__(*args)
            extra = hotkey.configured()
            names = (extra,) if expected == 'extra' and extra else ((hotkey.FIXED,) if expected == 'ctrlaltv' else ())
            self.watcher.key = self.keys.key = hotkey.Key(names)
            self.watcher.check = lambda: self.watcher.key

        def pressed(self, right_ctrl=None):
            return (right_ctrl is None) == (expected != 'rightctrl') and super().pressed(right_ctrl)

        def tell_no_protocol(self):
            pass  # the installer reports the result itself

        def dictate(self, window, right_ctrl=None):
            offset = log_size(log)  # earlier checks' warnings are not this start's reason
            super().dictate(window, right_ctrl)
            if not (work / 'window').exists():  # the launcher could not even be started
                report(work, 'window', reason_from(log_since(log, offset), 'the window could not be started'))

        def tend_spare(self):
            pass  # no dictation follows the check

    relay.Dictation = CheckDictation
    program = [sys.executable, '-EsB', '-X', 'pycache_prefix=/dev/null', str(Path(__file__).resolve()), 'standin', mode, str(work), prompt]
    return CheckRelay(HOST, program).run()


def report(work, name, text):
    """A result file between the processes, there whole or not at all."""
    part = work / f'.{name}'
    part.write_text(text, encoding='utf-8')
    os.replace(part, work / name)


def standin(mode, work, prompt):
    """Stands where the agent would: asks the terminal for the keyboard protocol like one, then waits for the key."""
    import keytest
    old = termios.tcgetattr(0)
    signals = (signal.SIGTERM, signal.SIGHUP)
    def interrupted(sig, _frame):
        raise SystemExit(128 + sig)
    handlers = [signal.signal(sig, interrupted) for sig in signals]
    pushed = [False]
    try:
        tty.setraw(0)
        if mode == 'key':
            os.write(1, b'  ' + os.fsencode(prompt) + b' ')
        keytest.push_protocol(b'\x1b[?u\x1b[c\x1b[>1u', pushed)
        deadline = time.monotonic() + KEY_SECONDS
        seen = b''
        while not (work / 'window').exists():
            if (work / 'arrived').exists():
                deadline = max(deadline, time.monotonic() + 1)  # the window reports on its own limit
            elif time.monotonic() >= deadline:
                break
            if select.select([0], [], [], 0.1)[0]:
                data = os.read(0, 4096)
                if not data:
                    break
                seen = (seen + data)[-32:]
                # Enter, Ctrl+C or Esc, as bytes or as the protocol reports them: not testing
                if mode == 'key' and any(key in seen for key in (b'\r', b'\n', b'\x03', b'\x1b[99;5u', b'\x1b[27u')):
                    report(work, 'skip', '1')
                    break
    finally:
        for sig in signals:
            signal.signal(sig, signal.SIG_IGN)
        try:
            if pushed[0]:
                os.write(1, b'\x1b[<u' + (b'\r\n' if mode == 'key' else b''))
        finally:
            termios.tcsetattr(0, termios.TCSADRAIN, old)
            for sig, handler in zip(signals, handlers):
                signal.signal(sig, handler)
    return 0


def result_of(work):
    """(exit code, line for stdout) from what the relay side left behind."""
    if (work / 'window').exists():
        window = (work / 'window').read_text(encoding='utf-8')
        return (OPENED, '') if window == 'shown' else (FAILED, window)
    if (work / 'skip').exists():
        return SKIPPED, ''
    return NO_KEY, 'the key did not arrive'


def rightctrl(log):
    from hotkey import right_ctrl_dictation
    from i18n import SETTINGS, read_settings
    if not right_ctrl_dictation(read_settings(SETTINGS)):
        print('Right Ctrl dictation is switched off in your settings')
        return SKIPPED
    work = Path(tempfile.mkdtemp(prefix='whisptastic-check-'))
    offset = log_size(log)
    try:
        pid, master = pty.fork()  # this process plays the user's terminal
        if pid == 0:
            code = 1
            try:
                with open(log, 'ab') as errors:
                    os.dup2(errors.fileno(), 2)
                os.environ.pop('WHISPTASTIC_RELAY', None)
                relay_side(log, work, 'rightctrl')
                code = 0
            finally:
                sys.stderr.flush()
                os._exit(code)
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 80, 0, 0))
        answer_terminal(pid, master)
        code, line = result_of(work)
        if code == NO_KEY:
            code, line = FAILED, reason_from(log_since(log, offset), 'Right Ctrl opened nothing')
        if line:
            print(line)
        return code
    finally:
        shutil.rmtree(work, ignore_errors=True)


def answer_terminal(pid, master):
    """Answer the relay like a terminal with the kitty keyboard protocol and tap Right Ctrl once it listens."""
    seen, queries, tap_at, tapped = b'', 0, None, False
    deadline = time.monotonic() + KEY_SECONDS + WINDOW_SECONDS
    try:
        while time.monotonic() < deadline:
            if tap_at is not None and time.monotonic() >= tap_at:
                os.write(master, SIM_PRESS + SIM_RELEASE)
                tap_at, tapped = None, True
            if not select.select([master], [], [], 0.05)[0]:
                continue
            try:
                data = os.read(master, 4096)
            except OSError:
                break  # the relay ended
            if not data:
                break
            seen += data
            while (at := seen.find(b'\x1b[?u')) >= 0:
                seen = seen[at + 4:]
                queries += 1
                # first the agent's question, then the relay's own after it asked for every key: all flags taken
                os.write(master, b'\x1b[?0u\x1b[?62c' if queries == 1 else b'\x1b[?31u')
                if queries == 2 and not tapped:
                    tap_at = time.monotonic() + 0.2
    finally:
        try:
            os.killpg(pid, signal.SIGHUP)
        except OSError:
            pass
        os.close(master)
        os.waitpid(pid, 0)


def key(log, prompt, expected):
    work = Path(tempfile.mkdtemp(prefix='whisptastic-check-'))
    attrs = termios.tcgetattr(0)
    errors = os.dup(2)
    try:
        termios.tcflush(0, termios.TCIFLUSH)  # an Enter typed ahead is not an answer to this question
        with open(log, 'ab') as handle:
            os.dup2(handle.fileno(), 2)
        relay_side(log, work, 'key', prompt, expected)
        code, line = result_of(work)
        if line and code == FAILED:
            print(line)
        return code
    finally:
        os.dup2(errors, 2)
        os.close(errors)
        termios.tcsetattr(0, termios.TCSADRAIN, attrs)
        shutil.rmtree(work, ignore_errors=True)


def main(argv):
    command, args = (argv[1], argv[2:]) if len(argv) > 1 else ('', [])
    if command == 'running' and not args:
        return 0 if running() else 1
    if command == 'menu' and len(args) == 2:
        return menu(*args)
    if command == 'rightctrl' and len(args) == 1:
        return rightctrl(*args)
    if command == 'key' and len(args) == 3 and args[2] in ('rightctrl', 'extra', 'ctrlaltv'):
        return key(*args)
    if command == 'standin' and len(args) == 3:
        return standin(args[0], Path(args[1]), args[2])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))
