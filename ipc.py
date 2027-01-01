# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The clients of the dictation daemon (whisptasticd.py): the terminal relay, the editor adapters and the window.

They speak JSON lines over the Unix socket in $XDG_RUNTIME_DIR, which only this user can reach. The first client
starts the daemon; it ends by itself when nobody has used it for a while. A connection is also the proof that its
client lives: the daemon drops what belongs to it when it closes, however the client ended.
"""
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import threading
import time

from backend import (AlreadyOpen, MAX_TEXT, NoMicrophone, SilentRecording, VoiceError, runtime_dir)
from i18n import t

SOCKET_NAME = 'whisptastic.sock'
PROTOCOL = 1
# A text is at most MAX_TEXT bytes, JSON escapes each to two at most; the rest is the envelope.
MAX_LINE = 2 * MAX_TEXT + 4096
START_SECONDS = 5  # a daemon that just started answers within this
ANSWER_SECONDS = 10  # no request may block a terminal or a window for longer
# What a window needs from the desktop of the client that asks for it, not from whoever started the daemon. Never HOME:
# the daemon would run the launcher found there, for a client that may sit in a sandbox the daemon is not in.
WINDOW_ENV = ('WAYLAND_DISPLAY', 'XDG_ACTIVATION_TOKEN')
class Gone(VoiceError):
    """The daemon cannot be reached, or ended the connection."""


class OtherVersion(VoiceError):
    """The daemon that runs speaks another protocol than this client: an update while agent sessions stay open."""


ERRORS = {cls.__name__: cls for cls in (AlreadyOpen, NoMicrophone, SilentRecording, OtherVersion, VoiceError)}


def socket_path():
    return runtime_dir() / SOCKET_NAME


def own_folder():
    return Path(__file__).resolve().parent


def own_home():
    home = os.environ.get('HOME', '')
    return os.path.realpath(home) if home else ''


def active_folder():
    """The program folder a new daemon runs from. An installed one is the release `current` names: this process may
    belong to an earlier one, which an update keeps for a while and then removes."""
    own = own_folder()
    if own.parent.name == 'releases':
        active = (own.parent.parent / 'current').resolve()
        if (active / 'whisptasticd.py').is_file():
            return active
    return own


def stamp(folder):
    """Changes when an update replaces a program file: an idle daemon with old code then makes room."""
    newest = []
    for path in sorted(folder.glob('*.py')):
        try:
            info = os.stat(path)
        except OSError:
            continue
        newest.append(f'{path.name}:{info.st_size}:{info.st_mtime_ns}')
    return '|'.join(newest)


class Link:
    """One connection. send() and receive() may run in different threads; two receivers must not."""

    def __init__(self, sock):
        self.sock = sock
        self.buffer = bytearray()
        self.lock = threading.Lock()
        self.asked = 0  # the number of the last request sent with call()

    def fileno(self):
        return self.sock.fileno()

    def send(self, message):
        try:
            data = json.dumps(message, ensure_ascii=False).encode('utf-8') + b'\n'
            with self.lock:
                self.sock.sendall(data)
        except (OSError, ValueError) as exc:
            raise Gone(t('error.daemon')) from exc

    def pending(self):
        return b'\n' in self.buffer

    def receive(self, timeout=ANSWER_SECONDS):
        """The next message, or None when none arrived in time. Gone once the other side closed."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while (end := self.buffer.find(b'\n')) < 0:
            try:
                left = None if deadline is None else max(0.0, deadline - time.monotonic())
                if not select.select([self.sock], [], [], left)[0]:
                    return None
                block = self.sock.recv(65536)
            except (OSError, ValueError) as exc:
                raise Gone(t('error.daemon')) from exc
            if not block or len(self.buffer) + len(block) > MAX_LINE + 65536:
                raise Gone(t('error.daemon'))
            self.buffer += block
        line = bytes(self.buffer[:end])
        del self.buffer[:end + 1]
        try:
            message = json.loads(line.decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise Gone(t('error.daemon')) from exc
        if not isinstance(message, dict):
            raise Gone(t('error.daemon'))
        return message

    def call(self, message):
        """Send a request and return its answer; an error the daemon reports is raised here as its own type.

        The connection outlives a request that timed out, so requests are numbered: an answer that comes too late is
        dropped, never read as the answer to the next one."""
        self.asked += 1
        self.send({**message, 'seq': self.asked})
        deadline = time.monotonic() + ANSWER_SECONDS
        while True:
            answer = self.receive(max(0.0, deadline - time.monotonic()))
            if answer is None:
                raise Gone(t('error.daemon'))
            if answer.pop('seq', None) == self.asked:
                break
        if 'error' in answer:
            raise ERRORS.get(answer['error'], VoiceError)(str(answer.get('message', '')))
        return answer

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def start_daemon():
    env = {k: os.environ[k] for k in (*WINDOW_ENV, 'HOME', 'XDG_RUNTIME_DIR', 'PATH', 'LANG', 'DBUS_SESSION_BUS_ADDRESS',
                                      'WHISPTASTIC_DAEMON_IDLE', 'WSL_DISTRO_NAME') if k in os.environ}
    env.setdefault('PATH', '/usr/bin:/bin')
    program = active_folder() / 'whisptasticd.py'
    subprocess.Popen([sys.executable, '-EsB', str(program)], env=env, cwd='/', stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def open_socket(path):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | getattr(socket, 'SOCK_CLOEXEC', 0))
    try:
        sock.connect(str(path))
    except OSError:
        sock.close()
        raise
    return sock


def connect(role, start=True, **details):
    """A Link to the daemon, greeted as role. start=False: only if one runs already, else Gone."""
    path = socket_path()
    deadline = time.monotonic() + START_SECONDS
    pause, next_start = 0.1, 0.0
    while True:
        link = None
        try:
            link = Link(open_socket(path))
            answer = link.call({'hello': role, 'protocol': PROTOCOL, 'home': own_home(), **details})
            if not answer.get('restart'):
                return link
        except OSError:
            if not start:
                raise Gone(t('error.daemon')) from None
        except Gone:
            if not start:
                link.close()
                raise
        except VoiceError:
            link.close()
            raise
        if link is not None:
            link.close()
        if time.monotonic() >= deadline:
            raise Gone(t('error.daemon'))
        try:  # an old daemon that makes room closes first; a second start while one runs ends by itself
            if not next_start or (time.monotonic() >= next_start and not os.path.exists(path)):
                start_daemon()
                next_start = time.monotonic() + pause
                pause *= 2  # a daemon that cannot start is tried a few times, not in every round
        except OSError as exc:
            raise Gone(t('error.daemon')) from exc
        time.sleep(0.02)


def status():
    """{'state': 'idle' | 'listening' | 'transcribing', 'host': ..., 'delivering': n}; idle when no daemon runs."""
    try:
        link = connect('status', start=False)
    except VoiceError:
        return {'state': 'idle', 'host': None, 'delivering': 0}
    try:
        return link.call({'call': 'status'})
    finally:
        link.close()


class RemoteAudio:
    """backend.Audio in the daemon, with the same interface. The connection holds the one dictation of the computer;
    closing it closes the recorder."""

    def __init__(self, host=None):
        self.link = connect('audio', host=host)
        self.values = {'segments': 0, 'size': 0, 'size_since_start': 0, 'started': 0.0, 'early_on': False,
                       'quiet_skipped': False}
        try:
            self._call('state')
        except BaseException:
            self.link.close()
            raise

    def _call(self, name, **args):
        if self.link is None:
            raise Gone(t('error.daemon'))
        answer = self.link.call({'call': name, **args})
        self.values.update(answer.get('values', {}))
        return answer.get('value')

    def __getattr__(self, name):
        values = self.__dict__.get('values', {})
        if name in values:
            return values[name]
        raise AttributeError(name)

    def renew(self):
        """Discard the recording and start over, still holding the dictation."""
        self._call('renew')

    def start(self, target):
        self._call('start', target=target)

    def stop(self):
        return self._call('stop')

    def keep(self):
        return self._call('keep')

    def check_capture(self):
        self._call('check_capture')

    def frames(self):
        return self._call('frames')

    def start_early(self, language, options=None, words=None):
        self._call('start_early', language=language, options=options)

    def step_early(self):
        pass  # the daemon steps it itself, also while the window is busy drawing

    def transcribe(self, language, options=None, words=None):
        self._call('transcribe', language=language, options=options)

    def progress(self):
        return self._call('progress')

    def transcript(self):
        return self._call('transcript')

    def close(self):
        if self.link is None:
            return
        link = self.link
        try:
            self._call('close')
        except Gone:
            pass  # the daemon is gone, and its recorder with it
        finally:
            self.link = None
            link.close()


class Mailbox:
    """The finished text of one relay while its agent's editor should take it. The daemon keeps it until the editor
    confirms that the draft holds it, or the relay drops it. Only the relay's main loop may use one."""

    def __init__(self, relay_id):
        self.relay_id = relay_id
        self.link = None

    def _call(self, name, create=False, **args):
        if self.link is None:
            if not create:
                return {'state': 'none'}
            self.link = connect('relay', relay=self.relay_id)
        try:
            return self.link.call({'call': name, **args})
        except Gone:
            self.close()  # a daemon that ended has lost the text with it
            raise

    def put(self, text):
        """Store a new text, not yet offered to any editor. VoiceError while an editor still writes the last one."""
        self._call('put', create=True, text=text.decode('utf-8'))

    def offer(self):
        """The relay is about to press the editor key: an editor that asks in the next moments gets the text."""
        self._call('offer')

    def withhold(self):
        """From now on only the next dictation key offers it, never the user's own editor key."""
        self._call('withhold')

    def look(self):
        """(state, age): 'none', 'held', 'taking' (an editor writes it) or 'taken' (confirmed), age in seconds."""
        answer = self._call('look')
        return answer['state'], answer.get('age', 0.0)

    def drop(self):
        """False if an editor is writing it right now: then it stays."""
        return self._call('drop').get('dropped', True)

    def editor_open(self):
        """The user's own editor, opened with the editor key, is still running."""
        if self.link is None:  # an editor can be open before the relay stored any text
            try:
                self.link = connect('relay', start=False, relay=self.relay_id)
            except Gone:
                return False  # no daemon runs, so no editor told one that it is open
        return bool(self._call('editor_open').get('open'))

    def mark_retry(self):
        self._call('mark_retry', create=True)

    def forget_retries(self):
        self._call('forget_retries')

    def note_user_key(self, handover):
        self._call('note_user_key', create=handover, handover=handover)

    def close(self):
        if self.link is not None:
            self.link.close()
            self.link = None


class Editor:
    """An editor adapter of one relay's agent (WHISPTASTIC_RELAY). Holding the connection holds the claim: if this
    process ends before it confirms, the daemon keeps the text."""

    def __init__(self, relay_id):
        self.relay_id = relay_id
        self.link = connect('editor', start=False, relay=relay_id)

    def call(self, name, **args):
        return self.link.call({'call': name, **args})

    def close(self):
        self.link.close()


class RemoteDictation:
    """bridge.Dictation in the daemon, with the same interface for the relay. One connection per window: the daemon
    runs the window, reads its text and passes the relay's handover states to it."""
    AGAIN = object()  # the window's reply when the user asked for the last dictation again
    KILL_AFTER = 1.2  # s the daemon gives a closed window before it kills it (bridge.Dictation.KILL_AFTER)

    def __init__(self):
        self.link = None
        self.child = None  # set once the window runs
        self.spare = None  # a RemoteSpare whose connection this window takes over
        self.closes = self.hides = self.released = self.closed = False
        self.starting = False
        self.alive = False
        self.failed = False
        self.reply = None
        self.acks = {}
        self.serial = 0
        self.changed = threading.Condition()
        self.reader = None
        self.early = []

    def _listen(self):
        link = self.link
        while True:
            try:
                message = link.receive(timeout=None)
            except Gone:
                with self.changed:
                    self.alive = False
                    if self.reply is None:
                        self.failed = True
                    self.changed.notify_all()
                return
            with self.changed:
                if message.get('event') == 'gone':
                    self.alive = False
                    self.changed.notify_all()
                    link.close()  # nothing more comes: one window, one connection
                    return
                if 'ack' in message:
                    self.acks[message['ack']] = message.get('ok', False)
                elif 'reply' in message:
                    self.closes, self.hides = message.get('closes', False), message.get('hides', False)
                    self.reply = message
                self.changed.notify_all()

    def _request(self, name, wait=True, **args):
        """True if the daemon did it. Never blocks for long: a daemon that does not answer counts as gone."""
        with self.changed:
            if self.link is None:
                return False
            self.serial += 1
            serial = self.serial
            link = self.link
        try:
            link.send({'call': name, 'serial': serial, **args})
        except Gone:
            return False
        if not wait:
            return True
        with self.changed:
            self.changed.wait_for(lambda: serial in self.acks or not self.reader.is_alive(), ANSWER_SECONDS)
            return self.acks.pop(serial, False)

    def start(self, host, relay=True, right_ctrl=None):
        with self.changed:
            if self.closed:
                return
            spare, self.spare = self.spare, None
            self.starting = True
        try:
            self._open(spare, host, relay, right_ctrl)
        finally:
            with self.changed:
                self.starting = False
                self.changed.notify_all()

    def _open(self, spare, host, relay, right_ctrl):
        link = None
        if spare is not None:
            if spare.ended():
                spare.end()  # a connection that ended with it must not carry the window
            else:
                link = spare.hand_over()
        if link is None:
            link = connect('window')
        env = {k: os.environ[k] for k in WINDOW_ENV if k in os.environ}
        with self.changed:
            self.link = link
            self.reader = threading.Thread(target=self._listen, daemon=True)
            self.reader.start()
        if not self._request('open', host=host, relay=relay, right_ctrl=right_ctrl, env=env):
            link.close()
            with self.changed:
                self.failed = True
                if self.closed:
                    return
            raise VoiceError(t('error.daemon'))
        with self.changed:
            self.child, self.alive = True, True
            early, self.early = self.early, []
            closed = self.closed
        if closed:  # close() came while the window was starting: it must not outlive the relay
            self._request('close')
            return
        for state, reason in early:
            self._request('send', state=state, reason=reason)

    def read_text(self, parent):
        """The cleaned text, AGAIN, or None if the dictation was cancelled or the harness (pidfd parent) ended."""
        if self.child is None:
            return None
        while True:
            if select.select([parent], [], [], 0)[0]:
                self.agent_ended()
                return None
            with self.changed:
                self.changed.wait_for(lambda: self.reply is not None or self.failed, 0.25)
                if self.reply is None:
                    if self.failed:
                        return None
                    continue
                reply = self.reply['reply']
                if self.reply.get('invalid'):
                    raise VoiceError(str(reply))
                if self.reply.get('again'):
                    return self.AGAIN
                return None if reply is None else reply.encode('utf-8')

    def send(self, state, reason=None):
        with self.changed:
            if self.child is None:
                if self.closed:
                    return False
                if len(self.early) < 8:
                    self.early.append((str(state), reason and str(reason)))
                return True
            if not self.alive or self.released:
                return False
        return self._request('send', state=str(state), reason=reason and str(reason))

    def release_text(self):
        if self.released:
            return True
        if self.child is None or not self.alive or not self._request('release_text'):
            return False
        self.released = True
        return True

    def agent_ended(self):
        if self.child is None:
            self.close()
        elif not self.released and self._request('agent_ended'):
            with self.changed:
                self.released = True

    def drop_input(self):
        self._request('drop_input', wait=False)

    def expect_exit(self):
        self._request('expect_exit', wait=False)

    def running(self):
        with self.changed:
            return self.alive

    def poll(self):
        with self.changed:
            return self.child is not None and self.alive and not self.released

    def close(self, keep_hidden=False):
        with self.changed:
            if keep_hidden and self.hides:
                return False
            if self.released:
                return True
            self.closed = True
            self.early.clear()
            spare, self.spare = self.spare, None
            self.changed.wait_for(lambda: not self.starting, ANSWER_SECONDS)
        if spare is not None:
            spare.end()
        self._request('close')
        return True

class RemoteSpare:
    """The next window of this relay, built ahead by the daemon (bridge.Spare)."""

    def __init__(self, host):
        self.link = connect('window')
        env = {k: os.environ[k] for k in WINDOW_ENV if k in os.environ}
        try:
            self.link.send({'call': 'prepare', 'host': host, 'serial': 0, 'env': env})
            if not (self.link.receive() or {}).get('ok'):
                raise OSError('no spare window')
        except (OSError, VoiceError):
            self.link.close()
            raise OSError('no spare window') from None
        self.lock = threading.Lock()

    def ended(self):
        """The spare window ended by itself (SPARE_SECONDS, a changed file)."""
        with self.lock:
            if self.link is None:
                return True
            try:
                message = self.link.receive(timeout=0)
            except Gone:
                return True
            return message is not None and message.get('event') == 'spare_gone'

    def hand_over(self):
        with self.lock:
            link, self.link = self.link, None
            return link

    def end(self):
        link = self.hand_over()
        if link is not None:
            link.close()
