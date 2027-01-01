# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage 1: the packages and the computer. Every check looks at files and commands, not at package names."""
import json
import os
import re
import subprocess
import sys
import time

from .base import call, disp, key_block, output, own_python, quiet, run, say, which
from .ui import ui

WSLG_CONF = '''context.modules = [
  { name = libpipewire-module-pulse-tunnel
    args = {
      tunnel.mode = source
      pulse.server.address = "unix:/mnt/wslg/PulseServer"
      reconnect.interval.ms = 2000
      stream.props = { node.name = "wslg_microphone" node.description = "Windows microphone (WSLg)" media.class = "Audio/Source" priority.session = 2000 }
    } }
]
'''
AA_EDIT = 's/flags=(attach_disconnected)/flags=(attach_disconnected,mediate_deleted)/g'


def interactive():
    return sys.stdin.isatty() and sys.stdout.isatty()


def ask(prompt):
    """The answer to a question in the terminal, or None at end of input."""
    sys.stdout.flush()
    try:
        return input(prompt)
    except EOFError:
        return None


def yes(answer):
    return answer is not None and re.fullmatch(r'[Yy]([Ee][Ss])?', answer.strip()) is not None


def offer_packages(missing):
    """Shows the exact install command and runs it only after a yes in a terminal."""
    if run.CHECK or not run.PKG.startswith('sudo ') or not interactive():
        return False
    say(f'\nMissing: {missing}\nThis installs them, with your password:\n  {run.PKG} {run.BASE_PKGS}')
    if not yes(ask('Run it now? [y/N] ')):
        return False
    *first, install = run.PKG.split('; ')
    for command in first:
        call(*command.split())  # apt update: see install.sh
    return call(*install.split(), *run.BASE_PKGS.split()) == 0


def find_missing():
    missing = [name for name in ('python3', 'flock', 'sha256sum', 'curl', 'git', 'cmake', 'make', 'c++')
               if not which(name)]
    for name in ('bwrap', 'pw-record', 'pw-dump', 'prlimit', 'setpriv', 'findmnt'):
        path = f'{run.SYSTEM_BIN}/{name}'
        if not (os.path.isfile(path) and os.access(path, os.X_OK)):
            missing.append(name)
    if not quiet('/usr/bin/python3', '-I', '-B', '-c', 'import cairo, gi; gi.require_foreign("cairo"); '
                 'gi.require_version("Gtk", "4.0"); from gi.repository import Gtk'):
        missing.append('PyGObject with cairo/GTK 4')
    return missing


def is_wsl():
    if os.environ.get('WSL_DISTRO_NAME') or os.environ.get('WSL_INTEROP'):
        return True
    try:
        with open(run.WSL_OSRELEASE, encoding='utf-8', errors='replace') as file:
            release = file.read().lower()
    except OSError:
        return False
    return 'microsoft' in release or 'wsl' in release


def wsl_has_microphone():
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    if not runtime or not is_socket(f'{runtime}/pipewire-0'):
        return False
    try:
        out = subprocess.check_output([f'{run.SYSTEM_BIN}/pw-dump'], timeout=5, stderr=subprocess.DEVNULL)
        return any(((obj.get('info') or {}).get('props') or {}).get('media.class') == 'Audio/Source'
                   for obj in json.loads(out))
    except Exception:
        return False


def is_socket(path):
    try:
        import stat
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def wslg_conf():
    return f'{run.HOME}/.config/pipewire/pipewire.conf.d/60-wslg-microphone.conf'


def offer_wslg_microphone_bridge():
    conf = wslg_conf()
    if run.CHECK or not interactive():
        return
    if os.path.islink(conf):
        ui.info(f'{disp(conf)} is a symlink; leaving it untouched.')
        return
    if os.path.exists(conf):
        return
    say('\nWSL2 needs a PipeWire bridge file to reach the Windows microphone through WSLg:')
    say(f'  {disp(conf)}')
    say('This writes that file and restarts your user PipeWire session (pipewire and wireplumber).')
    say(f'Undo later: rm {disp(conf)} && systemctl --user restart pipewire wireplumber')
    if not yes(ask('Write it now? [y/N] ')):
        return
    try:
        os.makedirs(os.path.dirname(conf), exist_ok=True)
        if os.path.lexists(conf):
            print(f'{disp(conf)} already exists; leaving it untouched.', file=sys.stderr, flush=True)
            return
        with open(conf, 'x', encoding='utf-8') as file:
            file.write(WSLG_CONF)
    except OSError:
        return
    if which('systemctl'):
        quiet('systemctl', '--user', 'daemon-reload')
        quiet('systemctl', '--user', 'restart', 'pipewire', 'wireplumber')
        for _ in range(5):
            if wsl_has_microphone():
                break
            time.sleep(0.5)


def wsl_checks():
    ui.ok('WSL2 environment detected')
    ui.info('WSL2: Right Ctrl requires Windows Terminal 1.25 or later (Ctrl+Alt+V works in older versions). Only agents '
            'running inside WSL2 are reached.')
    if not is_socket(run.WSLG_PULSE_SOCKET):
        ui.todo(f'WSLg audio socket ({run.WSLG_PULSE_SOCKET}) not found; update WSL2 (wsl --update) and check Windows '
                'microphone permissions')
    elif wsl_has_microphone():
        ui.ok('WSL2 microphone arrives in PipeWire')
    else:
        offer_wslg_microphone_bridge()
        if wsl_has_microphone():
            ui.ok('WSL2 microphone arrives in PipeWire')
        elif not os.path.exists(wslg_conf()):
            ui.todo(f'No PipeWire microphone in WSL2; add {disp(wslg_conf())} (or run {run.APPLY_RERUN} interactively to '
                    'create it)')
        else:
            ui.todo('No PipeWire microphone in WSL2 yet; restart PipeWire (systemctl --user restart pipewire '
                    'wireplumber) and check Windows microphone permissions')


class Bwrap:
    def __init__(self):
        self.args = []
        self.error = ''

    def probe(self):
        try:
            done = subprocess.run([f'{run.SYSTEM_BIN}/bwrap', *self.args], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE)
        except OSError as error:
            self.error = f'{run.SYSTEM_BIN}/bwrap: {error.strerror}'
            return False
        self.error = done.stderr.decode('utf-8', 'replace').rstrip('\n')
        return done.returncode == 0

    def userns_error(self):
        return re.search(r'bwrap:.*(uid map|gid map|new namespace|loopback)', self.error.lower(), re.S) is not None

    def blocked_by_apparmor(self):
        if run.OS_ID != 'ubuntu' and ' ubuntu ' not in f' {run.OS_ID_LIKE} ':
            return False
        try:
            with open(run.BWRAP_AA_SYSCTL, encoding='utf-8') as file:
                if file.read().strip() != '1':
                    return False
        except OSError:
            return False
        return self.userns_error()


def aa_source_ok():
    """A profile header the edit does not match would be installed uncorrected."""
    status, edited = output('sed', AA_EDIT, run.BWRAP_AA_SRC)
    headers = [line for line in edited.split('\n') if re.match(r'\s*profile\s.*\{', line)]
    return bool(headers) and all('mediate_deleted' in line for line in headers)


def offer_bwrap_apparmor(bwrap):
    source, dest = run.BWRAP_AA_SRC, run.BWRAP_AA_DST
    if not bwrap.blocked_by_apparmor():
        return
    if run.CHECK or not run.PKG.startswith('sudo ') or not interactive():
        return
    if os.path.islink(dest) and not os.path.exists(dest):
        ui.info(f'{dest} is a broken symlink; leaving it untouched.')
        return
    if not os.path.exists(dest) and os.path.isfile(source) and not aa_source_ok():
        return
    say('\nbubblewrap user namespaces are blocked by Ubuntu AppArmor.')
    say('Note: loading bwrap-userns-restrict applies to all /usr/bin/bwrap callers.')
    if os.path.exists(dest):
        try:
            with open(dest, 'rb') as file:
                corrected = b'mediate_deleted' in file.read()
        except OSError:
            corrected = False
        if not corrected:
            say(f'Note: {dest} lacks mediate_deleted and can prevent Flatpak apps from saving files (LP #2072811).')
        say('This reloads the existing bwrap-userns-restrict profile, with your password:')
        say(f'  sudo apparmor_parser -r {dest}')
    else:
        say('This installs a copy with mediate_deleted added (LP #2072811 so Flatpak apps')
        say("can still save files; this copy will not receive Ubuntu's updates automatically),")
        say('with your password:')
        if not os.path.isfile(source):
            say('  sudo apt update; sudo apt install apparmor-profiles')
        say(f"  sed '{AA_EDIT}' {source} | sudo tee {dest} >/dev/null")
        say(f'  sudo apparmor_parser -r {dest}')
        say(f'Undo later: sudo apparmor_parser -R {dest} && sudo rm {dest}')
    if not yes(ask('Run it now? [y/N] ')):
        return
    if os.path.exists(dest):
        call('sudo', 'apparmor_parser', '-r', dest)
        return
    if not os.path.isfile(source):
        call('sudo', 'apt', 'update')
        if call('sudo', 'apt', 'install', 'apparmor-profiles'):
            return
    if not os.path.isfile(source):
        print(f'Profile not found at {source}; nothing written.', file=sys.stderr, flush=True)
        return
    if os.path.lexists(dest):
        print(f'{dest} already exists; leaving it untouched.', file=sys.stderr, flush=True)
        return
    if not aa_source_ok():
        return
    sed = subprocess.Popen(['sed', AA_EDIT, source], stdout=subprocess.PIPE)
    wrote = call('sudo', 'tee', dest, stdin=sed.stdout, stdout=subprocess.DEVNULL)
    sed.stdout.close()
    if sed.wait() or wrote:
        return
    if call('sudo', 'apparmor_parser', '-r', dest):
        print(f'Loading failed; the new copy is still at {dest}.\nUndo: sudo rm {dest}', file=sys.stderr, flush=True)


def bwrap_checks(verified):
    bwrap = Bwrap()
    if not verified:
        ui.info('bubblewrap sandbox not checked: backend.py could not be verified')
        return
    try:
        args = subprocess.run(own_python('-I', '-c', '''
import sys
sys.path.insert(0, sys.argv[1])
import backend
for arg in backend.box()[1:] + ["--ro-bind", "/", "/"] + backend.SEAL + ["/usr/bin/true"]:
    sys.stdout.buffer.write(arg.encode() + b"\\0")
''', run.HERE), stdout=subprocess.PIPE).stdout
        bwrap.args = [os.fsdecode(arg) for arg in args.split(b'\0') if arg]
    except OSError:
        pass
    works = bwrap.probe()
    if not works:
        offer_bwrap_apparmor(bwrap)
        works = bwrap.probe()
    if works:
        ui.ok('bubblewrap user namespace sandbox works')
        return
    if bwrap.userns_error():
        ui.todo('bubblewrap user namespace sandbox failed (user namespaces blocked)')
    else:
        ui.todo('bubblewrap sandbox probe failed')
    if bwrap.error:
        first = bwrap.error.split('\n')[0]
        ui.info(f'bwrap: {first[7:] if first.startswith("bwrap: ") else first}')
    source, dest = run.BWRAP_AA_SRC, run.BWRAP_AA_DST
    if bwrap.blocked_by_apparmor():
        if os.path.exists(dest):
            ui.info(f'On Ubuntu, reload the profile: sudo apparmor_parser -r {dest}')
        elif os.path.islink(dest):
            ui.info(f'{dest} is a broken symlink: remove it, then run {run.RERUN} again')
        elif os.path.isfile(source) and not aa_source_ok():
            ui.info(f'{source} is not in the expected form, so no copy with mediate_deleted can be made from it')
        else:
            ui.info('On Ubuntu 24.04, copy bwrap-userns-restrict with mediate_deleted (LP #2072811): sudo apt update; '
                    f"sudo apt install apparmor-profiles && sed '{AA_EDIT}' {source} | sudo tee {dest} >/dev/null && sudo "
                    f'apparmor_parser -r {dest}')
    elif bwrap.userns_error():
        ui.info(f'Allow unprivileged user namespaces for bubblewrap on your system, then run {run.RERUN} again')
    else:
        ui.info(f'Fix what keeps bubblewrap from running, then run {run.RERUN} again')


def on_path():
    return f'{run.HOME}/.local/bin' in os.environ.get('PATH', '').split(':')


def stage(own_files_verified):
    """Stage 1."""
    missing = find_missing()
    if missing and offer_packages(' '.join(missing)):
        missing = find_missing()
    if missing:
        ui.fail(f'Missing: {" ".join(missing)}\n        {run.PKG} {run.BASE_PKGS}\n        Then run {run.RERUN} again.')
    ui.ok('Python/GTK 4, bubblewrap, PipeWire tools, build tools')
    if run.LIB_DIR and os.path.isfile(f'{run.LIB_DIR}/libgtk4-layer-shell.so.0') and quiet(
            '/usr/bin/python3', '-I', '-B', '-c', 'import gi; gi.require_version("Gtk4LayerShell", "1.0")'):
        ui.ok('gtk4-layer-shell (floating layer above the chat)')
    else:
        ui.info(f'Optional, for the floating layer: {run.PKG} {run.LAYER_PKGS}. Without it Whisptastic opens a normal '
                'window')
    if run.VULKAN_DEPS:
        ui.ok('Vulkan build dependencies')
    elif not run.AMD_CARD:
        ui.detail('No AMD graphics card found, no GPU build needed')
    else:
        ui.info(f'Optional, for AMD GPUs: {run.PKG} {run.GPU_PKGS}')
    # Runtime environment diagnostics before building (Wayland and PipeWire are informational; a blocked sandbox counts
    # as open).
    display = os.environ.get('WAYLAND_DISPLAY')
    if display:
        ui.ok(f'Wayland session ({display})')
    else:
        ui.info('No Wayland display in this shell (WAYLAND_DISPLAY is unset); Whisptastic needs a Wayland session')
    if is_wsl():
        wsl_checks()  # before the next check: on a yes it starts PipeWire, which a fresh WSL2 does not run yet
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    if runtime and is_socket(f'{runtime}/pipewire-0'):
        ui.ok('PipeWire socket available')
    else:
        ui.info('PipeWire socket not detected in XDG_RUNTIME_DIR; recording needs a running PipeWire session')
    bwrap_checks(own_files_verified)
    if on_path():
        ui.ok(f'{run.HOME}/.local/bin is on PATH')
    else:
        ui.info(f'{run.HOME}/.local/bin is not on PATH; add it or start directly with: {run.HOME}/.local/bin/whisptastic')
