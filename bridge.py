# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared part of the external-editor adapters (agent-editor, codex-editor, draft-editor) and the terminal relay.

Every harness in AGENTS calls $VISUAL with a draft file and reads it back after the editor exits. relay.py
dictates while the conversation stays on screen, stores the finished text as a pending file and presses the
harness' own editor key. The adapters append that text to the draft and never send anything themselves.
"""
from enum import Enum
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import select
import signal
import stat
import subprocess
import sys
import termios
import threading
import time

from backend import MAX_TEXT, VoiceError, clean_text, runtime_dir
import i18n
from i18n import SETTINGS, t


class Agent:
    """A terminal harness that takes dictations through its external editor ($VISUAL).

    host: the name Whisptastic shows. key: the bytes that open the external editor, pressed by the relay.
    alone: the agent counts as busy while it has child processes. For keys that do harm in a program the agent
    runs in its terminal (Ctrl+X Ctrl+E runs the line in bash); not for agents with helpers that never end.
    draft: the name of the draft file the harness hands to $VISUAL, None where an own adapter checks it
    (agent-editor, codex-editor). Harnesses with a draft pattern write it into $TMPDIR, which agent-voice
    points at a private folder named FOLDER_PREFIX + name in $XDG_RUNTIME_DIR (see draft-editor).
    question: a question the harness asks in its own input line, matched against the last line it printed. The
    editor key opens that answer there, so the agent counts as busy until the question is answered.
    retry_key: retry the editor key during handover. Codex needs this because it ignores the key while loading.
    """

    def __init__(self, host, key, draft=None, alone=False, question=None, retry_key=False):
        self.host, self.key, self.draft, self.alone = host, key, draft and re.compile(draft), alone
        self.question = question and re.compile(question)
        self.retry_key = retry_key


AGENTS = {
    'claude': Agent('Claude Code', b'\x07'),  # Ctrl+G, measured with Claude Code 2.1.328 (legacy and kitty mode)
    'codex': Agent('Codex', b'\x07', retry_key=True),  # Ctrl+G, measured with codex-cli 0.165.0
    # Ctrl+Alt+G, a binding opencode-voice adds next to the default Ctrl+X E (OPENCODE_CLI_CONFIG_CONTENT). One key,
    # so it never types a letter when a dialog has the focus. Source: OpenCode v2, packages/tui/src/editor.ts
    # writes os.tmpdir()/<Date.now()>.md. Measured with OpenCode 2.4.0.
    'opencode': Agent('OpenCode', b'\x1b\x07', r'[0-9]{13}\.md'),
    # Ctrl+X Ctrl+E, Aider's own binding (aider/io.py), also in its yes/no questions (confirm_ask). aider/editor.py
    # writes tempfile.mkstemp(suffix='.md'). Measured with aider 0.86.2.
    'aider': Agent('Aider', b'\x18\x05', r'tmp[a-z0-9_]{8}\.md', alone=True, question=r'\(Y\)es/\(N\)o'),
    # Ctrl+G opens $VISUAL/$EDITOR (editing.OpenEditor, splitEditorCommand) with Go os.CreateTemp("",
    # "antigravity-prompt-*.txt") in $TMPDIR (1.5.30 used "jetski-prompt-*.txt"). Measured with agy 1.6.5.
    'agy': Agent('Antigravity', b'\x07', r'(?:jetski|antigravity)-prompt-[0-9]+\.txt'),
    # Ctrl+G (app.editor.external) opens $VISUAL/$EDITOR (split on spaces) with $TMPDIR/pi-editor-XXXXXX/prompt.md
    # (Node mkdtempSync, 0700 subdir). Measured with pi 1.8.0.
    'pi': Agent('Pi', b'\x07', r'pi-editor-[A-Za-z0-9._-]{6}/prompt\.md'),
}
FOLDER_PREFIX = 'whisptastic-'
OWN_EDITORS = frozenset({'agent-editor', 'codex-editor', 'draft-editor'})  # never the user's editor


def drop_typeahead():
    """Discard keys typed into the harness terminal while Whisptastic ran in the background.

    The harness reads its tty again after the editor exits; a buffered Enter would submit the draft.
    """
    try:
        fd = os.open('/dev/tty', os.O_RDWR | os.O_NOCTTY | os.O_CLOEXEC)
    except OSError:
        return
    try:
        termios.tcflush(fd, termios.TCIFLUSH)
    except termios.error:
        pass
    finally:
        os.close(fd)


class TextEnum(str, Enum):
    """String-valued enum compatible with Python 3.8+."""

    def __str__(self):
        return self.value


class RelayState(TextEnum):
    """Handover states sent from relay.py to voice.py --relay on stdin."""
    DELIVERING = 'delivering'
    WAITING = 'waiting'
    LATE = 'late'
    NOT_TAKEN = 'not_taken'
    FAILED = 'failed'
    DONE = 'done'
    AGAIN = 'again'  # a last dictation is on offer (key R)
    AGENT_GONE = 'agent_gone'  # the agent ended: the window stays and copies the text to the clipboard
    KEEP_TEXT = 'keep_text'  # another dictation replaces an untaken reply: show the old text to copy
    # Right Ctrl and Esc in the terminal while the window has no keyboard yet (it opens, or the compositor kept the
    # focus in the terminal). The window acts on them only before the handover (ignored once handed over).
    RCTRL_TAP = 'rctrl_tap'  # Right Ctrl tapped alone: as a tap in the window (start or finish hands-free)
    RCTRL_RELEASE = 'rctrl_release'  # the hold that opened the window (--start-right-ctrl=hold) ended: transcribe
    RCTRL_PAUSE = 'rctrl_pause'  # Esc or another key during a terminal Right Ctrl hold: pause without transcribing


TERMINAL_KEYS = frozenset({RelayState.RCTRL_TAP, RelayState.RCTRL_RELEASE, RelayState.RCTRL_PAUSE})


class WaitReason(TextEnum):
    """Why a pending dictation waits before the relay presses the editor key."""
    BUSY = 'busy'
    EDITOR = 'editor'


RELAY_STATES = tuple(state.value for state in RelayState)
RELAY_REASONS = tuple(reason.value for reason in WaitReason)
ALERT_STATES = frozenset({RelayState.NOT_TAKEN, RelayState.FAILED})


def launch_window(*args, stderr=subprocess.DEVNULL):
    home = Path.home()
    env = {k: os.environ[k] for k in ('XDG_RUNTIME_DIR', 'WAYLAND_DISPLAY', 'XDG_ACTIVATION_TOKEN')
           if k in os.environ}
    env.update(HOME=str(home), PATH='/usr/bin', LANG='C.UTF-8')
    child = subprocess.Popen([str(home / '.local/bin/whisptastic'), *args], env=env, cwd='/', stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=stderr, start_new_session=True)
    os.set_blocking(child.stdin.fileno(), False)
    return child


def window_files():
    """State of every file a window reads while it is built: the program, the settings and the user's GTK style."""
    home, app = Path.home(), Path(__file__).parent
    if app.parent.name == 'releases':  # an update moves `current`: only the links of the program folder then change
        app = app.parent.parent
    paths = [SETTINGS, home / '.local/bin/whisptastic']
    for folder, files in ((app, '*'), (app / 'icons', '*'), (home / '.config/gtk-4.0', '**/*')):
        try:
            paths += folder.glob(files)
        except OSError:
            pass
    found = {}
    for path in paths:
        try:
            info = os.stat(path)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            found[path] = info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    return found


class Spare:
    """The next dictation window of a relay, built ahead but not shown (voice.py --spare). Until take() it has no
    microphone, no lock and no text. It ends by itself when the relay is gone (EOF) or nobody needs it for a while."""
    START = {None: b'open\n', 'tap': b'tap\n', 'hold': b'hold\n'}  # the relay's one line, by --start-right-ctrl
    ACK = b'\x06'  # the window's answer, before it takes the dictation lock
    ANSWER_SECONDS = 0.2  # a waiting window answers in about 2 ms, a busy or swapped-out one later

    def __init__(self, host):
        self.lock = threading.Lock()
        self.cancelled = False
        self.files = window_files()  # before the start: a file replaced while the window loads counts as changed
        self.child = launch_window('--host', host, '--relay', '--spare')

    def cancel(self):
        """Kill a spare whose take() may still wait in another thread, leaving pipes open for that thread to close."""
        with self.lock:
            self.cancelled = True
            if self.child.poll() is None:
                self.child.kill()

    def take(self, right_ctrl):
        """The process, now the window of this key press, or None: then it has been ended and a fresh one is needed."""
        out = self.child.stdout
        try:
            same = self.files == window_files()
            with self.lock:
                ok = same and not self.cancelled
                if ok:
                    os.write(self.child.stdin.fileno(), self.START[right_ctrl])
            if ok and select.select([out], [], [], self.ANSWER_SECONDS)[0] and os.read(out.fileno(), 1) == self.ACK:
                with self.lock:
                    if not self.cancelled:
                        return self.child
        except OSError:
            pass  # it ended meanwhile
        self.end()
        return None

    def end(self):
        with self.lock:
            self.cancelled = True
            if self.child.poll() is None:
                self.child.kill()
            for pipe in (self.child.stdin, self.child.stdout):
                try:
                    pipe.close()
                except OSError:
                    pass
            try:
                self.child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass  # stuck inside the kernel: with SIGKILL pending it never gets to run its own code again


class Dictation:
    """The Whisptastic window of one relay dictation (voice.py --host AGENT --relay).

    The window writes the finished text as one line and stays; the relay then reports the handover with state
    lines on the window's stdin (see voice.RelayInput). Writes never block: the pipe is non-blocking and every line is
    far below PIPE_BUF, so it arrives whole or not at all. A window that does not take a line counts as gone.
    The window runs in its own session, so Ctrl+Z in the terminal (killpg) never stops it.
    """
    KILL_AFTER = 1.2  # s after close() or expect_exit() before a window that still runs is killed (by poll)
    stderr = subprocess.DEVNULL  # the installer's opening check keeps the window's errors
    AGAIN = object()  # the window's reply when the user asked for the last dictation again (no text in it)

    def __init__(self):
        self.child = None
        self.fd = None  # write end of the window's stdin, None once closed
        self.kill_at = None
        self.closed = False  # close() came first (Ctrl+Z while the window was still starting)
        self.spare = None  # a Spare that may become this window
        self._starting = False
        self.released = False  # the window keeps the text on its own; close() must leave it
        self.closes = False  # its reply said so: it ends by itself and takes no handover states
        self.hides = False  # its reply said so: without the floating layer it is off the screen and only waits
        # start() runs on the relay's dictation thread while the main loop may already send (a Right Ctrl release):
        # lines sent before the window exists wait here and go out right after it started.
        self.lock = threading.Lock()
        self._start_done = threading.Condition(self.lock)
        self.early = []

    def extra_args(self):
        return []

    def start(self, host, relay=True, right_ctrl=None):
        """right_ctrl: 'tap' or 'hold' when Right Ctrl in the terminal opened it: the window records at once."""
        with self.lock:
            if self.closed:
                return
            self._starting = True
            spare = self.spare
        try:
            child = None
            if spare is not None:
                child = spare.take(right_ctrl)
                if child is None:
                    with self.lock:
                        self.spare = None
            if child is None:
                with self.lock:
                    if self.closed:
                        return
                child = launch_window('--host', host, *(['--relay'] if relay else []),
                                      *([f'--start-right-ctrl={right_ctrl}'] if right_ctrl else []), *self.extra_args(),
                                      stderr=self.stderr)
            with self.lock:
                self.spare = None
                self.child = child
                self.fd = child.stdin.fileno()
                early, self.early = self.early, []
                if self.closed:
                    self._close_locked()
                else:
                    for state, reason in early:
                        self._write_locked(state, reason)
        finally:
            with self.lock:
                self.spare = None
                self._starting = False
                self._start_done.notify_all()

    def agent_ended(self):
        """Tell the window and let it go: it keeps what was said, so close() must not end it afterwards. A window
        still recording that does not read the line within KILL_AFTER stays the relay's to kill. A hidden window has
        already released its recorder and can receive the line later. One that has not started never starts."""
        with self.lock:
            started = self.child is not None
        if not started:
            self.close()
            return
        self._release(RelayState.AGENT_GONE)

    def release_text(self):
        """Detach a finished dictation so its preview can outlive the relay."""
        return self._release(RelayState.KEEP_TEXT)

    def _release(self, state):
        with self.lock:
            if self.released:
                return True
            if self.child is None or self.child.poll() is not None or not self._write_locked(state):
                return False
            if state == RelayState.AGENT_GONE and not self.hides:
                deadline = time.monotonic() + self.KILL_AFTER
                # A window still recording must read the release before the relay leaves it running.
                while any(fcntl.ioctl(self.fd, termios.FIONREAD, bytes(4))):
                    if time.monotonic() >= deadline or self.child.poll() is not None:
                        return False
                    time.sleep(0.005)
            self.released = True
            self._drop_input_locked()
            return True

    def read_text(self, parent):
        """The cleaned text, AGAIN if the window asked for the last text once more, or None if the dictation was
        cancelled or the harness (pidfd parent) ended."""
        if self.child is None:
            return None
        out = self.child.stdout
        try:
            chunks = bytearray()
            while True:  # no deadline: a paused recording does not expire
                ready, _, _ = select.select([parent, out], [], [], 0.25)
                if parent in ready:
                    self.agent_ended()
                    return None
                if out not in ready:
                    continue
                # Emptying the pipe lets the window hide, so shutdown must see the classified reply.
                with self.lock:
                    block = os.read(out.fileno(), 16384)
                    if block:
                        chunks.extend(block)
                        end = chunks.find(b'\n')
                        if end >= 0:
                            # A rejected reply still marks a window that closes by itself.
                            reply = json.loads(chunks[:end])
                            self.closes = isinstance(reply, dict) and reply.get('closes') is True
                            text = self.parse(chunks[:end])
                            if self.closes and reply.get('hides') is True:
                                self.closes, self.hides = False, True
                            return text
                        if len(chunks) > MAX_REPLY:
                            raise VoiceError('Dictation too long.')
                        continue
                # EOF without a line end: a window that writes its reply when it closes (no layer shell)
                if self.child.wait(timeout=2) != 0 or not chunks:
                    return None
                return self.parse(chunks)
        finally:
            out.close()

    @staticmethod
    def parse(raw):
        reply = json.loads(bytes(raw).decode('utf-8'))
        if isinstance(reply, dict) and 'again' in reply:  # exactly {"version": 1, "again": true}, nothing else
            if reply.get('version') == 1 and set(reply) == {'version', 'again'} and reply['again'] is True:
                return Dictation.AGAIN
            raise VoiceError('Invalid reply from the dictation window.')
        if not isinstance(reply, dict) or reply.get('version') != 1 or not isinstance(reply.get('text'), str):
            raise VoiceError('Invalid reply from the dictation window.')
        return clean_text(reply['text'].encode('utf-8'), speech=False).encode('utf-8')

    def _write_locked(self, state, reason=None):
        if self.fd is None:
            return False
        line = json.dumps({'state': state, **({'reason': reason} if reason else {})}).encode('ascii') + b'\n'
        try:
            if os.write(self.fd, line) == len(line):
                return True
        except OSError:  # BrokenPipeError: gone; BlockingIOError: it does not read
            pass
        self._drop_input_locked()
        return False

    def _drop_input_locked(self):
        if self.fd is not None:
            self.fd = None
            try:
                self.child.stdin.close()
            except OSError:
                pass

    def _close_locked(self):
        if self.released:
            return
        self.closed = True
        self.early.clear()
        if not self.hides:  # an end of file would bring a hidden window back before the signal ends it
            self._drop_input_locked()
        if self.spare is not None and self._starting:
            self.spare.cancel()
        if self.child is not None and self.child.poll() is None:
            self.child.terminate()
            if self.kill_at is None:
                self.kill_at = time.monotonic() + self.KILL_AFTER

    def expect_exit(self):
        """Its reply said it closes by itself: poll() kills it if it has not within KILL_AFTER. Its stdin stays open,
        because an end of file reads as an ended agent there."""
        with self.lock:
            if self.kill_at is None:
                self.kill_at = time.monotonic() + self.KILL_AFTER

    def send(self, state, reason=None):
        """Tell the window a handover state; False if it cannot take it (closed, gone, not reading). Before the window
        started, the line waits for it."""
        with self.lock:
            if self.child is None and not self.closed:
                if len(self.early) < 8:
                    self.early.append((state, reason))
                return True
            return self._write_locked(state, reason)

    def drop_input(self):
        """EOF for the window: it closes only if it has no recording and no text, else it goes on on its own."""
        with self.lock:
            self._drop_input_locked()

    def poll(self):
        """True while the window runs and is the relay's to end. Reaps it without waiting; kills it once KILL_AFTER has
        passed since close() or expect_exit()."""
        with self.lock:
            if self.child is None or self.released:
                return False
            if self.child.poll() is not None:
                self._drop_input_locked()
                return False
            if self.kill_at is not None and time.monotonic() >= self.kill_at:
                self.child.kill()
                self.kill_at = None
            return True

    def close(self, keep_hidden=False):
        """End the window now, unless a stop must keep its hidden text. Wait for classification or a start handoff."""
        spare = None
        with self.lock:
            if keep_hidden and self.hides:
                return False
            if self.spare is not None and not self._starting:
                spare, self.spare = self.spare, None
            self._close_locked()
            while self._starting:
                self._start_done.wait()
        if spare is not None:
            spare.end()
        return True


LIMIT = 1024 * 1024  # larger drafts are left untouched


def open_in_private_folder(folder, name, private_file=True):
    """Open folder/name for reading and writing, only if folder (and any subdirectory in name) belong to this user and
    nobody else may read them, and the file is a plain file with a single name. Neither the file nor any subdirectory
    inside folder may be a symlink (O_NOFOLLOW); folders above folder may be, other programs of the same user are
    trusted anyway.

    private_file=False: the file may have been created with the user's umask (OpenCode, Aider, Pi do not set a
    mode). Nobody else can reach it through the private folder; it is made 0600 before anything is read."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    parts = Path(name).parts
    if not parts or any(p in ('', '.', '..') or '/' in p for p in parts):
        raise VoiceError('Unsafe draft path.')
    a = os.open(folder, flags)
    try:
        for subdir in parts[:-1]:
            info = os.fstat(a)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise VoiceError('Unsafe draft folder.')
            nxt = os.open(subdir, flags, dir_fd=a)
            os.close(a)
            a = nxt
        info = os.fstat(a)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise VoiceError('Unsafe draft folder.')
        fd = os.open(parts[-1], os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=a)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or (private_file and info.st_mode & 0o077)):
            os.close(fd)
            raise VoiceError('Unsafe draft file.')
        if info.st_mode & 0o077:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                os.close(fd)
                raise
        return os.fdopen(fd, 'r+b', buffering=0)
    finally:
        os.close(a)


def fill_draft(draft, produce):
    """Append produce(harness pidfd) to the harness' draft file; a blank line separates it from text that
    is already there. Nothing changes if the dictation is empty, the harness ended meanwhile or the draft
    changed under us. Keys typed into the terminal meanwhile are discarded, so nothing gets sent.
    True if the text was written."""
    initial = draft.read(LIMIT + 1)
    if len(initial) > LIMIT:
        raise VoiceError('Draft too large, left unchanged.')
    parent = os.pidfd_open(os.getppid())
    try:
        text = produce(parent)
        if not text or select.select([parent], [], [], 0)[0]:
            return False
        draft.seek(0)
        if draft.read(LIMIT + 1) != initial:
            raise VoiceError('Draft changed meanwhile.')
        kept = initial.rstrip()  # exactly one blank line, however many line ends the agent puts after its draft
        extra = memoryview((b'\n\n' if kept else b'') + text)
        end = len(kept) + len(extra)
        try:
            draft.seek(len(kept))
            while extra:  # unbuffered: one write may take only a part
                extra = extra[draft.write(extra):]
            draft.truncate(end)
        except OSError:
            try:  # cut first: a full copy-on-write disk (btrfs) also refuses to write the old line ends back
                draft.truncate(len(kept))
                draft.seek(len(kept))
                draft.write(initial[len(kept):])
            except OSError:
                pass  # only line ends are missing; half a dictation would be inserted again by the retry
            raise
        return True
    finally:
        os.close(parent)
        drop_typeahead()


# A reply carries at most MAX_TEXT bytes of text. JSON (ensure_ascii=False) escapes " and \ to two bytes each; control
# characters would take six, but clean_text never lets one through, so a valid reply is never longer than this. The text limit itself is checked after decoding (clean_text).
MAX_REPLY = 2 * MAX_TEXT + 1024
PENDING_DIR = 'whisptastic-pending'  # in $XDG_RUNTIME_DIR, not in the agent's TMPDIR where its tools write
RELAY_ID = re.compile(r'relay-[0-9a-f]{16}')
TAKE_SECONDS = 8  # the relay's delivery window, measured from its first editor key
TAKING = '.taking'  # suffix of a text an editor took and is writing into the draft right now
RETRY_MARK = '.retry'
# A queued key is read once Codex answers again, which can take seconds. The relay marks the keys the user types
# (note_user_key), so this only limits how long a key it did not recognize stays without an editor.
LEFTOVER_SECONDS = 30
USER_KEY = 1  # the retry mark's time while a key the user typed is on its way to the agent
KEEP_SECONDS = 600  # an undelivered text is offered again on the next dictation key for this long
# The dictation window reports a handover that takes this long, first neutrally, then as not taken (with its sound).
# Measured over 10 runs per agent: the editor took the text within 0.30 s (Claude Code, first run) and
# 0.07 s otherwise (Codex, OpenCode, Aider). Both stay below TAKE_SECONDS: a late take still closes the window.
LATE_SECONDS = 2
FAIL_SECONDS = 6


def pending_path(relay_id, create=False):
    """Pending text of one relay in a private 0700 folder."""
    if not RELAY_ID.fullmatch(relay_id or ''):
        raise VoiceError('Invalid relay id.')
    return pending_dir(create) / relay_id


def pending_dir(create=False):
    folder = runtime_dir() / PENDING_DIR
    if create:
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            pass
    info = os.lstat(folder)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise VoiceError('Unsafe Whisptastic folder.')
    return folder


def write_pending(path, text):
    """Atomic: a half-written file is never visible (temporary name, then rename)."""
    data = json.dumps({'version': 1, 'text': text.decode('utf-8')}, ensure_ascii=False).encode('utf-8')
    i18n.write_private(path, data)


def taking_path(path):
    return path.with_name(path.name + TAKING)


def take_pending():
    """Text the relay of this agent finished, consumed exactly once and only right after the relay
    pressed Ctrl+G. None if there is none, so the editor opens the user's normal editor instead.
    The text stays claimed (TAKING) until the editor calls taken() or give_back(): the relay reports the
    hand-over done only then, never while the draft is still unwritten."""
    try:
        path = pending_path(os.environ.get('WHISPTASTIC_RELAY', ''))
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except (OSError, VoiceError):
        return None
    claim = taking_path(path)
    try:
        info = os.fstat(fd)
        # abs(): a clock set back a little (NTP) since the relay's request must not refuse the text
        if abs(time.time() - info.st_mtime) > TAKE_SECONDS:
            os.close(fd)
            return None  # not requested just now: the user pressed Ctrl+G, leave it for the relay
        # held until this editor process ends: while it writes the draft, the relay never takes the text back
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.rename(path, claim)  # exactly once: a second editor finds nothing
        now = os.stat(claim, follow_symlinks=False)
    except OSError:
        os.close(fd)
        return None
    if (now.st_dev, now.st_ino) != (info.st_dev, info.st_ino):  # replaced between open and rename: not ours
        try:
            os.rename(claim, path)
        except OSError:
            pass
        os.close(fd)
        return None
    try:
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or info.st_nlink != 1):
            raise ValueError
        reply = json.loads(os.read(fd, MAX_REPLY + 1).decode('utf-8'))
        if reply.get('version') != 1 or not isinstance(reply.get('text'), str):
            raise ValueError
        text = clean_text(reply['text'].encode('utf-8'), speech=False).encode('utf-8')
        if not text:
            raise ValueError
        _claims.append(fd)  # closed (lock released) by taken(), give_back() or the end of this process
        return text
    except (OSError, ValueError, AttributeError, VoiceError):
        _unlink(claim)  # rejected: it never stays behind
        os.close(fd)
        return None


_claims = []


def _release():
    while _claims:
        os.close(_claims.pop())


# The relay keeps a descriptor to the offered inode. Mark it before unlinking so a lost
# directory entry cannot impersonate a successful draft write, even on a full disk.
TAKEN_MTIME_NS = 0


def taken():
    """The editor wrote the taken text into the draft: the hand-over is done."""
    if _claims:
        try:
            os.utime(_claims[-1], ns=(TAKEN_MTIME_NS, TAKEN_MTIME_NS))
        except OSError:
            pass  # still remove the claim: a written draft must not be offered twice
    try:
        _unlink(taking_path(pending_path(os.environ.get('WHISPTASTIC_RELAY', ''))))
    except (OSError, VoiceError):
        pass
    _release()


def _unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def give_back(text):
    """The draft could not take a pending text: store it again, already outside the delivery window, so
    the relay reports "not taken" and the next Ctrl+Alt+V offers it again. The dictation is never lost."""
    try:
        path = pending_path(os.environ.get('WHISPTASTIC_RELAY', ''), create=True)
        write_pending(path, text)
        old = time.time() - TAKE_SECONDS - 1
        os.utime(path, (old, old), follow_symlinks=False)
        _unlink(taking_path(path))
    except (OSError, VoiceError):
        pass
    _release()  # a claim left behind (the write failed) goes back to the relay at its deadline


def retry_mark(relay_id, create=False):
    """Exists once the relay pressed the editor key again for one text, or the user typed it during a handover. Its
    time is that of the last editor run since then (0: none yet), or USER_KEY."""
    return pending_path(relay_id, create).with_suffix(RETRY_MARK)


def mark_retry(relay_id):
    path = retry_mark(relay_id, create=True)
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
    if os.stat(path, follow_symlinks=False).st_mtime != USER_KEY:
        os.utime(path, (0, 0), follow_symlinks=False)


def note_user_key(relay_id, handover):
    """The user typed the editor key: the next editor start without a dictation is theirs. During a handover a retry
    can still follow, so the key is kept even before there is one. Otherwise no mark means nothing was retried."""
    try:
        path = retry_mark(relay_id, create=handover)
        if handover:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
        os.utime(path, (USER_KEY, USER_KEY), follow_symlinks=False)
    except (OSError, VoiceError):
        pass


def forget_retries(relay_id):
    """Drops the mark of an earlier text. A key the user typed that no editor has served yet stays noted."""
    try:
        path = retry_mark(relay_id)
        if os.stat(path, follow_symlinks=False).st_mtime != USER_KEY:
            os.unlink(path)
    except (OSError, VoiceError):
        pass


def leftover_key():
    """True if this editor start comes from a key the relay queued behind one an editor has already served."""
    try:
        ended = os.stat(retry_mark(os.environ.get('WHISPTASTIC_RELAY', '')), follow_symlinks=False).st_mtime
    except (OSError, VoiceError):
        return False
    return ended != USER_KEY and abs(time.time() - ended) <= LEFTOVER_SECONDS


def editor_done(users_own):
    """The quiet time starts here. Only the user's own editor uses up the key they typed: queued behind a dictation,
    it still has to open one."""
    try:
        mark = retry_mark(os.environ.get('WHISPTASTIC_RELAY', ''))
        if users_own or os.stat(mark, follow_symlinks=False).st_mtime != USER_KEY:
            os.utime(mark, follow_symlinks=False)
    except (OSError, VoiceError):
        pass


def editor_lock(relay_id):
    """Path of the lock the user's own editor holds while it is open (see user_editor)."""
    return pending_path(relay_id, create=True).with_suffix('.editor')


def live_lock(relay_id):
    """Path of the lock a relay holds while it lives, once it has stored a text."""
    return pending_path(relay_id, create=True).with_suffix('.live')


def take_editor_lock():
    """Exclusive lock on this relay's editor lock file, or None (no relay, or it cannot be had). Close-on-exec: only
    this process holds it, never a daemon the editor starts (emacs --daemon, a VS Code server)."""
    try:
        fd = os.open(editor_lock(os.environ.get('WHISPTASTIC_RELAY', '')),
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except (OSError, VoiceError):
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.utime(fd)  # a held lock is never too old for remove_stale
        return fd
    except OSError:
        os.close(fd)
        return None


def run_holding(fd, argv):
    """Run the editor as a child and hold the lock until it exits, like git waits for its editor. Ctrl+C and
    Ctrl+\\ belong to the editor, this process only waits and passes the exit status on."""
    pid = os.fork()
    if pid == 0:
        try:
            os.execv(argv[0], argv)
        finally:
            os._exit(127)
    for sig in (signal.SIGINT, signal.SIGQUIT):
        signal.signal(sig, signal.SIG_IGN)
    try:
        _, status = os.waitpid(pid, 0)
    except ChildProcessError:
        status = 0
    os.close(fd)
    code = os.waitstatus_to_exitcode(status)
    sys.exit(128 - code if code < 0 else code)  # killed by a signal: 128 + n, as a shell reports it


def user_editor(args, own=OWN_EDITORS):
    """Open the editor the user had before a Whisptastic launcher set $VISUAL. Does not return.

    WHISPTASTIC_USER_EDITOR holds the earlier $VISUAL or $EDITOR. Like git, it is run through the shell, so
    "code --wait" works. Without one (or if it points back to Whisptastic): nano, then vi. While it is open, the
    relay's editor lock is held (see take_editor_lock), so the relay never presses Ctrl+G into it.
    """
    editor = os.environ.get('WHISPTASTIC_USER_EDITOR', '').strip()
    if editor and Path(editor.split()[0]).name not in own:
        argv = ['/bin/sh', '-c', editor + ' "$@"', editor, *args]
    else:
        argv = next(([f, '--', *args] for f in ('/usr/bin/nano', '/usr/bin/vi') if os.access(f, os.X_OK)), None)
        if argv is None:
            raise FileNotFoundError('no editor')
    lock = take_editor_lock()
    if lock is None:
        os.execv(argv[0], argv)
    run_holding(lock, argv)


def normal_editor(args):
    if not os.isatty(0):
        # A tool the agent runs (git commit without -m) inherits $VISUAL: fail fast instead of blocking.
        print(t('editor.no_terminal'), file=sys.stderr)
        return 1
    try:
        user_editor(args)
    except OSError:
        print(t('editor.no_fallback'), file=sys.stderr)
    return 1


def deliver_to_draft(text, open_draft):
    try:
        with open_draft() as draft:
            written = fill_draft(draft, lambda _parent: text)
    except (OSError, KeyError, ValueError, TypeError, AttributeError, VoiceError):
        give_back(text)
        print(t('editor.failed'), file=sys.stderr)
        return 1
    if not written:  # the agent ended meanwhile: the text stays for the next dictation key
        give_back(text)
        return 1
    taken()
    return 0


def hand_over(args, open_draft):
    text = take_pending()
    if text is None:
        return normal_editor(args)
    return deliver_to_draft(text, open_draft)
