# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage 8: does the installed Whisptastic open, and do its keys arrive? Followed by the summary and the last lines."""
import os
import re
import stat
import sys
import tempfile

from .agents import desktop_path, herdr_binary
from .base import call, complain, disp, key_block, output, own_python, run, say
from .check import fresh_copy
from .manifest import kept, manifest
from .shell_rc import shell
from .system import ask
from .ui import ui


def window_is_open():
    return output(*own_python('-Es', f'{run.HERE}/opencheck.py', 'running'))[0] == 0


def opencheck(*args, env=None):
    """(status, what it printed)."""
    return output(*own_python('-Es', f'{run.TARGET}/opencheck.py', *args), env=env, stderr=None)


def key_check(prompt, key):
    return call(*own_python('-Es', f'{run.TARGET}/opencheck.py', 'key', run.OPEN_LOG, prompt, key))


def is_tty():
    return sys.stdin.isatty() and sys.stdout.isatty()


def before_switching():
    """The opening check needs the window lock, and a window still dictating would go on with the old program. A window
    whose text is finished has given the lock up: the update goes ahead, and that preview runs the old program until it
    closes."""
    if run.CHECK or not window_is_open():
        return
    if is_tty():
        say()
        while window_is_open():
            if ask(f'Whisptastic is open. Close its window, then press {key_block("Enter")}: ') is None:
                break
    if window_is_open():
        ui.fail(f'Whisptastic is open. Close its window and run {run.RERUN} again. Nothing was switched over.')


def has_desktop():
    socket = os.environ.get('WAYLAND_DISPLAY', '')
    if not socket:
        return False
    if not socket.startswith('/'):
        socket = f'{os.environ.get("XDG_RUNTIME_DIR", "")}/{socket}'
    try:
        return stat.S_ISSOCK(os.stat(socket).st_mode)
    except OSError:
        return False


class Opening:
    window = ''  # opened, failed, no-desktop, no-wayland, or empty: not tried
    key = ''  # works, extra, fallback, none, off, or empty: not tested
    right_ctrl_miss = False


result = Opening()


def window_failed(reason):
    repair, again = f'Run {run.RERUN} to repair', f'run {run.RERUN} again'
    if run.CHECK:
        repair = f'Run {run.RERUN} again after fixing the problem'
    if run.IN_TARGET:
        repair = fresh_copy(*run.changed_paths)
        again = repair[:1].lower() + repair[1:]
    result.window = 'failed'
    ui.fail_item('the window did not open')
    complain(f'        {disp(reason)}')
    if run.CHECK:
        complain(f'        {repair}. To see the whole error, start {disp(run.HOME + "/.local/bin/whisptastic")} in a '
                 'terminal.')
    else:
        complain(f'        log: {disp(run.OPEN_LOG)}\n        Read it, then {again}.')


def check_window(env=None):
    status, reason = opencheck('menu', desktop_path(), run.OPEN_LOG, env=env)
    if status:
        window_failed(reason)
        return
    ui.ok('opened from the menu entry')
    status, reason = opencheck('rightctrl', run.OPEN_LOG, env=env)
    if status == 0:
        ui.ok(f'opened through the {key_block("Right Ctrl")} path')
    elif status == 3:
        result.key = 'off'
        ui.info(reason)
    else:
        window_failed(reason)
        return
    result.window = 'opened'


def key_place():
    """Which program receives the keys here, with its version, for the message about a key that did not arrive."""
    if os.environ.get('HERDR_ENV') == '1':
        version = ''
        herdr = herdr_binary()
        if herdr:
            version = output(herdr, '--version', stderr=None)[1].split('\n')[0]
        return re.sub('^herdr ', 'Herdr ', version or 'Herdr')
    version, name = '', os.environ.get('TERM_PROGRAM', '')
    if name:
        version = os.environ.get('TERM_PROGRAM_VERSION', '')
    else:
        name = output(*own_python('-I', '-c', 'import sys; sys.path.insert(0, sys.argv[1]); import keytest\n'
                                  'print(keytest.detect()[0] or "")', run.TARGET))[1]
    return (name or 'this terminal') + (f' {version}' if version else '')


def check_key():
    """Only a press that was received counts."""
    tested = False
    enter = key_block('Enter')
    right = key_block('Right Ctrl')
    if result.key != 'off':
        status = key_check(f'Press {right} now ({enter} skips)', 'rightctrl')
        if status == 0:
            result.key = 'works'
            ui.ok(f'{right} works here')
            return
        if status == 3:
            ui.info(f'{right} not tested')
        else:
            tested = result.right_ctrl_miss = True
            ui.info(f'{right} did not open it here')
            if os.environ.get('HERDR_ENV') == '1':
                say(f'        You are inside {key_place()}. {right} reaches it only when Herdr was started')
                say('        after this install (whisptastic-agent herdr, or plain herdr with the shell integration).')
            else:
                say(f'        You are in {key_place()}.')
    if run.EXTRA_KEY:
        extra = key_block(run.EXTRA_KEY)
        status = key_check(f'Press {extra} now ({enter} skips)', 'extra')
        if status == 0:
            result.key = 'extra'
            ui.ok(f'{extra} works here')
            return
        if status == 3:
            ui.info(f'{extra} not tested')
        else:
            tested = True
            ui.info(f'{extra} did not open it here')
    fallback = key_block('Ctrl+Alt+V')
    status = key_check(f'Press {fallback} now ({enter} skips)', 'ctrlaltv')
    if status == 0:
        result.key = 'fallback'
        ui.ok(f'{fallback} works here')
    elif status == 3:
        ui.info(f'{fallback} not tested')
        if tested:
            result.key = 'none'
        elif result.key != 'off':
            result.key = ''
    else:
        result.key = 'none'
        ui.info(f'{fallback} did not open it either')


def ask_shell_integration():
    answer = ask(f'{key_block("Right Ctrl")} for plain claude and codex too? [Y/n] ')
    if answer is None:
        return
    os.makedirs(run.STATE_DIR, exist_ok=True)
    yes = not answer.strip() or re.fullmatch(r'[Yy]([Ee][Ss])?', answer.strip())
    with open(run.ANSWER_FILE, 'w', encoding='utf-8') as file:
        file.write('yes\n' if yes else 'no\n')
    if not yes:
        ui.info(f'left as it is; {run.BASE_RERUN} --shell-integration turns it on later')
        return
    run.SHELL_INT = 'on'
    if shell.has_fish():
        conf = shell.fish_conf
        # not check_put_target: a fish file of the user's must not count as a conflict of the verified install
        if not os.path.lexists(conf) or shell.fish_ours:
            shell.want_fish = True
        elif os.path.isfile(conf) and not os.access(conf, os.R_OK):
            ui.todo(f'{conf} cannot be read and was kept. Give yourself read access to it or move it away, then run '
                    f'{run.BASE_RERUN} --shell-integration for fish')
        else:
            ui.todo(f"{conf} is not Whisptastic's and was kept: move it away and run {run.BASE_RERUN} "
                    '--shell-integration for fish')
    shell.apply()
    manifest.save()


def new_log():
    os.makedirs(run.STATE_DIR, exist_ok=True)
    if os.path.lexists(run.OPEN_LOG):
        os.unlink(run.OPEN_LOG)
    with open(run.OPEN_LOG, 'wb'):
        pass


def stage():
    """Stage 8."""
    run.OPEN_LOG = f'{run.STATE_DIR}/open.log'
    if manifest.unreadable or not run.own_modules_trusted:
        ui.info('not checked: installed helpers could not be verified')
    elif window_is_open():
        ui.info('not checked: Whisptastic is open (close its window to check it)')
    elif run.CHECK and ui.todos > ui.changed_todos:
        ui.info('not checked: the installation is missing or not up to date')
    elif not has_desktop():
        if os.environ.get('DISPLAY'):
            result.window = 'no-wayland'
            ui.info('not opened: this shell is on X11 without a Wayland display; Whisptastic needs a Wayland session')
        else:
            result.window = 'no-desktop'
            ui.info('not opened: this shell has no desktop (SSH or a text console)')
        ui.info(f'open Whisptastic from the app menu on the desktop, or run {run.CHECK_RERUN} in a terminal there')
    elif run.CHECK:
        # nothing in the home folder may change: a log and a cache of the check's own
        handle, run.OPEN_LOG = tempfile.mkstemp()
        os.close(handle)
        kept.temporary.append(run.OPEN_LOG)
        cache = tempfile.mkdtemp()
        kept.temporary.append(cache)
        check_window(env={**os.environ, 'XDG_CACHE_HOME': cache})
    else:
        new_log()
        check_window()
    if result.window not in ('opened', 'failed'):
        ui.stage.note = 'not opened'

    if result.window == 'failed':
        if kept.dir:
            kept.restore()
            if kept.restored:
                ui.ok(f'{run.INSTALLED_VERSION or "the earlier version"} is back in place')
    else:
        kept.discard()
        releases_done()
        ctrl_space_notice()

    if result.window == 'opened' and is_tty() and not run.CHECK:
        ui.direct = True  # notes about a key press belong under its prompt
        run.install_done = True
        if os.environ.get('TERM', 'dumb') == 'dumb':
            ui.info(f'Key not checked: run {run.RERUN} again in a normal terminal to check it.')
        elif os.environ.get('WHISPTASTIC_RELAY'):
            ui.info('keys not tested: this shell runs inside an agent started by Whisptastic')
        else:
            check_key()
        if not run.SHELL_INT and not os.path.exists(run.ANSWER_FILE) and not shell.active:
            ask_shell_integration()
    ui.close_stage()
    if result.right_ctrl_miss and run.SERVICE_OFFER:
        ui.info(run.SERVICE_OFFER)


def releases_done():
    """The update holds, so releases older than the one before are no longer needed."""
    from . import releases
    releases.prune()
    manifest.save()


def ctrl_space_notice():
    notice = f'{run.STATE_DIR}/ctrl-space-notice'
    installed = run.INSTALLED_VERSION
    updated = installed != run.THIS_VERSION
    if run.CHECK or os.path.exists(notice) or (installed and not updated):
        return
    if installed and updated and call(*own_python(
            '-I', '-c', 'import sys; sys.path.insert(0, sys.argv[1]); import hotkey; '
            'sys.exit(0 if "dictation_key" not in hotkey.read_settings() else 1)', run.HERE)) == 0:
        ui.info(f'The new extra key is {key_block("Ctrl+Space")}; Settings › Dictation key can restore '
                f'{key_block("Meta+Space")}.')
    os.makedirs(run.STATE_DIR, exist_ok=True)
    with open(notice, 'w', encoding='utf-8'):
        pass


def summary():
    if run.CHECK or ui.todos or ui.conflicts or ui.failures:
        open_stages = ui.summary()
    if ui.failures or ui.conflicts:
        text = f'{ui.E_ERR}Setup failed: {ui.failures} failure(s), {ui.conflicts} conflict(s)'
        if ui.todos:
            text += f', {ui.todos} open item(s)'
        complain(f'{text}. See diagnosis above.{ui.E_RST}')
        if result.window == 'failed' and not run.CHECK:
            if kept.restored:
                complain(f'{run.THIS_VERSION} was not installed.')
            else:
                complain(f'{run.THIS_VERSION} is installed but not working: its window did not open.')
        raise SystemExit(1)
    if run.CHECK and ui.todos:
        word = 'stage' if open_stages == 1 else 'stages'
        say(f'{ui.TODO}Incomplete or outdated installation: {ui.todos} open items in {open_stages} {word}.{ui.RST}')
        if ui.todos > ui.changed_todos:
            rest = ' the rest' if ui.changed_todos else ''
            say(f'Run {run.APPLY_RERUN} to update or repair{rest}.')
        raise SystemExit(1)
    if ui.todos:
        say(f'{ui.todos} open items (see TODO above).')
    if not run.CHECK:
        start_lines()
    proof()


def start_lines():
    # the first agent found, so the line never names one that is not there; OMP has no launcher of its own
    first = run.first_agent or 'claude'
    agent = {'claude': 'whisptastic-agent claude', 'omp': 'omp'}.get(first, f'{first}-voice')
    launcher = 'whisptastic'
    if f'{run.HOME}/.local/bin' not in os.environ.get('PATH', '').split(':'):
        launcher = '~/.local/bin/whisptastic'
        if agent != 'omp':
            agent = f'~/.local/bin/{agent}'
    elif shell.active and first not in ('pi', 'omp'):
        agent = f'{first} in a new terminal'
    say('\nRestart agents that are already running.')
    say(f'Start with: {launcher}, or {agent}')
    for removed in run.removed_commands:
        say(f'Removed: {removed}.')


def proof():
    """The last line says what was proven."""
    verb = 'is installed (check only)' if run.CHECK else 'is installed'
    right = key_block('Right Ctrl', ui.OK)
    if result.window == 'opened':
        if result.key == 'works':
            text = f'and has opened. {right} works here.'
        elif result.key in ('extra', 'fallback'):
            key = key_block('Ctrl+Alt+V' if result.key == 'fallback' else run.EXTRA_KEY, ui.OK)
            if result.right_ctrl_miss:
                text = f'and has opened. {right} does not work here, use {key}.'
            else:
                text = f'and has opened. Use {key} here.'
        elif result.key == 'none':
            text = 'and has opened. None of the tested keys arrived here.'
        elif result.key == 'off':
            text = f'and has opened. {right} dictation is switched off.'
        else:
            text = f'and has opened. {right} not tested.'
    elif result.window == 'no-wayland':
        text = 'but was not opened: this shell has no Wayland session.'
    elif result.window == 'no-desktop':
        text = 'but was not opened: this shell has no desktop.'
    else:
        text = 'but was not opened.'
    say(f'{ui.OK}Whisptastic {run.THIS_LABEL} {verb} {text}{ui.RST}')
