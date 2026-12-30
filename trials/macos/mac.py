# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""macOS trial: stands in for the Linux-only calls so the unchanged relay, editor adapter and window run on a Mac.

apply() must run before bridge, relay or voice are imported: they take these functions from backend by name.
Each replacement is one entry of the work a macOS port would need.
"""
import ctypes
import os
from pathlib import Path
import resource
import select
import stat
import subprocess
import sys
import tempfile
import termios
import threading
import time

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO))
PT_DENY_ATTACH = 31


def pipe2(flags):
    ends = os.pipe()
    for end in ends:
        os.set_inheritable(end, False)
        if flags & os.O_NONBLOCK:
            os.set_blocking(end, False)
    return ends


def pidfd_open(pid, flags=0):
    """A descriptor that becomes readable when pid exits: a kqueue watching it."""
    queue = select.kqueue()
    try:
        queue.control([select.kevent(pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD,
                                     fflags=select.KQ_NOTE_EXIT)], 0)
        return os.dup(queue.fileno())
    finally:
        queue.close()


def apply_os():
    if sys.platform != 'darwin':
        raise SystemExit('This trial layer is for macOS only.')
    if not hasattr(os, 'pipe2'):
        os.pipe2 = pipe2
    if not hasattr(os, 'pidfd_open'):
        os.pidfd_open = pidfd_open
    if not hasattr(os, 'sched_getaffinity'):
        os.sched_getaffinity = lambda _pid: set(range(os.cpu_count()))
    if not hasattr(termios, 'TIOCSCTTY'):
        termios.TIOCSCTTY = 0x20007461  # sys/ttycom.h


def runtime_dir():
    """Linux insists on a tmpfs. macOS has none, so only the owner and mode are checked: files here are on disk."""
    path = Path(os.environ.get('XDG_RUNTIME_DIR', '/')).resolve()
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise backend.VoiceError('No private runtime folder.')
    return path


def anonymous_file(path):
    """No O_TMPFILE: the file has a name for a moment before it is unlinked."""
    fd, name = tempfile.mkstemp(dir=path)
    os.unlink(name)
    return os.fdopen(fd, 'w+b', buffering=0)


def disable_core_dumps():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    ctypes.CDLL(None).ptrace(PT_DENY_ATTACH, 0, None, 0)


def limited(args, max_file_bytes):
    """prlimit --fsize: the shell's ulimit counts in 1024-byte blocks."""
    return ['/bin/bash', '-c', 'ulimit -f "$1"; shift; exec "$@"', 'limit', str(int(max_file_bytes) // 1024), *args]


def sandbox(program, *args, params=()):
    defines = [item for pair in (('PROGRAM', program), *params) for item in ('-D', f'{pair[0]}={pair[1]}')]
    return ['/usr/bin/sandbox-exec', *defines, '-f', str(HERE / 'engine.sb'), str(program), *args]


def recorder_command(_path, _target):
    return ['/usr/bin/sandbox-exec', '-D', f'HOME={Path.home()}', '-f', str(HERE / 'recorder.sb'),
            str(Path.home() / 'bin/recorder')]


def transcriber_command(_language, options):
    """Parakeet only, the default model. The sandbox takes the engine folder and the model, nothing else to read."""
    engine = (backend.WHISPER).resolve()
    program = engine / 'build/bin/parakeet-cli'
    model = (backend.MODELS / options['model']).resolve()
    gpu = [] if options.get('gpu') and os.environ.get('TRIAL_GPU') != '0' else ['-ng']
    return sandbox(program, '-m', str(model), '-f', '-', *gpu, '-t', backend.threads_for(options['threads']),
                   params=(('ENGINE', engine), ('MODEL', model)))


def run_engine(audio):
    """No /proc: the recording cannot be reopened with its own read offset, so the engine gets it through a pipe."""
    language, options = audio.attempt
    audio.out = backend.anonymous_file(audio.path)
    audio.progress_reader = backend.ProgressReader()
    data = os.pread(audio.wav.fileno(), os.fstat(audio.wav.fileno()).st_size, 0)
    audio.wav.seek(0, os.SEEK_END)
    audio.proc = backend.spawn(backend.limited(backend.transcriber_command(language, options), backend.ENGINE_FILE_LIMIT),
                               stdin=subprocess.PIPE, stdout=audio.out, stderr=subprocess.PIPE)

    def feed(pipe):
        try:
            pipe.write(data)
            pipe.close()
        except OSError:
            pass  # the engine ended early; its exit status says so

    threading.Thread(target=feed, args=(audio.proc.stdin,), daemon=True).start()
    os.set_blocking(audio.proc.stderr.fileno(), False)
    audio.started = time.monotonic()


def children(pids):
    found = []
    for pid in pids if isinstance(pids, list) else [pids]:
        out = subprocess.run(['/usr/bin/pgrep', '-P', str(pid)], capture_output=True, text=True).stdout
        found += [int(line) for line in out.split()]
    return found


def apply():
    global backend
    apply_os()
    import backend
    backend.runtime_dir = runtime_dir
    backend.anonymous_file = anonymous_file
    backend.disable_core_dumps = disable_core_dumps
    backend.limited = limited
    backend.recorder_command = recorder_command
    backend.transcriber_command = transcriber_command
    backend.Audio.run_engine = run_engine
    microphone = backend.Microphone('mac-default', 'Default input (CoreAudio)', 'other', 1)
    backend.audio_inventory = lambda: backend.AudioInventory([microphone], 'mac-default')
    return backend
