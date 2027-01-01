# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The program files live in releases/<version>/, which nothing writes to once it is in use, and `current` names the
active one. An update fills a new folder and then moves `current`, one rename: a start before it gets the earlier
release as a whole, a start after it the new one. Every program path keeps its old name as a link through `current`, so
launchers, extensions and shell files need no change.

The first move from an install with its files in the program folder is not one step: after the switch it replaces them
with those links one by one, and a run killed in between leaves old and new mixed until the next run.

VERSION is also a plain file in the program folder: an earlier get-whisptastic.sh refuses to install an older release by
reading it and takes no link for it.
"""
import os
import re
import shutil

from .base import must, run
from .manifest import (SILENT, back_up_pre_manifest, fail_unowned, file_sha256, is_link_into_release, is_owned, kept,
                       manifest, put, refuse_unowned, sha_of)
from .ui import ui

PLAIN = ('VERSION',)  # copied into the program folder as well as into the release


def active():
    """The folder of the active release, or '' for none."""
    if not os.path.islink(run.CURRENT):
        return ''
    parts = os.readlink(run.CURRENT).split('/')
    if len(parts) != 2 or parts[0] != 'releases' or parts[1] in ('', '.', '..'):
        return ''
    folder = f'{run.RELEASES}/{parts[1]}'
    return folder if os.path.isdir(folder) and not os.path.islink(folder) else ''


def program_dir():
    """Where the program runs from: the active release, or the folder itself in a checkout or before the first one."""
    return active() or run.TARGET


def link_target(rel):
    return '../' * rel.count('/') + f'current/{rel}'


def linked(rel):
    return is_link_into_release(f'{run.TARGET}/{rel}')


def holds(folder, rel, sha):
    path = f'{folder}/{rel}'
    return os.path.isfile(path) and not os.path.islink(path) and file_sha256(path) == sha


def unknown_files(folder, wanted):
    """Full paths of anything inside a release folder that does not belong to `wanted` (bytecode in __pycache__ aside)."""
    allowed_dirs = {''}
    for rel in wanted:
        parent = os.path.dirname(rel)
        while parent:
            allowed_dirs.add(parent)
            parent = os.path.dirname(parent)
    found = []

    def onerror(err):
        found.append(err.filename or folder)

    for root, dirs, names in os.walk(folder, followlinks=False, onerror=onerror):
        rel_root = '' if root == folder else os.path.relpath(root, folder)
        kept_dirs = []
        for name in sorted(dirs):
            if rel_root == '' and name == '__pycache__':
                continue
            full = f'{root}/{name}'
            rel = f'{rel_root}/{name}'.lstrip('/')
            if os.path.islink(full) or rel not in allowed_dirs:
                found.append(full)
            else:
                kept_dirs.append(name)
        dirs[:] = kept_dirs
        for name in sorted(names):
            if rel_root == '' and name == '__pycache__':
                continue
            full = f'{root}/{name}'
            rel = f'{rel_root}/{name}'.lstrip('/')
            if os.path.islink(full) or rel not in wanted:
                found.append(full)
    return sorted(dict.fromkeys(found))


def choose(files):
    """The folder for these files: the active one if it holds exactly them, else one that no run has used for anything
    else. A run that was stopped leaves a partly filled one, which the next takes up again."""
    wanted = {rel for rel, _, _ in files}
    now = active()
    if now and not unknown_files(now, wanted) and all(holds(now, rel, sha_of(content)) for rel, content, _ in files):
        return now
    version = re.sub(r'[^0-9A-Za-z.+_-]', '', run.THIS_VERSION).lstrip('.') or 'unknown'
    number = 1
    while True:
        folder = f'{run.RELEASES}/{version}' + (f'-{number}' if number > 1 else '')
        if not os.path.lexists(folder):
            return folder
        if (folder != now and os.path.isdir(folder) and not os.path.islink(folder)
                and not unknown_files(folder, wanted)
                and all(not os.path.lexists(f'{folder}/{rel}') or holds(folder, rel, sha_of(content))
                        for rel, content, _ in files)):
            return folder
        number += 1


def switch(folder):
    if active() == folder:
        return
    kept.keep(run.CURRENT)
    tmp = f'{run.TARGET}/.current.tmp.{os.getpid()}'
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(f'releases/{os.path.basename(folder)}', tmp)
    kept.temporary.append(tmp)
    must('mv', '-Tf', '--', tmp, run.CURRENT)
    run.switched = True


def link(rel):
    path = f'{run.TARGET}/{rel}'
    if linked(rel):
        return
    kept.keep(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f'{os.path.dirname(path)}/.whisptastic-link.{os.getpid()}'
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(link_target(rel), tmp)
    kept.temporary.append(tmp)
    must('mv', '-Tf', '--', tmp, path)
    manifest.forget(path)  # the file of an install before releases is gone
    run.switched = True


def check_replaceable(files):
    """Before the first write: every program file in the way is Whisptastic's own or the same as the new one."""
    for rel, content, _ in files:
        path = f'{run.TARGET}/{rel}'
        refuse_unowned('target', path)
        if not os.path.isfile(path):
            continue
        sha = file_sha256(path)
        if sha == sha_of(content):
            continue
        if not is_owned('target', path, sha):
            fail_unowned(path)
        if manifest.pre_manifest and not manifest.matches(path, sha):
            back_up_pre_manifest(path)


def same(rel, content):
    path = f'{run.TARGET}/{rel}'
    return os.path.isfile(path) and file_sha256(path) == sha_of(content)


def install(files, before_switch):
    """files: (path below the program folder, content, mode), each after the ones it imports."""
    check_replaceable(files)
    folder = choose(files)
    os.makedirs(folder, exist_ok=True)
    for rel, content, mode in files:
        put('target', mode, f'{folder}/{rel}', content, group=SILENT)
    before_switch(folder)
    must('sync', '-f', '--', folder)  # the whole release is on disk before anything points at it
    switch(folder)
    for rel, content, mode in files:
        if rel in PLAIN:
            put('target', mode, f'{run.TARGET}/{rel}', content, group=SILENT)
        else:
            link(rel)
    wanted = {rel for rel, _, _ in files}
    for folder_name in ('', 'bin', 'icons', 'sounds', 'LICENSES', 'installer', 'installer/extensions'):
        directory = f'{run.TARGET}/{folder_name}'.rstrip('/')
        if not os.path.isdir(directory) or os.path.islink(directory):
            continue
        for name in os.listdir(directory):
            rel = f'{folder_name}/{name}'.lstrip('/')
            # A file this release no longer ships: its link leads nowhere now.
            if rel not in wanted and is_link_into_release(f'{run.TARGET}/{rel}'):
                kept.drop(f'{run.TARGET}/{rel}')


def prune():
    """Keeps the active release and the one before it, for a program that still runs. Of the older ones only what the
    manifest proves to be Whisptastic's is removed."""
    now = active()
    if not now or run.CHECK:
        return
    others = [f'{run.RELEASES}/{name}' for name in os.listdir(run.RELEASES)]
    others = [f for f in others if f != now and os.path.isdir(f) and not os.path.islink(f)]
    others.sort(key=lambda f: (f == run.previous_release, os.stat(f).st_mtime_ns), reverse=True)
    for folder in others[1:]:
        for root, dirs, names in os.walk(folder, topdown=False):
            cache = os.path.basename(root) == '__pycache__'
            for name in names:
                path = f'{root}/{name}'
                if (cache and name.endswith('.pyc') and path in manifest.map) or manifest.matches(path):
                    os.unlink(path)
                    manifest.forget(path)
            try:
                os.rmdir(root)
            except OSError:
                pass
        if not os.path.isdir(folder):
            for path in [p for p in manifest.map if p.startswith(f'{folder}/')]:
                manifest.forget(path)
