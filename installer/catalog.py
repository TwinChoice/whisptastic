# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The model catalog, models.json: the single source of file, id, URL, SHA-256 and size of each model.

It is checked the way the app checks it (backend.load_catalog, strict): one bad entry stops the installer instead of
installing from half a catalog. Importing a module runs it, so the installed copy first compares backend.py and i18n.py
with its file list; if one differs or cannot be compared, only the JSON is read, and --check and an install go on to the
file check, which says what to do.
"""
import hashlib
import json
import os
import re
from pathlib import Path

from .base import join_comma, output, own_python, run, stop
from .check import fresh_copy
from .manifest import real_file

# Run on its own, because a Python module loaded before reading the catalog could no longer be hidden by a foreign file
# in the folder, and that file would go unnamed. The second pass decides whose fault a failure is: without files that
# hide a Python module, such as a json.py of the user, an intact file can no longer fail because of them.
READ_CATALOG = r'''
import os, sys
here, bypass = sys.argv[1], sys.argv[2] == "bypass"
started_with = set(sys.modules)
sys.path.insert(len(sys.path) if bypass else 0, here)
from pathlib import Path

def deepest_here(exc):
    import traceback
    found = None
    for frame in traceback.extract_tb(exc.__traceback__):
        if os.path.dirname(os.path.abspath(frame.filename)) == os.path.abspath(here):
            found = os.path.basename(frame.filename)
    return found

try:
    import i18n
    if not (isinstance(getattr(i18n, "STRINGS", None), dict) and callable(getattr(i18n, "t", None))):
        sys.exit(5)
except Exception:
    sys.exit(5)
try:
    compile((Path(here) / "backend.py").read_text(encoding="utf-8"), str(Path(here) / "backend.py"), "exec")
except Exception:
    sys.exit(6)
try:
    import backend
    if not hasattr(backend, "load_catalog"):
        sys.exit(6)
    load_catalog = backend.load_catalog
except Exception as exc:
    sys.exit(5 if deepest_here(exc) == "i18n.py" else 3)
try:
    catalog = load_catalog(Path(here) / "models.json", strict=True)
    lines = [(m["id"], m["file"], m["sha256"], m["bytes"], int(m.get("default", False)), m["url"]) for m in catalog]
except ValueError:
    import json
    try:
        entries = json.loads((Path(here) / "models.json").read_text(encoding="utf-8"))["models"]
        if not isinstance(entries, list):
            sys.exit(8)
    except Exception:
        sys.exit(8)
    try:
        if any(isinstance(entry, dict) and any(isinstance(entry.get(k), str) and entry[k] not in backend.STRINGS
               for k in backend.TEXT_FIELDS) for entry in entries):
            sys.exit(4)
    except Exception:
        pass
    sys.exit(7)
except Exception as exc:  # load_catalog itself is cut off or a helper failed unexpectedly
    sys.exit(5 if deepest_here(exc) == "i18n.py" else 3)
if not any(line[4] for line in lines):
    sys.exit(7)
if bypass:
    from importlib.machinery import PathFinder
    hiding = set()
    for name in set(sys.modules) - started_with:
        spec = None if "." in name else PathFinder.find_spec(name, [here])
        if spec and spec.origin and not (getattr(sys.modules[name], "__file__", None) or "").startswith(here + os.sep):
            hiding.add(os.path.relpath(spec.origin, here).split(os.sep)[0])
    if hiding:
        print("\n".join(sorted(hiding)))
        sys.exit(9)
for line in lines:
    print(*line)
'''


def listed_line(line):
    return re.fullmatch(rb'([0-9a-f]{64})\s\s(/.*)', line)


def changed_modules():
    """The names of backend.py and i18n.py that differ from the file list, or None if it does not cover both."""
    names = ('i18n.py', 'backend.py')
    # Hashed before the list is read: an update running meanwhile lists a new hash before it replaces the file.
    found = {name: hashlib.sha256((Path(run.HERE) / name).read_bytes()).hexdigest() for name in names}
    listed = {name: set() for name in names}
    try:
        if os.path.islink(run.MANIFEST):
            return None
        lines = Path(run.MANIFEST).read_bytes().splitlines()
    except OSError:
        return None
    # Any home folder will do: after a rename the list still names the old one.
    wanted = {name: b'/' + os.fsencode(os.path.relpath(real_file(f'{run.TARGET}/{name}'), run.HOME)) for name in names}
    for line in lines:
        entry = listed_line(line)
        for name in names:
            if entry and entry[2].endswith(wanted[name]):
                listed[name].add(entry[1].decode())
    changed = [name for name in names
               if listed[name] and (found[name] not in listed[name]
                                    or os.path.realpath(f'{run.HERE}/{name}') !=
                                    os.path.realpath(f'{run.TARGET}/{name}'))]
    return changed if changed or all(listed.values()) else None


def plain_catalog():
    """The entries without the two modules, checked as far as the installer needs it."""
    entries = json.loads((Path(run.HERE) / 'models.json').read_text(encoding='utf-8'))['models']
    fields = (('id', r'[a-z0-9-]{1,40}'), ('file', r'ggml-[A-Za-z0-9._-]{1,80}\.bin'), ('sha256', r'[0-9a-f]{64}'),
              ('bytes', r'[1-9][0-9]{0,15}'), ('url', r'https://[A-Za-z0-9._/-]+'))
    for entry in entries:
        if not all(re.fullmatch(pattern, str(entry[field])) for field, pattern in fields):
            raise ValueError(entry)
    if not any(entry.get('default', False) is True for entry in entries):
        raise ValueError('no default model')
    return entries


def helper_state(name):
    """match, changed or unknown for one file under HERE."""
    if not (run.IN_TARGET and os.path.isfile(run.MANIFEST) and os.access(run.MANIFEST, os.R_OK)
            and not os.path.islink(run.MANIFEST)):
        return 'unknown'
    path = real_file(f'{run.TARGET}/{name}')
    with open(run.MANIFEST, 'rb') as manifest:
        lines = manifest.read().split(b'\n')
    suffix = b'  ' + os.fsencode(path)
    if not any(line.endswith(suffix) for line in lines):
        return 'unknown'
    sha = hashlib.sha256((Path(run.HERE) / name).read_bytes()).hexdigest()
    return 'match' if sha.encode() + suffix in lines else 'changed'


def stop_on(name, problem):
    """Only for a file that is at fault, never for one the file list proves intact."""
    if helper_state(name) == 'match':
        stop(f'{name} does not work, although it is unchanged since the installation, stopping. {fresh_copy()}.')
    stop(f'{name} {problem}, stopping. {fresh_copy(f"{run.TARGET}/{name}")}.')


def read(mode, folder=None):
    flags = ['-I'] + (['-S'] if mode == 'bypass' else [])
    return output(*own_python(*flags, '-c', READ_CATALOG, folder or run.HERE, mode),
                  stderr=None if mode == 'bypass' else -3)


def load():
    """Fills run.MODELS ({id: entry}), run.MODEL_IDS and run.REQUIRED_MODEL; returns whether backend.py and i18n.py
    could be taken as verified."""
    for name in ('models.json', 'backend.py', 'i18n.py'):
        path = f'{run.HERE}/{name}'
        if not (os.path.isfile(path) and os.access(path, os.R_OK)):
            stop(f'{name} is missing or cannot be read, stopping. {fresh_copy(f"{run.TARGET}/{name}")}.')
    status, lines, own_modules = 0, [], 'trusted'  # or unlisted, or changed and the names
    if run.IN_TARGET and not run.IS_CHECKOUT:
        changed = changed_modules()
        own_modules = ('unlisted' if changed is None else ' '.join(['changed', *changed]) if changed else 'trusted')
        if changed is None or changed:
            try:
                lines = [f'{m["id"]} {m["file"]} {m["sha256"]} {m["bytes"]} {int(m.get("default", False) is True)} '
                         f'{m["url"]}' for m in plain_catalog()]
            except Exception:
                status = 8
    if own_modules.startswith('changed') and (run.LIST_MODELS or status):  # the file check is never reached
        names = own_modules.split()[1:]
        stop(f'Changed since it was installed, and needed for this run: {join_comma(names)}. '
             f'{fresh_copy(*[f"{run.TARGET}/{name}" for name in names])}.')
    hiding_dir = run.HERE
    if own_modules == 'trusted':
        status, text = read('plain')
        if status:
            status, text = read('bypass')
        lines = text.split('\n') if text else []
        if not status and run.IN_TARGET and not run.IS_CHECKOUT:
            from . import releases
            active = releases.active()
            if active and os.path.realpath(active) != os.path.realpath(run.HERE):
                rel_status, rel_text = read('bypass', active)
                if rel_status == 9:
                    status, lines, hiding_dir = 9, (rel_text.split('\n') if rel_text else []), active
    if status == 9:
        where = hiding_dir.replace(f'{run.HOME}/', '~/', 1)
        hiding = ', '.join(f'{where}/{name}' for name in lines)
        stop(f'Not part of Whisptastic, but in the way of a Python module it needs, stopping: {hiding}. Move what is '
             f'named here out of the way, then run {run.RERUN} again.')
    elif status == 5:
        stop_on('i18n.py', 'is damaged')
    elif status == 6:
        stop_on('backend.py', 'is damaged')
    elif status == 8:
        stop_on('models.json', 'is invalid')
    elif status in (3, 4):
        first, second = (('i18n.py', 'backend.py') if status == 3 else ('i18n.py', 'models.json'))
        a, b = helper_state(first), helper_state(second)
        if a == 'changed' and b == 'match':
            stop_on(first, 'is damaged' if status == 3 else 'may be damaged')
        if a == 'match' and b == 'changed':
            stop_on(second, 'is damaged' if status == 3 else 'is invalid')
        what = 'backend.py or i18n.py is damaged' if status == 3 else 'models.json or i18n.py is invalid'
        stop(f'Could not determine whether {what}, stopping. {fresh_copy()}.')
    elif status:
        m, b = helper_state('models.json'), helper_state('backend.py')
        if b == 'changed' and m == 'match':
            stop_on('backend.py', 'is damaged')
        elif not run.IN_TARGET or (m == 'changed' and b == 'match'):
            stop_on('models.json', 'is invalid')
        stop(f'Could not determine whether models.json or backend.py is at fault, stopping. {fresh_copy()}.')
    for line in lines:
        model, file, sha, size, default, url = line.split(' ')
        run.MODEL_IDS.append(model)
        run.MODELS[model] = {'file': file, 'url': url, 'sha256': sha, 'bytes': int(size)}
        if default == '1':
            run.REQUIRED_MODEL = model
    return own_modules == 'trusted'
