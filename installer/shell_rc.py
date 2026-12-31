# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""Shell integration (--shell-integration), only on request, then kept and refreshed by later runs until
--no-shell-integration.

bash and zsh source shell-init.sh through a marked block at the end of their startup file, fish reads its own conf.d
file, which sources shell-init.fish. Both name the file through $HOME, so the block holds no path that would need quoting
and does nothing once Whisptastic is gone. Each startup file is backed up before it changes; nothing outside the block is
touched.
"""
import os
import re
import time

from .base import disp, run, stop, which
from .manifest import SILENT, drop_listed, is_known_fish_conf, kept, put
from .ui import ui

RC_BLOCK = '''# >>> whisptastic >>>
# Whisptastic shell integration: plain claude, codex, agy, opencode and aider start with dictation.
# ~/.local/share/whisptastic/install.sh --no-shell-integration removes this block.
if [ -r "$HOME/.local/share/whisptastic/shell-init.sh" ]; then . "$HOME/.local/share/whisptastic/shell-init.sh"; fi
# <<< whisptastic <<<
'''
FISH_BLOCK = '''# >>> whisptastic >>>
# Whisptastic shell integration: plain claude, codex, agy, opencode and aider start with dictation.
# ~/.local/share/whisptastic/install.sh --no-shell-integration removes this file.
if test -r ~/.local/share/whisptastic/shell-init.fish
    source ~/.local/share/whisptastic/shell-init.fish
end
# <<< whisptastic <<<
'''
START, END = b'# >>> whisptastic >>>', b'# <<< whisptastic <<<'
MARKERS = "'# >>> whisptastic >>>' to '# <<< whisptastic <<<'"


class Unchanged(Exception):
    """The startup file cannot be changed; nothing was written."""


def rc_block(mode, path):
    """The marked block in a bash or zsh startup file.

    state returns absent (no file), off (no block), current, outdated (another version's block), broken (markers
    unpaired or repeated) or unreadable (a dangling link or something other than a file); add and remove raise on the
    last two and change nothing. add and remove return the backup they made before changing the file, or '' when there
    was nothing to change. A new file gets its folder ($ZDOTDIR may not exist yet). Everything outside the block stays
    byte for byte, so remove after add restores the file (except a final newline add had to supply). A startup file kept
    as a symlink (dotfile manager) stays one: its target is edited.
    """
    block = RC_BLOCK.encode()
    real = os.path.realpath(path)
    odd = os.path.lexists(path) and not os.path.isfile(real)
    try:
        if odd:  # never written through a dangling link or into something else
            raise PermissionError
        with open(real, 'rb') as file:
            data = file.read()
    except FileNotFoundError:
        data = None
    except OSError:
        if mode == 'state':
            return 'unreadable'
        raise Unchanged from None
    lines = data.splitlines(keepends=True) if data is not None else []
    starts = [i for i, line in enumerate(lines) if line.rstrip(b'\r\n') == START]
    ends = [i for i, line in enumerate(lines) if line.rstrip(b'\r\n') == END]
    if data is None:
        state = 'absent'
    elif not starts and not ends:
        state = 'off'
    elif len(starts) != 1 or len(ends) != 1 or ends[0] < starts[0]:
        state = 'broken'
    else:
        old = b''.join(lines[starts[0]:ends[0] + 1])
        state = 'current' if old.rstrip(b'\r\n') == block.rstrip(b'\n') else 'outdated'
    if mode == 'state':
        return state
    if state == 'broken':
        raise Unchanged
    if mode == 'add' and state != 'current':
        if state == 'outdated':
            new = b''.join(lines[:starts[0]]) + block + b''.join(lines[ends[0] + 1:])
        else:
            new = (data or b'') + (b'\n' if data and not data.endswith(b'\n') else b'') + block
    elif mode == 'remove' and state in ('current', 'outdated'):
        new = b''.join(lines[:starts[0]] + lines[ends[0] + 1:])
    else:
        return ''
    backup = ''
    try:
        file_mode = 0o600
        if data is None:
            os.makedirs(os.path.dirname(real), exist_ok=True)
        else:
            file_mode = os.stat(real).st_mode & 0o7777
            stamp, n = time.strftime('%Y%m%d%H%M%S'), 0
            while True:
                backup = f'{real}.before-whisptastic.{stamp}' + (f'.{n}' if n else '')
                try:
                    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, file_mode)
                    break
                except FileExistsError:
                    n += 1
            with os.fdopen(fd, 'wb') as file:
                file.write(data)
        replace_file(real, new, file_mode)
    except OSError as error:
        stop_line = f'{path}: {error.strerror}'
        print(stop_line, file=__import__('sys').stderr, flush=True)
        raise Unchanged from None
    return backup


def replace_file(real, data, mode):
    tmp = f'{real}.whisptastic-tmp'
    try:
        os.unlink(tmp)  # a leftover of a crashed run, or something planted: never written through
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as file:
        file.write(data)
    os.chmod(tmp, mode)
    os.replace(tmp, real)  # atomic: a program starting now reads the old or the new file, never half of one


class Shell:
    """The startup files this run looks at, and what they hold."""

    def __init__(self):
        self.states = {}
        self.fish_ours = self.want_fish = False
        self.active = False  # a startup file or the fish file loads the integration now
        self.found = False  # a shell to add it to
        self.files_unreadable = False

    def setup(self):
        home = run.HOME
        self.bash_rc = f'{home}/.bashrc'
        self.zsh_rc = f'{os.environ.get("ZDOTDIR") or home}/.zshrc'
        if not self.zsh_rc.startswith('/'):
            self.zsh_rc = f'{home}/.zshrc'
        self.fish_dir = f'{os.environ.get("XDG_CONFIG_HOME") or home + "/.config"}/fish'
        if not self.fish_dir.startswith('/'):
            self.fish_dir = f'{home}/.config/fish'
        self.fish_conf = f'{self.fish_dir}/conf.d/whisptastic.fish'
        # Every startup file that got the integration, one per line: a later shell may lack the ZDOTDIR or
        # XDG_CONFIG_HOME it was installed with, and --no-shell-integration still has to reach it.
        self.rc_files = [self.bash_rc, self.zsh_rc]
        self.fish_elsewhere = []
        files = run.SHELL_FILES
        if run.SHELL_INT == 'off':
            state = run.STATE_DIR
            if os.path.isdir(state) and not os.path.islink(state) and not os.access(state, os.R_OK | os.X_OK):
                stop(f'{disp(state)} is not readable and writable. Restore permissions on it, then run {run.RERUN} again.')
            elif os.path.islink(files):
                stop(f'{disp(files)} is a symlink; refusing to read or overwrite it. Remove the link, then run '
                     f'{run.RERUN} again.')
            elif os.path.exists(files) and not os.path.isfile(files):
                stop(f'{disp(files)} exists and is not a regular file. Move or remove it yourself, then run {run.RERUN} '
                     'again.')
            elif os.path.isfile(files) and not os.access(files, os.R_OK):
                stop(f'{disp(files)} cannot be read. Restore permissions on it, then run {run.RERUN} again.')
        if os.path.isfile(files) and not os.path.islink(files):
            if not os.access(files, os.R_OK):
                self.files_unreadable = True
                return
            with open(files, 'rb') as listed:
                entries = os.fsdecode(listed.read()).split('\n')
            for line in entries:
                if line.startswith('~/'):
                    line = f'{home}/{line[2:]}'
                if re.fullmatch(r'/.*/\.(zshrc|bashrc)', line):
                    if line not in (self.bash_rc, self.zsh_rc):
                        self.rc_files.append(line)
                elif re.fullmatch(r'/.*/fish/conf\.d/whisptastic\.fish', line):
                    if line != self.fish_conf:
                        self.fish_elsewhere.append(line)

    def note_file(self, entry):
        if run.CHECK or self.files_unreadable:
            return
        if entry.startswith(f'{run.HOME}/'):  # below the home folder as ~/, so a renamed home never points back
            entry = f'~/{entry[len(run.HOME) + 1:]}'
        if os.path.isfile(run.SHELL_FILES):
            with open(run.SHELL_FILES, 'rb') as listed:
                if os.fsencode(entry) in listed.read().split(b'\n'):
                    return
        os.makedirs(run.STATE_DIR, exist_ok=True)
        kept.keep(run.SHELL_FILES)
        with open(run.SHELL_FILES, 'ab') as listed:
            listed.write(os.fsencode(entry) + b'\n')

    def probe(self):
        self.login = os.path.basename(run.LOGIN_SHELL)
        self.states = {}
        for rc in self.rc_files:
            try:
                self.states[rc] = rc_block('state', rc)
            except (OSError, Unchanged):
                self.states[rc] = 'unreadable'
        self.fish_ours = (os.path.isfile(self.fish_conf) and not os.path.islink(self.fish_conf)
                          and is_known_fish_conf(self.fish_conf))
        self.want_fish = False  # write or refresh conf.d/whisptastic.fish
        if run.SHELL_INT == 'on':
            self.want_fish = self.has_fish()
        elif not run.SHELL_INT and self.fish_ours:
            self.want_fish = True

    def has_fish(self):
        return os.path.isdir(self.fish_dir) or self.login == 'fish' or which('fish') is not None

    def apply(self):
        self.active = self.found = False
        again = run.RERUN
        if self.files_unreadable:
            ui.todo(f'{run.SHELL_FILES} cannot be read, so shell integration was not changed. Restore permissions on it, '
                    f'then run {again}')
            return
        off = run.SHELL_INT == 'off'
        for rc in self.rc_files:
            state = self.states[rc]
            wanted = False  # a startup file that is there, or the login shell's
            if run.SHELL_INT == 'on' and rc in (self.bash_rc, self.zsh_rc):
                wanted = (os.path.isfile(rc) or (rc == self.bash_rc and self.login == 'bash')
                          or (rc == self.zsh_rc and self.login == 'zsh'))
            if not run.SHELL_INT and state in ('current', 'outdated'):
                wanted = True
            self.found |= wanted
            if state == 'broken':
                ui.todo(f'{rc}: the Whisptastic block markers are unpaired; left untouched. Remove the lines from '
                        f'{MARKERS} yourself, then run {again} again')
            elif state == 'unreadable':
                # Only a file the integration should go into, or may still be in, is worth a note.
                if wanted or (off and os.path.lexists(rc)):
                    ui.todo(f'{rc} cannot be read or is not a regular file (a dangling link?); left untouched, shell '
                            f'integration not changed there. Fix or remove it, then run {again}')
            elif off:
                if state not in ('current', 'outdated'):
                    continue
                if run.CHECK:
                    ui.todo(f'shell integration in {rc} (removed with --no-shell-integration)')
                    continue
                kept.keep(os.path.realpath(rc))
                try:
                    backup = rc_block('remove', rc)
                    ui.changed(f'shell integration removed from {rc} (backup: {backup})')
                except Unchanged:
                    ui.todo(f'could not remove the shell integration from {rc}. Check that you may write to it, then run '
                            f'{again}, or remove the lines from {MARKERS} yourself')
            elif wanted:
                if state == 'current':
                    self.note_file(rc)
                    ui.ok(f'shell integration in {rc}')
                    self.active = True
                    continue
                if run.CHECK:
                    ui.todo(f'shell integration missing or outdated in {rc}')
                    continue
                kept.keep(os.path.realpath(rc))
                try:
                    backup = rc_block('add', rc)
                except Unchanged:
                    ui.todo(f'could not add the shell integration to {rc}. Check that you may write to it, then run '
                            f'{again}')
                    continue
                self.active = True
                self.note_file(rc)
                what = f'backup: {backup}' if backup else 'new file'
                ui.changed(f'shell integration added to {rc} ({what})')
        self.apply_fish(off, again)
        if run.SHELL_INT == 'on' and not self.found:
            ui.info(f'no startup file for bash, zsh or fish found (login shell: {self.login or "unknown"}), shell '
                    'integration not added')
        elif self.active and run.SHELL_INT == 'on' and not run.CHECK:
            ui.detail('plain claude, codex, agy, opencode and aider start with dictation in shells opened from now on '
                      '(new terminals, new Herdr panes)')
        elif not self.active and not run.SHELL_INT:
            ui.detail(f'optional: {run.BASE_RERUN} --shell-integration lets plain claude, codex, agy, opencode and aider '
                      'start with dictation')

    def apply_fish(self, off, again):
        conf = self.fish_conf
        if off and os.path.lexists(conf):
            if self.fish_ours and run.CHECK:
                ui.todo(f'{conf} (removed with --no-shell-integration)')
            elif self.fish_ours:
                drop_listed(conf)
                ui.changed(f'{conf} removed')
            elif os.path.isfile(conf) and not os.access(conf, os.R_OK):
                ui.todo(f'{conf} cannot be read and was kept. Give yourself read access to it, then run {again}, or '
                        'delete it yourself')
            else:
                ui.todo(f"{conf} differs from Whisptastic's and was kept: delete it yourself to turn the fish integration "
                        'off')
        elif self.want_fish:
            self.found = True
            if put('fish_conf', 0o644, conf, FISH_BLOCK.encode()) != 'todo':
                self.note_file(conf)
                self.active = True
        for conf in self.fish_elsewhere:
            if not (off and os.path.isfile(conf) and not os.path.islink(conf)):
                continue
            if not os.access(conf, os.R_OK):
                ui.todo(f'{conf} cannot be read and was kept. Give yourself read access to it, then run {again}, or '
                        'delete it yourself')
            elif not is_known_fish_conf(conf):
                ui.todo(f"{conf} differs from Whisptastic's and was kept: delete it yourself to turn the fish integration "
                        'off')
            elif run.CHECK:
                ui.todo(f'{conf} (removed with --no-shell-integration)')
            else:
                drop_listed(conf)
                ui.changed(f'{conf} removed')


shell = Shell()
