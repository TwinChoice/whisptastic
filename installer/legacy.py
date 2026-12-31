# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""What earlier releases left behind. Before 1.7.0 Whisptastic lived under the name herdr-voice. Settings move over once;
old files are removed only if their content is proven to be Whisptastic's own, the old folder only file by file and never
if it is a git checkout, so nothing foreign is ever deleted."""
import os

from .base import must, run
from .manifest import (SILENT, editor_forwarder, file_sha256, is_known_extension, is_known_launcher,
                       is_known_old_claude_editor, is_known_pre17_file, kept, manifest, put, read_bytes,
                       refresh_menu_caches)
from .ui import ui

OLD_FILES = [
    'backend.py', 'i18n.py', 'voice.py', 'settings_window.py', 'voice.css', 'harness.mjs', 'whisptastic.svg',
    'whisptastic-mark.svg', 'whisptastic-pill-symbolic.svg', 'whisptastic-studio-symbolic.svg',
    'icons/whisptastic-mini-symbolic.svg', 'icons/whisptastic-expand-symbolic.svg', 'test_voice.py', 'README.md',
    'README.de.md', 'MODELLE.md', 'MODELS.md', 'LICENSE', 'THIRD_PARTY.md', 'SECURITY.md', 'install.sh', 'models.json',
    'VERSION', 'CHANGELOG.md', 'bin/herdr-voice', 'bin/claude-voice',
]


def old_folder_may_be_touched():
    old, home = run.OLD_TARGET, run.HOME
    return (not os.path.islink(f'{home}/.local') and not os.path.islink(f'{home}/.local/share')
            and os.path.isdir(old) and not os.path.islink(old) and os.path.realpath(old) != run.HERE
            and not os.path.lexists(f'{old}/.git'))


def is_recognized_old_target():
    if not old_folder_may_be_touched():
        return False
    install = f'{run.OLD_TARGET}/install.sh'
    if os.path.isfile(install) and not os.path.islink(install) and os.access(install, os.R_OK):
        if b'Whisptastic' in read_bytes(install):
            return True
    return manifest.matches(f'{run.OLD_TARGET}/claude-editor')


def regular(path):
    return os.path.isfile(path) and not os.path.islink(path)


def retire(path, reason):
    if run.CHECK:
        ui.todo(f'{path} ({reason}, removed on install)')
        return
    kept.drop(path)
    ui.ok(f'{path} removed ({reason})')
    if path == f'{run.HOME}/.local/bin/claude-voice':
        run.removed_commands.append('claude-voice, use whisptastic-agent claude instead')
    elif path == f'{run.HOME}/.local/bin/herdr-voice':
        run.removed_commands.append('herdr-voice, use whisptastic instead')


def is_old_launcher(name, path):
    return regular(path) and (manifest.matches(path) or is_known_launcher(name, file_sha256(path)))


def cleanup():
    home = run.HOME
    old_config, new_config = f'{home}/.config/herdr-voice', f'{home}/.config/whisptastic'
    if os.path.isdir(old_config) and not os.path.islink(old_config):
        if os.path.lexists(new_config):
            ui.todo(f'Old settings {old_config} next to {new_config}: check the old folder and delete it')
        elif run.CHECK:
            ui.todo(f'Settings {old_config} will move to {new_config}')
        else:
            kept.moved_from, kept.moved_to = old_config, new_config
            must('mv', '--', old_config, new_config)
            ui.changed(f'Settings moved to {new_config}')
    old = f'{home}/.local/bin/herdr-voice'
    if os.path.lexists(old):
        if is_old_launcher('herdr-voice', old):
            retire(old, 'old launcher')
        else:
            ui.info(f'kept {old} (not recognized as a Whisptastic launcher)')
    claude_voice()
    claude_editor()
    for old in (f'{home}/.pi/agent/extensions/herdr-voice.ts', f'{home}/.omp/agent/extensions/herdr-voice.ts'):
        if not os.path.lexists(old):
            continue
        if is_known_extension('old', old):
            retire(old, 'old extension, /voice would exist twice')
        else:
            ui.info(f'kept {old} (not recognized as a Whisptastic extension)')
    if old_folder_may_be_touched():
        if is_recognized_old_target():
            old_folder()
        else:
            ui.info(f'kept {run.OLD_TARGET} (not recognized as an old Whisptastic folder)')
    elif os.path.lexists(run.OLD_TARGET):
        ui.info(f'kept {run.OLD_TARGET} (linked, a checkout, or the current source folder)')
    if not run.CHECK:
        refresh_menu_caches()


def claude_voice():
    """Before the rename the Claude launcher was called claude-voice and its editor adapter claude-editor. Both names
    contain Anthropic's product name and were replaced by whisptastic-agent claude and agent-editor. The old launchers
    are removed only if proven Whisptastic's own (install manifest or known hash), so nothing stale stays on PATH."""
    launcher = f'{run.HOME}/.local/bin/claude-voice'
    found = []
    for old in (launcher, f'{run.TARGET}/bin/claude-voice'):
        if not os.path.lexists(old):
            continue
        if is_old_launcher('claude-voice', old):
            found.append(old)
        else:
            ui.info(f'kept {old} (not recognized as a Whisptastic launcher; start Claude with whisptastic-agent claude)')
    if len(found) > 1:
        if run.CHECK:
            ui.todo_group(len(found), f'remove {len(found)} old claude-voice launchers',
                          f'{len(found)} old claude-voice launchers to remove')
        else:
            for old in found:
                kept.drop(old)
                if old == launcher:
                    run.removed_commands.append('claude-voice, use whisptastic-agent claude instead')
            ui.ok(f'{len(found)} old claude-voice launchers removed')
    elif found:
        retire(found[0], 'old launcher, now whisptastic-agent claude')


def claude_editor():
    """A claude-editor in the program folder that is Whisptastic's own becomes a two-line forwarder: Claude sessions
    started before the rename still call it as their $VISUAL until they are restarted. A changed one stays."""
    old = f'{run.TARGET}/claude-editor'
    if run.IN_TARGET or not os.path.lexists(old):
        return
    if not is_known_old_claude_editor(old):
        ui.info(f'kept {old} (not recognized as a Whisptastic editor; whisptastic-agent claude uses agent-editor)')
        return
    state = put('old_ed', 0o755, old, editor_forwarder(), group=SILENT)
    if state == 'same':
        ui.ok('claude-editor forwards to agent-editor')
    elif state == 'todo':
        ui.todo('claude-editor to replace with a forwarder to agent-editor')
    else:
        ui.ok('claude-editor now forwards to agent-editor')


def old_folder():
    base = run.OLD_TARGET
    for name in OLD_FILES:
        old = f'{base}/{name}'
        if '/' in name and os.path.islink(f'{base}/{name.split("/")[0]}'):
            ui.info(f'kept {old} (parent directory is a symlink)')
        elif os.path.lexists(old):
            if is_known_pre17_file(name, old):
                retire(old, 'old program folder')
            else:
                ui.info(f'kept {old} (not a recognized original)')
    # Claude sessions started before 1.7.0 still call this editor (their $VISUAL). It stays as a two-line forwarder to
    # the new one, so Ctrl+G in those sessions still opens an editor until they are restarted.
    old = f'{base}/claude-editor'
    if is_known_pre17_file('claude-editor', old):
        put('legacy_ed', 0o755, old, editor_forwarder())
    elif manifest.matches(old):
        ui.ok(f'{old} (legacy editor forwarder)')
    elif os.path.lexists(old):
        ui.info(f'kept {old} (not a recognized original editor)')
    if not run.CHECK:
        for name in ('icons', 'bin'):
            try:
                os.rmdir(f'{base}/{name}')
            except OSError:
                pass
    if leftovers(base):
        ui.todo(f'{base} still holds other files, please check it yourself')


def leftovers(base):
    for folder, directories, files in os.walk(base):
        for name in [*directories, *files]:
            entry = os.path.join(folder, name)
            rel = entry[len(base) + 1:]
            if os.path.isdir(entry) and not os.path.islink(entry):
                if rel not in ('bin', 'icons'):
                    return True
            elif rel == 'claude-editor' and manifest.matches(entry):
                pass
            elif not (run.CHECK and is_known_pre17_file(rel, entry)):
                return True
    return False
