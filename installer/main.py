# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""One run of the installer: what is checked before anything changes, then the eight stages. An error or a signal puts
the earlier version back and removes what was only half done."""
import hashlib
import os
import re
import signal
import stat
import sys

from . import agents, engine, models, opening, program, releases, system
from . import base
from .base import call, complain, disp, join_comma, output, run, say, stop, which
from .catalog import load as load_catalog
from .check import blocked_write_paths, fresh_copy, installed_files
from .manifest import (FILE_SHA, check_manifest_usable, check_put_target, desktop_entry, extension, hash_files,
                       is_pre_manifest_install, kept, manifest)
from .shell_rc import FISH_BLOCK, shell
from .ui import ui


def init():
    run.FILES_COMPARED = False  # until then only the install command finds out what else is in its way
    run.switched = run.install_done = False
    run.lock_fd = None
    run.locked = False
    run.own_modules_trusted = True
    run.MODELS, run.MODEL_IDS, run.REQUIRED_MODEL = {}, [], ''
    run.WANTED_SET = set()
    run.removed_commands = []
    run.changed_paths = []
    run.previous_release = ''
    run.THIS_VERSION = run.INSTALLED_VERSION = run.THIS_COMMIT = run.THIS_LABEL = ''


def versions():
    def first_line(path):
        # By head, a process of its own: the file check comes after it, and the tests change the file list at this call.
        status, text = output('head', '-n', '1', '--', path)
        return '' if status else text

    run.THIS_VERSION = ''.join(first_line(f'{run.HERE}/VERSION').split()) or 'unknown'
    if os.path.exists(f'{run.HERE}/.git') and which('git'):
        env = {**os.environ, 'GIT_OPTIONAL_LOCKS': '0'}
        status, commit = output('git', '-C', run.HERE, 'log', '-1', '--abbrev=7', '--format=%h of %cs', env=env)
        if not status and commit:
            run.THIS_COMMIT = commit
            if output('git', '-C', run.HERE, 'status', '--porcelain', env=env)[1]:
                run.THIS_COMMIT += ', with changed files'
    elif os.path.isfile(f'{run.HERE}/COMMIT') and os.access(f'{run.HERE}/COMMIT', os.R_OK):
        run.THIS_COMMIT = first_line(f'{run.HERE}/COMMIT').rstrip('\n')
    run.THIS_LABEL = run.THIS_VERSION + (f' (commit {run.THIS_COMMIT})' if run.THIS_COMMIT else '')
    installed = f'{run.TARGET}/VERSION'
    if os.path.isfile(installed) and not os.path.islink(installed):
        version = ''.join(first_line(installed).split())
        if re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?', version):
            run.INSTALLED_VERSION = version


def check_readable():
    """The files of this folder that are installed, and read on the way. Listing the models reads only the catalog's."""
    files = [*program.PROGRAM_FILES, *[f'bin/{name}' for name in program.PROGRAM_BINS]]
    if run.LIST_MODELS or run.IN_TARGET:
        files = ['i18n.py', 'backend.py', 'models.json']
    for name in files:
        path = f'{run.HERE}/{name}'
        if os.path.isfile(path) and not os.access(path, os.R_OK):
            stop(f'{path} cannot be read. Nothing was modified. Give yourself read access to it, then run {run.RERUN} '
                 'again.')


def choose_models():
    wanted = []
    for model in run.WANTED:
        if not model or model not in run.MODELS:
            stop(f'Unknown model: {model} (see {run.BASE_RERUN} --list-models)', 2)
        if model not in wanted:
            wanted.append(model)
    run.WANTED = wanted
    run.WANTED_SET = set(wanted) | ({run.REQUIRED_MODEL} if run.REQUIRED_MODEL else set())


def list_models():
    for model in run.MODEL_IDS:
        entry = run.MODELS[model]
        state = 'not installed'
        if os.path.isfile(f'{run.MODELS_DIR}/{entry["file"]}'):
            state = 'installed'
        elif os.path.isfile(f'{run.LEGACY_WHISPER}/models/{entry["file"]}'):
            state = 'installed (legacy)'
        if model == run.REQUIRED_MODEL:
            state += ', default'
        say(f'  {model:<18} {entry["bytes"] // 1000000:5d} MB  {state}')
    say(f'\nInstall: {run.BASE_RERUN} --model <id>')


RUNTIME_ROOT = '/run/user'  # where logind keeps each user's XDG_RUNTIME_DIR


def private_dir(path):
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and (info.st_mode & 0o077) == 0


def lock_path():
    """A private 0600 lock file in a 0700 folder owned by this user, so another user cannot hold the lock."""
    # Without XDG_RUNTIME_DIR (cron, su) the usual folder: a run that has the variable locks there.
    for runtime in (os.environ.get('XDG_RUNTIME_DIR', ''), f'{RUNTIME_ROOT}/{os.getuid()}'):
        if runtime and private_dir(runtime):
            tag = hashlib.sha256(os.fsencode(os.path.realpath(run.HOME))).hexdigest()[:16]
            return f'{runtime}/whisptastic-install-{tag}.lock'
    if not os.path.lexists(run.STATE_DIR):
        os.makedirs(run.STATE_DIR, mode=0o700, exist_ok=True)
    if not os.path.islink(run.STATE_DIR) and os.path.isdir(run.STATE_DIR):
        try:
            os.chmod(run.STATE_DIR, 0o700)
        except OSError:
            pass
    if not private_dir(run.STATE_DIR):
        stop(f'{run.STATE_DIR} is not a private directory, stopping.')
    return f'{run.STATE_DIR}/install.lock'


def lock():
    """One installer at a time, or two interleave their files."""
    if run.CHECK or not which('flock'):
        return
    path = lock_path()
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        os.close(fd)
        stop(f'{path} is not a private lock file, stopping.')
    os.fchmod(fd, 0o600)
    run.lock_fd = fd
    status = call('flock', '-n', '-E', '75', str(run.lock_fd), pass_fds=(run.lock_fd,))
    if status == 75:
        stop(f'Another Whisptastic install is running. Wait for it to finish, then run {run.RERUN} again.')
    if status:
        raise SystemExit(status)
    run.locked = True


def unlock():
    if run.lock_fd is not None:
        os.close(run.lock_fd)
        run.lock_fd = None


def is_fresh_install():
    from .legacy import is_recognized_old_target
    paths = (run.TARGET, run.ENGINE_CURRENT, run.MODELS_DIR, f'{run.HOME}/.local/bin/whisptastic')
    return not any(os.path.lexists(path) for path in paths) and not is_recognized_old_target()


def shell_only():
    """--no-shell-integration: one stage, needing neither this folder's files nor the model catalog."""
    ui.stages = [('Shell', 'Shell integration')]
    ui.step()
    shell.probe()
    if not run.CHECK:
        from .check import Blocked
        blocked = Blocked()
        blocked.directory(True, run.STATE_DIR)
        blocked.file(True, run.ANSWER_FILE)
        if blocked.paths:
            ui.fail(f'{blocked.paths[0]} {blocked.reasons[0]}, then run {run.RERUN} again')
    shell.apply()
    # An empty manifest would keep the next update from taking over the files of an install that has none.
    if os.path.exists(run.MANIFEST):
        manifest.save()
    if not run.CHECK:  # turning it off answers the question a later install would ask
        os.makedirs(run.STATE_DIR, exist_ok=True)
        with open(run.ANSWER_FILE, 'w', encoding='utf-8') as file:
            file.write('no\n')
    ui.close_stage()
    if run.CHECK or ui.todos:
        say(f'\n{ui.H}Summary{ui.RST}')
        if ui.todos:
            note = ui.stage.first_open
            say(f'  1 {"Shell":<16} {ui.TODO}{ui.todos:2d} open{ui.RST}' + (f'   {note}' if note else ''))
        else:
            say(f'  1 {"Shell":<16}   {ui.OK}ok{ui.RST}')
    if run.CHECK and ui.todos:
        say(f'{ui.TODO}{ui.todos} open item(s).{ui.RST}')
        raise SystemExit(1)
    if ui.todos:
        say(f'{ui.todos} open items (see TODO above).')


def header(fresh):
    default_mb = (models.bytes_of(run.REQUIRED_MODEL) + 500000) // 1000000
    run.default_mb = default_mb
    if run.CHECK:
        say(f'{ui.H}Whisptastic {run.THIS_LABEL} installer {ui.sep} check only, changes nothing{ui.RST}')
        here = run.THIS_VERSION
        if fresh:
            say(f'Not installed yet (fresh first install) {ui.sep} this folder: {here}')
        elif run.INSTALLED_VERSION == here:
            say(f'Installed: {run.INSTALLED_VERSION} {ui.sep} this folder: {here}')
        elif run.INSTALLED_VERSION:
            say(f'Installed: {run.INSTALLED_VERSION} {ui.sep} this folder: {here} {ui.sep} update available')
        else:
            say(f'Installed: partial or unknown version {ui.sep} this folder: {here}')
        engine_text = f'whisper.cpp {run.WHISPER_TAG}, built here for CPU' + (' and GPU' if run.VULKAN_DEPS else '')
        extra = [model for model in run.WANTED if model != run.REQUIRED_MODEL]
        also = f' (+ {join_comma(extra)})' if extra else ''
        say(f'\n{ui.H}What gets installed{ui.RST}')
        say(f'  Speech engine  {engine_text}')
        say(f'  Model          {run.REQUIRED_MODEL}, ~{default_mb} MB default model{also}, SHA256-checked')
        say(f'  Program        {run.program_total} files in ~/.local/share/whisptastic')
        say(f'  Commands       whisptastic + {len(program.LAUNCHERS) - 1} agent launchers in ~/.local/bin')
        say('  Menu entry     Whisptastic, with icon')
        say('Needs: x86_64 Linux (Wayland + PipeWire), git, system Python (/usr/bin/python3),')
        say('       C++ build tools and internet on first run.')
        return
    kind = 'update'
    if fresh:
        kind = 'first install'
    elif run.INSTALLED_VERSION == run.THIS_VERSION:
        kind = 'repair'
    elif run.INSTALLED_VERSION:
        kind = f'update from {run.INSTALLED_VERSION}'
    say(f'{ui.H}Whisptastic {run.THIS_LABEL} installer {ui.sep} {kind}{ui.RST}')
    # What takes time: an engine build and model downloads.
    build = ''
    whisper = engine.whisper_dir()
    if which('git') and which('sha256sum') and engine.verified(whisper):
        if run.VULKAN_DEPS and not engine.has_vulkan(whisper):
            build = 'the GPU speech engine'
    elif not os.path.lexists(whisper):
        build = 'the speech engine'
    run.download_bytes, run.download_busy = models.estimate()
    megabytes = (run.download_bytes + 500000) // 1000000
    if build and run.download_bytes:
        say(f'Builds {build} and downloads {megabytes} MB. Takes several minutes.')
    elif build:
        say(f'Builds {build}. Takes several minutes.')
    elif run.download_bytes:
        say(f'Downloads {megabytes} MB.')
    say(f'Program folder: {disp(run.TARGET)}\n')


def free_kb(path):
    _, text = output('df', '-Pk', '--', path)
    lines = text.split('\n')
    fields = lines[1].split() if len(lines) > 1 else []
    return int(fields[3]) if len(fields) > 3 and fields[3].isdigit() else None


def check_space():
    free = free_kb(run.HOME)
    if free is not None and free < 2048:
        ui.fail(f'less than 2 MB free in your home folder; free some space and run {run.RERUN} again. Nothing was '
                'modified.')
    if not run.download_bytes or ui.conflicts:
        return
    # The estimate excludes open files. Only a confirmed orphan can release bytes for this run.
    if run.download_busy:
        models.stop_orphaned_downloads()
        run.download_bytes, run.download_busy = models.estimate()
    disk = models.existing_dir(run.MODELS_DIR)  # may be on another disk than the home folder
    free = free_kb(disk)
    if free is not None:
        need = (run.download_bytes + 1023) // 1024 + 2048
        if free < need:
            ui.fail(f'not enough free space in {disp(disk)}: need at least {(need + 1023) // 1024} MB for the model '
                    f'download, only {free // 1024} MB free. Free some space and run {run.RERUN} again. Nothing was '
                    'modified.')


def unreadable_inside(folder):
    for root, directories, files in os.walk(folder):
        for name in [None, *directories, *files]:
            path = root if name is None else os.path.join(root, name)
            if not os.path.islink(path) and not os.access(path, os.R_OK):
                return path
    return ''


def check_engine_folder():
    whisper = engine.whisper_dir()
    if not os.path.lexists(whisper) or engine.verified(whisper):
        return
    unreadable = unreadable_inside(whisper)
    if unreadable:
        ui.conflict(f'{unreadable} cannot be read, so the engine could not be checked and was left untouched. Give '
                    f'yourself read access to it or move {whisper} aside, then run {run.RERUN} again')
    else:
        ui.conflict(f'{whisper} exists with unexpected or modified contents and was left untouched. Inspect or move it '
                    f'aside before rerunning {run.RERUN}')


def check_targets(changed_files):
    home, here = run.HOME, run.HERE

    def read(path):
        with open(path, 'rb') as file:
            return file.read()

    if not run.IN_TARGET:
        for name in [*program.PROGRAM_FILES, *[f'bin/{name}' for name in program.PROGRAM_BINS]]:
            source = f'{here}/{name}'
            if not os.path.isfile(source):
                ui.fail(f'Missing source file in {here}: {name}. {fresh_copy()}')
            check_put_target('target', f'{run.TARGET}/{name}', read(source), FILE_SHA.get(source, ''))
        if run.THIS_COMMIT:
            check_put_target('target', f'{run.TARGET}/COMMIT', os.fsencode(run.THIS_COMMIT + '\n'))
    elif changed_files:
        # Not a conflict: it may be the user's own edit, and this run does not write these files.
        ui.changed_todos = 1
        ui.stage.first_open = ui.stage.first_open or 'program files changed, see TODO above'
        hint = fresh_copy(*run.changed_paths)
        ui.todo(f'changed since it was installed: {join_comma(changed_files)}. Leave it if you edited it yourself. To '
                f'get the installed version back: {hint[:1].lower()}{hint[1:]}')
    for name in program.LAUNCHERS:
        check_put_target('launcher', f'{home}/.local/bin/{name}', read(f'{here}/bin/{name}'),
                         FILE_SHA.get(f'{here}/bin/{name}', ''))
    check_put_target('icon', agents.icon_path(), read(f'{here}/whisptastic.svg'))
    check_put_target('desktop', agents.desktop_path(), desktop_entry())
    for agent in ('pi', 'omp'):
        if os.path.isdir(f'{home}/.{agent}/agent'):
            check_put_target(f'{agent}_ext', f'{home}/.{agent}/agent/extensions/whisptastic.ts', extension(agent))
    # Shell integration as it stands: on when a startup file carries the block or the fish file is Whisptastic's own.
    shell.probe()
    if shell.want_fish:
        if run.SHELL_INT != 'on':
            from .check import Blocked
            blocked = Blocked()
            blocked.directory(False, f'{shell.fish_dir}/conf.d')
            for path, reason in zip(blocked.paths, blocked.reasons):
                ui.conflict(f'{path} {reason}, then run {run.RERUN} again')
        check_put_target('fish_conf', shell.fish_conf, FISH_BLOCK.encode())


def conflict_stage(changed_files, fresh):
    """Stage 2."""
    if manifest.unreadable:
        ui.todo(f'{run.MANIFEST} cannot be read, so installed file ownership could not be checked. Restore permissions, '
                f'then run {run.RERUN} again')
    blocked = blocked_write_paths('all')
    for path, reason in zip(blocked.paths, blocked.reasons):
        ui.conflict(f'{path} {reason}, then run {run.RERUN} again')
    # On a full disk the engine check below cannot write and would call the engine modified.
    if not run.CHECK:
        check_space()
    check_engine_folder()
    check_targets(changed_files)
    if ui.conflicts:
        if not run.CHECK:
            ui.fail(f'{ui.conflicts} conflict(s) found (see CONFLICT above). Nothing was modified. Resolve them and run '
                    f'{run.RERUN} again.')
    elif manifest.unreadable:
        ui.info('target ownership could not be fully checked')
    else:
        ui.ok('no target conflicts')
    if os.path.exists(run.LEGACY_WHISPER):
        ui.info(f'{run.LEGACY_WHISPER} stays untouched')
    # In --check mode on a completely fresh account, summarize cleanly instead of listing dozens of uninstalled files.
    if run.CHECK and fresh:
        fresh_summary()


def fresh_summary():
    ui.info('Whisptastic is not installed yet (fresh first install).')
    ui.info(f'Running {run.APPLY_RERUN} will install {run.program_total} program files ({run.TARGET}), build '
            f'whisper.cpp {run.WHISPER_TAG} ({run.ENGINE_ROOT}), download {run.REQUIRED_MODEL} (~{run.default_mb} MB), '
            f'and add {len(program.LAUNCHERS)} launchers in {run.HOME}/.local/bin.')
    for name, folder, after in (('Pi', '.pi', '/reload in Pi'), ('OMP', '.omp', 'restart OMP')):
        if os.path.isdir(f'{run.HOME}/{folder}/agent'):
            ui.info(f'{name} detected: {run.APPLY_RERUN} will install its extension')
        else:
            ui.info(f'{name} not found (~/{folder}/agent missing); after starting {name} for the first time, run '
                    f'{run.APPLY_RERUN} to install its extension, then {after}')
    say()
    if ui.conflicts:
        say(f'Fresh install blocked by {ui.conflicts} conflict(s) (see CONFLICT above). Resolve them, then run '
            f'{run.RERUN}.')
    else:
        say(f'Not installed yet (fresh first install). System packages are ready; run {run.APPLY_RERUN} to install.')
    raise SystemExit(1)


def install():
    if run.SHELL_INT != 'off' or run.LIST_MODELS or run.WANTED:
        check_readable()
        run.own_modules_trusted = load_catalog()
    choose_models()
    if run.LIST_MODELS:
        list_models()
        return
    ui.setup()
    versions()
    lock()
    check_manifest_usable()
    if not manifest.unreadable:
        manifest.load()
    shell.setup()
    manifest.pre_manifest = is_pre_manifest_install()
    if not run.LIB_DIR:
        stop('Whisptastic supports x86_64 Linux only (no /lib64/ld-linux-x86-64.so.2).')
    fresh = is_fresh_install()
    if run.SHELL_INT == 'off':
        shell_only()
        return
    run.program_total = (len(program.PROGRAM_FILES) + len(program.PROGRAM_BINS) + bool(run.THIS_COMMIT))
    header(fresh)

    # Hashed before the first stage: the stages run and copy these files. Without sha256sum nothing can be compared, and
    # the first stage stops with the packages to install.
    changed_files = []
    have_sha256sum = which('sha256sum') is not None
    if have_sha256sum:
        names = [*program.PROGRAM_FILES, *[f'bin/{name}' for name in program.PROGRAM_BINS]]
        launchers = program.LAUNCHERS
        hash_files([*[f'{run.HERE}/{name}' for name in names],
                    *[f'{run.TARGET}/{name}' for name in names],
                    *[f'{run.HOME}/.local/bin/{name}' for name in launchers]])
    if run.IN_TARGET and have_sha256sum:
        changed_files, run.changed_paths = installed_files()
    # The two modules may not have been compared, although the file check passed: --check goes on with a list it cannot
    # read, and an update that finishes in between completes the list. --check then runs none of the installed copy's
    # own files, while an install would need them.
    if not run.own_modules_trusted and have_sha256sum and not run.CHECK:
        ui.fail(f'The installed files changed while this run was starting. Nothing was modified. Run {run.RERUN} again.')

    ui.step()
    system.stage(run.own_modules_trusted)
    ui.step()
    conflict_stage(changed_files, fresh)
    ui.step()
    engine.stage(models.downloads.start)
    ui.step()
    models.stage()
    opening.before_switching()
    # A first install has nothing to go back to: its files stay, and it says that it is not working.
    if not run.CHECK and not fresh:
        kept.arm()
    ui.step()
    program.stage(changed_files)
    ui.step()
    agents.launcher_stage()
    ui.step()
    agents.agent_stage()
    ui.step()
    opening.stage()
    opening.summary()


def cleanup():
    signal.signal(signal.SIGHUP, signal.SIG_IGN)  # a second signal must not cut the cleanup short
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    ui.stop_progress()
    models.downloads.cleanup()
    kept.cleanup()


def interrupted():
    for number in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        signal.signal(number, signal.SIG_IGN)  # a second Ctrl+C would end this run before the download job has saved
    ui.stop_progress()
    models.downloads.stop()  # before the message, which says whether the model has arrived
    if models.downloads.target and os.path.exists(models.downloads.target):
        run.switched = True
    index = getattr(ui, 'index', 0)
    where = 'startup'
    if index:
        detail = f' ({ui.substep})' if ui.substep else ''
        where = f'stage {index}/{len(ui.stages)}, {ui.stage.title}{detail}'
    stop_color = getattr(ui, 'E_STOP', '')
    complain(f'\n\n  {stop_color}stop{getattr(ui, "E_RST", "")}  Interrupted in {where}.')
    if run.CHECK:
        complain('        Check stopped; nothing was modified.')
    elif run.install_done:
        complain('        Everything is installed, only the questions at the end were cut short.')
        complain(f'        Run {run.RERUN} again to get them back.')
    elif kept.dir:
        kept.restore()
        if kept.restored:
            complain(f'        {run.INSTALLED_VERSION or "The earlier version"} is back in place.')
        complain(f'        Run {run.RERUN} again to finish.')
    elif index < 5 and not run.switched:
        if run.INSTALLED_VERSION:
            complain(f'        Nothing was switched over: installed {run.INSTALLED_VERSION} is unchanged.')
        else:
            complain('        Nothing was switched over.')
        complain(f'        Run {run.RERUN} again to finish.')
    else:
        complain(f'        Partly updated, run {run.RERUN} again to finish.')
    cleanup()
    unlock()
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    os.kill(os.getpid(), signal.SIGINT)


def main():
    base.open_closed_streams()
    init()
    base.catch_signals()
    status = 0
    try:
        base.setup(sys.argv[1:])
        install()
    except base.Interrupted:
        interrupted()
    except SystemExit as error:
        status = error.code
    except OSError as error:
        complain(f'{error.filename}: {error.strerror}' if error.filename else str(error))
        status = 1
    finally:  # whatever ends the run, an unforeseen error too: the earlier version goes back
        try:
            if kept.dir:
                kept.restore()
            cleanup()
            unlock()
        except base.Interrupted:
            interrupted()
    raise SystemExit(status)
