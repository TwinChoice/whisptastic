#!/usr/bin/python3 -EsB
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""Terminal relay for whisptastic-agent claude, codex-voice and agent-voice: the dictation key works in every terminal.

The agent runs on a private pseudo terminal. Every byte passes through unchanged in both directions, except
the dictation keys: Ctrl+Alt+V and the extra key from the settings (Ctrl+Space unless changed, see
hotkey.py). They open Whisptastic while the conversation stays on screen, in classic and
fullscreen mode alike, in any terminal or multiplexer. In a terminal with the kitty keyboard protocol, Right Ctrl
alone opens it too (see WIDE): a tap records hands-free, a hold records until it is let go. For that the relay asks
the terminal for more key reports than the agent did and turns every key back into the agent's own form. In any other
terminal the Right Ctrl service, when installed, says so while the terminal has the focus (keyservice.py, Focus).
When the text is ready, the relay stores it as a private pending file and presses the agent's own external-editor key
(bridge.AGENTS). The editor (agent-editor, codex-editor, draft-editor) appends the text to the draft. The relay never
types text and never presses Enter. While the agent does not read keys one by one (its terminal is in line mode, Aider
while it answers), the key would only be echoed and wait in the line: the text waits instead.

Around Herdr the relay only passes Right Ctrl on to the panes (HerdrKeys). What one terminal or multiplexer does unlike
the protocol is kept in its adapter (Terminal).

Usage: relay.py --agent NAME -- PROGRAM [ARGS...]   (NAME from bridge.AGENTS, e.g. claude)
       relay.py --herdr -- PROGRAM [ARGS...]        (whisptastic-agent herdr)
       relay.py HOST -- PROGRAM [ARGS...]           (before 1.11.0: HOST is the name shown, the key is Ctrl+G)
"""
from collections import namedtuple
import ctypes
import errno
import fcntl
import functools
import os
import queue
import re
import secrets
import select
import signal
import subprocess
import sys
import termios
import threading
import time
import tty

from backend import VoiceError, disable_core_dumps
import hotkey
import keyservice
import keytest
from bridge import (AGENTS, ALERT_STATES, FAIL_SECONDS, KEEP_SECONDS, LATE_SECONDS, RELAY_ID, RETRY_MARK, TAKE_SECONDS,
                    TAKEN_MTIME_NS, TAKING, Dictation, RelayState, Spare, WaitReason, editor_lock, forget_retries, live_lock,
                    mark_retry, note_user_key, pending_dir, pending_path, retry_mark, taking_path, write_pending)
from i18n import t

CTRL_G = AGENTS['claude'].key  # editor key of launchers that still pass a host name instead of --agent
ESCAPE_GAP = 0.1  # s between an Esc the agent got and the editor key: read together they are Alt+Ctrl+G
ESCAPE_WAIT = 0.03  # a lone ESC at the end of a read waits this long for the rest of a key sequence
DRAIN_SECONDS = 0.5  # how long the relay waits for more output after the agent exited, at most (Relay.drain)
DRAIN_BYTES = 256 * 1024  # and how much it reads at most: far more than a pseudo terminal holds
SUSPEND_BYTES = 64 * 1024  # read at most this before Ctrl+Z stops the relay: a Linux pty holds about 20 KiB
BEHIND_SECONDS = 2.0  # what an agent ended from behind the shell gets before its terminal goes
ENDING_SECONDS = 10.0  # an agent still there this long after SIGTERM or SIGHUP lives on and gets the editor key
PASTE_START, PASTE_END = b'\x1b[200~', b'\x1b[201~'
CSI = re.compile(rb'\x1b\[([0-9:;]*)([\x40-\x7e])')
PRIVATE_MODE = re.compile(rb'\x1b\[\?([0-9;]*)([hl])')
OSC = re.compile(rb'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)')
CTRL_G_KEY = hotkey.Key(('ctrl+g',))
# Escape sequences in the agent's output: OSC (title, links), CSI (colours, cursor) and two byte ones.
ESCAPES = re.compile(rb'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[ -~]')
SHOWN_TAIL = 4096  # bytes of the agent's output kept to read its last line
# Enter in legacy, kitty (13 and keypad 57414, any modifiers and events) and modifyOtherKeys form, and keypad
# Enter in application mode. Removed from the input while a dictation runs, outside of bracketed pastes.
ENTER = re.compile(rb'\r|\n|\x1b\[(?:13|57414)(?::[0-9]*)*(?:;[0-9:]*)*u|\x1b\[27;[0-9]+;13~|\x1bOM')
# Desktop notification for a handover state when no dictation window can show it any more (closed with ×, crashed).
NOTICES = {(RelayState.WAITING, WaitReason.EDITOR): 'relay.editor_open',
           (RelayState.WAITING, WaitReason.BUSY): 'relay.agent_busy',
           (RelayState.NOT_TAKEN, None): 'relay.not_taken',
           (RelayState.FAILED, None): 'relay.failed'}


def csi_key(params, final, key):
    """'press', 'other' (repeat or release, also swallowed) or None if the CSI sequence is not a dictation key."""
    fields = params.split(b';')
    if final == b'~' and len(fields) == 3 and fields[0] == b'27':
        codes, mods, event = [fields[2]], fields[1], b''
    elif final == b'u' and len(fields) >= 2:
        keys = fields[0].split(b':')  # key : shifted key : base layout key (non-Latin layouts)
        # The base layout key only stands in for a key outside ASCII (Cyrillic, Greek). A Latin layout with moved
        # letters (QWERTZ, AZERTY) reports its own letter in keys[0], and that one counts.
        # length first: Python refuses int() of more than 4300 digits, and no key code has more than 7
        wide = len(keys) > 2 and keys[2] and keys[0].isdigit() and len(keys[0]) <= 7 and int(keys[0]) > 127
        codes = [keys[2]] if wide else [keys[0]]
        mods, _, event = fields[1].partition(b':')
    else:
        return None
    try:
        bits = (int(mods) - 1) & ~(64 | 128)  # caps lock and num lock do not matter
        if not any((int(c), bits) in key.csi for c in codes):
            return None
    except ValueError:
        return None
    return 'press' if event in (b'', b'1') else 'other'


def editor_press(data):
    """True if these bytes for the agent hold a Ctrl+G press, the editor key of the agents that get retries."""
    data = OSC.sub(b'', data)  # a terminal's answer can end in the same byte as a legacy Ctrl+G
    return b'\x07' in data or any(csi_key(*match.groups(), CTRL_G_KEY) == 'press' for match in CSI.finditer(data))


def escape_press(params, final):
    """A plain Esc press in kitty (27u) or modifyOtherKeys (27;1;27~) form; repeat, release and Ctrl/Alt+Esc are not."""
    fields = params.split(b';')
    if final == b'u':
        code = fields[0].split(b':')[0]
        mods, _, event = (fields[1] if len(fields) > 1 else b'').partition(b':')
    elif final == b'~' and len(fields) == 3 and fields[0] == b'27':
        code, mods, event = fields[2], fields[1], b''
    else:
        return False
    try:
        return code == b'27' and (int(mods or b'1') - 1) & ~(64 | 128) == 0 and event in (b'', b'1')
    except ValueError:
        return False


# Right Ctrl alone as a dictation key in the terminal, with the kitty keyboard protocol
# (https://sw.kovidgoyal.net/kitty/keyboard-protocol/). A terminal reports a key that types nothing, like a bare Right
# Ctrl, only with flag 8 (all keys as escape codes) and its release only with flag 2 (event types). The agent asks for
# its own flags (Claude Code 5, Codex 7). While the relay listens for Right Ctrl it adds WIDE to them and turns every
# other key back into what the agent asked for (narrow), so the agent sees the same bytes as without the relay. 16 adds
# the text of a key: an umlaut, AltGr+Q or a dead key arrives as the text the layout made.
WIDE = 2 | 8 | 16
RIGHT_CTRL = 57448
# Herdr 0.9.5 drops a modifier key pressed alone, its press and its release, but passes F25 on with both (F26 and higher
# it drops too). Around Herdr, Right Ctrl therefore travels as F25 (HerdrKeys) and the relay in the pane takes either.
HERDR_RIGHT_CTRL = 57388
RIGHT_CTRL_CODES = (RIGHT_CTRL, HERDR_RIGHT_CTRL)
RIGHT_CTRL_KEY = re.compile(rb'\x1b\[(%d(?:[:;][0-9:;]*)?)(u)' % RIGHT_CTRL)
# What a held Ctrl can send besides a key with the Ctrl bit: a control byte, except those of Backspace, Tab and Enter,
# or a sequence cut off by the end of a read.
CTRL_TYPED = re.compile(rb'[\x00-\x07\x0b\x0c\x0e-\x1a\x1c-\x1f]|\x1b\[[0-?]*[ -/]*\Z')
# The start of a Right Ctrl sequence cut off by the end of a read: held until the rest arrives.
RIGHT_CTRL_CUT = re.compile(rb'\x1b(?:\[(?:5(?:7(?:4(?:4(?:8[0-9:;]{0,32})?)?)?)?)?)?\Z')
# What Herdr gets for Right Ctrl. HERDR_OTHER, F25 with Shift, ends a hold without a dictation: another key was pressed.
HERDR_PRESS, HERDR_REPEAT, HERDR_RELEASE, HERDR_OTHER = (
    b'\x1b[%d;%su' % (HERDR_RIGHT_CTRL, form) for form in (b'5', b'5:2', b'5:3', b'6'))
# F25 as Herdr passes it to a program without the kitty protocol (Aider): the relay keeps it, it would become text.
HERDR_LEGACY = re.compile(rb'\x1b\[46;[56]~')
SHIFT, ALT, CTRL, SUPER, HYPER, META, CAPS_LOCK, NUM_LOCK = 1, 2, 4, 8, 16, 32, 64, 128
LOCKS = CAPS_LOCK | NUM_LOCK
MODIFIER_KEYS = range(57441, 57455)  # left shift ... iso level 5 shift: reported only with flag 8
LOCK_KEYS = range(57358, 57361)  # caps lock, scroll lock, num lock: reported only with flag 8
PRIVATE_USE = range(57344, 63744)  # keys without text (F13, media keys, keypad navigation ...)
ENTER_KEYS = (13, 57414)  # Enter, keypad Enter
PRESS, REPEAT, RELEASE = 1, 2, 3
# Keypad keys without text (Num Lock off) as the keys they stand for in legacy encoding: (number, final).
KEYPAD = {57417: (1, b'D'), 57418: (1, b'C'), 57419: (1, b'A'), 57420: (1, b'B'), 57421: (5, b'~'),
          57422: (6, b'~'), 57423: (1, b'H'), 57424: (1, b'F'), 57425: (2, b'~'), 57426: (3, b'~'), 57427: (1, b'E')}
# F1-F4 as some terminals report them with the protocol on (CSI 11~ ... CSI 14~); legacy encoding uses SS3 P ... S.
OLD_F1_F4 = {11: b'P', 12: b'Q', 13: b'R', 14: b'S'}
# Ctrl+key in legacy encoding (the protocol's ctrl mapping table): letters are 1-26, these keys have their own byte.
CTRL_BYTES = {' ': 0, '@': 0, '2': 0, '3': 27, '[': 27, '4': 28, '\\': 28, '5': 29, ']': 29, '6': 30, '^': 30, '~': 30,
              '7': 31, '_': 31, '/': 31, '8': 127, '?': 127}
STACK_LIMIT = 32
# The agent's requests to the terminal: kitty flags (push >, pop <, set =, query ?), private modes (screens, DECCKM)
# and the full reset RIS. KITTY_TAIL is an unfinished one at the end of a read.
KITTY_OUT = re.compile(rb'\x1b\[([<>=?])([0-9;]*)u|\x1b\[\?([0-9;]*)([hl])|\x1bc')
KITTY_TAIL = re.compile(rb'\x1b(?:\[[<>=?]?[0-9;]*)?\Z')
# The agent's output ends inside an escape sequence (CSI, OSC and other strings, ESC with intermediates): the terminal
# would read a request of the relay as part of it.
UNFINISHED = re.compile(rb'\x1b(?:\[[0-?]*[ -/]*|[\]P_^X][^\x07\x1b]*|[ -/]+)?\Z')
ALT_SCREENS = frozenset({b'1049', b'1047', b'47'})
FLAGS_REPLY = re.compile(rb'\x1b\[\?([0-9]{1,4})u')
KEY_FINALS = (b'u', b'~', b'A', b'B', b'C', b'D', b'E', b'F', b'H', b'P', b'Q', b'R', b'S')
FOCUS_IN, FOCUS_OUT = b'\x1b[I', b'\x1b[O'  # the terminal got or lost the focus (focus reports, ?1004h)
FOCUS_ON, FOCUS_OFF = b'\x1b[?1004h', b'\x1b[?1004l'
FOCUS_QUERY = b'\x1b[?1004$p'  # does the terminal know focus reports? (DECRQM)
FOCUS_ANSWER = re.compile(rb'\x1b\[\?1004;([0-9])\$y')
PRIVATE_CSI = re.compile(rb'\x1b\[[<=>?][0-9:;]*[ -/]*[\x40-\x7e]')  # answers (DA1, DECRQM ...) and SGR mouse reports
SERVICE_AFTER = 3.0  # s for the agent to ask its terminal for the kitty keyboard protocol (Aider never does)
KEY, BLUR = 'key', 'blur'  # KeyFilter.gestures besides Right Ctrl's PRESS, REPEAT and RELEASE
CHORD = 'chord'  # Right Ctrl pressed or repeated while Shift, Alt or Super is down
HELD = 'held'  # HerdrKeys measured a hold already; a terminal's own REPEAT comes as early as the user's repeat delay
CANCEL = 'cancel'  # the press that waits to become a tap or a hold was none
# A release that may only mean the focus is going (RELEASE is one that happened). Terminal holds it back for BLUR_WAIT:
# the lost focus, which may come in a later read, drops it.
LET_GO = 'let go'
BLUR_WAIT = 0.05  # s to wait for that focus report
# s. XWayland under sway reports the lost focus and then at once a focus that is not there (xterm with the pointer over
# it): a focus gained this soon after a lost one is checked against the X server.
BOUNCE_WAIT = 0.1
SERVICE_EVENTS = {keyservice.PRESS: PRESS, keyservice.OTHER: KEY, keyservice.RELEASE: RELEASE}


def number(field, default):
    """A decimal field of an escape sequence; default when empty or not a sane number."""
    return int(field) if field.isdigit() and len(field) <= 7 else default


class AgentFlags:
    """The agent's kitty keyboard flags as the terminal keeps them: one stack per screen, the top entry counts.

    Read from the agent's output all the time. While wide, the relay changes the agent's requests on their way to the
    terminal so that the terminal's top entry holds the agent's flags plus WIDE and every entry below the agent's own:
    a pop, a crash of the agent or a screen switch never leaves WIDE behind, and narrow() sees what the agent expects.
    The terminal answers queries in order, from the agent and from the relay alike (asked)."""

    def __init__(self):
        self.reset()
        self.wide = False
        self.held = b''  # an unfinished request at the end of the agent's output, while wide
        self.held_since = 0.0
        self.tail = b''  # the same, while not wide: it is out already and only read along
        self.asked = []  # who waits for the next answers to CSI ? u, oldest first: 'agent' or 'relay'
        self.changed = True  # a request since the agent's last query: the terminal's answer is older than the stack

    def reset(self):
        self.stacks = [[0], [0]]  # main screen, alternate screen
        self.alt = 0
        self.cursor_keys = False  # DECCKM: unmodified arrows, Home and End as SS3 A

    @property
    def flags(self):
        return self.stacks[self.alt][-1]

    def mark(self, wide):
        """The request that sets the terminal's top entry: the agent's flags, plus WIDE while wide."""
        return b'\x1b[=%d;1u' % (self.flags | (WIDE if wide else 0))

    def widen(self):
        """Bytes for the terminal: WIDE on, the relay asks back whether it was taken (answer to checked). Nothing while
        the agent's output stopped inside an escape sequence: the relay tries again after the agent's next output."""
        if self.wide or UNFINISHED.match(self.tail):
            return b''
        self.wide = True
        self.tail = b''
        self.ask('relay')
        return self.mark(True) + keytest.QUERY

    def narrow_terminal(self):
        """Bytes for the terminal: back to exactly the agent's flags. Before an unfinished request of the agent, which
        would otherwise end in the middle of ours."""
        if not self.wide:
            return b''
        self.wide = False
        held, self.held = self.held, b''
        self.tail = held
        return self.mark(False) + held

    def ask(self, who):
        self.asked.append(who)
        del self.asked[:-16]  # a terminal that stops answering never grows the list

    def answer(self, value):
        """An answer CSI ? value u from the terminal: (who asked, the answer for them). The relay gets the terminal's
        own flags, the agent the flags it asked for."""
        who = self.asked.pop(0) if self.asked else 'agent'
        if who == 'relay':
            return who, value
        if not self.wide and not self.changed:
            self.stacks[self.alt][-1] = value  # the terminal knows better: flags set before the relay started
        return who, (self.flags if self.wide else value)

    def deadline(self):
        return self.held_since + ESCAPE_WAIT if self.held else None

    def flush(self):
        held, self.held = self.held, b''
        return held

    def output(self, data):
        """The agent's output as it goes to the terminal."""
        if not self.wide:
            seen = self.tail + data
            for match in KITTY_OUT.finditer(seen):
                if match.end() > len(self.tail):
                    self.apply(match)
            self.tail = keytest.tail(seen)
            return data
        data = self.held + data
        end = len(data)
        tail = KITTY_TAIL.search(data, max(0, end - 64))
        if tail:
            end = tail.start()
            if not self.held or data[end:] != self.held:
                self.held_since = time.monotonic()
        self.held = data[end:]
        out = bytearray()
        done = 0
        for match in KITTY_OUT.finditer(data, 0, end):
            out += data[done:match.start()]
            out += self.apply(match)
            done = match.end()
        out += data[done:end]
        return bytes(out)

    def apply(self, match):
        """Follow one request of the agent. Returns what the terminal gets instead while wide."""
        wide = self.wide
        if match.group(0) == b'\x1bc':  # full reset: the terminal forgets its flags and leaves the alternate screen
            self.reset()
            return match.group(0) + (self.mark(True) if wide else b'')
        if match.group(1) is None:
            modes = match.group(3).split(b';')
            on = match.group(4) == b'h'
            if b'1' in modes:
                self.cursor_keys = on
            if ALT_SCREENS & set(modes) and int(on) != self.alt:
                before = self.mark(False) if wide else b''
                self.alt = int(on)
                return before + match.group(0) + (self.mark(True) if wide else b'')
            return match.group(0)
        kind, fields = match.group(1), match.group(2).split(b';')
        stack = self.stacks[self.alt]
        if kind == b'?':
            self.ask('agent')
            self.changed = False
            return match.group(0)
        self.changed = True
        if kind == b'>':
            flags = number(fields[0], 0)
            before = self.mark(False) if wide else b''
            stack.append(flags)
            if len(stack) > STACK_LIMIT:
                del stack[0]
            return before + b'\x1b[>%du' % (flags | WIDE) if wide else match.group(0)
        if kind == b'<':
            for _ in range(min(number(fields[0], 1) or 1, STACK_LIMIT + 1)):
                if len(stack) > 1:
                    stack.pop()
                else:
                    stack[0] = 0  # popped empty: all flags off
            return match.group(0) + self.mark(True) if wide else match.group(0)
        flags, mode = number(fields[0], 0), number(fields[1], 1) if len(fields) > 1 else 1
        if mode == 1:
            stack[-1] = flags
        elif mode == 2:
            stack[-1] |= flags
        elif mode == 3:
            stack[-1] &= ~flags
        return self.mark(True) if wide else match.group(0)


def chord(event):
    """A key event with a modifier besides Ctrl and the lock keys."""
    return bool((event.mods - 1) & ~(CTRL | LOCKS))


# What one terminal program or multiplexer does unlike the protocol, one adapter each (Terminal). The shared key logic
# (Relay.gestures) sees only the events that come out of them and names no terminal.
#
# The environment cannot name the terminal: its variables are inherited by terminals started from another one and lost
# over ssh and in multiplexers. So the adapters of terminals are always active, and an edit to one reaches every terminal:
# every Right Ctrl release is held back as Ghostty needs it, a lone repeat is read as kitty's and the X server is asked
# after any bounced focus. Only the adapters of multiplexers depend on the environment.
class Adapter:
    """One terminal's part: a subclass changes only what its terminal does unlike the protocol."""

    def right_ctrl(self, event):
        """The gesture a key event in CSI u form stands for where this terminal reports Right Ctrl its own way, else
        None."""

    def swallows(self, sequence):
        """True for bytes of this terminal that the agent must not get."""
        return False

    def follow(self, gesture, pending, idle):
        """gesture, or what this terminal meant by it. pending: a press waits to become a tap or a hold. idle: no
        dictation runs."""
        return gesture

    def reset(self):
        """The terminal stopped reporting Right Ctrl."""

    def trusts_focus(self, bounced):
        """Is a reported gain of focus true? bounced: it came right after a loss (BOUNCE_WAIT)."""
        return True

    def trusts_typing(self):
        """Does a key typed here prove the focus, because a loss of it would be reported?"""
        return True


class DefaultAdapter(Adapter):
    """A terminal that follows the protocol: what every other adapter leaves unclaimed."""

    def right_ctrl(self, event):
        if event.code != RIGHT_CTRL:
            return None
        return CHORD if event.event != RELEASE and chord(event) else event.event


class HerdrAdapter(Adapter):
    """Herdr: Right Ctrl arrives as F25 (HerdrKeys). Its repeat is a hold measured already, and a lost focus is
    reported after a release of every key still down."""

    def right_ctrl(self, event):
        if event.code != HERDR_RIGHT_CTRL:
            return None
        if event.event == RELEASE:
            return LET_GO
        if chord(event):
            return CHORD
        return HELD if event.event == REPEAT else event.event

    def swallows(self, sequence):
        return bool(HERDR_LEGACY.fullmatch(sequence))


class GhosttyAdapter(Adapter):
    """Ghostty reports every key still down as let go right before it reports the lost focus, whether the dictation
    window a hold opens took it or the user went elsewhere with the key down.

    No stream shows which terminal sent a release, so this holds back the release of every terminal: a tap and the end
    of a hold wait BLUR_WAIT everywhere."""

    def right_ctrl(self, event):
        if event.code == RIGHT_CTRL and event.event == RELEASE:
            return LET_GO


class KittyAdapter(Adapter):
    """kitty 0.47.1 keeps a key listed as down when the dictation window took the focus before it was let go, and
    reports the next press as a repeat. It keeps one list for all its tabs and splits, so that repeat can reach a relay
    that never saw the first press. This tells such a repeat from one of a held key."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.guessed = False  # the last press was such a repeat
        self.repeating = False  # held, seen by its repeats or a combination: no repeat is a press while this stays

    def follow(self, gesture, pending, idle):
        """CANCEL: the repeat that was taken for a press was one of a key held all along."""
        if gesture in (PRESS, RELEASE, LET_GO):
            self.guessed = self.repeating = False
        elif gesture == CHORD:
            self.repeating = True  # the modifier may be let go first, and Right Ctrl then repeats on its own
        elif gesture == KEY and pending:
            self.repeating = True  # only while pending: a release seen elsewhere must not make later typing count
        elif gesture == BLUR:
            self.repeating = False  # the release may go to whatever took the focus
        elif gesture == REPEAT and pending and self.guessed:
            self.repeating = True  # a second repeat: nothing was pressed anew
            return CANCEL
        elif gesture == REPEAT and not pending and idle and not self.repeating:
            self.guessed = True
            return PRESS
        return gesture


class ZellijAdapter(Adapter):
    """zellij 0.46.1 says a pane got the focus right after it lost it, and nothing when it really gets it."""

    def trusts_focus(self, bounced):
        return 'zellij' not in keytest.detect()[1]

    def trusts_typing(self):
        return 'zellij' not in keytest.detect()[1]


class XtermAdapter(Adapter):
    """xterm on XWayland under sway reports the lost focus and then at once a focus that is not there, with the pointer
    over it."""

    def trusts_focus(self, bounced):
        return not (bounced and xwayland_focus_elsewhere())


class TmuxAdapter(Adapter):
    """tmux claims to know focus reports even while its option focus-events keeps them away."""

    def trusts_typing(self):
        return 'tmux' not in keytest.detect()[1] or tmux_reports_focus()


class ScreenAdapter(Adapter):
    """Of screen nobody knows whether it reports the focus."""

    def trusts_typing(self):
        return 'screen' not in keytest.detect()[1]


class Terminal:
    """The adapters together: what the terminal's bytes mean, as press, repeat, release and focus."""

    def __init__(self):
        # in the order asked, the default last: in zellij no X server is asked, and tmux inside screen or zellij is not
        # asked either
        self.adapters = (HerdrAdapter(), GhosttyAdapter(), KittyAdapter(), ZellijAdapter(), XtermAdapter(),
                         ScreenAdapter(), TmuxAdapter(), DefaultAdapter())
        self.release_due = None  # when a LET_GO counts as a RELEASE, unless the focus is lost first

    def right_ctrl(self, event):
        """The gesture of a key event in CSI u form, None when it is not Right Ctrl."""
        for adapter in self.adapters:
            gesture = adapter.right_ctrl(event)
            if gesture is not None:
                return gesture
        return None

    def swallows(self, sequence):
        return any(adapter.swallows(sequence) for adapter in self.adapters)

    def follow(self, gesture, pending, idle):
        for adapter in self.adapters:
            gesture = adapter.follow(gesture, pending, idle)
        return KEY if gesture == CHORD else gesture  # a combination is a key like any other

    def events(self, gesture, state):
        """The clean events gesture stands for, in order: PRESS, REPEAT, HELD, RELEASE, KEY, BLUR or CANCEL.
        state() gives (pending, idle) for follow, asked once the events before took effect."""
        if self.release_due is not None:
            self.release_due = None
            if gesture != BLUR:  # else no release: a hold goes on, and the window that took the focus sees its release
                yield RELEASE
        meant = self.follow(gesture, *state())
        if gesture == LET_GO:
            self.release_due = time.monotonic() + BLUR_WAIT
        else:
            yield meant

    def flush(self):
        """The release that was held back: the focus stayed."""
        self.release_due = None
        return RELEASE

    def reset(self):
        self.release_due = None
        for adapter in self.adapters:
            adapter.reset()

    def trusts_focus(self, bounced):
        return all(adapter.trusts_focus(bounced) for adapter in self.adapters)

    def trusts_typing(self):
        return all(adapter.trusts_typing() for adapter in self.adapters)


class Focus:
    """Does the user's terminal have the focus? Asked while the relay listens for Right Ctrl: the Right Ctrl service
    knows keys but no windows, and a terminal's own release may come from losing the focus (LET_GO). The agent sees the
    reports only when it asked for them itself."""

    def __init__(self, terminal):
        self.terminal = terminal
        self.wanted = False  # by the relay
        self.agent = False  # by the agent
        self.on = False  # what the terminal was told last
        self.here = None  # None: not known
        self.asked = 0  # FOCUS_QUERY without an answer so far
        self.lost_at = None  # when the last FOCUS_OUT came
        self.reports = False  # the terminal knows focus reports, so it would say that it lost the focus
        self.tail = b''

    def agent_output(self, data):
        seen = self.tail + data
        for match in KITTY_OUT.finditer(seen):
            if match.end() <= len(self.tail):
                continue
            if match.group(0) == b'\x1bc':
                self.agent = self.on = False
            elif match.group(3) is not None and b'1004' in match.group(3).split(b';'):
                self.agent = self.on = match.group(4) == b'h'
        self.tail = keytest.tail(seen)

    def request(self, wanted, now=False):
        """Bytes for the terminal that switch focus reports on or off. Later when the agent's output stopped inside an
        escape sequence, unless now (the agent is gone or stopped)."""
        if UNFINISHED.match(self.tail) and not now:
            return b''
        out = b''
        if self.on != (wanted or self.agent):
            self.on = not self.on
            out = FOCUS_ON if self.on else FOCUS_OFF
            if not self.on:
                self.here = None
        if wanted and not self.wanted and self.here is None:
            self.asked += 1
            out += FOCUS_QUERY  # some terminals report the current state at once, others only the next change
        self.wanted = wanted
        return out

    def report(self, sequence):
        """FOCUS_IN or FOCUS_OUT from the terminal. Returns what the agent gets."""
        now = time.monotonic()
        if sequence == FOCUS_OUT:
            self.lost_at, self.here = now, False
        else:
            bounced = self.lost_at is not None and now - self.lost_at < BOUNCE_WAIT
            self.here = self.terminal.trusts_focus(bounced)
        return b'' if self.on and not self.agent else sequence

    def answer(self, state):
        """An answer to FOCUS_QUERY. False when the agent asked."""
        if not self.asked:
            return False
        self.asked -= 1
        self.reports = state in b'123'
        return True

    def typed(self, data):
        """One read from the terminal. A key typed there proves the focus as long as nothing was reported yet; longer
        reads and escape sequences may be answers of the terminal."""
        if (self.here is None and self.reports and len(data) <= 4 and b'\x1b' not in data
                and self.terminal.trusts_typing()):
            self.here = True


def xwayland_focus_elsewhere():
    """True when the display is XWayland and no X window has the keyboard: wlroots (sway) then leaves the X focus on
    None (0) or PointerRoot (1), and a terminal under the pointer takes PointerRoot for its own focus. On a real X server
    PointerRoot is a focus mode of its own, so only XWayland counts."""
    if not os.environ.get('DISPLAY') or keyservice.remote():
        return False
    try:
        x11 = ctypes.CDLL('libX11.so.6')
    except OSError:
        return False
    pointer, int_pointer = ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
    x11.XOpenDisplay.argtypes, x11.XOpenDisplay.restype = [ctypes.c_char_p], pointer
    x11.XQueryExtension.argtypes = [pointer, ctypes.c_char_p, int_pointer, int_pointer, int_pointer]
    x11.XGetInputFocus.argtypes = [pointer, ctypes.POINTER(ctypes.c_ulong), int_pointer]
    x11.XCloseDisplay.argtypes = [pointer]
    # opened for this one question: Xlib ends the whole process when a connection it holds breaks
    display = x11.XOpenDisplay(None)
    if not display:
        return False
    try:
        unused = ctypes.c_int()
        if not x11.XQueryExtension(display, b'XWAYLAND', unused, unused, unused):
            return False
        window = ctypes.c_ulong()
        x11.XGetInputFocus(display, window, unused)
        return window.value <= 1
    finally:
        x11.XCloseDisplay(display)


@functools.lru_cache(maxsize=None)
def tmux_reports_focus():
    """Is tmux's option focus-events on? It is off by default, and a pane taken for focused once would then hear Right
    Ctrl pressed in every other window."""
    try:
        answer = subprocess.run(['tmux', 'show-options', '-gv', 'focus-events'], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return answer.stdout.strip() == b'on'


KeyEvent = namedtuple('KeyEvent', 'code keys mods event text number final')


def key_event(params, final):
    """A key the terminal reports in kitty form (CSI ... u, CSI number ; mods[:event] ~ or letter), else None.
    keys is the first field as sent (key code with alternate keys), text the code points of field 3."""
    fields = params.split(b';')
    if len(fields) > 3 or (final != b'u' and len(fields) > 2):
        return None  # modifyOtherKeys (CSI 27 ; mods ; code ~) and anything else: not ours to change
    mods, _, event = (fields[1] if len(fields) > 1 else b'').partition(b':')
    if final == b'R' and not event:
        return None  # CSI row ; column R is a cursor position report, F3 has CSI 13 ~ in the protocol
    keys = fields[0].split(b':')
    if (len(keys) > 3 or (event and not event.isdigit()) or len(params) > 96):
        return None
    text = ''.join(chr(c) for c in (int(t) for t in fields[2].split(b':') if t) if 32 <= c < 0x110000
                   and not 0x7f <= c < 0xa0) if len(fields) > 2 else ''
    first = number(keys[0], 0)
    return KeyEvent(first if final == b'u' else 0, fields[0], number(mods, 1), number(event, PRESS), text,
                    first or 1, final)


def legacy_function(number_, final, mods, cursor_keys):
    """A functional key (arrow, Home, F1, Delete ...) in legacy encoding."""
    if final in OLD_F1_F4.values() or (final == b'~' and number_ in OLD_F1_F4):
        letter = final if final != b'~' else OLD_F1_F4[number_]
        if not mods:
            return b'\x1bO' + letter
        return b'\x1b[13;%d~' % (mods + 1) if letter == b'R' else b'\x1b[1;%d' % (mods + 1) + letter
    if mods:
        return b'\x1b[%d;%d' % (number_, mods + 1) + final
    if final == b'~':
        return b'\x1b[%d~' % number_
    return (b'\x1bO' if cursor_keys and final in b'ABCDHF' else b'\x1b[') + final


def kitty_key(event, flags, final=b'u', number_=None, mods=None):
    """event in kitty form for an agent with these flags: alternate keys only with 4, the event type only with 2, the
    text only with 16, lock modifiers only with 8."""
    mods = event.mods - 1 if mods is None else mods
    if not flags & 8:
        mods &= ~LOCKS
    kind = b':%d' % event.event if flags & 2 and event.event != PRESS else b''
    text = b':'.join(b'%d' % ord(c) for c in event.text) if flags & 16 and event.text else b''
    if final == b'u':
        head = event.keys if flags & 4 else event.keys.split(b':')[0]
    else:
        head = b'%d' % (number_ or 1)
    if text:
        return b'\x1b[%s;%d%s;%su' % (head, mods + 1, kind, text)
    if mods or kind:
        return b'\x1b[%s;%d%s' % (head, mods + 1, kind) + final
    if final != b'u' and final != b'~' and head == b'1':
        return b'\x1b[' + final
    return b'\x1b[%s' % head + final


def narrow(event, flags, cursor_keys=False):
    """The bytes a terminal sends for this key when only the agent's own flags are on (see WIDE)."""
    if event.event == RELEASE and not flags & 2:
        return b''
    if event.event == REPEAT and not flags & 2:
        event = event._replace(event=PRESS)
    code = event.code
    if flags & 8:
        return kitty_key(event, flags, event.final, event.number)
    if code in MODIFIER_KEYS or code in LOCK_KEYS:
        return b''
    mods = (event.mods - 1) & ~LOCKS
    typing = not mods & ~SHIFT  # nothing but Shift: a key that types its text
    if event.final == b'u' and code not in (9, 13, 27, 127, 57414) and typing and (
            event.text or (32 <= code < 0x110000 and code not in PRIVATE_USE)):
        if event.event == RELEASE:
            return kitty_key(event, flags)  # the press is text, its release an escape code (as kitty, Konsole, Herdr)
        text = event.text or chr(code)
        return (text.upper() if mods & SHIFT and not event.text else text).encode('utf-8', 'surrogatepass')
    if event.event == RELEASE and code in (9, 13, 127) and (not mods or not flags & 1):
        return b''  # unmodified Enter, Tab and Backspace have no release without flag 8, so a shell stays usable
    if event.event != PRESS:
        return kitty_key(event, flags, event.final, event.number)
    alt = b'\x1b' if mods & ALT else b''
    if code in ENTER_KEYS:
        if flags & 1 and mods:
            return kitty_key(event, flags)
        return alt + b'\r'
    if code == 27:
        return kitty_key(event, flags) if flags & 1 else alt + b'\x1b'
    if code == 127:
        if flags & 1 and mods:
            return kitty_key(event, flags)
        return alt + (b'\x08' if mods & CTRL else b'\x7f')
    if code == 9:
        if flags & 1 and mods:
            return kitty_key(event, flags)
        return alt + (b'\x1b[Z' if mods & SHIFT else b'\t')
    if event.final != b'u' or code in KEYPAD:
        number_, final = KEYPAD.get(code, (event.number, event.final))
        if flags & 1 and code in KEYPAD:
            return kitty_key(event, flags)
        return legacy_function(number_, final, mods, cursor_keys)
    if flags & 1 or code in PRIVATE_USE or mods & (SUPER | HYPER | META):
        return kitty_key(event, flags)  # keys without a legacy form (F13, media, Super with a text key) are CSI u
    # legacy Ctrl and Alt with a text key: ESC in front for Alt, the control byte for Ctrl
    char = chr(code) if 0 < code < 0x110000 else ''
    if mods & CTRL and char.isascii() and char:
        lower = char.lower()
        if 'a' <= lower <= 'z':
            return alt + bytes([ord(lower) - 96])
        if lower in CTRL_BYTES:
            return alt + bytes([CTRL_BYTES[lower]])
    text = event.text or (char.upper() if mods & SHIFT else char)
    return alt + text.encode('utf-8', 'surrogatepass')


class KeyFilter:
    """Splits terminal input into bytes for the agent and presses of a dictation key (hotkey.Key).

    Key sequences may arrive split over several reads, so an incomplete escape sequence or the beginning of a
    legacy key (Konsole's Super prefix C-x @ s) is held back until it is complete or ESCAPE_WAIT passed.
    Inside a bracketed paste nothing is interpreted.
    """

    def __init__(self, key=None):
        self.key = key or hotkey.Key((hotkey.FIXED,))
        self.held = b''
        self.held_since = 0.0
        self.paste = False
        self.paste_allowed = True  # the relay follows the agent's bracketed paste mode (?2004h/l)
        self.block_enter = False  # while Whisptastic is open: Enter must not send the agent's draft
        self.escapes = 0  # plain Esc presses passed to the agent, counted for the relay (Relay.escaped)
        self.flags = None  # the relay's AgentFlags: while wide, keys go to the agent through narrow()
        self.gestures = []  # while wide, in order: Right Ctrl, KEY (any other key), CHORD, BLUR; see Terminal.events
        # Right Ctrl is PRESS, REPEAT or LET_GO from the terminal, PRESS, REPEAT or RELEASE from the service
        self.checked = []  # the terminal's answers to the relay's own CSI ? u (AgentFlags.widen)
        self.terminal = Terminal()
        self.focus = Focus(self.terminal)

    def deadline(self):
        """When held bytes have to go out, or None."""
        return self.held_since + ESCAPE_WAIT if self.held and not self.paste else None

    def feed(self, data):
        """Returns (bytes for the agent, number of key presses)."""
        before = self.held
        out, presses = self._feed(self.held + data)
        if self.held and not (before and self.held == before + data):  # not just the same sequence growing
            self.held_since = time.monotonic()  # a new incomplete sequence gets its own full wait
        return out, presses

    def typed(self, out, chunk):
        """Bytes outside a paste: without Enter while block_enter is set."""
        if not self.block_enter:
            out += chunk
            return
        for n, part in enumerate(ENTER.split(chunk)):
            if n:
                self.taken(out)
            out += part

    @staticmethod
    def taken(out):
        """Bytes were taken out right here. A bare ESC or an Alt+key (ESC and one byte) right before them goes too:
        next to the following bytes it would form a key nobody pressed (ESC O + "M" is keypad Enter, ESC [ + "13u"
        is Enter), and a bare ESC on its own interrupts Claude."""
        while (cut := out.rfind(b'\x1b', max(len(out) - 2, 0))) >= 0:
            del out[cut:]

    def next_special(self, data, i):
        """Index of the next ESC or first byte of a legacy key from i on, or -1."""
        found = [n for n in (data.find(bytes([b]), i) for b in self.key.starts | {0x1b}) if n >= 0]
        return min(found) if found else -1

    def wide(self):
        return self.flags is not None and self.flags.wide

    def note(self, gesture):
        if self.wide():
            self.gestures.append(gesture)

    def narrowed(self, out, match):
        """A CSI sequence while wide: a key goes to the agent as it asked for it (narrow), Right Ctrl is the relay's.
        False when it is no key."""
        final = match.group(2)
        event = key_event(match.group(1), final) if final in KEY_FINALS else None
        if event is None:
            return False
        gesture = self.terminal.right_ctrl(event) if final == b'u' else None
        if gesture is not None:
            event = event._replace(code=RIGHT_CTRL, keys=b'%d' % RIGHT_CTRL, number=RIGHT_CTRL)
            self.gestures.append(gesture)
            if not self.flags.flags & 8:
                return True  # only an agent that asked for every key gets a bare modifier
        elif event.event != RELEASE:
            self.gestures.append(KEY)
        self.escapes += escape_press(match.group(1), final)
        self.typed(out, narrow(event, self.flags.flags, self.flags.cursor_keys))
        return True

    def _feed(self, data):
        self.held = b''
        out = bytearray()
        presses = 0
        i = 0
        while i < len(data):
            if self.paste:
                end = data.find(PASTE_END, i)
                if end < 0:
                    # keep a possible partial end marker for the next read
                    keep = next((k for k in range(min(len(PASTE_END) - 1, len(data) - i), 0, -1)
                                 if PASTE_END.startswith(data[len(data) - k:])), 0)
                    out += data[i:len(data) - keep]
                    self.held = data[len(data) - keep:]
                    return bytes(out), presses
                out += data[i:end + len(PASTE_END)]
                i = end + len(PASTE_END)
                self.paste = False
                continue
            esc = self.next_special(data, i)
            if esc < 0:
                self.note(KEY)
                self.typed(out, data[i:])
                break
            if esc > i:
                self.note(KEY)  # legacy bytes: some terminals send text and Ctrl+letter that way even when wide
            self.typed(out, data[i:esc])
            rest = data[esc:]
            if rest.startswith(PASTE_START) and self.paste_allowed:
                self.note(KEY)
                out += PASTE_START
                i = esc + len(PASTE_START)
                self.paste = True
                continue
            length = self.key.full(rest)
            if length and not (rest[0] == 0x1b and esc > 0 and data[esc - 1] == 0x1b):
                self.note(KEY)
                presses += 1
                self.taken(out)
                i = esc + length
                continue
            if self.key.partial(rest) or rest in (b'\x1b', b'\x1bO'):  # ESC O: keypad Enter may follow
                self.held = rest  # wait for the rest or for ESCAPE_WAIT
                break
            if rest[0] != 0x1b:
                self.note(KEY)
                self.typed(out, rest[:1])  # a byte a legacy key starts with, here on its own (Ctrl+X)
                i = esc + 1
                continue
            if rest[1:2] == b'\x1b':
                self.note(KEY)
                out += b'\x1b'  # ESC pressed twice: the second one may start a sequence
                self.escapes += 1
                i = esc + 1
                continue
            if self.block_enter and (rest[1:2] in (b'\r', b'\n') or rest.startswith(b'\x1bOM')):
                self.note(KEY)
                i = esc + (3 if rest[1:2] == b'O' else 2)  # Alt+Enter, keypad Enter: dropped whole, no bare ESC
                self.taken(out)
                continue
            if rest[1:2] != b'[':
                self.note(KEY)
                out += rest[:2]  # Alt+key or another escape, passes through
                i = esc + 2
                continue
            reply = FLAGS_REPLY.match(rest)
            if reply and self.flags is not None:
                who, value = self.flags.answer(int(reply.group(1)))
                if who == 'relay':
                    self.checked.append(value)  # the relay asked, the agent never did: not for the agent
                else:
                    out += b'\x1b[?%du' % value
                i = esc + reply.end()
                continue
            private = PRIVATE_CSI.match(rest)
            if private:
                focus = FOCUS_ANSWER.fullmatch(private.group(0))
                if not (focus and self.focus.answer(focus.group(1))):
                    out += private.group(0)  # an answer of the terminal or a mouse report: no key
                i = esc + private.end()
                continue
            match = CSI.match(rest)
            if match is None:
                if re.fullmatch(rb'\x1b\[(?:[0-9:;]*|[<=>?][0-9:;]*[ -/]*)', rest) and len(rest) < 64:
                    self.held = rest  # CSI not complete yet
                    break
                self.note(KEY)
                out += rest[:2]
                i = esc + 2
                continue
            kind = csi_key(match.group(1), match.group(2), self.key)
            if match.group(0) in (FOCUS_IN, FOCUS_OUT):
                out += self.focus.report(match.group(0))
                if match.group(0) == FOCUS_OUT:
                    self.gestures.append(BLUR)
            elif self.terminal.swallows(match.group(0)):
                pass
            elif kind is None:
                if self.wide() and self.narrowed(out, match):
                    pass
                elif not (self.block_enter and ENTER.fullmatch(match.group(0))):
                    out += match.group(0)
                    self.escapes += escape_press(match.group(1), match.group(2))
                else:
                    self.taken(out)
            elif kind == 'press':
                self.note(KEY)
                presses += 1
                self.taken(out)
            i = esc + match.end()
        return bytes(out), presses

    def flush(self):
        """Held bytes after ESCAPE_WAIT: they were not our key."""
        held, self.held = self.held, b''
        if held:
            self.note(KEY)
        self.escapes += held == b'\x1b'
        return held


class HerdrKeys:
    """What the terminal sends on its way to Herdr: every byte as it is, but Right Ctrl alone as F25. Stands in for
    KeyFilter in Relay.loop.

    F25 goes out only once Right Ctrl is known to be a tap (let go) or a hold (RIGHT_CTRL_HOLD_MS alone): a program
    without the kitty protocol in the pane, like a shell or vim, gets it as an escape sequence that turns into text, and
    Right Ctrl with another key must never do that. A hold goes out with its repeat, so the relay in the pane, which
    measures from the press it sees, starts at once."""

    def __init__(self):
        self.held = b''
        self.pressed_at = None  # Right Ctrl is down alone, nothing passed on yet
        self.holding = False  # passed on as a hold, its release is still to come
        self.watched = False  # the focus has not left since that hold went out
        self.gestures = []
        self.escapes = 0
        self.held_since = 0.0
        self.terminal = Terminal()
        self.focus = Focus(self.terminal)

    def hold_due(self):
        return self.pressed_at + hotkey.RIGHT_CTRL_HOLD_MS / 1000 if self.pressed_at is not None else None

    def deadline(self):
        cut = self.held_since + ESCAPE_WAIT if self.held else None
        return min((due for due in (cut, self.hold_due()) if due), default=None)

    def feed(self, data):
        data = self.held + data
        cut = RIGHT_CTRL_CUT.search(data)
        self.held = data[cut.start():] if cut else b''
        self.held_since = time.monotonic()
        data = data[:len(data) - len(self.held)]
        out = bytearray()
        done = 0
        for match in RIGHT_CTRL_KEY.finditer(data):
            out += self.others(data[done:match.start()])
            event = key_event(match.group(1), match.group(2))
            if event is not None:
                alone = event.event == RELEASE or not (event.mods - 1) & ~(CTRL | LOCKS)
                if event.event != REPEAT:
                    out += self.right_ctrl(event.event if alone else KEY)
                if alone:
                    self.follow(event.event)
                else:
                    self.terminal.follow(CHORD, False, True)  # the modifier proves a chord even without a pending press
            done = match.end()
        return bytes(out + self.others(data[done:]))

    def others(self, data):
        """Input without Right Ctrl. A key in it makes a Right Ctrl held down a combination; answers of the terminal,
        the mouse and keys let go do not."""
        ctrl = False

        def look(match):
            nonlocal ctrl
            if match.group(0) == FOCUS_OUT:
                self.pressed_at = None
                self.watched = False  # the release may go to whatever took the focus
                self.terminal.follow(BLUR, False, True)
            event = key_event(match.group(1), match.group(2)) if match.group(2) in KEY_FINALS else None
            if event is None or event.event == RELEASE:
                return b''
            ctrl = ctrl or bool((event.mods - 1) & CTRL)
            return b'.'
        out = b''
        # an OSC answer of the terminal can end in BEL, which would read as a Ctrl key
        rest = CSI.sub(look, PRIVATE_CSI.sub(b'', OSC.sub(b'', data)))
        if rest:
            out = self.right_ctrl(KEY, ctrl or bool(CTRL_TYPED.search(rest)))
        reports = [r for r in (FOCUS_IN, FOCUS_OUT) if r in data]
        for report in sorted(reports, key=data.rfind):  # the last one counts
            if not self.focus.report(report):
                data = data.replace(report, b'')
        for answer in FOCUS_ANSWER.finditer(data):
            if self.focus.answer(answer.group(1)):
                data = data.replace(answer.group(0), b'', 1)
        return out + data

    def follow(self, event):
        """Lets a repeat that stands for a press start one."""
        # no idle check: only the relay in the pane knows of a dictation, and a tap during one is meant for its window
        gesture = self.terminal.follow(event, self.pressed_at is not None, True)
        if event == REPEAT and gesture == PRESS:
            self.pressed_at = time.monotonic()  # holding stays: a held key that repeats still owes Herdr its release
        elif gesture == CANCEL:
            self.pressed_at = None

    def right_ctrl(self, event, with_ctrl=True):
        """PRESS, RELEASE or KEY (another key while it is held; with_ctrl: a held Ctrl can have sent it). Returns what
        Herdr gets."""
        if event == PRESS:
            self.pressed_at, self.holding = time.monotonic(), False
            return b''
        if event == KEY:
            # A release seen elsewhere leaves holding set while the user types, and kitty may send no focus report
            # then. So a hold counts only for what Ctrl can have sent, where focus reports are on and none came.
            down = self.pressed_at is not None or with_ctrl and self.holding and self.watched and self.focus.on
            self.terminal.follow(event, down, True)
        tap, self.pressed_at = self.pressed_at is not None, None
        hold, self.holding = self.holding, False
        if event == RELEASE:
            return HERDR_PRESS + HERDR_RELEASE if tap else HERDR_RELEASE if hold else b''
        return HERDR_OTHER if hold else b''

    def flush(self):
        """What is due: a cut-off sequence after ESCAPE_WAIT, a hold."""
        now = time.monotonic()
        out = b''
        if self.held and now >= self.held_since + ESCAPE_WAIT:
            out, self.held = self.others(self.held), b''
        if self.pressed_at is not None and now >= self.hold_due():
            self.pressed_at, self.holding, self.watched = None, True, True
            out += HERDR_PRESS + HERDR_REPEAT
        return out


def notify(text):
    """Desktop notification; the terminal belongs to the agent, nothing is written there. Runs on its own
    thread, so a hanging D-Bus never freezes the terminal."""
    threading.Thread(target=_notify, args=(text,), daemon=True).start()


def notification(text):
    """(command, options for subprocess) of a desktop notification."""
    title, _, body = text.partition('\n')  # "what happened\nthe way out"
    if not body:
        title, body = 'Whisptastic', title
    env = {k: os.environ[k] for k in ('DBUS_SESSION_BUS_ADDRESS', 'XDG_RUNTIME_DIR', 'WAYLAND_DISPLAY', 'DISPLAY')
           if k in os.environ}
    return (['/usr/bin/notify-send', '--app-name=Whisptastic', title, body],
            dict(env=env, cwd='/', stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))


if sys.platform == 'darwin':
    from macos import notification  # noqa: F811


def _notify(text):
    command, options = notification(text)
    try:
        subprocess.run(command, **options, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def pending_or_claim(path):
    # A give-back creates the pending file before removing its claim.
    return os.path.lexists(path) or os.path.lexists(taking_path(path)) or os.path.lexists(path)


def locked(path, *, error_is_locked=False):
    """A missing editor lock is free; a failed live-lock check must not make its relay appear dead."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return error_is_locked
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    except OSError:
        return error_is_locked
    finally:
        os.close(fd)


def remove_stale():
    """Pending texts of relays that were killed (SIGKILL): at once where the relay's live lock is free, else (no lock
    file: stored by a relay of an earlier version) once older than KEEP_SECONDS."""
    try:
        entries = list(os.scandir(pending_dir()))
        dead = {entry.name[:-len('.live')]: entry.path for entry in entries
                if entry.name.endswith('.live') and RELAY_ID.fullmatch(entry.name[:-len('.live')])
                and not locked(entry.path, error_is_locked=True)}
        alive = {entry.name[:-len('.live')] for entry in entries if entry.name.endswith('.live')
                 and entry.path not in dead.values()}
        for entry in entries:
            name = entry.name
            temp = name.startswith('.') and RELAY_ID.fullmatch(name[1:].split('.', 1)[0])  # crash in write_pending
            lock = name.endswith('.editor') and RELAY_ID.fullmatch(name[:-len('.editor')])
            claim = name.endswith(TAKING) and RELAY_ID.fullmatch(name[:-len(TAKING)])  # editor died while writing
            age = time.time() - entry.stat(follow_symlinks=False).st_mtime
            mark = name.endswith(RETRY_MARK) and RELAY_ID.fullmatch(name[:-len(RETRY_MARK)])
            owner = temp or lock or claim or mark
            relay_id = owner.group() if owner else name
            # Age only counts without a live lock, and abs() keeps a fresh text after the clock was set back a little (NTP).
            if (RELAY_ID.fullmatch(name) or owner) and (
                    relay_id in dead or relay_id not in alive and abs(age) > KEEP_SECONDS):
                if (lock or claim) and locked(entry.path):
                    continue  # an editor is open or writing right now
                os.unlink(entry.path)
        for path in dead.values():
            os.unlink(path)
    except (OSError, VoiceError):
        pass


def children(pids):
    """Child processes of the given processes (Linux /proc, all threads)."""
    found = []
    for pid in pids if isinstance(pids, list) else [pids]:
        try:
            tasks = os.listdir(f'/proc/{pid}/task')
        except OSError:
            continue
        for task in tasks:
            try:
                with open(f'/proc/{pid}/task/{task}/children', encoding='ascii') as f:
                    found += [int(n) for n in f.read().split()]
            except (OSError, ValueError):
                continue
    return found


if sys.platform == 'darwin':
    from macos import children  # noqa: F811 - there is no /proc


def window_size(fd):
    try:
        return fcntl.ioctl(fd, termios.TIOCGWINSZ, b'\0' * 8)
    except OSError:
        return None


def terminal_gone(fd=0):
    """The terminal behind fd has been closed. isatty() is False for it as for a pipe, only the error tells them apart."""
    try:
        termios.tcgetattr(fd)
    except termios.error as exc:
        return exc.args[0] == errno.EIO
    return False


def errors_elsewhere():
    """The user sent error output to a file or another terminal, it stays there."""
    # None only when it was closed at start. A library may have taken the number since: with Python 3.14 and libffi 3.5,
    # import ctypes keeps libffi.so open.
    if sys.__stderr__ is None:
        return False
    try:
        os.fstat(2)
    except OSError:
        return False  # closed: the agent gets its terminal there
    if not os.isatty(2):
        return True
    if os.fstat(2).st_rdev == os.fstat(1).st_rdev:
        return False
    try:  # /dev/tty has a device number of its own. Only the controlling terminal answers this.
        os.tcgetpgrp(1)
        os.tcgetpgrp(2)
    except OSError:
        return True
    return False


def spawn(argv, attrs, size, close, elsewhere):
    """Start argv on a new pseudo terminal. Returns (pid of the session keeper, master fd).

    Like a shell, a small keeper process leads the new session and runs the agent in its own foreground
    process group. Without it the agent's group would be orphaned and the kernel would drop the agent's
    own SIGTSTP (Ctrl+Z). The keeper mirrors the agent's state: it stops when the agent stops, so the relay
    can hand the terminal back to the user's shell, and exits with the agent's exit status.
    """
    master, slave = os.openpty()
    try:
        termios.tcsetattr(slave, termios.TCSANOW, attrs)  # same erase key, flow control etc. as outside
        if size:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, size)
    except (OSError, termios.error):
        pass
    # The keeper closes its end once it passes signals on. Before that a SIGHUP is lost or kills it and leaves the agent,
    # so the relay does not look at the terminal or its own signals until then.
    ready, set_up = os.pipe()
    pid = os.fork()
    if pid == 0:
        code = 127
        try:
            signal.set_wakeup_fd(-1)
            for fd in (master, ready, *close):
                os.close(fd)
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
            std = [0, 1, 2]
            if elsewhere:
                std.remove(2)
            for fd in std:
                os.dup2(slave, fd)
            if slave > 2:
                os.close(slave)
            code = keep_session(argv, set_up)
        except BaseException:
            pass
        os._exit(code)
    os.close(slave)
    os.close(set_up)
    os.read(ready, 1)
    os.close(ready)
    return pid, master


AGENT_SIGNALS = (signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU, signal.SIGPIPE,
                 signal.SIGXFSZ, signal.SIGCHLD, signal.SIGWINCH, signal.SIGHUP, signal.SIGTERM, signal.SIGCONT,
                 signal.SIGUSR1, signal.SIGUSR2, signal.SIGALRM)
ENDING = (signal.SIGTERM, signal.SIGQUIT, signal.SIGUSR1, signal.SIGUSR2, signal.SIGALRM)


def foreground(group):
    old = signal.signal(signal.SIGTTOU, signal.SIG_IGN)
    try:
        os.tcsetpgrp(0, group)
    except OSError:
        pass
    signal.signal(signal.SIGTTOU, old)


def keep_session(argv, set_up):
    """Session keeper (runs in the forked child): start the agent, follow it, return its exit status."""
    for sig in AGENT_SIGNALS:
        signal.signal(sig, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_SETMASK, [])
    agent = os.fork()
    if agent == 0:
        try:
            os.setpgid(0, 0)
            foreground(os.getpgrp())
            os.execv(argv[0], argv)
        except BaseException:
            pass
        os._exit(127)
    try:
        os.setpgid(agent, agent)  # both sides, like a shell: no race with the exec
    except OSError:
        pass
    foreground(agent)

    def forward(sig, _frame):
        try:
            os.killpg(agent, sig)
        except OSError:
            pass
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, forward)
    for sig in (signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU):
        signal.signal(sig, signal.SIG_IGN)
    os.close(set_up)
    while True:
        _, status = os.waitpid(agent, os.WUNTRACED)
        if os.WIFSTOPPED(status):
            os.kill(os.getpid(), signal.SIGSTOP)  # the relay sees this and suspends; its SIGCONT wakes us
            foreground(agent)
            try:
                os.killpg(agent, signal.SIGCONT)
            except OSError:
                pass
            continue
        return os.WEXITSTATUS(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)


class AgentInput(bytearray):
    """Input on its way to the agent, in order. It knows which bytes are the relay's own editor keys: the user can type
    the same ones."""

    def __init__(self):
        super().__init__()
        self.presses = []  # (start, end) of each editor key of which nothing was sent yet

    def press(self, key):
        self.presses.append((len(self), len(self) + len(key)))
        self += key

    def sent(self, count):
        """Drop what the agent's terminal took; True if that includes an editor key. The rest of a key cut in two stays
        in the queue: its first byte alone would be another key."""
        del self[:count]
        waiting = [(start - count, end - count) for start, end in self.presses if start >= count]
        pressed = len(waiting) < len(self.presses)
        self.presses = waiting
        return pressed

    def withdraw(self):
        """Take the editor keys back; True if there were any."""
        for start, end in reversed(self.presses):
            del self[start:end]
        found = bool(self.presses)
        self.presses = []
        return found

    def clear(self):
        super().clear()
        self.presses = []


class Relay:
    marks_session = True  # WHISPTASTIC_RELAY in the program's environment: an agent's session with its own dictation

    def __init__(self, host, argv, editor_key=CTRL_G, alone=False, question=None, retry_key=False):
        self.host = host
        self.editor_key = editor_key
        self.retry_key = retry_key
        self.retries_sent = 0
        self.alone = alone  # busy while the agent has child processes (bridge.Agent.alone)
        self.question = question  # busy while the agent's last line asks this (bridge.Agent.question)
        self.shown = b''  # the end of the agent's output, for question
        self.argv = argv
        self.relay_id = 'relay-' + secrets.token_hex(8)
        self.watcher = hotkey.Watcher()
        self.fixed_key = hotkey.Key((hotkey.FIXED,))
        self.keys = KeyFilter(self.watcher.key)
        self.protocol = keytest.ProtocolWatch()
        self.flags = AgentFlags()
        self.keys.flags = self.flags
        self.kitty = False  # the user's terminal answered the agent's protocol question
        self.refused = False  # it did not take WIDE: it reports no Right Ctrl, keys stay as the agent asked
        self.no_kitty = False  # it answered the agent without the protocol
        self.service = keyservice.Client()
        self.service_at = time.monotonic() + SERVICE_AFTER
        self.rctrl_at = None  # when a Right Ctrl press alone began (a tap or a hold), None without one
        self.rctrl_hold = False  # a hold opened the window and its release is still to come
        self.keys.paste_allowed = False  # until the agent turns bracketed paste on
        self.modes_tail = b''
        self.to_agent = AgentInput()
        self.key_sent = False  # the agent's terminal took an editor key of this delivery
        self.ending_until = float('-inf')  # no editor key before: a signal may be ending the agent (hold_key)
        self.results = queue.Queue()
        self.offered_again = False
        self.copy_window = None  # AGAIN asks for a previous reply and has no transcript of its own
        self.receipt = None
        self.returned_pending = False  # the file of a returned copy must be removed before another offer
        self.delivery = None  # (pending path, deadline, start) while the agent's editor should take a text
        self.reported = None  # the last delay reported for this delivery: None, 'late' or 'not_taken'
        self.window = None  # the dictation window (bridge.Dictation) that shows the handover, owned by the main loop
        self.dictation = None  # the window the dictation thread works with until its result arrives
        self.last_text = None  # the last dictation, kept in memory for "again" (written only to the pending file for handover, never logged or sent elsewhere)
        self.live = None  # fd of this relay's live lock (bridge.live_lock), taken before it stores a text
        self.closing = []  # closed windows and those that close by themselves, reaped without waiting
        self.spare = None  # the next dictation's window (bridge.Spare), started after a dictation
        self.spare_due = False  # a dictation ran since the last spare
        self.waiting = None  # pending path held back: the user's own editor is open, the agent is busy, ESCAPE_GAP
        self.waiting_until = 0.0
        self.escape_at = float('-inf')  # when the agent last got input that ends with Esc
        self.waiting_reason = None  # 'editor' or 'busy' while that holds the text back, None while only the key gap does
        self.alert = False  # the window shows a red error (not taken, failed): the next plain Esc closes it
        self.attrs = None
        self.master = None  # the agent's pseudo terminal, once started
        self.hung_up = False  # the agent's terminal is gone (hang_up)
        self.behind = False  # ended while stopped: the shell has the user's terminal (suspend)
        self.ending = False  # hang-up or an agent ending behind the shell has stopped further handovers
        self.received_behind = 0  # what self.received was then
        self.hang_up_at = None  # when an agent that is still there then loses its terminal
        self.signals = []  # received, not yet handled (handle_signals)
        self.status = None
        self.received = 0  # bytes read from the agent's pseudo terminal

    def _sync_enter_block(self):
        # A busy agent or an open editor needs Enter. A text waiting only for the key gap is about to be inserted, so
        # Enter would submit the draft without it.
        self.keys.block_enter = (self.dictation is not None or self.delivery is not None
                                 or self.waiting is not None and self.waiting_reason is None)

    def raw(self):
        try:
            tty.setraw(0, termios.TCSANOW)
        except termios.error:
            pass

    def restore(self):
        if self.attrs is not None:
            try:
                termios.tcsetattr(0, termios.TCSADRAIN, self.attrs)
            except termios.error:
                pass

    def run(self):
        self.attrs = termios.tcgetattr(0)
        prev_relay = os.environ.get('WHISPTASTIC_RELAY')
        if self.marks_session:
            os.environ['WHISPTASTIC_RELAY'] = self.relay_id
        try:
            # Asked before the relay opens anything, which would take the number of a closed fd 2, and outside the
            # session keeper, which gets another controlling terminal.
            elsewhere = errors_elsewhere()
            remove_stale()
            wake_r, wake_w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
            self.wake_w = wake_w
            signal.set_wakeup_fd(wake_w, warn_on_full_buffer=False)
            for sig in (signal.SIGCHLD, signal.SIGWINCH, signal.SIGHUP, signal.SIGCONT, signal.SIGTSTP) + ENDING:
                signal.signal(sig, lambda s, _f: self.signals.append(s))
            signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C is a byte for the agent; kill -INT is ignored
            self.pid, self.master = spawn(self.argv, self.attrs, window_size(0), (wake_r, wake_w), elsewhere)
            disable_core_dumps()  # after spawn so the agent keeps its own dumpable/core settings
            os.set_blocking(self.master, False)
            try:
                self.raw()
                self.loop(wake_r)
            finally:
                self.write_out(self.flags.narrow_terminal())
                self.leave_service()
                self.restore()
                if self.status is not None:
                    self.release_windows()
                self.drop_pending()
                self.end_windows()
        finally:
            if prev_relay is None:
                os.environ.pop('WHISPTASTIC_RELAY', None)
            else:
                os.environ['WHISPTASTIC_RELAY'] = prev_relay
        return self.status

    def loop(self, wake_r):
        alive = True
        user = [0]  # the user's terminal; dropped after EOF or an error, so select does not spin
        while self.status is None:
            self.follow_service()
            due = min((d for d in (self.keys.deadline(), self.flags.deadline(), self.rctrl_due(), self.service_due(),
                                   self.hang_up_at) if d), default=None)
            busy = self.delivery is not None or self.waiting is not None or bool(self.closing)
            timeout = max(0.0, due - time.monotonic()) if due else None
            if busy:
                timeout = 0.25 if timeout is None else min(timeout, 0.25)
            agent_side = [] if self.hung_up else [self.master]  # after hang_up() it would always read as ended
            want_write = [self.master] if self.to_agent else []
            service = [self.service.sock] if self.service.sock else []
            typed = [] if self.behind or self.hung_up else user  # no reads behind the shell or after hang-up
            readable, writable, _ = select.select(typed + agent_side + [wake_r] + service, want_write, [], timeout)
            if wake_r in readable:
                try:
                    while os.read(wake_r, 512):
                        pass
                except BlockingIOError:
                    pass
            ending_signal = any(sig == signal.SIGHUP or sig in ENDING for sig in self.signals)
            if ending_signal:
                self.handle_signals()
            if 0 in readable and not (self.behind or self.hung_up):
                try:
                    data = os.read(0, 65536)
                except BlockingIOError:
                    data = None
                except OSError:
                    data = b''
                if data == b'':
                    user = []
                    # No SIGHUP may come: a launcher that leads the session lives on to tidy up.
                    self.hang_up()
                elif data:
                    self.user_input(data)
            due = self.keys.deadline()
            if due and time.monotonic() >= due:
                self.to_agent += self.keys.flush()
            due = self.flags.deadline()
            if due and time.monotonic() >= due:
                self.write_out(self.flags.flush())
            if service and self.service.sock is service[0] and service[0] in readable:
                self.from_service()
            self.gestures()
            self.check_hold()
            self.check_escapes()
            if self.hang_up_at and time.monotonic() >= self.hang_up_at:
                self.hang_up_at = None
                self.hang_up()
            if self.master in readable and not self.hung_up:  # replaced in this round, its end is not the agent's
                alive = self.from_agent()
            if any(sig == signal.SIGHUP or sig in ENDING for sig in self.signals):
                ending_signal = True
                self.handle_signals()
            if writable and self.to_agent and not ending_signal:
                try:
                    n = os.write(self.master, self.to_agent)
                    if self.to_agent[:n].endswith(b'\x1b'):
                        self.escape_at = time.monotonic()
                    if self.to_agent.sent(n):
                        self.key_sent = True
                except BlockingIOError:
                    pass
                except OSError:
                    self.to_agent.clear()
            self.handle_signals()
            self.tend_windows()
            self.handle_results()
            self.check_delivery()
            self.tend_spare()
            if not alive and self.status is None:
                self.reap(block=True)
        self.drain()
        self.write_out(self.flags.narrow_terminal())
        if self.status > 128 and not (self.behind and self.received == self.received_behind):
            # killed by a signal: it could not switch its terminal modes back. Same reset a shell would need. Behind a
            # shell only after output of the agent: else it would undo what the shell set for its prompt.
            self.write_out(b'\x1b[<u\x1b[?2004l\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1004l\x1b[?1049l\x1b[?25h')

    def drain(self):
        """Last output of the agent (its goodbye, terminal resets) after it exited.

        What the agent left is ready at once, so only waiting counts against DRAIN_SECONDS: time spent writing to a slow
        terminal must not cut it off. The limits are for a program that outlives the agent and keeps printing."""
        waited = 0.0
        enough = self.received + DRAIN_BYTES
        while self.received < enough and waited < DRAIN_SECONDS:
            start = time.monotonic()
            ready = select.select([self.master], [], [], 0.05)[0]
            waited += time.monotonic() - start
            if not ready or not self.from_agent():
                return

    def from_agent(self):
        try:
            data = os.read(self.master, 65536)
        except BlockingIOError:
            return True
        except OSError as exc:
            if exc.errno == errno.EIO:  # all programs on the pseudo terminal are gone
                return False
            raise
        if not data:
            return False
        self.received += len(data)
        self.protocol.agent_output(data)
        self.keys.focus.agent_output(data)
        self.follow_paste_mode(data)
        if self.question:
            self.shown = (self.shown + data)[-SHOWN_TAIL:]
        self.write_out(self.flags.output(data))
        self.follow_right_ctrl()  # WIDE waited for the end of an unfinished escape sequence (AgentFlags.widen)
        return True

    def write_out(self, data):
        """To the user's terminal, whole: the agent's output and the relay's own flag changes keep their order."""
        view = memoryview(data)
        while view:
            try:
                n = os.write(1, view)
            except BlockingIOError:
                select.select([], [1], [])
                continue
            except OSError:
                break  # the user's terminal is gone: loop() reads its end or gets SIGHUP
            view = view[n:]

    def follow_paste_mode(self, data):
        """A paste start marker only counts while the agent has bracketed paste on. Otherwise a pasted text that
        contains ESC [200~ would put the filter in paste mode for good: no dictation key, no Enter filter."""
        seen = self.modes_tail + data
        for match in PRIVATE_MODE.finditer(seen):
            if match.end() > len(self.modes_tail) and b'2004' in match.group(1).split(b';'):
                self.keys.paste_allowed = match.group(2) == b'h'
                if not self.keys.paste_allowed:
                    self.keys.paste = False
        self.modes_tail = keytest.tail(seen)

    def check_protocol(self, data):
        verdict = self.protocol.terminal_input(data)
        if verdict == 'supported':
            self.kitty = True
        elif verdict == 'unsupported':
            self.no_kitty = True
            self.tell_no_protocol()

    def tell_no_protocol(self):
        """One notification per terminal that cannot send the extra key: it would type a space instead."""
        extra = hotkey.configured()
        if extra and keytest.needs_protocol(extra) and not keytest.already_told(keytest.fingerprint()):
            notify(t('relay.no_protocol', key=f'[{keytest.label(extra)}]', fixed=f'[{keytest.label(hotkey.FIXED)}]'))

    def resize(self):
        size = window_size(0)
        if size:
            try:
                fcntl.ioctl(self.master, termios.TIOCSWINSZ, size)
            except OSError:
                pass

    def handle_signals(self):
        while self.signals:
            sig = self.signals.pop(0)
            if sig == signal.SIGCHLD:
                self.reap(block=False)
                self.tend_windows()
            elif sig == signal.SIGWINCH:
                self.resize()  # the kernel tells the agent
            elif sig == signal.SIGHUP:
                if terminal_gone():
                    self.hang_up()
                elif not self.hung_up:
                    self.hold_key()
                    self.send(sig)
            elif sig in ENDING:
                self.hold_key()
                self.send(signal.SIGTERM)  # end the agent cleanly, the relay restores the terminal afterwards
            elif sig == signal.SIGTSTP:  # kill -TSTP from outside: stop the agent, the keeper reports it
                try:
                    os.killpg(os.tcgetpgrp(self.master), signal.SIGTSTP)
                except OSError:
                    pass
            elif sig == signal.SIGCONT:
                pass  # handled where the relay stopped itself, see suspend()

    def hold_key(self):
        """Before a signal that may end the agent: one that still reads its input while it tidies up would take the text
        into a draft that goes with it. What the user typed stays queued. The text waits for ENDING_SECONDS, or returns
        to its window when the agent ends."""
        self.ending_until = time.monotonic() + ENDING_SECONDS
        if self.to_agent.withdraw() and self.delivery is not None and not self.key_sent:
            path = self.delivery[0]
            if os.path.lexists(path):  # else an editor the user opened took it already
                self.delivery = None
                self.deliver(path)

    def hang_up(self):
        """The agent's terminal goes, as it would without the relay when the user's is closed. The kernel sends one SIGHUP,
        through the keeper, and the agent reads the end of its input, also one that ignores the signal. A text the agent
        has not taken stays with its window."""
        if self.hung_up:
            return
        self.hung_up = True
        null = os.open(os.devnull, os.O_RDWR)
        os.dup2(null, self.master)  # closes the pseudo terminal, the number stays valid
        os.close(null)
        self.end_delivery()  # after the close: the agent can no longer be handed what the window keeps

    def end_delivery(self):
        if self.ending:
            return
        self.ending = True
        self.to_agent.clear()
        active_claim = self.release_windows()
        if not active_claim:
            self.delivery = None
        self.waiting = self.waiting_reason = None
        self.alert = False
        self._sync_enter_block()

    def send(self, sig):
        """To the session keeper, which passes SIGHUP and SIGTERM on to the agent."""
        try:
            os.kill(self.pid, sig)
        except OSError:
            pass

    def reap(self, block):
        while True:
            try:
                pid, status = os.waitpid(self.pid, (0 if block else os.WNOHANG) | os.WUNTRACED)
            except ChildProcessError:
                if self.status is None:
                    self.status = 1
                return
            if pid == 0:
                return
            if os.WIFSTOPPED(status):
                self.suspend()
                if block:
                    continue
                return
            self.status = os.WEXITSTATUS(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)
            return

    def suspend(self):
        """The agent stopped itself (Ctrl+Z): give the terminal back to the shell, resume on fg. The dictation window
        runs in its own session and would stay on screen: it closes, a text not yet taken is offered again. A hidden
        one stays: it holds that text in case the agent ends.

        `kill %1` also continues the stopped job, with the shell still in front: the session then ends from there."""
        self.end_windows(keep_hidden=True)
        # The agent's last output (leave alt screen, key modes) goes out before the shell prompt. The pty already holds it,
        # ahead of anything printed later, so the limit only cuts off a program that keeps printing: that waits until fg.
        enough = self.received + SUSPEND_BYTES
        while self.received < enough and select.select([self.master], [], [], 0)[0] and self.from_agent():
            pass
        self.forget_right_ctrl()
        self.write_out(self.flags.narrow_terminal())  # the shell gets the terminal as the agent left it
        self.leave_service()
        self.restore()
        stopped_at = time.monotonic()
        old = signal.signal(signal.SIGTSTP, signal.SIG_DFL)
        while True:
            self.signals[:] = [sig for sig in self.signals if sig != signal.SIGCONT]
            try:
                os.killpg(os.getpgrp(), signal.SIGTSTP)  # stops the launcher and this relay; fg continues both
            except OSError:
                os.kill(os.getpid(), signal.SIGSTOP)
            try:
                behind = os.tcgetpgrp(0) != os.getpgrp()
            except OSError:
                behind = False  # the terminal is gone, see below
            ending = any(sig == signal.SIGHUP or sig in ENDING for sig in self.signals)
            # `bg` alone stops again, the agent cannot be used from there. Without a SIGCONT the group never stopped:
            # the kernel does not stop an orphaned one.
            if not behind or ending or signal.SIGCONT not in self.signals:
                break
        signal.signal(signal.SIGTSTP, old)
        try:
            if behind and ending:
                self.end_from_behind()
                return
            attrs = termios.tcgetattr(0)
        except termios.error:
            attrs = None
        if attrs is None or terminal_gone():  # closed while stopped
            self.hang_up()
            self.send(signal.SIGCONT)
            return
        self.resume_delivery(time.monotonic() - stopped_at)
        self.attrs = attrs
        self.raw()
        self.follow_right_ctrl()
        self.resize()
        self.send(signal.SIGCONT)

    def end_from_behind(self):
        """The signal reaches the agent through handle_signals(). It keeps its terminal for a moment to tidy up, and the
        shell keeps its own settings."""
        signal.signal(signal.SIGTTOU, signal.SIG_IGN)  # the agent's goodbye must not stop the relay again
        self.behind = True
        self.received_behind = self.received
        self.attrs = None
        self.end_delivery()
        self.hang_up_at = time.monotonic() + BEHIND_SECONDS
        self.send(signal.SIGCONT)

    def resume_delivery(self, away):
        """The agent reads the editor key only now: the time spent stopped does not count, for the relay's deadline and
        for the editor, which accepts only a fresh file (bridge.take_pending)."""
        if self.delivery is None:
            return
        path, deadline, start = self.delivery
        self.delivery = (path, deadline + away, start + away)
        try:
            os.utime(path, follow_symlinks=False)
        except OSError:
            pass  # taken already

    def user_input(self, data):
        """One read from the user's terminal."""
        self.check_protocol(data)
        self.keys.focus.typed(data)
        watched = self.watcher.check()  # a key changed in the settings applies at once
        # While the user's own editor is open from the agent, the extra key goes there; Ctrl+Alt+V still opens Whisptastic.
        self.keys.key = self.fixed_key if self.editor_open() else watched
        out, presses = self.keys.feed(data)
        if self.retry_key and editor_press(out):
            note_user_key(self.relay_id, bool(self.delivery or self.waiting))  # before the agent gets the key
        self.to_agent += out
        # after the read: the protocol answer in it sets the agent's flags first, and keys typed before the terminal
        # turns WIDE on still come in the agent's own form
        self.follow_right_ctrl()
        self.check_wide()
        if presses:
            self.pressed()
        self.gestures()

    def check_escapes(self):
        if self.keys.escapes:
            self.keys.escapes = 0
            self.escaped()

    def follow_right_ctrl(self):
        """WIDE on while the terminal has the protocol and Right Ctrl dictation is switched on, else off."""
        want = self.kitty and not self.refused and self.watcher.right_ctrl and self.status is None and not self.behind
        if want and not self.flags.wide:
            self.write_out(self.flags.widen())
        elif not want and self.flags.wide:
            self.forget_right_ctrl()
            self.write_out(self.flags.narrow_terminal())

    def forget_right_ctrl(self):
        """The terminal stops reporting Right Ctrl: a release can go unseen."""
        self.rctrl_at, self.rctrl_hold = None, False
        self.keys.terminal.reset()

    def check_wide(self):
        """The terminal's answer to the relay's question after widen(): a terminal (or a multiplexer in between) that
        did not take all of WIDE could not send text keys the way narrow() needs them. It goes back to the agent's
        flags for this session; Ctrl+Alt+V and the extra key keep working."""
        checked, self.keys.checked = self.keys.checked, []
        if any(value & WIDE != WIDE for value in checked) and not self.refused:
            self.refused = True
            self.follow_right_ctrl()

    # Right Ctrl from the service (keyservice.py), where the terminal does not report it
    def service_wanted(self):
        """One source at a time: a terminal that reports Right Ctrl itself never needs the service."""
        return (self.watcher.right_ctrl and self.status is None and not self.hung_up and (self.refused or not self.kitty and (
            self.no_kitty or time.monotonic() >= self.service_at)) and keyservice.available())

    def rctrl_down(self):
        return self.rctrl_at is not None or self.rctrl_hold

    def follow_service(self):
        """Connected only while the terminal has the focus, and until a Right Ctrl pressed there is let go: a hold opens
        the window, which takes the focus. Focus reports are also on while the terminal reports Right Ctrl itself
        (LET_GO)."""
        wanted = not self.behind and self.service_wanted()  # focus reports would go to the shell
        self.write_out(self.keys.focus.request(wanted or self.flags.wide))
        if wanted and (self.keys.focus.here or self.rctrl_down()):
            self.service.connect()
            return
        connected = self.service.sock is not None
        self.service.close()
        if connected:
            self.lost_service()

    def service_due(self):
        """When follow_service has to look again without any input, or None."""
        now = time.monotonic()
        waiting = self.keys.focus.wanted and self.service.sock is None
        return next((at for at in (self.service_at, self.service.retry_at if waiting else 0.0) if at > now), None)

    def from_service(self):
        data = self.service.read()
        if data is None:
            self.lost_service()
            return
        for n in range(len(data)):
            event = SERVICE_EVENTS.get(data[n:n + 1])
            if event is not None and (event != PRESS or self.keys.focus.here):
                self.service_event(event)

    def service_event(self, event):
        self.keys.gestures.append(event)

    def lost_service(self):
        """Nobody will say that Right Ctrl was let go: a recording that waits for it pauses."""
        if self.rctrl_down():
            self.service_event(KEY)

    def leave_service(self):
        self.service.close()
        self.write_out(self.keys.focus.request(False, now=True))

    def rctrl_due(self):
        if self.keys.terminal.release_due is not None:
            return self.keys.terminal.release_due
        return self.rctrl_at + hotkey.RIGHT_CTRL_HOLD_MS / 1000 if self.rctrl_at is not None else None

    def check_hold(self):
        """Right Ctrl still down alone after RIGHT_CTRL_HOLD_MS: a hold. Or a release held back is due: a tap, or the end
        of a hold."""
        due = self.rctrl_due()
        if due is None or time.monotonic() < due:
            return
        if self.keys.terminal.release_due is not None:
            self.clean_event(self.keys.terminal.flush())
        else:
            self.rctrl_at = None
            self.right_ctrl(hold=True)

    def gestures(self):
        """Right Ctrl alone: a tap opens Whisptastic recording hands-free, a hold records until it is let go (see
        rctrl_due in the loop). Any other key in between makes it a key combination (Right Ctrl+C), which went to the
        agent as such."""
        gestures, self.keys.gestures = self.keys.gestures, []
        for gesture in gestures:
            for event in self.keys.terminal.events(gesture, lambda: (self.rctrl_at is not None, self.dictation is None)):
                self.clean_event(event)

    def clean_event(self, event):
        """One event out of Terminal."""
        if event == CANCEL:
            self.rctrl_at = None
        elif event == PRESS:
            self.rctrl_hold = False  # a fresh press means any earlier hold ended out of sight (e.g. in the window)
            if self.rctrl_at is None:
                self.rctrl_at = time.monotonic()
        elif event == HELD and self.rctrl_at is not None:
            self.rctrl_at = None
            self.right_ctrl(hold=True)
        elif event == RELEASE and self.rctrl_at is not None:
            self.rctrl_at = None
            self.right_ctrl(hold=False)
        elif event == RELEASE and self.rctrl_hold:
            self.rctrl_hold = False
            self.tell_window(RelayState.RCTRL_RELEASE)
        elif event in (KEY, BLUR):
            self.rctrl_at = None
            if self.rctrl_hold and event == KEY:
                self.rctrl_hold = False  # a combination while holding: pause, as Right Ctrl+key in the window
                self.tell_window(RelayState.RCTRL_PAUSE)

    def right_ctrl(self, hold):
        if self.dictation is not None:
            if not hold:
                self.tell_window(RelayState.RCTRL_TAP)  # the window has no keyboard (yet): the tap goes to it
            return
        if self.pressed('hold' if hold else 'tap') and hold:
            self.rctrl_hold = True

    def tell_window(self, state):
        if self.dictation is not None:
            self.dictation.send(state)

    @staticmethod
    def clear_claim(path):
        """The claim name is shared across offers. Never reuse it while an editor still owns it."""
        claim = taking_path(path)
        try:
            fd = os.open(claim, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not os.path.samestat(os.fstat(fd), os.lstat(claim)):
                raise VoiceError('Editor claim changed.')
            os.unlink(claim)
        finally:
            os.close(fd)

    def pressed(self, right_ctrl=None):
        """A dictation key: a new dictation (True), or the last text offered again. right_ctrl: 'tap' or 'hold' when
        Right Ctrl alone opened it."""
        if self.ending or self.hung_up or self.behind or self.status is not None:
            return False  # no new dictation when the agent is ending
        if self.dictation is not None or self.delivery is not None or self.waiting is not None:
            return False  # one dictation at a time; Whisptastic itself allows only one window as well
        remove_stale()
        try:
            path = pending_path(self.relay_id, create=True)
            self.clear_claim(path)
            try:
                info = os.lstat(path)
            except FileNotFoundError:
                info = None
            untaken = info is not None
            fresh = untaken and time.time() - info.st_mtime <= KEEP_SECONDS  # negative: clock set back
        except (OSError, VoiceError):
            if self.copy_window is not None:
                self.return_copy()
            else:
                notify(t('relay.failed'))
            return False
        if not untaken and self.copy_window is not None:
            self.finish_offer()
        if fresh and not self.offered_again and not self.returned_pending:
            self.offered_again = True
            self.deliver(path)  # the last text was not taken: offer it again instead of a new dictation
            return False
        released_hidden = untaken and self.window is not None and self.window.hides
        if released_hidden:
            if not self.window.release_text():
                notify(t('relay.failed'))
                return False
            self.returned_pending = True
        if untaken and (self.returned_pending or not fresh):
            try:
                os.unlink(path)  # a returned copy must not be reoffered after this dictation
            except FileNotFoundError:
                pass  # the editor took it meanwhile
            except OSError:
                notify(t('relay.failed'))
                return False
        self.returned_pending = False
        if released_hidden:
            self.window = None
        self.offered_again = False
        self.forget_offer()
        self.close_window()  # the error of the last dictation, the new one gets its own window
        self.dictation = Dictation()
        self._sync_enter_block()
        self.dictation.spare, self.spare = self.spare, None
        threading.Thread(target=self.dictate, args=(self.dictation, right_ctrl), daemon=True).start()
        return True

    def dictate(self, window, right_ctrl=None):
        """Dictation thread: start the window, wait for its text. The window goes back to the main loop with the result."""
        text = error = None
        try:
            agent = os.pidfd_open(self.pid)
            try:
                window.start(self.host, right_ctrl=right_ctrl)
                if self.last_text is not None:
                    window.send(RelayState.AGAIN)  # the window offers the last dictation once more (key R)
                text = window.read_text(agent)
            finally:
                os.close(agent)
        except Exception:  # noqa: BLE001 - any failure must end the dictation, or the key stays dead
            error = True
        self.results.put((text, error, window))
        try:
            os.write(self.wake_w, b'.')
        except OSError:
            pass

    def handle_results(self):
        while True:
            try:
                text, error, window = self.results.get_nowait()
            except queue.Empty:
                return
            self.dictation = None
            self.spare_due = True
            self.rctrl_hold = False
            self._sync_enter_block()
            # not one that Ctrl+Z closed meanwhile, nor one about to close: a notification says what it cannot
            if window.child is not None and window.poll() and not window.closes:
                self.window = window
            elif window.child is not None:
                if window.closes:
                    window.expect_exit()
                self.closing.append(window)
            if error:
                self.report(RelayState.FAILED)
                continue
            again = text is Dictation.AGAIN
            if again:
                text = self.last_text
                if text is None:
                    self.report(RelayState.FAILED)  # offered by a window that ran before: nothing is left to hand over
                    continue
            if not text or self.ending or self.status is not None or self.hung_up or self.behind:
                if text and self.window is not None:
                    self.window.agent_ended()
                self.close_window()
                continue
            self.last_text = text
            self.copy_window = None if again else self.window
            try:
                path = pending_path(self.relay_id, create=True)
                self.hold_live_lock()
                self.clear_claim(path)
                write_pending(path, text)
            except (OSError, VoiceError):
                self.return_copy()
                continue
            self.deliver(path)

    def close_receipt(self):
        if self.receipt is not None:
            os.close(self.receipt)
            self.receipt = None

    def forget_offer(self):
        self.close_receipt()
        self.copy_window = None

    def return_copy(self, unsent=None):
        if self.window is not None and self.window is self.copy_window and self.window.release_text():
            self.window = None
            self.alert = False
            self.returned_pending = True
            if unsent is not None:
                try:
                    os.unlink(unsent)
                except OSError:
                    pass  # pressed() retries cleanup before allowing another offer
        else:
            self.report(RelayState.FAILED)
        self.forget_offer()

    def confirmed(self):
        try:
            return self.receipt is not None and os.fstat(self.receipt).st_mtime_ns == TAKEN_MTIME_NS
        except OSError:
            return False

    def finish_confirmed(self):
        try:
            self.clear_claim(pending_path(self.relay_id))
        except (OSError, VoiceError):
            pass  # the next press must retry cleanup before it can start a dictation
        self.forget_offer()
        self.report(RelayState.DONE)

    def finish_offer(self):
        if self.copy_window is not None and not self.confirmed():
            self.return_copy()
        else:
            self.forget_offer()
            self.report(RelayState.DONE)

    def report(self, state, reason=None):
        """Show a handover state in the dictation window; a desktop notification if no window can show it."""
        if self.window is not None:
            if not self.window.send(state, reason):
                self.close_window()  # gone or not reading
            elif not self.window.hides:  # a hidden one shows nothing: no error for Esc to close, the notification says it
                self.alert = state in ALERT_STATES
                return
        key = NOTICES.get((state, reason))
        if state == RelayState.WAITING and self.may_be_ending():
            key = None  # the agent is most likely gone in a moment, and the window then says so
        if key:
            notify(t(key, keys=keytest.dictation_keys(brackets=True)))

    @staticmethod
    def claim_active(path):
        try:
            os.lstat(path)
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return locked(path, error_is_locked=True)

    def release_windows(self):
        """Return untaken text, leaving an active editor claim alone until its outcome or the agent's exit."""
        untaken = active_claim = False
        try:
            path = pending_path(self.relay_id)
            claim = taking_path(path)
            active_claim = self.claim_active(claim)
            untaken = pending_or_claim(path)
            if not active_claim:
                try:
                    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                except FileNotFoundError:
                    active_claim = self.claim_active(claim)
                    untaken = active_claim or os.path.lexists(claim) or os.path.lexists(path)
                except OSError:
                    active_claim = True
                else:
                    try:
                        # The editor locks this inode before renaming it to a claim.
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError:
                        active_claim = True
                    else:
                        active_claim = self.claim_active(claim)
                        if not active_claim:
                            try:
                                os.unlink(path)
                            except FileNotFoundError:
                                active_claim = self.claim_active(claim)
                                untaken = active_claim or os.path.lexists(claim) or os.path.lexists(path)
                            except OSError:
                                pass
                    finally:
                        os.close(fd)
        except (OSError, VoiceError):
            pass
        if self.dictation is not None:
            self.dictation.agent_ended()
        if self.copy_window is not None and (not active_claim or self.status is not None):
            if self.confirmed():
                untaken = False
                self.finish_confirmed()
            elif not untaken:
                self.return_copy()
            else:
                self.forget_offer()
        if untaken and self.window is not None and (not active_claim or self.status is not None):
            self.window.agent_ended()
        return active_claim

    def close_window(self):
        self.alert = False
        if self.window is not None:
            self.window.close()
            self.closing.append(self.window)
            self.window = None

    def end_windows(self, keep_hidden=False):
        """Before this relay stops or ends: close every window and wait until it is gone (about 0.1 s). Afterwards nobody
        could kill one that hangs with the microphone on. keep_hidden: a stop leaves a hidden window, which has no
        microphone and holds the text the agent has not taken yet."""
        if not (keep_hidden and self.window is not None and self.window.hides):
            self.close_window()
        windows = list(self.closing)
        if self.dictation is not None:
            if keep_hidden:
                if self.dictation.close(keep_hidden=True):
                    windows.append(self.dictation)
            else:
                self.dictation.close()
                windows.append(self.dictation)
        deadline = time.monotonic() + Dictation.KILL_AFTER + 0.5  # not for ever: a killed one can be stuck in the kernel
        while any([window.poll() for window in windows]) and time.monotonic() < deadline:
            time.sleep(0.005)
        if self.spare is not None:
            self.spare.end()
            self.spare, self.spare_due = None, True  # fg starts another

    def tend_windows(self):
        """Reap ended windows without waiting, kill closing ones that outlive their grace time."""
        if self.window is not None:
            released_alive = (self.window.released is True and self.window.child is not None
                              and self.window.child.poll() is None)
            if not released_alive and not self.window.poll():
                self.window, self.alert = None, False  # ended by itself: no error shown any more
        self.closing = [window for window in self.closing if window.poll()]

    def tend_spare(self):
        """One spare per dictation, once its window is gone and has saved its settings."""
        if self.spare is not None and self.spare.child.poll() is not None:
            self.spare.end()
            self.spare = None
        if (self.spare_due and self.status is None and not (self.hung_up or self.behind)
                and self.dictation is None and self.delivery is None and self.waiting is None and not self.alert
                and self.window is None and not self.closing):
            self.spare_due = False
            try:
                self.spare = Spare(self.host)
            except OSError:
                pass  # the next dictation starts a fresh window

    def editor_open(self):
        """The user's own editor (opened with the editor key, see bridge.take_editor_lock) is still running."""
        try:
            return locked(editor_lock(self.relay_id))
        except (OSError, VoiceError):
            return False

    def agent_busy(self):
        """The editor key would not reach the agent's prompt: its terminal is in line mode (nobody reads keys one
        by one, the key would be echoed and wait in the line, Aider while it answers), it asks a question
        (Agent.question) or it runs a program (Agent.alone)."""
        if self.master is None:
            return False
        try:
            if termios.tcgetattr(self.master)[3] & termios.ICANON:
                return True
        except termios.error:
            return False
        if self.question and self.question.search(self.last_line()):
            return True  # a yes/no question of the agent: the editor key would put the text into the answer
        return self.alone and bool(children(children(self.pid)))  # keeper -> agent -> a program it runs

    def last_line(self):
        """The line the agent printed last, without escape sequences (redraws of the same line included)."""
        return ESCAPES.sub(b'', self.shown.rsplit(b'\n', 1)[-1]).decode('utf-8', 'replace')

    def may_be_ending(self):
        return time.monotonic() < self.ending_until

    def blocked(self):
        """Why the editor key must not be pressed now: 'editor' (the user's own editor is open, the key would go
        into it, help in nano), 'busy' (see agent_busy and hold_key) or None."""
        if self.editor_open():
            return WaitReason.EDITOR
        return WaitReason.BUSY if self.may_be_ending() or self.agent_busy() else None

    def escaped(self):
        """A plain Esc went to the agent, where it also closes an open dialog. While the window shows a red error it
        closes the window as well; nothing is inserted, the text stays for the next dictation key. Esc never reaches
        the window itself: its keyboard went back to the terminal with the handover. While a dictation runs under
        Right Ctrl tracking and the terminal still has the keyboard, Esc pauses a Right Ctrl recording without
        transcribing."""
        if self.alert:
            self.close_window()
        if self.dictation is not None and (self.flags.wide or self.keys.focus.wanted or self.rctrl_hold):
            self.rctrl_hold = False
            self.tell_window(RelayState.RCTRL_PAUSE)

    def deliver(self, path):
        if self.ending or self.hung_up or self.behind or self.status is not None:
            return
        reason = self.blocked()
        if reason:
            if self.waiting is None:
                self.waiting_until = time.monotonic() + KEEP_SECONDS  # an editor that never lets go of the lock
            if reason != self.waiting_reason:
                self.waiting_reason = reason
                self.report(RelayState.WAITING, reason)
            self.waiting = path
            self._sync_enter_block()
            return
        if self.keys.held or self.to_agent.endswith(b'\x1b') or time.monotonic() - self.escape_at < ESCAPE_GAP:
            if self.waiting is None:
                self.waiting_until = time.monotonic() + KEEP_SECONDS
            self.waiting = path  # check_delivery() tries again
            self.waiting_reason = None
            self._sync_enter_block()
            return
        self.waiting = None
        self.waiting_reason = None
        try:
            if self.live is not None:
                self.close_receipt()
                self.receipt = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
            os.utime(path, follow_symlinks=False)  # opens the short window in which the editor accepts it
        except OSError:
            self.return_copy(unsent=path)
            self._sync_enter_block()  # a text that waited for the key gap still holds Enter back
            return
        if self.reported != RelayState.NOT_TAKEN:  # else the keys of the failed delivery can still be queued
            forget_retries(self.relay_id)
        self.to_agent.press(self.editor_key)
        self.key_sent = False
        now = time.monotonic()
        self.delivery = (path, now + TAKE_SECONDS, now)
        self.retries_sent = 0
        self.reported = None
        self._sync_enter_block()
        self.report(RelayState.DELIVERING)

    @staticmethod
    def _age_pending(path):
        old = time.time() - TAKE_SECONDS - 1
        os.utime(path, (old, old), follow_symlinks=False)

    def check_delivery(self):
        if self.ending and self.delivery:
            path = self.delivery[0]
            claim = taking_path(path)
            if self.claim_active(claim):
                return
            if os.path.lexists(path) or os.path.lexists(claim):
                if self.release_windows():
                    return
            elif self.claim_active(claim) or os.path.lexists(claim) or os.path.lexists(path):
                return  # the editor may have renamed or returned the file between the two looks
            else:
                self.finish_offer()
            self.delivery = None
            self._sync_enter_block()
            return
        if self.waiting:
            self.deliver(self.waiting)
        if self.waiting:
            path_waiting = self.waiting
            expired = time.monotonic() > self.waiting_until
            if expired:
                self.waiting = None
                self.waiting_reason = None
            try:  # young while it waits (no other relay's cleanup takes it), and outside the take window
                self._age_pending(path_waiting)
            except OSError:
                self.waiting = self.waiting_reason = None
                self._sync_enter_block()
                self.return_copy(unsent=path_waiting)
                return
            if expired:
                self.report(RelayState.NOT_TAKEN)  # the next dictation key offers it again
        if not self.delivery:
            return
        path, deadline, start = self.delivery
        now = time.monotonic()
        claim = taking_path(path)  # an editor took it and still writes the draft (bridge.take_pending)
        if (self.retry_key and self.retries_sent < 2 and now - start < FAIL_SECONDS
                and now - start >= (2.0, 4.5)[self.retries_sent]
                and os.path.lexists(path) and not os.path.lexists(claim)
                and not self.blocked() and not self.keys.held and not self.to_agent.endswith(b'\x1b')
                and now - self.escape_at >= ESCAPE_GAP):
            try:
                fresh = abs(time.time() - os.stat(path, follow_symlinks=False).st_mtime) <= TAKE_SECONDS
            except OSError:
                fresh = False
            if fresh:
                try:  # before the key: codex-editor must know that it may get one too many
                    mark_retry(self.relay_id)
                except (OSError, VoiceError):
                    pass
                else:
                    self.to_agent.press(self.editor_key)
                    self.retries_sent = 2 if now - start >= 4.5 else 1
        if not pending_or_claim(path):
            self.delivery = None
            self._sync_enter_block()
            self.finish_offer()
        elif now > deadline and not os.path.lexists(path) and locked(claim):
            pass  # an editor still writes it (slow machine): done or given back once it lets go, never twice
        elif now > deadline:
            self.delivery = None
            self._sync_enter_block()
            if self.confirmed():  # the draft was written but removing the claim failed
                self.finish_confirmed()
                return
            try:  # an editor that took it but never confirmed (it died): the text comes back, it is never lost
                if not os.path.lexists(path):
                    info = os.lstat(claim)
                    if self.receipt is not None and not os.path.samestat(info, os.fstat(self.receipt)):
                        self.return_copy()
                        return
                    if info.st_mtime_ns == TAKEN_MTIME_NS:
                        self.finish_confirmed()
                        return
                    os.rename(claim, path)
            except FileNotFoundError:
                if not os.path.lexists(path):
                    self.finish_offer()
                    return
            except OSError:
                self.return_copy()
                return
            try:  # close the window: from now on only the next Ctrl+Alt+V offers it, never the user's own editor key
                self._age_pending(path)
            except OSError:
                self.return_copy()
                return
            self.close_receipt()
            if self.reported != RelayState.NOT_TAKEN:
                self.report(RelayState.NOT_TAKEN)
        elif now - start >= FAIL_SECONDS and self.reported != RelayState.NOT_TAKEN:
            self.reported = RelayState.NOT_TAKEN
            self.report(RelayState.NOT_TAKEN)  # a late take until the deadline still closes the window
        elif now - start >= LATE_SECONDS and self.reported is None:
            self.reported = RelayState.LATE
            self.report(RelayState.LATE)

    def hold_live_lock(self):
        """The kernel frees it when this process dies however it does, which is how remove_stale() knows."""
        if self.live is None:
            fd = os.open(live_lock(self.relay_id), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)  # waits out a cleanup that is just looking at it
            self.live = fd

    def drop_pending(self):
        self.forget_offer()
        self.last_text = None  # the relay ends or the session is over: the last dictation goes with it
        for path in (lambda: pending_path(self.relay_id), lambda: taking_path(pending_path(self.relay_id)),
                     lambda: editor_lock(self.relay_id), lambda: live_lock(self.relay_id),
                     lambda: retry_mark(self.relay_id)):
            try:
                os.unlink(path())
            except (OSError, VoiceError):
                pass
        if self.live is not None:
            os.close(self.live)
            self.live = None


class KeyBridge(Relay):
    """Around Herdr: no dictation here, the relay of each agent in a pane does that. Only HerdrKeys changes what the
    terminal sends."""

    # A Herdr server started from here keeps its environment for every pane: marked as a session, no agent in a pane
    # would start behind its own relay (shell-init).
    marks_session = False

    def __init__(self, argv):
        super().__init__('Herdr', argv)
        self.keys = HerdrKeys()

    def user_input(self, data):
        self.no_kitty = self.no_kitty or self.protocol.terminal_input(data) == 'unsupported'
        self.keys.focus.typed(data)
        self.watcher.check()
        self.to_agent += self.keys.feed(data)

    def service_wanted(self):
        # without an answer to Herdr's question the terminal may report Right Ctrl itself: it would count twice
        return self.no_kitty and super().service_wanted()

    def service_event(self, event):
        self.to_agent += self.keys.right_ctrl(event)

    def rctrl_down(self):
        return self.keys.pressed_at is not None or self.keys.holding


def main(argv):
    agent = AGENTS.get(argv[2]) if len(argv) > 2 and argv[1] == '--agent' else None
    first = 3 if agent else 2
    herdr = argv[1:2] == ['--herdr']
    if (len(argv) < first + 2 or argv[first] != '--' or not argv[first + 1].startswith('/')
            or (argv[1] == '--agent' and agent is None)):
        print('Usage: relay.py --agent NAME -- /path/to/program [ARGS...]', file=sys.stderr)
        return 2
    host, key, alone, question = (agent.host, agent.key, agent.alone, agent.question) if agent else (
        argv[1], CTRL_G, False, None)
    program = argv[first + 1:]
    if terminal_gone(0) or terminal_gone(1):
        return 128 + signal.SIGHUP  # closed while this started: the program would run on with nobody there
    if not (os.isatty(0) and os.isatty(1)):
        os.execv(program[0], program)  # no terminal (pipe, script): nothing to relay, no dictation key
    try:
        options = {'retry_key': True} if agent and agent.retry_key else {}
        relay = KeyBridge(program) if herdr else Relay(host, program, key, alone, question, **options)
        status = relay.run()
    except (OSError, termios.error) as exc:
        print(f'whisptastic relay: {exc}', file=sys.stderr)
        return 1
    return status if status is not None else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
