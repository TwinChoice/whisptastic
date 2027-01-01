# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""What is checked before anything changes (write destinations, the installed program files, conflicts), and whether the
installed program opens at the end."""
import os
import re
import shutil
import tempfile

from .base import join_comma, run


def fresh_copy(*paths):
    """How to get these program files back. The installed copy has no second copy of them, so it never names itself,
    and the install command stops on a file it does not recognise, so what is still there has to go first."""
    command = ('Run the install command again: curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/'
               f'download/get-whisptastic.sh | bash{run.MODE_PIPE_ARGS}. If you installed from source, run ./install.sh'
               f'{run.MODE_ARGS} in that folder instead')
    if run.CHECK:
        command += '. To repair instead of previewing, omit --check; this changes files'
    if not run.IN_TARGET:
        return f'Get a fresh copy of Whisptastic and run {run.RERUN} again'
    # A checkout in the install folder is its own source, and git has the second copy.
    if run.IS_CHECKOUT:
        return f'Restore the files with git in {run.HERE.replace(run.HOME + "/", "~/", 1)}, then run {run.RERUN} again'
    present = [path.replace(run.HOME + '/', '~/', 1) for path in dict.fromkeys(paths) if path and os.path.lexists(path)]
    if present:
        text = f'Move {", ".join(present)} out of the way, then {command[:1].lower()}{command[1:]}'
    else:
        text = command
    if not run.FILES_COMPARED:  # until then only the install command finds out what else is in its way
        text += '. If it stops on another file, move that one too and run it again'
    return text


class Blocked:
    """Write destinations something is in the way of."""

    def __init__(self):
        self.paths, self.reasons, self.move = [], [], []

    def add(self, path, reason, move):
        if path not in self.paths:
            self.paths.append(path)
            self.reasons.append(reason)
            self.move.append(move)

    def directory(self, owned, path):
        if os.path.lexists(path):
            if owned and os.path.islink(path):
                self.add(path, 'is a symlink; refusing to install into it. Move or remove it yourself', True)
            elif not os.path.isdir(path):
                self.add(path, 'is not a directory. Move or remove it yourself', True)
            elif not os.access(path, os.R_OK | os.W_OK | os.X_OK):
                self.add(path, 'is not readable and writable. Restore permissions on it', False)
            return
        parent = os.path.dirname(path)
        while parent not in ('/', run.HOME) and not os.path.lexists(parent):
            parent = os.path.dirname(parent)
        if not os.path.isdir(parent):
            self.add(parent, 'is not a directory. Move or remove it yourself', True)
        elif not os.access(parent, os.R_OK | os.W_OK | os.X_OK):
            self.add(parent, 'is not readable and writable. Restore permissions on it', False)

    def file(self, need_read, path):
        if os.path.islink(path):
            self.add(path, 'is a symlink; refusing to overwrite or follow it. Remove the link', True)
        elif os.path.exists(path) and not os.path.isfile(path):
            self.add(path, 'exists and is not a regular file. Move or remove it yourself', True)
        elif os.path.isfile(path) and (not os.access(path, os.W_OK) or (need_read and not os.access(path, os.R_OK))):
            what = 'readable and writable' if need_read else 'writable'
            self.add(path, f'is not {what}. Restore permissions on it', False)


def blocked_write_paths(scope='all'):
    """The known write destinations before installation starts, reused by the installed copy's check and stage 2."""
    from . import releases
    from .shell_rc import shell
    blocked = Blocked()
    if scope in ('all', 'program'):
        for name in ('', '/bin', '/icons', '/sounds', '/LICENSES', '/installer', '/installer/extensions', '/releases'):
            blocked.directory(True, run.TARGET + name)
        if releases.active():
            for name in ('', '/bin', '/icons', '/sounds', '/LICENSES', '/installer', '/installer/extensions'):
                blocked.directory(False, releases.active() + name)
        # The switch to a release replaces a link, which fails on a directory and would overwrite a foreign file.
        if os.path.lexists(run.CURRENT) and not os.path.islink(run.CURRENT):
            blocked.add(run.CURRENT, 'exists and is not a symlink. Move or remove it yourself', True)
    if scope in ('all', 'other'):
        for path in (run.ENGINE_ROOT, run.MODELS_DIR, run.STATE_DIR, *run.PARTIAL_DIRS):
            blocked.directory(True, path)
        if os.path.isdir(run.MODELS_DIR) and os.access(run.MODELS_DIR, os.R_OK | os.X_OK):
            for name in sorted(os.listdir(run.MODELS_DIR)):
                path = f'{run.MODELS_DIR}/{name}'
                if name.startswith('.download.') and os.path.isdir(path) and not os.path.islink(path):
                    blocked.directory(True, path)
        for path in ('.local/bin', '.local/share/icons/hicolor/scalable/apps', '.local/share/applications'):
            blocked.directory(False, f'{run.HOME}/{path}')
        for agent in ('.pi', '.omp'):
            if os.path.isdir(f'{run.HOME}/{agent}/agent'):
                blocked.directory(False, f'{run.HOME}/{agent}/agent/extensions')
        if shell.want_fish or (run.SHELL_INT == 'on' and os.path.isdir(shell.fish_dir)):
            blocked.directory(False, f'{shell.fish_dir}/conf.d')
        # switching the engine replaces a link, which fails on a directory and would overwrite a foreign file.
        if not os.path.islink(run.ENGINE_CURRENT) and os.path.exists(run.ENGINE_CURRENT):
            blocked.add(run.ENGINE_CURRENT, 'exists and is not a symlink. Move or remove it yourself', True)
        blocked.file(False, run.BUILD_LOG)
        if scope == 'other' or not shell.files_unreadable:
            blocked.file(True, run.SHELL_FILES)
        blocked.file(True, run.ANSWER_FILE)
        blocked.file(False, f'{run.STATE_DIR}/open.log')
    return blocked


# Before the first stage: the stages run and copy these files.

def installed_files():
    """The installed copy's own file check. Returns the changed files that no part of this run needs."""
    from . import engine
    from .manifest import FILE_SHA, is_owned, manifest
    from .program import LAUNCHERS, PROGRAM_BINS, PROGRAM_FILES
    from .ui import ui

    # What this run executes, reads, compares or copies out of the program folder. A changed one would do harm, crash
    # or blame an intact file, while the user's own edit of any other file only has to be named.
    used_files = {'models.json', 'backend.py', 'i18n.py', 'ipc.py', 'bridge.py', 'whisptasticd.py', 'relay.py',
                  'hotkey.py', 'keytest.py', 'opencheck.py', 'right-ctrl-service', 'keyservice.py',
                  'whisptastic-keys.service', 'whisptastic.svg',
                  *[f'bin/{name}' for name in PROGRAM_BINS],
                  *[name for name in PROGRAM_FILES if name.startswith('installer/')]}
    broken, broken_paths, unreadable_paths, used, used_paths, blocked_prog, perm_prog = [], [], [], [], [], [], []
    changed_files, changed_paths = [], []
    listed = unlisted = False
    if not run.IS_CHECKOUT:
        blocked = blocked_write_paths('program')
        for path, move in zip(blocked.paths, blocked.move):
            (blocked_prog if move else perm_prog).append(path)
    for name in [*PROGRAM_FILES, *[f'bin/{name}' for name in PROGRAM_BINS]]:
        path = f'{run.TARGET}/{name}'
        if manifest.listed(path):
            listed = True
        else:
            unlisted = True
        if not (os.path.isfile(path) and os.access(path, os.R_OK)):
            broken.append(name)
            broken_paths.append(path)
            if os.path.isfile(path):
                unreadable_paths.append(path)
        elif run.IS_CHECKOUT or manifest.unreadable:
            continue
        elif manifest.matches(path, FILE_SHA.get(path, '')):
            continue
        elif name in used_files:
            used.append(name)
            used_paths.append(path)
        else:
            changed_files.append(name)
            changed_paths.append(path)
    mf = run.MANIFEST
    # A partial list cannot establish ownership of its missing entries.
    if listed and unlisted and not run.IS_CHECKOUT and os.path.isfile(mf) and not os.path.islink(mf):
        ui.fail(f'{mf} does not list every program file, so they cannot be checked. {fresh_copy(mf)}.')
    # The install command takes unlisted program files over only when there is no manifest at all.
    if not (listed or manifest.unreadable):
        broken_paths.append(mf)
    also = perm_note = model_warning = ''
    in_the_way, perm_paths = [], list(perm_prog)
    if listed and not run.IS_CHECKOUT and (broken or used or blocked_prog or perm_prog):
        # The install command stops on each of these, so one message names them all, unless the model list is
        # unchecked.
        if run.own_modules_trusted:
            run.FILES_COMPARED = True
        in_the_way = list(changed_paths)
        if broken:
            in_the_way += used_paths
        if broken or used:
            in_the_way += blocked_prog
        home = run.HOME
        entries = [('target', f'{run.TARGET}/COMMIT'),
                   *[('launcher', f'{home}/.local/bin/{name}') for name in LAUNCHERS],
                   ('icon', f'{home}/.local/share/icons/hicolor/scalable/apps/whisptastic.svg'),
                   ('desktop', f'{home}/.local/share/applications/whisptastic.desktop'),
                   ('pi_ext', f'{home}/.pi/agent/extensions/whisptastic.ts'),
                   ('omp_ext', f'{home}/.omp/agent/extensions/whisptastic.ts')]
        for role, path in entries:
            if os.path.lexists(path) and not is_owned(role, path, ''):
                in_the_way.append(path)
        other = blocked_write_paths('other')
        for path, move in zip(other.paths, other.move):
            if move:
                in_the_way.append(path)
            elif path not in perm_paths:
                perm_paths.append(path)
        whisper = engine.whisper_dir()
        if os.path.lexists(whisper) and not engine.verified(whisper):
            in_the_way.append(whisper)
        models = run.MODELS_DIR
        if os.path.isdir(models) and not os.path.islink(models) and os.access(models, os.R_OK | os.W_OK | os.X_OK):
            for model in run.MODEL_IDS:
                path = f'{models}/{run.MODELS[model]["file"]}'
                if os.path.islink(path) or (os.path.exists(path) and not (
                        os.path.isfile(path) and os.access(path, os.R_OK)
                        and os.stat(path).st_size == run.MODELS[model]['bytes'])):
                    in_the_way.append(path)
                elif os.path.isfile(path):
                    # Full model files can exceed 1 GB, so same-size corruption is left for the install command.
                    model_warning = (' Model checksums are checked during the install command; a damaged model file is '
                                     'reported there.')
        if in_the_way:
            also = f' Also changed, and in the way of a new install: {join_comma(in_the_way)}.'
        broken_paths += in_the_way
        used_paths += in_the_way
    if perm_paths:
        perm_note = f' Restore permissions on: {join_comma(perm_paths)}.'
    broken_paths += blocked_prog
    used_paths += blocked_prog
    unreadable_note = ''
    if unreadable_paths:
        unreadable_note = (f'{join_comma(unreadable_paths)} cannot be read. Restore permissions or move it out of the '
                           'way. ')
    if broken:
        ui.fail(f'{unreadable_note}Missing or unreadable in {run.TARGET}: {join_comma(broken)}.{also}{perm_note} '
                f'{fresh_copy(*broken_paths)}.{model_warning}')
    if blocked_prog:
        ui.fail(f'Not an accessible directory: {join_comma(blocked_prog)}.{also}{perm_note} '
                f'{fresh_copy(*blocked_prog, *in_the_way, *broken_paths)}.{model_warning}')
    # Going on would also write a manifest without the program files, and the next update would take them for foreign.
    if not (listed or run.IS_CHECKOUT or manifest.unreadable):
        ui.fail(f'{mf} is missing or lists no program files, so they cannot be checked.{perm_note} {fresh_copy(mf)}.')
    if used:
        ui.fail(f'Changed since it was installed, and needed for this run: {join_comma(used)}.{also}{perm_note} '
                f'{fresh_copy(*used_paths)}.{model_warning}')
    if perm_prog:
        if changed_files:
            hint = fresh_copy(*in_the_way)
            ui.fail(f'Permissions prevent using {join_comma(perm_prog)}. Changed since it was installed: '
                    f'{join_comma(changed_files)}. Restore permissions on {join_comma(perm_paths)}. Leave the changed '
                    f'files if you edited them yourself and run {run.RERUN} again, or to get the installed version '
                    f'back: {hint[:1].lower()}{hint[1:]}.{model_warning}')
        ui.fail(f'Permissions prevent using {join_comma(perm_prog)}.{also} Restore permissions on '
                f'{join_comma(perm_paths)}, then run {run.RERUN} again.{model_warning}')
    if not run.IS_CHECKOUT:
        from . import releases
        active = releases.active()
        if active:
            expected = {*PROGRAM_FILES, *[f'bin/{name}' for name in PROGRAM_BINS], 'COMMIT'}
            extra = releases.unknown_files(active, expected)
            if extra:
                ui.fail(f'Not part of Whisptastic, found in {active}: {join_comma(extra)}. '
                        f'{fresh_copy(*extra)}.')
    run.FILES_COMPARED = True
    return changed_files, changed_paths
