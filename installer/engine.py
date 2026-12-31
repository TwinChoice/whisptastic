# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The speech engine: whisper.cpp at one pinned commit, built here into its own versioned folder (CPU and, if possible,
Vulkan), used only after a successful, verified build. The build log and the long-step lines belong to it."""
import os
import re
import shutil
import subprocess
import tempfile
import time

from .base import call, disp, must, output, put_out, run, say, which
from .manifest import file_sha256, kept
from .ui import ui

CPU_FILES = [
    'build/bin/parakeet-cli', 'build/bin/whisper-cli',
    'build/bin/libparakeet.so.1', 'build/bin/libwhisper.so.1',
    'build/bin/libggml.so.0', 'build/bin/libggml-cpu.so.0', 'build/bin/libggml-base.so.0',
]
VULKAN_FILES = [
    'build-vulkan/bin/libggml-vulkan.so.0',
    'build-vulkan/bin/parakeet-cli', 'build-vulkan/bin/whisper-cli',
]


def engine_name():
    return f'whisper.cpp-{run.WHISPER_TAG}-{run.WHISPER_COMMIT[:12]}'


def whisper_dir():
    return f'{run.ENGINE_ROOT}/{engine_name()}'


class Log:
    def __init__(self):
        self.ready = False
        self.offset = 0
        self.began = 0.0

    def init(self):
        if self.ready:
            return
        os.makedirs(run.ENGINE_ROOT, exist_ok=True)
        path = run.BUILD_LOG
        if os.path.islink(path):
            ui.fail(f'{disp(path)} is a symlink; refusing to write to it. Remove the link, then run {run.RERUN} again')
        elif os.path.exists(path) and not os.path.isfile(path):
            ui.fail(f'{disp(path)} is not a regular file; refusing to write to it. Remove or rename it, then run '
                    f'{run.RERUN} again')
        with open(path, 'wb'):
            pass
        os.chmod(path, 0o600)
        self.ready = True

    def begin(self, label, mode, watch_file='', expected=0, plain=''):
        self.init()
        ui.substep = label
        with open(run.BUILD_LOG, 'ab') as log:
            log.write(f'\n=== {label} ===\n'.encode())
        self.offset = os.path.getsize(run.BUILD_LOG)
        self.began = time.monotonic()
        if ui.live:
            ui.start_progress(label, mode, watch_file, expected, self.offset)
        elif plain:
            say(f'  ...   {disp(plain)}')

    def show_tail(self):
        if not os.path.isfile(run.BUILD_LOG):
            return
        with open(run.BUILD_LOG, 'rb') as log:
            log.seek(self.offset)
            lines = log.read().splitlines()[-20:]
            if not lines:
                log.seek(0)
                lines = log.read().splitlines()[-20:]
        for line in lines:
            print(f'        {line.decode("utf-8", "replace")}', file=__import__('sys').stderr, flush=True)
        if lines:
            print(f'        {ui.E_DIM}log: {disp(run.BUILD_LOG)}{ui.E_RST}', file=__import__('sys').stderr, flush=True)

    def run(self, *command, before=None):
        """The command's output goes into the build log; a failed one shows its end."""
        with open(run.BUILD_LOG, 'ab') as log:
            status = call(*command, stdout=log, stderr=log) if command else 1
        if status:
            ui.stop_progress()
            if ui.live:
                put_out('\r\033[K')
            ui.substep = ''
            self.show_tail()
        return status

    def done(self, message, show_time=True):
        message = disp(message)
        ui.stop_progress()
        seconds = int(time.monotonic() - self.began)
        ui.substep = ''
        took = f'{seconds // 60}:{seconds % 60:02d}'
        if ui.live:
            line = f'\r\033[K  {ui.OK}ok{ui.RST}    {message}'
            if show_time:
                line += ' ' * max(58 - len(f'  ok    {message}'), 2) + f'{ui.DIM}{took}{ui.RST}'
            say(line)
        else:
            say(f'  ok    {message}' + (f' ({took})' if show_time else ''))


log = Log()


def write_stamp(folder):
    handle, tmp = tempfile.mkstemp(prefix='.whisptastic-build.tmp.', dir=folder)
    kept.temporary.append(tmp)
    files = list(CPU_FILES)
    if os.path.isfile(f'{folder}/{VULKAN_FILES[0]}'):
        files += VULKAN_FILES
    with os.fdopen(handle, 'wb') as stamp:
        stamp.write(f'# whisptastic-engine commit={run.WHISPER_COMMIT}\n'.encode())
        stamp.flush()
        must('sha256sum', '--', *files, cwd=folder, stdout=stamp)
    os.chmod(tmp, 0o600)
    must('sync', '-f', '--', tmp)  # the whole filesystem: a stamp that outlives its files blocks every later run
    must('mv', '-f', '--', tmp, f'{folder}/.whisptastic-build.sha256')


def artifact(folder, rel):
    full = f'{folder}/{rel}'
    if not os.path.isfile(full) or not os.path.isdir(folder):
        return False
    return os.path.realpath(full).startswith(os.path.realpath(folder) + os.sep)


def stamp_lines(folder):
    try:
        with open(f'{folder}/.whisptastic-build.sha256', 'rb') as stamp:
            return stamp.read().split(b'\n')
    except OSError:
        return []


def listed(lines, rel):
    pattern = re.compile(rb'[0-9a-f]{64}  ' + re.escape(rel.encode()))
    return any(pattern.fullmatch(line) for line in lines)


def verified(folder):
    if not (os.path.isdir(folder) and not os.path.islink(folder) and os.path.isdir(f'{folder}/.git')):
        return False
    stamp = f'{folder}/.whisptastic-build.sha256'
    if not os.path.isfile(stamp) or os.path.islink(stamp):
        return False
    lines = stamp_lines(folder)
    if f'# whisptastic-engine commit={run.WHISPER_COMMIT}'.encode() not in lines:
        return False
    status, commit = output('git', '-C', folder, 'rev-parse', 'HEAD^{commit}')
    if status or commit != run.WHISPER_COMMIT:
        return False
    status, changed = output('git', '-C', folder, 'status', '--porcelain', '--', ':!build', ':!build-vulkan',
                             ':!.whisptastic-build.sha256', ':!/.build-vulkan.tmp.*', ':!/.whisptastic-build.tmp.*')
    if status or changed:
        return False
    if not all(artifact(folder, rel) and listed(lines, rel) for rel in CPU_FILES):
        return False
    checks = b''.join(line + b'\n' for line in lines if line and not line.startswith(b'#'))
    return call('sha256sum', '-c', '--status', '-', cwd=folder, input=checks, stderr=subprocess.DEVNULL) == 0


def has_vulkan(folder):
    lines = stamp_lines(folder)
    return bool(lines) and all(artifact(folder, rel) and listed(lines, rel) for rel in VULKAN_FILES)


def switch_current():
    os.makedirs(run.ENGINE_ROOT, exist_ok=True)
    remove(f'{run.ENGINE_ROOT}/', '.current.tmp.')
    tmp = f'{run.ENGINE_ROOT}/.current.tmp.{os.getpid()}'
    must('ln', '-s', '--', engine_name(), tmp)
    must('mv', '-Tf', '--', tmp, run.ENGINE_CURRENT)
    run.switched = True


def remove(folder, prefix):
    """What an interrupted earlier run left in folder under names with this prefix."""
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        if name.startswith(prefix):
            path = os.path.join(folder, name)
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path)
            else:
                os.unlink(path)


def clone(dest):
    """Retries transient network drops and aborts stalled clones."""
    status = 0
    for attempt in (1, 2, 3):
        if attempt > 1:
            shutil.rmtree(dest, ignore_errors=True)
            os.makedirs(dest, exist_ok=True)
            time.sleep(attempt - 1)
        with open(run.BUILD_LOG, 'ab') as out:
            status = call('git', 'clone', '-c', 'advice.detachedHead=false', '-c', 'http.lowSpeedLimit=1000', '-c',
                          'http.lowSpeedTime=30', '--quiet', '--depth', '1', '--branch', run.WHISPER_TAG,
                          'https://github.com/ggml-org/whisper.cpp.git', dest, stdout=out, stderr=out)
        if not status:
            break
    return status


def jobs():
    return str(len(os.sched_getaffinity(0)))


def build_vulkan(source, build):
    log.begin('GPU build (Vulkan)', 'log', plain='GPU build (Vulkan) started')
    fix = f'Fix what it shows, such as a missing package or a full disk, then run {run.RERUN} again'
    if log.run('cmake', '-S', source, '-B', build, '-DGGML_VULKAN=ON', '-DCMAKE_BUILD_TYPE=Release',
               '-DWHISPER_BUILD_TESTS=OFF'):
        ui.fail(f'GPU build (Vulkan) configure failed (see {run.BUILD_LOG}). {fix}')
    if log.run('cmake', '--build', build, '--target', 'whisper-cli', 'parakeet-cli', '-j', jobs()):
        ui.fail(f'GPU build (Vulkan) failed (see {run.BUILD_LOG}). {fix}')
    for rel in VULKAN_FILES:
        name = rel[len('build-vulkan/'):]
        if not os.path.isfile(f'{build}/{name}'):
            ui.fail(f'Vulkan build incomplete: missing {name} (see {run.BUILD_LOG}). Run {run.RERUN} again; if it '
                    'happens again, report it on GitHub')
    log.done('GPU build (Vulkan) done')


def stage(start_prefetch):
    """Stage 3. start_prefetch begins the download of the default model while the engine builds."""
    folder = whisper_dir()
    vulkan_deps = run.VULKAN_DEPS
    if verified(folder):
        # interrupted earlier GPU build, stamp write, or engine link switch
        if not run.CHECK:
            remove(folder, '.build-vulkan.tmp.')
            remove(folder, '.whisptastic-build.tmp.')
            remove(run.ENGINE_ROOT, '.current.tmp.')
        ui.ok(f'whisper.cpp {run.WHISPER_TAG} verified (commit {run.WHISPER_COMMIT[:12]})')
        current = run.ENGINE_CURRENT
        if not os.path.islink(current) or os.readlink(current) != engine_name():
            if run.CHECK:
                ui.todo(f'engine current link does not point to {engine_name()}')
                ui.stage.first_open = 'switch engine link'
            else:
                switch_current()
                ui.ok(f'switched {current} -> {engine_name()}')
        else:
            ui.ok(f'CPU build active ({current})')
        if has_vulkan(folder):
            ui.ok('GPU build (Vulkan) active')
        elif not vulkan_deps:
            ui.detail('No Vulkan build, Whisptastic runs on the CPU')
        elif run.CHECK:
            ui.todo('GPU build (Vulkan) missing (dependencies are there)')
        else:
            build = tempfile.mkdtemp(prefix='.build-vulkan.tmp.', dir=folder)
            kept.temporary.append(build)
            build_vulkan(folder, build)
            run.switched = True
            shutil.rmtree(f'{folder}/build-vulkan', ignore_errors=True)
            must('mv', '--', build, f'{folder}/build-vulkan')
            write_stamp(folder)
    elif run.CHECK:
        if not ui.conflicts:
            parts = 'CPU + GPU' if vulkan_deps else 'CPU'
            ui.todo(f'whisper.cpp {run.WHISPER_TAG} not built yet ({parts}, several minutes)')
            ui.stage.first_open = f'build whisper.cpp {run.WHISPER_TAG}'
    else:
        build_engine(folder, start_prefetch)


def build_engine(folder, start_prefetch):
    os.makedirs(run.ENGINE_ROOT, exist_ok=True)
    remove(run.ENGINE_ROOT, f'.staging-{run.WHISPER_TAG}.')  # interrupted earlier build attempts
    stage_dir = tempfile.mkdtemp(prefix=f'.staging-{run.WHISPER_TAG}.', dir=run.ENGINE_ROOT)
    kept.temporary.append(stage_dir)
    log.begin('Source download', 'spin')
    if clone(stage_dir):
        log.run()
        ui.fail(f'whisper.cpp {run.WHISPER_TAG} clone failed (see {run.BUILD_LOG}). Check your connection to github.com, '
                f'then run {run.RERUN} again')
    status, tag = output('git', '-C', stage_dir, 'describe', '--tags')
    tag = 'unknown' if status else tag
    status, commit = output('git', '-C', stage_dir, 'rev-parse', 'HEAD^{commit}')
    commit = 'unknown' if status else commit
    if commit != run.WHISPER_COMMIT:
        ui.fail(f'whisper.cpp tag {run.WHISPER_TAG} resolved to {tag} ({commit}), expected {run.WHISPER_COMMIT}. Stopping before '
                f'building. Run {run.RERUN} again; if it happens again, report it on GitHub under Security > Report a '
                'vulnerability.')
    status, changed = output('git', '-C', stage_dir, 'status', '--porcelain')
    if status or changed:
        ui.fail(f'Fresh whisper.cpp checkout is not clean. Stopping before building. Run {run.RERUN} again; if it happens '
                'again, report it on GitHub.')
    log.done(f'source {tag} downloaded, commit {run.WHISPER_COMMIT[:12]} verified', show_time=False)
    start_prefetch()
    log.begin('CPU build', 'log', plain='CPU build started')
    fix = f'Fix what it shows, such as a missing package or a full disk, then run {run.RERUN} again'
    if log.run('cmake', '-S', stage_dir, '-B', f'{stage_dir}/build', '-DCMAKE_BUILD_TYPE=Release',
               '-DWHISPER_BUILD_TESTS=OFF'):
        ui.fail(f'CPU configure failed (see {run.BUILD_LOG}). {fix}')
    if log.run('cmake', '--build', f'{stage_dir}/build', '--target', 'whisper-cli', 'parakeet-cli', '-j', jobs()):
        ui.fail(f'CPU build failed (see {run.BUILD_LOG}). {fix}')
    for rel in CPU_FILES:
        if not os.path.isfile(f'{stage_dir}/{rel}'):
            ui.fail(f'CPU build incomplete: missing {rel} (see {run.BUILD_LOG}). Run {run.RERUN} again; if it happens '
                    'again, report it on GitHub')
    log.done('CPU build done')
    if run.VULKAN_DEPS:
        build_vulkan(stage_dir, f'{stage_dir}/build-vulkan')
    else:
        ui.detail('No Vulkan build, Whisptastic runs on the CPU')
    write_stamp(stage_dir)
    if not verified(stage_dir):
        ui.fail('Engine build verification failed; previous installation left untouched. Check for a full disk, then run '
                f'{run.RERUN} again.')
    must('mv', '--', stage_dir, folder)
    switch_current()
    ui.ok(f'switched {run.ENGINE_CURRENT} -> {engine_name()}')
