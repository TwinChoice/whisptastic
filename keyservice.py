#!/usr/bin/python3 -IB
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The Right Ctrl service: tells the relay about Right Ctrl in terminals that never report it (GNOME Terminal, xterm).

Only the kernel sees a lone Right Ctrl there, and its keyboards are closed to normal programs for a good reason: who may
read them reads every password. So one small system service reads them (installed with right-ctrl-service, see
whisptastic-keys.service) and this is all that ever leaves it, one byte each:

- PRESS: Right Ctrl went down while no other key was down
- OTHER: another key was pressed while it is held (which one is not said), once per press of Right Ctrl
- RELEASE: it was let go

Nothing is said about any other key, not even that it was pressed. The keyboards are open only while a relay is
connected (and CLOSE_AFTER seconds longer), and a relay connects only while its terminal has the focus (staying
connected until a Right Ctrl pressed there is let go). Only the user of the active session at the screen is served;
asked again at every event and rescan, so a user switch cuts the others off.

The service runs from a copy that only root can change, never from the home folder, and imports nothing but the standard
library. The relay imports this file for Client: both sides of the socket live here.

Usage: keyservice.py --serve | --check
"""
import ctypes
import fcntl
import functools
import os
from pathlib import Path
import select
import socket
import struct
import sys
import time

SOCKET = '/run/whisptastic-keys/socket'
HELLO = b'1'  # first byte from the service: version of what follows
PRESS, OTHER, RELEASE = b'P', b'K', b'R'
RETRY_AFTER, RETRY_MAX = 2.0, 60.0  # s before a relay asks again, doubled up to the maximum while no service answers
BUSY_RETRY = 0.05  # s before a relay retries after a full accept queue (BlockingIOError), without backing off
CLOSE_AFTER = 2.0  # s the keyboards stay open after the last relay left: switching windows would open and close them
RESCAN = 2.0  # s between looks for a newly connected keyboard, only while a relay is connected
LISTEN_BACKLOG = 128
MAX_ACCEPT = 64  # max connections drained per step() so a flood cannot starve keyboard reads
MAX_CLIENTS = 32

DEVICES = Path('/dev/input')
DESCRIPTIONS = Path('/sys/class/input')
EVENT = struct.Struct('llHHi')  # struct input_event: time (two longs), type, code, value
EV_SYN, EV_KEY = 0, 1
SYN_DROPPED = 3
KEY_RIGHTCTRL = 97
KEY_BYTES = 96  # KEY_MAX 0x2ff as a bitmap
EVIOCGKEY = 2 << 30 | KEY_BYTES << 16 | ord('E') << 8 | 0x18  # which keys are down now


class RightCtrl:
    """Keys of its keyboards in, PRESS, OTHER and RELEASE of a Right Ctrl pressed alone out."""

    def __init__(self):
        self.down = set()  # (keyboard, code)
        self.solo = False  # PRESS was said, RELEASE is still to come
        self.other = False  # OTHER was said for this press

    def held(self):
        return any(code == KEY_RIGHTCTRL for _, code in self.down)

    def key(self, keyboard, code, value):
        """One key event (value 1 press, 0 release, 2 repeat). Returns what the relays are told."""
        if value == 2:
            return b''
        held = self.held()
        (self.down.add if value else self.down.discard)((keyboard, code))
        if code != KEY_RIGHTCTRL:
            return self.combination() if value else b''
        if value and not held:
            self.solo = len(self.down) == 1
            self.other = False
            return PRESS if self.solo else b''
        return self.let_go()

    def combination(self):
        if not self.solo or self.other:
            return b''
        self.other = True
        return OTHER

    def let_go(self):
        if not self.solo or self.held():
            return b''
        self.solo = False
        return RELEASE

    def sync(self, keyboard, codes=()):
        """The keys really down on a keyboard, after events were lost, it was unplugged or it was opened with keys down.
        Nobody knows what happened in between, so a Right Ctrl press under way counts as a combination."""
        self.down = {key for key in self.down if key[0] != keyboard} | {(keyboard, code) for code in codes}
        return self.combination() + self.let_go()


def is_keyboard(name, descriptions=None):
    """The input device has a Right Ctrl key. Read from its description, so no mouse or button is ever opened."""
    try:
        words = ((descriptions or DESCRIPTIONS) / name / 'device/capabilities/key').read_text(encoding='ascii').split()
        return bool(int(words[-1 - KEY_RIGHTCTRL // 64], 16) >> KEY_RIGHTCTRL % 64 & 1)  # 64-bit words, highest first
    except (OSError, ValueError, IndexError):
        return False


def is_virtual(name, descriptions=None):
    """The input device was made by a program through /dev/uinput. Bluetooth keyboards that come through uhid are
    somewhere else (/sys/devices/virtual/misc/uhid)."""
    return '/devices/virtual/input/' in os.path.realpath((descriptions or DESCRIPTIONS) / name)


def keys_down(fd):
    bits = fcntl.ioctl(fd, EVIOCGKEY, bytes(KEY_BYTES))
    return [code for code in range(KEY_BYTES * 8) if bits[code // 8] >> code % 8 & 1]


def active_uid():
    """The user of the active session at the screen (logind), None without one."""
    uid = ctypes.c_uint32()
    if _login().sd_seat_get_active(b'seat0', None, ctypes.byref(uid)) < 0:
        return None
    return uid.value


@functools.lru_cache(maxsize=None)
def _login():
    return ctypes.CDLL('libsystemd.so.0')


class Service:
    def __init__(self, path=SOCKET):
        self.path = path
        self.keys = RightCtrl()  # of all real keyboards together
        # Each virtual keyboard by itself: a program that taps Right Ctrl on one of its own would otherwise learn from
        # a missing PRESS when a key is down on the real ones. Key remappers type everything on one, so they still work.
        self.virtual = {}  # name -> RightCtrl
        self.keyboards = {}  # name -> fd
        self.clients = {}  # socket -> uid
        self.rescan_at = 0.0
        self.close_at = None  # when the keyboards close, None while a relay is connected or they are closed

    def listen(self):
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_NONBLOCK)
        self.listener.bind(self.path)
        os.chmod(self.path, 0o666)  # anyone may knock, accept() decides
        self.listener.listen(LISTEN_BACKLOG)

    def serve(self):
        self.listen()
        while True:
            self.step()

    def step(self):
        """Wait for one round of events and handle it."""
        due = self.rescan_at if self.clients else self.close_at
        timeout = None if due is None else max(0.0, due - time.monotonic())
        ready = select.select([self.listener, *self.clients, *self.keyboards.values()], [], [], timeout)[0]
        for name, fd in list(self.keyboards.items()):
            if fd in ready:
                self.read(name, fd)
        for client in [c for c in ready if c in self.clients]:
            self.drop(client)  # a relay never writes: it closed the connection
        if self.listener in ready:
            self.accept()
        now = time.monotonic()
        if self.clients and now >= self.rescan_at:
            self.scan()
        elif self.close_at is not None and now >= self.close_at:
            for name in list(self.keyboards):
                self.close(name)
            self.close_at = None

    def drop_inactive(self, active):
        for client, uid in list(self.clients.items()):
            if uid != active:
                self.drop(client)

    def accept(self):
        active = active_uid()
        accepted = []
        for _ in range(MAX_ACCEPT):
            try:
                client, _ = self.listener.accept()
            except OSError:
                break
            client.setblocking(False)
            try:
                uid = struct.unpack('3i', client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
            except OSError:
                client.close()
                continue
            if uid != active:
                client.close()
                continue
            # A user who is no longer at the screen must neither stay connected nor keep the active one out.
            self.drop_inactive(active)
            if len(self.clients) >= MAX_CLIENTS:
                client.close()
                continue
            self.clients[client] = uid
            self.close_at = None
            accepted.append(client)
        if accepted:
            self.scan(active)  # before HELLO: from then on a press is seen
            for client in accepted:
                if client in self.clients:
                    self.send(client, HELLO)

    def send(self, client, data):
        try:
            client.send(data)
        except OSError:
            self.drop(client)  # gone, or it stopped reading long ago

    def drop(self, client):
        self.clients.pop(client, None)
        client.close()
        if not self.clients:
            self.close_at = time.monotonic() + CLOSE_AFTER

    def tell(self, data):
        if not data or not self.clients:
            return
        active = active_uid()
        for client, uid in list(self.clients.items()):
            if uid == active:
                self.send(client, data)
            else:
                self.drop(client)

    def scan(self, active=None):
        """Drop clients of an inactive user and open keyboards that are new."""
        self.rescan_at = time.monotonic() + RESCAN
        if self.clients:
            self.drop_inactive(active_uid() if active is None else active)
        if not self.clients:
            return
        try:
            names = [name for name in os.listdir(DEVICES) if name.startswith('event')]
        except OSError:
            return
        for name in names:
            if name in self.keyboards or not is_keyboard(name):
                continue
            try:
                fd = os.open(DEVICES / name, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            except OSError:
                continue  # just plugged in, udev has not set its group yet: the next scan
            self.keyboards[name] = fd
            if is_virtual(name):
                self.virtual[name] = RightCtrl()
            self.resync(name, fd)

    def keys_of(self, name):
        return self.virtual.get(name, self.keys)

    def resync(self, name, fd):
        try:
            down = keys_down(fd)
        except OSError:
            self.close(name)
            return
        keys = self.keys_of(name)
        if down or any(keyboard == name for keyboard, _ in keys.down):
            self.tell(keys.sync(name, down))

    def read(self, name, fd):
        try:
            data = os.read(fd, EVENT.size * 64)
        except BlockingIOError:
            return
        except OSError:
            data = b''
        if not data:
            self.close(name)  # unplugged
            return
        for _, _, kind, code, value in EVENT.iter_unpack(data[:len(data) - len(data) % EVENT.size]):
            if kind == EV_KEY:
                self.tell(self.keys_of(name).key(name, code, value))
            elif kind == EV_SYN and code == SYN_DROPPED:
                self.resync(name, fd)  # the kernel's buffer ran over, the rest of this read is older than the answer
                return

    def close(self, name):
        os.close(self.keyboards.pop(name))
        keys = self.keys_of(name)
        self.virtual.pop(name, None)
        self.tell(keys.sync(name))


def remote():
    """The user types on another computer's keyboard."""
    return 'SSH_CONNECTION' in os.environ


def available():
    return not remote() and os.path.exists(SOCKET)


class Client:
    """The relay's side. Never blocks."""

    def __init__(self):
        self.sock = None
        self.greeted = False
        self.retry_at = 0.0
        self.wait = RETRY_AFTER

    def connect(self):
        if self.sock is not None or time.monotonic() < self.retry_at:
            return
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_NONBLOCK)
        try:
            sock.connect(SOCKET)
        except BlockingIOError:
            sock.close()
            self.retry_at = time.monotonic() + BUSY_RETRY
            return
        except OSError:
            sock.close()
            self.refused()
            return
        self.sock, self.greeted = sock, False

    def refused(self):
        self.retry_at = time.monotonic() + self.wait
        self.wait = min(2 * self.wait, RETRY_MAX)

    def read(self):
        """PRESS, OTHER and RELEASE bytes that arrived, None when the service refused or went away."""
        try:
            data = self.sock.recv(256)
        except BlockingIOError:
            return b''
        except OSError:
            data = b''
        if data[:1] == HELLO and not self.greeted:
            self.greeted, self.wait = True, RETRY_AFTER
            return data[1:]
        if data and self.greeted:
            return data
        self.sock.close()
        self.sock = None
        self.wait = RETRY_AFTER  # it runs and may only wait for this user to come back to the screen: no backing off
        self.refused()
        return None

    def close(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None
        self.retry_at, self.wait = 0.0, RETRY_AFTER


def answers(seconds=2.0):
    """The service accepts this user now."""
    client = Client()
    deadline = time.monotonic() + seconds
    try:
        while True:
            client.connect()
            if client.sock is not None:
                left = max(0.0, deadline - time.monotonic())
                return bool(select.select([client.sock], [], [], left)[0]) and client.read() is not None
            left = deadline - time.monotonic()
            if left <= 0 or client.wait > RETRY_AFTER:
                return False
            time.sleep(min(BUSY_RETRY, left))
    finally:
        client.close()


def main(argv):
    if argv[1:] == ['--serve']:
        Service().serve()
    if argv[1:] == ['--check']:
        return 0 if answers() else 1
    print('Usage: keyservice.py --serve | --check', file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))
