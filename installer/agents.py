# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stages 6 and 7: launchers, icon, menu entry, the Pi and OMP extensions, shell integration, the Herdr binding of old
releases and the table of agents found."""
import os
import time

from .base import call, join_comma, key_block, output, own_python, quiet, run, which
from .legacy import cleanup
from .manifest import FILE_SHA, SILENT, Group, desktop_entry, extension, kept, manifest, put, read_bytes
from .program import LAUNCHERS
from .shell_rc import shell
from .ui import ui


def icon_path():
    return f'{run.HOME}/.local/share/icons/hicolor/scalable/apps/whisptastic.svg'


def desktop_path():
    return f'{run.HOME}/.local/share/applications/whisptastic.desktop'


def launcher_stage():
    """Stage 6."""
    group = Group(f'{run.HOME}/.local/bin')
    for name in LAUNCHERS:
        put('launcher', 0o755, f'{run.HOME}/.local/bin/{name}', read_bytes(f'{run.HERE}/bin/{name}'),
            FILE_SHA.get(f'{run.HERE}/bin/{name}', ''), group)
    changed, same = group.changed, len(group.same)
    count = len(changed)
    total = count + same
    icon = put('icon', 0o644, icon_path(), read_bytes(f'{run.HERE}/whisptastic.svg'), group=SILENT)
    desktop = put('desktop', 0o644, desktop_path(), desktop_entry(), group=SILENT)
    icon_menu_open = 0
    changed_word = 'launcher' if count == 1 else 'launchers'
    same_word = 'launcher' if same == 1 else 'launchers'
    unchanged = icon == 'same' and desktop == 'same'
    if run.CHECK:
        if count:
            note = f'update {changed[0]}' if count == 1 else f'update {count} launchers'
            ui.todo_group(count, note, f'{count} {changed_word} to update:', changed)
            if same:
                ui.ok(f'{same} {same_word} up to date')
        else:
            ui.ok(f'all {total} launchers up to date')
        if unchanged:
            ui.ok('icon and menu entry')
        else:
            if icon == 'todo':
                ui.todo('icon to update')
                icon_menu_open += 1
            if desktop == 'todo':
                ui.todo('menu entry to update')
                icon_menu_open += 1
            if icon == 'same':
                ui.ok('icon up to date')
            if desktop == 'same':
                ui.ok('menu entry up to date')
    elif count and unchanged:
        kept_part = f', {same} unchanged' if same else ''
        ui.ok(f'{count} {changed_word} updated{kept_part}, icon and menu entry unchanged')
    elif not count and unchanged:
        ui.ok(f'all {total} launchers, icon and menu entry unchanged')
    else:
        if count and same:
            ui.ok(f'{count} {changed_word} updated, {same} unchanged')
        elif count:
            ui.ok(f'{count} {changed_word} installed')
        else:
            ui.ok(f'all {total} launchers unchanged')
        if icon == 'written' and desktop == 'written':
            ui.ok('icon and menu entry written')
        elif icon == 'written':
            ui.ok('icon updated, menu entry unchanged')
        elif desktop == 'written':
            ui.ok('menu entry updated, icon unchanged')
    before = ui.stage.todos
    cleanup()
    legacy_open = ui.stage.todos - before
    if run.CHECK:
        if count and legacy_open:
            ui.stage.first_open = f'update {count}, remove or replace {legacy_open} old'
        elif count and icon_menu_open:
            ui.stage.first_open = f'update {count} launchers, icon/menu'


def put_extension(role, folder, agent):
    if not os.path.isdir(folder):
        return 'absent'
    path = f'{folder}/extensions/whisptastic.ts'
    state = put(role, 0o644, path, extension(agent), group=SILENT)
    if state == 'todo':
        ui.todo(f'{path} missing or different')
    return state


def shell_path(path):
    """Herdr runs a binding through a shell: paths with blanks or shell characters were single-quoted."""
    return f"'{path}'" if any(c.isspace() or c in ';&|<>()*?[]#~!{}' for c in path) else path


def herdr_binary():
    found = which('herdr')
    local = f'{run.HOME}/.local/bin/herdr'
    if not found and os.path.isfile(local) and os.access(local, os.X_OK):
        return local
    return found or ''


REMOVE_BINDING = r'''
import os, sys
path, *commands = sys.argv[1:]
path = os.path.realpath(path)  # a config.toml kept as a symlink (dotfile manager) stays a symlink
with open(path, encoding="utf-8") as f:
    lines = f.read().split("\n")
out, i = [], 0
while i < len(lines):
    if lines[i].strip() == "[[keys.command]]":
        j = i + 1
        while j < len(lines) and lines[j].strip() and not lines[j].lstrip().startswith("["):
            j += 1
        if any(line in commands for line in lines[i + 1:j]):
            while out and out[-1].startswith("# Whisptastic:"):
                out.pop()
            while out and not out[-1].strip() and (j >= len(lines) or not lines[j].strip()):
                out.pop()
            i = j
            continue
    out.append(lines[i])
    i += 1
tmp = f"{path}.whisptastic-tmp"
try:
    os.unlink(tmp)  # a leftover of a crashed run, or something planted: never written through
except FileNotFoundError:
    pass
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as f:
    f.write("\n".join(out))
os.chmod(tmp, os.stat(path).st_mode & 0o7777)
os.replace(tmp, path)  # atomic: Herdr never sees a half-written config
'''


def has_binding(config, commands):
    try:
        lines = read_bytes(config).split(b'\n')
    except OSError:
        return False
    return any(os.fsencode(command) in lines for command in commands)


def herdr_binding():
    """Before 1.10.0 Whisptastic added a Herdr key binding for Ctrl+Alt+V. The relay in whisptastic-agent and
    codex-voice now handles the key in every terminal, Herdr included, so the binding is removed (backup first, restored
    if Herdr rejects the result)."""
    config = f'{run.HOME}/.config/herdr/config.toml'
    commands = [f'command = "{shell_path(f"{folder}/claude-editor")} --overlay"'
                for folder in (run.TARGET, run.OLD_TARGET)]
    if not (os.path.isfile(config) and has_binding(config, commands)):
        return
    if run.CHECK:
        ui.info('old Whisptastic key binding in Herdr is no longer needed (removed on install)')
        return
    kept.keep(os.path.realpath(config))
    backup = f'{config}.before-whisptastic.{time.strftime("%Y%m%d%H%M%S")}'
    if call('cp', '-p', '--', config, backup):
        raise SystemExit(1)
    call('/usr/bin/python3', '-I', '-B', '-c', REMOVE_BINDING, config, *commands)
    herdr = herdr_binary()
    if not has_binding(config, commands) and (not herdr or quiet(herdr, 'config', 'check')):
        # The running Herdr server is never touched: reloading it is the user's call.
        ui.changed(f'old Whisptastic key binding removed from Herdr (backup: {backup})')
        ui.info(f"Herdr uses it after 'herdr server reload-config' or its next start, then {key_block('Ctrl+Alt+V')} goes "
                'to the relay')
    else:
        if call('cp', '-p', '--', backup, config):
            raise SystemExit(1)
        ui.todo(f'could not remove the old Whisptastic key binding from {config}, previous state restored. Delete the '
                '[[keys.command]] entry that runs claude-editor there yourself')


def extra_key():
    if not run.own_modules_trusted:
        return ''
    status, text = output(*own_python(
        '-I', '-c', 'import sys; sys.path.insert(0, sys.argv[1]); import i18n, hotkey, keytest; '
        'i18n.set_language("en"); print(keytest.label(hotkey.configured()) if hotkey.configured() else "")', run.HERE),
        stderr=None)
    if status:
        raise SystemExit(status)
    return text


def agent_row(name, command):
    width = 37 if shell.active else 25
    ui.ok(f'{name:<12} {command:<{width}} {key_block(run.EXTRA_KEY or "Ctrl+Alt+V")}')


def start(plain, launcher):
    """How to start a harness with dictation, plain when the shell integration is on and covers it."""
    return f'{plain} (or {launcher})' if shell.active and plain else launcher


def local_program(name):
    path = f'{run.HOME}/.local/bin/{name}'
    return os.path.isfile(path) and os.access(path, os.X_OK)


def agent_stage():
    """Stage 7."""
    pi = put_extension('pi_ext', f'{run.HOME}/.pi/agent', 'pi')
    omp = put_extension('omp_ext', f'{run.HOME}/.omp/agent', 'omp')
    shell.apply()
    run.SERVICE_OFFER = ''
    service = f'{run.TARGET}/right-ctrl-service'
    if not manifest.unreadable and run.own_modules_trusted and os.access(service, os.X_OK):
        _, status = output(service, 'status', stderr=None)
        line = status.replace('Right Ctrl', key_block('Right Ctrl'))
        if 'not installed' in status:
            run.SERVICE_OFFER = line
            ui.detail(line)
        elif 'installed and running' in status:
            ui.detail(line)
        else:
            ui.info(line)
    herdr_binding()
    run.EXTRA_KEY = extra_key()
    found, missing = 0, []
    run.first_agent = ''
    for name, command, plain, launcher, local in (
            ('Claude Code', 'claude', 'claude', 'whisptastic-agent claude', True),
            ('Codex', 'codex', 'codex', 'codex-voice', False),
            ('OpenCode', 'opencode', 'opencode', 'opencode-voice', False),
            ('Aider', 'aider', 'aider', 'aider-voice', False),
            ('Antigravity', 'agy', 'agy', 'agy-voice', True),
            ('Grok', 'grok', '', 'grok-voice', True)):
        if which(command) or (local and local_program(command)):
            agent_row(name, start(plain, launcher))
            run.first_agent = run.first_agent or command
            found += 1
        else:
            missing.append(name)
    own_pi = f'{run.HOME}/bin/pi'
    pi_program = bool(which('pi') or (os.path.isfile(own_pi) and os.access(own_pi, os.X_OK)))
    if pi_program or pi != 'absent':
        if pi == 'written' and pi_program:
            command = 'extension updated, pi-voice'
        elif pi == 'written':
            command = 'extension updated'
        elif pi != 'absent' and pi_program:
            command = 'extension or pi-voice'
        elif pi != 'absent':
            command = 'extension'
        else:
            command = 'pi-voice'
        agent_row('Pi', command)
        if pi_program:
            run.first_agent = run.first_agent or 'pi'
        found += 1
    else:
        missing.append('Pi')
    if omp != 'absent':
        command = 'extension updated' if omp == 'written' else 'extension'
        if which('omp'):
            command += ', omp-voice' if omp == 'written' else ' or omp-voice'
        agent_row('OMP', command)
        if which('omp'):
            run.first_agent = run.first_agent or 'omp'
        found += 1
    else:
        missing.append('OMP')
    if os.access('/usr/bin/notify-send', os.X_OK):
        ui.ok('notify-send')
    else:
        ui.info('optional: notify-send (package libnotify, on Debian/Ubuntu libnotify-bin) shows a message when an agent '
                'did not take a text or Whisptastic is already open')
    if missing:
        ui.detail(f'not installed, skipped: {join_comma(missing)}')
    if not run.CHECK:
        unstarted = []
        if pi_program and pi == 'absent':
            unstarted.append('Pi')
        if omp == 'absent' and which('omp'):
            unstarted.append('OMP')
        if unstarted:
            ui.info(f'{join_comma(unstarted)}: start once, then run {run.RERUN} again')
    elif pi == 'absent' and omp == 'absent':
        ui.info(f'Pi and OMP extensions skipped (~/.pi/agent, ~/.omp/agent not found); after starting them, run '
                f'{run.APPLY_RERUN} to install them, then /reload in Pi or restart OMP')
    elif pi == 'absent':
        ui.info(f'Pi extension skipped (~/.pi/agent not found); after starting Pi, run {run.APPLY_RERUN} to install it, '
                'then /reload in Pi')
    elif omp == 'absent':
        ui.info(f'OMP extension skipped (~/.omp/agent not found); after starting OMP, run {run.APPLY_RERUN} to install '
                'it, then restart OMP')
    ui.stage.note = f'{found} found, {len(missing)} not installed'
    manifest.save()
