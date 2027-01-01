#!/usr/bin/python3 -EsB
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The dictation daemon: the one owner of the computer's dictation.

It holds which dictation runs (idle, listening, transcribing) and who it is for, its recorder and recognition, the
windows the terminal relays ask for, and each finished text until the agent's editor confirms that the draft holds it
(delivering). Clients speak to it through ipc.py, which also starts it; it ends by itself after IDLE_SECONDS without
a connection. Nothing is written to disk: text and audio live in this process and in nameless files.

One thread serves each connection. What a connection holds goes with it, however its client ended.
"""
import fcntl
import os
import select
import signal
import socket
import struct
import sys
import threading
import time

import bridge
import dictionary
import i18n
import ipc
from backend import (AlreadyOpen, Audio, RECOGNITION_LANGUAGES, VoiceError, harden_process, runtime_dir)
from i18n import t

IDLE_SECONDS = 600
MAX_CONNECTIONS = 64
LOCK_NAME = 'whisptasticd.lock'  # not whisptastic-*.*: those are session folders
EARLY_STEP_SECONDS = 0.05  # as often as the window stepped finished pieces itself
GONE_SECONDS = 0.1  # how often a window's end is looked for and a closed one is killed when it hangs


class Box:
    """The finished text of one relay until its editor confirms it (ipc.Mailbox, ipc.Editor)."""

    def __init__(self):
        self.text = None  # None: nothing is held
        self.state = 'none'  # 'held', 'taking' (an editor writes it) or 'taken' (confirmed)
        self.touched = 0.0  # when it was stored, offered or withheld: an editor takes it for TAKE_SECONDS after that
        self.owner = None  # the editor connection that took it
        self.editing = set()  # connections of the user's own editor, open from this agent
        self.retry = None  # None, bridge.USER_KEY, or when the last editor run since a repeated key ended (0: none yet)
        self.relay = None  # the relay's connection

    def look(self):
        return {'state': self.state, 'age': time.monotonic() - self.touched}

    def clear(self):
        self.text, self.state, self.owner = None, 'none', None

    def withhold(self):
        self.touched = time.monotonic() - bridge.TAKE_SECONDS - 1


class Slot:
    """The one dictation of this computer: the audio connection that holds it."""

    def __init__(self, host):
        self.host, self.state, self.since = host, 'listening', time.monotonic()


class Daemon:
    def __init__(self):
        self.lock = threading.RLock()
        self.slot = None
        self.boxes = {}  # relay id -> Box
        self.connections = 0
        self.idle_since = time.monotonic()
        self.stamp = ipc.stamp(ipc.own_folder())
        self.home = ipc.own_home()
        self.stopping = False

    # one dictation at a time

    def claim(self, host):
        with self.lock:
            if self.slot is not None:
                if self.slot.host:
                    raise AlreadyOpen(t('error.already_open_by', agent=self.slot.host))
                raise AlreadyOpen(t('error.already_open'))
            self.slot = Slot(host)
            return self.slot

    def release(self, slot):
        with self.lock:
            if slot is not None and self.slot is slot:
                self.slot = None

    def status(self):
        with self.lock:
            delivering = sum(box.state in ('held', 'taking') for box in self.boxes.values())
            state = self.slot.state if self.slot else 'delivering' if delivering else 'idle'
            return {'state': state, 'host': self.slot and self.slot.host, 'delivering': delivering}

    # connections

    def serve(self, sock):
        link = ipc.Link(sock)
        try:
            hello = link.receive()
            if not hello:
                return
            if hello.get('protocol') != ipc.PROTOCOL:  # connected clients keep this one, so it cannot make room
                outdated = ipc.stamp(ipc.active_folder()) != self.stamp
                with self.lock:
                    restart = outdated and self.connections == 1 and hello.get('home', self.home) == self.home
                    if restart:
                        self.stopping = True
                if restart:
                    answer(link, hello, {'restart': True})
                    return
                answer(link, hello, {'error': 'OtherVersion', 'message': t('error.daemon_version')})
                return
            if 'home' not in hello:
                answer(link, hello, {'error': 'OtherVersion', 'message': t('error.daemon_version')})
                return
            if hello.get('home') != self.home:
                answer(link, hello, {'error': 'VoiceError', 'message': t('error.daemon_home')})
                return
            outdated = ipc.stamp(ipc.active_folder()) != self.stamp  # whatever release the client is from
            with self.lock:
                restart = outdated and self.connections == 1
                if restart:
                    self.stopping = True
            if restart:
                answer(link, hello, {'restart': True})
                return
            role = hello.get('hello')
            if role == 'status':
                answer(link, hello, {'ok': True})
                request = link.receive()
                if request is not None:
                    answer(link, request, self.status())
            elif role == 'audio':
                host = hello.get('host')
                if host is not None and (not isinstance(host, str) or host not in bridge.HOSTS):
                    answer(link, hello, {'error': 'VoiceError', 'message': t('error.daemon')})
                    return
                answer(link, hello, {'ok': True})
                self.serve_audio(link, hello)
            elif role == 'window':
                answer(link, hello, {'ok': True})
                WindowServer(link).run()
            elif role in ('relay', 'editor'):
                relay_id = hello.get('relay')
                if not isinstance(relay_id, str) or not bridge.RELAY_ID.fullmatch(relay_id):
                    answer(link, hello, {'error': 'VoiceError', 'message': t('error.daemon')})
                    return
                self.serve_text(link, hello, relay_id, role)
            else:
                answer(link, hello, {'error': 'VoiceError', 'message': t('error.daemon')})
        except (ipc.Gone, OSError):
            pass  # the client ended
        finally:
            link.close()
            with self.lock:
                self.connections -= 1
                self.idle_since = time.monotonic()

    def serve_audio(self, link, hello):
        audio = slot = None
        failed = None  # a fault of step_early(), raised with the next request
        try:
            try:
                slot = self.claim(hello.get('host'))
                audio = Audio(runtime_dir())
            except (VoiceError, OSError) as exc:
                request = link.receive()
                if request is not None:
                    answer(link, request, problem(exc))
                return
            due = 0.0  # by the clock: the window asks as often as a piece is stepped, so no pause may ever come
            while True:
                if audio.early_on and failed is None and time.monotonic() >= due:
                    try:
                        audio.step_early()
                    except Exception as exc:  # noqa: BLE001 - the window keeps the recording and says why
                        failed = exc
                    due = time.monotonic() + EARLY_STEP_SECONDS
                stepping = audio.early_on and failed is None
                request = link.receive(timeout=max(0.0, due - time.monotonic()) if stepping else None)
                if request is None:
                    continue
                name = request.get('call')
                if name == 'renew':
                    try:
                        audio.close()
                        audio, failed = Audio(runtime_dir()), None
                    except (VoiceError, OSError) as exc:
                        answer(link, request, problem(exc))
                        continue
                    slot.state = 'listening'
                    answer(link, request, {'values': values(audio)})
                    continue
                try:
                    if failed is not None and name not in ('keep', 'close', 'state'):
                        exc, failed = failed, None
                        raise exc
                    value = self.audio_call(audio, slot, name, request)
                except Exception as exc:  # noqa: BLE001 - every fault goes back to the window, which recovers
                    answer(link, request, {**problem(exc), 'values': values(audio)})
                    continue
                answer(link, request, {'value': value, 'values': values(audio)})
                if name == 'close':
                    return
        finally:
            try:
                if audio is not None:
                    audio.close()
            except (VoiceError, OSError):
                pass
            finally:  # whatever close() does: a slot left claimed would refuse every later dictation
                self.release(slot)

    @staticmethod
    def audio_call(audio, slot, name, request):
        if name == 'state':
            return None
        if name == 'start':
            target = request.get('target')
            if not isinstance(target, str):
                raise VoiceError(t('error.daemon'))
            audio.start(target)
        elif name in ('start_early', 'transcribe'):
            language = request.get('language')
            options = request.get('options')
            if not isinstance(language, str) or language not in RECOGNITION_LANGUAGES:
                raise VoiceError(t('error.daemon'))
            if options is not None and not isinstance(options, dict):
                raise VoiceError(t('error.daemon'))
            if name == 'start_early':
                audio.start_early(language, options, words())
            else:
                audio.transcribe(language, options, words())
                slot.state = 'transcribing'
        elif name in ('stop', 'keep', 'check_capture', 'frames', 'progress', 'transcript', 'close'):
            result = getattr(audio, name)()
            if name == 'keep':
                slot.state = 'listening'
            return result
        else:
            raise VoiceError(t('error.daemon'))
        return None

    def serve_text(self, link, hello, relay_id, role):
        with self.lock:
            if role == 'relay':
                existing = self.boxes.get(relay_id)
                if existing is not None and existing.relay is not None:
                    answer(link, hello, {'error': 'AlreadyOpen', 'message': t('error.daemon')})
                    return
                box = existing or self.boxes.setdefault(relay_id, Box())
                box.relay = link
            else:
                box = self.boxes.setdefault(relay_id, Box())
        try:
            answer(link, hello, {'ok': True})
            while True:
                request = link.receive(timeout=None)
                with self.lock:
                    try:
                        reply = (self.relay_call(box, request) if role == 'relay'
                                  else self.editor_call(box, link, request))
                    except VoiceError as exc:
                        reply = problem(exc)
                answer(link, request, reply)
        finally:
            with self.lock:
                box.editing.discard(link)
                if box.owner is link:  # the editor ended without a word: the text is kept, but not offered again
                    box.state, box.owner = 'held', None
                    box.withhold()
                if box.relay is link:  # the relay is gone, and nobody can have its text handed over any more
                    box.relay = None
                    box.clear()
                if box.relay is None and not box.editing and box.owner is None:
                    if self.boxes.get(relay_id) is box:
                        del self.boxes[relay_id]

    @staticmethod
    def relay_call(box, request):
        name = request.get('call')
        if name == 'put':
            if box.state == 'taking':
                raise VoiceError(t('relay.failed'))
            text = request.get('text')
            if not isinstance(text, str):
                raise VoiceError(t('error.daemon'))
            try:
                text.encode('utf-8')
            except UnicodeEncodeError as exc:
                raise VoiceError(t('error.daemon')) from exc
            box.text, box.state, box.touched = text, 'held', time.monotonic()
        elif name in ('offer', 'withhold'):
            if box.state != 'held':
                raise VoiceError(t('relay.failed'))
            if name == 'offer':
                box.touched = time.monotonic()
            else:
                box.withhold()
        elif name == 'look':
            return box.look()
        elif name == 'drop':
            if box.state == 'taking':
                return {'dropped': False}
            box.clear()
            return {'dropped': True}
        elif name == 'editor_open':
            return {'open': bool(box.editing)}
        elif name == 'mark_retry':
            if box.retry != bridge.USER_KEY:
                box.retry = 0.0
        elif name == 'forget_retries':
            if box.retry != bridge.USER_KEY:
                box.retry = None
        elif name == 'note_user_key':
            if box.retry is not None or request.get('handover'):
                box.retry = bridge.USER_KEY
        else:
            raise VoiceError(t('error.daemon'))
        return {}

    @staticmethod
    def editor_call(box, link, request):
        name = request.get('call')
        if name == 'take':
            # abs(): the age is from a monotonic clock, and a text only withheld a moment ago is still too old
            if box.state != 'held' or abs(time.monotonic() - box.touched) > bridge.TAKE_SECONDS:
                return {'text': None}  # not requested just now: the user pressed the editor key
            box.state, box.owner = 'taking', link
            return {'text': box.text}
        if name == 'taken':
            if box.owner is link:
                box.state, box.owner, box.text = 'taken', None, None
        elif name == 'give_back':
            if box.owner is link:
                box.state, box.owner = 'held', None
                box.withhold()
        elif name == 'leftover_key':
            ended = box.retry
            return {'leftover': ended is not None and ended != bridge.USER_KEY and ended > 0
                    and time.monotonic() - ended <= bridge.LEFTOVER_SECONDS}
        elif name == 'editor_done':
            if box.retry is not None and (request.get('users_own') or box.retry != bridge.USER_KEY):
                box.retry = time.monotonic()
        elif name == 'editing':
            box.editing.add(link)
        else:
            raise VoiceError(t('error.daemon'))
        return {}

    # the server

    def run(self):
        path = ipc.socket_path()
        lock = os.open(path.with_name(LOCK_NAME), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0  # another daemon serves this user
        try:
            os.unlink(path)  # left by one that was killed; only the lock holder does this
        except FileNotFoundError:
            pass
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))  # umask 077, in a folder only this user can enter
        server.listen(16)
        idle_limit = float(os.environ.get('WHISPTASTIC_DAEMON_IDLE') or IDLE_SECONDS)
        try:
            while not self.stopping:
                if not path.exists():
                    break  # the runtime folder went (logout): nobody can reach this daemon any more
                ready = select.select([server], [], [], 0.2)[0]
                if ready:
                    try:
                        sock, _ = server.accept()
                    except OSError:
                        time.sleep(0.05)
                        continue
                    try:
                        allowed = same_user(sock)
                    except OSError:
                        sock.close()
                        continue
                    if not allowed:
                        sock.close()
                        continue
                    with self.lock:
                        if self.connections >= MAX_CONNECTIONS:
                            sock.close()
                            continue
                        self.connections += 1
                    try:
                        threading.Thread(target=self.serve, args=(sock,), daemon=True).start()
                    except (RuntimeError, OSError):
                        with self.lock:
                            self.connections -= 1
                        sock.close()
                        time.sleep(0.05)
                elif not self.connections and time.monotonic() - self.idle_since >= idle_limit:
                    break
        finally:
            server.close()
            try:
                os.unlink(path)
            except OSError:
                pass
            os.close(lock)
        return 0


class WindowServer:
    """The windows of one relay dictation (bridge.Dictation) and the one built ahead (bridge.Spare), for one
    connection. The relay's side is ipc.RemoteDictation."""

    def __init__(self, link):
        self.link = link
        self.window = self.spare = None
        self.reader = None
        self.stop_r, self.stop_w = os.pipe()  # readable once the relay is gone
        self.told_gone = False

    def run(self):
        try:
            while True:
                request = self.link.receive(timeout=GONE_SECONDS)
                if request is not None:
                    self.handle(request)
                self.tend()
        finally:
            self.close()

    def handle(self, request):
        name, serial = request.get('call'), request.get('serial')
        ok = True
        window = self.window
        if name == 'prepare' and self.spare is None and window is None:
            host = request.get('host')
            if not isinstance(host, str) or host not in bridge.HOSTS:
                ok = False
            else:
                env = client_env(request)
                try:
                    self.spare = bridge.Spare(host, env=env)
                except OSError:
                    ok = False
        elif name == 'open' and window is None:
            host = request.get('host')
            right_ctrl = request.get('right_ctrl')
            if not isinstance(host, str) or host not in bridge.HOSTS or right_ctrl not in (None, 'tap', 'hold'):
                ok = False
            else:
                window = self.window = bridge.Dictation()
                window.env = client_env(request)
                window.spare, self.spare = self.spare, None
                try:
                    window.start(host, relay=bool(request.get('relay')), right_ctrl=right_ctrl)
                except OSError:
                    ok = False
                if window.child is None:
                    ok = False
                else:
                    try:
                        self.reader = threading.Thread(target=self.read, daemon=True)
                        self.reader.start()
                    except (RuntimeError, OSError):
                        self.reader = None
                        window.close()
                        ok = False
        elif window is None:
            ok = False
        elif name == 'send':
            ok = window.send(request.get('state'), request.get('reason'))
        elif name == 'release_text':
            ok = window.release_text()
        elif name == 'agent_ended':
            window.agent_ended()
            ok = window.released
        elif name == 'drop_input':
            window.drop_input()
        elif name == 'expect_exit':
            window.expect_exit()
        elif name == 'close':
            window.close()
        if serial is not None:
            self.link.send({'ack': serial, 'ok': ok})

    def read(self):
        """The window's reply, read while the connection goes on."""
        window = self.window
        message = {'reply': None}
        try:
            text = window.read_text(self.stop_r)
            if text is bridge.Dictation.AGAIN:
                message['again'] = True
            elif text is not None:
                message['reply'] = text.decode('utf-8')
        except Exception as exc:  # noqa: BLE001 - any failure must end the dictation, or the key stays dead
            message = {'reply': str(exc), 'invalid': True}
        message.update(closes=window.closes, hides=window.hides)
        try:
            self.link.send(message)
        except ipc.Gone:
            pass  # read_text() has already released the window

    def tend(self):
        if self.spare is not None and self.spare.child.poll() is not None:
            self.spare.end()
            self.spare = None
            self.link.send({'event': 'spare_gone'})  # not 'gone': the window may open on this connection
        window = self.window
        if window is None or window.child is None or self.told_gone:
            return
        # poll() also kills a closed window that hangs, which read() still waits for
        running = window.child.poll() is None if window.released else window.poll()
        if not running and not self.reader.is_alive():
            self.told_gone = True
            self.link.send({'event': 'gone'})

    def close(self):
        """The relay is gone, or done with this connection."""
        try:
            os.write(self.stop_w, b'.')  # ends read_text() as an ended agent: the window keeps its text
        except OSError:
            pass
        if self.reader is not None:
            self.reader.join()
        if self.spare is not None:
            self.spare.end()
        window = self.window
        if window is not None and window.child is not None:
            window.drop_input()
            threading.Thread(target=window.child.wait, daemon=True).start()  # no zombie
        for fd in (self.stop_r, self.stop_w):
            os.close(fd)


def answer(link, request, message):
    """With the request's number: ipc.Link.call drops an answer to a request it no longer waits for."""
    link.send({**message, 'seq': request.get('seq')})


def client_env(request):
    env = request.get('env')
    if not isinstance(env, dict):
        return {}
    wanted = {k: v for k, v in env.items() if k in ipc.WINDOW_ENV and isinstance(v, str)}
    if '/' in wanted.get('WAYLAND_DISPLAY', ''):  # a socket of the desktop by name, never one a client put somewhere
        del wanted['WAYLAND_DISPLAY']
    own = {k: os.environ[k] for k in ('XDG_RUNTIME_DIR', 'WAYLAND_DISPLAY') if k in os.environ}
    return {**own, **wanted}


def words():
    """The dictionary for a take, as the window reads it: the user's file plus the spoken symbols unless off."""
    spoken = i18n.read_settings(i18n.SETTINGS).get('spoken_symbols')
    return dictionary.load(symbols=spoken if isinstance(spoken, bool) else True)


def values(audio):
    """What the window shows of a recording without asking for it."""
    try:
        since_start = audio.size_since_start
    except (ValueError, AttributeError):
        since_start = 0  # the recording file is closed once its text is read
    return {'segments': audio.segments, 'size': audio.size, 'size_since_start': since_start,
            'started': getattr(audio, 'started', 0.0), 'early_on': audio.early_on,
            'quiet_skipped': getattr(audio, 'quiet_skipped', False) is True}


def problem(exc):
    if isinstance(exc, VoiceError):
        return {'error': type(exc).__name__, 'message': str(exc)}
    return {'error': 'VoiceError', 'message': t('error.daemon')}


def same_user(sock):
    """The socket sits in a folder only this user can enter; Linux also says who connected."""
    if not hasattr(socket, 'SO_PEERCRED'):
        return True
    credentials = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
    return struct.unpack('3i', credentials)[1] == os.getuid()


def main():
    harden_process()
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        return Daemon().run()
    except (VoiceError, OSError) as exc:
        print(f'whisptasticd: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
