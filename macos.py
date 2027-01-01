# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The macOS side of backend.py. Imported only on a Mac (and by its tests).

patch_os() supplies the os calls Python lacks there; it must run before anything computes with them. replace() then
puts the Mac versions of backend's Linux-only functions into its namespace, so every caller gets them unchanged.
"""
import base64
import ctypes
import errno
import json
import math
import os
from pathlib import Path
import re
import resource
import select
import stat
import subprocess
import tempfile
import termios

from i18n import t

HERE = Path(__file__).resolve().parent
FILES = HERE / 'mac'
RECORDER = FILES / 'recorder'  # compiled by install-macos.sh
PT_DENY_ATTACH = 31
CS_DARWIN_USER_TEMP_DIR = 65537  # <unistd.h>: the per-user 0700 folder under /var/folders
TIOCSCTTY = 0x20007461  # <sys/ttycom.h>
PERMISSION_MARK = b'microphone-denied'  # what recorder.swift writes when macOS refuses the microphone


def user_temp_dir():
    """Not $TMPDIR: the launchers point that at an agent's draft folder."""
    buffer = ctypes.create_string_buffer(1024)
    if not ctypes.CDLL(None).confstr(CS_DARWIN_USER_TEMP_DIR, buffer, len(buffer)):
        return tempfile.gettempdir()
    return os.fsdecode(buffer.value)


def ensure_runtime_dir(base=None):
    """Set XDG_RUNTIME_DIR, which macOS does not have, to a private folder of this user. Returns its path."""
    value = os.environ.get('XDG_RUNTIME_DIR')
    if value:
        return value
    path = os.path.realpath(os.path.join(base or user_temp_dir(), 'whisptastic-run'))
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    os.environ['XDG_RUNTIME_DIR'] = path
    return path


def pipe2(flags):
    ends = os.pipe()
    for end in ends:
        os.set_inheritable(end, False)
        if flags & os.O_NONBLOCK:
            os.set_blocking(end, False)
    return ends


def pidfd_open(pid, flags=0):
    """A descriptor that select() reports readable once pid has ended: a kqueue watching it."""
    queue = select.kqueue()
    try:
        try:
            queue.control([select.kevent(pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD,
                                         fflags=select.KQ_NOTE_EXIT)], 0)
        except OSError as exc:
            if exc.errno == errno.ESRCH:
                raise ProcessLookupError(errno.ESRCH, 'No such process') from None
            raise
        return os.dup(queue.fileno())
    finally:
        queue.close()


def nameless_fd(folder):
    """A file descriptor without a name. macOS has no O_TMPFILE, so the name exists for a moment."""
    fd, name = tempfile.mkstemp(dir=folder)
    os.unlink(name)
    return fd


def memfd_create(_name, _flags=0):
    return nameless_fd(os.environ['XDG_RUNTIME_DIR'])


def patch_os():
    ensure_runtime_dir()
    for name, value in (('O_PATH', os.O_RDONLY), ('pipe2', pipe2), ('pidfd_open', pidfd_open), ('memfd_create', memfd_create),
                        ('sched_getaffinity', lambda _pid: set(range(os.cpu_count() or 1)))):
        if not hasattr(os, name):
            setattr(os, name, value)
    if not hasattr(termios, 'TIOCSCTTY'):
        termios.TIOCSCTTY = TIOCSCTTY


def sysctl(name):
    try:
        return subprocess.check_output(['/usr/sbin/sysctl', '-n', name], env={}, cwd='/', stderr=subprocess.DEVNULL,
                                       text=True, timeout=2).strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def usable_cores(affinity=None, sys_cpu=None, cpuinfo=None):
    value = sysctl('hw.physicalcpu')
    count = len(affinity) if affinity is not None else os.cpu_count() or 1
    return min(count, int(value)) if value.isdigit() and int(value) > 0 else count


def sandbox(profile, program, args, params):
    defines = [item for name, value in params for item in ('-D', f'{name}={value}')]
    return ['/usr/bin/sandbox-exec', *defines, '-f', str(FILES / profile), str(program), *args]


def mic_name(uid, node_name):
    """A CoreAudio device id as a microphone name: ids may hold spaces, which the settings' names must not."""
    if node_name.fullmatch(uid) and not uid.startswith('b64.'):
        return uid
    return 'b64.' + base64.urlsafe_b64encode(uid.encode()).decode().rstrip('=')


def mic_uid(name):
    if not name.startswith('b64.'):
        return name
    data = name[4:]
    return base64.urlsafe_b64decode(data + '=' * (-len(data) % 4)).decode('utf-8', 'replace')


KINDS = {'bltn': 'internal', 'usb': 'usb', 'blue': 'bluetooth', 'blea': 'bluetooth'}  # CoreAudio transport types


def parse_devices(raw, backend):
    """An AudioInventory from the JSON of `recorder list`. Pure function (tested)."""
    microphones, default = [], None
    for device in raw:
        uid, label = device.get('uid'), device.get('name')
        if not isinstance(uid, str) or not uid or len(uid) > 140 or not isinstance(label, str):
            continue
        name = mic_name(uid, backend.NODE_NAME)
        kind = KINDS.get(device.get('transport'), 'other')
        priority = 2 if kind == 'internal' else 1
        microphones.append(backend.Microphone(name, backend.display_text(label) or backend.display_text(uid) or name,
                                              kind, priority))
        if device.get('default') is True:
            default = name
    return backend.AudioInventory(microphones, default)


def replace(backend):
    """Put the Mac functions into backend's namespace."""
    ns = vars(backend)

    def runtime_dir():
        path = Path(os.environ.get('XDG_RUNTIME_DIR', '/')).resolve()
        try:
            info = path.stat()
        except OSError:
            raise backend.VoiceError(t('error.runtime_check')) from None
        # macOS has no tmpfs to insist on: the folder is private to the user, and on disk
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise backend.VoiceError(t('error.runtime_check'))
        return path

    def anonymous_file(path):
        return os.fdopen(nameless_fd(path), 'w+b', buffering=0)

    def reopen(fd):
        """A read-only view with its own offset: there is no /proc to reopen a nameless file, so a copy."""
        size = os.fstat(fd).st_size
        folder = os.environ['XDG_RUNTIME_DIR']
        out, name = tempfile.mkstemp(dir=folder)
        view_fd = None
        try:
            # both descriptors first, then no name: a killed window leaves no copy of the recording behind
            try:
                view_fd = os.open(name, os.O_RDONLY | os.O_CLOEXEC)
            finally:
                os.unlink(name)
            at = 0
            while at < size:
                part = os.pread(fd, min(1 << 20, size - at), at)
                if not part:
                    break
                at += len(part)
                view = memoryview(part)
                while view:
                    view = view[os.write(out, view):]
            return view_fd
        except BaseException:
            if view_fd is not None:
                os.close(view_fd)
            raise
        finally:
            os.close(out)

    def disable_core_dumps():
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        # no debugger of the same user may attach and read the recording or the text
        if ctypes.CDLL(None, use_errno=True).ptrace(PT_DENY_ATTACH, 0, None, 0) != 0:
            raise OSError(ctypes.get_errno(), 'ptrace(PT_DENY_ATTACH) failed')

    def limited(args, max_file_bytes):
        # no prlimit: bash counts the file size limit in 1024-byte blocks
        return ['/bin/bash', '-c', 'ulimit -c 0; ulimit -f "$1"; shift; exec "$@"', 'limit',
                str(math.ceil(max_file_bytes / 1024)), *args]

    def recorder_command(_path, target):
        return sandbox('recorder.sb', RECORDER, ['record', mic_uid(target), str(backend.HOLD_SECONDS + 2)],
                       (('HOME', Path.home().resolve()), ('RECORDER', RECORDER)))

    def recorder_error(diagnostic):
        return 'error.mic_permission' if PERMISSION_MARK in diagnostic else None

    def audio_inventory():
        try:
            raw = subprocess.check_output([str(RECORDER), 'list'], env={}, cwd='/', stderr=subprocess.DEVNULL, timeout=5)
            return parse_devices(json.loads(raw), backend)
        except (OSError, ValueError, AttributeError, TypeError, subprocess.SubprocessError):
            return backend.AudioInventory(answered=False)

    def engine(program, model, args):
        folder = backend.WHISPER.resolve()
        program = folder / 'build/bin' / program
        return sandbox('engine.sb', program, args, (('PROGRAM', program), ('ENGINE', folder), ('MODEL', model)))

    def parakeet_command(threads=4, model=None, gpu=None, warm_up=False):
        model = Path(model).resolve()
        return engine('parakeet-cli', model, ['-m', str(model), '-f', '-', '-ng', '-t', backend.threads_for(threads)])

    def whisper_command(language, threads=4, model=None, gpu=None, prompt=None):
        model = Path(model).resolve()
        # -nt prints the bare segments to stdout, so no result file is needed
        options = ['-m', str(model), '-f', '-', '-l', language, '-ng', '-t', backend.threads_for(threads),
                   '-np', '-nt', '-sns', '-pp']
        if prompt:  # an option file, so the user's words are on no command line
            options = [backend.NamelessFile('\n'.join([*options, '--prompt', prompt]).encode(), prefix='@/dev/fd/')]
        return engine('whisper-cli', model, options)

    def detect_hardware(*_args, **_kwargs):
        logical = os.cpu_count() or 1
        cores = usable_cores()
        cpu = backend.display_text(sysctl('machdep.cpu.brand_string'), 80) or t('hw.cpu_unknown')
        return backend.Hardware(cpu, cores, logical, logical, [], None, False, backend.max_threads())

    for function in (runtime_dir, anonymous_file, reopen, disable_core_dumps, limited, recorder_command, recorder_error,
                     audio_inventory, parakeet_command, whisper_command, detect_hardware):
        ns[function.__name__] = function
    ns['usable_cores'] = usable_cores
    ns['DEFAULT_ENGINE']['threads'] = backend.default_threads()


# ---- Relay and window ----

def children(pids):
    """Child processes of the given processes, the relay's stand-in for Linux's /proc/PID/task/*/children."""
    libc = ctypes.CDLL(None)
    found = []
    buffer = (ctypes.c_int * 1024)()
    for pid in pids if isinstance(pids, list) else [pids]:
        count = libc.proc_listchildpids(pid, buffer, ctypes.sizeof(buffer))
        found += [n for n in buffer[:max(0, count)] if n > 0]
    return found


def notification(text):
    """(command, options for subprocess) of a notification. The words are arguments, never part of the script."""
    title, _, body = text.partition('\n')
    if not body:
        title, body = 'Whisptastic', title
    command = ['/usr/bin/osascript', '-e', 'on run argv',
               '-e', 'display notification (item 2 of argv) with title (item 1 of argv)', '-e', 'end run', '--',
               title, body]
    return command, dict(env={}, cwd='/', stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)


def copy_text(text):
    """Put text on the pasteboard, which keeps it after the window has ended."""
    try:
        subprocess.run(['/usr/bin/pbcopy'], input=text.encode(), env={'LANG': 'en_US.UTF-8'}, cwd='/', timeout=5,
                       check=True)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def pasted_text():
    try:
        return subprocess.check_output(['/usr/bin/pbpaste'], env={'LANG': 'en_US.UTF-8'}, cwd='/', timeout=5,
                                       text=True, errors='replace')
    except (OSError, subprocess.SubprocessError):
        return None


class AppKit:
    """The few AppKit calls GTK does not offer, through the Objective-C runtime: no extra package."""

    def __init__(self):
        ctypes.CDLL('/System/Library/Frameworks/AppKit.framework/AppKit')
        self.objc = ctypes.CDLL('/usr/lib/libobjc.A.dylib')
        self.objc.objc_getClass.restype = self.objc.sel_registerName.restype = ctypes.c_void_p

    def send(self, receiver, selector, *args, result=ctypes.c_void_p, kinds=()):
        # arm64 has no variadic calling convention for objc_msgSend: each call needs its exact prototype
        prototype = ctypes.CFUNCTYPE(result, ctypes.c_void_p, ctypes.c_void_p, *kinds)
        return prototype(('objc_msgSend', self.objc))(receiver, self.objc.sel_registerName(selector.encode()), *args)

    def app(self):
        return self.send(self.objc.objc_getClass(b'NSApplication'), 'sharedApplication')

    def windows(self):
        array = self.send(self.app(), 'windows')
        count = self.send(array, 'count', result=ctypes.c_ulong)
        return [self.send(array, 'objectAtIndex:', index, kinds=(ctypes.c_ulong,)) for index in range(count)]

    def float_windows(self):
        """Keep the window above the terminal, on every Space and beside a full screen app."""
        for window in self.windows():
            self.send(window, 'setLevel:', 3, result=None, kinds=(ctypes.c_long,))  # NSFloatingWindowLevel
            # NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary
            self.send(window, 'setCollectionBehavior:', 1 | 256, result=None, kinds=(ctypes.c_ulong,))

    def hide(self):
        """Give the keyboard back to the app that had it, usually the terminal."""
        self.send(self.app(), 'hide:', None, result=None, kinds=(ctypes.c_void_p,))

    def activate(self):
        self.send(self.app(), 'activateIgnoringOtherApps:', True, result=None, kinds=(ctypes.c_bool,))


def window_hooks():
    """AppKit, or None where it cannot be loaded: the window then works as a normal one."""
    try:
        return AppKit()
    except (OSError, AttributeError):
        return None
