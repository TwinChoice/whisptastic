# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""Which files are Whisptastic's own, and the only ways they are written.

The manifest lists every installed file with its SHA-256; files of releases that wrote no list are known by the hashes
in legacy_hashes.json. A file that neither proves is never replaced or removed. From stage 5 until the opening check has
passed, every file is copied before it changes (keep), so a failed check, an error or Ctrl+C puts the earlier version
back.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .base import call, complain, disp, must, output, quiet, run
from .check import fresh_copy
from .ui import ui

LEGACY = json.loads(Path(__file__).with_name('legacy_hashes.json').read_text(encoding='utf-8'))


def file_sha256(path):
    """Through sha256sum and standard input: it puts a backslash before the hash of a name that holds one."""
    if not os.access(path, os.R_OK):
        return ''
    try:
        with open(path, 'rb') as file:
            status, text = output('sha256sum', stdin=file)
    except OSError:
        return ''
    return text.split(' ')[0] if not status else ''


def sha_of(data):
    return hashlib.sha256(data).hexdigest()


# One sha256sum for many files, for files that nothing changes until they are used.
FILE_SHA = {}


def hash_files(paths):
    files = [path for path in paths if os.path.isfile(path) and os.access(path, os.R_OK)]
    if not files:
        return
    _, text = output('sha256sum', '--', *files)
    lines = text.split('\n') if text else []
    if len(lines) != len(files):  # one could not be read: the lines no longer match the files
        return
    for path, line in zip(files, lines):
        FILE_SHA[path] = line.lstrip('\\').split(' ')[0]


def is_link_into_release(path):
    """Whether path is the installer's own link to a file of the active release."""
    if not (path.startswith(f'{run.TARGET}/') and os.path.islink(path)):
        return False
    rel = path[len(run.TARGET) + 1:]
    return os.readlink(path) == '../' * rel.count('/') + f'current/{rel}'


def real_file(path):
    """The file the manifest lists for path: behind the installer's own link, the one of the active release. The home
    folder stays as spelled, even behind a symlink, as every listed path does."""
    if not (is_link_into_release(path) and os.path.islink(run.CURRENT)):
        return path
    return f'{run.TARGET}/{os.readlink(run.CURRENT)}/{path[len(run.TARGET) + 1:]}'


class Manifest:
    def __init__(self):
        self.map = {}  # path: hashes; an interrupted update leaves a path with its old and its new one
        self.dirty = False
        self.unreadable = False
        self.pre_manifest = False  # a genuine install of a release before the manifest, in TARGET
        self.backup_dir = ''

    def load(self):
        if not (os.path.isfile(run.MANIFEST) and os.access(run.MANIFEST, os.R_OK)
                and not os.path.islink(run.MANIFEST)):
            return
        with open(run.MANIFEST, 'rb') as manifest:
            lines = manifest.read().split(b'\n')
        for line in lines:
            entry = re.fullmatch(rb'([0-9a-f]{64})\s\s(.+)', line)
            if entry:
                self.map.setdefault(os.fsdecode(entry[2]), []).append(entry[1].decode())
        # The manifest lists whole paths. After the home folder was renamed (or HOME got a trailing slash) they name the
        # old one, and every file would look foreign. The content hash still has to match, so only the names are moved.
        suffix = '/.local/share/whisptastic/VERSION'
        for listed in list(self.map):
            if not (listed.startswith('/') and listed.endswith(suffix) and listed != run.HOME + suffix):
                continue
            old_home = listed[:-len(suffix)]
            for path in list(self.map):
                if not path.startswith(f'{old_home}/.'):
                    continue
                moved = run.HOME + path[len(old_home):]
                if moved == path:
                    continue
                self.map.setdefault(moved, []).extend(self.map.pop(path))
                self.dirty = True

    def hashes(self, path):
        """What is listed for path: under its own name or, behind a link of this installer, or one that is gone or was
        replaced, under the file of the active release."""
        names = [path, real_file(path)]
        if path.startswith(f'{run.TARGET}/') and os.path.islink(run.CURRENT):
            names.append(f'{run.TARGET}/{os.readlink(run.CURRENT)}/{path[len(run.TARGET) + 1:]}')
        return [sha for name in dict.fromkeys(names) for sha in self.map.get(name, ())]

    def listed(self, path):
        return bool(self.hashes(path))

    def matches(self, path, sha=''):
        real = real_file(path)
        if not (os.path.isfile(real) and not os.path.islink(real) and os.access(real, os.R_OK)):
            return False
        hashes = self.hashes(path)
        return bool(hashes) and (sha or file_sha256(real)) in hashes

    def record(self, path, sha):
        if self.map.get(path) != [sha]:
            self.map[path] = [sha]
            self.dirty = True

    def forget(self, path):
        if self.map.pop(path, None) is not None:
            self.dirty = True

    def note(self, path, sha):
        """Lists a file on disk before it is put in place: save() runs only at the end, and a power cut must not leave
        new files that no later run can tell from someone else's."""
        # A manifest would end the pre-manifest upgrade's claim on the files it has not replaced yet.
        if self.pre_manifest:
            return
        if not (os.path.isdir(run.TARGET) and not os.path.islink(run.TARGET) and not os.path.islink(run.MANIFEST)):
            return
        kept.keep(run.MANIFEST)
        with open(run.MANIFEST, 'ab') as manifest:
            manifest.write(os.fsencode(f'{sha}  {path}\n'))
        must('sync', '--', run.MANIFEST, run.TARGET)

    def save(self):
        if run.CHECK or (not self.dirty and os.path.isfile(run.MANIFEST)):
            return
        if not (os.path.isdir(run.TARGET) and not os.path.islink(run.TARGET) and not os.path.islink(run.MANIFEST)
                and (not os.path.exists(run.MANIFEST) or os.path.isfile(run.MANIFEST))):
            return
        kept.keep(run.MANIFEST)
        handle, tmp = tempfile.mkstemp(prefix='.install-manifest.tmp.', dir=run.TARGET)
        kept.temporary.append(tmp)
        entries = sorted(((os.fsencode(path), sha) for path, hashes in self.map.items() for sha in hashes))
        with os.fdopen(handle, 'wb') as file:
            file.write(b''.join(sha.encode() + b'  ' + path + b'\n' for path, sha in entries))
        os.chmod(tmp, 0o600)
        must('sync', '--', tmp)
        must('mv', '-f', '--', tmp, run.MANIFEST)
        self.dirty = False


class Kept:
    """What this run replaces, to put back, and what it leaves behind, to remove."""

    def __init__(self):
        self.temporary = []
        self.dir = ''  # set while an earlier version can still be put back
        self.paths = []
        self.seen = set()
        self.moved_from = self.moved_to = ''
        self.restored = False

    def keep(self, path):
        """Before the first change of path."""
        if not self.dir or path in self.seen:
            return
        number = len(self.paths)
        if os.path.lexists(path):
            if call('cp', '-a', '--', path, f'{self.dir}/{number}'):
                ui.fail(f'could not keep a copy of {path}, so it is not replaced. Check the permissions and free space '
                        f'in your home folder, then run {run.RERUN} again')
        self.seen.add(path)
        self.paths.append(path)

    def drop(self, path):
        """Remove a file the earlier version may need back."""
        self.keep(path)
        if os.path.lexists(path):
            os.unlink(path)

    def arm(self):
        os.makedirs(run.STATE_DIR, exist_ok=True)
        self.dir = tempfile.mkdtemp(prefix='previous.', dir=run.STATE_DIR)

    def discard(self):
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)
            self.dir = ''
        if not run.CHECK and os.path.isdir(run.STATE_DIR):
            for old in Path(run.STATE_DIR).glob('previous.*'):
                if old.is_dir() and not old.is_symlink():
                    shutil.rmtree(old, ignore_errors=True)

    def restore(self):
        if not self.dir:
            return
        folder, self.dir = self.dir, ''
        failed = False
        emptied = set()
        for number in range(len(self.paths) - 1, -1, -1):
            path = self.paths[number]
            copy = f'{folder}/{number}'
            try:
                if os.path.lexists(copy):
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    if os.path.lexists(path):
                        os.unlink(path)
                    failed |= call('cp', '-a', '--', copy, path) != 0
                else:
                    if os.path.lexists(path):
                        os.unlink(path)
                    emptied.add(os.path.dirname(path))
            except OSError as error:
                complain(f'{path}: {error.strerror}')
                failed = True
        # The folders of a release that was not installed after all.
        for path in sorted(emptied, key=len, reverse=True):
            while path.startswith(f'{run.RELEASES}'):
                try:
                    os.rmdir(path)
                except OSError:
                    break
                path = os.path.dirname(path)
        if self.moved_to and os.path.isdir(self.moved_to) and not os.path.exists(self.moved_from):
            failed |= call('mv', '--', self.moved_to, self.moved_from) != 0
        refresh_menu_caches()
        if failed:
            unrestored = f'{run.STATE_DIR}/unrestored.{folder.rsplit(".", 1)[1]}'  # a name no later run removes
            if not call('mv', '--', folder, unrestored):
                folder = unrestored
            complain(f'Not every file could be put back. The earlier copies are in {folder}\nCopy what you need from '
                     f'there, then run {run.RERUN} again.')
            return
        self.restored = True
        shutil.rmtree(folder, ignore_errors=True)
        backup = manifest.backup_dir
        if backup and os.path.isdir(backup) and not os.path.islink(backup):
            shutil.rmtree(backup, ignore_errors=True)
            manifest.backup_dir = ''

    def cleanup(self):
        for path in self.temporary:
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path, ignore_errors=True)
            elif os.path.exists(path):
                os.unlink(path)


def refresh_menu_caches():
    quiet('gtk-update-icon-cache', '-f', '-t', f'{run.HOME}/.local/share/icons/hicolor')
    quiet('kbuildsycoca6')


manifest = Manifest()
kept = Kept()


def drop_listed(path):
    kept.drop(path)
    manifest.forget(path)
    manifest.dirty = True


# What the installer generates, and how it knows an earlier one of its own

DESKTOP_KEYS = r'(\[Desktop Entry\]|(Type|Name|GenericName(\[de\])?|Comment(\[de\])?|Exec|Icon|Terminal|Categories|StartupWMClass)=)'


def desktop_exec():
    command = f'{run.HOME}/.local/bin/whisptastic'.replace('%', '%%')  # % starts a field code in Exec
    return f'"{command}"' if re.search(r'\s', command) else command


def desktop_entry():
    return os.fsencode(f'''[Desktop Entry]
Type=Application
Name=Whisptastic
GenericName=Local dictation
GenericName[de]=Lokales Diktat
Comment=Local voice dictation, audio stays on this computer
Comment[de]=Lokales Diktat, Audio bleibt auf dem Rechner
Exec={desktop_exec()}
Icon=whisptastic
Terminal=false
Categories=Utility;
StartupWMClass=whisptastic
''')


def pre17_desktop_entry():
    """Written by 1.0.0..1.6.2, before the rename from herdr-voice; byte-exact matching keeps an edited copy a
    conflict."""
    return os.fsencode(f'''[Desktop Entry]
Type=Application
Name=Whisptastic
GenericName=Lokales Diktat
Comment=Lokales Diktat mit Parakeet, Audio bleibt auf dem Rechner
Exec={run.HOME}/.local/bin/herdr-voice
Icon=whisptastic
Terminal=false
Categories=Utility;
StartupWMClass=whisptastic
''')


def extension(agent):
    """The Pi or OMP extension; install-macos.sh reads the same two templates."""
    template = Path(__file__).with_name('extensions') / f'{agent}.ts'
    return os.fsencode(template.read_text(encoding='utf-8').replace('@TARGET@', run.TARGET))


def editor_forwarder():
    return os.fsencode(f'#!/bin/sh\nexec "{run.TARGET}/agent-editor" "$@"\n')


def read_bytes(path):
    with open(path, 'rb') as file:
        return file.read()


def is_known_desktop(path):
    data = read_bytes(path)
    lines = data.split(b'\n')
    required = [b'[Desktop Entry]', b'Name=Whisptastic', b'Icon=whisptastic', b'StartupWMClass=whisptastic']
    execs = [os.fsencode(f'Exec={desktop_exec()}'), os.fsencode(f'Exec={run.HOME}/.local/bin/whisptastic')]
    if all(line in lines for line in required) and any(line in lines for line in execs):
        if all(not line or re.match(DESKTOP_KEYS.encode(), line) for line in data.split(b'\n')):
            return True
    return file_sha256(path) == sha_of(pre17_desktop_entry())


def is_known_extension(kind, path):
    if not (os.path.isfile(path) and not os.path.islink(path) and os.access(path, os.R_OK)):
        return False
    if manifest.matches(path):
        return True
    data = read_bytes(path)
    old = os.fsencode(f'{run.OLD_TARGET}/harness.mjs')
    if data.count(b'\n') > 12 or b'registerVoice' not in data:
        return False
    if os.fsencode(f'{run.TARGET}/harness.mjs') not in data and old not in data:
        return False
    if kind == 'pi':
        return b'@earendil-works/pi-coding-agent' in data and b'registerVoice(pi,' in data
    if kind == 'omp':
        return b'@oh-my-pi/pi-coding-agent' in data and b'registerVoice(omp,' in data
    return kind == 'old' and old in data


def is_known_old_claude_editor(path):
    """$TARGET/claude-editor is Whisptastic's own only by its manifest entry, by the exact SHA-256 of one of the nine
    versions 1.7.0..1.15.0 installed there byte for byte, or as the forwarder this installer writes. A pattern match on
    its content would also replace a copy the user changed."""
    if not (os.path.isfile(path) and not os.path.islink(path)):
        return False
    if manifest.matches(path):
        return True
    sha = file_sha256(path)
    return sha in LEGACY['claude_editor'] or sha == sha_of(editor_forwarder())


def is_known_launcher(name, sha):
    return sha in LEGACY['launchers'].get(name, ())


def is_known_pre17_file(rel, path):
    """Tied to both path and bytes from tagged releases before 1.7.0."""
    if not (os.path.isfile(path) and not os.path.islink(path)):
        return False
    return file_sha256(path) in LEGACY['before_1_7'].get(rel, ())


def is_known_fish_conf(path):
    """Earlier installers wrote ./install.sh in the comment. Without a manifest only that text shows the file is ours."""
    from .shell_rc import FISH_BLOCK
    if not os.access(path, os.R_OK):
        return False
    if manifest.matches(path):
        return True
    sha = file_sha256(path)
    earlier = re.sub(r'(?m)^# .*/install.sh ', '# ./install.sh ', FISH_BLOCK)
    return sha in (sha_of(FISH_BLOCK.encode()), sha_of(earlier.encode()))


def is_owned(role, path, sha):
    if not (os.path.isfile(path) and not os.path.islink(real_file(path))):
        return False
    if manifest.matches(path, sha):
        return True
    if role == 'target':
        return manifest.pre_manifest
    if role == 'pyc':  # a cache under one of our module names, whoever wrote it
        return True
    if role == 'launcher':
        return is_known_launcher(os.path.basename(path), file_sha256(path))
    if role == 'icon':
        return file_sha256(path) in LEGACY['icon']
    if role == 'desktop':
        return is_known_desktop(path)
    if role == 'fish_conf':
        return is_known_fish_conf(path)
    if role in ('pi_ext', 'omp_ext'):
        return is_known_extension(role[:-4], path)
    if role == 'old_ed':
        return is_known_old_claude_editor(path)
    if role == 'legacy_ed':
        return is_known_pre17_file('claude-editor', path)
    return False


def is_foreign_link(path):
    return os.path.islink(path) and not is_link_into_release(path)


def check_put_target(role, path, content, new=''):
    """The read-only preflight for one file put() will write."""
    sha = FILE_SHA.get(path, '')
    if is_foreign_link(path):
        ui.conflict(f'{path} is a symlink; refusing to overwrite or follow it. Move or remove it yourself, then run '
                    f'{run.RERUN} again')
        return False
    if os.path.exists(path) and not os.path.isfile(path):
        ui.conflict(f'{path} exists and is not a regular file; refusing to overwrite it. Move or remove it yourself, '
                    f'then run {run.RERUN} again')
        return False
    if not os.path.exists(path):
        return True
    if not os.access(path, os.R_OK):
        ui.conflict(f'{path} cannot be read; left untouched. Give yourself read access to it or move it away, then run '
                    f'{run.RERUN} again')
        return False
    sha = sha or file_sha256(path)
    if (sha and (new or sha_of(content)) == sha) or is_owned(role, path, sha):
        return True
    if manifest.unreadable:
        return True
    ui.conflict(f'{path} already exists and does not match any known Whisptastic file or install manifest; left '
                f'untouched. Move or back it up manually, then run {run.RERUN} again')
    return False


class Group:
    """What put() saw, for a stage that says one line about many files."""

    def __init__(self, base=''):
        self.base = base.rstrip('/')
        self.same, self.changed = [], []

    def add(self, state, path):
        name = path[len(self.base) + 1:] if self.base and path.startswith(f'{self.base}/') else path
        (self.same if state == 'same' else self.changed).append(name)


SILENT = Group()  # state only, the caller says it


def refuse_unowned(role, path, sha=''):
    """The same three refusals and the ownership rule as the preflight, again where it writes."""
    if is_foreign_link(path):
        ui.fail(f'{path} is a symlink; refusing to overwrite it. Move or remove it yourself, then run {run.RERUN} again')
    if os.path.exists(path) and not os.path.isfile(path):
        ui.fail(f'{path} exists and is not a regular file; refusing to overwrite it. Move or remove it yourself, then '
                f'run {run.RERUN} again')
    if os.path.isfile(path) and not os.access(path, os.R_OK):
        ui.fail(f'{path} cannot be read; left untouched. Give yourself read access to it or move it away, then run '
                f'{run.RERUN} again')


def fail_unowned(path):
    ui.fail(f'{path} does not match any known Whisptastic file or install manifest; left untouched. Move or back it up '
            f'yourself, then run {run.RERUN} again')


def back_up_pre_manifest(path):
    if not manifest.backup_dir:
        manifest.backup_dir = f'{run.TARGET}/.bak.{time.strftime("%Y%m%d%H%M%S")}'
        os.makedirs(manifest.backup_dir, exist_ok=True)
    backup = f'{manifest.backup_dir}/{path[len(run.TARGET) + 1:]}'
    os.makedirs(os.path.dirname(backup), exist_ok=True)
    must('cp', '-p', '--', path, backup)
    ui.info(f'Backed up pre-manifest {path} to {backup}')


def put(role, mode, path, content, new='', group=None):
    """Write a file only if its content differs and ownership is proven (defense in depth after preflight).
    Returns same, todo or written. With a group the caller says what happened."""
    refuse_unowned(role, path)
    sha = ''
    if os.path.isfile(path):
        sha = file_sha256(path)  # hashed now, not taken from FILE_SHA: the file may have changed since the preflight
        new = new or sha_of(content)

    def done(state, say_it, message):
        if group is None:
            say_it(message)
        elif group is not SILENT:
            group.add(state, path)
        return state

    if sha and new == sha:
        manifest.record(path, sha)
        return done('same', ui.ok, path)
    if os.path.isfile(path) and not is_owned(role, path, sha) and (not run.CHECK or not manifest.unreadable):
        fail_unowned(path)
    if run.CHECK:
        return done('todo', ui.todo, f'{path} missing or different')
    if os.path.isfile(path) and role == 'target' and manifest.pre_manifest and not manifest.matches(path, sha):
        back_up_pre_manifest(path)
    kept.keep(path)
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    handle, stage = tempfile.mkstemp(prefix='.whisptastic-put.', dir=folder)
    kept.temporary.append(stage)
    with os.fdopen(handle, 'wb') as file:
        file.write(content)
    os.chmod(stage, mode)
    sha = file_sha256(stage)
    must('sync', '--', stage)  # or a power cut can leave an empty file under the listed name
    manifest.note(path, sha)
    must('mv', '-f', '--', stage, path)
    run.switched = True
    manifest.record(path, sha)
    return done('written', ui.ok, f'{path} written')


def check_manifest_usable():
    """An unreadable or odd manifest stops the run, except that --check goes on and says what it could not check."""
    path = run.MANIFEST
    shown = disp(path)
    if os.path.isfile(path) and not os.path.islink(path) and not os.access(path, os.R_OK):
        if run.CHECK and run.SHELL_INT != 'off':
            manifest.unreadable = True
            return
        again = run.RERUN
        repair = f'Move {shown} out of the way, then run {again} again'
        if run.SHELL_INT != 'off' and run.IN_TARGET:
            repair = fresh_copy(path)
        repair = repair[:1].lower() + repair[1:]
        if run.SHELL_INT == 'off':
            raise SystemExit(complain(f'{shown} cannot be read. Restore permissions on it, then run {again} again. Or '
                                      f'{repair}. Afterward, put the manifest back and restore its permissions before '
                                      'updating.') or 1)
        complain(f'{shown} cannot be read. Restore permissions on it, then run {again} again. To replace it, {repair}.')
        raise SystemExit(1)
    if os.path.islink(path) or (os.path.exists(path) and not (os.path.isfile(path) and os.access(path, os.R_OK)
                                                             and os.access(path, os.W_OK))):
        problem = ('is a symlink and was left untouched' if os.path.islink(path)
                   else 'is not a readable, writable regular file')
        if run.IN_TARGET and not run.IS_CHECKOUT:
            complain(f'{shown} {problem}. {fresh_copy(path)}.')
        else:
            complain(f'{shown} {problem}. Move it out of the way, then run {run.RERUN} again.')
        raise SystemExit(1)


def is_pre_manifest_install():
    """A genuine install of 1.0.0..1.14.2 in TARGET, before .install-manifest.sha256 existed."""
    if run.SHELL_INT == 'off' or os.path.exists(run.MANIFEST):
        return False
    if not (os.path.isdir(run.TARGET) and not os.path.islink(run.TARGET)):
        return False
    for name in ('install.sh', 'VERSION'):
        path = f'{run.TARGET}/{name}'
        if not (os.path.isfile(path) and os.access(path, os.R_OK) and not is_foreign_link(path)):
            return False
    if b'# Whisptastic installer' not in read_bytes(f'{run.TARGET}/install.sh'):
        return False
    return bool(re.search(rb'(?m)^[0-9]+\.[0-9]+\.[0-9]+$', read_bytes(f'{run.TARGET}/VERSION')))
