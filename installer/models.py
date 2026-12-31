# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The speech models: downloads that survive a dropped connection or a stopped run, checked against models.json before
they appear under their name. A writer keeps its descriptor through chmod and rename, so every change of a download's
name holds a Linux read lease, and nothing is copied across filesystems."""
import ctypes
import fcntl
import os
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .base import call, catch_signals, complain, disp, join_comma, output, put_out, run, signals_wait, size_of, waiting
from .engine import log
from .manifest import kept
from .ui import ui

LEASE = r'''
import fcntl, os, signal, stat, subprocess, sys

action, src, *args = sys.argv[1:]
# A waiting writer may already have passed the permission check before chmod. Even a parent
# ignoring SIGIO must not let us publish after the kernel asks us to release the lease.
signal.signal(signal.SIGIO, lambda *_: os._exit(3))

def lease(path, optional=False):
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            sys.exit(3)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if optional:
            return None
        sys.exit(3)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        sys.exit(3)
    try:
        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_RDLCK)
    except OSError:
        sys.exit(3)
    return fd

def require_same(fd, path):
    if fcntl.fcntl(fd, fcntl.F_GETLEASE) != fcntl.F_RDLCK:
        sys.exit(3)
    if not os.path.samestat(os.fstat(fd), os.lstat(path)):
        sys.exit(4 if action == "publish" else 3)

def rename_new(fd, src, dest):
    # No lease on a missing name: even a last-moment symlink must win over the installer.
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    at_fdcwd, rename_noreplace = -100, 1
    require_same(fd, src)
    if libc.renameat2(at_fdcwd, os.fsencode(src), at_fdcwd, os.fsencode(dest), rename_noreplace):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))

try:
    fd = lease(src, action in ("check", "remove"))
    if fd is None or action == "check":
        sys.exit(0)
    if src.endswith(".bin"):
        lease(src + ".http", optional=True)
    elif src.endswith(".bin.http"):
        lease(src[:-5], optional=True)
    if action == "remove":
        require_same(fd, src)
        os.unlink(src)
        sys.exit(0)
    dest = args[0]
    links = os.fstat(fd).st_nlink
    if not links:
        sys.exit(3)
    if links != 1:
        sys.exit(1)
    if action == "publish":
        os.fchmod(fd, 0o444)
        require_same(fd, src)
        # A lease prevents writes, not unlink. Check and flush the original inode, never a replacement.
        pinned = f"/proc/self/fd/{fd}"
        if (os.fstat(fd).st_size != int(args[1]) or
                subprocess.check_output(["sha256sum", "--", pinned], pass_fds=(fd,)).split()[0].decode() != args[2]):
            require_same(fd, src)
            os.unlink(src)
            sys.exit(2)
        subprocess.run(["sync", "--", pinned], pass_fds=(fd,), check=True)
    # Only an existing saved partial may be replaced, and only while it is still the file we leased.
    previous = lease(dest, optional=True) if action == "move" and dest.endswith(".part") else None
    if previous is None:
        rename_new(fd, src, dest)
    else:
        require_same(fd, src)
        require_same(previous, dest)
        os.replace(src, dest)
except FileExistsError:
    sys.exit(4)
except FileNotFoundError:
    sys.exit(0 if action == "remove" else 3)
except (OSError, subprocess.CalledProcessError):
    sys.exit(1)
'''


def download_file(*args):
    """check, remove, move or publish one download under a lease. 1: failed. 2: corrupt bytes discarded. 3: busy.
    4: a name changed, leave it alone."""
    return call('/usr/bin/python3', '-I', '-B', '-c', LEASE, *args)


def idle(path):
    return not os.path.exists(path) or download_file('check', path) == 0


def remove_download(path):
    return 0 if not os.path.exists(path) else download_file('remove', path)


def existing_dir(path):
    """The folder itself or the nearest one above it that exists."""
    while not os.path.isdir(path):
        path = os.path.dirname(path) or '/'
    return path


def file_of(model):
    return run.MODELS[model]['file']


def bytes_of(model):
    return run.MODELS[model]['bytes']


def regular(path):
    return os.path.isfile(path) and not os.path.islink(path)


def find_partial(model):
    """The largest saved file on the disk of the models, or ''."""
    try:
        disk = os.stat(existing_dir(run.MODELS_DIR)).st_dev
    except OSError:
        return ''
    best, found = 0, ''
    for folder in run.PARTIAL_DIRS:
        path = f'{folder}/{model}.part'
        if not (os.path.isdir(folder) and not os.path.islink(folder) and regular(path)):
            continue
        info = os.stat(path)
        if info.st_dev != disk:
            continue
        size = stat_size(path)  # a process here too: the download job takes its signals at these calls
        if best < size <= bytes_of(model) and idle(path):
            best, found = size, path
    return found


def leftovers():
    """The download folders of earlier runs."""
    try:
        names = os.listdir(run.MODELS_DIR)
    except OSError:
        return []
    return sorted(f'{run.MODELS_DIR}/{name}' for name in names if name.startswith('.download.'))


# A surviving writer could change bytes after verification. Require our exact destination, catalog URL and open status
# file, not just a path in a curl argument. A pidfd keeps the signal from reaching a reused process ID.
def stop_orphaned_downloads():
    if run.lock_fd is None or not run.locked:
        return
    urls = {model['file']: model['url'] for model in run.MODELS.values()}
    root = Path(run.MODELS_DIR)
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if (proc / 'comm').read_bytes() != b'curl\n':
                continue
            fd = os.pidfd_open(int(proc.name))
        except OSError:
            continue
        try:
            args = os.fsdecode((proc / 'cmdline').read_bytes()).rstrip('\0').split('\0')
            if len(args) < 4 or args[-3] != '-o':
                continue
            path = Path(args[-2])
            status = Path(str(path) + '.http')
            if (path.parent.parent != root or not path.parent.name.startswith('.download.')
                    or path.parent.is_symlink() or urls.get(path.name) != args[-1]
                    or status.is_symlink() or not (proc / 'fd/1').samefile(status)):
                continue
            signal.pidfd_send_signal(fd, signal.SIGKILL)
            if not select.select([fd], [], [], 5)[0]:
                ui.fail('Could not stop the previous model download. Wait for it to finish, then run '
                        f'{run.RERUN} again')
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        finally:
            os.close(fd)


def estimate():
    """(bytes still to download, whether a download is still being written)."""
    total, busy = 0, False
    for model in run.MODEL_IDS:
        if model not in run.WANTED_SET:
            continue
        size = bytes_of(model)
        places = (f'{run.MODELS_DIR}/{file_of(model)}', f'{run.LEGACY_WHISPER}/models/{file_of(model)}')
        if any(regular(path) and size_of(path) == size for path in places):
            continue
        saved = 0
        partial = find_partial(model)
        if partial:
            saved = size_of(partial)
        for folder in leftovers():
            part = f'{folder}/{file_of(model)}'
            if not (regular(part) and not os.path.islink(folder)):
                continue
            have = size_of(part)
            if not saved < have <= size:
                continue
            if idle(part) and idle(f'{part}.http'):
                saved = have
            else:
                busy = True
        total += size - saved
    return total, busy


class Stopped(BaseException):
    """The download job was told to end."""


def stat_size(path):
    """0 if there is none. By the stat command, so the download job has a process to wait for, and a signal a point to
    arrive at, between curl's end and what follows."""
    status, text = output('stat', '-c', '%s', '--', path)
    return 0 if status else int(text)


def fetch(model, path, job=False):
    """Resumes drops and stalls, retries transient outages, falls back if Range fails. Returns curl's status."""
    expect, have = bytes_of(model), 0
    if regular(path):
        have = stat_size(path)
        if have == expect:
            return 0  # put_model checks the completed partial under its lease
        if have > expect:
            if remove_download(path):
                return 23
            have = 0
    transient, range_fallback, status = 0, False, 0
    for attempt in range(1, 6):
        # -q must come first so ~/.curlrc cannot alter flags or write headers; --max-filesize counts per connection.
        # No limit on the whole time: a slow line may need long, only a line that stands still counts as dropped.
        # Omit curl --retry because curl < 8.17 discards downloaded bytes on stall retries; this loop retries instead.
        command = ['curl', '-q', '-sSL', '--fail', '--proto', '=https', '--proto-redir', '=https',
                   '--connect-timeout', '15', '--speed-limit', '1024', '--speed-time', '30',
                   '-w', '%{http_code}', '--max-filesize', str(expect - have)]
        if not range_fallback:
            command += ['-C', '-']
        command += ['-o', path, run.MODELS[model]['url']]
        with open(f'{path}.http', 'wb') as answer:
            errors = subprocess.DEVNULL if job else open(run.BUILD_LOG, 'ab')
            try:
                with signals_wait():
                    child = subprocess.Popen(command, stdout=answer, stderr=errors)
                    if job:
                        downloads.transfer = child
                        if waiting['signal']:  # stopped while curl was starting
                            child.kill()
                    status = child.wait()
            except OSError:
                status = 127
            finally:
                if not job:
                    errors.close()
        code = ''
        if os.path.isfile(f'{path}.http'):
            with open(f'{path}.http', 'rb') as answer:
                code = answer.readline().decode('ascii', 'replace').strip()
            if remove_download(f'{path}.http'):
                return 23
        status = status if status >= 0 else 128 - status
        size = stat_size(path)
        if size == expect:
            return 0
        # The last failure must leave the file for the next run, including a drop during a byte-zero retry.
        if attempt == 5:
            break
        if have > 0 and not range_fallback and status in (33, 63):
            if remove_download(path):
                return 23
            have, range_fallback = 0, True
            continue
        if status in (18, 28, 56, 92) and have < size < expect:
            if range_fallback:
                # Without -C -, curl always fetches from byte 0, so --max-filesize must stay the full size.
                if remove_download(path):
                    return 23
                have = 0
            else:
                have = size
            transient = 0
            continue
        # Not 28 here: a line that stood still for 30 s without a byte would hold up setup for minutes.
        if (status in (6, 7, 18, 35, 52, 56, 92)
                or (status == 22 and code in ('408', '429', '500', '502', '503', '504'))) and transient < 2:
            transient += 1
            time.sleep(transient)
            continue
        break
    return status  # 0 with the wrong size goes to put_model, which discards it


def intact(model, path):
    """Size and SHA-256 as in models.json."""
    if not (os.access(path, os.R_OK) and os.stat(path).st_size == bytes_of(model)):
        return False
    status, text = output('sha256sum', '--', path)
    return not status and text.lstrip('\\').split(' ')[0] == run.MODELS[model]['sha256']


def put_model(model, part, path):
    return download_file('publish', part, path, str(bytes_of(model)), run.MODELS[model]['sha256'])


def save_partial(model, src):
    """Keeps a part of a download for the next run. 0: done. 1: could not. 3: busy."""
    if not regular(src):
        return 0
    try:
        size = os.stat(src).st_size
    except OSError:
        return 3
    if size == 0 or size > bytes_of(model):
        return remove_download(src)
    busy = False
    for folder in run.PARTIAL_DIRS:
        if os.path.islink(os.path.dirname(folder)) or os.path.islink(folder):
            continue
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError:
            continue
        if not os.access(folder, os.W_OK | os.X_OK):
            continue
        path = f'{folder}/{model}.part'
        if os.path.islink(path) or (os.path.exists(path) and not os.path.isfile(path)):
            continue
        status = download_file('move', src, path)
        if not status:
            return 0
        busy |= status in (3, 4)
    return 3 if busy else 1


def rmdir_quietly(path):
    try:
        os.rmdir(path)
    except OSError:
        pass


def finish_download(model, path):
    """If permissions changed mid-transfer, the download folder itself is the recovery copy. It is never removed."""
    if not (idle(path) and idle(f'{path}.http')):
        return
    status = save_partial(model, path)
    if status == 3:
        return
    if status:
        complain(f'  Kept {model} in {disp(os.path.dirname(path))}. Check permissions and free space, then run '
                 f'{run.RERUN} again.')
    remove_download(f'{path}.http')
    rmdir_quietly(os.path.dirname(path))


def load_partial(model, dest, job=False):
    """Takes a saved part up again into dest. True if dest now holds it."""
    path = find_partial(model)
    if not path:
        return False
    status = download_file('move', path, dest)
    if status == 3:  # the partial disappeared or acquired a writer after find_partial
        return False
    if status == 4:
        if job:
            os._exit(4)
        ui.fail(f'Cannot resume {path} because {dest} appeared during setup. Inspect it, then run {run.RERUN} again.')
    broken = bool(status)
    if not broken:
        try:
            broken = os.lstat(dest).st_nlink != 1
            if not broken:
                os.chmod(dest, 0o600)
        except OSError:
            broken = True
    if broken:
        ui.fail(f'Cannot resume {path}. Check its permissions and hard links, then run {run.RERUN} again')
    rmdir_quietly(os.path.dirname(path))
    return True


def drop_partial(model):
    for folder in run.PARTIAL_DIRS:
        path = f'{folder}/{model}.part'
        if not (os.path.isdir(folder) and not os.path.islink(folder) and os.access(folder, os.W_OK)
                and not os.path.islink(path)):
            continue
        if remove_download(path):
            continue
        rmdir_quietly(folder)


def clear_downloads():
    """A killed download may be the largest surviving copy. Unrelated files even inside a staging folder stay."""
    left = leftovers()
    if not left:
        return
    stop_orphaned_downloads()
    for folder in left:
        if not (os.path.isdir(folder) and not os.path.islink(folder)):
            continue
        for model in run.MODEL_IDS:
            path = f'{folder}/{file_of(model)}'
            if not (idle(path) and idle(f'{path}.http')):
                continue
            if regular(path):
                partial = find_partial(model)
                have = size_of(partial) if partial else 0
                if not os.path.exists(f'{run.MODELS_DIR}/{file_of(model)}') and size_of(path) > have:
                    status = save_partial(model, path)
                    if status == 3:
                        continue
                    if status:
                        ui.fail(f'Cannot save {path}. Check for other writers, permissions and free space, then run '
                                f'{run.RERUN} again')
                else:
                    status = remove_download(path)
                    if status == 3:
                        continue
                    if status:
                        ui.fail(f'Cannot remove {path}. Restore permissions and run {run.RERUN} again')
            remove_download(f'{path}.http')
        rmdir_quietly(folder)


def prepare_storage():
    os.makedirs(run.MODELS_DIR, exist_ok=True)
    # Only a private, closed file distinguishes unavailable leases from a busy download.
    try:
        handle, probe = tempfile.mkstemp(prefix='.lease.', dir=run.MODELS_DIR)
    except OSError:
        ui.fail(f'Cannot write to {run.MODELS_DIR}. Check permissions and free space, then run {run.RERUN} again')
    os.close(handle)
    kept.temporary.append(probe)
    status = download_file('check', probe)
    if os.path.exists(probe):
        os.unlink(probe)
    kept.temporary.remove(probe)
    if status:
        ui.fail(f'{run.MODELS_DIR} needs Linux read leases to install models safely. Use a local filesystem with leases '
                f'enabled, then run {run.RERUN} again.')


class Downloads:
    """The default model loading while the engine builds, and the download of stage 4 now running."""

    def __init__(self):
        self.pid = 0
        self.file = self.target = self.state = ''
        self.transfer = None  # in the job: its curl
        self.active = None  # (model, path)

    def start(self):
        """The job checks and moves the file itself, so a finished model outlives a failed build. save_partial keeps
        the bytes of a dropped connection for stage 4."""
        model = run.REQUIRED_MODEL
        folder = f'{run.MODELS_DIR}/.download.build.{os.getpid()}'
        path = f'{run.MODELS_DIR}/{file_of(model)}'
        legacy = f'{run.LEGACY_WHISPER}/models/{file_of(model)}'
        if os.path.lexists(path) or (regular(legacy) and intact(model, legacy)):
            return
        prepare_storage()
        clear_downloads()
        try:
            os.mkdir(folder)
        except OSError:
            return
        self.state = tempfile.mkdtemp(prefix=f'.staging-{run.WHISPER_TAG}.', dir=run.ENGINE_ROOT)
        kept.temporary.append(self.state)
        self.file, self.target = f'{folder}/{file_of(model)}', path
        sys.stdout.flush()
        sys.stderr.flush()
        blocked = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM, signal.SIGHUP})
        self.pid = os.fork()
        if self.pid:
            signal.pthread_sigmask(signal.SIG_SETMASK, blocked)
            return
        status = 1
        try:
            status = self.job(model, folder, path, blocked)
        except SystemExit as error:
            status = error.code if isinstance(error.code, int) else 1
        finally:
            os._exit(status)

    def job(self, model, folder, path, blocked):
        def end(*_):
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            signal.signal(signal.SIGHUP, signal.SIG_IGN)
            if not waiting['commands']:
                raise Stopped
            # As in a shell, the running command ends first, or a finished model could stay unpublished. A transfer
            # may run for hours, so curl alone is ended.
            waiting['signal'] = signal.SIGTERM
            if self.transfer and self.transfer.returncode is None:
                self.transfer.kill()

        # Ctrl+C reaches no background job, so on an interrupt the parent ends this one with SIGTERM. A closed terminal
        # sends SIGHUP as well.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, end)  # the parent's stop, always
        catch_signals((signal.SIGHUP,), end)
        try:
            signal.pthread_sigmask(signal.SIG_SETMASK, blocked)
            if run.lock_fd is not None:
                os.close(run.lock_fd)  # an orphaned download cannot block reruns after SIGKILL
            null = os.open(os.devnull, os.O_RDWR)
            for stream in (0, 1, 2):
                os.dup2(null, stream)
            # Only the lock holder saves a partial (in stage 4 or cleanup). An orphan must not race the next run.
            resumed = load_partial(model, self.file, job=True)
            while True:
                os.mkdir(f'{self.state}/fetching')
                if fetch(model, self.file, job=True):
                    return 1
                os.rmdir(f'{self.state}/fetching')
                status = put_model(model, self.file, path)
                if not status:
                    os.rmdir(folder)
                    return 0
                if status != 2:
                    return 4 if status == 4 else 1
                if not resumed:
                    break
                resumed = False
            rmdir_quietly(folder)
            return 1
        except Stopped:
            return 1

    def running(self):
        if not self.pid:
            return False
        return os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None

    def wait(self):
        status = os.waitstatus_to_exitcode(os.waitpid(self.pid, 0)[1])
        self.pid = 0
        return status

    def stop(self):
        if not self.pid:
            return
        try:
            os.kill(self.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        # The limit is long because the job may be writing a finished model to disk.
        for _ in range(1200):
            if not self.running():
                self.wait()
                return
            time.sleep(0.05)

    def cleanup(self):
        self.stop()
        if self.file:
            # Two signals can mask the job's exit status. Only a transfer between resume and verification hands its
            # file back: either name check may have found someone else's file instead.
            if os.path.isdir(f'{self.state}/fetching'):
                finish_download(run.REQUIRED_MODEL, self.file)
            else:
                rmdir_quietly(os.path.dirname(self.file))
            self.file = ''
        if self.active:
            finish_download(*self.active)
            self.active = None


downloads = Downloads()


def stage():
    """Stage 4."""
    model_bytes_known = run.MODELS
    if downloads.pid:
        if downloads.running():
            log.begin(f'Downloading {run.REQUIRED_MODEL}', 'file', downloads.file, bytes_of(run.REQUIRED_MODEL),
                      f'{run.REQUIRED_MODEL}: still downloading')
        status = downloads.wait()
        ui.stop_progress()
        ui.substep = ''
        if ui.live:
            put_out('\r\033[K')
        if status == 4:
            ui.fail(f'{run.REQUIRED_MODEL}: a model path changed during setup. Inspect {run.MODELS_DIR}, then run '
                    f'{run.RERUN} again.')
        elif status == 0:
            run.switched = True
        else:
            ui.info(f'{run.REQUIRED_MODEL}: background download failed, trying again')
    legacy_optional, missing = [], []
    if not run.CHECK:
        clear_downloads()
    downloads.file = ''
    for model in run.MODEL_IDS:
        name = file_of(model)
        megabytes = (model_bytes_known[model]['bytes'] + 500000) // 1000000
        path = f'{run.MODELS_DIR}/{name}'
        legacy = f'{run.LEGACY_WHISPER}/models/{name}'
        wanted = model in run.WANTED_SET
        if regular(path):
            if not os.access(path, os.R_OK):
                ui.fail(f'{model}: {path} cannot be read. Give yourself read access to it, then run {run.RERUN} again')
            if intact(model, path):
                ui.ok(f'{model} (SHA256 verified)')
                if not run.CHECK:
                    drop_partial(model)
            else:
                ui.fail(f'{model}: checksum or size wrong in {path}. Do not use the file; inspect or remove it and rerun '
                        f'{run.RERUN}')
        elif os.path.islink(path):
            ui.fail(f'{path} is a symlink; refusing to overwrite or use it. Remove the link, then run {run.RERUN} again')
        elif os.path.exists(path):
            ui.fail(f'{path} exists and is not a regular file; refusing to overwrite or use it. Move or remove it '
                    f'yourself, then run {run.RERUN} again')
        elif regular(legacy) and intact(model, legacy):
            if not run.CHECK:
                copy_legacy(model, legacy, path, megabytes)
            elif wanted:
                ui.todo(f'{model}: copy verified file from {run.LEGACY_WHISPER}')
                if ui.stage.todos == 1:
                    ui.stage.first_open = f'copy {model}'
            else:
                legacy_optional.append(model)
        elif not wanted:
            missing.append(model)
        elif run.CHECK:
            ui.todo(f'{model} missing (~{megabytes} MB download on install)')
            if ui.stage.todos == 1:
                ui.stage.first_open = f'download {model}'
        else:
            download(model, path, megabytes)
    if legacy_optional:
        ui.detail(f'also in {run.LEGACY_WHISPER}: {join_comma(legacy_optional)}')
    if missing:
        ui.detail(f'not installed: {join_comma(missing)} (--model <id>)')


def new_folder():
    return tempfile.mkdtemp(prefix='.download.', dir=run.MODELS_DIR)


def copy_legacy(model, legacy, path, megabytes):
    prepare_storage()
    folder = new_folder()
    part = f'{folder}/{file_of(model)}'
    downloads.active = (model, part)
    log.begin(f'Copying {model}', 'file', part, bytes_of(model),
              f'{model}: copying {megabytes} MB from {run.LEGACY_WHISPER}')
    if log.run('cp', '--', legacy, part):
        remove_download(part)
        ui.fail(f'{model}: copy from {legacy} failed (see {run.BUILD_LOG}). Check the free disk space, then run '
                f'{run.RERUN} again')
    status = put_model(model, part, path)
    if status:
        if status == 4:
            downloads.active = None
        ui.fail(f'{model}: cannot install the copy from {legacy}. Check for other writers, permissions and free space, '
                f'then run {run.RERUN} again')
    downloads.active = None
    drop_partial(model)
    run.switched = True
    os.rmdir(folder)
    log.done(f'{model} copied and verified (original kept)')


def download(model, path, megabytes):
    # Untrusted download: own empty directory on the same file system (so the final rename is atomic), size and SHA-256
    # verified before the file appears under its real name.
    prepare_storage()
    folder = new_folder()
    part = f'{folder}/{file_of(model)}'
    resumed = load_partial(model, part)
    # Until resume finishes the name might belong to someone else. A moved partial is recoverable in the folder.
    downloads.active = (model, part)
    log.begin(f'Downloading {model}', 'file', part, bytes_of(model), f'{model}: downloading ~{megabytes} MB')
    while True:
        if fetch(model, part):
            log.run()  # shows the end of the log
            ui.fail(f'{model}: download failed (see {run.BUILD_LOG}). Check your internet connection, then run '
                    f'{run.RERUN} again.')
        status = put_model(model, part, path)
        if not status:
            break
        if status == 4:
            downloads.active = None
        if status != 2:
            ui.fail(f'{model}: cannot install the model. Check for other writers, permissions and free space, then run '
                    f'{run.RERUN} again.')
        if not resumed:
            drop_partial(model)
            ui.fail(f'{model}: size or checksum wrong, download discarded. Run {run.RERUN} again; if it happens again, '
                    'report it on GitHub.')
        resumed = False  # retry a corrupt saved prefix only once, from byte zero
    downloads.active = None
    drop_partial(model)
    run.switched = True
    os.rmdir(folder)
    log.done(f'{model} downloaded and verified')
