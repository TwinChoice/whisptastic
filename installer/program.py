# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage 5: the program files, their compiled bytecode and the files earlier releases left behind."""
import os
import shutil
import subprocess
import tempfile

from . import releases
from .base import call, run
from .manifest import Group, drop_listed, kept, manifest, put
from .ui import ui

# Each module comes after the ones it imports, so an update of an install without releases, cut off between two files,
# still starts.
PROGRAM_FILES = [
    'i18n.py', 'keyservice.py', 'backend.py', 'hotkey.py', 'dictionary.py', 'sound.py', 'ipc.py', 'bridge.py',
    'whisptasticd.py', 'keytest.py',
    'opencheck.py', 'voice.py', 'settings_window.py', 'relay.py', 'start_voice.py', 'start_relay.py',
    'voice.css', 'harness.mjs', 'agent-editor', 'codex-editor', 'draft-editor', 'find-program.sh',
    'right-ctrl-service', 'whisptastic-keys.service',
    'shell-init.sh', 'shell-init.fish', 'whisptastic.svg', 'whisptastic-mark.svg',
    'icons/whisptastic-mini-symbolic.svg', 'icons/whisptastic-expand-symbolic.svg',
    'sounds/bell-window-system.oga', 'sounds/bell-window-system.oga.license',
    'sounds/dialog-error.oga', 'sounds/dialog-error.oga.license',
    'sounds/dialog-error-serious.oga', 'sounds/dialog-error-serious.oga.license',
    'LICENSE', 'LICENSES/CC-BY-SA-4.0.txt', 'THIRD_PARTY.md', 'SECURITY.md',
    'installer/__init__.py', 'installer/base.py', 'installer/ui.py', 'installer/check.py', 'installer/manifest.py',
    'installer/releases.py', 'installer/shell_rc.py', 'installer/engine.py', 'installer/models.py',
    'installer/catalog.py', 'installer/system.py', 'installer/program.py', 'installer/legacy.py',
    'installer/agents.py', 'installer/opening.py', 'installer/main.py', 'installer/legacy_hashes.json',
    'installer/extensions/pi.ts', 'installer/extensions/omp.ts',
    'install.sh', 'models.json', 'VERSION', 'CHANGELOG.md',
]
PROGRAM_BINS = ['whisptastic', 'whisptastic-agent', 'codex-voice', 'agent-voice', 'opencode-voice', 'aider-voice',
                'agy-voice', 'pi-voice', 'omp-voice', 'grok-voice']
LAUNCHERS = [name for name in PROGRAM_BINS if name != 'agent-voice']
EXECUTABLE = ('right-ctrl-service', 'install.sh')
FOLDERS = ('', 'sounds', 'LICENSES', 'icons', 'bin', 'installer', 'installer/extensions')
OLD_TEST_FILES = [
    'test_voice.py', 'test_install.py', 'tests/fixtures/herdr-voice-v1.6.2.tar.gz',
    'tests/fixtures/v1.4.0/whisptastic-pill-symbolic.svg', 'tests/fixtures/v1.4.0/whisptastic-studio-symbolic.svg',
    'tests/fixtures/v1.13.2/claude-editor',
]

COMPILE = '''
import importlib.util, os, py_compile, sys
source, target, out, *names = sys.argv[1:]
for name in names:
    path = importlib.util.cache_from_source(os.path.join(target, name))
    py_compile.compile(os.path.join(source, name), os.path.join(out, os.path.basename(path)),
                       os.path.join(target, name), doraise=True,
                       invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
    print(path)
'''


def program_files():
    """(path below the program folder, content, mode) of everything an install or update puts there."""
    files = []
    for name in PROGRAM_FILES:
        mode = 0o700 if name.endswith('-editor') or name in EXECUTABLE else 0o600
        with open(f'{run.HERE}/{name}', 'rb') as file:
            files.append((name, file.read(), mode))
    for name in PROGRAM_BINS:
        with open(f'{run.HERE}/bin/{name}', 'rb') as file:
            files.append((f'bin/{name}', file.read(), 0o700))
    if run.THIS_COMMIT:
        files.append(('COMMIT', os.fsencode(run.THIS_COMMIT + '\n'), 0o600))
    return files


def pyc_blocked(path):
    return os.path.islink(path) or (os.path.exists(path) and not (os.path.isfile(path) and os.access(path, os.R_OK)))


def keeps_unchangeable(directory):
    """Whether a __pycache__ has to stay as it is, such as one root left behind."""
    if not run.CHECK:
        call('chmod', '700', '--', directory, stderr=subprocess.DEVNULL)  # fails on a folder root left behind
    if os.access(directory, os.R_OK | os.W_OK | os.X_OK):
        return False
    ui.info(f'kept {directory} (no permission to change it); Python may compile at every start')
    return True


def compile_modules(folder, changed_files=()):
    """Without bytecode every start compiles the modules again. Checked hashes make Python compare the source itself, so
    a module replaced or put back without its bytecode never runs old code. The program runs without bytecode too, so
    whatever is in the way inside __pycache__ is kept and never stops an update."""
    cache = f'{folder}/__pycache__'
    if os.path.islink(cache) or (os.path.exists(cache) and not os.path.isdir(cache)):
        ui.info(f'kept {cache} (not a folder); Python may compile at every start')
        return
    if os.path.isdir(cache) and keeps_unchangeable(cache):
        return
    # a start_*.py runs as the main script, which Python never caches
    modules = [name for name in PROGRAM_FILES
               if name.endswith('.py') and '/' not in name and not name.startswith('start_')]
    out = tempfile.mkdtemp()
    kept.temporary.append(out)
    try:
        built = subprocess.run(['/usr/bin/python3', '-I', '-B', '-c', COMPILE, run.HERE, folder, out, *modules],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
    except (OSError, subprocess.CalledProcessError):
        ui.info('Python files not compiled; Python may compile at every start')
        return
    wanted, changed = set(), 0
    group = Group()
    for path in os.fsdecode(built.stdout).split('\n'):
        if not path:
            continue
        wanted.add(path)
        name = os.path.basename(path)
        # The changed module is an open item itself, and nothing but moving it away closes that one.
        if run.CHECK and f'{name.split(".")[0]}.py' in changed_files:
            continue
        if pyc_blocked(path):
            ui.info(f'kept {path} (not a readable file); Python may compile this module at every start')
            continue
        with open(f'{out}/{name}', 'rb') as file:
            changed += put('pyc', 0o600, path, file.read(), group=group) != 'same'
    # Bytecode of a module no longer shipped, or of the Python before an upgrade, or of an install without releases
    stems = {module[:-3] for module in modules}
    directories = [cache]
    flat = f'{run.TARGET}/__pycache__'
    if flat != cache and not (os.path.isdir(flat) and not os.path.islink(flat) and keeps_unchangeable(flat)):
        directories.append(flat)
    old = []
    for directory in directories:
        if os.path.isdir(directory) and not os.path.islink(directory):
            old += [f'{directory}/{name}' for name in sorted(os.listdir(directory)) if name.endswith('.pyc')]
    old += [path for path in manifest.map if path.endswith('.pyc') and os.path.dirname(path) in directories]
    for path in old:
        if path in wanted:
            continue
        if not (path in manifest.map
                or (os.path.exists(path) and os.path.basename(path).split('.')[0] in stems)):
            continue
        wanted.add(path)
        if pyc_blocked(path):
            ui.info(f'kept {path} (not a readable file)')
            continue
        if os.path.lexists(path):
            changed += 1
        if not run.CHECK:
            drop_listed(path)
    if not changed:
        return
    if run.CHECK:
        ui.todo(f'{changed} compiled Python files missing or outdated')
    else:
        ui.ok(f'{changed} compiled Python files updated')


def collapse_files(items):
    """Top-level names, then one entry per folder."""
    top, folders = [], {}
    for item in items:
        if '/' not in item:
            top.append(item)
        else:
            folders.setdefault(item.split('/')[0] + '/', []).append(item)
    return top + [names[0] if len(names) == 1 else f'{folder} ({len(names)} files)'
                  for folder, names in folders.items()]


def stage(changed_files):
    """Stage 5."""
    if run.IN_TARGET:
        ui.ok(f'already running from {run.TARGET}')
        compile_modules(releases.program_dir(), changed_files)
    else:
        files = program_files()
        changed = [rel for rel, content, _ in files if not releases.same(rel, content)]
        total, updated = len(files), len(changed)
        same = total - updated
        if run.CHECK:
            if updated:
                ui.todo_group(updated, f'update {updated} of {total} files', f'{updated} of {total} to update:',
                              collapse_files(changed))
                if same:
                    ui.ok(f'{same} up to date')
            else:
                ui.ok(f'all {total} files up to date')
        elif updated and same:
            ui.ok(f'{updated} updated, {same} unchanged')
        elif updated:
            ui.ok(f'{updated} installed')
        else:
            ui.ok(f'all {total} unchanged')
        old_tests()
        if run.CHECK:
            compile_modules(releases.program_dir(), changed_files)
        else:
            run.previous_release = releases.active()
            releases.install(files, compile_modules)
    if not run.CHECK:  # the folders are created with the umask, or were by an earlier release
        directories = [f'{run.TARGET}/{name}'.rstrip('/') for name in FOLDERS]
        active = releases.active()
        if active:
            directories += [run.RELEASES, *(f'{active}/{name}'.rstrip('/') for name in FOLDERS)]
        for directory in directories:
            if os.path.isdir(directory) and not os.path.islink(directory):
                os.chmod(directory, 0o700)


def old_tests():
    found = 0
    for name in OLD_TEST_FILES:
        path = f'{run.TARGET}/{name}'
        if not os.path.lexists(path):
            continue
        if not manifest.matches(path):
            ui.info(f'kept {path} (not recognized as an installed test file)')
            continue
        found += 1
        if not run.CHECK:
            drop_listed(path)
    if found and run.CHECK:
        ui.todo(f'{found} old test files (removed on install)')
    elif found:
        for name in ('tests/fixtures/v1.4.0', 'tests/fixtures/v1.13.2', 'tests/fixtures', 'tests'):
            try:
                os.rmdir(f'{run.TARGET}/{name}')
            except OSError:
                pass
        ui.ok(f'{found} old test files removed')
