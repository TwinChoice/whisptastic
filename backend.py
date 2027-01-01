# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""Local audio I/O. Audio is nameless; Whisper output paths exist only in private sandbox tmpfs."""
import array
from collections import namedtuple
from contextlib import suppress
import errno
import json
import math
import fcntl
import os
from pathlib import Path
import platform
import re
import resource
import select
import signal
import stat
import struct
import subprocess
import sys
import time
import unicodedata

from i18n import STRINGS, t

if sys.platform == 'darwin':
    import macos
    macos.patch_os()  # before anything below asks for the processors

RATE = 16000
HOLD_SECONDS = 15 * 60  # watchdog for both push-to-talk and hands-free recording
MAX_AUDIO = RATE * 2 * HOLD_SECONDS
MAX_TEXT = 96 * 1024
TRANSCRIBE_SECONDS = 600  # per piece
# A long recording goes to the recognizer in pieces: in one pass Parakeet compact leaves out whole sentences from
# the middle from about 3 minutes on, and its memory grows faster than the length (5 minutes: 2.9 GB).
PIECE_SECONDS = 30
CUT_SECONDS = 10  # a piece ends at the quietest moment within its last 10 s
# Parakeet on the GPU spends most of a short dictation on loading the model and compiling its shaders. An engine started
# with the recording has done that by the stop. It holds about 120 MB of memory, and graphics memory, while it waits:
# as long as the recording runs, then through a pause long enough to think or read. After a longer one a new engine
# starts at the stop. Measured: with 1 s of silence as warm-up the text comes about 0.2 s later than with 10 s, and
# more than 10 s gains nothing.
WARM_UP_SECONDS = 10
WARM_PAUSE_SECONDS = 60
# A ready engine answers in about a second. One that hangs, perhaps because the graphics device was lost while it
# waited, gives its piece to the processor.
WARM_ANSWER_SECONDS = 60
# An early engine still at work at the stop may go on for this long, or for as long as an earlier piece of the recording
# took. Then its piece is recognized again. Measured for a whole piece on a single core, idle and with three programs
# competing for it: 3 and 12 s with the graphics card, 12 and over 23 s without. Only a graphics driver is known to hang.
JOIN_GPU_SECONDS = 15
JOIN_CPU_SECONDS = 60
# Whisper gets longer, from the start of its piece. Earlier pieces say nothing about it: the same card took 3 s for speech
# and 36 s for steady noise. Ending it too soon costs more than waiting for a stuck one.
JOIN_WHISPER_SECONDS = 120
# Of the memory programs can still get. With the precise model on integrated graphics the engine takes about 950 MiB.
WARM_START_MEMORY = 2 * 1024 ** 3
WARM_KEEP_MEMORY = 1024 ** 3
WARM_READY = b'\nProcessing file: -\n'  # on stderr, when the engine starts to read stdin
WARM_PIPE_BYTES = 1024 * 1024  # the most an unprivileged pipe may hold; the longest piece (32 s) fits in whole
STOP_SECONDS = 1.0  # recorder shutdown after EOF on its control pipe (prlimit, bwrap, bash, pw-record)
NO_SIGNAL_SECONDS = 1.5  # no first samples for this long after the start = no signal
STALL_SECONDS = 1.5  # no new audio for this long while recording = device lost
FRAME_SAMPLES = RATE // 40  # 25 ms level frames
FRAME_BYTES = FRAME_SAMPLES * 2
HIGHPASS = 1 / (1 + 2 * math.pi * 100 / RATE)  # one-pole high-pass at 100 Hz for the voice level


def db(amplitude):
    """0..1 amplitude to dBFS, floored at -100."""
    return -100.0 if amplitude <= 0.00001 else max(-100.0, 20 * math.log10(amplitude))
HOME = Path.home()


def resolve_engine_paths(home=None):
    """Prefer Whisptastic's own versioned engine and models directories; fall back to legacy ~/.local/src/whisper.cpp."""
    base = Path.home() if home is None else Path(home)
    share = base / '.local/share/whisptastic'
    legacy = base / '.local/src/whisper.cpp'
    own_engine = share / 'engine/current'
    # os.path, not Path.is_file(): before Python 3.14 that raises in a folder without read permission, and this module
    # would not load. The installer then blamed intact program files instead of naming the folder.
    if any(os.path.isfile(own_engine / 'build/bin' / name) for name in ('parakeet-cli', 'whisper-cli')):
        whisper = own_engine
    else:
        whisper = legacy
    own_models = share / 'models'
    models = own_models if os.path.isdir(own_models) else legacy / 'models'
    return whisper, models


WHISPER, MODELS = resolve_engine_paths(HOME)
BUILD = WHISPER / 'build/bin'
GPU_BUILD = WHISPER / 'build-vulkan/bin'
RADV_ICD = Path('/usr/share/vulkan/icd.d/radeon_icd.x86_64.json')
BWRAP = '/usr/bin/bwrap'
# x86_64 programs always ask for this loader (ELF interpreter). Where the system libraries really live differs:
# /usr/lib64 (Fedora, openSUSE), /usr/lib/x86_64-linux-gnu (Debian, Ubuntu), /usr/lib (Arch). The loader's real
# location tells which one it is; the default search path of that loader covers it, so no ld.so.cache is needed.
LOADER = '/lib64/ld-linux-x86-64.so.2'


def system_lib_dir(loader=LOADER):
    """Folder of the real loader file. Without one (not x86_64) the sandboxes cannot start: bwrap then fails on
    the missing path, nothing is opened."""
    try:
        return Path(os.path.realpath(loader, strict=True)).parent
    except OSError:
        return Path('/usr/lib64')


LIB_DIR = system_lib_dir()
SYSTEM_LIBS = (
    'ld-linux-x86-64.so.2', 'libstdc++.so.6', 'libm.so.6', 'libgcc_s.so.1',
    'libc.so.6', 'libgomp.so.1',
)
# What bash needs differs per distribution (Fedora, Debian: libtinfo; Arch: readline and ncursesw).
# Mounted when present; bash only runs in the Whisper sandbox to copy the result out.
SHELL_LIBS = ('libtinfo.so.6', 'libreadline.so.8', 'libncursesw.so.6')
WHISPER_LIBS = ('libwhisper.so.1', 'libggml.so.0', 'libggml-cpu.so.0', 'libggml-base.so.0')
# Model catalog (models.json): the only files that can be selected. install.sh installs them only after the
# SHA256 matches. Best measured model first; the GPU is used if present, otherwise the CPU.
CATALOG_FILE = Path(__file__).with_name('models.json')


TEXT_FIELDS = ('variant', 'languages', 'speed', 'note')  # i18n keys shown in the settings window


def valid_entry(entry):
    """True if a catalog entry has every field the app and install.sh use, with the right type."""
    return (isinstance(entry, dict)
            and isinstance(entry.get('id'), str) and re.fullmatch(r'[a-z0-9-]{1,40}', entry['id'])
            and isinstance(entry.get('file'), str) and re.fullmatch(r'ggml-[A-Za-z0-9._-]{1,80}\.bin', entry['file'])
            and entry.get('engine') in ('whisper', 'parakeet')
            and isinstance(entry.get('sha256'), str) and re.fullmatch(r'[0-9a-f]{64}', entry['sha256'])
            and type(entry.get('bytes')) is int and entry['bytes'] > 0
            and isinstance(entry.get('url'), str)
            and re.fullmatch(r'https://huggingface\.co/[A-Za-z0-9._/-]+', entry['url'])
            and entry['url'].endswith('/' + entry['file'])
            and isinstance(entry.get('name'), str) and 0 < len(entry['name']) <= 60
            and all(isinstance(entry.get(k), str) and entry[k] in STRINGS for k in TEXT_FIELDS)
            and (entry.get('wer') is None or (type(entry['wer']) in (int, float) and 0 < entry['wer'] < 100))
            and isinstance(entry.get('default', False), bool))


def load_catalog(path=CATALOG_FILE, strict=False):
    """Validated catalog entries. A broken or duplicate entry is skipped; exactly one default is kept.
    strict=True (install.sh) raises ValueError instead, so an installer never runs on half a catalog."""
    try:
        entries = json.loads(path.read_text(encoding='utf-8'))['models']
        if not isinstance(entries, list):
            raise TypeError
    except (OSError, ValueError, KeyError, TypeError):
        if strict:
            raise ValueError(f'{path}: unreadable catalog')
        return []
    catalog, files, ids = [], set(), set()
    for index, entry in enumerate(entries):
        if not valid_entry(entry) or entry['file'] in files or entry['id'] in ids:
            if strict:
                raise ValueError(f'{path}: invalid or duplicate entry #{index + 1}')
            continue
        files.add(entry['file'])
        ids.add(entry['id'])
        catalog.append(dict(entry))
    defaults = [e for e in catalog if e.get('default')]
    if strict and len(defaults) != 1:
        raise ValueError(f'{path}: exactly one default model needed, found {len(defaults)}')
    for extra in defaults[1:]:
        extra['default'] = False
    return catalog


CATALOG = load_catalog()
CATALOG_BY_FILE = {entry['file']: entry for entry in CATALOG}
PREFERRED_MODELS = tuple(e['file'] for e in CATALOG if e.get('default')) + tuple(
    e['file'] for e in sorted(CATALOG, key=lambda e: (e.get('wer') is None, e.get('wer') or 0)) if not e.get('default'))


def model_ready(file):
    """A catalog file on disk with exactly the catalog size. install.sh checks the SHA256 before it moves a
    download in place; the size check here also rejects partial copies and same-named files from other
    download scripts at no cost."""
    entry = CATALOG_BY_FILE.get(file)
    try:
        return entry is not None and (MODELS / file).stat().st_size == entry['bytes']
    except OSError:
        return False


def installed_models():
    """Usable catalog files, in catalog order."""
    return [entry['file'] for entry in CATALOG if model_ready(entry['file'])]


SYS_CPU = Path('/sys/devices/system/cpu')
CPUINFO = Path('/proc/cpuinfo')


def _parse_cpu_list(text):
    cpus = set()
    for part in text.strip().split(','):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            lo_s, hi_s = part.split('-', 1)
            lo, hi = int(lo_s), int(hi_s)
            if lo < 0 or hi < lo or hi - lo >= 4096:
                raise ValueError('invalid cpu range')
            cpus.update(range(lo, hi + 1))
        else:
            cpu = int(part)
            if cpu < 0:
                raise ValueError('invalid cpu id')
            cpus.add(cpu)
    return frozenset(cpus)


def _siblings_key(topo, cpu):
    for name in ('core_cpus_list', 'thread_siblings_list'):
        try:
            sibs = _parse_cpu_list((topo / name).read_text())
            if cpu in sibs:
                return sibs
        except (OSError, ValueError):
            pass
    return None


def _core_id_key(topo, _cpu):
    try:
        core_id = (topo / 'core_id').read_text().strip()
    except (OSError, ValueError):
        return None
    if not core_id or core_id.startswith('-'):
        return None
    ids = []
    for name in ('physical_package_id', 'die_id'):
        try:
            ids.append((topo / name).read_text().strip())
        except (OSError, ValueError):
            ids.append('')
    return (*ids, core_id)


def _cpuinfo_core_keys(cpuinfo):
    keys = {}
    proc = physical = core = None
    try:
        lines = cpuinfo.read_text(errors='replace').splitlines()
    except OSError:
        return keys
    for line in (*lines, ''):
        if not line.strip():
            if proc is not None and core is not None:
                keys[proc] = (physical, core)
            proc = physical = core = None
            continue
        key, _, value = line.partition(':')
        key, value = key.strip(), value.strip()
        if key == 'processor':
            try:
                proc = int(value)
            except ValueError:
                proc = None
        elif key == 'physical id':
            physical = value
        elif key == 'core id':
            core = value
    return keys


def usable_cores(affinity=None, sys_cpu=None, cpuinfo=None):
    """Physical cores available under the process's CPU affinity mask; falls back to /proc/cpuinfo
    and then to len(affinity) when topology files are missing."""
    if affinity is None:
        affinity = os.sched_getaffinity(0)
    if not affinity:
        return 1
    sys_cpu = SYS_CPU if sys_cpu is None else sys_cpu
    cpuinfo = CPUINFO if cpuinfo is None else cpuinfo
    for core_key in (_siblings_key, _core_id_key):  # never a mix of both, that would count a core twice
        keys = {core_key(sys_cpu / f'cpu{cpu}' / 'topology', cpu) for cpu in affinity}
        if None not in keys:
            return len(keys)
    proc_keys = _cpuinfo_core_keys(cpuinfo)
    if all(cpu in proc_keys for cpu in affinity):
        return len({proc_keys[cpu] for cpu in affinity})
    return len(affinity)


def thread_limit(usable, cores):
    """Cap CPU threads for ggml's spinning thread pool: physical cores when SMT leaves siblings free,
    or usable - 1 when usable == cores >= 4 so another busy process does not trigger spin-barrier
    collapse. 1C/2T keeps 2 threads and 2C/4T keeps 3, both measured faster than core count alone."""
    usable = max(1, int(usable))
    cores = max(1, min(int(cores), usable))
    if usable == cores:
        return usable - 1 if usable >= 4 else usable
    if cores == 1:
        return min(usable, 2)
    if cores == 2 and usable >= 4:
        return 3
    return cores


def max_threads(affinity=None, sys_cpu=None, cpuinfo=None):
    affinity = os.sched_getaffinity(0) if affinity is None else affinity
    return thread_limit(len(affinity) or 1, usable_cores(affinity, sys_cpu=sys_cpu, cpuinfo=cpuinfo))


def default_threads(affinity=None, sys_cpu=None, cpuinfo=None):
    return min(4, max_threads(affinity, sys_cpu=sys_cpu, cpuinfo=cpuinfo))


DEFAULT_ENGINE = {'model': PREFERRED_MODELS[0] if PREFERRED_MODELS else 'ggml-small.bin',
                  'threads': default_threads(), 'gpu': True}
RECOGNITION_LANGUAGES = ('de', 'en', 'auto')


def engine_options(settings):
    """Validated model/threads/gpu from user settings; unknown values fall back to defaults."""
    limit = max_threads()
    options = dict(DEFAULT_ENGINE)
    options['model'] = next((m for m in PREFERRED_MODELS if model_ready(m)), DEFAULT_ENGINE['model'])
    options['threads'] = min(4, limit)
    model = settings.get('model')
    if isinstance(model, str) and model in CATALOG_BY_FILE and model_ready(model):
        options['model'] = model
    threads = settings.get('threads')
    if isinstance(threads, int) and not isinstance(threads, bool) and 1 <= threads <= 64:
        options['threads'] = min(threads, limit)
    if isinstance(settings.get('gpu'), bool):
        options['gpu'] = settings['gpu']
    return options


class VoiceError(Exception):
    pass


class SilentRecording(VoiceError):
    """Every sample is zero: there is nothing to keep or to try again."""


class NoMicrophone(VoiceError):
    """No capture source is known. A window that shows this takes it back once one is."""


class AlreadyOpen(VoiceError):
    """Another Whisptastic window holds the runtime lock."""


TMPFS_SEEN = set()  # (path, st_dev) findmnt already confirmed as tmpfs; the relay asks several times a second


def runtime_dir():
    path = Path(os.environ.get('XDG_RUNTIME_DIR', '/')).resolve()
    try:
        info = path.stat()
    except OSError:
        raise VoiceError(t('error.runtime_check')) from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise VoiceError(t('error.runtime_check'))
    if (path, info.st_dev) not in TMPFS_SEEN:
        try:
            fs = subprocess.check_output(['/usr/bin/findmnt', '-n', '-o', 'FSTYPE', '--target', path],
                                         env={}, stderr=subprocess.DEVNULL, text=True, timeout=2).strip()
        except (OSError, subprocess.SubprocessError):
            raise VoiceError(t('error.runtime_check')) from None
        if fs != 'tmpfs':
            raise VoiceError(t('error.runtime_check'))
        TMPFS_SEEN.add((path, info.st_dev))
    return path


def lock_runtime(path):
    fd = os.open(path / 'whisptastic.lock', os.O_CLOEXEC | os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.EACCES, errno.EAGAIN):
            raise AlreadyOpen(t('error.already_open')) from None
        raise
    return fd


def folder_full(fd):
    """No space left where the nameless audio and transcript files live ($XDG_RUNTIME_DIR)."""
    info = os.fstatvfs(fd)
    return info.f_blocks > 0 and info.f_bavail * info.f_frsize < 64 * 1024  # 2 s of audio


def anonymous_file(path):
    # No named-file fallback: SIGKILL must not leave a recording behind.
    return os.fdopen(os.open(path, os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600), 'w+b', buffering=0)


def reopen(fd):
    """A read-only view of a nameless file with its own offset."""
    return os.open(f'/proc/self/fd/{fd}', os.O_RDONLY | os.O_CLOEXEC)


def recorder_error(diagnostic):
    """The i18n key of a recorder failure that has its own words, else None."""
    return None


def bwrap_userns_blocked(diagnostic):
    """True when bwrap failed because AppArmor or the kernel blocked unprivileged user namespaces."""
    if not isinstance(diagnostic, (bytes, bytearray)):
        try:
            diagnostic.seek(0)
            diagnostic = diagnostic.read(16384)
        except (AttributeError, OSError):
            return False
    low = bytes(diagnostic).lower()
    return b'bwrap:' in low and any(
        s in low for s in (b'uid map', b'gid map', b'new namespace', b'loopback')
    )


KERNEL_RELEASE = Path('/proc/sys/kernel/osrelease')
# Linux kernel ABI constants for the seccomp filter of the sandboxes (x86_64 and aarch64).
# (AUDIT_ARCH, SYS_socket, (add_key, request_key, keyctl))
_SECCOMP_ARCH = {'x86_64': (0xc000003e, 41, (248, 249, 250)), 'aarch64': (0xc00000b7, 198, (217, 218, 219))}
_SYS_IO_URING_SETUP = 425  # same syscall number on x86_64 and aarch64
_X32_SYSCALL_BIT = 0x40000000
_AF_ALG = 38
_AF_VSOCK = 40


def is_wsl():
    """True when running inside Windows Subsystem for Linux (WSL2)."""
    try:
        release = KERNEL_RELEASE.read_text(encoding='utf-8', errors='replace').lower()
        if 'microsoft' in release or 'wsl' in release:
            return True
    except OSError:
        pass
    return bool(os.environ.get('WSL_DISTRO_NAME') or os.environ.get('WSL_INTEROP'))


def sandbox_seccomp_filter(machine=None):
    """BPF seccomp filter for what bwrap --unshare-all leaves open. Refused with EPERM: the kernel's key calls (the
    sandbox inherits the session keyring of the login), socket(AF_ALG, ...) (kernel crypto API, which can address
    session keys by serial), socket(AF_VSOCK, ...) (on WSL2 it reaches the Windows host), io_uring_setup, x32 syscalls
    (x86_64) and non-native ABIs, which would get around the filter."""
    arch = machine or platform.machine()
    arch_info = _SECCOMP_ARCH.get(arch)
    if arch_info is None:
        raise VoiceError(f'Unsupported architecture for sandbox seccomp filter: {arch}')
    audit_arch, sys_socket, key_calls = arch_info
    # (code, value, where to go if true, if false); None is the next instruction
    load, equal, at_least, answer = 0x20, 0x15, 0x35, 0x06
    steps = [(load, 4, None, None),  # seccomp_data.arch
             (equal, audit_arch, None, 'refuse'),
             (load, 0, None, None)]  # seccomp_data.nr
    if arch == 'x86_64':
        steps.append((at_least, _X32_SYSCALL_BIT, 'refuse', None))
    steps += [(equal, number, 'refuse', None) for number in (_SYS_IO_URING_SETUP, *key_calls)]
    steps += [(equal, sys_socket, None, 'allow'),
              (load, 16, None, None),  # seccomp_data.args[0], the socket's domain
              (equal, _AF_VSOCK, 'refuse', None),
              (equal, _AF_ALG, 'refuse', 'allow'),
              (answer, 0x00050001, None, None),  # SECCOMP_RET_ERRNO | EPERM
              (answer, 0x7fff0000, None, None)]  # SECCOMP_RET_ALLOW
    places = {'refuse': len(steps) - 2, 'allow': len(steps) - 1}

    def jump(here, target):
        return 0 if target is None else places[target] - here - 1

    return b''.join(struct.pack('=HBBI', code, jump(i, yes), jump(i, no), value)
                    for i, (code, value, yes, no) in enumerate(steps))


def seccomp_args():
    """Sandbox arguments that load the seccomp filter. Without one for this processor, or with 32-bit programs on a
    64-bit kernel, the sandbox runs as it is, except on WSL2, where the way to the Windows host must stay closed."""
    if (platform.machine() not in _SECCOMP_ARCH or struct.calcsize('P') != 8) and not is_wsl():
        return []
    return ['--seccomp', NamelessFile(sandbox_seccomp_filter())]


def box():
    return [BWRAP, '--unshare-all', '--unshare-user', '--disable-userns', '--die-with-parent',
            '--new-session', '--clearenv', '--dev', '/dev', '--chdir', '/', '--setenv', 'LC_ALL', 'C']


# Last mounts of every sandbox. bwrap's --remount-ro / does not reach the --dev /dev tmpfs, which has no size limit:
# without its own remount a hostile engine could fill the RAM with many files below the per-file limit.
SEAL = ['--remount-ro', '/dev', '--remount-ro', '/']


def readonly(src, dest):
    return ['--ro-bind', str(src), str(dest)]


NODE_NAME = re.compile(r'[A-Za-z0-9_.:@-]{1,200}')


KIND_LABELS = {'usb': 'USB', 'bluetooth': 'Bluetooth', 'internal': 'bus.internal', 'other': 'bus.external'}
HEADSET_FORM_FACTORS = ('headset', 'handsfree', 'headphone')
HEADSET_PROFILES = ('headset-head-unit', 'headset-head-unit-msbc', 'headset-head-unit-cvsd', 'handsfree')


class Microphone(namedtuple('Microphone', ('name', 'label', 'kind', 'priority'))):
    """One PipeWire capture source, described with the system's own metadata (as KDE shows it)."""

    @property
    def title(self):
        kind = KIND_LABELS[self.kind]
        return f'{self.label} · {t(kind) if kind in STRINGS else kind}'


class AudioInventory:
    """Capture sources, the system default input and notes for Bluetooth devices without an active mic.
    answered: False if PipeWire gave no answer, so that the empty list says nothing about the devices."""

    def __init__(self, microphones=(), default=None, idle_headsets=(), answered=True):
        self.microphones = list(microphones)
        self.default = default
        self.idle_headsets = list(idle_headsets)
        self.answered = answered

    def find(self, name):
        return next((m for m in self.microphones if m.name == name), None)


def display_text(value, limit=120):
    """Plain, single-line display text: control and bidi-override characters removed (no spoofing)."""
    if not isinstance(value, (str, int)):
        return ''
    text = ''.join(c for c in str(value) if unicodedata.category(c) not in ('Cc', 'Cf', 'Cs', 'Co', 'Cn'))
    return ' '.join(text.split())[:limit]



def _kind(props):
    bus = props.get('device.bus') or ''
    if bus == 'bluetooth' or props.get('device.api') == 'bluez5' or 'api.bluez5.address' in props:
        return 'bluetooth'
    if bus == 'usb':
        return 'usb'
    if bus in ('pci', 'platform', 'isa', 'soundwire') or props.get('device.form-factor') == 'internal':
        return 'internal'
    return 'other'


def parse_inventory(objects):
    """Build an AudioInventory from `pw-dump` JSON. Pure function, no I/O (tested)."""
    if not isinstance(objects, list):
        return AudioInventory()
    devices, nodes, default = {}, [], None
    for obj in objects:
        if not isinstance(obj, dict):
            continue
        kind = str(obj.get('type', ''))
        info = obj.get('info') if isinstance(obj.get('info'), dict) else {}
        props = info.get('props') if isinstance(info.get('props'), dict) else {}
        if kind.endswith(':Device') and isinstance(obj.get('id'), (int, str)):
            devices[obj.get('id')] = (props, info.get('params') if isinstance(info.get('params'), dict) else {})
        elif kind.endswith(':Node'):
            nodes.append(props)
        elif (kind.endswith(':Metadata') and isinstance(obj.get('props'), dict)
              and obj['props'].get('metadata.name') == 'default' and isinstance(obj.get('metadata'), list)):
            for entry in obj['metadata']:
                if isinstance(entry, dict) and entry.get('key') == 'default.audio.source':
                    value = entry.get('value')
                    default = value.get('name') if isinstance(value, dict) else None
    microphones, with_source = [], set()
    for props in nodes:
        name = props.get('node.name')
        if props.get('media.class') != 'Audio/Source' or not isinstance(name, str) or not NODE_NAME.fullmatch(name):
            continue
        device_id = props.get('device.id') if isinstance(props.get('device.id'), (int, str)) else None
        device_props = devices.get(device_id, ({}, {}))[0]
        merged = {**device_props, **props}
        priority = props.get('priority.session')
        microphones.append(Microphone(name, display_text(props.get('node.description')) or name, _kind(merged),
                                      priority if isinstance(priority, int) else 0))
        with_source.add(device_id)
    idle = []
    for device_id, (props, params) in devices.items():
        if device_id in with_source or _kind(props) != 'bluetooth':
            continue
        name = display_text(props.get('device.description')) or t('bus.bluetooth_device')
        offered = params.get('EnumProfile')
        profiles = [p for p in offered if isinstance(p, dict)] if isinstance(offered, list) else []
        if any(p.get('name') in HEADSET_PROFILES and p.get('available') != 'no' for p in profiles):
            idle.append(t('note.headset_profile', name=name))
        elif props.get('device.form-factor') in HEADSET_FORM_FACTORS:
            # A headset whose system offers no voice profile at all: HFP/HSP is switched off in the
            # Bluetooth/WirePlumber configuration (e.g. bluez5.roles without hfp/hsp).
            idle.append(t('note.headset_blocked', name=name))
    microphones.sort(key=lambda m: m.label.lower())
    return AudioInventory(microphones, default if isinstance(default, str) else None, sorted(idle))


def audio_inventory():
    """Read the local PipeWire graph (metadata only, never audio)."""
    env = {k: os.environ[k] for k in ('XDG_RUNTIME_DIR',) if k in os.environ}
    try:
        # setpriv: while PipeWire hangs, pw-dump ends with this program instead of staying behind
        raw = subprocess.check_output(['/usr/bin/setpriv', '--pdeathsig', 'KILL', '/usr/bin/pw-dump'], env=env, cwd='/',
                                      stderr=subprocess.DEVNULL, timeout=3)
        return parse_inventory(json.loads(raw))
    except (OSError, ValueError, subprocess.SubprocessError):
        return AudioInventory(answered=False)


def microphone_choices(settings, inventory):
    """(choices, titles) for every microphone picker: 'auto' first, then the connected devices. A saved
    fixed device that is not connected stays listed instead of silently vanishing."""
    current = settings.get('microphone', 'auto')
    choices = ['auto'] + [m.name for m in inventory.microphones]
    try:
        auto, _note = resolve_microphone('auto', inventory)
        auto_title = t('mic.auto', title=auto.title)
    except VoiceError:
        auto_title = t('mic.auto_plain')
    titles = [auto_title] + [m.title for m in inventory.microphones]
    if current not in choices:
        saved = display_text(settings.get('microphone_title')) or t('mic.saved')
        choices.append(current)
        titles.append(t('mic.disconnected', title=saved) if inventory.answered else saved)
    return choices, titles


def resolve_microphone(choice, inventory):
    """Pick the capture source. Returns (Microphone, note or None).

    'auto' follows the system default input (KDE sound settings / WirePlumber), which already handles
    plugging devices in and out; without one, the source with the highest session priority is used.
    A fixed choice that is not connected falls back to 'auto' with a note instead of failing.
    """
    if not inventory.microphones:
        raise NoMicrophone(t('error.no_microphone'))
    note = None
    if choice != 'auto':
        chosen = inventory.find(choice)
        if chosen is not None:
            return chosen, None
        note = t('note.fallback')
    default = inventory.find(inventory.default) if inventory.default else None
    return default or max(inventory.microphones, key=lambda m: (m.priority, m.label)), note


def threads_for(threads):
    return str(max(1, min(int(threads), max_threads())))


def pick_gpu(candidates):
    """Choose among (render node, sysfs dir) pairs: AMD only (RADV is the bound driver), most VRAM wins,
    so a desktop's discrete card beats the processor's integrated graphics."""
    best = None
    for node, sysfs in candidates:
        try:
            if (sysfs / 'vendor').read_text().strip() != '0x1002':
                continue
            vram = int((sysfs / 'mem_info_vram_total').read_text())
        except (OSError, ValueError):
            continue
        if best is None or vram > best[0]:
            best = (vram, node, sysfs)
    return best[1:] if best else None


def gpu_device():
    """Render node and PCI sysfs dir of the GPU to use, or None (no Vulkan build or no AMD GPU)."""
    if not os.path.isfile(GPU_BUILD / 'libggml-vulkan.so.0'):
        return None
    candidates = []
    for node in sorted(Path('/dev/dri').glob('renderD*')):
        try:
            info = node.stat()
            if stat.S_ISCHR(info.st_mode):
                sysfs = Path(f'/sys/dev/char/{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}/device').resolve()
                candidates.append((node, sysfs))
        except OSError:
            continue
    return pick_gpu(candidates)


PCI_IDS = (Path('/usr/share/hwdata/pci.ids'), Path('/usr/share/misc/pci.ids'))
VENDORS = {'0x1002': 'AMD', '0x10de': 'NVIDIA', '0x8086': 'Intel'}


class Hardware:
    """What this computer has, read from /proc and /sys at start-up (no subprocess, no network)."""

    __slots__ = ('cpu', 'cores', 'threads', 'usable_threads', 'max_threads', 'gpus', 'gpu_ready', 'vulkan_build')

    def __init__(self, cpu, cores, threads, usable_threads, gpus, gpu_ready, vulkan_build, max_threads=None):
        self.cpu, self.cores, self.threads, self.usable_threads = cpu, cores, threads, usable_threads
        self.max_threads = thread_limit(usable_threads, cores) if max_threads is None else max_threads
        self.gpus, self.gpu_ready, self.vulkan_build = gpus, gpu_ready, vulkan_build

    @property
    def gpu(self):
        """Name of the GPU Whisptastic uses, else of the first one found, else None."""
        return self.gpu_ready or (self.gpus[0] if self.gpus else None)


def pci_name(vendor, device):
    """Marketing name from the system's pci.ids, e.g. 'Phoenix1 [Radeon 740M / 760M / 780M]'."""
    vendor, device = vendor.lower().removeprefix('0x'), device.lower().removeprefix('0x')
    for path in PCI_IDS:
        try:
            with open(path, encoding='utf-8', errors='replace') as f:
                in_vendor = False
                for line in f:
                    if line.startswith('#') or not line.strip():
                        continue
                    if not line.startswith('\t'):
                        if in_vendor:
                            return None
                        in_vendor = line.startswith(vendor + '  ')
                    elif in_vendor and line.startswith('\t' + device + '  '):
                        return display_text(line.split('  ', 1)[1].strip(), 80)
        except OSError:
            continue
    return None


def gpu_title(sysfs):
    vendor = (sysfs / 'vendor').read_text().strip()
    name = pci_name(vendor, (sysfs / 'device').read_text().strip())
    brand = VENDORS.get(vendor, 'GPU')
    if name and '[' in name and ']' in name:  # 'Phoenix1 [Radeon 740M / 760M / 780M]' -> 'Radeon 740M / 760M / 780M'
        name = name[name.index('[') + 1:name.rindex(']')].strip()
    if not name:
        return brand
    return name if name.startswith(brand) else f'{brand} {name}'  # 'Intel Arc Graphics', not 'Intel Intel …'



def narrow(name, cpu):
    brand, _, models = name.partition(' ')
    models = models.removesuffix(' Graphics')  # pci.ids: 'Radeon 740M / 760M / 780M Graphics'
    options = [m.strip() for m in models.split('/') if m.strip()]
    if len(options) == 1:
        return f'{brand} {options[0]}'  # 'Radeon 780M /' -> 'Radeon 780M'
    if len(options) > 1:
        family = options[0].rsplit(' ', 1)[0]  # 'Radeon'
        for option in options:
            full = option if ' ' in option else f'{family} {option}'
            if full in cpu:
                return f'{brand} {full}'
    return name


def detect_hardware(cpuinfo=Path('/proc/cpuinfo'), drm=Path('/sys/class/drm'), sys_cpu=None):
    cpu, cores, threads = None, set(), 0
    physical = None
    try:
        for line in cpuinfo.read_text(errors='replace').splitlines():
            key, _, value = line.partition(':')
            key, value = key.strip(), value.strip()
            if key == 'processor':
                threads += 1
            elif key == 'model name' and cpu is None:
                cpu = display_text(value, 80)
            elif key == 'physical id':
                physical = value
            elif key == 'core id':
                cores.add((physical, value))
    except (OSError, ValueError):
        pass
    gpus = []
    for card in sorted(drm.glob('card[0-9]*')):
        if '-' in card.name:
            continue  # connectors like card1-DP-1
        try:
            gpus.append(gpu_title((card / 'device').resolve()))
        except (OSError, ValueError):  # ValueError: undecodable sysfs content
            continue
    ready = gpu_device()
    ready_name = None
    if ready is not None:
        try:
            ready_name = gpu_title(ready[1])
        except (OSError, ValueError):
            ready_name = 'AMD'
    threads = threads or os.cpu_count() or 1
    if cpu:  # 'Radeon 740M / 760M / 780M' share one PCI id; an APU's CPU name says which one it is
        gpus = [narrow(name, cpu) for name in gpus]
        ready_name = ready_name and narrow(ready_name, cpu)
    affinity = os.sched_getaffinity(0)
    return Hardware(cpu or t('hw.cpu_unknown'), len(cores) or threads, threads, len(affinity),
                    gpus, ready_name, os.path.isfile(GPU_BUILD / 'libggml-vulkan.so.0'),
                    max_threads(affinity, sys_cpu=sys_cpu, cpuinfo=cpuinfo))


def system_libs():
    """Read-only system library folder at its real path plus the loader at the path every program asks for."""
    return readonly(LIB_DIR, LIB_DIR) + readonly(os.path.realpath(LOADER), LOADER)


def library_path():
    return f'/whisper:/lib64:{LIB_DIR}'


def tool(name):
    """System program by name: /usr/bin first, /bin on systems without the merged /usr."""
    return next((p for p in (Path('/usr/bin') / name, Path('/bin') / name) if p.is_file()), Path('/usr/bin') / name)


# "some avg10" in this file: for how many percent of the last ten seconds a program had to wait for a processor.
CPU_PRESSURE = Path('/proc/pressure/cpu')
BUSY_PRESSURE = 20  # measured: below 1 on a free computer, mostly 23 to 60 with twice as much work as processors


def processors_busy():
    """False also on a system that does not tell, so that the engine then waits as it always did."""
    try:
        if float(CPU_PRESSURE.read_text().split('avg10=')[1].split()[0]) < BUSY_PRESSURE:
            return False
    except (OSError, ValueError, IndexError):
        return False
    # The pressure also counts work of low priority, which the engine pushes aside, so try what a thread gets.
    # Measured: 0.9 or more beside such work, about 0.2 to 0.5 beside a build with twice as many jobs as processors.
    started, used = time.monotonic(), time.thread_time()
    while (passed := time.monotonic() - started) < 0.05:
        pass
    return (time.thread_time() - used) / passed < 0.6


def engine_base(libs, gpu=None):
    """gpu: None for CPU, or the (render node, sysfs dir) pair from gpu_device()."""
    args = box() + seccomp_args()
    if gpu:
        # Vulkan needs Mesa's RADV driver and its system libraries. Only the render node is passed
        # in: no display node (card*), no other devices, still no network, home or sockets.
        node, sysfs = gpu
        args += system_libs()
        args += readonly(RADV_ICD, '/vulkan/radeon_icd.json')
        args += ['--dev-bind', str(node), str(node)]
        args += readonly(Path('/sys/dev/char'), '/sys/dev/char') + readonly(sysfs, sysfs)
        # No shader cache: it would be thrown away after every run anyway and only count against
        # the file size limit.
        args += ['--size', str(ENGINE_FILE_LIMIT), '--tmpfs', '/cache', '--setenv', 'VK_DRIVER_FILES', '/vulkan/radeon_icd.json',
                 '--setenv', 'MESA_SHADER_CACHE_DISABLE', 'true', '--setenv', 'HOME', '/cache']
    else:
        for lib in SYSTEM_LIBS:
            args += readonly(LIB_DIR / lib, '/lib64/' + lib)
        for lib in SHELL_LIBS:
            if (LIB_DIR / lib).is_file():
                args += readonly(LIB_DIR / lib, '/lib64/' + lib)
        # Bash starts without the loader's --library-path and looks here too. /lib64 is not in the
        # default search path of every distribution's loader (Debian, Ubuntu: /lib/x86_64-linux-gnu).
        args += ['--setenv', 'LD_LIBRARY_PATH', '/lib64']
        # A waiting OpenMP thread spins. Beside a build it spins away the time the thread it waits for needs, and a
        # sentence takes many times longer. On a free computer sleeping at once would cost about a tenth, so not there.
        # Under WSL2, hypervisor scheduling and WSLg software rendering contend with spin-waiting threads even when
        # /proc/pressure/cpu is absent or low.
        if is_wsl() or processors_busy():
            args += ['--setenv', 'OMP_WAIT_POLICY', 'passive']
    build = GPU_BUILD if gpu else BUILD
    for lib in libs + (('libggml-vulkan.so.0',) if gpu else ()):
        args += readonly(build / lib, '/whisper/' + lib)
    return args, build


def device_flags(gpu):
    return [] if gpu else ['-ng']


def parakeet_command(threads=4, model=None, gpu=None, warm_up=False):
    """warm_up: the engine first recognizes WARM_UP_SECONDS of silence and then waits for the recording on stdin."""
    # Parakeet detects the language itself and writes only the transcript to stdout.
    args, build = engine_base(WHISPER_LIBS + ('libparakeet.so.1',), gpu)
    args += readonly(build / 'parakeet-cli', '/whisper/parakeet-cli')
    args += readonly(model, '/whisper/model.bin')
    first = []
    if warm_up:
        size = WARM_UP_SECONDS * RATE * 2
        args += ['--ro-bind-data', NamelessFile(wave_header(size) + bytes(size)), '/whisper/silence.wav']
        first = ['-f', '/whisper/silence.wav']
    args += [*SEAL, '--', LOADER, '--library-path', library_path(),
             '/whisper/parakeet-cli', '-m', '/whisper/model.bin', *first, '-f', '-', *device_flags(gpu),
             '-t', threads_for(threads)]
    return args


def transcriber_command(language, options, gpu=None):
    model = MODELS / options['model']
    if not model_ready(options["model"]):
        raise VoiceError(t('error.no_model'))
    if gpu is None and options.get('gpu'):
        gpu = gpu_device()
    if CATALOG_BY_FILE[options['model']]['engine'] == 'parakeet':
        return parakeet_command(options['threads'], model, gpu)
    return whisper_command(language, options['threads'], model, gpu, options.get('prompt'))


class NamelessFile:
    """A command argument that spawn() passes through an open nameless file, never as command-line bytes."""

    def __init__(self, data, prefix=''):
        self.data = data
        self.prefix = prefix  # in front of the descriptor number that takes this argument's place


def whisper_command(language, threads=4, model=None, gpu=None, prompt=None):
    if not isinstance(language, str) or language not in RECOGNITION_LANGUAGES:
        raise VoiceError(t('error.daemon'))
    args, build = engine_base(WHISPER_LIBS, gpu)
    args += readonly(build / 'whisper-cli', '/whisper/whisper-cli')
    args += readonly(model, '/whisper/model.bin')
    args += readonly(tool('bash'), '/bin/bash')
    options = ['-m', '/whisper/model.bin', '-f', '-', '-l', language, *device_flags(gpu),
               '-t', threads_for(threads), '-np', '-sns', '-pp', '-otxt', '-of', '/result/text']
    if prompt:
        # whisper-cli reads its options from a file, one per line, only if @file is its single argument.
        # dictionary.py refuses control characters and line separators, so no entry can add an option of its own.
        content = '\n'.join([*options, '--prompt', prompt]).encode()
        args += ['--ro-bind-data', NamelessFile(content), '/whisper/options']
        options = ['@/whisper/options']
    # whisper-cli 1.9.5 disables -pp for -of -. Bash avoids cat's distribution-specific libraries. Limit the
    # read even if the engine made a symlink, and reject NUL rather than silently dropping it in a shell variable.
    copy_result = ('"$@" >/dev/null && { exec 3</result/text.txt || exit; '
                   f'IFS= read -r -d "" -n {MAX_TEXT + 1} text <&3 && exit 1; printf "%s" "$text"; }}')
    args += ['--size', str(256 * 1024), '--tmpfs', '/result', *SEAL, '--',
             '/bin/bash', '-c', copy_result, 'voice-whisper',
             LOADER, '--library-path', library_path(), '/whisper/whisper-cli', *options]
    return args


# EOF on the control pipe is the only graceful stop. The sandbox has its own wall-clock
# watchdog even if GTK is stuck and the audio graph is producing no samples.
# pw-record writes stdout through stdio: 4096-byte blocks, one every 128 ms at 16 kHz (measured). With
# coreutils' libstdbuf (what `stdbuf -o0` preloads) each PipeWire cycle is written at once, so the level display
# follows the voice three times sooner. Measured with PipeWire 1.6.11, timestamps of each read()
# on the pipe: plain 4096 bytes every 128-130 ms; unbuffered 1310-1366 bytes every ~43 ms; through Audio.frames()
# in this sandbox a median of 41 ms between new frames. --latency=20ms is only a request; the graph quantum wins.
# Without the library: 128 ms blocks.
STDBUF_LIB = next((path for path in (Path('/usr/libexec/coreutils/libstdbuf.so'), LIB_DIR / 'coreutils/libstdbuf.so',
                                      Path('/usr/lib/coreutils/libstdbuf.so')) if path.is_file()),
                  Path('/usr/libexec/coreutils/libstdbuf.so'))
RECORD_CONTROL = r'''
limit=$1; unbuffered=$2; shift 2
if [[ -n $unbuffered ]]; then
    LD_PRELOAD=$unbuffered _STDBUF_O=0 /usr/bin/pw-record "$@" </dev/null &
else
    /usr/bin/pw-record "$@" </dev/null &
fi
rec=$!
IFS= read -r -t "$limit" unused
if (( $? != 1 )); then
    kill -KILL "$rec" 2>/dev/null
    wait "$rec" 2>/dev/null
    exit 124
fi
kill -TERM "$rec" 2>/dev/null || exit 126
wait "$rec"
'''


_pw_record_flags = None


def pw_record_flags():
    """Optional pw-record flags supported by the installed PipeWire (1.0.5 on Ubuntu 24.04 lacks both;
    1.4.2 on Debian 13 lacks --sample-count). On a failed probe, keep both flags without caching."""
    global _pw_record_flags
    if _pw_record_flags is not None:
        return _pw_record_flags
    supported = (('--raw', '--raw'), ('--sample-count', f'--sample-count={RATE * (HOLD_SECONDS + 2)}'))
    try:
        help_text = subprocess.check_output(['/usr/bin/pw-record', '--help'], env={}, cwd='/', stderr=subprocess.STDOUT,
                                            text=True, errors='replace', timeout=2)
    except (OSError, subprocess.SubprocessError):
        return tuple(flag for _, flag in supported)
    _pw_record_flags = tuple(flag for name, flag in supported if name in help_text)
    return _pw_record_flags


def recorder_command(path, target):
    # A broader read-only system library mount here keeps PipeWire plugin loading stable.
    # No home, DBus, display, system /etc, physical devices or other Runtime sockets.
    return box() + seccomp_args() + [*system_libs(),
                    *readonly('/usr/share/pipewire', '/usr/share/pipewire'),
                    *readonly('/usr/bin/pw-record', '/usr/bin/pw-record'),
                    *(readonly(STDBUF_LIB, STDBUF_LIB) if STDBUF_LIB.is_file() else []),
                    *readonly(tool('bash'), '/usr/bin/bash'),
                    *readonly(path / 'pipewire-0', '/run/voice/pipewire-0'),
                    '--setenv', 'XDG_RUNTIME_DIR', '/run/voice',
                    '--setenv', 'PIPEWIRE_RUNTIME_DIR', '/run/voice',
                    *SEAL, '--', '/usr/bin/bash', '-c', RECORD_CONTROL,
                    'voice-capture', str(HOLD_SECONDS + 2), str(STDBUF_LIB) if STDBUF_LIB.is_file() else '',
                    '--remote=pipewire-0',
                    '--media-category=Capture', '--rate=16000', '--channels=1', '--format=s16',
                    '-P', '{ node.dont-reconnect = true node.dont-fallback = true }',
                    '--latency=20ms', *pw_record_flags(),
                    f'--target={target}', '-']


PRLIMIT = '/usr/bin/prlimit'
RECORDER_FILE_LIMIT = MAX_AUDIO + 4 * 1024 * 1024  # 15 min of audio plus margin
ENGINE_FILE_LIMIT = 16 * 1024 * 1024  # transcript, sandbox tmpfs files, Mesa shader cache


def limited(args, max_file_bytes):
    """Cap the size of any file the child writes (also our nameless audio/transcript fds): a broken
    or hostile engine cannot fill the RAM-backed runtime tmpfs. Exceeding it kills the child."""
    # A core limit of 1 is the kernel's mark for "report nothing": with 0, systemd-coredump still logs a crashed
    # program's command line. A hard limit of 0 cannot be raised to 1, so no command line may hold private words.
    core = ['--core=1:1'] if resource.getrlimit(resource.RLIMIT_CORE)[1] != 0 else []
    return [PRLIMIT, f'--fsize={int(max_file_bytes)}', *core, '--', *args]


def spawn(args, *, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL):
    files = []
    try:
        command = []
        for arg in args:
            if isinstance(arg, NamelessFile):
                files.append(os.memfd_create('voice'))
                if os.write(files[-1], arg.data) != len(arg.data):
                    raise OSError('Incomplete nameless file write')
                os.lseek(files[-1], 0, os.SEEK_SET)
                arg = f'{arg.prefix}{files[-1]}'
            command.append(arg)
        return subprocess.Popen(command, stdin=stdin, stdout=stdout, stderr=stderr,
                                cwd='/', env={}, start_new_session=True, pass_fds=files)
    finally:
        for fd in files:
            os.close(fd)


MEMINFO = Path('/proc/meminfo')


def available_memory():
    try:
        return int(re.search(r'^MemAvailable: +([0-9]+) kB$', MEMINFO.read_text(), re.MULTILINE)[1]) * 1024
    except (OSError, ValueError, TypeError):
        return math.inf


ENDING = []  # (pidfd, time) of killed sandboxes; bubblewrap itself is gone long before an engine stuck in the driver


def still_ending(seconds=0):
    """True while a sandbox killed at least that long ago still has a process."""
    for entry in ENDING[:]:
        if select.select([entry[0]], [], [], 0)[0]:
            os.close(entry[0])
            ENDING.remove(entry)
    return any(time.monotonic() - killed >= seconds for _fd, killed in ENDING)


def kill(proc):
    still_ending()  # closes the pidfds of earlier ones, which nothing else does with processor-only recognition
    if proc.poll() is None:
        # In its first milliseconds bubblewrap has not set up --die-with-parent yet, and the sandbox would outlive it.
        # Its child is the first process of the sandbox, which ends with that one. A child started only now is still in
        # the process group (it leaves for a session of its own later), and SIGKILL lets bubblewrap start no other.
        children = ''
        with suppress(OSError):  # each on its own: one that has already ended must not spare the others
            children = Path(f'/proc/{proc.pid}/task/{proc.pid}/children').read_text()
        for child in map(int, children.split()):
            with suppress(OSError):
                os.kill(child, signal.SIGKILL)
                ENDING.append((os.pidfd_open(child), time.monotonic()))
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        raise VoiceError(t('error.stuck')) from None


def wave_header(size):
    return struct.pack('<4sI4s4sIHHIIHH4sI', b'RIFF', 36 + size, b'WAVE', b'fmt ',
                       16, 1, 1, RATE, RATE * 2, 2, 16, b'data', size)


# Levels before recognition: RMS of 100 ms windows (16 bit mono at RATE). QUIET_RMS (-50 dBFS, about the noise of a
# quiet room through a laptop microphone) does not mean there is no speech below it. Without a window reaching it,
# Whisper gets no dictionary hint; a piece with such a window is never judged noise, nor is such a trailing window trimmed.
WINDOW_BYTES = RATE // 10 * 2
QUIET_RMS = 32768 * 10 ** (-50 / 20)


def pcm(block):
    samples = array.array('h')
    samples.frombytes(block[:len(block) // 2 * 2])
    if sys.byteorder != 'little':
        samples.byteswap()
    return samples


def window_rms(block):
    samples = pcm(block)
    return math.sqrt(math.sumprod(samples, samples) / len(samples)) if samples else 0.0


def clean_text(raw, words=None, speech=True):
    """Validated transcript. words (dictionary.Dictionary) replaces heard phrases before the command check, so a
    replacement can never turn the text into a /command for the agent. speech=False for a text that was already
    cleaned once (hand-over to an agent): only symbols are fine there, a dictionary may have written them (% or /)."""
    if len(raw) > MAX_TEXT:
        raise VoiceError(t('error.too_big'))
    try:
        text = raw.decode('utf-8', errors='strict')
    except UnicodeError:
        raise VoiceError(t('error.utf8')) from None
    # Invisible format characters (soft hyphen, zero-width space and joiners, byte order mark, direction marks) are
    # dropped before anything looks at the text, so none can hide a /command or reorder what the user reads.
    text = ''.join(c for c in text.replace('\r\n', '\n') if unicodedata.category(c) != 'Cf')
    if any(unicodedata.category(c) in ('Cc', 'Cs') and c not in '\n\t' for c in text):
        raise VoiceError(t('error.control'))
    text = ' '.join(text.split())
    # Whisper may produce just textual non-speech annotations even without spoken words.
    if not text or (speech and not any(c.isalnum() for c in re.sub(r'\[[^\]]*\]|\([^)]*\)|<[^>]*>', '', text))):
        raise VoiceError(t('error.no_speech'))
    if words is not None:
        text = ' '.join(words.apply(text).split())
    # The first characters the agents read as a command (/ command, ! shell, # memory). A leading \ is none in the
    # sources of Aider (io.py get_input) and OpenCode (prompt.tsx); Claude Code uses \ only before Enter (new line).
    if text.startswith(('/', '!', '#')):
        text = t('prefix.dictation') + text
    if len(text.encode('utf-8')) > MAX_TEXT:  # the finished text, prefix included: the hand-over checks it again
        raise VoiceError(t('error.too_big'))
    return text


def next_cut(fd, start, size):
    """Where the piece from `start` ends: in the quietest 300 ms near its end. None if the rest is the last piece.
    Audio recorded later never moves a cut, so a piece can be recognized while the recording runs."""
    second = RATE * 2
    if size - start <= (PIECE_SECONDS + 2) * second:
        return None
    first = start + (PIECE_SECONDS - CUT_SECONDS) * second
    levels = [window_rms(os.pread(fd, WINDOW_BYTES, 44 + first + i))
              for i in range(0, CUT_SECONDS * second, WINDOW_BYTES)]
    quietest = min(range(1, len(levels) - 1), key=lambda i: sum(levels[i - 1:i + 2]))
    return first + quietest * WINDOW_BYTES + WINDOW_BYTES // 2


def split_at_pauses(fd, size):
    """(start, end) sample byte offsets covering `size` bytes of the recording, each at most PIECE_SECONDS (the last
    one up to 2 s more, so no scrap of a word remains) and cut in the quietest 300 ms near the end of a piece."""
    pieces, start = [], 0
    while (end := next_cut(fd, start, size)) is not None:
        pieces.append((start, end))
        start = end
    pieces.append((start, size))
    return pieces


# A quiet level alone does not mean a piece holds no words: the recognizers understand speech far below QUIET_RMS.
# What tells noise apart is that it stays level. Measured on 30 s pieces, each 2.5 ms block around its own mean (so
# rumble and hum barely count): the loudest 100 ms of hiss or rumble stand at most 2.5 dB above the quiet tenth, of
# speech 3 dB above its noise about 5 dB, of clean speech over 40 dB.
NOISE_BLOCK = RATE // 400
STEADY_RATIO = 10 ** (4 / 20)
SILENT_RMS = 32768 * 10 ** (-85 / 20)  # next to digital silence, whatever its shape; speech at -78 dBFS is understood


def reaches_quiet_rms(fd, start, end):
    return any(window_rms(os.pread(fd, min(WINDOW_BYTES, end - at), 44 + at)) >= QUIET_RMS
               for at in range(start, end, WINDOW_BYTES))


def noise_level(block):
    samples = pcm(block)
    if not samples:
        return 0.0
    energy = 0.0
    for i in range(0, len(samples), NOISE_BLOCK):
        part = samples[i:i + NOISE_BLOCK]
        energy += math.sumprod(part, part) - sum(part) ** 2 / len(part)
    return math.sqrt(max(energy, 0.0) / len(samples))


def only_noise(fd, start, end):
    """A quiet piece holding nothing but steady noise or next to digital silence."""
    levels = []
    for at in range(start, end, WINDOW_BYTES):
        block = os.pread(fd, min(WINDOW_BYTES, end - at), 44 + at)
        if window_rms(block) >= QUIET_RMS:
            return False
        if len(block) >= 2:
            levels.append(noise_level(block))
    levels.sort()
    return not levels or levels[-1] <= max(SILENT_RMS, levels[len(levels) // 10] * STEADY_RATIO)


def trim_trailing_noise(fd, start, end):
    """Long steady hiss can make Parakeet lose quiet words; retain one second without dropping a whole piece."""
    count = 4 * RATE * 2 // WINDOW_BYTES
    if end - start < count * WINDOW_BYTES:
        return end

    def level(at):
        block = os.pread(fd, WINDOW_BYTES, 44 + at)
        return window_rms(block), noise_level(block)

    tail = [level(end - (i + 1) * WINDOW_BYTES) for i in range(count)]
    floor = sorted(value for _, value in tail)[count // 10]
    low, high = floor / STEADY_RATIO, max(SILENT_RMS, floor * STEADY_RATIO)
    cut = end
    while cut - WINDOW_BYTES >= start:
        rms, value = level(cut - WINDOW_BYTES)
        if rms >= QUIET_RMS or not low <= value <= high:
            break
        cut -= WINDOW_BYTES
    if cut - WINDOW_BYTES < start or end - (cut + RATE * 2) < 4 * RATE * 2:
        return end
    # Speech hardly louder than the noise under it looks like that noise, and the walk above cuts into it. So the kept
    # part must stand 6 dB above the floor, or be quieter than the tail in a tenth of its windows: then the tail's noise
    # was not under it. A tenth, so that one dropout does not count.
    kept = sorted(level(at)[1] for at in range(cut - WINDOW_BYTES, start - 1, -WINDOW_BYTES))
    if kept[-1] < max(SILENT_RMS, floor * 2) and kept[len(kept) // 10] >= floor / STEADY_RATIO:
        return end
    return cut + RATE * 2


def annotation_only(raw):
    """A recognizer's note instead of words, such as [BLANK_AUDIO] or (Musik)."""
    return not any(c.isalnum() for c in re.sub(r'\[[^\]]*\]|\([^)]*\)|<[^>]*>', '', raw.decode('utf-8', 'replace')))


PROGRESS = re.compile(rb'whisper_print_progress_callback: progress = {1,3}([0-9]{1,3})%')


class ProgressReader:
    def __init__(self):
        self.pending = b''
        self.value = None

    def feed(self, data):
        lines = (self.pending + data).split(b'\n')
        self.pending = lines.pop()[-128:]
        for line in lines:
            match = PROGRESS.fullmatch(line)
            if match:
                value = int(match[1])
                if 0 <= value <= 100:
                    self.value = max(self.value or 0, value)
        return self.value


class Audio:
    early_on = False  # finished pieces are recognized while recording, one at a time
    early = None  # (language, options) they are recognized with
    early_at = 0  # where the next one starts
    early_piece = early_proc = early_out = None
    early_texts = {}  # (start, end) -> text, in order; start_early() gives the recording its own
    early_whisper = False  # with a Whisper model, which only the graphics card runs beside a recording
    early_failed = False  # an early Whisper piece of this recording failed or hangs: none starts before the stop again
    early_hung = False  # an early Whisper piece hit JOIN_WHISPER_SECONDS: Whisper runs on the processor at the stop
    early_seconds = 0  # the longest an early piece of this recording took
    joined = False  # self.proc is an early engine that was still at work at the stop
    join_seconds = 0  # how long it may go on
    warm_wanted = False  # start an engine at the next step that waits for the first piece after the stop
    warm_proc = warm_out = None
    warm_said = b''
    warm_run = False  # self.proc is that engine
    paused_at = math.inf

    def __init__(self, path):
        self.path = path
        self.wav = anonymous_file(path)
        self.wav.write(wave_header(0))
        self.out = None
        self.proc = None
        self.control = None
        self.diagnostics = None
        self.progress_reader = ProgressReader()
        self.engine_errors = b''  # the start of what the recognizer wrote to stderr
        self.segments = 0
        self.open_segment = False  # a take was started and is neither counted nor dropped yet
        self.offset = 44
        self.level_end = 0
        self.hp_state = (None, 0.0)  # high-pass filter memory (last input, last output)
        self.seen_size = 44
        self.grew_at = 0.0
        self.attempt = None
        self.closed_size = 0
        self.first_data_at = None

    def start(self, target):
        assert self.proc is None and self.out is None
        if not NODE_NAME.fullmatch(target):
            raise VoiceError(t('error.bad_microphone'))
        if self.size >= MAX_AUDIO:
            raise VoiceError(t('error.max_reached', minutes=HOLD_SECONDS // 60))
        self.offset = self.wav.tell()
        self.level_end, self.hp_state = self.offset, (None, 0.0)
        self.started = time.monotonic()
        self.grew_at = self.started
        self.seen_size = self.offset
        self.first_data_at = None
        self.open_segment = True
        try:
            self.diagnostics = anonymous_file(self.path)
            self.proc = spawn(limited(recorder_command(self.path, target), RECORDER_FILE_LIMIT), stdin=subprocess.PIPE,
                              stdout=self.wav, stderr=self.diagnostics)
            self.control = self.proc.stdin
        except BaseException:
            self.close_process()
            raise

    @property
    def size(self):
        if self.wav.closed:
            return self.closed_size  # the preview still shows the length after the transcript closed the file
        return os.fstat(self.wav.fileno()).st_size - 44

    @property
    def size_since_start(self):
        return self.wav.tell() - self.offset

    def frames(self, max_seconds=1.0):
        """(peak dBFS, voice RMS dBFS) for every complete 25 ms frame recorded since the last call.

        pw-record writes in 4096-byte blocks (128 ms, measured), so a fixed 50 ms poll saw no new audio in
        22 of 38 ticks and the meter dropped to silence between blocks. Reading every new frame keeps the
        level continuous; the caller paces them out evenly. The RMS runs through a 100 Hz high-pass, so desk
        rumble and handling noise do not count as voice. Returns None when not recording."""
        if self.proc is None or self.wav.closed:
            return None
        start = max(self.level_end, self.offset, 44)
        end = os.fstat(self.wav.fileno()).st_size
        end -= (end - start) % FRAME_BYTES
        if end - start > max_seconds * RATE * 2:  # long backlog (GUI was busy): only the newest second
            start = end - int(max_seconds * RATE / FRAME_SAMPLES) * FRAME_BYTES
            self.hp_state = (None, 0.0)
        if end <= start:
            return []
        self.level_end = end
        samples = array.array('h', os.pread(self.wav.fileno(), end - start, start))
        x_prev, y_prev = self.hp_state
        if x_prev is None:
            x_prev = samples[0] if samples else 0  # start on the signal, so a DC offset is no first-frame jump
        result = []
        for i in range(0, len(samples), FRAME_SAMPLES):
            frame = samples[i:i + FRAME_SAMPLES]
            peak = max(abs(min(frame)), max(frame)) / 32768
            energy = 0.0
            for value in frame:
                y_prev = HIGHPASS * (y_prev + value - x_prev)
                x_prev = value
                energy += y_prev * y_prev
            rms = math.sqrt(energy / len(frame)) / 32768
            result.append((db(peak), db(rms)))
        self.hp_state = (x_prev, y_prev)
        return result

    def check_capture(self):
        if folder_full(self.wav.fileno()):
            raise VoiceError(t('error.no_space'))  # the recorder cannot write: the reason is not the microphone
        size = os.fstat(self.wav.fileno()).st_size
        now = time.monotonic()
        if size > self.seen_size:
            self.seen_size, self.grew_at = size, now
            if self.first_data_at is None:
                self.first_data_at = now  # slow devices (Bluetooth) need up to seconds for the first samples
        elif size > self.offset and now - self.grew_at > STALL_SECONDS:
            raise VoiceError(t('error.stalled'))
        if self.proc.poll() is not None:
            if bwrap_userns_blocked(self.diagnostics):
                raise VoiceError(t('error.sandbox_userns'))
            diagnostic = b''
            if self.diagnostics:
                self.diagnostics.seek(0)
                diagnostic = self.diagnostics.read(16384)
            raise VoiceError(t(recorder_error(diagnostic) or 'error.recorder_ended'))
        if time.monotonic() - self.started >= HOLD_SECONDS:
            raise VoiceError(t('error.safety_stop', minutes=HOLD_SECONDS // 60))
        if self.size > MAX_AUDIO:
            raise VoiceError(t('error.over_limit', minutes=HOLD_SECONDS // 60))

    def stop(self):
        proc = self.proc
        try:
            self.check_capture()
            elapsed = time.monotonic() - self.started
            if elapsed < 0.25 and not self.size_since_start:
                self.close_process()  # do not start recording after an early key release
                self.wav.truncate(self.offset)
                self.wav.seek(self.offset)
                self.open_segment = False
                return False
            captured_for = time.monotonic() - (self.first_data_at or self.started)
            self.control.close()
            try:
                code = proc.wait(timeout=STOP_SECONDS)
            except subprocess.TimeoutExpired:
                kill(proc)  # slow shutdown under load: the samples written so far are still valid
                code = 0
                if (self.wav.tell() - self.offset) % 2:  # cut inside a sample: drop the half sample
                    self.wav.truncate(self.wav.tell() - 1)
                    self.wav.seek(0, os.SEEK_END)
            added = self.wav.tell() - self.offset
            self.diagnostics.seek(0)
            diagnostic = self.diagnostics.read(16384).lower()
            if bwrap_userns_blocked(diagnostic):
                raise VoiceError(t('error.sandbox_userns'))
            if own := recorder_error(diagnostic):
                raise VoiceError(t(own))
            failed = any(s in diagnostic for s in (b'[e]', b'error', b'failed'))
            # before the first samples (a Bluetooth headset needs up to seconds) nothing was lost: too short, not broken
            if not failed and added == 0 and elapsed < NO_SIGNAL_SECONDS and code in (0, 1, 143):
                self.open_segment = False
                return False
            # pw-cat 1.6.11 sets exit status 1 on intentional termination unless drained.
            if (failed or code not in (0, 1) or added <= 0 or added % 2
                    or added / (RATE * 2) + 0.45 < captured_for):
                raise VoiceError(t('error.incomplete'))
            self.segments += 1
            self.open_segment = False
            return True
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise VoiceError(t('error.stop_failed')) from exc
        finally:
            self.paused_at = time.monotonic()
            if not self.segments and not self.open_segment:  # let go too early: nothing is there to recognize
                self.end_warm()
            self.close_process()

    def keep(self):
        """After a fault: end a running recorder or recognizer and keep every recorded sample, also those of the take
        that failed. True if there is audio to transcribe."""
        self.drop_early()
        try:
            self.close_process()
        except VoiceError:
            # A recognizer that will not end only reads: the recording is complete without it. A recorder may still
            # write into it: go on with a copy it cannot reach.
            if self.open_segment:
                try:
                    self.leave_recorder()
                except OSError:
                    # No room for the copy. The recorder has its SIGKILL and can at most finish a write it is in,
                    # so the file it shares is worth more than none.
                    self.proc = None
        if self.out is not None:
            self.out.close()
            self.out = None
        if self.open_segment:
            self.open_segment = False
            end = min(os.fstat(self.wav.fileno()).st_size, 44 + MAX_AUDIO)
            added = max(0, end - self.offset) // 2 * 2
            self.wav.truncate(self.offset + added)
            self.wav.seek(self.offset + added)
            if added:
                self.segments += 1
        return self.segments > 0

    def leave_recorder(self):
        """Copy what a recorder that will not end has written so far into a new file and let go of it."""
        end = min(os.fstat(self.wav.fileno()).st_size, 44 + MAX_AUDIO)
        rest = memoryview(os.pread(self.wav.fileno(), end, 0))
        copy = anonymous_file(self.path)
        while rest:
            rest = rest[copy.write(rest):]
        self.wav.close()
        self.wav, self.proc = copy, None

    @staticmethod
    def engine_attempt(language, options, words):
        options = dict(options or DEFAULT_ENGINE)
        options.pop('prompt', None)
        if words is not None:
            options['prompt'] = words.prompt()
        return language, options

    def drop_early(self):
        """Stop the engines running beside the recording and discard every early text. The next take starts again from
        the first piece."""
        self.early_on = False
        self.early = None
        self.early_at = 0
        self.early_texts = {}
        self.early_whisper = False
        self.early_seconds = 0
        self.end_early()
        self.end_warm()

    def start_early(self, language, options=None, words=None):
        """Let step_early() recognize finished pieces while recording, with what transcribe() will get."""
        attempt = self.engine_attempt(language, options, words)
        engine, gpu = CATALOG_BY_FILE.get(attempt[1].get('model'), {}).get('engine'), bool(attempt[1].get('gpu'))
        if engine != 'parakeet' and not (engine == 'whisper' and gpu):
            self.drop_early()
            return
        if attempt != self.early:
            self.drop_early()
            self.early = attempt
        self.early_on = True
        self.early_whisper = engine == 'whisper'
        self.warm_wanted = self.warm_proc is None and gpu and not self.early_whisper

    def step_early(self):
        """One short step beside the recorder. A failure here is never shown: transcribe() then does any unfinished
        pieces, or all of them after a Parakeet failure or invalid text."""
        if not self.early_on:
            return
        if self.warm_wanted:
            self.start_warm()
        elif self.warm_proc is not None and (
                self.proc is None and time.monotonic() - self.paused_at > WARM_PAUSE_SECONDS
                or available_memory() < WARM_KEEP_MEMORY):
            self.end_warm()
        try:
            if self.early_proc is not None:
                self.collect_early()
                if self.early_whisper and self.early_proc is not None and available_memory() < WARM_KEEP_MEMORY:
                    self.end_early()  # this piece and the rest of this take wait until the stop or a resumed take
                    self.early_on = False
            elif self.early_piece is not None:
                self.run_early()
            else:
                end = next_cut(self.wav.fileno(), self.early_at, self.size)
                self.early_piece = None if end is None else (self.early_at, end)
        except (VoiceError, OSError):
            self.early_failed = self.early_failed or self.early_whisper
            self.drop_early()

    def run_early(self):
        if still_ending():
            return
        gpu = None
        if self.early_whisper:
            if self.early_failed or available_memory() < WARM_START_MEMORY or (gpu := gpu_device()) is None:
                return
        start, end = self.early_piece
        language, options = self.early
        trimmed_end = end if self.early_whisper else trim_trailing_noise(self.wav.fileno(), start, end)
        data = os.pread(self.wav.fileno(), trimmed_end - start, 44 + start)
        if data.count(0) == len(data) or self.early_whisper and only_noise(self.wav.fileno(), start, end):
            self.early_at, self.early_piece = end, None
            return
        options = self.piece_options(options, self.early_piece)
        # not in the runtime folder: the space there belongs to the recorder
        self.early_out = os.fdopen(os.memfd_create('voice'), 'w+b', buffering=0)
        with os.fdopen(os.memfd_create('voice'), 'w+b', buffering=0) as piece:
            payload = wave_header(len(data)) + data
            if piece.write(payload) != len(payload):
                raise OSError('Incomplete nameless file write')
            recording = reopen(piece.fileno())
        try:
            self.early_proc = spawn(limited(transcriber_command(language, options, gpu=gpu), ENGINE_FILE_LIMIT),
                                    stdin=recording, stdout=self.early_out)
        finally:
            os.close(recording)
        self.early_started = time.monotonic()

    def collect_early(self):
        code = self.early_proc.poll()
        if self.early_whisper and code != 0:
            if code is None and time.monotonic() - self.early_started >= JOIN_WHISPER_SECONDS:
                self.early_failed = self.early_hung = True
                self.end_early()
            elif code is not None:
                self.early_failed = True
            return  # at work or failed: it keeps its place until the stop; a hung one ends at the limit
        if code is None and time.monotonic() - self.early_started < TRANSCRIBE_SECONDS:
            return
        if code != 0:
            self.drop_early()
            return
        heard = self.early_text(self.early_out)
        if heard is None:
            self.early_failed = self.early_failed or self.early_whisper
            self.drop_early()
            return
        self.early_seconds = max(self.early_seconds, time.monotonic() - self.early_started)
        self.early_texts[self.early_piece] = heard
        self.early_at = self.early_piece[1]
        self.end_early()

    def early_text(self, out):
        """None if it is too long, not UTF-8, or for Parakeet lacks its final newline."""
        out.seek(0)
        heard = out.read(MAX_TEXT + 1)
        try:
            heard.decode('utf-8', errors='strict')
        except UnicodeError:
            return None
        if len(heard) > MAX_TEXT:
            return None
        return heard if self.early_whisper or heard.endswith(b'\n') else None

    def end_early(self):
        proc, self.early_proc, self.early_piece = self.early_proc, None, None
        if proc is not None:
            try:
                kill(proc)
            except VoiceError:
                self.early_on = False  # it only reads its own copy, but never start a second one beside it
                self.early_texts = {}
        if self.early_out is not None:
            self.early_out.close()
            self.early_out = None

    def start_warm(self):
        if still_ending():
            return
        self.warm_wanted = False
        options, gpu = self.early[1], gpu_device()
        if gpu is None or available_memory() < WARM_START_MEMORY:
            return
        try:
            self.warm_out = os.fdopen(os.memfd_create('voice'), 'w+b', buffering=0)
            command = parakeet_command(options['threads'], MODELS / options['model'], gpu, warm_up=True)
            self.warm_proc = spawn(limited(command, ENGINE_FILE_LIMIT), stdin=subprocess.PIPE, stdout=self.warm_out,
                                   stderr=subprocess.PIPE)
            fcntl.fcntl(self.warm_proc.stdin.fileno(), fcntl.F_SETPIPE_SZ, WARM_PIPE_BYTES)
            os.set_blocking(self.warm_proc.stdin.fileno(), False)
            os.set_blocking(self.warm_proc.stderr.fileno(), False)
        except OSError:
            self.end_warm()

    def warm_ready(self):
        try:
            self.warm_said += os.read(self.warm_proc.stderr.fileno(), 65536)
        except BlockingIOError:
            pass
        return WARM_READY in self.warm_said

    def end_warm(self):
        self.warm_wanted, self.warm_said = False, b''
        proc, self.warm_proc = self.warm_proc, None
        if proc is not None:
            try:
                kill(proc)
            except VoiceError:
                pass  # it only reads a copy, and nobody waits for it
            proc.stdin.close()
            proc.stderr.close()
        if self.warm_out is not None:
            self.warm_out.close()
            self.warm_out = None

    def use_warm(self):
        """Give the waiting engine the next piece. False if there is none, it is not ready or it was started with
        other settings; it is gone then."""
        proc = self.warm_proc
        try:
            if proc is None or self.early != self.attempt or not self.warm_ready():
                return False
            start, end = self.pieces[self.piece]
            end = trim_trailing_noise(self.wav.fileno(), start, end)
            data = wave_header(end - start) + os.pread(self.wav.fileno(), end - start, 44 + start)
            if os.write(proc.stdin.fileno(), data) != len(data):
                return False
            proc.stdin.close()
            self.proc, self.out, self.warm_proc, self.warm_out = proc, self.warm_out, None, None
            return True
        except OSError:
            return False
        finally:
            self.end_warm()

    def warm_text(self):
        """What the engine started early heard, without the line of its warm-up. None if a line is missing: it skips
        audio it cannot read and still reports success."""
        self.out.seek(0)
        lines = self.out.read(MAX_TEXT + 1).split(b'\n')
        return lines[1] if len(lines) == 3 and not lines[2] else None

    def transcribe(self, language, options=None, words=None):
        """words: dictionary.Dictionary, its hint goes to Whisper and its replacements onto the transcript."""
        assert self.proc is None and self.out is None
        if self.size > RECORDER_FILE_LIMIT - 44 or not self.size or not self.segments:
            raise VoiceError(t('error.invalid_audio'))
        self.early_on = False
        if self.early_proc is not None and (
                self.early_proc.poll() is not None
                or self.early_whisper and time.monotonic() - self.early_started >= JOIN_WHISPER_SECONDS):
            self.collect_early()
        self.wav.seek(44)
        heard = any(window_rms(block) for block in iter(lambda: self.wav.read(WINDOW_BYTES), b''))
        self.wav.seek(0, os.SEEK_END)  # a later take is appended at the end, never over the recording
        if not heard:
            raise SilentRecording(t('error.silent'))
        os.pwrite(self.wav.fileno(), wave_header(self.size), 0)
        self.words = words
        self.attempt = language, options = self.engine_attempt(language, options, words)
        pieces = split_at_pauses(self.wav.fileno(), self.size)
        self.quiet_skipped = False
        if len(pieces) > 1:
            kept, non_silent, quiet_skipped = [], [], False
            for start, end in pieces:
                silent = not any(any(os.pread(self.wav.fileno(), min(WINDOW_BYTES, end - at), 44 + at))
                                 for at in range(start, end, WINDOW_BYTES))
                if silent:
                    continue
                non_silent.append((start, end))
                if CATALOG_BY_FILE.get(options['model'], {}).get('engine') == 'whisper' and only_noise(self.wav.fileno(), start, end):
                    quiet_skipped = True
                    continue
                kept.append((start, end))
            pieces, self.quiet_skipped = (kept, quiet_skipped) if kept else (non_silent, False)
        self.pieces, self.piece, self.texts = pieces, 0, []
        self.use_early()
        if self.early_hung and CATALOG_BY_FILE.get(options.get('model'), {}).get('engine') == 'whisper':
            self.attempt = (language, {**options, 'gpu': False})  # the card hung while recording
        self.joined = self.join_early()
        if not self.joined:
            self.end_early()
            if self.piece < len(self.pieces):
                self.run_engine()

    def use_early(self):
        """Take over the early texts if they are those of the first pieces, recognized the way they would be now.
        They are all of them if only silence follows."""
        early = list(self.early_texts)
        if self.early != self.attempt or early != self.pieces[:len(early)]:
            self.early_texts = {}
            return
        for piece in early:
            self.add_text(self.early_texts[piece])
            self.piece += 1

    def join_early(self):
        """Let the engine still at work on the next piece finish it. False if there is none or it was started with other
        settings."""
        if (self.early_proc is None or self.early != self.attempt
                or self.pieces[self.piece:self.piece + 1] != [self.early_piece]):
            return False
        self.proc, self.out = self.early_proc, self.early_out
        self.early_proc = self.early_out = self.early_piece = None
        self.warm_run = False
        self.progress_reader = ProgressReader()
        on_gpu = self.attempt[1].get('gpu') and gpu_device() is not None
        self.join_seconds = max(JOIN_GPU_SECONDS if on_gpu else JOIN_CPU_SECONDS, self.early_seconds)
        self.started = time.monotonic()
        if self.early_whisper:
            self.join_seconds = self.early_started + JOIN_WHISPER_SECONDS - self.started
        return True

    def add_text(self, heard):
        if not annotation_only(heard):
            self.texts.append(heard.strip())

    def piece_options(self, options=None, piece=None):
        options = self.attempt[1] if options is None else options
        piece = self.pieces[self.piece] if piece is None else piece
        # Whisper tends to write a prompt out as the transcript when it hears almost nothing: no hint then. Each piece
        # is judged by itself, and self.attempt keeps the hint for the others.
        if options.get('prompt') and not reaches_quiet_rms(self.wav.fileno(), *piece):
            return {**options, 'prompt': None}
        return options

    def run_engine(self):
        self.joined = False
        self.progress_reader = ProgressReader()
        self.engine_errors = b''
        self.started = time.monotonic()
        self.warm_run = self.use_warm()
        if self.warm_run:
            return
        language, options = self.attempt[0], self.piece_options(self.attempt[1], self.pieces[self.piece])
        if options.get('gpu') and still_ending(STOP_SECONDS):
            options = {**options, 'gpu': False}  # the graphics driver holds on to an engine: not a second one there
        self.out = anonymous_file(self.path)
        recording = self.open_piece()
        try:
            self.proc = spawn(limited(transcriber_command(language, options), ENGINE_FILE_LIMIT), stdin=recording,
                              stdout=self.out, stderr=subprocess.PIPE)
        finally:
            os.close(recording)
        os.set_blocking(self.proc.stderr.fileno(), False)
        # The recording stays open until a validated transcript exists, so a failed GPU run can be
        # repeated on the CPU instead of losing the dictation.

    def open_piece(self):
        """A read-only view with its own offset on what the engine hears next: the whole recording, or one piece of it
        in its own nameless file. The engine can never change the audio a CPU retry transcribes again."""
        source = self.wav
        start, end = self.pieces[self.piece]
        if CATALOG_BY_FILE.get(self.attempt[1]['model'], {}).get('engine') == 'parakeet':
            end = trim_trailing_noise(self.wav.fileno(), start, end)
        if (start, end) != (0, self.size):
            source = anonymous_file(self.path)
        try:
            if source is not self.wav:
                data = wave_header(end - start) + os.pread(self.wav.fileno(), end - start, 44 + start)
                if source.write(data) != len(data):  # unbuffered: a nearly full folder takes only a part
                    raise VoiceError(t('error.no_space'))
            return reopen(source.fileno())
        finally:
            if source is not self.wav:
                source.close()

    def progress(self):
        if self.proc is None:
            return None
        chunk = b''
        try:  # a full pipe holds the recognizer up: take all of it, but never more than 1 MiB in one go
            while (not self.joined and len(chunk) < 1 << 20
                   and (part := os.read(self.proc.stderr.fileno(), 65536))):
                chunk += part
        except BlockingIOError:
            pass
        if len(self.engine_errors) < 4096:
            self.engine_errors += chunk
        value = self.progress_reader.feed(chunk)
        if len(self.pieces) > 1:
            return (100 * self.piece + (value or 0)) // len(self.pieces)
        return value

    def transcript(self):
        if self.proc is None:  # every piece was recognized while recording
            return self.finished_text(b' '.join(self.texts))
        code = self.proc.poll()
        heard = None
        if self.joined and (code is not None or time.monotonic() - self.started >= self.join_seconds):
            heard = self.early_text(self.out) if code == 0 else None
            if heard is None:
                if self.early_whisper:
                    self.early_failed = True
                    if code is None:
                        self.early_hung = True
                        self.attempt = (self.attempt[0], {**self.attempt[1], 'gpu': False})  # the card hangs
                with suppress(VoiceError):
                    self.close_process()  # it only reads its own copy
                self.next_engine()
                return None
        if self.joined and code is None and available_memory() < WARM_KEEP_MEMORY:
            self.end_warm()
        if self.warm_run and (code is not None or time.monotonic() - self.started >= WARM_ANSWER_SECONDS):
            heard = self.warm_text() if code == 0 else None
            if heard is None:
                if code is None:
                    self.attempt = (self.attempt[0], {**self.attempt[1], 'gpu': False})
                self.next_engine()
                return None
        if code is None:
            if time.monotonic() - self.started >= TRANSCRIBE_SECONDS:
                raise VoiceError(t('error.timeout'))
            return None
        failed = code != 0
        if heard is None and not failed:
            self.out.seek(0)
            heard = self.out.read(MAX_TEXT + 1)
            # parakeet-cli exits 0 even if it skipped or broke off the audio: only its closing newline says it finished.
            model = (self.attempt or (None, {}))[1].get('model')
            failed = CATALOG_BY_FILE.get(model, {}).get('engine') == 'parakeet' and len(heard) <= MAX_TEXT and not heard.endswith(b'\n')
        if (failed or not os.fstat(self.out.fileno()).st_size) and folder_full(self.wav.fileno()):
            raise VoiceError(t('error.no_space'))
        if failed:
            self.progress()  # what it wrote since the last look
            if bwrap_userns_blocked(self.engine_errors):
                raise VoiceError(t('error.sandbox_userns'))  # the CPU retry would fail the same way
            language, options = self.attempt or (None, {})
            if options.get('gpu'):
                # Graphics driver or Vulkan failed (e.g. after a Mesa update): retry once on the CPU.
                self.attempt = (language, {**options, 'gpu': False})
                self.next_engine()
                return None
            raise VoiceError(t('error.engine'))
        if len(self.pieces) > 1:
            self.add_text(heard)
            if self.piece + 1 < len(self.pieces):
                self.piece += 1
                self.next_engine()
                return None
            heard = b' '.join(self.texts)
        return self.finished_text(heard)

    def finished_text(self, heard):
        text = clean_text(heard, getattr(self, 'words', None))
        self.close()
        return text

    def next_engine(self):
        self.close_process()
        self.out.close()
        self.out = None
        self.run_engine()

    def close_process(self):
        try:
            if self.proc is not None:
                proc, self.proc = self.proc, None
                try:
                    kill(proc)
                except VoiceError:
                    if self.open_segment:
                        self.proc = proc  # a recorder that will not end may still write: keep() must know
                    raise
                finally:
                    if proc.stderr is not None:
                        proc.stderr.close()
        finally:
            if self.control is not None:
                self.control.close()
                self.control = None
            if self.diagnostics is not None:
                self.diagnostics.close()
                self.diagnostics = None

    def close(self):
        self.drop_early()
        try:
            self.close_process()
        finally:
            if not self.wav.closed:
                self.closed_size = os.fstat(self.wav.fileno()).st_size - 44
            self.wav.close()
            if self.out is not None:
                self.out.close()


def disable_core_dumps():
    # 1 byte, not 0: no core is written, and the sandboxed programs can still be marked "report nothing" (limited()).
    hard = resource.getrlimit(resource.RLIMIT_CORE)[1]
    limit = 0 if hard == 0 else 1
    resource.setrlimit(resource.RLIMIT_CORE, (limit, limit))
    # Not dumpable: with ptrace_scope=0, other programs of the same user could otherwise read
    # Whisptastic's memory and its nameless audio files via /proc/PID/fd.
    import ctypes
    if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE = 4
        raise OSError(ctypes.get_errno(), 'prctl(PR_SET_DUMPABLE) failed')


def harden_process():
    os.umask(0o077)
    disable_core_dumps()
    os.chdir('/')


if sys.platform == 'darwin':
    macos.replace(sys.modules[__name__])
