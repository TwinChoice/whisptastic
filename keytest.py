#!/usr/bin/python3 -EsB
# Copyright (C) 2026 LabHali
# SPDX-License-Identifier: GPL-3.0-or-later
"""Does the extra dictation key reach programs in this terminal? `whisptastic --key-test` answers it.

Meta+Space only arrives as its own key when every layer plays along: the desktop must not take it, the terminal must
report the Meta key (kitty keyboard protocol: CSI 32;9u), and a multiplexer in between (Herdr, tmux, zellij, screen)
must pass it on. No program can force that for everyone, so Ctrl+Alt+V always works as well. This module measures the
layers instead of guessing:

- the test asks the nearest terminal for the protocol (CSI ? u, then DA1 CSI c as an answer every terminal gives), turns
  it on like the agents do, and reads what the key really sends. The advice names the fix for the terminal it found.
- ProtocolWatch lets the relay notice the same answer while it passes the agent's own question through, so a terminal
  without the protocol gets one desktop notification instead of a key that silently types a space.

Terminals and multiplexers are recognised by the environment variables they set themselves. Inside a multiplexer those
can come from the terminal the multiplexer was started in, so the advice says "probably" there.
"""
from enum import Enum
import os
from pathlib import Path
import re
import select
import shlex
import signal
import sys
import termios
import time
import tty

import hotkey
import keyservice
from i18n import STRINGS, t

QUERY = b'\x1b[?u'
ANSWER = re.compile(rb'\x1b\[\?[0-9]+u')  # the protocol is there (flags 0 counts: supported, nothing on yet)
DA1 = re.compile(rb'\x1b\[\?[0-9;]*c')  # every terminal answers this one, after ANSWER if it has the protocol
REPLIES = re.compile(rb'\x1b\[\?[0-9;]*[uc]')
AGENT_ASKS = re.compile(rb'\x1b\[\?u|\x1b\[0?c')  # the protocol question and DA1 questions, in order
TAIL = 128
PUSH, POP = b'\x1b[>1u', b'\x1b[<u'  # disambiguate escape codes: enough for modified keys to arrive as CSI u
RIGHT_CTRL_PUSH = b'\x1b[>11u'  # also event types and all keys as escape codes: a bare Right Ctrl and its release
RELEASE_WAIT = 3.0  # s after a Right Ctrl press for its release
REPLY_WAIT = 1.0
KEY_WAIT = 20.0
TRIES = 3
STATE = Path.home() / '.local/state/whisptastic/key-notice'
MAX_STATE = 4096

# Terminals set some variables for their own window and pass all others on: a kitty started from Konsole still has
# KONSOLE_VERSION, VS Code started from kitty still has KITTY_WINDOW_ID. So the variables a terminal sets for itself
# count first (its own TERM, then TERM_PROGRAM), the inherited window variables only when they point to one terminal.
PROGRAMS = {'WezTerm': 'wezterm', 'ghostty': 'ghostty', 'vscode': 'vscode', 'rio': 'rio', 'WarpTerminal': 'warp',
            'Tabby': 'tabby', 'kgx': 'vte'}
TERMS = (('xterm-kitty', 'kitty'), ('xterm-ghostty', 'ghostty'), ('foot', 'foot'), ('alacritty', 'alacritty'))
WINDOW_VARIABLES = (
    ('konsole', ('KONSOLE_VERSION',)),
    ('kitty', ('KITTY_WINDOW_ID',)),
    ('wezterm', ('WEZTERM_PANE',)),
    ('ghostty', ('GHOSTTY_RESOURCES_DIR',)),
    ('alacritty', ('ALACRITTY_WINDOW_ID', 'ALACRITTY_SOCKET')),
    ('contour', ()),  # TERMINAL_NAME=contour, see below
    ('terminology', ()),  # TERMINOLOGY=1
    ('vte', ('VTE_VERSION',)),  # GNOME Terminal, Ptyxis, Console, Tilix, Terminator, xfce4-terminal ...
    ('xterm', ('XTERM_VERSION',)),
)
TERMINALS = tuple(dict.fromkeys([*PROGRAMS.values(), *(n for _, n in TERMS), *(n for n, _ in WINDOW_VARIABLES)]))
MULTIPLEXERS = (
    ('herdr', lambda e: e.get('HERDR_ENV') == '1' or e.get('TERM_PROGRAM') == 'herdr'),
    ('tmux', lambda e: 'TMUX' in e),
    ('zellij', lambda e: 'ZELLIJ' in e),
    ('screen', lambda e: 'STY' in e),
)


def detect(env=None):
    """(terminal or None, multiplexers found) from the environment. None when it cannot be told."""
    env = os.environ if env is None else env
    multiplexers = [name for name, test in MULTIPLEXERS if test(env)]
    # TERM first: kitty, foot and Alacritty set it but leave an inherited TERM_PROGRAM alone
    term = env.get('TERM', '')
    terminal = next((name for prefix, name in TERMS if term.startswith(prefix)), None)
    if terminal is None:
        terminal = PROGRAMS.get(env.get('TERM_PROGRAM', ''))
    if terminal is None:
        found = {name for name, variables in WINDOW_VARIABLES if any(v in env for v in variables)}
        if env.get('TERMINAL_NAME') == 'contour':
            found.add('contour')
        if env.get('TERMINOLOGY') == '1':
            found.add('terminology')
        terminal = found.pop() if len(found) == 1 else None
    return terminal, multiplexers


def label(name):
    """Key name in the interface language, as printed on the keyboard ('Meta+Leertaste')."""
    parsed = hotkey.parse(name)
    if parsed is None:
        return name
    mods, key = parsed
    return '+'.join([t(f'key.mod.{m}') for m in hotkey.MODIFIERS if m in mods]
                    + [t('key.space') if key == 'space' else key.upper()])


def dictation_keys(brackets=False):
    """Notifications use brackets rather than styled widgets."""
    def display(name):
        text = label(name)
        return f'[{text}]' if brackets else text

    extra = hotkey.configured()
    return display(extra if extra and not needs_protocol(extra) else hotkey.FIXED)


def relay_notice(env=None):
    """Lines to show when this shell runs without a dictation relay, else none. Only this shell is known: the relay
    of a launcher (whisptastic-agent claude, ...) sets WHISPTASTIC_RELAY for everything it starts; a pane of a multiplexer that
    was started some other way, or a different terminal tab, cannot be seen from here."""
    env = os.environ if env is None else env
    if env.get('WHISPTASTIC_RELAY'):
        return []
    return [t('keytest.no_relay'), t('keytest.no_relay_limit')]


def needs_protocol(name):
    """True when a key can only arrive with the kitty keyboard protocol in common terminals.

    Keys with Meta need it (Konsole's own legacy prefix aside, and Konsole has the protocol anyway), and so do keys
    whose legacy bytes look like other input (hotkey.legacy is None)."""
    parsed = hotkey.parse(name)
    if parsed is None:
        return False
    mods, key = parsed
    return 'super' in mods or hotkey.legacy(mods, key) is None


class _TextEnum(str, Enum):
    """String-valued enum compatible with Python 3.8+."""

    def __str__(self):
        return self.value


class KeyTestOutcome(_TextEnum):
    """Result of an interactive `whisptastic --key-test` run."""
    OK = 'ok'
    PLAIN = 'plain'
    NO_PROTOCOL = 'no_protocol'
    NOTHING = 'nothing'
    ABORTED = 'aborted'


class RightCtrlOutcome(_TextEnum):
    """Result of the Right Ctrl part of `whisptastic --key-test`."""
    OK = 'ok'
    NO_RELEASE = 'no_release'
    NOTHING = 'nothing'
    NO_PROTOCOL = 'no_protocol'
    NO_SERVICE = 'no_service'  # nor is the Right Ctrl service there, which works without the protocol
    SERVICE_OK = 'service_ok'
    SERVICE_NOTHING = 'service_nothing'
    NO_FOCUS = 'no_focus'  # the service is there, but the terminal does not say that it has the focus
    OFF = 'off'
    ABORTED = 'aborted'


class WatchState(_TextEnum):
    """Lifecycle of ProtocolWatch while snooping the agent's protocol query."""
    IDLE = 'idle'
    ASKED = 'asked'
    DONE = 'done'


class ProtocolVerdict(_TextEnum):
    """Decision reported by ProtocolWatch once the terminal answers."""
    SUPPORTED = 'supported'
    UNSUPPORTED = 'unsupported'


WATCH_TRANSITIONS = {
    WatchState.IDLE: frozenset({WatchState.ASKED}),
    WatchState.ASKED: frozenset({WatchState.DONE}),
    WatchState.DONE: frozenset(),
}


def advice(outcome, terminal, multiplexers, name, owner=None):
    """Lines to show after a test. outcome: KeyTestOutcome ('ok', 'plain', 'no_protocol', 'nothing', 'aborted')."""
    key_label = label(name)
    if outcome == KeyTestOutcome.OK:
        return [t('keytest.ok', key=key_label)]
    if outcome == KeyTestOutcome.ABORTED:
        return [t('keytest.aborted')]
    meta = 'super' in hotkey.parse(name)[0]
    lines = []
    if outcome == KeyTestOutcome.NOTHING:
        # only here the key may never have reached the terminal: then a desktop shortcut is the likely cause
        lines.append(t('keytest.desktop', key=key_label, owner=owner) if owner else t('keytest.nothing', key=key_label))
        if not owner and name == 'super+space':
            lines.append(t('keytest.nothing_desktops'))
    else:
        lines.append(t(f'keytest.{outcome}', key=key_label))
    if name == 'ctrl+space' and outcome == KeyTestOutcome.NOTHING:
        lines.append(t('keytest.input_method'))
    for mux in multiplexers:
        if name == 'ctrl+space' and mux == 'tmux':
            continue
        lines.append(t(f'keytest.mux.{mux}' if meta or mux != 'tmux' else 'keytest.mux.tmux_other', key=key_label))
    if terminal is None and multiplexers:
        # a multiplexer hides the terminal around it: test there once without it
        lines.append(t('keytest.term.hidden', mux=t(f'keytest.name.{multiplexers[0]}')))
    elif name != 'ctrl+space':
        lines.append(t(f'keytest.term.{terminal or "unknown"}', key=key_label,
                       probably=t('keytest.probably') if multiplexers else ''))
    lines.append(t('keytest.fallback', fixed=label(hotkey.FIXED)))
    return lines


def right_ctrl_advice(outcome, multiplexers):
    """Lines to show after the Right Ctrl part of the test."""
    if outcome == RightCtrlOutcome.ABORTED:
        return [t('keytest.aborted')]
    script = Path(__file__).resolve().parent / 'right-ctrl-service'
    words = {'fixed': label(hotkey.FIXED), 'install': shlex.join(['sudo', str(script), 'install']),
             'status': shlex.join([str(script), 'status'])}
    lines = [t(f'keytest.rctrl.{outcome}', **words)]
    if outcome in (RightCtrlOutcome.NOTHING, RightCtrlOutcome.NO_RELEASE):
        for mux in multiplexers:
            key = f'keytest.rctrl.mux.{mux}'
            lines.append(t(key if key in STRINGS else 'keytest.rctrl.mux', mux=t(f'keytest.name.{mux}'), **words))
    if outcome == RightCtrlOutcome.NO_FOCUS and 'tmux' in multiplexers:
        lines.append(t('keytest.rctrl.no_focus.tmux'))
    return lines


def shown(data):
    """Input bytes as safe, printable text (never raw control characters on the user's screen)."""
    if data == b' ':
        return t('keytest.a_space')
    return ''.join(chr(b) if 0x21 <= b < 0x7f else f'\\x{b:02x}' for b in data[:48])


def tail(seen):
    """What a sequence split over reads may still need from the end of seen: from its last ESC on."""
    esc = seen.rfind(b'\x1b', max(0, len(seen) - TAIL))
    return seen[esc:] if esc >= 0 else b''


class ProtocolWatch:
    """Sees, from the relay's two directions, whether the user's terminal answered the agent's protocol question.

    The agent asks CSI ? u and then DA1 (CSI c). A terminal with the protocol answers CSI ? N u before its DA1 answer.
    Answers come in the order of the questions, so the DA1 answer that belongs to the first DA1 question after CSI ? u
    decides: CSI ? N u before it means 'supported', without it 'unsupported'. Answers to earlier DA1 questions are
    counted and skipped. Nothing is changed or held back, it only reads along."""

    def __init__(self):
        self.state = WatchState.IDLE
        self.tail_out = b''
        self.tail_in = b''
        self.asked_da1 = 0  # DA1 questions the agent sent so far
        self.wanted = None  # number of the DA1 answer that decides
        self.answered_da1 = 0

    def _transition(self, target):
        if target not in WATCH_TRANSITIONS[self.state]:
            raise RuntimeError(f'invalid protocol watch transition: {self.state} -> {target}')
        self.state = target

    def agent_output(self, data):
        if self.state == WatchState.DONE:
            return
        seen = self.tail_out + bytes(data)
        for match in AGENT_ASKS.finditer(seen):
            if match.end() <= len(self.tail_out):
                continue  # counted with the previous read
            if match.group() == QUERY:
                if self.state == WatchState.IDLE:
                    self._transition(WatchState.ASKED)
                    self.wanted = self.asked_da1 + 1
            else:
                self.asked_da1 += 1
        self.tail_out = tail(seen)

    def terminal_input(self, data):
        if self.state == WatchState.DONE or (self.state == WatchState.IDLE and not self.asked_da1):
            return None
        seen = self.tail_in + data
        verdict = None
        for match in REPLIES.finditer(seen):
            if match.end() <= len(self.tail_in) or verdict:
                continue
            if match.group().endswith(b'u'):
                if self.state == WatchState.ASKED:
                    verdict = ProtocolVerdict.SUPPORTED
            else:
                self.answered_da1 += 1
                if self.state == WatchState.ASKED and self.answered_da1 >= self.wanted:
                    verdict = ProtocolVerdict.UNSUPPORTED
        self.tail_in = tail(seen)
        if verdict:
            self._transition(WatchState.DONE)
        return verdict


def already_told(fingerprint, path=None):
    """True if this terminal got the notice before; otherwise remembers it. Never fails the caller."""
    path = STATE if path is None else path
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        return True  # cannot remember: better no notice than one every start
    try:
        known = os.read(fd, MAX_STATE).decode('ascii', 'replace').split()
        if fingerprint in known:
            return True
        if len(known) < 64:
            os.write(fd, fingerprint.encode('ascii') + b'\n')
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def fingerprint(env=None):
    terminal, multiplexers = detect(env)
    return '+'.join([terminal or 'unknown'] + multiplexers)


# interactive test
def wait_input(fd, seconds, wake=None):
    end = time.monotonic() + seconds
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return False
        ready = select.select([fd] if wake is None else [fd, wake], [], [], left)[0]
        if wake in ready:
            os.read(wake, 4096)
        if fd in ready:
            return True
        if not ready:
            return False


def read_until(fd, pattern, seconds, wake=None):
    """Bytes from fd until pattern matched or the time is up."""
    data = b''
    end = time.monotonic() + seconds
    while not pattern.search(data):
        left = end - time.monotonic()
        if left <= 0 or not wait_input(fd, left, wake):
            break
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        data += chunk
    return data


KEY_NAMES = re.compile(r'(?<![\w+])(?:Right Ctrl|[Rr]echt(?:e|en|er) Strg|(?:Ctrl|Strg|Meta|Alt|Shift|Umschalt)(?:\+(?:Ctrl|Strg|Meta|Alt|Shift|Umschalt|Space|Leertaste|Buchstabe|letter|[A-Za-z0-9]))+|Backspace|Rücktaste|Esc|Enter|Space|Leertaste|Ctrl|Strg|Meta|Alt|Shift|q)(?![\w+])')


def key_blocks(text):
    colour = os.isatty(1) and not os.environ.get('NO_COLOR') and os.environ.get('TERM') != 'dumb'
    return KEY_NAMES.sub(lambda match: f'\x1b[1;7m {match[0]} \x1b[0m' if colour else f'[{match[0]}]', text)


def write(text):
    os.write(1, key_blocks(text).replace('\n', '\r\n').encode())


QUIT = (b'q', b'\x1b', b'\x03', b'\x1b[113u', b'\x1b[27u', b'\x1b[99;5u')


def run_test(name):
    """Measures the key in this terminal. Returns ('ok' | 'plain' | 'no_protocol' | 'nothing' | 'aborted', bytes)."""
    key = hotkey.Key((name,))
    import relay  # the relay's own filter decides, so the test sees what the relay would see
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    old = None
    pushed = [False]
    try:
        old = enter()
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
        os.write(1, QUERY + b'\x1b[c')
        reply = read_until(0, DA1, REPLY_WAIT, old[2])
        protocol = bool(ANSWER.search(reply))
        answered = bool(DA1.search(reply))
        if protocol:
            push_protocol(PUSH, pushed)
        write(t('keytest.press', key=label(name), seconds=int(KEY_WAIT)) + '\n')
        seen = []
        while len(seen) < TRIES:
            if not wait_input(0, KEY_WAIT, old[2]):
                break
            time.sleep(0.05)  # the rest of a sequence
            data = os.read(0, 4096)
            if not answered:
                # a slow terminal (SSH, a busy multiplexer) answers after REPLY_WAIT: its answer is no key press
                late = REPLIES.findall(data)
                if late:
                    answered = any(r.endswith(b'c') for r in late) or answered
                    if not protocol and any(r.endswith(b'u') for r in late):
                        protocol = True
                        push_protocol(PUSH, pushed)
                    data = REPLIES.sub(b'', data)
            if not data:
                continue
            if data in QUIT:
                return KeyTestOutcome.ABORTED, b''
            _, presses = relay.KeyFilter(key).feed(data)
            if presses:
                return KeyTestOutcome.OK, data
            seen.append(data)
            write(t('keytest.got', what=shown(data)) + '\n')
        if seen:
            return (KeyTestOutcome.PLAIN if protocol else KeyTestOutcome.NO_PROTOCOL), seen[-1]
        return KeyTestOutcome.NOTHING, b''
    finally:
        if old is not None:
            leave(old, pushed[0])
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)


SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


def push_protocol(sequence, pushed):
    # Record the push before a pending termination signal can start terminal cleanup.
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    try:
        os.write(1, sequence)
        pushed[0] = True
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)


def enter():
    """Raw terminal for a measurement, until leave(). Returns what leave() puts back."""
    def stop(_sig, _frame):
        raise SystemExit(1)  # closed window or kill: the finally around the measurement still restores the terminal
    attrs = termios.tcgetattr(0)
    handlers = [signal.getsignal(sig) for sig in SIGNALS]
    wake, writer = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    previous_wakeup = None
    try:
        # A signal between Python's signal check and select must wake the terminal wait too.
        previous_wakeup = signal.set_wakeup_fd(writer)
        for sig in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, stop)
        tty.setraw(0, termios.TCSANOW)
    except BaseException:
        for sig, handler in zip(SIGNALS, handlers):
            signal.signal(sig, handler)
        if previous_wakeup is not None:
            signal.set_wakeup_fd(previous_wakeup)
        os.close(wake)
        os.close(writer)
        raise
    return attrs, handlers, wake, writer, previous_wakeup


def leave(old, pushed):
    """The terminal as it was: protocol flags off again, late answers and key releases not left for the shell."""
    attrs, handlers, wake, writer, previous_wakeup = old
    for sig in SIGNALS:
        signal.signal(sig, signal.SIG_IGN)  # the terminal is put back first, no second signal stops that
    if pushed:
        try:
            os.write(1, POP)
        except OSError:
            pass
    try:
        read_until(0, re.compile(rb'(?!)'), 0.1)  # late answers of a slow terminal: not for the shell
        termios.tcflush(0, termios.TCIFLUSH)
    except (OSError, termios.error):
        pass
    try:
        termios.tcsetattr(0, termios.TCSADRAIN, attrs)
    except termios.error:
        pass  # the terminal is gone
    signal.set_wakeup_fd(previous_wakeup)
    os.close(wake)
    os.close(writer)
    for sig, handler in zip(SIGNALS, handlers):
        signal.signal(sig, handler)


def right_ctrl_events(data):
    """What one read holds with RIGHT_CTRL_PUSH on: 'press' and 'release' of Right Ctrl, 'quit' (q, Esc, Ctrl+C),
    'other' for any other key. Other modifiers alone and releases count as nothing."""
    import relay  # the relay's own reader, so the test sees what the relay would see
    if data in QUIT:
        return ['quit']
    found = []
    for match in relay.CSI.finditer(data):
        event = relay.key_event(match.group(1), match.group(2)) if match.group(2) in relay.KEY_FINALS else None
        if event is None:
            continue
        if event.code in relay.RIGHT_CTRL_CODES and match.group(2) == b'u':
            if event.event == relay.RELEASE:
                found.append('release')
            elif (event.mods - 1) & ~(relay.CTRL | relay.LOCKS):
                found.append('other')  # another modifier is held (Shift/Alt+Right Ctrl): not a solo press
            else:
                found.append('press')
        elif event.event == relay.RELEASE or event.code in relay.MODIFIER_KEYS or event.code in relay.LOCK_KEYS:
            continue
        elif (event.code in (113, 27) and not (event.mods - 1) & ~relay.LOCKS) or (
                event.code == 99 and (event.mods - 1) & relay.CTRL):
            found.append('quit')
        else:
            found.append('other')
    rest = relay.CSI.sub(b'', data)
    if rest in (b'q', b'\x1b', b'\x03'):
        found.append('quit')
    elif rest:
        found.append('other')  # legacy bytes: a key the terminal sent the old way
    return found


def run_right_ctrl_test():
    """Does a bare Right Ctrl, and its release, reach programs here, from the terminal or from the Right Ctrl service?
    The relay needs both for dictation by tap or hold. Returns a RightCtrlOutcome."""
    if not hotkey.right_ctrl_dictation(hotkey.read_settings()):
        return RightCtrlOutcome.OFF
    outcome = run_terminal_test()
    if outcome != RightCtrlOutcome.NO_PROTOCOL or keyservice.remote():
        return outcome
    return run_service_test() if keyservice.available() else RightCtrlOutcome.NO_SERVICE


def run_terminal_test():
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    old = None
    pushed = [False]
    try:
        old = enter()
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
        os.write(1, QUERY + b'\x1b[c')
        reply = read_until(0, DA1, REPLY_WAIT, old[2])
        if not ANSWER.search(reply):
            return RightCtrlOutcome.NO_PROTOCOL
        push_protocol(RIGHT_CTRL_PUSH, pushed)
        write(t('keytest.rctrl.press', seconds=int(KEY_WAIT)) + '\n')
        pressed = None
        others = 0
        end = time.monotonic() + KEY_WAIT
        while others < TRIES:
            wait = (end if pressed is None else pressed + RELEASE_WAIT) - time.monotonic()
            if wait <= 0 or not wait_input(0, wait, old[2]):
                break
            data = os.read(0, 4096)
            if not data:
                break
            for event in right_ctrl_events(REPLIES.sub(b'', data)):
                if event == 'quit':
                    return RightCtrlOutcome.ABORTED
                if event == 'press' and pressed is None:
                    pressed = time.monotonic()
                elif event == 'release' and pressed is not None:
                    return RightCtrlOutcome.OK
                elif event == 'other':
                    pressed = None  # Right Ctrl with another key is a combination, which starts nothing
                    others += 1
                    write(t('keytest.got', what=shown(data)) + '\n')
        return RightCtrlOutcome.NO_RELEASE if pressed else RightCtrlOutcome.NOTHING
    finally:
        if old is not None:
            leave(old, pushed[0])
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)


def run_service_test():
    """Right Ctrl from the service, with the relay's own steps: the terminal says that it has the focus, then the
    service says that Right Ctrl was pressed alone and let go."""
    import relay
    keys = relay.KeyFilter()
    client = keyservice.Client()
    old = enter()
    try:
        os.write(1, keys.focus.request(True))
        write(t('keytest.rctrl.press', seconds=int(KEY_WAIT)) + '\n')
        pressed = False
        end = time.monotonic() + KEY_WAIT
        while time.monotonic() < end:
            if keys.focus.here:
                client.connect()
            waiting = [0, client.sock] if client.sock else [0]
            ready = select.select(waiting, [], [], min(end - time.monotonic(), 0.25))[0]
            if 0 in ready:
                data = os.read(0, 4096)
                if not data or data in QUIT:
                    return RightCtrlOutcome.ABORTED
                keys.feed(data)
                keys.focus.typed(b' ')  # the dictation key was typed here a moment ago
            for n in (client.read() or b'') if client.sock in ready else b'':
                if bytes([n]) == keyservice.RELEASE and pressed:
                    return RightCtrlOutcome.SERVICE_OK
                pressed = bytes([n]) == keyservice.PRESS
        return RightCtrlOutcome.SERVICE_NOTHING if keys.focus.here else RightCtrlOutcome.NO_FOCUS
    finally:
        client.close()
        os.write(1, keys.focus.request(False, now=True))
        leave(old, False)


def main():
    if os.environ.get('TERM') == 'dumb' and os.isatty(0) and os.isatty(1):
        name = hotkey.configured() or hotkey.FIXED
        print(key_blocks(t('keytest.dumb', key=label(name))))
        return 2
    if not (os.isatty(0) and os.isatty(1)):
        name = hotkey.configured() or hotkey.FIXED
        print(key_blocks(t('keytest.configured', key=label(name))))
        print(t('keytest.no_tty'), file=sys.stderr)
        return 2
    try:
        name = hotkey.configured() or hotkey.FIXED
        terminal, multiplexers = detect()
        found = [t(f'keytest.name.{terminal}') if terminal else t('keytest.name.unknown')]
        found += [t(f'keytest.name.{m}') for m in multiplexers]
        print(t('keytest.found', what=' › '.join(found)))
        owner = hotkey.desktop_owner(name)
        outcome, _ = run_test(name)
        print()
        for line in advice(outcome, terminal, multiplexers, name, owner):
            print(key_blocks(line))
        if outcome != KeyTestOutcome.ABORTED:
            print()
            for line in right_ctrl_advice(run_right_ctrl_test(), multiplexers):
                print(key_blocks(line))
    except KeyboardInterrupt:
        print()
        return 130
    for line in relay_notice():
        print(line)
    return {KeyTestOutcome.OK: 0, KeyTestOutcome.ABORTED: 130}.get(outcome, 1)


if __name__ == '__main__':
    sys.exit(main())
