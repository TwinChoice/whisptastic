# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""Automated data-safety and lifecycle tests for install.sh and backend path resolution.

Runs the real install.sh (stand-ins only for what differs between computers: graphics cards, the kernel release, and
where a test sets them, GPU build packages and the Python version) in isolated temporary HOME directories
with deterministic stub build/network tools in PATH so every safety check, manifest
check, legacy cleanup, atomic switch, and exit code runs through the real script.
"""
import fcntl
import hashlib
import importlib.util
import io
import itertools
import json
import marshal
import os
from pathlib import Path
import pty
import py_compile
import re
import select
import shlex
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import termios
import time
import unittest
from unittest import mock

import backend


REPO = Path(__file__).resolve().parent
WHISPER_COMMIT = 'd1be6fde11ac6e0407606b4e42fe72d34add8037'
OLD_CLAUDE_EDITOR = REPO / 'tests/fixtures/v1.13.2/claude-editor'

# Exact historical SVG shipped in Whisptastic 1.0.0..1.10.0 (git show v1.0.0:whisptastic.svg).
OLD_WHISPTASTIC_SVG = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<!-- Whisptastic app icon: a sound wave that flows into a soft W (a whisper), droplet accent. -->\n'
    '<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 256 256">\n'
    '  <defs>\n'
    '    <linearGradient id="band" gradientUnits="userSpaceOnUse" x1="34" y1="0" x2="214" y2="0">\n'
    '      <stop offset="0" stop-color="#bd93f9"/><stop offset="0.55" stop-color="#6f8dff"/><stop offset="1" stop-color="#00b4ff"/>\n'
    '    </linearGradient>\n'
    '    <linearGradient id="tile" x1="0" y1="0" x2="1" y2="1">\n'
    '      <stop offset="0" stop-color="#1f2430"/><stop offset="1" stop-color="#0c0f14"/>\n'
    '    </linearGradient>\n'
    '    <linearGradient id="edge" x1="0" y1="0" x2="1" y2="1">\n'
    '      <stop offset="0" stop-color="#bd93f9" stop-opacity="0.55"/><stop offset="1" stop-color="#00b4ff" stop-opacity="0.7"/>\n'
    '    </linearGradient>\n'
    '    <radialGradient id="glow" cx="0.5" cy="0.55" r="0.55">\n'
    '      <stop offset="0" stop-color="#00b4ff" stop-opacity="0.28"/><stop offset="1" stop-color="#00b4ff" stop-opacity="0"/>\n'
    '    </radialGradient>\n'
    '  </defs>\n'
    '  <rect x="8" y="8" width="240" height="240" rx="56" fill="url(#tile)"/>\n'
    '  <rect x="9" y="9" width="238" height="238" rx="55" fill="none" stroke="url(#edge)" stroke-width="2"/>\n'
    '  <circle cx="128" cy="140" r="104" fill="url(#glow)"/>\n'
    '  <path d="M30 130 l10 -12 l10 24 l11 -40 l11 52 l10 -24 C94 112 96 86 106 86 C116 86 118 176 131 176 C143 176 141 112 151 112 C161 112 159 176 173 176 C187 176 191 86 205 86"\n'
    '        fill="none" stroke="url(#band)" stroke-width="12" stroke-linecap="round" stroke-linejoin="round"/>\n'
    '  <circle cx="215" cy="74" r="10" fill="#00d1c1"/>\n'
    '</svg>\n'
)


def _write_exec(path: Path, text: str):
    path.write_text(text, encoding='utf-8')
    path.chmod(0o755)


class InstallerSandbox:
    """Isolated HOME + copy of repo with small valid catalog + stubbed external build/download tools."""

    def __init__(self, test_passes=True):
        self.root = Path(tempfile.mkdtemp(prefix='whisptastic-insttest-'))
        self.home = self.root / 'home'
        self.home.mkdir(mode=0o700)
        self.src = self.root / 'src'
        self.src.mkdir()
        self.fakebin = self.root / 'fakebin'
        self.fakebin.mkdir()
        self.runtime = self.root / 'runtime'
        self.runtime.mkdir(mode=0o700)

        self.default_model_bytes = b'WHISPTASTIC-TEST-PARAKEET-MODEL-PAYLOAD-0123456789abcdef\n'
        self.opt_model_bytes = b'WHISPTASTIC-TEST-WHISPER-MODEL-PAYLOAD-0123456789\n'
        self.default_model_sha = hashlib.sha256(self.default_model_bytes).hexdigest()
        self.opt_model_sha = hashlib.sha256(self.opt_model_bytes).hexdigest()

        self.cards = self.root / 'drm'
        self.plug_cards('0x1002')
        self.kernel = self.root / 'kernel-release'
        self.boot_kernel('6.14.0-300.fc44.x86_64')

        self._populate_src(test_passes=test_passes)
        self._populate_fakebin()

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def plug_cards(self, *vendors):
        """Give the computer exactly these graphics cards, by PCI vendor: 0x1002 is AMD."""
        shutil.rmtree(self.cards, ignore_errors=True)
        self.cards.mkdir()
        for number, vendor in enumerate(vendors, 128):
            device = self.cards / f'renderD{number}/device'
            device.mkdir(parents=True)
            (device / 'vendor').write_text(f'{vendor}\n', encoding='utf-8')

    def use_stand_in_cards(self):
        """Results must not depend on the card of the computer the tests run on."""
        script = self.src / 'install.sh'
        text = script.read_text(encoding='utf-8')
        assert text.count('/sys/class/drm/') == 1, 'install.sh reads the graphics cards elsewhere'
        script.write_text(text.replace('/sys/class/drm/', f'{self.cards}/'), encoding='utf-8')

    def boot_kernel(self, release):
        """Give the computer this kernel release: one that names microsoft or WSL makes it WSL2."""
        self.kernel.write_text(f'{release}\n', encoding='utf-8')

    def use_stand_in_kernel(self):
        """Results must not depend on whether the tests themselves run in WSL2."""
        script = self.src / 'install.sh'
        text = script.read_text(encoding='utf-8')
        shipped = 'WSL_OSRELEASE=/proc/sys/kernel/osrelease'
        assert text.count(shipped) == 1, 'install.sh reads the kernel release elsewhere'
        script.write_text(text.replace(shipped, f'WSL_OSRELEASE={self.kernel}'), encoding='utf-8')

    def use_stand_in_gpu_packages(self):
        """The packages for the GPU build are there, whatever the computer the tests run on has."""
        package = self.root / 'gpu-package'
        package.touch()
        script = self.src / 'install.sh'
        text = script.read_text(encoding='utf-8')
        for path in ('/usr/include/vulkan/vulkan.h', '/usr/include/spirv/unified1/spirv.hpp',
                     '"$LIB_DIR/libvulkan.so"', '/usr/share/vulkan/icd.d/radeon_icd.x86_64.json'):
            assert text.count(path) == 1, f'install.sh looks for {path} elsewhere'
            text = text.replace(path, str(package))
        script.write_text(text, encoding='utf-8')
        _write_exec(self.fakebin / 'glslc', '#!/usr/bin/bash\n')

    def use_stand_in_python(self, *version):
        """The installer's version check runs as it would under a system Python of this version."""
        stand_in = self.root / 'python3-of-that-version'
        # ${@: -1} is the installer's own -c code, run after only the version has been replaced
        _write_exec(stand_in, f'''#!/usr/bin/bash
exec /usr/bin/python3 -I -B -c 'import sys
sys.version_info = {version}
exec(sys.argv[1])' "${{@: -1}}"
''')
        script = self.src / 'install.sh'
        text = script.read_text(encoding='utf-8')
        call = 'python_version=$(/usr/bin/python3 '
        assert text.count(call) == 1, 'install.sh checks the Python version elsewhere'
        script.write_text(text.replace(call, f'python_version=$({stand_in} '), encoding='utf-8')

    def _populate_src(self, test_passes=True):
        # Copy all files install.sh installs from the real worktree.
        copy_files = [
            'backend.py', 'ipc.py', 'bridge.py', 'whisptasticd.py', 'relay.py', 'hotkey.py', 'keytest.py',
            'dictionary.py', 'i18n.py', 'voice.py', 'settings_window.py', 'sound.py', 'opencheck.py', 'start_voice.py', 'start_relay.py',
            'voice.css', 'harness.mjs', 'agent-editor', 'codex-editor', 'draft-editor', 'find-program.sh',
            'keyservice.py', 'right-ctrl-service', 'whisptastic-keys.service',
            'shell-init.sh', 'shell-init.fish', 'whisptastic.svg', 'whisptastic-mark.svg',
            'icons/whisptastic-mini-symbolic.svg', 'icons/whisptastic-expand-symbolic.svg',
            'sounds/bell-window-system.oga', 'sounds/bell-window-system.oga.license',
            'sounds/dialog-error.oga', 'sounds/dialog-error.oga.license',
            'sounds/dialog-error-serious.oga', 'sounds/dialog-error-serious.oga.license',
            'LICENSE', 'LICENSES/CC-BY-SA-4.0.txt', 'THIRD_PARTY.md', 'SECURITY.md',
            'install.sh', 'VERSION', 'CHANGELOG.md', 'tools/sealed.sh',
            'bin/whisptastic', 'bin/whisptastic-agent', 'bin/codex-voice',
            'bin/agent-voice', 'bin/opencode-voice', 'bin/aider-voice',
            'bin/agy-voice', 'bin/pi-voice', 'bin/omp-voice', 'bin/grok-voice',
        ]
        for rel in copy_files:
            dst = self.src / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / rel, dst)
        shutil.copytree(REPO / 'installer', self.src / 'installer', ignore=shutil.ignore_patterns('__pycache__'),
                        dirs_exist_ok=True)
        installer = self.src / 'install.sh'
        installer.write_text(installer.read_text().replace('SYSTEM_BIN=/usr/bin', f'SYSTEM_BIN={self.fakebin}'))
        self.use_stand_in_cards()
        self.use_stand_in_kernel()

        # Tiny valid catalog (passes backend.load_catalog(strict=True)).
        catalog = {
            'models': [
                {
                    'file': 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin',
                    'id': 'parakeet-compact',
                    'engine': 'parakeet',
                    'name': 'Parakeet TDT 0.6B v3',
                    'variant': 'model.variant.compact',
                    'languages': 'model.lang.parakeet',
                    'wer': 9.6,
                    'speed': 'model.speed.compact',
                    'note': 'model.note.compact',
                    'bytes': len(self.default_model_bytes),
                    'sha256': self.default_model_sha,
                    'url': 'https://huggingface.co/ggml-org/parakeet-GGUF/resolve/main/ggml-parakeet-tdt-0.6b-v3-q4_k.bin',
                    'default': True,
                },
                {
                    'file': 'ggml-small.bin',
                    'id': 'whisper-small',
                    'engine': 'whisper',
                    'name': 'Whisper small',
                    'variant': 'model.variant.small',
                    'languages': 'model.lang.whisper',
                    'wer': 19.2,
                    'speed': 'model.speed.small',
                    'note': 'model.note.small',
                    'bytes': len(self.opt_model_bytes),
                    'sha256': self.opt_model_sha,
                    'url': 'https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin',
                },
            ]
        }
        (self.src / 'models.json').write_text(json.dumps(catalog, indent=2), encoding='utf-8')

        # A source folder's own unit tests, which only --self-test runs; a stand-in keeps that run fast.
        (self.src / 'test_voice.py').write_text(
            'import unittest\n'
            'class SmokeTests(unittest.TestCase):\n'
            f'    def test_smoke(self): self.assertTrue({bool(test_passes)})\n',
            encoding='utf-8')

    def _populate_fakebin(self):
        _write_exec(self.fakebin / 'git', f'''#!/usr/bin/bash
set -eu
if [[ ${{FAKE_GIT_FAIL:-0}} == 1 ]]; then
  echo "fatal: simulated git failure" >&2
  exit 128
fi
if [[ ${{1:-}} == clone ]]; then
  dest="${{@: -1}}"
  mkdir -p "$dest/.git"
  printf '%s\\n' "${{FAKE_GIT_COMMIT:-{WHISPER_COMMIT}}}" > "$dest/.git/FAKE_COMMIT"
  exit 0
fi
if [[ ${{1:-}} == -C ]]; then
  dir=$2
  shift 2
  case ${{1:-}} in
    describe)
      echo v1.9.5
      ;;
    rev-parse)
      cat "$dir/.git/FAKE_COMMIT" 2>/dev/null || echo "{WHISPER_COMMIT}"
      ;;
    status)
      if [[ ${{FAKE_GIT_DIRTY:-0}} == 1 ]]; then
        echo " M CMakeLists.txt"
      fi
      ;;
    *)
      exit 0 ;;
  esac
  exit 0
fi
exit 0
''')

        # Fake cmake: creates expected binaries & shared libs in -B <dir>/bin/.
        _write_exec(self.fakebin / 'cmake', '''#!/usr/bin/bash
set -eu
build_dir=
vulkan=0
is_build=0
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  case ${args[i]} in
    -B) build_dir=${args[i+1]} ;;
    --build) is_build=1; build_dir=${args[i+1]} ;;
    -DGGML_VULKAN=ON) vulkan=1 ;;
  esac
done
if [[ ${FAKE_CMAKE_FAIL:-0} == 1 ]]; then
  echo "cmake: simulated build failure" >&2
  exit 1
fi
if ((! is_build)); then
  mkdir -p "$build_dir/bin"
  if ((vulkan)); then touch "$build_dir/.is-vulkan"; fi
  exit 0
fi
mkdir -p "$build_dir/bin"
for bin in parakeet-cli whisper-cli; do
  printf '#!/bin/sh\\necho %s\\n' "$bin" > "$build_dir/bin/$bin"
  chmod 755 "$build_dir/bin/$bin"
done
for lib in libwhisper.so.1 libggml.so.0 libggml-cpu.so.0 libggml-base.so.0 libparakeet.so.1; do
  printf 'fake-elf-%s\\n' "$lib" > "$build_dir/bin/$lib.9.5"
  ln -sf "$lib.9.5" "$build_dir/bin/$lib"
done
if [[ -f "$build_dir/.is-vulkan" ]]; then
  printf 'fake-elf-vulkan\\n' > "$build_dir/bin/libggml-vulkan.so.0.26.0"
  ln -sf libggml-vulkan.so.0.26.0 "$build_dir/bin/libggml-vulkan.so.0"
fi
''')

        # Fake curl: writes deterministic payload matching our tiny test models.json.
        (self.fakebin / 'default.bin').write_bytes(self.default_model_bytes)
        (self.fakebin / 'opt.bin').write_bytes(self.opt_model_bytes)
        _write_exec(self.fakebin / 'curl', f'''#!/usr/bin/bash
set -eu
out=
args=("$@")
for ((i=0; i<${{#args[@]}}; i++)); do
  if [[ ${{args[i]}} == -o ]]; then out=${{args[i+1]}}; fi
done
url="${{args[-1]}}"
for ((i=0; i<${{#args[@]}}; i++)); do
  if [[ ${{args[i]}} == https://github.com/TwinChoice/whisptastic/releases/* ]]; then url=${{args[i]}}; fi
done
if [[ $url == https://github.com/TwinChoice/whisptastic/releases/* ]]; then
  exec cp -- "$FAKE_RELEASE_DIR/${{url##*/}}" "$out"
fi
mode=${{FAKE_CURL_MODE:-ok}}
if [[ $mode == fail ]]; then
  printf 'partial-data' > "$out"
  exit 22
fi
src="{self.fakebin}/default.bin"
[[ $url == *ggml-small.bin ]] && src="{self.fakebin}/opt.bin"
if [[ $mode == corrupt ]]; then
  cp -- "$src" "$out"
  printf 'X' | dd of="$out" bs=1 count=1 conv=notrunc 2>/dev/null
  exit 0
fi
if [[ $mode == truncate ]]; then
  head -c 5 "$src" > "$out"
  exit 0
fi
cp -- "$src" "$out"
''')

        _write_exec(self.fakebin / 'bwrap', '''#!/usr/bin/bash
if [[ ${FAKE_BWRAP_FAIL:-0} == 1 ]]; then
  echo "bwrap: setting up uid map: Permission denied" >&2
  exit 1
fi
exit 0
''')

        # No-op tools needed for command -v checks.
        for tool in ('pw-record', 'pw-dump', 'prlimit', 'setpriv', 'flock', 'findmnt', 'make', 'c++',
                     'gtk-update-icon-cache', 'kbuildsycoca6'):
            _write_exec(self.fakebin / tool, '#!/usr/bin/bash\nexit 0\n')

    def programs_without_agents(self):
        """/usr/bin for PATH, less the agents a package put there: the installer would name them beside the stand-ins."""
        programs = self.root / 'programs'
        programs.mkdir()
        for program in Path('/usr/bin').iterdir():
            if program.name not in ('claude', 'codex', 'opencode', 'aider', 'agy', 'pi', 'omp', 'grok'):
                (programs / program.name).symlink_to(program)
        return programs

    def run_install(self, *args, extra_env=None, include_local_bin_in_path=True, script=None, cwd=None):
        path_parts = [str(self.fakebin), '/usr/bin', '/bin']
        if include_local_bin_in_path:
            path_parts.insert(1, str(self.home / '.local/bin'))
        env = {
            'HOME': str(self.home),
            'PATH': ':'.join(path_parts),
            'LANG': 'C.UTF-8',
            'XDG_RUNTIME_DIR': str(self.runtime),
            'WAYLAND_DISPLAY': 'wayland-test',
        }
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ['/usr/bin/bash', str(script or self.src / 'install.sh'), *args],
            env=env,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=30,
        )


class InstallerRequirementTests(unittest.TestCase):
    """What a person needs before and after installing, whichever way they installed."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)

    def test_a_recording_tool_found_only_elsewhere_on_path_is_not_accepted(self):
        """Installation must require each tool at the path recording runs it from."""
        tools = ('bwrap', 'pw-record', 'pw-dump', 'prlimit', 'setpriv', 'findmnt')
        script = self.sb.src / 'install.sh'
        installer = script.read_text()
        for missing, a_folder_instead in itertools.product(tools, (False, True)):
            with self.subTest(missing, a_folder_instead=a_folder_instead):
                system_bin = self.sb.root / f'{missing}-{a_folder_instead}' / 'usr/bin'
                system_bin.mkdir(parents=True)
                for tool in tools:
                    if tool != missing:
                        (system_bin / tool).symlink_to(self.sb.fakebin / tool)
                if a_folder_instead:
                    (system_bin / missing).mkdir()
                script.write_text(installer.replace(f'SYSTEM_BIN={self.sb.fakebin}', f'SYSTEM_BIN={system_bin}'))

                result = self.sb.run_install()

                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(f'Missing: {missing}\n', result.stderr)
                self.assertFalse((self.sb.home / '.local/share/whisptastic').exists())

    def test_a_python_older_than_recognition_needs_is_refused_before_anything_changes(self):
        """The fault: on Debian 12 and Ubuntu 22.04 the install succeeded and the first recording failed."""
        for version, named in (((3, 11, 2), '3.11'), ((3, 10, 12), '3.10')):
            with self.subTest(python=named):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                sb.use_stand_in_python(*version)

                result = sb.run_install()

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f'needs Python 3.12 or newer, and /usr/bin/python3 is {named}.', result.stderr)
                self.assertEqual(list(sb.home.iterdir()), [])

    def test_the_oldest_supported_python_installs(self):
        """Ubuntu 24.04 ships this one, and the refusal message recommends it."""
        self.sb.use_stand_in_python(3, 12, 3)

        result = self.sb.run_install()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_installed_copy_does_what_the_guides_say_without_a_source_folder(self):
        """The one-command installer leaves no ./install.sh, so messages and guides name the installed copy."""
        bashrc = self.sb.home / '.bashrc'
        bashrc.write_text('# mine\n', encoding='utf-8')
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        shutil.rmtree(self.sb.src)
        installed = self.sb.home / '.local/share/whisptastic/install.sh'

        def run(*args):
            result = self.sb.run_install(*args, script=installed)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return result

        run('--check')
        self.assertIn('whisper-small', run('--list-models').stdout)
        run('--model', 'whisper-small')
        self.assertEqual((installed.parent / 'models/ggml-small.bin').read_bytes(), self.sb.opt_model_bytes)
        run('--shell-integration')
        self.assertIn('# ~/.local/share/whisptastic/install.sh --no-shell-integration removes this block.',
                      bashrc.read_text(encoding='utf-8'))
        run('--no-shell-integration')
        self.assertEqual(bashrc.read_text(encoding='utf-8'), '# mine\n')
        unfinished = self.sb.run_install('--model', script=installed)
        self.assertIn('see ~/.local/share/whisptastic/install.sh --list-models', unfinished.stderr)

    def test_a_home_folder_behind_a_symlink_still_names_the_installed_copy(self):
        """Some computers keep /home on another disk behind a symlink; ./install.sh names nothing there either."""
        real = self.sb.root / 'other-disk'
        self.sb.home.rename(real)
        self.sb.home.symlink_to(real)
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        installed = self.sb.home / '.local/share/whisptastic/install.sh'

        unfinished = self.sb.run_install('--model', script=installed)

        self.assertIn('see ~/.local/share/whisptastic/install.sh --list-models', unfinished.stderr)
        slash = self.sb.run_install('--model', script=installed, extra_env={'HOME': f'{self.sb.home}/'})
        self.assertIn('see ~/.local/share/whisptastic/install.sh --list-models', slash.stderr)
        repair = self.sb.run_install(script=installed)
        self.assertEqual(repair.returncode, 0, repair.stdout + repair.stderr)


    def _earlier_fish_file_without_a_manifest(self, sb, config='.config', extra_env=None):
        fish = sb.home / config / 'fish/conf.d/whisptastic.fish'
        fish.parent.mkdir(parents=True)
        first = sb.run_install('--shell-integration', extra_env=extra_env)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        earlier = fish.read_text(encoding='utf-8').replace('~/.local/share/whisptastic/install.sh --no-',
                                                           './install.sh --no-')
        self.assertIn('# ./install.sh --no-shell-integration removes this file.', earlier)
        fish.write_text(earlier, encoding='utf-8')
        # someone deleted the program folder, and the manifest with it, by hand
        shutil.rmtree(sb.home / '.local/share/whisptastic')
        return fish

    def test_a_fish_file_from_an_earlier_installer_is_still_removed_without_a_manifest(self):
        """This release reworded its comment; turning the shell integration off must still recognise the old one."""
        fish = self._earlier_fish_file_without_a_manifest(self.sb)

        result = self.sb.run_install('--no-shell-integration')

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(fish.exists(), result.stdout + result.stderr)

    def test_a_fish_file_from_an_earlier_installer_does_not_stop_a_new_install(self):
        """It was taken for a foreign file, and the whole install stopped on the conflict."""
        for args in ((), ('--shell-integration',)):
            with self.subTest(args=args):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                fish = self._earlier_fish_file_without_a_manifest(sb)

                result = sb.run_install(*args)

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('# ~/.local/share/whisptastic/install.sh --no-shell-integration removes this file.',
                              fish.read_text(encoding='utf-8'))


    def test_a_fish_file_in_another_config_folder_is_removed_without_a_manifest(self):
        """A later shell may lack the XDG_CONFIG_HOME the integration was installed with."""
        fish = self._earlier_fish_file_without_a_manifest(
            self.sb, '.other-config', {'XDG_CONFIG_HOME': str(self.sb.home / '.other-config')})

        result = self.sb.run_install('--no-shell-integration')

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(fish.exists(), result.stdout + result.stderr)

    def test_an_install_folder_that_is_a_symlink_to_the_source_is_not_the_installed_copy(self):
        """The refusal told people to remove the symlink and then to run install.sh through it."""
        target = self.sb.home / '.local/share/whisptastic'
        target.parent.mkdir(parents=True)
        target.symlink_to(self.sb.src)

        unfinished = self.sb.run_install('--model', cwd=self.sb.src)
        check = self.sb.run_install('--check', cwd=self.sb.src)

        self.assertIn('see ./install.sh --list-models', unfinished.stderr)
        self.assertNotIn('already running from', check.stdout)
        self.assertNotIn('~/.local/share/whisptastic/install.sh', check.stdout + check.stderr)

    def test_a_home_with_a_trailing_slash_installs_the_same_files(self):
        """A run with HOME=/home/name/ wrote doubled slashes, and the next run reported the install as broken."""
        (self.sb.home / '.pi/agent').mkdir(parents=True)
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        installed = self.sb.home / '.local/share/whisptastic/install.sh'
        slash = {'HOME': f'{self.sb.home}/'}
        again = self.sb.run_install(script=installed, extra_env=slash)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)

        check = self.sb.run_install('--check', script=installed)

        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        (installed.parent / '.install-manifest.sha256').unlink()
        unlisted = self.sb.run_install(extra_env=slash)
        self.assertEqual(unlisted.returncode, 0, unlisted.stdout + unlisted.stderr)

    def test_unreadable_shell_files_are_reported_without_shell_errors(self):
        """Every run printed the shell's or Python's own error for a startup file it may not read."""
        fish = self.sb.home / '.config/fish/conf.d/whisptastic.fish'
        fish.parent.mkdir(parents=True)
        bashrc = self.sb.home / '.bashrc'
        bashrc.write_text('# mine\n', encoding='utf-8')
        first = self.sb.run_install('--shell-integration')
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        for path in (fish, bashrc):
            path.chmod(0)
            self.addCleanup(path.chmod, 0o600)

        for args in ((), ('--shell-integration',), ('--no-shell-integration',)):
            with self.subTest(args=args):
                result = self.sb.run_install(*args)

                for raw in ('Permission denied', 'Traceback', 'install.sh: line'):
                    self.assertNotIn(raw, result.stdout + result.stderr)
                self.assertTrue(fish.exists())

    def test_a_symlinked_install_folder_names_an_installer_that_outlives_the_link(self):
        """Someone moved the program folder to another disk; the refusal then said ./install.sh, which named nothing."""
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        target = self.sb.home / '.local/share/whisptastic'
        moved = self.sb.root / 'other disk'
        target.rename(moved)
        target.symlink_to(moved)

        refused = self.sb.run_install(script=target / 'install.sh', cwd=self.sb.home)

        self.assertIn(f'then run {self.sb.root}/other\\ disk/install.sh again', refused.stderr)
        target.unlink()  # what the refusal asks for
        again = self.sb.run_install(script=moved / 'install.sh', cwd=self.sb.home)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)

    def test_the_hint_for_a_folder_with_an_umlaut_can_be_typed_in_the_c_locale(self):
        """It shortened the home folder inside $'...', where the shell expands no ~, so the path named nothing."""
        checkout = self.sb.home / 'Entw\u00fcrfe/repo'
        checkout.parent.mkdir()
        self.sb.src.rename(checkout)
        target = self.sb.home / '.local/share/whisptastic'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(checkout)

        refused = self.sb.run_install(script=target / 'install.sh', cwd=self.sb.home,
                                      extra_env={'LANG': 'C', 'LC_ALL': 'C'})

        self.assertIn(f"then run $'{self.sb.home}/Entw\\303\\274rfe/repo/install.sh' again", refused.stderr)

    def test_listing_the_models_needs_only_the_catalog_to_be_readable(self):
        """An unreadable changelog stopped --list-models, which never reads it."""
        self._unreadable(self.sb.src / 'CHANGELOG.md')

        listed = self.sb.run_install('--list-models')

        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        self.assertIn('parakeet-compact', listed.stdout)
        self._unreadable(self.sb.src / 'backend.py')
        refused = self.sb.run_install('--list-models')
        self.assertIn('backend.py cannot be read', refused.stderr)
        self.assert_no_raw_error(refused)

    def _installed_with_shell_integration(self, sb):
        bashrc = sb.home / '.bashrc'
        bashrc.write_text('# mine\n', encoding='utf-8')
        (sb.home / '.config/fish').mkdir(parents=True)
        first = sb.run_install('--shell-integration')
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        return bashrc

    def _unreadable(self, path):
        path.chmod(0)
        self.addCleanup(lambda: path.exists() and path.chmod(0o600))

    def assert_no_raw_error(self, result):
        for raw in ('Permission denied', 'Traceback', 'install.sh: line'):
            self.assertNotIn(raw, result.stdout + result.stderr)

    def test_an_unreadable_manifest_is_named_and_blocks_removal(self):
        """The accepted safety rule blocks removal while the manifest is unreadable."""
        bashrc = self._installed_with_shell_integration(self.sb)
        manifest = self.sb.home / '.local/share/whisptastic/.install-manifest.sha256'
        listed = manifest.read_bytes()
        self._unreadable(manifest)
        folder = self.sb.home / '.local/share/whisptastic'
        marker = self.sb.home / 'helper-ran'
        _write_exec(folder / 'right-ctrl-service', f'#!/bin/sh\ntouch "{marker}"\n')
        (folder / 'opencheck.py').write_text(f'from pathlib import Path\nPath({str(marker)!r}).touch()\n', encoding='utf-8')

        refused = self.sb.run_install()
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn('.install-manifest.sha256 cannot be read', refused.stderr)
        self.assert_no_raw_error(refused)
        for script in (self.sb.src / 'install.sh', self.sb.home / '.local/share/whisptastic/install.sh'):
            check = self.sb.run_install('--check', script=script)
            said = check.stdout + check.stderr
            self.assertEqual(check.returncode, 1, said)
            self.assertIn('.install-manifest.sha256 cannot be read', said)
            self.assertIn('ownership could not be checked', said)
            self.assertIn('Summary', said)
            self.assertIn('installed helpers could not be verified', said)
            self.assertNotIn('no target conflicts', said)
            self.assertNotIn('does not match any known', said)
            self.assertNotIn('Changed since it was installed', said)
            self.assertFalse(marker.exists())
            self.assert_no_raw_error(check)
        for script, rerun in ((self.sb.src / 'install.sh', './install.sh'),
                              (folder / 'install.sh', '~/.local/share/whisptastic/install.sh')):
            for flags in (('--no-shell-integration',), ('--check', '--no-shell-integration')):
                with self.subTest(script=script, flags=flags):
                    off = self.sb.run_install(*flags, script=script)
                    self.assertEqual(off.returncode, 1, off.stdout + off.stderr)
                    self.assertIn('.install-manifest.sha256 cannot be read', off.stderr)
                    self.assertIn('Restore permissions', off.stderr)
                    self.assertEqual(off.stderr.count(f'run {rerun} {" ".join(flags)} again'), 2)
                    self.assertNotIn('To replace it', off.stderr)
                    self.assertIn('put the manifest back', off.stderr)
                    self.assert_no_raw_error(off)
                    self.assertIn('# >>> whisptastic >>>', bashrc.read_text(encoding='utf-8'))
                    self.assertTrue((self.sb.home / '.config/fish/conf.d/whisptastic.fish').exists())
        manifest.chmod(0o600)
        self.assertEqual(manifest.read_bytes(), listed)  # not replaced by a list of what this run knew
        removed = self.sb.run_install('--no-shell-integration')
        self.assertEqual(removed.returncode, 0, removed.stdout + removed.stderr)
        self.assertEqual(bashrc.read_text(encoding='utf-8'), '# mine\n')

        other = InstallerSandbox()
        self.addCleanup(other.cleanup)
        other_bashrc = self._installed_with_shell_integration(other)
        other_manifest = other.home / '.local/share/whisptastic/.install-manifest.sha256'
        saved = other.root / 'saved-manifest'
        other_manifest.chmod(0)
        other_manifest.rename(saved)
        saved.chmod(0o600)
        removed = other.run_install('--no-shell-integration', script=other.home / '.local/share/whisptastic/install.sh')
        self.assertEqual(removed.returncode, 0, removed.stdout + removed.stderr)
        self.assertEqual(other_bashrc.read_text(encoding='utf-8'), '# mine\n')
        self.assertTrue(saved.exists())
        saved.rename(other_manifest)
        checked = other.run_install('--check', script=other.home / '.local/share/whisptastic/install.sh')
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def test_retry_advice_preserves_preview_and_shell_modes(self):
        """Preview and shell options stay on retry commands."""
        bashrc = self._installed_with_shell_integration(self.sb)
        folder = self.sb.home / '.local/share/whisptastic'
        manifest = folder / '.install-manifest.sha256'
        listing = self.sb.home / '.local/state/whisptastic/shell-files'
        before = bashrc.read_bytes()
        for name, script, rerun in (('source', self.sb.src / 'install.sh', './install.sh'),
                                    ('installed', folder / 'install.sh', '~/.local/share/whisptastic/install.sh')):
            for flags in (('--check',), ('--shell-integration',), ('--check', '--shell-integration'),
                          ('--no-shell-integration',), ('--check', '--no-shell-integration')):
                with self.subTest(script=name, flags=flags):
                    manifest.chmod(0)
                    result = self.sb.run_install(*flags, script=script)
                    manifest.chmod(0o600)
                    said = result.stdout + result.stderr
                    self.assertIn(f'{rerun} {" ".join(flags)}', said)
                    self.assert_no_raw_error(result)
                    self.assertEqual(bashrc.read_bytes(), before)
                    listing.chmod(0)
                    result = self.sb.run_install(*flags, script=script)
                    listing.chmod(0o600)
                    self.assertIn(f'{rerun} {" ".join(flags)}', result.stdout + result.stderr)
                    self.assert_no_raw_error(result)
                    self.assertEqual(bashrc.read_bytes(), before)
                    if '--check' in flags and '--no-shell-integration' in flags:
                        preview = self.sb.run_install(*flags, script=script)
                        self.assertEqual(preview.returncode, 1, preview.stdout + preview.stderr)
                        self.assertEqual(bashrc.read_bytes(), before)

    def test_unreadable_pre_manifest_probes_do_not_print_grep_errors(self):
        """Grep diagnostics appear when an old installation has unreadable files."""
        self._installed_with_shell_integration(self.sb)
        folder = self.sb.home / '.local/share/whisptastic'
        manifest = folder / '.install-manifest.sha256'
        saved = self.sb.root / 'saved-manifest'
        manifest.rename(saved)
        for name in ('VERSION', 'install.sh'):
            path = folder / name
            for flags in ((), ('--check',), ('--no-shell-integration',), ('--check', '--no-shell-integration')):
                with self.subTest(name=name, flags=flags):
                    mode = path.stat().st_mode & 0o777
                    path.chmod(0)
                    try:
                        result = self.sb.run_install(*flags)
                        self.assertNotIn('grep:', result.stdout + result.stderr)
                        self.assert_no_raw_error(result)
                    finally:
                        path.chmod(mode)
        saved.rename(manifest)

    def test_turning_the_integration_off_needs_no_readable_file_beside_the_installer(self):
        """It ended with a traceback and 'models.json is invalid', so the block stayed in .bashrc."""
        bashrc = self._installed_with_shell_integration(self.sb)
        folder = self.sb.home / '.local/share/whisptastic'
        (folder / 'COMMIT').write_text('8aa8e47 of 2026-12-27\n', encoding='utf-8')  # as a packed release carries
        for name in ('backend.py', 'i18n.py', 'models.json', 'COMMIT'):
            self._unreadable(folder / name)

        off = self.sb.run_install('--no-shell-integration', script=folder / 'install.sh', cwd=self.sb.home)

        self.assertEqual(off.returncode, 0, off.stdout + off.stderr)
        self.assert_no_raw_error(off)
        self.assertEqual(bashrc.read_text(encoding='utf-8'), '# mine\n')

    def test_an_unreadable_list_of_shell_files_warns_on_update_and_blocks_removal(self):
        """Every run ended with the shell's own error, so the block stayed in .bashrc."""
        bashrc = self._installed_with_shell_integration(self.sb)
        block = bashrc.read_text(encoding='utf-8')
        self._unreadable(self.sb.home / '.local/state/whisptastic/shell-files')

        update = self.sb.run_install()

        self.assertEqual(update.returncode, 0, update.stdout + update.stderr)
        self.assertIn('shell-files cannot be read', update.stdout)
        self.assert_no_raw_error(update)
        self.assertEqual(bashrc.read_text(encoding='utf-8'), block)
        off = self.sb.run_install('--no-shell-integration')
        self.assertEqual(off.returncode, 1, off.stdout + off.stderr)
        self.assertIn('shell-files cannot be read', off.stderr)
        self.assertIn('Restore permissions', off.stderr)
        self.assert_no_raw_error(off)
        self.assertEqual(bashrc.read_text(encoding='utf-8'), block)

    def test_an_unreadable_file_is_called_unreadable_rather_than_changed(self):
        """The installer said such a file did not match any it knew, without ever having read it."""
        installed = '.local/share/whisptastic'
        engine = f'{installed}/engine/whisper.cpp-*/build/bin/whisper-cli'
        cases = (
            ('.local/bin/whisptastic', (), False),
            ('.local/bin/whisptastic', ('--check',), False),
            ('.local/share/applications/whisptastic.desktop', (), False),
            (f'{installed}/backend.py', (), False),
            (f'{installed}/backend.py', (), True),
            (f'{installed}/whisptastic.svg', (), True),
            (f'{installed}/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin', (), False),
            (engine, (), False),
            (engine, ('--check',), False),
            (f'{installed}/engine/whisper.cpp-*/.whisptastic-build.sha256', ('--check',), False),
            ('.config/fish/conf.d/whisptastic.fish', ('--shell-integration',), False),
            ('.config/fish/conf.d/whisptastic.fish', ('--no-shell-integration',), False),
        )
        for name, args, from_installed_copy in cases:
            with self.subTest(file=name, args=args, from_installed_copy=from_installed_copy):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                self._installed_with_shell_integration(sb)
                path, = sb.home.glob(name)
                self._unreadable(path)

                result = sb.run_install(*args, script=sb.home / installed / 'install.sh' if from_installed_copy else None)

                said = result.stdout + result.stderr
                self.assertIn(f'{path.name} cannot be read', said)
                for wrong in ('does not match', 'differs from', 'checksum or size wrong', 'modified contents',
                              'is invalid'):
                    self.assertNotIn(wrong, said)
                self.assert_no_raw_error(result)
                self.assertTrue(path.exists())

    def test_a_fish_file_in_another_config_folder_that_cannot_be_read_is_called_unreadable(self):
        """It was reported as differing from Whisptastic's."""
        fish = self.sb.home / 'other-config/fish/conf.d/whisptastic.fish'
        fish.parent.mkdir(parents=True)
        first = self.sb.run_install('--shell-integration', extra_env={'XDG_CONFIG_HOME': str(self.sb.home / 'other-config')})
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self._unreadable(fish)

        off = self.sb.run_install('--no-shell-integration')

        self.assertIn('other-config/fish/conf.d/whisptastic.fish cannot be read and was kept', off.stdout)
        self.assertNotIn('differs from', off.stdout)
        self.assertTrue(fish.exists())

    def test_shell_integration_can_be_turned_off_on_a_python_too_old_to_install(self):
        """Removal needs no recognition; someone on Debian 12 has to be able to get their shell back."""
        bashrc = self.sb.home / '.bashrc'
        bashrc.write_text('# mine\n', encoding='utf-8')
        first = self.sb.run_install('--shell-integration')
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.sb.use_stand_in_python(3, 11, 2)

        result = self.sb.run_install('--no-shell-integration')

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(bashrc.read_text(encoding='utf-8'), '# mine\n')


class InstallerLegacyDataSafetyTests(unittest.TestCase):
    """Legacy cleanup must never remove foreign files or symlinks."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)

    def _old_release(self):
        old = self.sb.home / '.local/share/herdr-voice'
        old.mkdir(parents=True)
        with tarfile.open(REPO / 'tests/fixtures/herdr-voice-v1.6.2.tar.gz', 'r:gz') as archive:
            archive.extractall(old, filter='data')
        return old

    def test_pre_17_release_preserves_custom_data_and_repeats_safely(self):
        old = self._old_release()
        voice = old / 'voice.py'
        voice.write_bytes(voice.read_bytes() + b'\n# local customization\n')
        foreign = old / 'private-notes.txt'
        foreign.write_bytes(b'Private notes\n')
        cache = old / '__pycache__'
        cache.mkdir()
        (cache / 'private.dat').write_bytes(b'Private cache\n')
        outside = self.sb.home / 'outside'
        outside.write_bytes(b'Outside data\n')
        link = old / 'icons/whisptastic-mini-symbolic.svg'
        link.unlink()
        link.symlink_to(outside)
        before = {p: p.read_bytes() for p in (voice, foreign, cache / 'private.dat', outside)}
        release_files = {p.relative_to(old): p.read_bytes() for p in old.rglob('*')
                         if p.is_file() and not p.is_symlink()}
        check = self.sb.run_install('--check')
        self.assertNotEqual(check.returncode, 0)
        self.assertIn('== 6/8 Launchers, icon, menu entry', check.stdout)
        self.assertIn('kept ~/.local/share/herdr-voice/voice.py', check.stdout)
        self.assertIn('~/.local/share/herdr-voice still holds other files', check.stdout)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assertEqual(release_files, {p.relative_to(old): p.read_bytes() for p in old.rglob('*')
                                         if p.is_file() and not p.is_symlink()})
        self.assertTrue(link.is_symlink())
        self.assertTrue((old / 'harness.mjs').is_file())
        for _ in range(2):
            res = self.sb.run_install()
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertEqual(before, {p: p.read_bytes() for p in before})
            self.assertTrue(link.is_symlink())
            self.assertIn('kept ~/.local/share/herdr-voice/voice.py', res.stdout)
            self.assertIn('~/.local/share/herdr-voice still holds other files', res.stdout)
        for rel in release_files.keys() - {Path('voice.py'), Path('private-notes.txt'),
                                           Path('__pycache__/private.dat'), Path('claude-editor')}:
            self.assertFalse((old / rel).exists(), str(rel))
        editor = old / 'claude-editor'
        target_editor = self.sb.home / '.local/share/whisptastic/agent-editor'
        _write_exec(target_editor, '#!/bin/sh\nprintf "%s\\n" "$@"\n')
        forwarded = subprocess.run([str(editor), 'example argument'], capture_output=True, text=True, check=True)
        self.assertEqual(forwarded.stdout, 'example argument\n')

    def test_pre_17_check_does_not_report_recognized_files_as_leftovers(self):
        old = self._old_release()
        check = self.sb.run_install('--check')
        self.assertIn('== 6/8 Launchers, icon, menu entry', check.stdout)
        self.assertNotIn('~/.local/share/herdr-voice still holds other files', check.stdout)
        self.assertIn('~/.local/share/herdr-voice/voice.py (old program folder, removed on install)', check.stdout)

    def test_pre_17_unmodified_release_upgrades_without_leftovers(self):
        old = self._old_release()
        for rel in ('CHANGELOG.md', 'backend.py', 'settings_window.py', 'test_voice.py'):
            self.assertTrue((old / rel).is_file(), rel)
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn('not a recognized original', res.stdout)
        self.assertEqual([p.relative_to(old).as_posix() for p in old.rglob('*')], ['claude-editor'])
        check = self.sb.run_install('--check')
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertNotIn('~/.local/share/herdr-voice still holds other files', check.stdout)

    def test_every_pre_17_release_upgrades_without_leftovers(self):
        # The fixture holds v1.6.2 only. Every earlier release comes from its tag, so this runs in a clone with tags
        # and skips in shallow CI checkouts and in the installed copy.
        tags = ['v1.0.0', 'v1.0.1', 'v1.1.0', 'v1.1.1', 'v1.2.0', 'v1.3.0', 'v1.3.1', 'v1.4.0', 'v1.5.0', 'v1.6.0',
                'v1.6.1', 'v1.6.2']

        def show(tag, rel):
            return subprocess.run(['git', '-C', str(REPO), 'show', f'{tag}:{rel}'],
                                  capture_output=True, check=True).stdout

        try:
            installers = {tag: show(tag, 'install.sh').decode() for tag in tags}
        except (OSError, subprocess.CalledProcessError):
            self.skipTest('needs a clone with the release tags v1.0.0 to v1.6.2')
        for tag in tags:
            with self.subTest(tag=tag):
                # The files that release's installer copied into its program folder.
                listed = re.search(r'^\s*for f in (backend\.py [^;]*); do$', installers[tag], re.M)
                files = listed.group(1).split() + ['bin/herdr-voice', 'bin/claude-voice']
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                old = sb.home / '.local/share/herdr-voice'
                for rel in files:
                    (old / rel).parent.mkdir(parents=True, exist_ok=True)
                    (old / rel).write_bytes(show(tag, rel))
                res = sb.run_install()
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertNotIn('not a recognized original', res.stdout)
                self.assertNotIn('~/.local/share/herdr-voice still holds other files', res.stdout)
                self.assertEqual([p.relative_to(old).as_posix() for p in old.rglob('*')], ['claude-editor'])

    def test_pre_17_modified_editor_alone_is_reported_on_repeat(self):
        old = self._old_release()
        editor = old / 'claude-editor'
        editor.write_bytes(editor.read_bytes() + b'\n# local edit\n')
        expected = editor.read_bytes()
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertIn('kept ~/.local/share/herdr-voice/claude-editor', first.stdout)
        self.assertIn('~/.local/share/herdr-voice still holds other files', first.stdout)
        second = self.sb.run_install()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn('kept ~/.local/share/herdr-voice (not recognized', second.stdout)
        self.assertNotIn('~/.local/share/herdr-voice still holds other files', second.stdout)
        self.assertEqual(editor.read_bytes(), expected)

    def test_unrecognized_old_folder_keeps_check_clean(self):
        installed = self.sb.run_install()
        self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
        old = self.sb.home / '.local/share/herdr-voice'
        old.mkdir(parents=True)
        for content in (None, b'#!/bin/sh\nexec "$HOME/.local/share/whisptastic/claude-editor" "$@"\n'):
            with self.subTest(forwarder=content is not None):
                if content is not None:
                    (old / 'claude-editor').write_bytes(content)
                check = self.sb.run_install('--check')
                self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
                self.assertIn('kept ~/.local/share/herdr-voice (not recognized', check.stdout)
                self.assertNotIn('~/.local/share/herdr-voice still holds other files', check.stdout)
                if content is not None:
                    self.assertEqual((old / 'claude-editor').read_bytes(), content)

    def test_unrecognized_old_path_keeps_fresh_install_summary(self):
        old = self.sb.home / '.local/share/herdr-voice'
        old.parent.mkdir(parents=True)
        for kind in ('directory', 'file', 'symlink'):
            with self.subTest(kind=kind):
                if kind == 'directory':
                    old.mkdir()
                elif kind == 'file':
                    old.write_bytes(b'foreign data\n')
                else:
                    old.symlink_to(self.sb.home / 'outside')
                try:
                    check = self.sb.run_install('--check')
                    self.assertNotEqual(check.returncode, 0)
                    self.assertIn('fresh first install', check.stdout)
                finally:
                    if old.is_dir() and not old.is_symlink():
                        old.rmdir()
                    else:
                        old.unlink()

    def test_update_removes_only_the_test_files_the_manifest_proves_ours(self):
        """The unit tests are not part of the installed program, and an update removes the ones it had installed."""
        self.assertEqual(self.sb.run_install().returncode, 0)
        target = self.sb.home / '.local/share/whisptastic'
        self.assertFalse((target / 'test_voice.py').exists())
        # as 1.17.0 left it: its tests installed and recorded, one of them edited since
        (target / 'tests/fixtures/v1.13.2').mkdir(parents=True)
        ours = [target / 'test_voice.py', target / 'tests/fixtures/v1.13.2/claude-editor']
        edited = target / 'test_install.py'
        with open(target / '.install-manifest.sha256', 'a', encoding='utf-8') as manifest:
            for path in (*ours, edited):
                path.write_bytes(OLD_CLAUDE_EDITOR.read_bytes())
                manifest.write(f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {path}\n')
        edited.write_text('# my own change\n', encoding='utf-8')

        result = self.sb.run_install()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([path.exists() for path in ours], [False, False])
        self.assertFalse((target / 'tests').exists())
        self.assertEqual(edited.read_text(encoding='utf-8'), '# my own change\n')

    def test_pre_17_release_does_not_follow_linked_subdirectories(self):
        old = self._old_release()
        external = self.sb.home / 'external-bin'
        (old / 'bin').rename(external)
        (old / 'bin').symlink_to(external, target_is_directory=True)
        files = {p.name: p.read_bytes() for p in external.iterdir()}
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue((old / 'bin').is_symlink())
        self.assertEqual(files, {p.name: p.read_bytes() for p in external.iterdir()})
        self.assertIn('kept', res.stdout)


OLD_CLAUDE_VOICE = (
    '#!/usr/bin/bash\n'
    '# Opt-in Claude launcher: uses Claude\'s own draft editor, not PTY key injection.\n'
    'set -eu\n'
    'umask 077\n'
    'runtime=${XDG_RUNTIME_DIR:?Lokales KDE-Runtime-Verzeichnis fehlt}\n'
    'if [[ ! -d "$runtime" || -L "$runtime" || ! -O "$runtime" || $(stat -c %a -- "$runtime") != 700 || $(findmnt -n -o FSTYPE --target "$runtime") != tmpfs ]]; then\n'
    '  printf \'Kein privates tmpfs-Runtime-Verzeichnis verfügbar.\\n\' >&2\n'
    '  exit 1\n'
    'fi\n'
    '# Remove draft folders left behind by a crashed session. Each folder holds a lock that Claude and all\n'
    '# its child processes inherit (fd 9); while any of them lives the lock is held and the folder stays.\n'
    '# Folders without a lock file (older versions) are never touched.\n'
    'for old in "$runtime"/whisptastic-claude.* "$runtime"/herdr-voice-claude.*; do  # herdr-voice: name before 1.7.0\n'
    '  [[ -d "$old" && ! -L "$old" && -O "$old" && -f "$old/.lock" && ! -L "$old/.lock" ]] || continue\n'
    '  flock -n "$old/.lock" rm -r -- "$old" || true  # only succeeds when no process holds the lock\n'
    'done\n'
    'work=$(mktemp -d -- "$runtime/whisptastic-claude.XXXXXXXX")\n'
    'trap \'rm -r -- "$work"\' EXIT\n'
    'exec 9>"$work/.lock"\n'
    'flock -n 9\n'
    'export TMPDIR="$work" WHISPTASTIC_CLAUDE_TMP="$work"\n'
    'export VISUAL="$HOME/.local/share/whisptastic/claude-editor" EDITOR="$HOME/.local/share/whisptastic/claude-editor"\n'
    '"$HOME/.local/bin/claude" "$@"\n'
)

OLD_PILL_SYMBOLIC_SVG = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<!-- Whisptastic: switch to the compact pill. A solid capsule, recoloured by GTK (symbolic). -->\n'
    '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16">\n'
    '  <rect fill="#000" x="1" y="4.5" width="14" height="7" rx="3.5"/>\n'
    '</svg>\n'
)


class InstallerPutDataSafetyTests(unittest.TestCase):
    """Every put target must protect foreign files and symlinks, upgrade own old files, and support repeat runs."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)

    def test_foreign_launcher_aborts_before_copying_anything(self):
        for name in ('whisptastic', 'whisptastic-agent', 'codex-voice', 'opencode-voice', 'aider-voice', 'agy-voice', 'pi-voice',
                     'omp-voice', 'grok-voice'):
            with self.subTest(launcher=name):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                launcher = sb.home / '.local/bin' / name
                launcher.parent.mkdir(parents=True, exist_ok=True)
                launcher.write_text('#!/bin/sh\necho my-foreign-tool\n', encoding='utf-8')

                res = sb.run_install()
                self.assertNotEqual(res.returncode, 0, f'foreign {name} must abort install')
                self.assertEqual(launcher.read_text(encoding='utf-8'), '#!/bin/sh\necho my-foreign-tool\n')
                self.assertFalse((sb.home / '.local/share/whisptastic/voice.py').exists(),
                                 'must not copy program files when preflight finds a conflict')

    def test_an_update_killed_between_two_files_still_starts_and_can_be_finished(self):
        """The fault: a power cut during an update left a program that did not start, and that neither
        this release nor the next could be installed over."""
        target = self.sb.home / '.local/share/whisptastic'
        # kill -9 of the installer right after one named file is in place
        _write_exec(self.sb.fakebin / 'mv', """#!/usr/bin/bash
/usr/bin/mv "$@" || exit
[[ -z ${KILL_AFTER:-} || ${!#} != */.local/share/whisptastic/$KILL_AFTER ]] || kill -9 "$PPID"
""")
        def release(marker):
            for path in self.sb.src.glob('*.py'):
                path.write_text(path.read_text(encoding='utf-8') + f'# release {marker}\n', encoding='utf-8')

        # An earlier release that did not have the Right Ctrl service module yet, with its files in the program folder:
        # only the move to a release replaces them one by one.
        self.assertEqual(self.sb.run_install().returncode, 0)
        _flatten(target)
        (target / 'keyservice.py').unlink()
        manifest = target / '.install-manifest.sha256'
        manifest.write_text(''.join(line for line in manifest.read_text(encoding='utf-8').splitlines(True)
                                    if not line.endswith('/keyservice.py\n')), encoding='utf-8')
        for name, imports in (('relay.py', 'import backend, keytest\n'), ('keytest.py', 'import hotkey\n')):
            old = target / name
            old.write_text(imports, encoding='utf-8')
            with open(manifest, 'a', encoding='utf-8') as listed:
                listed.write(f'{hashlib.sha256(old.read_bytes()).hexdigest()}  {old}\n')
        release('two')

        for killed_after in ('keytest.py', 'relay.py'):
            with self.subTest(killed_after=killed_after):
                killed = self.sb.run_install(extra_env={'KILL_AFTER': killed_after})
                self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stdout + killed.stderr)
                starts = subprocess.run(['/usr/bin/python3', '-B', '-c', 'import relay, keytest'], cwd=target,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(starts.returncode, 0, starts.stderr)

        release('three')
        later = self.sb.run_install()

        self.assertEqual(later.returncode, 0, later.stdout + later.stderr)
        self.assertEqual((target / 'relay.py').read_text(encoding='utf-8'),
                         (self.sb.src / 'relay.py').read_text(encoding='utf-8'))

    def test_a_file_listed_with_two_hashes_stays_listed_after_a_later_update(self):
        """The fault: after an interrupted update the next one wrote both hashes of a file it did not replace on one
        line, which no later run could read."""
        target = self.sb.home / '.local/share/whisptastic'
        manifest = target / '.install-manifest.sha256'
        commit = self.sb.src / 'COMMIT'  # only a packed release has one
        commit.write_text('a1b2c3d of 2026-12-01\n', encoding='utf-8')
        self.assertEqual(self.sb.run_install().returncode, 0)
        with open(manifest, 'a', encoding='utf-8') as listed:  # the line of the release that was cut off
            listed.write(f'{hashlib.sha256(b"e4f5a6b of 2026-12-02").hexdigest()}  {target}/COMMIT\n')
        commit.unlink()
        changed = self.sb.src / 'relay.py'
        changed.write_text(changed.read_text(encoding='utf-8') + '# next release\n', encoding='utf-8')

        self.assertEqual(self.sb.run_install().returncode, 0)

        lines = manifest.read_text(encoding='utf-8').splitlines()
        self.assertEqual([line for line in lines if not re.fullmatch(r'[0-9a-f]{64}  /.+', line)], [])
        commit.write_text('0c1d2e3 of 2026-12-09\n', encoding='utf-8')
        later = self.sb.run_install()
        self.assertEqual(later.returncode, 0, later.stdout + later.stderr)

    def test_a_file_is_listed_on_disk_before_it_replaces_anything(self):
        """The fault: a power cut could keep a replaced file and lose the line that says it is Whisptastic's."""
        # sync notes what it was asked to bring to disk and how the manifest reads then; mv checks both
        _write_exec(self.sb.fakebin / 'sync', """#!/usr/bin/bash
for f; do [[ $f != -- ]] || continue
  printf '%s\\n' "$f" >> "$HOME/synced"
  [[ $f != */.install-manifest.sha256 ]] || /usr/bin/cp -- "$f" "$HOME/durable"
done
""")
        _write_exec(self.sb.fakebin / 'mv', """#!/usr/bin/bash
src=${@: -2:1} dest=${!#}
if [[ ${src##*/} == .whisptastic-put.* && $dest == */share/whisptastic/* ]]; then
  read -r sha _ < <(/usr/bin/sha256sum -- "$src")
  /usr/bin/grep -qxF -- "$src" "$HOME/synced" && /usr/bin/grep -qxF -- "$sha  $dest" "$HOME/durable" \\
    && echo "$dest" >> "$HOME/safe" || echo "$dest" >> "$HOME/unsafe"
fi
exec /usr/bin/mv "$@"
""")

        res = self.sb.run_install()

        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse((self.sb.home / 'unsafe').exists(), (self.sb.home / 'synced').read_text())
        self.assertIn('/relay.py\n', (self.sb.home / 'safe').read_text(encoding='utf-8'))

    def test_a_full_disk_is_named_instead_of_blaming_the_engine_folder(self):
        """The fault: with no space left the installer told the user to move a sound engine folder aside."""
        # df -Pk of a home file system with 200 KiB left
        _write_exec(self.sb.fakebin / 'df', """#!/usr/bin/bash
printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/sda1 498426880 498426680 200 100%% /home\n'
""")

        res = self.sb.run_install()

        out = res.stdout + res.stderr
        self.assertNotEqual(res.returncode, 0, out)
        self.assertIn('less than 2 MB free in your home folder', out)
        self.assertFalse((self.sb.home / '.local/share/whisptastic').exists())

    def test_foreign_desktop_entry_and_icon_abort_without_overwriting(self):
        desk = self.sb.home / '.local/share/applications/whisptastic.desktop'
        desk.parent.mkdir(parents=True, exist_ok=True)
        desk.write_text('[Desktop Entry]\nName=Foreign App\nExec=/usr/bin/true\n', encoding='utf-8')
        res = self.sb.run_install()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('Foreign App', desk.read_text(encoding='utf-8'))
        self.assertFalse((self.sb.home / '.local/share/whisptastic/voice.py').exists())

        desk.unlink()
        icon = self.sb.home / '.local/share/icons/hicolor/scalable/apps/whisptastic.svg'
        icon.parent.mkdir(parents=True, exist_ok=True)
        icon.write_text('<svg>foreign</svg>', encoding='utf-8')
        res2 = self.sb.run_install()
        self.assertNotEqual(res2.returncode, 0)
        self.assertEqual(icon.read_text(encoding='utf-8'), '<svg>foreign</svg>')

    def test_pre_17_whisptastic_desktop_upgrades_and_modified_copy_aborts(self):
        # v1.0.0..v1.6.2 wrote whisptastic.desktop with Exec=$HOME/.local/bin/herdr-voice;
        # the exact old entry must upgrade cleanly, while any modified copy stays a conflict.
        exact_old = (
            '[Desktop Entry]\n'
            'Type=Application\n'
            'Name=Whisptastic\n'
            'GenericName=Lokales Diktat\n'
            'Comment=Lokales Diktat mit Parakeet, Audio bleibt auf dem Rechner\n'
            f'Exec={self.sb.home}/.local/bin/herdr-voice\n'
            'Icon=whisptastic\n'
            'Terminal=false\n'
            'Categories=Utility;\n'
            'StartupWMClass=whisptastic\n'
        )
        desk = self.sb.home / '.local/share/applications/whisptastic.desktop'
        desk.parent.mkdir(parents=True, exist_ok=True)
        desk.write_text(exact_old, encoding='utf-8')

        check = self.sb.run_install('--check')
        self.assertNotIn('CONFLICT', check.stdout + check.stderr, check.stdout + check.stderr)

        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        updated = desk.read_text(encoding='utf-8')
        self.assertIn(f'Exec={self.sb.home}/.local/bin/whisptastic\n', updated)
        self.assertNotIn('herdr-voice', updated)

        # A modified copy that keeps the same Exec/Name/Icon/StartupWMClass must still conflict.
        sb2 = InstallerSandbox()
        self.addCleanup(sb2.cleanup)
        modified_old = (
            '[Desktop Entry]\n'
            'Type=Application\n'
            'Name=Whisptastic\n'
            'GenericName=Lokales Diktat\n'
            'Comment=My custom dictation launcher\n'
            f'Exec={sb2.home}/.local/bin/herdr-voice\n'
            'Icon=whisptastic\n'
            'Terminal=false\n'
            'Categories=Utility;\n'
            'StartupWMClass=whisptastic\n'
        )
        desk2 = sb2.home / '.local/share/applications/whisptastic.desktop'
        desk2.parent.mkdir(parents=True, exist_ok=True)
        desk2.write_text(modified_old, encoding='utf-8')

        res2 = sb2.run_install()
        self.assertNotEqual(res2.returncode, 0, 'modified pre-1.7 desktop entry must abort as a conflict')
        self.assertIn('CONFLICT', res2.stdout + res2.stderr)
        self.assertEqual(desk2.read_text(encoding='utf-8'), modified_old)
        self.assertFalse((sb2.home / '.local/share/whisptastic/voice.py').exists())

    def test_foreign_pi_and_omp_extensions_abort_without_overwriting(self):
        for folder in ('.pi/agent', '.omp/agent'):
            with self.subTest(folder=folder):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                ext = sb.home / folder / 'extensions/whisptastic.ts'
                ext.parent.mkdir(parents=True, exist_ok=True)
                ext.write_text('// my custom extension\nexport default function() {}\n', encoding='utf-8')
                res = sb.run_install()
                self.assertNotEqual(res.returncode, 0)
                self.assertIn('my custom extension', ext.read_text(encoding='utf-8'))
                self.assertFalse((sb.home / '.local/share/whisptastic/voice.py').exists())

    def test_symlinks_at_put_targets_abort_without_following(self):
        real_target = self.sb.home / 'my-dotfile'
        real_target.write_text('original-dotfile-content\n', encoding='utf-8')
        link = self.sb.home / '.local/bin/whisptastic-agent'
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(real_target)

        res = self.sb.run_install()
        self.assertNotEqual(res.returncode, 0)
        self.assertTrue(link.is_symlink())
        self.assertEqual(real_target.read_text(encoding='utf-8'), 'original-dotfile-content\n')
        self.assertIn('Move or remove it yourself, then run ./install.sh again', res.stderr)
        self.assertIn('Resolve them and run ./install.sh again.', res.stderr)

    def test_own_old_files_upgrade_cleanly_and_write_manifest(self):
        # Historical launchers (including later entries in the case table: opencode-voice, aider-voice).
        old_launcher = self.sb.home / '.local/bin/claude-voice'  # the historical file keeps its historical name
        old_launcher.parent.mkdir(parents=True, exist_ok=True)
        old_launcher.write_text(OLD_CLAUDE_VOICE, encoding='utf-8')
        launcher = self.sb.home / '.local/bin/whisptastic-agent'
        oc_launcher = self.sb.home / '.local/bin/opencode-voice'
        oc_launcher.write_text(
            '#!/usr/bin/bash\n'
            '# Opt-in OpenCode launcher with dictation (Ctrl+Alt+V), see agent-voice.\n'
            'exec "$HOME/.local/share/whisptastic/bin/agent-voice" opencode "$@"\n',
            encoding='utf-8',
        )
        aider_launcher = self.sb.home / '.local/bin/aider-voice'
        aider_launcher.write_text(
            '#!/usr/bin/bash\n'
            '# Opt-in Aider launcher with dictation (Ctrl+Alt+V), see agent-voice.\n'
            'exec "$HOME/.local/share/whisptastic/bin/agent-voice" aider "$@"\n',
            encoding='utf-8',
        )

        icon = self.sb.home / '.local/share/icons/hicolor/scalable/apps/whisptastic.svg'
        icon.parent.mkdir(parents=True, exist_ok=True)
        icon.write_text(OLD_WHISPTASTIC_SVG, encoding='utf-8')

        desk = self.sb.home / '.local/share/applications/whisptastic.desktop'
        desk.parent.mkdir(parents=True, exist_ok=True)
        desk.write_text(
            '[Desktop Entry]\nType=Application\nName=Whisptastic\nGenericName=Lokales Diktat\n'
            'Comment=Lokales Diktat mit Parakeet, Audio bleibt auf dem Rechner\n'
            f'Exec={self.sb.home}/.local/bin/whisptastic\nIcon=whisptastic\n'
            'Terminal=false\nCategories=Utility;\nStartupWMClass=whisptastic\n',
            encoding='utf-8',
        )

        pi_ext = self.sb.home / '.pi/agent/extensions/whisptastic.ts'
        pi_ext.parent.mkdir(parents=True, exist_ok=True)
        pi_ext.write_text(
            'import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";\n'
            'import { matchesKey, truncateToWidth } from "@earendil-works/pi-tui";\n'
            f'import {{ registerVoice }} from "{self.sb.home}/.local/share/whisptastic/harness.mjs";\n\n'
            'export default function (pi: ExtensionAPI) {\n'
            '  registerVoice(pi, "Pi", matchesKey, truncateToWidth);\n'
            '}\n',
            encoding='utf-8',
        )

        target = self.sb.home / '.local/share/whisptastic'
        target.mkdir(parents=True, exist_ok=True)
        # Pre-manifest target proof: old install.sh + VERSION + modified voice.py -> backed up!
        (target / 'install.sh').write_text('#!/usr/bin/bash\n# Whisptastic installer: old\n', encoding='utf-8')
        (target / 'VERSION').write_text('1.14.2\n', encoding='utf-8')
        (target / 'voice.py').write_text('# old pre-manifest voice.py\n', encoding='utf-8')

        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(launcher.read_bytes(), (self.sb.src / 'bin/whisptastic-agent').read_bytes())
        self.assertEqual(icon.read_bytes(), (self.sb.src / 'whisptastic.svg').read_bytes())
        manifest = target / '.install-manifest.sha256'
        self.assertTrue(manifest.is_file(), 'install manifest must be written')
        backups = list(target.glob('.bak.*'))
        self.assertTrue(backups, 'pre-manifest differing target files must be backed up with timestamped .bak')
        self.assertEqual((backups[0] / 'voice.py').read_text(encoding='utf-8'), '# old pre-manifest voice.py\n')

    def test_post_manifest_modified_file_aborts_and_preserves_edit(self):
        res1 = self.sb.run_install()
        self.assertEqual(res1.returncode, 0, res1.stdout + res1.stderr)

        launcher = self.sb.home / '.local/bin/whisptastic-agent'
        launcher.write_text('#!/usr/bin/bash\n# user custom wrapper\n', encoding='utf-8')

        res2 = self.sb.run_install()
        self.assertNotEqual(res2.returncode, 0, 'post-manifest modified launcher must not be silently overwritten')
        self.assertIn('user custom wrapper', launcher.read_text(encoding='utf-8'))

    def test_repeat_run_is_idempotent_and_check_passes(self):
        res1 = self.sb.run_install()
        self.assertEqual(res1.returncode, 0, res1.stdout + res1.stderr)

        launcher = self.sb.home / '.local/bin/whisptastic'
        stat1 = launcher.stat()

        res2 = self.sb.run_install()
        self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
        stat2 = launcher.stat()
        self.assertEqual((stat1.st_ino, stat1.st_mtime_ns), (stat2.st_ino, stat2.st_mtime_ns),
                         'repeat run must not rewrite unchanged files')

        chk = self.sb.run_install('--check')
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)

    def _wrap_sha256sum(self, after=''):
        """Notes the number of files of each hash call; the preflight's one call for all files has more than ten."""
        _write_exec(self.sb.fakebin / 'sha256sum', f"""#!/usr/bin/bash
echo "$#" >> "{self.sb.root}/hashes"
/usr/bin/sha256sum "$@" || exit
{after}
""")

    def test_a_check_starts_fewer_than_two_hash_processes_per_file(self):
        """Less compute: starting a process for each hash would take most of the installer's processor time."""
        self.assertEqual(self.sb.run_install().returncode, 0)
        self._wrap_sha256sum()

        res = self.sb.run_install('--check')

        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        manifest = self.sb.home / '.local/share/whisptastic/.install-manifest.sha256'
        files = len(manifest.read_text(encoding='utf-8').splitlines())
        hashes = (self.sb.root / 'hashes').read_text(encoding='utf-8').splitlines()
        self.assertLess(len(hashes), 2 * files, f'{len(hashes)} hash processes for {files} files')

    def test_a_file_changed_after_the_preflight_is_not_overwritten(self):
        """The preflight hashes all files at once; the user's edit made after that must still stop the update."""
        self.assertEqual(self.sb.run_install().returncode, 0)
        installed = self.sb.home / '.local/share/whisptastic/voice.css'
        source = self.sb.src / 'voice.css'
        source.write_text(source.read_text(encoding='utf-8') + '/* next release */\n', encoding='utf-8')
        self._wrap_sha256sum(f"""((${{#}} <= 10)) || echo '/* mine */' >> '{installed}'""")

        res = self.sb.run_install()

        self.assertNotEqual(res.returncode, 0, res.stdout)
        self.assertIn('voice.css does not match any known Whisptastic file', res.stdout + res.stderr)
        self.assertTrue(installed.read_text(encoding='utf-8').endswith('/* mine */\n'))


class InstalledCopyWithBrokenFilesTests(unittest.TestCase):
    """Source: a break attempt on the installer. With a program file missing or damaged, the installed copy printed shell
    errors, passed, or told people to run the same copy again, which has no other copy to restore a file from."""

    INSTALL_AGAIN = ('un the install command again: curl -fsSL https://github.com/TwinChoice/whisptastic/releases/'
                     'latest/download/get-whisptastic.sh | bash')
    ITSELF = 'share/whisptastic/install.sh'

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)
        self.data = self.sb.home / '.local/share/whisptastic'
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)

    def said(self, *args, code=1):
        result = self.sb.run_install(*args, script=self.data / 'install.sh')
        said = result.stdout + result.stderr
        self.assertEqual(result.returncode, code, said)
        for raw in ('No such file or directory', 'Permission denied', 'Traceback', 'SyntaxError', ': line ',
                    'command not found'):
            self.assertNotIn(raw, said)
        return said

    def assert_installing_again_repairs(self):
        again = self.sb.run_install()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.said('--check', code=0)

    def test_a_missing_file_names_the_install_command_which_restores_it(self):
        for name in ('voice.py', 'opencheck.py', 'hotkey.py', 'whisptastic.svg', 'bin/whisptastic', 'models.json',
                     'backend.py', 'i18n.py'):
            with self.subTest(name=name):
                (self.data / name).unlink()
                before = _home_state(self.sb.home)

                for args in (('--check',), ()):
                    said = self.said(*args)
                    self.assertIn(name, said)
                    self.assertIn(self.INSTALL_AGAIN, said)
                    self.assertNotIn(self.ITSELF, said)

                self.assertEqual(_home_state(self.sb.home), before)
                self.assert_installing_again_repairs()

    def test_a_file_that_cannot_be_used_has_to_be_moved_away_first(self):
        """The install command leaves a file it does not recognise alone and stops on it."""
        def unreadable(path):
            path.chmod(0)

        def cut_off(path):
            path.write_bytes(path.read_bytes()[:40])

        def cut_in_the_catalog_loader(path):
            lines = path.read_text(encoding='utf-8').splitlines(True)
            end = lines.index('    catalog, files, ids = [], set(), set()\n')
            path.write_text(''.join(lines[:end]), encoding='utf-8')

        for name, damage in (('voice.py', unreadable), ('models.json', cut_off), ('backend.py', cut_off),
                             ('backend.py', cut_in_the_catalog_loader), ('i18n.py', cut_off)):
            with self.subTest(name=name, damage=damage.__name__):
                path = self.data / name
                damage(path)

                for args in (('--check',), ()):
                    said = self.said(*args)
                    self.assertIn(name, said)
                    if name != 'models.json':
                        self.assertNotIn('models.json', said)
                    if name in ('backend.py', 'i18n.py'):
                        self.assertNotIn('i18n.py' if name == 'backend.py' else 'backend.py', said)
                    self.assertIn(f'~/.local/share/whisptastic/{name}', said)
                    self.assertIn('out of the way, then r' + self.INSTALL_AGAIN, said)
                    self.assertNotIn(self.ITSELF, said)

                path.rename(self.sb.root / f'moved-{path.name}')
                self.assert_installing_again_repairs()

    def test_a_changed_file_that_this_run_uses_stops_it_before_anything_changes(self):
        """A repair copied a damaged launcher or icon over the good one, took a cut-off opencheck.py for an open window
        and ended with shell or Python errors, some with exit status 0."""
        def cut_after_the_catalog(path):
            path.write_text(''.join(path.read_text(encoding='utf-8').splitlines(True)[:200]), encoding='utf-8')

        def linked(path):
            path.unlink()
            path.symlink_to('/etc/hosts')

        def emptied(path):
            path.write_bytes(b'')

        def broken_syntax(path):
            path.write_text('def broken(\n', encoding='utf-8')

        def other_checksum(path):  # still a valid catalog, but the intact model file no longer matches it
            path.write_text(re.sub(r'"sha256": "[0-9a-f]{64}"', f'"sha256": "{"0" * 64}"',
                                   path.read_text(encoding='utf-8')), encoding='utf-8')

        for name, damage in (('models.json', other_checksum), ('relay.py', broken_syntax), ('bridge.py', broken_syntax),
                             ('bin/codex-voice', broken_syntax), ('bin/whisptastic', linked),
                             ('whisptastic.svg', emptied), ('opencheck.py', emptied), ('opencheck.py', broken_syntax),
                             ('backend.py', cut_after_the_catalog), ('hotkey.py', broken_syntax),
                             ('right-ctrl-service', broken_syntax), ('keyservice.py', emptied)):
            with self.subTest(name=name, damage=damage.__name__):
                path = self.data / name
                damage(path)
                before = _home_state(self.sb.home)

                for args in (('--check',), ()):
                    said = self.said(*args)
                    self.assertIn(f'needed for this run: {name}. Move ~/.local/share/whisptastic/{name} out of the '
                                  f'way, then r{self.INSTALL_AGAIN}', said)
                    self.assertNotIn(self.ITSELF, said)

                self.assertEqual(_home_state(self.sb.home), before)
                path.unlink()
                self.assert_installing_again_repairs()

    def test_without_its_manifest_the_copy_vouches_for_nothing_and_the_install_command_repairs(self):
        """--check passed a broken voice.py, and a repair wrote a new manifest without the program files, so that the
        next update took all of them for someone else's."""
        for version in ('1.18.0-dev', '1.18.0'):  # a release takes the files over and keeps a copy of changed ones
            with self.subTest(version=version):
                for folder in (self.sb.src, self.data):
                    (folder / 'VERSION').write_text(f'{version}\n', encoding='utf-8')
                voice = self.data / 'voice.py'
                voice.write_text('def broken(\n', encoding='utf-8')
                (self.data / '.install-manifest.sha256').unlink()
                before = _home_state(self.sb.home)

                for args in (('--check',), ()):
                    said = self.said(*args)
                    self.assertIn('.install-manifest.sha256 is missing or lists no program files, so they '
                                  f'cannot be checked. R{self.INSTALL_AGAIN}', said)
                    self.assertNotIn(self.ITSELF, said)

                self.assertEqual(_home_state(self.sb.home), before)
                if version == '1.18.0-dev':
                    stopped = self.sb.run_install()
                    self.assertIn('voice.py already exists and does not match', stopped.stderr)
                    voice.unlink()
                self.assert_installing_again_repairs()

    def test_a_manifest_that_lists_no_program_files_has_to_be_moved_away_first(self):
        """The install command takes unlisted files over only without a manifest; an empty one, or one an earlier repair
        wrote without the program files, made it stop on every file that differs."""
        def emptied(lines):
            return []

        def without_program_files(lines):
            return [line for line in lines if '/share/whisptastic/' not in line]

        for folder in (self.sb.src, self.data):
            (folder / 'VERSION').write_text('1.18.0\n', encoding='utf-8')
        manifest = self.data / '.install-manifest.sha256'
        for damage, missing in ((emptied, None), (without_program_files, None), (emptied, 'sound.py')):
            with self.subTest(damage=damage.__name__, missing=missing):
                lines = manifest.read_text(encoding='utf-8').splitlines(True)
                manifest.write_text(''.join(damage(lines)), encoding='utf-8')
                (self.data / 'voice.py').write_text('# an earlier release\n', encoding='utf-8')
                if missing:
                    (self.data / missing).unlink()

                for args in (('--check',), ()):
                    said = self.said(*args)
                    self.assertIn(missing or 'lists no program files, so they cannot be checked.', said)
                    self.assertIn('Move ~/.local/share/whisptastic/.install-manifest.sha256 out of the way, then '
                                  f'r{self.INSTALL_AGAIN}', said)
                    self.assertNotIn(self.ITSELF, said)

                self.assertIn('voice.py already exists and does not match', self.sb.run_install().stderr)
                manifest.unlink()
                self.assert_installing_again_repairs()

    def test_turning_the_shell_integration_off_without_a_manifest_leaves_none_behind(self):
        """It wrote an empty one, and the next release then stopped on every program file that differs."""
        manifest = self.data / '.install-manifest.sha256'
        manifest.unlink()
        self.said('--no-shell-integration', code=0)
        self.assertFalse(manifest.exists())

        for folder in (self.sb.src, self.data):
            (folder / 'VERSION').write_text('1.18.0\n', encoding='utf-8')
        (self.data / 'voice.py').write_text('# an earlier release\n', encoding='utf-8')
        self.assert_installing_again_repairs()

    def test_a_missing_sha256sum_is_named_instead_of_the_program_files(self):
        """The file check ran before the check of the needed commands and took every file for a changed one."""
        path = self.sb.root / 'without-sha256sum'
        path.mkdir()
        for folder in (self.sb.fakebin, Path('/usr/bin')):
            for tool in folder.iterdir():
                if tool.name != 'sha256sum' and not os.path.lexists(path / tool.name):
                    (path / tool.name).symlink_to(tool)
        for script in (self.data / 'install.sh', self.sb.src / 'install.sh'):
            with self.subTest(script=script.parent.name):
                result = self.sb.run_install('--check', script=script, extra_env={'PATH': str(path)})
                said = result.stdout + result.stderr
                self.assertEqual(result.returncode, 1, said)
                self.assertIn('Missing: sha256sum\n', said)
                self.assertNotIn('command not found', said)
                self.assertNotIn('Changed since it was installed', said)

    def test_following_one_message_is_enough_when_several_files_are_damaged(self):
        """It named one of them, and the install command then stopped on the other. Moves only what the message names."""
        def edited(path):
            path.write_text(path.read_text(encoding='utf-8') + '# mine\n', encoding='utf-8')

        launcher = self.sb.home / '.local/bin/codex-voice'
        entry = self.sb.home / '.local/share/applications/whisptastic.desktop'
        voice, hotkey, opencheck = (self.data / name for name in ('voice.py', 'hotkey.py', 'opencheck.py'))
        for first, damage, others in ((hotkey, Path.unlink, (voice,)), (hotkey, edited, (voice,)),
                                      (hotkey, edited, (launcher,)), (hotkey, Path.unlink, (opencheck, launcher, entry))):
            with self.subTest(first=first.name, damage=damage.__name__, others=[path.name for path in others]):
                damage(first)
                for path in others:
                    edited(path)
                before = _home_state(self.sb.home)

                check, said = self.said('--check'), self.said()

                self.assertEqual(_home_state(self.sb.home), before)
                self.assertIn('Also changed, and in the way of a new install: ', said)
                self.assertNotIn('If it stops on another file', said)
                named = re.search(r'\. Move (.+?) out of the way', said)[1].split(', ')
                self.assertIn(f'Move {", ".join(named)} out of the way', check)
                for path in named:
                    Path(path.replace('~', str(self.sb.home), 1)).unlink()
                self.assert_installing_again_repairs()

    def test_damage_that_prevents_the_comparison_warns_of_further_files(self):
        """Without the file list or the model list, only the install command finds out what else is in its way."""
        for name in ('.install-manifest.sha256', 'backend.py', 'models.json'):
            with self.subTest(name=name):
                path = self.data / name
                kept = path.read_bytes()
                path.write_bytes(b'')
                said = self.said()
                self.assertIn(name, said)
                self.assertIn('in that folder instead. If it stops on another file, move that one too and run it again', said)
                path.write_bytes(kept)

    def test_broken_manifest_is_named_without_changing_the_install(self):
        """Unreadable, read-only, directory, symlink and partial file lists must not blame intact program files."""
        manifest = self.data / '.install-manifest.sha256'
        original = manifest.read_bytes()
        linked = self.sb.root / 'linked-manifest'
        for damage in ('unreadable', 'readonly', 'directory', 'symlink', 'dangling symlink', 'partial'):
            with self.subTest(damage=damage):
                if damage == 'unreadable':
                    manifest.chmod(0)
                elif damage == 'readonly':
                    manifest.chmod(0o400)
                elif damage == 'directory':
                    manifest.unlink()
                    manifest.mkdir()
                elif 'symlink' in damage:
                    linked.unlink(missing_ok=True)
                    if damage == 'symlink':
                        linked.write_bytes(original)
                    manifest.unlink()
                    manifest.symlink_to(linked)
                else:
                    manifest.write_bytes(b'\n'.join(line for line in original.splitlines()
                                                    if line.endswith(b'/CHANGELOG.md')) + b'\n')
                before_mode = os.lstat(manifest).st_mode
                before_voice = (self.data / 'voice.py').read_bytes()
                try:
                    for args in (('--check',), ()) + (() if damage == 'partial' else (('--no-shell-integration',),)):
                        said = self.said(*args)
                        self.assertIn('.install-manifest.sha256', said)
                        if damage == 'unreadable' and args == ('--check',):
                            self.assertIn('ownership could not be checked', said)
                            self.assertIn('Summary', said)
                        else:
                            self.assertIn('out of the way', said)
                        self.assertEqual('is a symlink' in said, 'symlink' in damage, said)
                        self.assertNotIn('needed for this run: i18n.py', said)
                    if damage != 'partial':
                        for args in (('--check',), (), ('--no-shell-integration',)):
                            source = self.sb.run_install(*args)
                            out = source.stdout + source.stderr
                            self.assertEqual(source.returncode, 1, out)
                            self.assertIn('~/.local/share/whisptastic/.install-manifest.sha256', out)
                            if damage == 'unreadable' and args == ('--check',):
                                self.assertIn('ownership could not be checked', out)
                                self.assertIn('Summary', out)
                            else:
                                self.assertIn('out of the way', out)
                            self.assertEqual('is a symlink' in out, 'symlink' in damage, out)
                            self.assertNotIn('Permission denied', out)
                            self.assertNotIn('Is a directory', out)
                    self.assertEqual(os.lstat(manifest).st_mode, before_mode)
                    if 'symlink' in damage:
                        self.assertEqual(os.readlink(manifest), str(linked))
                        self.assertEqual(linked.read_bytes() if linked.exists() else None,
                                         original if damage == 'symlink' else None)
                    self.assertEqual((self.data / 'voice.py').read_bytes(), before_voice)
                finally:
                    if damage in ('unreadable', 'readonly'):
                        manifest.chmod(0o600)
                    elif damage == 'directory':
                        manifest.rmdir()
                    elif 'symlink' in damage:
                        manifest.unlink()
                    manifest.write_bytes(original)

    def test_truncated_catalog_helpers_do_not_leak_or_blame_the_catalog(self):
        """Cut catalog helper modules and missing translations must preserve intact helpers without leaking tracebacks."""
        for name, damage in (('backend.py', 'syntax'), ('i18n.py', 'syntax'), ('i18n.py', 'strings')):
            with self.subTest(name=name, damage=damage):
                path = self.data / name
                other = 'i18n.py' if name == 'backend.py' else 'backend.py'
                original = path.read_bytes()
                if damage == 'syntax':
                    path.write_text('def broken(\n', encoding='utf-8')
                else:
                    path.write_text('STRINGS = {}\ndef t(k, *a, **kw): return k\n', encoding='utf-8')
                try:
                    said = self.said('--check')
                    self.assertIn(f'~/.local/share/whisptastic/{name}', said)
                    self.assertNotIn(other, said)
                    self.assertNotIn('models.json is invalid', said)
                    self.assertNotIn('SyntaxError', said)
                finally:
                    path.write_bytes(original)

        # Without a complete list the helpers are not run at all, so neither their faults nor the catalog's are guessed at.
        manifest = self.data / '.install-manifest.sha256'
        listed = manifest.read_bytes()
        i18n, models = self.data / 'i18n.py', self.data / 'models.json'
        intact = i18n.read_bytes(), models.read_bytes()
        i18n.write_text('STRINGS = {}\ndef t(k, *a, **kw): return k\n', encoding='utf-8')
        models.write_bytes(intact[1].replace(b'model.variant.compact', b'model.variant.missing', 1))
        without_models = b''.join(line for line in listed.splitlines(True) if b'/models.json' not in line)
        for lines, expected in ((None, 'is missing or lists no program files, so they cannot be checked. R'),
                                (without_models, 'does not list every program file, so they cannot be checked. Move '
                                 '~/.local/share/whisptastic/.install-manifest.sha256 out of the way, then r')):
            with self.subTest(manifest='partial' if lines else 'missing'):
                manifest.unlink()
                if lines:
                    manifest.write_bytes(lines)
                said = self.said('--check')
                self.assertIn(expected + self.INSTALL_AGAIN, said)
                self.assertIn('If it stops on another file, move that one too and run it again', said)
                self.assertNotIn('Move ~/.local/share/whisptastic/models.json', said)
                self.assertNotIn('Move ~/.local/share/whisptastic/i18n.py', said)
                self.assertNotIn(self.ITSELF, said)
                if not lines:
                    manifest.write_bytes(listed)

    def test_its_own_modules_run_only_after_they_match_the_file_list(self):
        """Code added to the installed backend.py ran in --check, a repair and --list-models before any file check."""
        manifest = self.data / '.install-manifest.sha256'
        listed = manifest.read_bytes()
        ran = self.sb.home / 'added-code-ran'
        modes = (('--check',), (), ('--list-models',))

        def without(name):
            return b''.join(line for line in listed.splitlines(True) if not line.endswith(f'/{name}\n'.encode()))

        for name in ('backend.py', 'i18n.py'):
            path = self.data / name
            intact = path.read_bytes()
            path.write_bytes(intact + f'\nopen({str(ran)!r}, "w").close()\n'.encode())
            for state, lines in (('listed', listed), ('missing', None), ('empty', b''), ('partial', without(name)),
                                 ('unreadable', listed)):
                manifest.unlink()
                if lines is not None:
                    manifest.write_bytes(lines)
                if state == 'unreadable':
                    manifest.chmod(0)
                for args in modes:
                    with self.subTest(name=name, manifest=state, args=args):
                        # Listing the models needs neither module, so without a list to compare with it still works.
                        listing = args == ('--list-models',) and state != 'listed'
                        said = self.said(*args, code=0 if listing else 1)
                        self.assertFalse(ran.exists(), said)
                        if listing:
                            self.assertIn('parakeet-compact', said)
                        elif state == 'listed':
                            self.assertIn(f'needed for this run: {name}. Move ~/.local/share/whisptastic/{name} out of '
                                          f'the way, then r{self.INSTALL_AGAIN}', said)
                        else:
                            self.assertIn('.install-manifest.sha256', said)
                if not manifest.exists():
                    manifest.write_bytes(listed)
                manifest.chmod(0o600)
            manifest.write_bytes(listed)
            path.write_bytes(intact)
        self.said('--list-models', code=0)
        self.said('--check', code=0)

    def test_a_list_that_appears_during_a_check_does_not_let_unchecked_files_run(self):
        """An update can finish between the comparison and the file check. The check then goes on with a complete list."""
        manifest = self.data / '.install-manifest.sha256'
        listed = manifest.read_text(encoding='utf-8')
        ran = self.sb.home / 'added-code-ran'
        late = self.sb.root / 'late-list'
        # The installer reads VERSION with head, after the comparison and before the file check.
        _write_exec(self.sb.fakebin / 'head', f"""#!/usr/bin/bash
[[ ! -e '{late}' ]] || /usr/bin/mv -- '{late}' '{manifest}'
exec /usr/bin/head "$@"
""")
        python = f'import os\nopen({str(ran)!r}, "w").close()\n'
        for name, code, status in (('backend.py', python, 1),  # its bytecode is outdated
                                   ('opencheck.py', python, 1), ('hotkey.py', python, 1),
                                   ('right-ctrl-service', f"#!/usr/bin/bash\n: > '{ran}'\n", 0)):
            path = self.data / name
            intact = path.read_bytes()
            changed = code.encode() + (intact if name.endswith('.py') else b'')
            for args in (('--check',), ()):
                path.write_bytes(changed)
                late.write_text(listed.replace(hashlib.sha256(intact).hexdigest(),
                                               hashlib.sha256(changed).hexdigest()), encoding='utf-8')
                manifest.unlink()
                with self.subTest(name=name, args=args):
                    said = self.said(*args, code=status if args else 1)
                    self.assertFalse(late.exists())
                    self.assertFalse(ran.exists(), said)
                    if args:
                        self.assertIn('not checked: installed helpers could not be verified', said)
                    else:
                        self.assertIn('The installed files changed while this run was starting. Nothing was modified.',
                                      said)
                        self.assertEqual(path.read_bytes(), changed)
                ran.unlink(missing_ok=True)
                path.write_bytes(intact)
                manifest.write_text(listed, encoding='utf-8')

    def test_changed_bytecode_never_runs_in_place_of_the_checked_source(self):
        """Python trusts bytecode that holds the hash of its source, so code hidden there ran with every file intact."""
        ran = self.sb.home / 'added-code-ran'
        for name in ('backend', 'i18n', 'hotkey'):
            source = _release(self.data) / f'{name}.py'
            cached = Path(importlib.util.cache_from_source(str(source)))
            intact = cached.read_bytes()
            text = source.read_bytes()
            code = compile(text + f'\nopen({str(ran)!r}, "w").close()\n'.encode(), str(source), 'exec', dont_inherit=True)
            changed = intact[:16] + marshal.dumps(code)  # the header with the hash of the source stays
            for args, status in ((('--list-models',), 0), (('--check',), 1), ((), 0)):
                with self.subTest(name=name, args=args):
                    cached.write_bytes(changed)
                    said = self.said(*args, code=status)
                    self.assertFalse(ran.exists(), said)
                    if args == ('--check',):
                        self.assertIn('1 compiled Python files missing or outdated', said)
            self.assertEqual(cached.read_bytes(), intact)

    def test_a_changed_module_is_named_together_with_other_changed_files(self):
        """One message has to name every file to move, also when backend.py is one of them."""
        for name in ('backend.py', 'voice.py'):
            path = self.data / name
            path.write_text(path.read_text(encoding='utf-8') + '# mine\n', encoding='utf-8')
        for args in (('--check',), ()):
            said = self.said(*args)
            self.assertIn('needed for this run: backend.py. Also changed, and in the way of a new install: '
                          '~/.local/share/whisptastic/voice.py.', said)
        (self.data / 'models.json').write_text('{', encoding='utf-8')
        said = self.said('--check')
        self.assertIn('needed for this run: backend.py. Move', said)
        self.assertNotIn('models.json', said)

    def test_after_the_home_folder_was_renamed_the_models_are_still_listed(self):
        """The file list then names the old home folder, and the unchanged modules must not count as changed."""
        manifest = self.data / '.install-manifest.sha256'
        manifest.write_text(manifest.read_text(encoding='utf-8').replace(str(self.sb.home), '/home/old name'),
                            encoding='utf-8')
        with (self.data / 'models.json').open('a', encoding='utf-8') as catalog:
            catalog.write('broken')
        self.assertIn('models.json is invalid', self.said('--list-models'))
        ran = self.sb.home / 'added-code-ran'
        with (self.data / 'backend.py').open('a', encoding='utf-8') as module:
            module.write(f'open({str(ran)!r}, "w").close()\n')
        self.assertIn('needed for this run: backend.py.', self.said('--list-models'))
        self.assertFalse(ran.exists())

    def test_a_foreign_file_hiding_a_python_module_is_named_instead_of_an_intact_file(self):
        """Source: a break attempt on the installer. A json.py of the user made it tell people to move the intact i18n.py."""
        for name, code in (('json.py', 'raise RuntimeError("mine")\n'), ('json.py', 'def loads(*a, **kw): return {}\n'),
                           ('json/__init__.py', 'mine = 1\n'), ('re.py', 'mine = 1\n')):
            with self.subTest(name=name, code=code):
                foreign = self.data / name
                foreign.parent.mkdir(exist_ok=True)
                foreign.write_text(code, encoding='utf-8')
                harmless = self.data / 'code.py'
                harmless.write_text('mine = 1\n', encoding='utf-8')
                shown = name.removesuffix('/__init__.py')
                before = _home_state(self.sb.home)

                for args in (('--check',), (), ('--list-models',)):
                    said = self.said(*args)
                    self.assertIn(f'stopping: ~/.local/share/whisptastic/{shown}. Move', said)
                    for intact in ('i18n.py', 'backend.py', 'models.json', 'code.py'):
                        self.assertNotIn(intact, said)

                self.assertEqual(_home_state(self.sb.home), before)
                (self.data / shown).rename(self.sb.root / f'moved-{len(list(self.sb.root.iterdir()))}')
                self.said('--check', code=0)

    def test_an_edited_backend_that_rejects_the_catalog_is_named_instead_of_the_intact_catalog(self):
        """Source: a break attempt on the installer. A ValueError from an edited backend.py made it tell people to move the
        intact models.json."""
        backend = self.data / 'backend.py'
        original = backend.read_text(encoding='utf-8')
        rejects = original.replace('    if strict and len(defaults) != 1:\n', '    if strict:\n')
        no_default = original.replace('    return catalog\n', '    return []\n', 1)
        for code in (rejects, no_default, 'raise SystemExit(1)\n'):
            self.assertNotEqual(code, original)
            with self.subTest(code=code[-40:]):
                backend.write_text(code, encoding='utf-8')
                for args in (('--check',), (), ('--list-models',)):
                    said = self.said(*args)
                    self.assertIn('Move ~/.local/share/whisptastic/backend.py out of the way, then r' + self.INSTALL_AGAIN,
                                  said)
                    self.assertNotIn('models.json', said)

        with self.subTest('without a list backend.py is not run, so neither file is blamed'):
            backend.write_text(rejects, encoding='utf-8')
            manifest = self.data / '.install-manifest.sha256'
            saved = manifest.read_bytes()
            manifest.unlink()
            said = self.said('--check')
            self.assertIn('is missing or lists no program files, so they cannot be checked', said)
            self.assertIn(self.INSTALL_AGAIN, said)
            self.assertNotIn('out of the way', said)
            manifest.write_bytes(saved)

        backend.rename(self.sb.root / 'moved-backend.py')
        self.assert_installing_again_repairs()

    def test_blocked_program_directories_are_named_for_repair(self):
        """A file in place of a program folder must be moved aside, while an unreadable directory advises restoring permissions."""
        for folder in ('bin', 'icons', 'sounds', 'LICENSES'):
            for damage in ('file', 'unreadable'):
                with self.subTest(folder=folder, damage=damage):
                    path = self.data / folder
                    saved = self.sb.root / ('saved-' + folder)
                    path.rename(saved)
                    if damage == 'file':
                        path.write_text('my file', encoding='utf-8')
                    else:
                        saved.rename(path)
                        path.chmod(0)
                    try:
                        said = self.said('--check')
                        self.assertIn(f'~/.local/share/whisptastic/{folder}', said)
                        if damage == 'file':
                            self.assertIn('out of the way', said)
                        else:
                            self.assertIn('Restore permissions', said)
                            self.assertNotIn('out of the way', said)
                        for args in (('--check',), ()):
                            source = self.sb.run_install(*args)
                            out = source.stdout + source.stderr
                            self.assertEqual(source.returncode, 1, out)
                            self.assertIn(f'~/.local/share/whisptastic/{folder}', out)
                            if damage == 'file':
                                self.assertIn('Move or remove it yourself', out)
                            else:
                                self.assertIn('Restore permissions', out)
                                self.assertNotIn('Move or remove it yourself', out)
                            self.assertNotIn('Permission denied', out)
                            self.assertNotIn('File exists', out)
                    finally:
                        if damage == 'file':
                            path.unlink()
                            saved.rename(path)
                        else:
                            path.chmod(0o700)
                    self.assert_installing_again_repairs()

    def test_blocking_roots_and_wrong_size_model_are_named(self):
        """A blocking engine/models root or wrong-size model must be named, and same-size models must keep a checksum note."""
        hotkey = self.data / 'hotkey.py'
        for root in ('engine', 'models'):
            with self.subTest(root=root):
                path = self.data / root
                saved = self.sb.root / ('saved-' + root)
                path.rename(saved)
                path.write_text('my file', encoding='utf-8')
                hotkey.unlink()
                try:
                    said = self.said('--check')
                    self.assertIn(f'~/.local/share/whisptastic/{root}', said)
                    self.assertIn('out of the way', said)
                finally:
                    path.unlink()
                    saved.rename(path)
                self.assert_installing_again_repairs()
        model = self.data / 'models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        model.chmod(0o600)
        model.write_bytes(b'x' * model.stat().st_size)
        hotkey.unlink()
        said = self.said('--check')
        self.assertIn('Model checksums are checked during the install command', said)
        model.write_bytes(b'cut short')
        said = self.said('--check')
        self.assertIn(str(model).replace(str(self.sb.home), '~'), said)
        self.assertIn('out of the way', said)
        self.assertNotIn('Model checksums are checked during the install command', said)
        model.unlink()
        self.assert_installing_again_repairs()

    def assert_blocked_destinations_fail_cleanly(self, *cases):
        """Every write destination fails cleanly in installed preflight and Stage 2. The cases are spread over several
        tests because each runs the installer up to three times and tools/run_tests.py ends a test that takes too long.
        """
        hotkey = self.data / 'hotkey.py'
        orig_hotkey = hotkey.read_bytes()
        for rel, damage, extra_args, run_installed, delete_hotkey in cases:
            with self.subTest(rel=rel, damage=damage):
                path = self.sb.home / rel
                saved = self.sb.root / ('saved-' + rel.replace('/', '_'))
                created_parent = None
                if not path.parent.exists():
                    path.parent.mkdir(parents=True)
                    created_parent = path.parent
                existed = os.path.lexists(path)
                orig_mode = os.lstat(path).st_mode if existed else None
                if delete_hotkey and hotkey.exists():
                    hotkey.unlink()
                if damage in ('file', 'dir'):
                    if existed:
                        path.rename(saved)
                    if damage == 'file':
                        path.write_text('blocking', encoding='utf-8')
                    else:
                        path.mkdir()
                else:
                    if not existed:
                        if rel.endswith(('whisptastic', 'bin', 'engine', 'models', 'applications', 'apps',
                                         'extensions', 'conf.d')):
                            path.mkdir()
                        else:
                            path.write_text('', encoding='utf-8')
                    path.chmod(0 if damage == 'chmod000' else 0o500)
                try:
                    is_perm = damage in ('chmod000', 'chmod500')
                    if run_installed:
                        said = self.said('--check', *extra_args)
                        self.assertIn(f'~/{rel}', said)
                        if delete_hotkey:
                            self.assertIn('hotkey.py', said)
                            self.assertIn(self.INSTALL_AGAIN, said)
                            self.assertNotIn(self.ITSELF, said)
                        if is_perm:
                            self.assertIn('Restore permissions', said)
                            self.assertNotIn('out of the way', said)
                            self.assertNotIn('Move or remove it yourself', said)
                        elif delete_hotkey or rel.startswith('.local/share/whisptastic'):
                            self.assertIn('out of the way', said)
                        else:
                            self.assertIn('Move or remove it yourself', said)
                        self.assertNotIn('If it stops on another file', said)
                        if rel == '.local/share/whisptastic/models':
                            self.assertNotIn('Model checksums are checked during the install command', said)
                    for args in (('--check', *extra_args), extra_args):
                        source = self.sb.run_install(*args)
                        out = source.stdout + source.stderr
                        if rel == '.local/state/whisptastic/shell-files' and not args:
                            self.assertEqual(source.returncode, 0, out)
                        else:
                            self.assertEqual(source.returncode, 1, out)
                        self.assertIn(f'~/{rel}', out)
                        if is_perm:
                            self.assertIn('Restore permissions', out)
                            self.assertNotIn('Move or remove it yourself', out)
                            self.assertNotIn('out of the way', out)
                        else:
                            self.assertIn('Move or remove it yourself', out)
                        for raw in ('Permission denied', 'File exists', 'cannot overwrite directory',
                                    'Not every file could be put back'):
                            self.assertNotIn(raw, out)
                    state_dir = self.sb.home / '.local/state/whisptastic'
                    if state_dir.is_dir() and os.access(state_dir, os.R_OK | os.X_OK):
                        self.assertEqual(list(state_dir.glob('unrestored.*')), [])
                finally:
                    if damage in ('chmod000', 'chmod500'):
                        path.chmod(0o700 if path.is_dir() else 0o600)
                        if not existed:
                            if path.is_dir():
                                path.rmdir()
                            else:
                                path.unlink()
                        elif orig_mode is not None:
                            path.chmod(orig_mode & 0o777)
                    else:
                        if path.is_dir() and not path.is_symlink():
                            path.rmdir()
                        else:
                            path.unlink()
                        if existed:
                            saved.rename(path)
                    if created_parent is not None:
                        shutil.rmtree(created_parent.parent if created_parent.name in ('agent', 'fish')
                                      else created_parent, ignore_errors=True)
                    if not hotkey.exists():
                        hotkey.write_bytes(orig_hotkey)
        self.assert_installing_again_repairs()

    def test_shared_write_path_preflight_catches_every_blocked_program_folder(self):
        self.assert_blocked_destinations_fail_cleanly(
            ('.local/share/whisptastic', 'chmod500', (), True, True),
            ('.local/share/whisptastic', 'chmod500', (), True, False),
            ('.local/share/whisptastic', 'chmod000', (), False, False),
            ('.local/share/whisptastic/bin', 'chmod500', (), True, False),
        )

    def test_shared_write_path_preflight_catches_every_blocked_engine_or_model_folder(self):
        self.assert_blocked_destinations_fail_cleanly(
            ('.local/share/whisptastic/engine', 'chmod500', (), True, True),
            ('.local/share/whisptastic/engine/current', 'dir', (), True, True),
            ('.local/share/whisptastic/engine/build.log', 'dir', (), True, True),
            ('.local/share/whisptastic/models', 'chmod500', (), True, True),
        )

    def test_shared_write_path_preflight_catches_every_blocked_command_or_menu_entry(self):
        self.assert_blocked_destinations_fail_cleanly(
            ('.local/bin', 'chmod000', (), True, True),
            ('.local/bin', 'chmod000', (), True, False),
            ('.local/bin', 'file', (), True, True),
            ('.local/share/applications', 'file', (), True, True),
            ('.local/share/icons/hicolor/scalable/apps', 'file', (), True, True),
        )

    def test_shared_write_path_preflight_catches_every_blocked_state_file(self):
        self.assert_blocked_destinations_fail_cleanly(
            ('.local/state/whisptastic', 'file', (), True, True),
            ('.local/state/whisptastic', 'chmod500', (), True, True),
            ('.local/state/whisptastic/shell-files', 'chmod000', (), True, True),
            ('.local/state/whisptastic/shell-integration-answer', 'dir', (), True, True),
            ('.local/state/whisptastic/open.log', 'dir', (), True, True),
        )

    def test_shared_write_path_preflight_catches_every_blocked_agent_or_shell_folder(self):
        self.assert_blocked_destinations_fail_cleanly(
            ('.pi/agent/extensions', 'file', (), True, True),
            ('.omp/agent/extensions', 'file', (), True, True),
            ('.config/fish/conf.d', 'file', ('--shell-integration',), True, True),
        )

    def test_unreadable_shell_files_fails_shell_removal_and_write_only_logs_are_allowed(self):
        """An unreadable shell-files list blocks --no-shell-integration; write-only logs stay valid; read-only HOME advises restoring permissions."""
        state_dir = self.sb.home / '.local/state/whisptastic'
        state_dir.mkdir(parents=True, exist_ok=True)
        shell_files = state_dir / 'shell-files'
        shell_files.write_text('~/other-zsh/.zshrc\n', encoding='utf-8')
        shell_files.chmod(0)
        try:
            for args in (('--no-shell-integration', '--check'), ('--no-shell-integration',)):
                said = self.said(*args)
                self.assertIn('~/.local/state/whisptastic/shell-files', said)
                self.assertIn('Restore permissions', said)
                self.assertNotIn('out of the way', said)
                self.assertNotIn('Move or remove it yourself', said)
        finally:
            shell_files.chmod(0o600)
            shell_files.unlink()

        for log_path in (self.data / 'engine/build.log', state_dir / 'open.log'):
            with self.subTest(log=log_path.name):
                log_path.write_text('', encoding='utf-8')
                log_path.chmod(0o200)
                try:
                    self.said('--check', code=0)
                    source = self.sb.run_install('--check')
                    self.assertEqual(source.returncode, 0, source.stdout + source.stderr)
                finally:
                    log_path.chmod(0o600)
                    log_path.unlink()

        # State files that must be read as well as written still reject write-only mode.
        answer_file = state_dir / 'shell-integration-answer'
        answer_file.write_text('no\n', encoding='utf-8')
        answer_file.chmod(0o200)
        try:
            source = self.sb.run_install('--check')
            out = source.stdout + source.stderr
            self.assertEqual(source.returncode, 1, out)
            self.assertIn('~/.local/state/whisptastic/shell-integration-answer', out)
            self.assertIn('Restore permissions', out)
            self.assertNotIn('Move or remove it yourself', out)
        finally:
            answer_file.chmod(0o600)
            answer_file.unlink()

        # A read-only HOME acting as nearest existing ancestor must never be recommended for moving or deleting.
        fresh = InstallerSandbox()
        self.addCleanup(fresh.cleanup)
        fresh.home.chmod(0o500)
        try:
            source = fresh.run_install('--check')
            out = source.stdout + source.stderr
            self.assertEqual(source.returncode, 1, out)
            self.assertIn(f'{fresh.home} is not readable and writable. Restore permissions', out)
            self.assertNotIn('Move or remove it yourself', out)
            self.assertNotIn('out of the way', out)
        finally:
            fresh.home.chmod(0o700)

        # Damaged program code with a read-only program directory must still name the file and the install command.
        for name, used in (('hotkey.py', True), ('voice.py', False)):
            with self.subTest(program_file=name):
                target_file = self.data / name
                orig_bytes = target_file.read_bytes()
                target_file.write_text('def broken(\n', encoding='utf-8')
                self.data.chmod(0o500)
                try:
                    for args in (('--check',), ()):
                        said = self.said(*args)
                        self.assertIn(name, said)
                        self.assertIn(self.INSTALL_AGAIN, said)
                        self.assertNotIn('Move ~/.local/share/whisptastic out of the way', said)
                        self.assertNotIn('move ~/.local/share/whisptastic out of the way', said)
                        if used:
                            self.assertIn('Restore permissions on: ~/.local/share/whisptastic', said)
                            self.assertIn(f'Move ~/.local/share/whisptastic/{name} out of the way', said)
                            self.assertNotIn(self.ITSELF, said)
                        else:
                            self.assertIn('Restore permissions on ~/.local/share/whisptastic', said)
                            self.assertIn('Leave the changed files if you edited them yourself', said)
                            self.assertIn(f'move ~/.local/share/whisptastic/{name} out of the way', said)
                finally:
                    self.data.chmod(0o700)
                    target_file.write_bytes(orig_bytes)

    def test_an_empty_git_folder_does_not_make_it_a_checkout(self):
        """The advice was to restore the files with git, which has none of them."""
        (self.data / '.git').mkdir()
        (self.data / 'hotkey.py').unlink()
        said = self.said()
        self.assertIn('hotkey.py', said)
        self.assertIn(self.INSTALL_AGAIN, said)
        self.assertNotIn('with git', said)

    def test_an_unreadable_commit_file_does_not_stop_the_run(self):
        """It only adds the commit to the version line."""
        commit = self.data / 'COMMIT'
        commit.write_text('e4f5a6b\n', encoding='utf-8')
        commit.chmod(0)

        self.said('--check', code=0)
        self.said(code=0)

    def test_a_changed_file_is_named_and_does_not_stop_the_run(self):
        """It may be the user's own edit, so only --check counts it as open."""
        # the window check needs a launcher, so the second open item is one that the installed copy does repair
        launcher = self.sb.home / '.local/bin/codex-voice'
        for name, other_item in (('voice.css', False), ('voice.py', False), ('voice.py', True)):
            with self.subTest(name=name, other_item=other_item):
                path = self.data / name
                path.write_bytes(path.read_bytes() + b'\n')
                changed = path.read_bytes()
                if other_item:
                    launcher.unlink()

                check = self.said('--check')
                repair = self.said(code=0)

                for said in (check, repair):
                    self.assertIn(f'changed since it was installed: {name}.', said)
                    self.assertIn(f'~/.local/share/whisptastic/{name}', said)
                    self.assertIn('out of the way, then r' + self.INSTALL_AGAIN, said)
                if other_item:
                    self.assertIn('install.sh to update or repair the rest.', check)
                    self.assertTrue(launcher.is_file())
                else:
                    self.assertIn('1 open items in 1 stage.', check)
                    self.assertNotIn('to update or repair', check)
                    self.assertNotIn('not checked: the installation is missing or not up to date', check)
                self.assertEqual(path.read_bytes(), changed)
                path.unlink()
                self.assert_installing_again_repairs()

    def test_a_window_that_does_not_open_names_the_install_command(self):
        """The hint to run the installed copy looped: it had just found everything it can repair in order."""
        launcher = self.sb.home / '.local/bin/whisptastic'
        (self.sb.src / 'bin/whisptastic').write_text('#!/usr/bin/bash\nexit 7\n', encoding='utf-8')
        update = self.sb.run_install()
        self.assertEqual(update.returncode, 0, update.stdout + update.stderr)
        self.assertIn('exit 7', launcher.read_text(encoding='utf-8'))
        with socket.socket(socket.AF_UNIX) as display:
            display.bind(str(self.sb.runtime / 'wayland-test'))
            for args in (('--check',), ()):
                with self.subTest(args=args):
                    said = self.said(*args)
                    self.assertIn('the window did not open', said)
                    self.assertIn(self.INSTALL_AGAIN, said)
                    self.assertNotIn(f'{self.ITSELF} to repair', said)
                    self.assertNotIn(f'Read it, then run ~/.local/{self.ITSELF}', said)
            voice = self.data / 'voice.py'  # the install command stops on an edited one
            voice.write_text(voice.read_text(encoding='utf-8') + '# mine\n', encoding='utf-8')
            self.assertIn('Read it, then move ~/.local/share/whisptastic/voice.py out of the way, then r'
                          + self.INSTALL_AGAIN, self.said())


class CheckoutInTheInstallFolderTests(unittest.TestCase):
    """Intent: the installer never sends people to a copy that cannot help. A checkout placed in the install folder has no
    manifest of its files, yet it can install, and git restores a missing one."""

    def test_it_installs_and_sends_a_missing_file_to_git(self):
        sb = InstallerSandbox()
        self.addCleanup(sb.cleanup)
        data = sb.home / '.local/share/whisptastic'
        shutil.copytree(sb.src, data)
        git = ['/usr/bin/git', '-C', str(data), '-c', 'user.name=test', '-c', 'user.email=test@example.invalid']
        for args in (['init', '-q'], ['add', '-A'], ['commit', '-qm', 'test']):
            subprocess.run(git + args, check=True, capture_output=True, timeout=30)
        installer = data / 'install.sh'

        for args in ((), ('--check',)):
            result = sb.run_install(*args, script=installer)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for name in ('voice.py', 'backend.py'):
            with self.subTest(name=name):
                (data / name).unlink()
                stopped = sb.run_install(script=installer)
                self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
                self.assertIn(name, stopped.stderr)
                self.assertIn('Restore the files with git in ~/.local/share/whisptastic, then run '
                              '~/.local/share/whisptastic/install.sh again', stopped.stderr)

                subprocess.run([*git, 'checkout', '--', name], check=True, capture_output=True, timeout=30)
                again = sb.run_install(script=installer)
                self.assertEqual(again.returncode, 0, again.stdout + again.stderr)


def _wayland_socket():
    display, runtime = os.environ.get('WAYLAND_DISPLAY'), os.environ.get('XDG_RUNTIME_DIR', '')
    path = os.path.join(runtime, display) if display else ''
    return path if path and Path(path).is_socket() else None


def _release(data):
    """The folder of the active release, which holds the installed files the program folder links to."""
    return (data / 'current').resolve()


def _flatten(data):
    """The installed files as every version before release folders left them: in the program folder itself."""
    release = _release(data)
    for path in sorted(data.rglob('*')):
        if path.is_symlink() and os.readlink(path).endswith(f'current/{path.relative_to(data)}'):
            copy = path.resolve()
            path.unlink()
            shutil.copy2(copy, path)
    shutil.move(release / '__pycache__', data / '__pycache__')
    manifest = data / '.install-manifest.sha256'
    listed = manifest.read_text(encoding='utf-8').replace(f'{data}/releases/{release.name}/', f'{data}/')
    manifest.write_text(''.join(sorted(set(listed.splitlines(True)))), encoding='utf-8')
    (data / 'current').unlink()
    shutil.rmtree(data / 'releases')


class InstallerCompiledModulesTests(unittest.TestCase):
    """The installed programs run with -B and write no bytecode, so install.sh compiles the modules."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.target = self.sb.home / '.local/share/whisptastic'
        self.manifest = self.target / '.install-manifest.sha256'
        self.tag = sys.implementation.cache_tag

    def compiled(self, module):
        return _release(self.target) / f'__pycache__/{module}.{self.tag}.pyc'

    def python(self, *args):
        """Runs as the launchers do: -v names each module's source of code on stderr."""
        return subprocess.run(['/usr/bin/python3', '-EsB', '-v', *args], cwd='/', env={'HOME': str(self.sb.home)},
                              capture_output=True, text=True, timeout=30)

    def test_the_relay_starter_runs_on_the_installed_bytecode(self):
        res = self.python(str(self.target / 'start_relay.py'))

        self.assertEqual(res.returncode, 2, res.stderr)
        self.assertIn('Usage: relay.py', res.stderr)
        for module in ('relay', 'bridge', 'backend', 'keytest'):
            self.assertIn(f"# {self.compiled(module)} matches {_release(self.target) / module}.py", res.stderr)

    def test_the_window_starter_passes_the_arguments_and_exit_code_on(self):
        (self.target / 'voice.py').write_text('import sys\ndef main():\n    print(sys.argv)\n    return 7\n', 'utf-8')

        res = self.python(str(self.target / 'start_voice.py'), '--host', 'Pi')

        self.assertEqual(res.returncode, 7, res.stderr)
        # The running program keeps the release it started from, whatever an update switches to meanwhile.
        self.assertEqual(res.stdout, f"['{_release(self.target) / 'voice.py'}', '--host', 'Pi']\n")

    def test_every_module_is_compiled_with_a_checked_hash_and_listed(self):
        release = _release(self.target)
        modules = sorted(p.stem for p in release.glob('*.py') if not p.name.startswith('start_'))
        self.assertEqual(sorted(p.name for p in (release / '__pycache__').iterdir()),
                         [f'{m}.{self.tag}.pyc' for m in modules])
        listed = self.manifest.read_text(encoding='utf-8')
        for module in modules:
            data = self.compiled(module).read_bytes()
            self.assertEqual(int.from_bytes(data[4:8], 'little'), 0b11, module)  # hash-based, source checked
            self.assertIn(f'{hashlib.sha256(data).hexdigest()}  {self.compiled(module)}\n', listed)

    def test_a_module_replaced_without_its_bytecode_never_runs_old_code(self):
        """An update can stop between a module and its bytecode: same size and time must not count as the same."""
        module = self.target / 'dictionary.py'
        module.write_text("WORD = 'old'\n", encoding='utf-8')
        os.utime(module, (1_700_000_000, 1_700_000_000))
        shutil.copy2(module, self.sb.src / 'dictionary.py')
        self.manifest.unlink()
        self.assertEqual(self.sb.run_install().returncode, 0)
        module.write_text("WORD = 'new'\n", encoding='utf-8')
        os.utime(module, (1_700_000_000, 1_700_000_000))

        res = self.python('-c', f'import sys; sys.path.insert(0, {str(self.target)!r}); '
                          'import dictionary; print(dictionary.WORD)')

        self.assertEqual(res.stdout, 'new\n', res.stderr)

    def test_check_names_missing_bytecode_and_writes_nothing(self):
        self.compiled('backend').unlink()
        before = _home_state(self.sb.home)

        res = self.sb.run_install('--check')

        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn('1 compiled Python files missing or outdated', res.stdout)
        self.assertEqual(_home_state(self.sb.home), before)
        again = self.sb.run_install()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertTrue(self.compiled('backend').is_file())
        clean = self.sb.run_install('--check')
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
        self.assertNotIn('compiled Python', clean.stdout)

    def test_bytecode_that_no_longer_belongs_is_removed(self):
        cache = _release(self.target) / '__pycache__'
        old_python = cache / 'relay.cpython-39.pyc'  # before an upgrade of the system Python
        dropped_module = cache / f'pill.{self.tag}.pyc'  # listed, but no longer shipped
        unrelated = cache / f'mine.{self.tag}.pyc'
        for path in (old_python, dropped_module, unrelated):
            path.write_bytes(b'bytecode')
        with open(self.manifest, 'a', encoding='utf-8') as listed:
            listed.write(f'{hashlib.sha256(b"bytecode").hexdigest()}  {dropped_module}\n')

        res = self.sb.run_install()

        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(old_python.exists())
        self.assertFalse(dropped_module.exists())
        self.assertTrue(unrelated.exists())
        self.assertNotIn(str(dropped_module), self.manifest.read_text(encoding='utf-8'))

    def test_bytecode_python_wrote_itself_is_replaced(self):
        """A run without -B leaves timestamp bytecode under the same name, which no manifest lists."""
        self.manifest.write_text(''.join(line for line in self.manifest.read_text(encoding='utf-8').splitlines(True)
                                         if '__pycache__' not in line), encoding='utf-8')
        good = self.compiled('backend').read_bytes()
        py_compile.compile(str(self.target / 'backend.py'), str(self.compiled('backend')))

        res = self.sb.run_install()

        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.compiled('backend').read_bytes(), good)

    def test_a_python_that_cannot_compile_leaves_a_working_installation(self):
        (self.sb.src / 'sound.py').write_text('def broken(:\n', encoding='utf-8')

        res = self.sb.run_install()

        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn('Python files not compiled', res.stdout)

    def update_around(self, *said):
        """A repair of the active release, or the move of a flat install into one, must run although something in a
        __pycache__ is in the way, and --check must agree. A new version gets a folder of its own, where nothing can be
        in the way."""
        (self.target / 'THIRD_PARTY.md').unlink()

        res = self.sb.run_install()

        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue((self.target / 'THIRD_PARTY.md').is_file())
        check = self.sb.run_install('--check')
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        for line in said:
            self.assertIn(line, res.stdout)
            self.assertIn(line, check.stdout)

    def test_files_in_the_way_of_bytecode_do_not_stop_an_update(self):
        linked, folder, unreadable = map(self.compiled, ('relay', 'bridge', 'keytest'))
        old_python = _release(self.target) / '__pycache__/relay.cpython-39.pyc'
        for path in (linked, folder, unreadable):
            path.unlink()
        linked.symlink_to('/nowhere')
        folder.mkdir()
        old_python.mkdir()
        unreadable.write_bytes(b'bytecode')  # written by root with a strict umask
        unreadable.chmod(0)
        self.compiled('sound').write_bytes(b'outdated')
        with open(self.manifest, 'a', encoding='utf-8') as listed:
            listed.write(f'{hashlib.sha256(b"outdated").hexdigest()}  {self.compiled("sound")}\n')

        self.update_around(*(f'__pycache__/{path.name} (not a readable file)'
                             for path in (linked, folder, unreadable, old_python)))

        self.assertEqual(os.readlink(linked), '/nowhere')
        self.assertTrue(folder.is_dir() and old_python.is_dir())
        self.assertEqual(unreadable.stat().st_mode & 0o777, 0)
        self.assertNotEqual(self.compiled('sound').read_bytes(), b'outdated')

    def test_a_bytecode_folder_of_root_does_not_stop_an_update(self):
        """Running a module as root without -B leaves one that the user can neither write to nor chmod."""
        _write_exec(self.sb.fakebin / 'chmod', """#!/usr/bin/bash
[[ ${!#} == */__pycache__ ]] && { echo 'chmod: Operation not permitted' >&2; exit 1; }
exec /usr/bin/chmod "$@"
""")
        cache = _release(self.target) / '__pycache__'
        cache.chmod(0o500)
        self.addCleanup(cache.chmod, 0o700)
        before = _home_state(cache)

        self.update_around('__pycache__ (no permission to change it); Python may compile at every start')

        self.assertEqual(_home_state(cache), before)

    def test_a_bytecode_folder_of_root_does_not_stop_the_move_to_a_release(self):
        _write_exec(self.sb.fakebin / 'chmod', """#!/usr/bin/bash
[[ ${!#} == */__pycache__ ]] && { echo 'chmod: Operation not permitted' >&2; exit 1; }
exec /usr/bin/chmod "$@"
""")
        _flatten(self.target)
        cache = self.target / '__pycache__'
        cache.chmod(0o500)
        self.addCleanup(cache.chmod, 0o700)
        before = _home_state(cache)

        self.update_around(f'{cache.name} (no permission to change it); Python may compile at every start')

        self.assertTrue((self.target / 'current').is_symlink())
        self.assertEqual(_home_state(cache), before)


class InstallerEngineAndDownloadTests(unittest.TestCase):
    """Shared ~/.local/src/whisper.cpp is never touched; engine builds into a versioned own dir with atomic switch."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)

    def test_shared_whisper_cpp_is_untouched(self):
        shared = self.sb.home / '.local/src/whisper.cpp'
        (shared / '.git').mkdir(parents=True)
        (shared / '.git/FAKE_COMMIT').write_text('0000000000000000000000000000000000000000\n', encoding='utf-8')
        (shared / 'user-notes.txt').write_text('keep my work\n', encoding='utf-8')
        (shared / 'models').mkdir()
        (shared / 'models/custom.bin').write_bytes(b'my-custom-model')

        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual((shared / 'user-notes.txt').read_text(encoding='utf-8'), 'keep my work\n')
        self.assertEqual((shared / 'models/custom.bin').read_bytes(), b'my-custom-model')

        current = self.sb.home / '.local/share/whisptastic/engine/current'
        self.assertTrue(current.is_symlink(), 'engine/current symlink must point to versioned build dir')
        self.assertTrue((current / 'build/bin/parakeet-cli').is_file())
        self.assertTrue((current / 'build/bin/whisper-cli').is_file())
        self.assertTrue((current / '.whisptastic-build.sha256').is_file())
        self.assertTrue((self.sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin').is_file())

    def test_legacy_verified_model_imported_without_network_or_deleting_legacy(self):
        legacy_model = self.sb.home / '.local/src/whisper.cpp/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        legacy_model.parent.mkdir(parents=True, exist_ok=True)
        legacy_model.write_bytes(self.sb.default_model_bytes)

        res = self.sb.run_install(extra_env={'FAKE_CURL_MODE': 'fail'})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        own_model = self.sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        self.assertTrue(own_model.is_file())
        self.assertEqual(own_model.read_bytes(), self.sb.default_model_bytes)
        self.assertTrue(legacy_model.is_file(), 'legacy model must not be deleted')

    def test_failed_build_preserves_previous_working_install(self):
        res1 = self.sb.run_install()
        self.assertEqual(res1.returncode, 0, res1.stdout + res1.stderr)
        engine_root = self.sb.home / '.local/share/whisptastic/engine'
        old_dir = engine_root / 'whisper.cpp-v1.9.4-oldbuild'
        (old_dir / 'build/bin').mkdir(parents=True)
        (old_dir / 'build/bin/parakeet-cli').write_text('old-working-binary', encoding='utf-8')
        # Point current to old_dir and remove v1.9.5 dir so installer tries to build v1.9.5.
        v195 = engine_root / f'whisper.cpp-v1.9.5-{WHISPER_COMMIT[:12]}'
        shutil.rmtree(v195)
        current = engine_root / 'current'
        current.unlink()
        current.symlink_to(old_dir.name)
        voice_before = (self.sb.home / '.local/share/whisptastic/voice.py').read_bytes()
        # Simulate updated source voice.py that should NOT be copied if build fails.
        (self.sb.src / 'voice.py').write_bytes(voice_before + b'\n# new-version\n')

        res2 = self.sb.run_install(extra_env={'FAKE_CMAKE_FAIL': '1'})
        self.assertNotEqual(res2.returncode, 0)
        self.assertEqual(os.readlink(current), old_dir.name, 'current symlink must stay on previous working engine')
        self.assertEqual((self.sb.home / '.local/share/whisptastic/voice.py').read_bytes(), voice_before,
                         'program files must not be overwritten when engine build fails')
        self.assertFalse(list(engine_root.glob('.staging-*')), 'failed staging build dir must be cleaned up')

    def test_corrupted_and_aborted_download_leave_no_partial_and_preserve_install(self):
        unchecked = 'download discarded. Run ./install.sh again; if it happens again, report it on GitHub.'
        for mode, said in (('fail', 'build.log). Check your internet connection, then run ./install.sh again.'),
                           ('corrupt', unchecked), ('truncate', unchecked)):
            with self.subTest(mode=mode):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                res = sb.run_install(extra_env={'FAKE_CURL_MODE': mode})
                self.assertNotEqual(res.returncode, 0, f'curl mode {mode} must fail')
                self.assertIn(said, res.stderr)
                models_dir = sb.home / '.local/share/whisptastic/models'
                self.assertFalse((models_dir / 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin').exists())
                self.assertFalse(list(models_dir.glob('.download.*')) if models_dir.exists() else [])
                self.assertFalse((sb.home / '.local/share/whisptastic/voice.py').exists(),
                                 'program files must not be copied when model download fails')

    def _use_dropping_curl(self, sb, body):
        """A stand-in curl that keeps -C and --max-filesize like the real one; body sets data and code per connection."""
        log = sb.root / 'connections'
        _write_exec(sb.fakebin / 'curl', f'''#!/usr/bin/python3
import pathlib, sys
args = sys.argv[1:]
out = pathlib.Path(args[args.index('-o') + 1])
good = pathlib.Path({str(sb.fakebin / 'default.bin')!r}).read_bytes()
have = out.stat().st_size if '-C' in args and out.exists() else 0
log = pathlib.Path({str(log)!r})
nth = len(log.read_text().splitlines()) + 1 if log.exists() else 1
with log.open('a') as f:
    print(have, args[args.index('--max-filesize') + 1], file=f)
{body}
with out.open('ab' if have else 'wb') as f:
    f.write(data)
sys.exit(code)
''')
        return lambda: [tuple(map(int, line.split())) for line in log.read_text().splitlines()]

    def test_dropped_download_continues_where_it_stopped(self):
        """Source: the maintainer's request to cut what makes users wait; a drop used to throw the partial file away."""
        size = len(self.sb.default_model_bytes)
        part = size // 4 + 1
        connections = self._use_dropping_curl(self.sb, f'''
data = good[have:have + {part}]
code = (18, 56, 92, 0)[nth - 1]''')
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(connections(), [(n * part, size - n * part) for n in range(4)])
        models_dir = self.sb.home / '.local/share/whisptastic/models'
        self.assertEqual((models_dir / 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin').read_bytes(), self.sb.default_model_bytes)
        self.assertFalse(list(models_dir.glob('.download.*')))

    def test_continued_download_that_cannot_finish_fails_and_leaves_nothing(self):
        """Source: the maintainer's request to cut what makes users wait, without endless tries or an unchecked model."""
        # connections during the build, plus those of the model stage; a drop without a new byte is tried twice more
        cases = {
            'no further byte': ("data = good[:5] if nth == 1 else b''; code = 56", 4 + 3),
            'one byte each time': ('data = good[have:have + 1]; code = 18', 5 + 5),
            'another error': ('data = good[have:have + 5]; code = 22', 1 + 1),
            'wrong bytes': ("data = good[:5] if nth == 1 else b'X' * (len(good) - have); code = 18 if nth == 1 else 0", 2 + 1),
            'short but reported complete': ('data = good[have:have + 5]; code = 18 if nth == 1 else 0', 2 + 1),
        }
        for name, (body, tries) in cases.items():
            with self.subTest(name):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                connections = self._use_dropping_curl(sb, body)
                res = sb.run_install()
                self.assertNotEqual(res.returncode, 0, res.stdout)
                self.assertEqual(len(connections()), tries)
                self.assertEqual(list((sb.home / '.local/share/whisptastic/models').iterdir()), [])
                self.assertFalse((sb.home / '.local/share/whisptastic/voice.py').exists())

    def test_network_calls_set_timeouts(self):
        """install.sh bounds curl model downloads and git clone against hangs."""
        curl_args_log = self.sb.root / 'curl-args.json'
        git_args_log = self.sb.root / 'git-args.json'
        real_curl = self.sb.fakebin / 'curl-orig'
        real_git = self.sb.fakebin / 'git-orig'
        (self.sb.fakebin / 'curl').rename(real_curl)
        (self.sb.fakebin / 'git').rename(real_git)
        for name, orig, log in (('curl', real_curl, curl_args_log), ('git', real_git, git_args_log)):
            _write_exec(self.sb.fakebin / name, f'''#!/usr/bin/python3
import json, os, pathlib, sys
log = pathlib.Path({str(log)!r})
calls = json.loads(log.read_text(encoding='utf-8')) if log.exists() else []
calls.append(sys.argv[1:])
log.write_text(json.dumps(calls), encoding='utf-8')
os.execv({str(orig)!r}, [{str(orig)!r}, *sys.argv[1:]])
''')
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        curl_calls = json.loads(curl_args_log.read_text(encoding='utf-8'))
        self.assertTrue(curl_calls)
        for argv in curl_calls:
            for flag, value in (('--connect-timeout', '15'), ('--speed-limit', '1024'), ('--speed-time', '30')):
                self.assertIn(flag, argv)
                self.assertEqual(argv[argv.index(flag) + 1], value)
        git_calls = json.loads(git_args_log.read_text(encoding='utf-8'))
        clone_calls = [argv for argv in git_calls if argv[:1] == ['clone']]
        self.assertEqual(len(clone_calls), 1)
        clone_argv = clone_calls[0]
        self.assertIn('http.lowSpeedLimit=1000', clone_argv)
        self.assertIn('http.lowSpeedTime=30', clone_argv)

    def test_stalled_download_resumes_after_timeout_and_stops_without_progress(self):
        """curl exit 28 resumes after progress and stops immediately at 0 bytes."""
        size = len(self.sb.default_model_bytes)
        half = size // 2
        connections = self._use_dropping_curl(self.sb, f'''
data = good[:{half}] if nth == 1 else good[have:]
code = 28 if nth == 1 else 0''')
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(connections(), [(0, size), (half, size - half)])
        models_dir = self.sb.home / '.local/share/whisptastic/models'
        self.assertEqual((models_dir / 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin').read_bytes(), self.sb.default_model_bytes)

        sb = InstallerSandbox()
        self.addCleanup(sb.cleanup)
        stalled = self._use_dropping_curl(sb, "data = b''; code = 28")
        res2 = sb.run_install()
        self.assertNotEqual(res2.returncode, 0, res2.stdout)
        self.assertEqual(len(stalled()), 2)  # once during build prefetch, once in the model stage; no 5-try spin
        self.assertEqual(list((sb.home / '.local/share/whisptastic/models').iterdir()), [])

    def test_tampered_own_engine_dir_aborts_without_deleting(self):
        res1 = self.sb.run_install()
        self.assertEqual(res1.returncode, 0, res1.stdout + res1.stderr)
        v195 = self.sb.home / f'.local/share/whisptastic/engine/whisper.cpp-v1.9.5-{WHISPER_COMMIT[:12]}'
        (v195 / 'build/bin/parakeet-cli').write_text('tampered!', encoding='utf-8')

        res2 = self.sb.run_install()
        self.assertNotEqual(res2.returncode, 0)
        self.assertTrue(v195.is_dir(), 'tampered engine dir must not be deleted')

    def _install_real_git_engine(self, sb, *, drop_vulkan=False):
        """Install CPU and GPU engine into sb, in a real git checkout whose status the real git reads."""
        sb.use_stand_in_gpu_packages()
        first = sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        engine_dir = sb.home / f'.local/share/whisptastic/engine/whisper.cpp-v1.9.5-{WHISPER_COMMIT[:12]}'

        shutil.rmtree(engine_dir / '.git')
        (engine_dir / 'CMakeLists.txt').write_text('cmake_minimum_required(VERSION 3.14)\n', encoding='utf-8')
        (engine_dir / 'src').mkdir()
        (engine_dir / 'src/whisper.cpp').write_text('// stub\n', encoding='utf-8')
        git = ['/usr/bin/git', '-C', str(engine_dir), '-c', 'user.name=test', '-c', 'user.email=test@example.invalid']
        git_env = {'HOME': str(sb.home), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
        for args in (['init', '-q'], ['add', 'CMakeLists.txt', 'src'], ['commit', '-qm', 'init']):
            subprocess.run([*git, *args], env=git_env, check=True)

        # Only status, which has to read the exclude patterns for real; a clone must never reach the network.
        (sb.fakebin / 'git').rename(sb.root / 'git')
        _write_exec(sb.fakebin / 'git', f'''#!/usr/bin/bash
[[ ${{1:-}} == -C && ${{3:-}} == status ]] && exec /usr/bin/git "$@"
exec {sb.root}/git "$@"
''')

        if drop_vulkan:
            shutil.rmtree(engine_dir / 'build-vulkan')
            stamp = engine_dir / '.whisptastic-build.sha256'
            kept = [line for line in stamp.read_text(encoding='utf-8').splitlines() if 'build-vulkan/' not in line]
            stamp.write_text('\n'.join(kept) + '\n', encoding='utf-8')

        return engine_dir

    def test_killed_gpu_build_recovers_on_rerun(self):
        engine_dir = self._install_real_git_engine(self.sb, drop_vulkan=True)
        stamp = engine_dir / '.whisptastic-build.sha256'
        gpu_lib = engine_dir / 'build-vulkan/bin/libggml-vulkan.so.0'

        (self.sb.fakebin / 'cmake').rename(self.sb.root / 'cmake')
        marker = self.sb.root / 'vulkan-cmake-started'
        _write_exec(self.sb.fakebin / 'cmake', f'''#!/usr/bin/bash
set -eu
[[ $3 == -B ]]
printf 'partial-cache\\n' > "$4/CMakeCache.txt"
: > {marker}
exec /usr/bin/sleep 30
''')
        env = {
            'HOME': str(self.sb.home),
            'PATH': f'{self.sb.fakebin}:{self.sb.home}/.local/bin:/usr/bin:/bin',
            'LANG': 'C.UTF-8',
            'XDG_RUNTIME_DIR': str(self.sb.runtime),
            'WAYLAND_DISPLAY': 'wayland-test',
        }
        proc = subprocess.Popen(
            ['/usr/bin/bash', str(self.sb.src / 'install.sh')],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 15
            while not marker.exists() and time.monotonic() < deadline:
                self.assertIsNone(proc.poll(), 'installer exited before starting Vulkan cmake')
                time.sleep(0.05)
            self.assertTrue(marker.exists(), 'Vulkan cmake did not start within 15s')
        finally:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)

        leftovers = list(engine_dir.glob('.build-vulkan.tmp.*'))
        self.assertEqual(len(leftovers), 1, f'expected one leftover temp build dir after SIGKILL, got {leftovers}')
        self.assertTrue((leftovers[0] / 'CMakeCache.txt').is_file())

        (self.sb.root / 'cmake').rename(self.sb.fakebin / 'cmake')
        # A power cut cannot be tested, but the order that survives one can: engine on disk, then the stamp.
        flushed = self.sb.root / 'engine-flushed-before-stamp'
        _write_exec(self.sb.fakebin / 'sync', f'''#!/usr/bin/bash
[[ $1 == -f && -f {gpu_lib} ]] && ! grep -q build-vulkan/ {stamp} && : > {flushed}
exec /usr/bin/sync "$@"
''')

        chk = self.sb.run_install('--check')
        self.assertEqual(chk.returncode, 1, chk.stdout + chk.stderr)
        self.assertNotIn('CONFLICT', chk.stdout + chk.stderr)
        self.assertIn('GPU build (Vulkan) missing', chk.stdout)
        self.assertTrue(leftovers[0].is_dir(), '--check must not delete leftover temp dir')

        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn('CONFLICT', res.stdout + res.stderr)
        self.assertEqual(list(engine_dir.glob('.build-vulkan.tmp.*')), [])
        self.assertEqual(list(engine_dir.glob('.whisptastic-build.tmp.*')), [])
        self.assertTrue(gpu_lib.is_file())
        self.assertIn('build-vulkan/bin/libggml-vulkan.so.0', stamp.read_text(encoding='utf-8'))
        self.assertTrue(flushed.exists(), 'the engine files must be on disk before the stamp lists them')

        chk_after = self.sb.run_install('--check')
        self.assertEqual(chk_after.returncode, 0, chk_after.stdout + chk_after.stderr)

    def test_stale_engine_temp_leftovers_cleaned_on_rerun(self):
        # Covers old PID-named build leftovers, crashed write_engine_stamp temp files,
        # and cleanup even when no new GPU build needs to run.
        for drop_vulkan in (True, False):
            with self.subTest(drop_vulkan=drop_vulkan):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                engine_dir = self._install_real_git_engine(sb, drop_vulkan=drop_vulkan)

                stale_vdir = engine_dir / '.build-vulkan.tmp.42424'
                (stale_vdir / 'bin').mkdir(parents=True)
                (stale_vdir / 'bin/partial.o').write_bytes(b'partial')
                stale_stamp = engine_dir / '.whisptastic-build.tmp.Ab12Cd'
                stale_stamp.write_text('# partial stamp\n', encoding='utf-8')

                chk = sb.run_install('--check')
                self.assertNotIn('CONFLICT', chk.stdout + chk.stderr)
                self.assertTrue(stale_vdir.is_dir(), '--check must not modify engine dir')
                self.assertTrue(stale_stamp.is_file(), '--check must not modify engine dir')

                res = sb.run_install()
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertFalse(stale_vdir.exists(), 'stale .build-vulkan.tmp.* dir must be removed on rerun')
                self.assertFalse(stale_stamp.exists(), 'stale .whisptastic-build.tmp.* file must be removed on rerun')
                self.assertTrue((engine_dir / 'build-vulkan/bin/libggml-vulkan.so.0').is_file())

    def test_engine_dir_tampering_and_nested_temp_names_still_conflict(self):
        # One nested name per case: together, one would hide that the other is wrongly ignored.
        for case, planted in (
            ('modified tracked file next to a leftover', '.build-vulkan.tmp.12345'),
            ('nested build name', 'src/.build-vulkan.tmp.12345'),
            ('nested stamp name', 'src/.whisptastic-build.tmp.AbCdEf'),
        ):
            with self.subTest(case=case):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                engine_dir = self._install_real_git_engine(sb)
                if case.startswith('modified'):
                    (engine_dir / 'CMakeLists.txt').write_text('tampered\n', encoding='utf-8')
                kept = engine_dir / planted
                kept.write_text('keep\n', encoding='utf-8')

                res = sb.run_install()
                self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn('CONFLICT', res.stdout + res.stderr)
                self.assertTrue(kept.exists(), f'conflicting engine dir must stay untouched: {kept}')

    def test_models_are_on_disk_before_they_get_their_name(self):
        # A name without its data after a power cut reads as a damaged model, which stops every later run.
        models = self.sb.home / '.local/share/whisptastic/models'
        default, optional = 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin', 'ggml-small.bin'
        log = self.sb.root / 'synced'
        _write_exec(self.sb.fakebin / 'sync', f'''#!/usr/bin/bash
file=${{@: -1}}
[[ $file != /proc/self/fd/* ]] || file=$(readlink "$file")
[[ $file == *.bin && ! -e {models}/${{file##*/}} ]] && printf '%s\\n' "${{file##*/}}" >> {log}
exec /usr/bin/sync "$@"
''')
        legacy = self.sb.home / '.local/src/whisper.cpp/models'

        def install(name, *args):
            log.write_text('', encoding='utf-8')
            res = self.sb.run_install(*args)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertTrue((models / name).is_file())
            self.assertEqual(log.read_text(encoding='utf-8').split(), [name])
            return res.stdout

        with self.subTest('download during the engine build'):
            install(default)
        with self.subTest('download in the model stage'):
            install(optional, '--model', 'whisper-small')
        with self.subTest('copy from an older whisper.cpp'):
            (models / default).unlink()
            legacy.mkdir(parents=True)
            (legacy / default).write_bytes(self.sb.default_model_bytes)
            self.assertIn('copied and verified', install(default))

    def test_backend_prefers_own_engine_and_models_with_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = Path(tmp)
            own_w, own_m = backend.resolve_engine_paths(h)
            self.assertEqual(own_w, h / '.local/src/whisper.cpp')
            self.assertEqual(own_m, h / '.local/src/whisper.cpp/models')

            (h / '.local/share/whisptastic/engine/current/build/bin').mkdir(parents=True)
            (h / '.local/share/whisptastic/engine/current/build/bin/parakeet-cli').write_text('x', encoding='utf-8')
            (h / '.local/share/whisptastic/models').mkdir(parents=True)
            own_w2, own_m2 = backend.resolve_engine_paths(h)
            self.assertEqual(own_w2, h / '.local/share/whisptastic/engine/current')
            self.assertEqual(own_m2, h / '.local/share/whisptastic/models')


class InstallerGraphicsCardTests(unittest.TestCase):
    """The GPU engine is built only for a card Whisptastic uses (request of the maintainer: cut what makes users wait).
    The packages for the GPU build are always there, as stand-ins."""

    NO_CARD = 'No AMD graphics card found, no GPU build needed'

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)
        self.sb.use_stand_in_gpu_packages()
        self.calls = self.sb.root / 'cmake.log'
        self.calls.touch()
        (self.sb.fakebin / 'cmake').rename(self.sb.root / 'cmake')
        _write_exec(self.sb.fakebin / 'cmake',
                    f'#!/usr/bin/bash\necho "$*" >> {self.calls}\nexec {self.sb.root}/cmake "$@"\n')

    def _run(self, *args, code=0):
        """Output and which engines were built: configure and build are one cmake call each."""
        self.calls.write_text('', encoding='utf-8')
        res = self.sb.run_install(*args)
        self.assertEqual(res.returncode, code, res.stdout + res.stderr)
        calls = self.calls.read_text(encoding='utf-8').splitlines()
        gpu = sum('build-vulkan' in call for call in calls)
        return res.stdout, {'CPU': len(calls) - gpu, 'GPU': gpu}

    def test_without_an_amd_card_only_the_cpu_engine_is_built(self):
        for cards in (['0x8086'], []):
            with self.subTest(cards=cards):
                shutil.rmtree(self.sb.home)
                self.sb.home.mkdir(mode=0o700)
                self.sb.plug_cards(*cards)
                out, built = self._run()
                self.assertEqual(built, {'CPU': 2, 'GPU': 0})
                self.assertNotIn('AMD', out)
                self.assertNotIn('GPU build (Vulkan)', out)
                self.assertIn(self.NO_CARD, self._run('--check')[0])

    def test_an_amd_card_next_to_another_card_gets_both_engines(self):
        self.sb.plug_cards('0x10de', '0x1002')
        self.assertEqual(self._run()[1], {'CPU': 2, 'GPU': 2})
        self.assertNotIn(self.NO_CARD, self._run('--check')[0])

    def test_an_amd_card_added_later_builds_only_the_gpu_engine(self):
        self.sb.plug_cards('0x8086')
        self._run()
        self.sb.plug_cards('0x8086', '0x1002')
        self.assertIn('GPU build (Vulkan) missing', self._run('--check', code=1)[0])
        self.assertEqual(self._run()[1], {'CPU': 0, 'GPU': 2})

        # without the card again the finished GPU engine stays
        self.sb.plug_cards('0x8086')
        self.assertEqual(self._run()[1], {'CPU': 0, 'GPU': 0})
        self.assertIn('GPU build (Vulkan) active', self._run('--check')[0])


class InstallerStatusAndUxTests(unittest.TestCase):
    """Self-test failures exit non-zero, optional hints stay info, prereqs & --check UX are clear."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)

    def test_self_test_reports_the_source_folders_tests_and_installs_nothing(self):
        """--self-test runs a source folder's unit tests and installs nothing."""
        for passes, code, verdict in ((True, 0, 'OK'), (False, 1, 'FAILED')):
            with self.subTest(passes=passes):
                sb = InstallerSandbox(test_passes=passes)
                self.addCleanup(sb.cleanup)
                res = sb.run_install('--self-test')
                self.assertEqual(res.returncode, code, res.stdout + res.stderr)
                self.assertIn(verdict, res.stderr)
                self.assertEqual(list(sb.home.rglob('*')), [])

    def test_optional_hints_do_not_fail_or_count_as_todos(self):
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn('TODO', res.stdout)
        self.assertIn('info', res.stdout)

    def test_prerequisites_path_and_pi_omp_hints_shown(self):
        """The clean-interface plan: the header says what takes time, and an agent is named only when it was found
        and still needs a step."""
        # --check keeps the full list, with the real models.json size of the default model.
        real_check = subprocess.run(
            ['/usr/bin/bash', str(REPO / 'install.sh'), '--check'],
            env={'HOME': str(self.sb.home), 'PATH': f'{self.sb.fakebin}:/usr/bin:/bin', 'LANG': 'C.UTF-8'},
            capture_output=True, text=True, timeout=30,
        )
        self.assertIn('416 MB', real_check.stdout[:real_check.stdout.find('== 1/8')])

        for name in ('pi', 'omp'):
            _write_exec(self.sb.fakebin / name, '#!/usr/bin/bash\nexit 0\n')
        res = self.sb.run_install(extra_env={'PATH': f'{self.sb.fakebin}:{self.sb.programs_without_agents()}'})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        out = res.stdout
        header = out[:out.find('  ok    1/8 System')]
        self.assertIn('installer · first install\n', header)
        self.assertIn('Builds the speech engine and downloads ', header)
        self.assertIn('Takes several minutes.\nProgram folder: ~/.local/share/whisptastic\n', header)
        # Home-relative launcher path shown when ~/.local/bin not on PATH (without leaking $HOME)
        self.assertIn('Start with: ~/.local/bin/whisptastic, or ~/.local/bin/pi-voice\n', out)
        self.assertIn('  info  Pi, OMP: start once, then run ./install.sh again\n', out)

    def test_preview_names_the_install_command_for_missing_extensions(self):
        sb = InstallerSandbox(test_passes=True)
        self.addCleanup(sb.cleanup)
        fresh = sb.run_install('--check', '--shell-integration')
        self.assertIn('after starting Pi for the first time, run ./install.sh --shell-integration '
                      'to install its extension', fresh.stdout)
        self.assertIn('after starting OMP for the first time, run ./install.sh --shell-integration '
                      'to install its extension', fresh.stdout)
        self.assertEqual(sb.run_install().returncode, 0)
        installed = sb.home / '.local/share/whisptastic/install.sh'
        pi = sb.home / '.pi/agent'
        omp = sb.home / '.omp/agent'
        for present, phrase in ((None, 'after starting them'),
                                (pi, 'after starting OMP'),
                                (omp, 'after starting Pi')):
            with self.subTest(present=present):
                if present:
                    present.mkdir(parents=True)
                result = sb.run_install('--check', '--shell-integration', script=installed)
                self.assertIn(f'{phrase}, run ~/.local/share/whisptastic/install.sh --shell-integration '
                              'to install', result.stdout)
                if present:
                    shutil.rmtree(present.parent)
        pi.mkdir(parents=True)
        omp.mkdir(parents=True)
        result = sb.run_install('--shell-integration', script=installed)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((pi / 'extensions/whisptastic.ts').is_file())
        self.assertTrue((omp / 'extensions/whisptastic.ts').is_file())

    def test_spaces_in_home_path_install_and_desktop_quoting(self):
        spaced_home = self.sb.root / 'home with spaces'
        spaced_home.mkdir(mode=0o700)
        self.sb.home = spaced_home

        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        desk = (spaced_home / '.local/share/applications/whisptastic.desktop').read_text(encoding='utf-8')
        self.assertIn(f'Exec="{spaced_home}/.local/bin/whisptastic"', desk)
        # Repeat run must recognize its own quoted desktop entry and stay idempotent.
        res2 = self.sb.run_install()
        self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)

    def test_missing_system_packages_fails_with_install_hint(self):
        """A package-failure retry must retain preview mode."""
        # setpriv is looked up in the system folder, which the sandbox fills from fakebin.
        (self.sb.fakebin / 'setpriv').unlink()
        # cmake is looked up on PATH, so this one hides the system's.
        minbin = self.sb.root / 'minbin'
        minbin.mkdir()
        for tool in ('bash', 'cat', 'chmod', 'cmp', 'cp', 'cut', 'dirname', 'grep', 'install',
                     'ln', 'mkdir', 'mktemp', 'mv', 'readlink', 'realpath', 'rm', 'rmdir', 'sed',
                     'sha256sum', 'sort', 'stat', 'tail', 'tr', 'wc'):
            real = shutil.which(tool)
            if real:
                (minbin / tool).symlink_to(real)
        res = subprocess.run(
            ['/usr/bin/bash', str(self.sb.src / 'install.sh'), '--check'],
            env={'HOME': str(self.sb.home), 'PATH': str(minbin), 'LANG': 'C.UTF-8'},
            capture_output=True, text=True, timeout=30,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('Missing:', res.stderr)
        self.assertIn('cmake', res.stderr)
        self.assertIn('Then run ./install.sh --check again.', res.stderr)
        self.assertIn('setpriv', res.stderr)  # without it the window finds no microphone

    def test_interrupted_install_leftovers_cleaned_on_rerun(self):
        # Only a catalog download belongs to setup. A neighboring file with an unrelated name must survive.
        stale_dl = self.sb.home / '.local/share/whisptastic/models/.download.crashed'
        stale_dl.mkdir(parents=True)
        (stale_dl / 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin').write_bytes(self.sb.default_model_bytes[:20])
        note = stale_dl.parent / '.download.other' / 'notes.txt'
        note.parent.mkdir()
        note.write_text('keep this')
        stale_stage = self.sb.home / '.local/share/whisptastic/engine/.staging-v1.9.5.crashed'
        stale_stage.mkdir(parents=True)

        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(stale_dl.exists(), 'stale .download.* dir must be cleaned up on rerun')
        self.assertFalse(stale_stage.exists(), 'stale .staging-* dir must be cleaned up on rerun')
        self.assertEqual(note.read_text(), 'keep this')

    def test_non_dir_target_aborts_cleanly(self):
        target = self.sb.home / '.local/share/whisptastic'
        target.parent.mkdir(parents=True)
        target.write_text('blocking-file', encoding='utf-8')

        res = self.sb.run_install()
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(target.read_text(encoding='utf-8'), 'blocking-file')
        self.assertFalse((self.sb.home / '.local/bin/whisptastic').exists())

    @unittest.skipIf(os.geteuid() == 0, 'root bypasses 0500 directory permissions (CAP_DAC_OVERRIDE)')
    def test_readonly_target_dir_fails_cleanly(self):
        local_share = self.sb.home / '.local/share'
        local_share.mkdir(parents=True)
        local_share.chmod(0o500)
        self.addCleanup(lambda: local_share.chmod(0o700))

        res = self.sb.run_install()
        self.assertNotEqual(res.returncode, 0)
        self.assertFalse((self.sb.home / '.local/bin/whisptastic').exists())

    def test_check_distinguishes_fresh_install_from_broken_install(self):
        fresh = self.sb.run_install('--check')
        self.assertEqual(fresh.returncode, 1)
        self.assertRegex(fresh.stdout.lower(), r'fresh|not installed yet')
        self.assertLess(fresh.stdout.count('  TODO  '), 5,
                        'fresh --check must not spam dozens of TODO items for every uninstalled file')

        # Now install, then break one file -> --check must report broken/incomplete install with exact TODO.
        ok_res = self.sb.run_install()
        self.assertEqual(ok_res.returncode, 0, ok_res.stdout + ok_res.stderr)
        (self.sb.home / '.local/bin/whisptastic-agent').unlink()
        broken = self.sb.run_install('--check')
        self.assertEqual(broken.returncode, 1)
        self.assertIn('whisptastic-agent', broken.stdout)
        self.assertNotRegex(broken.stdout.lower(), r'not installed yet')

class InstallerRepeatRunTests(unittest.TestCase):
    """Audit findings 11 and 12."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)

    def test_a_second_installer_stops_while_one_runs(self):
        import fcntl
        import hashlib
        (self.sb.fakebin / 'flock').unlink()  # the real one: this test is about the lock
        tag = hashlib.sha256(os.fsencode(os.path.realpath(self.sb.home))).hexdigest()[:16]
        lock_file = self.sb.runtime / f'whisptastic-install-{tag}.lock'
        fd = os.open(lock_file, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        before = _home_state(self.sb.home)
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn('Another Whisptastic install is running.', res.stderr)
        self.assertEqual(_home_state(self.sb.home), before)
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.assertEqual(self.sb.run_install().returncode, 0)

    def test_installers_with_and_without_a_runtime_variable_exclude_each_other(self):
        """The fault: without XDG_RUNTIME_DIR (cron, su) a run locked another file than one that had it."""
        import fcntl
        (self.sb.fakebin / 'flock').unlink()
        main = self.sb.src / 'installer/main.py'
        source = main.read_text(encoding='utf-8')
        main.write_text(source.replace("'/run/user'", repr(str(self.sb.root / 'run-user'))), encoding='utf-8')
        runtime = self.sb.root / 'run-user' / str(os.getuid())
        runtime.parent.mkdir()
        runtime.mkdir(mode=0o700)
        res = self.sb.run_install(extra_env={'XDG_RUNTIME_DIR': str(runtime)})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        lock_file, = runtime.glob('whisptastic-install-*.lock')
        fd = os.open(lock_file, os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        res = self.sb.run_install(extra_env={'XDG_RUNTIME_DIR': ''})
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn('Another Whisptastic install is running.', res.stderr)

    def test_locking_home_folder_does_not_block_installer(self):
        """WHIS-747 #6: another user holding flock on a readable home folder cannot block installs or updates."""
        import fcntl
        import hashlib
        import stat
        (self.sb.fakebin / 'flock').unlink()
        fd = os.open(self.sb.home, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        tag = hashlib.sha256(os.fsencode(os.path.realpath(self.sb.home))).hexdigest()[:16]
        lock_file = self.sb.runtime / f'whisptastic-install-{tag}.lock'
        self.assertTrue(lock_file.is_file())
        self.assertEqual(stat.S_IMODE(lock_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.sb.runtime.stat().st_mode) & 0o077, 0)

    def test_an_update_works_after_the_home_folder_was_renamed(self):
        (self.sb.src / 'VERSION').write_text('1.99.0\n', encoding='utf-8')
        renamed = self.sb.root / 'renamed'
        self.sb.home.rename(renamed)
        for home in (str(renamed), f'{renamed}/'):
            self.sb.home = renamed
            res = self.sb.run_install(extra_env={'HOME': home})
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertNotIn('CONFLICT', res.stdout + res.stderr)
        self.assertEqual((renamed / '.local/share/whisptastic/VERSION').read_text(), '1.99.0\n')


class InstallerClaudeVoiceRenameTests(unittest.TestCase):
    """claude-voice became whisptastic-agent and claude-editor agent-editor: own old files are replaced,
    foreign or changed ones stay."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)
        self.old = self.sb.home / '.local/bin/claude-voice'
        self.old.parent.mkdir(parents=True, exist_ok=True)

    def test_own_old_launcher_is_removed_and_the_new_one_installed(self):
        self.old.write_text(OLD_CLAUDE_VOICE, encoding='utf-8')
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(self.old.exists(), 'a stale claude-voice must not stay on PATH')
        new = self.sb.home / '.local/bin/whisptastic-agent'
        self.assertEqual(new.read_bytes(), (self.sb.src / 'bin/whisptastic-agent').read_bytes())
        again = self.sb.run_install()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertFalse(self.old.exists())

    def test_foreign_claude_voice_is_kept_and_reported(self):
        self.old.write_text('#!/bin/sh\n# my own wrapper\n', encoding='utf-8')
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.old.read_text(encoding='utf-8'), '#!/bin/sh\n# my own wrapper\n')
        self.assertIn('whisptastic-agent claude', res.stdout)
        self.assertTrue((self.sb.home / '.local/bin/whisptastic-agent').is_file())

    def _old_editor(self, data):
        editor = self.sb.home / '.local/share/whisptastic/claude-editor'
        editor.parent.mkdir(parents=True, exist_ok=True)
        editor.write_bytes(data)
        editor.chmod(0o700)
        return editor

    def test_own_old_editor_becomes_a_forwarder(self):
        """Rename: Claude sessions started before it keep Ctrl+G through a forwarder in the old editor's place."""
        editor = self._old_editor(OLD_CLAUDE_EDITOR.read_bytes())
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        forwarder = f'#!/bin/sh\nexec "{editor.parent}/agent-editor" "$@"\n'
        self.assertEqual(editor.read_text(encoding='utf-8'), forwarder)
        # A run stopped before it saved the manifest leaves the forwarder without its entry.
        manifest = editor.parent / '.install-manifest.sha256'
        lines = manifest.read_text(encoding='utf-8').splitlines(keepends=True)
        rest = [line for line in lines if not line.endswith(f'  {editor}\n')]
        self.assertEqual(len(rest), len(lines) - 1)
        manifest.write_text(''.join(rest), encoding='utf-8')
        again = self.sb.run_install()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(editor.read_text(encoding='utf-8'), forwarder)
        self.assertNotIn('kept ~/.local/share/whisptastic/claude-editor', again.stdout)

    def test_changed_old_editor_is_kept_with_a_note(self):
        changed = OLD_CLAUDE_EDITOR.read_bytes() + b'\n# my own change\n'
        editor = self._old_editor(changed)
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(editor.read_bytes(), changed)
        self.assertIn('kept ~/.local/share/whisptastic/claude-editor', res.stdout)

    def test_changed_forwarder_is_kept_with_a_note(self):
        editor = self._old_editor(OLD_CLAUDE_EDITOR.read_bytes())
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        changed = editor.read_bytes().replace(b'\nexec ', b'\nexport LANG=de_DE.UTF-8\nexec ')
        self.assertNotEqual(changed, editor.read_bytes())
        editor.write_bytes(changed)
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(editor.read_bytes(), changed)
        self.assertIn('kept ~/.local/share/whisptastic/claude-editor', res.stdout)


class InstallerOutputStructureTests(unittest.TestCase):
    """Staged overview, grouped results, build log/progress, Ctrl+C safety, and plain output."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)

    @staticmethod
    def _kill_session(sid):
        for entry in os.listdir('/proc'):
            if not entry.isdigit():
                continue
            p = int(entry)
            try:
                stat_text = Path(f'/proc/{p}/stat').read_text(encoding='utf-8')
            except OSError:
                continue
            rparen = stat_text.rfind(')')
            fields = stat_text[rparen + 2:].split()
            # fields[3] is the session id (sid) in /proc/<pid>/stat.
            if len(fields) >= 4 and int(fields[3]) == sid:
                try:
                    os.kill(p, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        try:
            os.killpg(sid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def _exec_in_pty(self, cmd, extra_env=None, *, ctrlc_marker=None):
        env = {
            'HOME': str(self.sb.home),
            'PATH': f'{self.sb.fakebin}:{self.sb.home}/.local/bin:/usr/bin:/bin',
            'LANG': 'C.UTF-8',
            'TERM': 'xterm-256color',
            'XDG_RUNTIME_DIR': str(self.sb.runtime),
            'WAYLAND_DISPLAY': 'wayland-test',
        }
        if extra_env:
            env.update(extra_env)
        pid, fd = pty.fork()
        if pid == 0:
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            os.execve(cmd[0], cmd, env)

        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', 40, 100, 0, 0))
        out = bytearray()

        def drain(wait_for_first=True):
            while True:
                r, _, _ = select.select([fd], [], [], 0.05)
                if not r:
                    break
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out.extend(chunk)
                if not wait_for_first:
                    break

        deadline = time.monotonic() + 20
        marker_seen_at = None
        sent = False
        done = 0
        status = 0
        timed_out = False
        try:
            while time.monotonic() < deadline:
                if ctrlc_marker is not None and not sent:
                    if marker_seen_at is None and ctrlc_marker.exists():
                        marker_seen_at = time.monotonic()
                    elif marker_seen_at is not None and (time.monotonic() - marker_seen_at) >= 0.35:
                        os.write(fd, b'\x03')
                        sent = True
                drain(wait_for_first=False)
                done, st = os.waitpid(pid, os.WNOHANG)
                if done:
                    status = st
                    drain()
                    break
            if not done:
                done, status = os.waitpid(pid, os.WNOHANG)
            if not done:
                timed_out = True
                self._kill_session(pid)
                _, status = os.waitpid(pid, 0)
                drain()
        finally:
            os.close(fd)
        text = out.decode('utf-8', errors='replace')
        if timed_out:
            self.fail(f'PTY command timed out after 20s:\n{text}')
        return text, status

    def _run_in_pty(self, args, extra_env=None):
        return self._exec_in_pty(['/usr/bin/bash', str(self.sb.src / 'install.sh'), *args], extra_env=extra_env)

    def _run_in_pty_session(self, args, *, ctrlc_marker=None):
        """Run install.sh under a SIGINT-ignoring session-leader wrapper so leaked children are not masked by SIGHUP."""
        tag = time.monotonic_ns()
        result_file = self.sb.root / f'pty-session-{tag}.json'
        wrapper = self.sb.root / f'pty-leader-{tag}.py'
        wrapper.write_text('''import json, os, pathlib, signal, subprocess, sys, time

result_path = pathlib.Path(sys.argv[1])
cmd = sys.argv[2:]
signal.signal(signal.SIGINT, signal.SIG_IGN)
signal.signal(signal.SIGTTOU, signal.SIG_IGN)
signal.signal(signal.SIGTTIN, signal.SIG_IGN)

def _child_setup():
    os.setpgid(0, 0)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGTTOU, signal.SIG_DFL)
    signal.signal(signal.SIGTTIN, signal.SIG_DFL)

proc = subprocess.Popen(cmd, preexec_fn=_child_setup)
pgid = proc.pid
try:
    os.setpgid(pgid, pgid)
except OSError:
    pass
os.tcsetpgrp(0, pgid)
_, inst_status = os.waitpid(proc.pid, 0)
os.tcsetpgrp(0, os.getpgrp())

def _group_survivors():
    found = []
    for entry in os.listdir('/proc'):
        if not entry.isdigit():
            continue
        p = int(entry)
        try:
            stat_text = pathlib.Path(f'/proc/{p}/stat').read_text(encoding='utf-8')
        except OSError:
            continue
        rparen = stat_text.rfind(')')
        if rparen < 0:
            continue
        comm = stat_text[stat_text.find('(') + 1:rparen]
        fields = stat_text[rparen + 2:].split()
        if len(fields) >= 3 and fields[0] != 'Z' and int(fields[2]) == pgid:
            found.append([p, comm])
    return found

deadline = time.monotonic() + 0.6
survivors = _group_survivors()
while survivors and time.monotonic() < deadline:
    time.sleep(0.05)
    survivors = _group_survivors()

payload = {
    'signaled': os.WIFSIGNALED(inst_status),
    'termsig': os.WTERMSIG(inst_status) if os.WIFSIGNALED(inst_status) else None,
    'exitcode': os.WEXITSTATUS(inst_status) if os.WIFEXITED(inst_status) else None,
    'survivors': survivors,
}
result_path.write_text(json.dumps(payload), encoding='utf-8')
if survivors:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass
''', encoding='utf-8')
        text, _ = self._exec_in_pty(
            ['/usr/bin/python3', '-B', str(wrapper), str(result_file),
             '/usr/bin/bash', str(self.sb.src / 'install.sh'), *args],
            ctrlc_marker=ctrlc_marker,
        )
        self.assertTrue(result_file.is_file(), f'session-leader wrapper produced no result:\n{text}')
        return text, json.loads(result_file.read_text(encoding='utf-8'))

    def _stalling_curl(self, marker_name, payload):
        marker = self.sb.root / marker_name
        _write_exec(self.sb.fakebin / 'curl', f'''#!/usr/bin/python3
import pathlib, subprocess, sys
out = sys.argv[sys.argv.index('-o') + 1]
with open(out, 'wb') as f:
    f.write({payload!r})
    f.flush()
pathlib.Path({str(marker)!r}).touch()
sys.exit(subprocess.Popen(['/usr/bin/sleep', '30']).wait())
''')
        return marker

    def test_piped_and_no_color_output_contains_no_escape_bytes(self):
        """Plain output has no escapes; coloured output uses basic colours and the approved reversed key highlight."""
        res_pipe = self.sb.run_install()
        self.assertEqual(res_pipe.returncode, 0, res_pipe.stdout + res_pipe.stderr)
        self.assertNotIn('\x1b', res_pipe.stdout + res_pipe.stderr)

        chk_pipe = self.sb.run_install('--check')
        self.assertEqual(chk_pipe.returncode, 0, chk_pipe.stdout + chk_pipe.stderr)
        self.assertNotIn('\x1b', chk_pipe.stdout + chk_pipe.stderr)
        self.assertNotIn(str(self.sb.home), chk_pipe.stdout + chk_pipe.stderr)

        # Piped summary with a failure must also emit zero ESC bytes on stdout and stderr.
        sb_fail = InstallerSandbox()
        self.addCleanup(sb_fail.cleanup)
        foreign = sb_fail.home / '.local/bin/whisptastic'
        foreign.parent.mkdir(parents=True)
        foreign.write_text('#!/bin/sh\n', encoding='utf-8')
        res_fail = sb_fail.run_install('--check')
        self.assertEqual(res_fail.returncode, 1)
        self.assertNotIn('\x1b', res_fail.stdout + res_fail.stderr)

        for label, extra in (('NO_COLOR=1', {'NO_COLOR': '1'}), ('TERM=dumb', {'TERM': 'dumb'})):
            with self.subTest(mode=label):
                out, st = self._run_in_pty(['--check'], extra_env=extra)
                self.assertEqual(os.waitstatus_to_exitcode(st), 0, out)
                self.assertNotIn('\x1b', out, f'{label} must emit no ESC bytes')

        # Also verify NO_COLOR=1 in a PTY during install suppresses CSI K live-progress redraws.
        sb_nc = InstallerSandbox()
        self.addCleanup(sb_nc.cleanup)
        prev_sb = self.sb
        self.sb = sb_nc
        try:
            inst_nc_out, inst_nc_st = self._run_in_pty([], extra_env={'NO_COLOR': '1'})
        finally:
            self.sb = prev_sb
        self.assertEqual(os.waitstatus_to_exitcode(inst_nc_st), 0, inst_nc_out)
        self.assertNotIn('\x1b', inst_nc_out, 'NO_COLOR=1 in PTY install must emit no ESC bytes')
        self.assertIn('CPU build started', inst_nc_out)

        tty_out, st = self._run_in_pty(['--check'])
        self.assertEqual(os.waitstatus_to_exitcode(st), 0, tty_out)
        self.assertIn('\x1b[', tty_out, 'real terminal without NO_COLOR should highlight output')
        sgr_codes = re.findall(r'\x1b\[([0-9;]*)m', tty_out)
        self.assertTrue(sgr_codes)
        for code in sgr_codes:
            if code == '1;7':
                continue
            for part in (code.split(';') if code else ['0']):
                self.assertIn(part, {'0', '1', '2', '30', '31', '32', '33', '34', '35', '36', '37'},
                              f'only the 8 basic ANSI colours are allowed, saw SGR {code!r}')

    def test_update_check_groups_todo_lines_and_prints_stage_summary(self):
        """Update --check groups put() results, collapses multi-file subfolders, avoids ok on missing optional models, and summarizes every open stage."""
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)

        # Outdated 1.13.1 install: missing engine, legacy model, 13 differing program files (including bin/, icons/), 3 launchers, old claude-voice + claude-editor.
        target = self.sb.home / '.local/share/whisptastic'
        shutil.rmtree(target / 'engine')
        (target / 'models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin').unlink()
        legacy_model = self.sb.home / '.local/src/whisper.cpp/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        legacy_model.parent.mkdir(parents=True, exist_ok=True)
        legacy_model.write_bytes(self.sb.default_model_bytes)

        manifest_path = target / '.install-manifest.sha256'
        manifest = {}
        for line in manifest_path.read_text(encoding='utf-8').splitlines():
            sha, path = line.split('  ', 1)
            manifest[path] = sha

        changed_prog = [
            'VERSION', 'backend.py', 'bridge.py', 'relay.py', 'hotkey.py',
            'keytest.py', 'dictionary.py', 'i18n.py', 'voice.py', 'settings_window.py',
            'icons/whisptastic-mini-symbolic.svg',
            'bin/whisptastic', 'bin/whisptastic-agent',
        ]
        for rel in changed_prog:
            p = target / rel
            data = b'1.13.1\n' if rel == 'VERSION' else (p.read_bytes() + b'\n# old 1.13.1\n')
            p.write_bytes(data)
            manifest[str(p)] = hashlib.sha256(data).hexdigest()

        changed_launchers = ['whisptastic', 'whisptastic-agent', 'codex-voice']
        for name in changed_launchers:
            p = self.sb.home / '.local/bin' / name
            data = p.read_bytes() + b'\n# old 1.13.1\n'
            p.write_bytes(data)
            manifest[str(p)] = hashlib.sha256(data).hexdigest()

        for p in (self.sb.home / '.local/bin/claude-voice', target / 'bin/claude-voice'):
            p.write_text(OLD_CLAUDE_VOICE, encoding='utf-8')
        old_ed = target / 'claude-editor'
        old_ed.write_bytes(OLD_CLAUDE_EDITOR.read_bytes())

        manifest_path.write_text(
            ''.join(f'{sha}  {path}\n' for path, sha in sorted(manifest.items())),
            encoding='utf-8',
        )

        chk = self.sb.run_install('--check')
        self.assertEqual(chk.returncode, 1, chk.stdout + chk.stderr)
        out = chk.stdout
        self.assertNotIn(str(self.sb.home), out + chk.stderr)
        self.assertIn('Installed: 1.13.1', out)
        self.assertIn('What gets installed', out)
        for idx in range(1, 9):
            self.assertIn(f'== {idx}/8 ', out)

        # Stage 4: optional missing model must never print "ok".
        s4 = out[out.find('== 4/8 '):out.find('== 5/8 ')]
        self.assertNotRegex(s4, r'  ok    .*whisper-small')
        self.assertIn('  info  not installed: whisper-small (--model <id>)', s4)

        # Stage 5: 13 changed program files collapse into ONE TODO line with subfolder counts.
        s5 = out[out.find('== 5/8 '):out.find('== 6/8 ')]
        self.assertEqual(s5.count('  TODO  '), 1, s5)
        self.assertIn('13 of 73 to update:', s5)
        self.assertIn('bin/ (2 files)', s5)
        self.assertIn('icons/whisptastic-mini-symbolic.svg', s5)
        self.assertNotIn('bin/whisptastic ', s5)
        self.assertIn('60 up to date', s5)

        # Stage 6: 3 launchers + 2 claude-voice + 1 claude-editor = 3 TODO lines (6 open items).
        s6 = out[out.find('== 6/8 '):out.find('== 7/8 ')]
        self.assertEqual(s6.count('  TODO  '), 3, s6)
        self.assertIn('3 launchers to update:', s6)
        self.assertIn('2 old claude-voice launchers to remove', s6)
        self.assertIn('claude-editor to replace with a forwarder to agent-editor', s6)

        # Closing Summary names all 4 open stages and total 1 + 1 + 13 + 6 = 21 open items.
        summary = out[out.find('\nSummary\n'):]
        self.assertIn('3 Speech engine', summary)
        self.assertIn('4 Models', summary)
        self.assertIn('5 Program files', summary)
        self.assertIn('13 open', summary)
        self.assertIn('6 Launchers, menu', summary)
        self.assertIn('6 open', summary)
        self.assertIn('Incomplete or outdated installation: 21 open items in 4 stages.', summary)

    def test_a_passing_install_says_one_line_per_stage(self):
        """The clean-interface plan: what takes time, one line per passed stage, and two lines on what to do next."""
        _write_exec(self.sb.fakebin / 'claude', '#!/usr/bin/bash\nexit 0\n')
        # no Right Ctrl service on this "system", whatever the computer running the test has installed
        res = self.sb.run_install(extra_env={'DESTDIR': str(self.sb.root / 'system')})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        out = res.stdout
        self.assertEqual(re.findall(r'^  ok    (\d/8 .+)$', out, re.M),
                         ['1/8 System', '2/8 Conflicts', '3/8 Speech engine', '4/8 Models', '5/8 Program files',
                          '6/8 Launchers and menu', '7/8 Agents', '8/8 Opens'])
        self.assertIn('  ...   CPU build started\n', out)
        self.assertRegex(out, r'  ok    CPU build done \(\d+:\d\d\)')
        for full_output in ('== ', '\nSummary\n', 'build.log', 'right-ctrl-service install', 'Claude Code'):
            self.assertNotIn(full_output, out)
        self.assertTrue(os.access(self.sb.home / '.local/share/whisptastic/right-ctrl-service', os.X_OK))
        self.assertTrue(out.endswith('\nRestart agents that are already running.\n'
                                     'Start with: whisptastic, or whisptastic-agent claude\n'
                                     'Whisptastic ' + out.split()[1] + ' is installed but was not opened: '
                                     'this shell has no desktop.\n'), out)

    def test_a_passing_install_still_says_that_it_moved_the_old_settings(self):
        """The clean-interface plan: a change to the user's own files is said, also in a passed stage."""
        old = self.sb.home / '.config/herdr-voice'
        old.mkdir(parents=True)
        (old / 'settings.json').write_text('{"ui_language": "de"}', encoding='utf-8')
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertRegex(res.stdout, r'Settings moved to \S+\.config/whisptastic\n')
        self.assertTrue((self.sb.home / '.config/whisptastic/settings.json').is_file())

    def test_the_start_line_names_an_agent_that_is_there(self):
        """The clean-interface plan's "Next" line must not name a command that cannot run here."""
        _write_exec(self.sb.fakebin / 'codex', '#!/usr/bin/bash\nexit 0\n')
        programs = self.sb.programs_without_agents()
        res = self.sb.run_install(extra_env={'PATH': f'{self.sb.fakebin}:{self.sb.home}/.local/bin:{programs}'})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn('\nStart with: whisptastic, or codex-voice\n', res.stdout)

    def test_grok_is_named_by_its_launcher_also_with_the_shell_integration(self):
        """Plain grok stays without dictation, so the installer must not promise it."""
        _write_exec(self.sb.fakebin / 'grok', '#!/usr/bin/bash\nexit 0\n')
        env = {'PATH': f'{self.sb.fakebin}:{self.sb.home}/.local/bin:{self.sb.programs_without_agents()}'}
        res = self.sb.run_install('--shell-integration', extra_env=env)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn('\nStart with: whisptastic, or grok-voice\n', res.stdout)
        res = self.sb.run_install('--check', '--shell-integration', extra_env=env)
        self.assertRegex(res.stdout, r'(?m)^.*\bGrok +.*(?<!\()grok-voice(?!\))')

    def test_installer_highlights_keys_on_a_coloured_terminal(self):
        """The approved key highlight requires terminal-aware installer output."""
        output, status = self._run_in_pty(['--herdr', '--list-models'])
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('\x1b[1;7m Ctrl+Alt+V \x1b[0m', output)
        for overrides in ({'NO_COLOR': '1'}, {'TERM': 'dumb'}):
            with self.subTest(overrides=overrides):
                output, status = self._run_in_pty(['--herdr', '--list-models'], extra_env=overrides)
                self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
                self.assertIn('[Ctrl+Alt+V]', output)
                self.assertNotIn('\x1b', output)
        pipe = self.sb.run_install('--herdr', '--list-models', extra_env={'TERM': 'xterm-256color'})
        self.assertEqual(pipe.returncode, 0, pipe.stdout + pipe.stderr)
        self.assertIn('[Ctrl+Alt+V]', pipe.stdout)
        self.assertNotIn('\x1b', pipe.stdout + pipe.stderr)
        _write_exec(self.sb.fakebin / 'claude', '#!/usr/bin/bash\nexit 0\n')
        answer_file = self.sb.home / '.local/state/whisptastic/shell-integration-answer'
        answer_file.parent.mkdir(parents=True, exist_ok=True)
        answer_file.write_text('no\n', encoding='utf-8')
        output, status = self._run_in_pty([])
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        output, status = self._run_in_pty(['--check'])
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('\x1b[1;7m Ctrl+Space \x1b[0m\r\n', output)
        empty, status = self._run_in_pty(['--herdr', '--list-models'], extra_env={'NO_COLOR': ''})
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, empty)
        self.assertIn('\x1b[1;7m Ctrl+Alt+V \x1b[0m', empty)

    def test_ctrl_c_in_pty_prints_stop_line_ends_by_sigint_and_cleans_up(self):
        """Ctrl+C in a pty under a persistent session leader prints stop, ends by SIGINT, removes staging dir, and leaves no printer or build process in the installer group."""
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        target = self.sb.home / '.local/share/whisptastic'
        (target / 'VERSION').write_text('1.13.1\n', encoding='utf-8')
        manifest_path = target / '.install-manifest.sha256'
        lines = []
        for line in manifest_path.read_text(encoding='utf-8').splitlines():
            sha, path = line.split('  ', 1)
            if path == str(target / 'VERSION'):
                sha = hashlib.sha256(b'1.13.1\n').hexdigest()
            lines.append(f'{sha}  {path}\n')
        manifest_path.write_text(''.join(lines), encoding='utf-8')
        shutil.rmtree(target / 'engine')

        marker = self.sb.root / 'cmake-ready'
        pid_file = self.sb.root / 'cmake-pids'
        # Use Python (not bash '&') so the child keeps SIGINT=SIG_DFL, matching real cmake -> make -> c++.
        _write_exec(self.sb.fakebin / 'cmake', f'''#!/usr/bin/python3
import os, pathlib, subprocess, sys
if '--build' not in sys.argv:
    sys.exit(0)
proc = subprocess.Popen(['/usr/bin/sleep', '30'])
pathlib.Path({str(pid_file)!r}).write_text(f'{{os.getpid()}} {{proc.pid}}\\n', encoding='utf-8')
print('[ 15%] Building step 1', flush=True)
print('[ 30%] Building step 2', flush=True)
pathlib.Path({str(marker)!r}).touch()
sys.exit(proc.wait())
''')

        def _cleanup_fake_build():
            if pid_file.is_file():
                for tok in pid_file.read_text(encoding='utf-8').split():
                    try:
                        os.kill(int(tok), signal.SIGKILL)
                    except (ValueError, ProcessLookupError, PermissionError):
                        pass

        self.addCleanup(_cleanup_fake_build)

        out, meta = self._run_in_pty_session([], ctrlc_marker=marker)
        self.assertTrue(meta['signaled'], f'expected SIGINT termination, got {meta}\n{out}')
        self.assertEqual(meta['termsig'], signal.SIGINT)
        self.assertEqual(meta['survivors'], [], f'leaked processes survived in installer group: {meta["survivors"]}')
        clean = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', out)
        self.assertIn('30%', clean)
        self.assertIn('stop', clean)
        self.assertIn('Interrupted in stage 3/8, Speech engine (CPU build).', clean)
        self.assertIn('Nothing was switched over: installed 1.13.1 is unchanged.', clean)
        self.assertIn('Run ./install.sh again to finish.', clean)

        engine_root = target / 'engine'
        self.assertFalse(list(engine_root.glob('.staging-*')) if engine_root.exists() else [],
                         'staging directory must be removed after Ctrl+C')

        self.assertTrue(pid_file.is_file(), 'slow fake cmake never started')
        for p in [int(tok) for tok in pid_file.read_text(encoding='utf-8').split()]:
            with self.assertRaises(ProcessLookupError, msg=f'build process {p} still alive after Ctrl+C'):
                os.kill(p, 0)

    def test_model_download_live_progress_and_ctrlc_cleanup(self):
        """Colour PTY shows live model download MB/percent progress and done line; Ctrl+C during download cleans up with no group survivors."""
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        expected_ver = (self.sb.src / 'VERSION').read_text(encoding='utf-8').strip()

        # Replace catalog default model with a 2 MB deterministic payload so progress_printer uses the MB counter.
        payload = b'WHISPTASTIC-2MB-' * 125_000  # 2,000,000 bytes
        payload_sha = hashlib.sha256(payload).hexdigest()
        payload_file = self.sb.fakebin / 'model-2mb.bin'
        payload_file.write_bytes(payload)
        cat_path = self.sb.src / 'models.json'
        cat = json.loads(cat_path.read_text(encoding='utf-8'))
        for m in cat['models']:
            if m['id'] == 'parakeet-compact':
                m['bytes'] = len(payload)
                m['sha256'] = payload_sha
        cat_path.write_text(json.dumps(cat, indent=2), encoding='utf-8')
        target = self.sb.home / '.local/share/whisptastic'
        (target / 'models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin').unlink()

        # Part A: live colour PTY download completion with MB/percent counter.
        _write_exec(self.sb.fakebin / 'curl', f'''#!/usr/bin/python3
import pathlib, sys, time
out = sys.argv[sys.argv.index('-o') + 1]
data = pathlib.Path({str(payload_file)!r}).read_bytes()
step = len(data) // 4
with open(out, 'wb') as f:
    for off in range(0, len(data), step):
        f.write(data[off:off + step])
        f.flush()
        time.sleep(0.18)
''')
        dl_out, dl_st = self._run_in_pty([])
        self.assertEqual(os.waitstatus_to_exitcode(dl_st), 0, dl_out)
        dl_clean = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', dl_out)
        self.assertIn('Downloading parakeet-compact', dl_clean)
        self.assertRegex(dl_clean, r'\d+% \(\d+/2 MB\)')
        self.assertIn('parakeet-compact downloaded and verified', dl_clean)
        installed_model = target / 'models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        self.assertEqual(installed_model.read_bytes(), payload)

        # Part B: Ctrl+C during model download under persistent session leader (nothing switched yet).
        installed_model.unlink()
        marker = self._stalling_curl('curl-ready', b'x' * 600_000)
        int_out, int_meta = self._run_in_pty_session([], ctrlc_marker=marker)
        self.assertTrue(int_meta['signaled'], f'expected SIGINT, got {int_meta}\n{int_out}')
        self.assertEqual(int_meta['termsig'], signal.SIGINT)
        self.assertEqual(int_meta['survivors'], [], f'leaked processes after download Ctrl+C: {int_meta["survivors"]}')
        int_clean = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', int_out)
        self.assertIn('Downloading parakeet-compact', int_clean)
        self.assertIn('Interrupted in stage 4/8, Models (Downloading parakeet-compact).', int_clean)
        self.assertIn(f'Nothing was switched over: installed {expected_ver} is unchanged.', int_clean)
        self.assertFalse(installed_model.exists())
        self.assertFalse(list((target / 'models').glob('.download.*')))

    def test_ctrl_c_after_inplace_gpu_build_reports_partly_updated(self):
        """After an in-place Vulkan GPU build on an active engine, Ctrl+C in stage 4 must report Partly updated."""
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        target = self.sb.home / '.local/share/whisptastic'
        engine_dir = target / f'engine/whisper.cpp-v1.9.5-{WHISPER_COMMIT[:12]}'
        vulkan_dir = engine_dir / 'build-vulkan'
        if not vulkan_dir.is_dir():
            self.skipTest('needs host Vulkan build dependencies (glslc, Vulkan headers, Radeon ICD)')

        shutil.rmtree(vulkan_dir)
        stamp = engine_dir / '.whisptastic-build.sha256'
        kept_lines = [l for l in stamp.read_text(encoding='utf-8').splitlines() if 'build-vulkan/' not in l]
        stamp.write_text('\n'.join(kept_lines) + '\n', encoding='utf-8')
        (target / 'models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin').unlink()
        marker = self._stalling_curl('curl-ready-gpu', b'partial')
        part_out, part_meta = self._run_in_pty_session([], ctrlc_marker=marker)
        self.assertTrue(part_meta['signaled'], f'expected SIGINT, got {part_meta}\n{part_out}')
        self.assertEqual(part_meta['termsig'], signal.SIGINT)
        self.assertEqual(part_meta['survivors'], [], f'leaked processes: {part_meta["survivors"]}')
        part_clean = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', part_out)
        self.assertIn('Partly updated, run ./install.sh again to finish.', part_clean)
        self.assertNotIn('Nothing was switched over', part_clean)

    def test_ctrl_c_during_the_clone_reaches_the_terminal(self):
        """Bug while fixing the lock of a killed installer: the Ctrl+C message went into build.log, not to the user."""
        ready = self.sb.root / 'cloning'
        (self.sb.fakebin / 'git').rename(self.sb.fakebin / 'git-real')
        _write_exec(self.sb.fakebin / 'git', f'''#!/usr/bin/bash
for a; do
  if [[ $a == clone ]]; then : > {ready}; exec sleep 30; fi
done
exec {self.sb.fakebin}/git-real "$@"
''')
        out, meta = self._run_in_pty_session([], ctrlc_marker=ready)
        self.assertEqual(meta['termsig'], signal.SIGINT, out)
        self.assertEqual(meta['survivors'], [])
        self.assertIn('Interrupted in stage 3/8, Speech engine', re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', out))

    def test_failing_cmake_prints_build_log_tail_and_exits_one(self):
        """A failing build prints the last 20 lines of build.log and the log path to stderr, then ERROR, and exits 1."""
        _write_exec(self.sb.fakebin / 'cmake', '''#!/usr/bin/bash
set -eu
is_build=0
for a in "$@"; do [[ $a == --build ]] && is_build=1; done
if ((! is_build)); then exit 0; fi
for i in $(seq -w 1 24); do
  printf 'cmake-diag-line-%s\\n' "$i"
done
printf 'fatal error: simulated missing header\\n' >&2
exit 1
''')
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 1)
        self.assertNotIn('cmake-diag-line-05', res.stderr, 'stderr tail must show only the last 20 lines')
        self.assertIn('cmake-diag-line-06', res.stderr)
        self.assertIn('cmake-diag-line-24', res.stderr)
        self.assertIn('fatal error: simulated missing header', res.stderr)
        self.assertIn('~/.local/share/whisptastic/engine/build.log', res.stderr)
        self.assertIn('ERROR', res.stderr)
        self.assertIn('such as a missing package or a full disk, then run ./install.sh again', res.stderr)
        self.assertNotIn('cmake-diag-line-24', res.stdout)
        self.assertNotIn('ERROR', res.stdout)

        log_path = self.sb.home / '.local/share/whisptastic/engine/build.log'
        self.assertTrue(log_path.is_file())
        log_text = log_path.read_text(encoding='utf-8')
        self.assertIn('cmake-diag-line-01', log_text)
        self.assertIn('fatal error: simulated missing header', log_text)
        engine_root = self.sb.home / '.local/share/whisptastic/engine'
        self.assertFalse(list(engine_root.glob('.staging-*')))

    # The model downloads while the engine builds, so that a first install waits less (request of the maintainer).

    def _overlap(self, build, curl):
        """Run `build` once in the first compile step, after curl has started, and `curl` in each download."""
        sb, root = self.sb, self.sb.root
        self.models = sb.home / '.local/share/whisptastic/models'
        self.model = self.models / 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        self.curl_pids = root / 'curl-pids'
        common = f'''#!/usr/bin/python3
import os, pathlib, signal, sys, time
root, model, pids = map(pathlib.Path, {[str(root), str(self.model), str(self.curl_pids)]!r})
def wait_for(path, text=b''):
    end = time.monotonic() + 8
    while not (path.exists() and text in path.read_bytes()):
        if time.monotonic() > end:
            sys.exit(f'{{path.name}} did not appear')
        time.sleep(0.02)
'''
        (sb.fakebin / 'cmake').rename(sb.fakebin / 'cmake-ok')
        _write_exec(sb.fakebin / 'cmake', common + f'''
if '--build' in sys.argv and not (root / 'built').exists():
    wait_for(pids)
    {build}
    (root / 'built').touch()
os.execv({str(sb.fakebin / 'cmake-ok')!r}, sys.argv)
''')
        _write_exec(sb.fakebin / 'curl', common + f'''
out = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])
good = pathlib.Path({str(sb.fakebin / 'default.bin')!r}).read_bytes()
out.write_bytes(good[:9])
with pids.open('a') as f:
    print(os.getpid(), file=f)
print('curl-noise', file=sys.stderr, flush=True)
{curl}
''')

    def _assert_download_gone(self):
        for pid in self.curl_pids.read_text(encoding='utf-8').split():
            with self.assertRaises(ProcessLookupError, msg='curl still runs'):
                os.kill(int(pid), 0)
        self.assertEqual(list(self.models.iterdir()), [])

    def test_model_downloads_during_the_build_and_only_once(self):
        log = self.sb.home / '.local/share/whisptastic/engine/build.log'
        # The installer logs this heading only while the download job still runs.
        self._overlap('pass', f"""wait_for(root / 'built')
wait_for(pathlib.Path({str(log)!r}), b'=== Downloading ')
out.write_bytes(good)""")
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(len(self.curl_pids.read_text(encoding='utf-8').split()), 1)
        self.assertEqual(list(self.models.iterdir()), [self.model])
        self.assertEqual(self.model.read_bytes(), self.sb.default_model_bytes)
        self.assertEqual(stat.S_IMODE(self.model.stat().st_mode), 0o444)
        self.assertIn('parakeet-compact: still downloading', res.stdout)
        self.assertNotIn('curl-noise', log.read_text(encoding='utf-8'))

    def test_a_build_that_ends_early_ends_the_model_download(self):
        for build, code in (('sys.exit(1)', 1), ('os.kill(os.getppid(), signal.SIGTERM)', 143),
                            ('os.kill(os.getppid(), signal.SIGHUP)', 129)):
            with self.subTest(build=build):
                self.sb = InstallerSandbox()
                self.addCleanup(self.sb.cleanup)
                self._overlap(build, 'time.sleep(15)')
                # a run under nohup hands an ignored SIGHUP down, and bash cannot trap a signal ignored at its start
                self.addCleanup(signal.signal, signal.SIGHUP, signal.signal(signal.SIGHUP, signal.SIG_DFL))
                res = self.sb.run_install()
                self.assertEqual(res.returncode, code, res.stdout + res.stderr)
                self._assert_download_gone()

    def test_a_run_under_nohup_goes_on_when_the_terminal_closes(self):
        """Source: review of the Python port; a signal ignored at the start stayed ignored in the Bash installer."""
        self.addCleanup(signal.signal, signal.SIGHUP, signal.signal(signal.SIGHUP, signal.SIG_IGN))
        # The build's parent is the installer, curl's is the download job.
        self._overlap("os.kill(os.getppid(), signal.SIGHUP); wait_for(root / 'fetched')", """
os.kill(os.getppid(), signal.SIGHUP)
time.sleep(0.3)
out.write_bytes(good)
(root / 'fetched').touch()
""")
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(len(self.curl_pids.read_text(encoding='utf-8').split()), 1)
        self.assertEqual(self.model.read_bytes(), self.sb.default_model_bytes)

    def test_a_stop_of_the_download_job_lets_it_finish_publishing(self):
        """Source: review of the Python port; Bash let the running command end, so a finished model got its name."""
        stopped, checks = self.sb.root / 'stopped', self.sb.root / 'checks'
        # The check of the finished file runs in the publishing command, whose parent is the job.
        _write_exec(self.sb.fakebin / 'sha256sum', f"""#!/usr/bin/bash
if [[ ${{!#}} == /proc/self/fd/* ]]; then
  echo >>{shlex.quote(str(checks))}
  if [[ ! -e {shlex.quote(str(stopped))} ]]; then
    touch {shlex.quote(str(stopped))}
    kill -TERM "$(/usr/bin/awk '/^PPid:/ {{ print $2 }}' "/proc/$PPID/status")"
    /usr/bin/sleep 0.5
  fi
fi
exec /usr/bin/sha256sum "$@"
""")
        self._overlap("wait_for(root / 'stopped')", 'out.write_bytes(good)')
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(stopped.exists())
        self.assertEqual(len(checks.read_text(encoding='utf-8').splitlines()), 1, 'the job did not publish the model')
        self.assertEqual(self.model.read_bytes(), self.sb.default_model_bytes)

    def test_ctrl_c_during_the_build_ends_the_model_download(self):
        self._overlap('time.sleep(15)', 'time.sleep(15)')
        out, meta = self._run_in_pty_session([], ctrlc_marker=self.curl_pids)
        self.assertEqual(meta['termsig'], signal.SIGINT, out)
        self.assertEqual(meta['survivors'], [])
        self.assertIn('Interrupted in stage 3/8, Speech engine (CPU build).', re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', out))
        self._assert_download_gone()

    def test_ctrl_c_after_the_model_arrived_does_not_say_that_nothing_changed(self):
        self._overlap('time.sleep(15)', 'out.write_bytes(good)')
        out, meta = self._run_in_pty_session([], ctrlc_marker=self.model)
        self.assertEqual(meta['termsig'], signal.SIGINT, out)
        self.assertIn('Partly updated', out)
        self.assertNotIn('Nothing was switched over', out)
        self.assertEqual(list(self.models.iterdir()), [self.model])

    def test_a_corrupt_model_from_the_build_time_is_discarded_and_downloaded_again(self):
        # discarded while the build still runs: up to 460 MB would otherwise lie next to the build files
        self._overlap('''wait_for(root / 'bad')
    end = time.monotonic() + 3
    while list(model.parent.iterdir()):
        if time.monotonic() > end:
            sys.exit('the bad download is still there')
        time.sleep(0.02)''', '''
if (root / 'bad').exists():
    out.write_bytes(good)
else:
    out.write_bytes(b'X' + good[1:])
    (root / 'bad').touch()
''')
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(len(self.curl_pids.read_text(encoding='utf-8').split()), 2)
        self.assertEqual(self.model.read_bytes(), self.sb.default_model_bytes)

    def test_a_connection_dropped_during_the_build_continues_there(self):
        self._overlap("wait_for(root / 'dropped')", """
missing = int(sys.argv[sys.argv.index('--max-filesize') + 1])
if not (root / 'dropped').exists():
    (root / 'dropped').touch()
    sys.exit(18)
if missing != len(good) - 9:
    sys.exit(22)
out.write_bytes(good)
""")
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.model.read_bytes(), self.sb.default_model_bytes)
        self.assertNotIn('trying again', res.stdout)

    def test_a_finished_model_outlives_a_failed_build(self):
        self._overlap("wait_for(model); (root / 'built').touch(); sys.exit(1)", 'out.write_bytes(good)')
        self.assertEqual(self.sb.run_install().returncode, 1)
        self.assertEqual(self.model.read_bytes(), self.sb.default_model_bytes)
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(len(self.curl_pids.read_text(encoding='utf-8').split()), 1)

    def test_check_writes_nothing_to_home(self):
        """--check must never create or modify any file under $HOME (including build.log)."""
        # GTK's fontconfig cache is not written by the installer itself.
        cache_env = {'XDG_CACHE_HOME': str(self.sb.root / 'toolkit-cache')}
        fresh = self.sb.run_install('--check', extra_env=cache_env)
        self.assertEqual(fresh.returncode, 1)
        self.assertEqual(list(self.sb.home.rglob('*')), [], '--check created files in a fresh HOME')

        inst = self.sb.run_install()
        self.assertEqual(inst.returncode, 0, inst.stdout + inst.stderr)
        build_log = self.sb.home / '.local/share/whisptastic/engine/build.log'
        if build_log.exists():
            build_log.unlink()
        snapshot_before = {
            p.relative_to(self.sb.home): (p.is_symlink(), p.stat(follow_symlinks=False).st_mtime_ns)
            for p in sorted(self.sb.home.rglob('*'))
        }
        chk = self.sb.run_install('--check', extra_env=cache_env)
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
        snapshot_after = {
            p.relative_to(self.sb.home): (p.is_symlink(), p.stat(follow_symlinks=False).st_mtime_ns)
            for p in sorted(self.sb.home.rglob('*'))
        }
        self.assertEqual(snapshot_before, snapshot_after, '--check modified files under HOME')



def _home_state(home):
    """Every file under home with its bytes; the check's own log and toolkit caches are not the installation."""
    skip = (home / '.cache', home / '.local/state', home / '.local/share/gvfs-metadata')
    return {str(p.relative_to(home)): os.readlink(p) if p.is_symlink() else p.read_bytes()
            for p in sorted(home.rglob('*'))
            if not any(p.is_relative_to(s) for s in skip) and (p.is_symlink() or p.is_file())}


class InstallerReleaseFolderTests(unittest.TestCase):
    """Source: the request to keep immutable versioned releases behind an atomic `current` link, apart from the
    user's settings in ~/.config/whisptastic, so that an upgrade swaps in one step without guessing file ownership."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)
        self.data = self.sb.home / '.local/share/whisptastic'
        self.settings = self.sb.home / '.config/whisptastic/settings.json'
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text('{"language": "de"}\n', encoding='utf-8')
        self.install()

    def install(self, **env):
        res = self.sb.run_install(extra_env=env or None)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return res

    def release_next(self, version):
        (self.sb.src / 'VERSION').write_text(f'{version}\n', encoding='utf-8')
        with open(self.sb.src / 'sound.py', 'a', encoding='utf-8') as source:
            source.write(f'# {version}\n')

    def releases(self):
        return sorted(path.name for path in (self.data / 'releases').iterdir())

    def test_an_update_fills_a_folder_of_its_own_and_keeps_only_the_release_before_it(self):
        first = _release(self.data)
        before = _home_state(first)

        self.release_next('1.99.0')
        self.install()

        self.assertEqual(os.readlink(self.data / 'current'), 'releases/1.99.0')
        self.assertEqual(_home_state(first), before, 'the earlier release was changed')
        self.assertTrue((self.data / 'sound.py').read_text(encoding='utf-8').endswith('# 1.99.0\n'))
        self.assertEqual((self.data / 'VERSION').read_text(encoding='utf-8'), '1.99.0\n')

        self.release_next('1.99.1')
        self.install()

        self.assertEqual(self.releases(), ['1.99.0', '1.99.1'])
        self.assertEqual(self.settings.read_text(encoding='utf-8'), '{"language": "de"}\n')

    def processes(self, script):
        """{pid: command line} of this home's running programs with this name."""
        found = {}
        for entry in Path('/proc').glob('[0-9]*/cmdline'):
            try:
                line = entry.read_bytes().replace(b'\0', b' ').decode(errors='replace')
            except OSError:
                continue
            if f'{self.data}/' in line and script in line:
                found[int(entry.parent.name)] = line
        return found

    def kill(self, script):
        for pid in self.processes(script):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    @unittest.skipUnless(_wayland_socket(), 'needs a Wayland display')
    def test_a_session_left_open_across_two_updates_dictates_with_the_active_release(self):
        """Fault: after one update an open session put the daemon of its own release in place of the new one, after
        two, with that release removed, no window opened in it any more."""
        runtime = Path(tempfile.mkdtemp(prefix='whisptastic-insttest-', dir='/dev/shm'))
        self.addCleanup(shutil.rmtree, runtime, ignore_errors=True)
        env = {'HOME': str(self.sb.home), 'PATH': '/usr/bin', 'LANG': 'C.UTF-8', 'TERM': 'xterm',
               'XDG_RUNTIME_DIR': str(runtime), 'WAYLAND_DISPLAY': _wayland_socket(), 'SSH_CONNECTION': 'test'}

        def new_client(code):
            code = f'import sys; sys.path.insert(0, {str(self.data)!r}); import ipc; {code}'
            return subprocess.run(['/usr/bin/python3', '-EsB', '-c', code], env=env, timeout=20, capture_output=True,
                                  text=True, check=True).stdout.strip()

        def daemon():
            """(pid, release) of the one that serves; one started at the same time ends at once."""
            deadline = time.monotonic() + 15
            while len(running := self.processes('whisptasticd.py')) != 1:
                self.assertLess(time.monotonic(), deadline, running)
                time.sleep(0.05)
            (pid, line), = running.items()
            return pid, line.split('/releases/')[1].split('/')[0]

        def dictate():
            """Press the dictation key in the open session; the daemon that then records."""
            os.write(terminal, b'\x1b\x16')
            deadline = time.monotonic() + 15
            while new_client('print(ipc.status()["state"])') != 'listening':
                self.assertLess(time.monotonic(), deadline, 'no dictation started in the open session')
                time.sleep(0.05)
            return daemon()

        def end_daemon():
            """Close the dictation and the one window the session builds ahead after it, then the daemon as well."""
            self.kill('start_voice.py')
            deadline = time.monotonic() + 15
            while not any('--spare' in line for line in self.processes('start_voice.py').values()):
                self.assertLess(time.monotonic(), deadline, 'no window was built ahead')
                time.sleep(0.05)
            self.kill('start_voice.py')
            self.kill('whisptasticd.py')

        session, terminal = pty.fork()
        if session == 0:
            os.execve('/usr/bin/python3', ['python3', '-EsB', str(self.data / 'start_relay.py'), '--agent', 'codex', '--',
                                           '/usr/bin/sh', '-c', 'echo agent-runs; exec sleep 600'], env)
        self.addCleanup(os.close, terminal)
        self.addCleanup(self.kill, 'start_voice.py')
        self.addCleanup(self.kill, 'whisptasticd.py')
        self.addCleanup(os.waitpid, session, 0)
        self.addCleanup(os.kill, session, signal.SIGKILL)
        seen = b''
        while b'agent-runs' not in seen:
            self.assertTrue(select.select([terminal], [], [], 15)[0], seen)
            seen += os.read(terminal, 65536)
        first = _release(self.data)
        self.assertEqual(dictate()[1], first.name)
        end_daemon()
        new_client('ipc.connect("status")')
        self.assertEqual(daemon()[1], first.name)

        self.release_next('1.99.0')
        self.install()
        new_client('ipc.connect("status")')  # the unused daemon of the earlier release makes room
        new_daemon = daemon()
        self.assertEqual(new_daemon[1], '1.99.0')
        self.assertEqual(dictate(), new_daemon)
        end_daemon()

        self.release_next('1.99.1')
        self.install()
        self.assertFalse(first.exists())
        self.assertEqual(dictate()[1], '1.99.1')

    def test_an_update_killed_before_the_switch_leaves_the_earlier_release_whole(self):
        program = {name: (self.data / name).read_bytes() for name in ('sound.py', 'voice.py', 'VERSION')}
        _write_exec(self.sb.fakebin / 'mv', """#!/usr/bin/bash
[[ -z ${KILL_AT_SWITCH:-} || ${!#} != */.local/share/whisptastic/current ]] || { kill -9 "$PPID"; exit 1; }
exec /usr/bin/mv "$@"
""")
        self.release_next('1.99.0')

        killed = self.sb.run_install(extra_env={'KILL_AT_SWITCH': '1'})

        self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stdout + killed.stderr)
        self.assertEqual({name: (self.data / name).read_bytes() for name in program}, program)

        self.install()

        self.assertEqual(os.readlink(self.data / 'current'), 'releases/1.99.0')
        self.assertTrue((self.data / 'sound.py').read_text(encoding='utf-8').endswith('# 1.99.0\n'))

    def test_an_unforeseen_end_after_the_switch_puts_the_earlier_release_back(self):
        """Source: review of the Python port; the Bash installer put the earlier version back on every exit."""
        first = os.readlink(self.data / 'current')
        program = {name: (self.data / name).read_bytes() for name in ('sound.py', 'voice.py', 'VERSION')}
        opening = self.sb.src / 'installer/opening.py'
        shipped = opening.read_text(encoding='utf-8')
        self.release_next('1.99.0')
        for name, end in (('unexpected error', "raise RuntimeError('unforeseen')"),
                          ('output that cannot be written',
                           "import os; os.dup2(os.open('/dev/full', os.O_WRONLY), 1); print('x', flush=True)")):
            with self.subTest(name):
                # stage 8 runs after the switch
                opening.write_text(f'{shipped}\n\ndef stage():\n    {end}\n', encoding='utf-8')

                res = self.sb.run_install()

                self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertEqual(os.readlink(self.data / 'current'), first)
                self.assertEqual({name: (self.data / name).read_bytes() for name in program}, program)
                self.assertEqual(self.releases(), [os.path.basename(first)])

    @unittest.skipUnless('en_US.iso88591' in subprocess.run(['locale', '-a'], capture_output=True, text=True).stdout,
                         'no Latin-1 locale here')
    def test_an_update_in_a_latin_1_locale_prints_as_in_any_other(self):
        """Source: review of the Python port, which could not print the notice about the settings here."""
        (self.sb.home / '.local/state/whisptastic/ctrl-space-notice').unlink()
        self.release_next('1.99.0')

        res = self.install(LC_ALL='en_US.ISO-8859-1')

        self.assertIn('Settings › Dictation key', res.stdout)

    def test_an_install_with_its_files_in_the_program_folder_moves_to_a_release(self):
        _flatten(self.data)
        self.release_next('1.99.0')

        self.install()

        self.assertEqual(os.readlink(self.data / 'current'), 'releases/1.99.0')
        for name in ('voice.py', 'bin/whisptastic', 'install.sh', 'sound.py'):
            self.assertEqual(os.readlink(self.data / name), '../' * name.count('/') + f'current/{name}')
        self.assertEqual(list((self.data / '__pycache__').glob('*.pyc')), [], 'bytecode of the flat install stayed')
        self.assertEqual(self.settings.read_text(encoding='utf-8'), '{"language": "de"}\n')
        check = self.sb.run_install('--check', script=self.data / 'install.sh')
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

    def test_foreign_file_in_active_or_future_release_is_caught_and_not_adopted(self):
        """WHIS-747 #2: a foreign Python file in releases/<ver>/ is reported by --check/repair and never reused."""
        active = self.data / os.readlink(self.data / 'current')
        # Foreign json.py in the active release: installed --check and repair must fail and name it
        foreign = active / 'json.py'
        foreign.write_text('raise RuntimeError("foreign")\n', encoding='utf-8')
        for args in (('--check',), ()):
            res = self.sb.run_install(*args, script=self.data / 'install.sh')
            self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn('json.py', res.stdout + res.stderr)
        foreign.unlink()

        # Non-stdlib foreign file in the active release: installed --check must also catch it
        extra = active / 'extra_unknown.py'
        extra.write_text('x = 1\n', encoding='utf-8')
        res = self.sb.run_install('--check', script=self.data / 'install.sh')
        self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn('extra_unknown.py', res.stdout + res.stderr)

        # Fresh install/repair must not reuse the tainted active release
        self.install()
        new_active = self.data / os.readlink(self.data / 'current')
        self.assertNotEqual(new_active, active)
        self.assertFalse((new_active / 'extra_unknown.py').exists())

        # Pre-planted foreign file in the next release folder must not be adopted by an update
        self.release_next('1.99.0')
        future = self.data / 'releases/1.99.0'
        future.mkdir(parents=True, exist_ok=True)
        (future / 'json.py').write_text('raise RuntimeError("preplanted")\n', encoding='utf-8')
        self.install()
        updated = self.data / os.readlink(self.data / 'current')
        self.assertNotEqual(updated, future)
        self.assertFalse((updated / 'json.py').exists())
        check = self.sb.run_install('--check', script=self.data / 'install.sh')
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)


class InstallerReleaseTests(unittest.TestCase):
    """get-whisptastic.sh as tools/release/pack.sh publishes it, piped into bash as `curl ... | bash` does."""

    @classmethod
    def setUpClass(cls):
        cls.sb = InstallerSandbox()
        shutil.copytree(REPO / 'tools', cls.sb.src / 'tools', dirs_exist_ok=True)
        for rel in ('docs/assets/banner.png', 'docs/screenshots/studio.png', '.claude/settings.json', 'docs/usage.md',
                    'trials/macos/audio_setup.sh'):
            (cls.sb.src / rel).parent.mkdir(parents=True, exist_ok=True)
            (cls.sb.src / rel).write_bytes(b'x')
        cls.dist = cls.sb.root / 'dist'
        git = ['/usr/bin/git', '-C', str(cls.sb.src), '-c', 'user.name=test', '-c', 'user.email=test@example.invalid']
        for args in (['init', '-q'], ['add', '-A'], ['commit', '-qm', 'release']):
            subprocess.run(git + args, check=True, capture_output=True, timeout=30)
        cls.commit = subprocess.run(git + ['rev-parse', '--short=7', 'HEAD'], check=True, capture_output=True,
                                    text=True, timeout=30).stdout.strip()
        cls.version = (REPO / 'VERSION').read_text(encoding='utf-8').strip().removesuffix('-dev')
        subprocess.run(['/usr/bin/bash', str(cls.sb.src / 'tools/release/pack.sh'), cls.version, str(cls.dist)],
                       check=True, capture_output=True, timeout=30)
        cls.script = (cls.dist / 'get-whisptastic.sh').read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls.sb.cleanup()

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='whisptastic-release-'))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.home = self.root / 'home'
        self.home.mkdir(mode=0o700)
        # the folder the command is typed in already holds something called whisptastic, and a trap
        self.here = self.root / 'here'
        (self.here / 'whisptastic').mkdir(parents=True)
        (self.here / 'whisptastic/notes.txt').write_text('mine\n', encoding='utf-8')
        _write_exec(self.here / 'install.sh', '#!/usr/bin/bash\necho "ran the wrong install.sh"\nexit 9\n')

    def _get(self, script=None, release=None):
        env = {'HOME': str(self.home), 'PATH': f'{self.sb.fakebin}:/usr/bin:/bin:.', 'LANG': 'C.UTF-8',
               'XDG_RUNTIME_DIR': str(self.sb.runtime), 'FAKE_RELEASE_DIR': str(release or self.dist)}
        # its own session: no terminal to ask on, as in a script
        return subprocess.run(['/usr/bin/bash'], input=self.script if script is None else script, cwd=self.here,
                              env=env, capture_output=True, timeout=60, start_new_session=True)

    def test_installs_the_release_and_leaves_the_current_folder_alone(self):
        """One command installs, from whatever folder it is typed in, and leaves that folder alone."""
        before = _home_state(self.here)

        res = self._get()

        out = (res.stdout + res.stderr).decode()
        self.assertEqual(res.returncode, 0, out)
        self.assertNotIn('wrong install.sh', out)
        self.assertEqual(_home_state(self.here), before)
        launcher = subprocess.run([str(self.home / '.local/bin/whisptastic'), '--version'], capture_output=True,
                                  text=True, timeout=30, env={'HOME': str(self.home), 'PATH': '/usr/bin'})
        self.assertEqual(launcher.stdout, f'Whisptastic {self.version} (commit {self.commit})\n')
        self.assertIn(f'Whisptastic {self.version} (commit {self.commit}) is installed', out.splitlines()[-1])
        self.assertFalse((self.home / '.cache/whisptastic').exists())
        self.assertFalse((self.home / '.local/share/whisptastic/test_voice.py').exists())

    def test_archive_leaves_out_pictures_and_agent_files(self):
        """Every install downloads the archive (request of the maintainer: no huge payloads), and the macOS trial
        leaves what Linux users get unchanged (request of the maintainer)."""
        with tarfile.open(self.dist / f'whisptastic-{self.version}.tar.gz') as archive:
            names = {name.partition('/')[2] for name in archive.getnames()}
        self.assertLessEqual({'install.sh', 'docs/usage.md'}, names)
        left_out = ('docs/assets', 'docs/screenshots', '.claude', 'trials')
        self.assertEqual([n for n in names if n.startswith(left_out)], [])

    def test_changed_archive_changes_nothing(self):
        """The archive's size and SHA-256 are checked before anything from it runs."""
        name = f'whisptastic-{self.version}.tar.gz'
        data = (self.dist / name).read_bytes()
        for label, changed, reason in (
                ('longer', data + b'x', 'wrong size, so it was not unpacked. Run the command again'),
                ('one byte', data[:-1] + bytes([data[-1] ^ 1]),
                 'wrong SHA-256, so it was not unpacked. Run the command again; if it happens again, do not install it'),
                ('gone', None, 'Check your connection to github.com and run the command again.')):
            with self.subTest(label):
                release = self.root / f'release-{label[0]}'
                release.mkdir()
                if changed is not None:
                    (release / name).write_bytes(changed)
                res = self._get(release=release)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn(reason, res.stderr.decode())
                self.assertEqual(_home_state(self.home), {})
                self.assertFalse((self.home / '.cache/whisptastic').exists(), '"Nothing was changed" holds')

    def test_cut_off_script_runs_nothing(self):
        """A script download that stops halfway runs nothing."""
        ends = [len(self.script) * part // 7 for part in range(1, 7)]
        last = self.script.rindex(b'{ main "$@"; }')
        ends += [last + len(b'{ main'), last + len(b'{ main "$@";'), len(self.script) - 2]
        for end in ends:
            with self.subTest(bytes=end):
                res = self._get(script=self.script[:end])
                self.assertNotIn(b'Fetching', res.stdout)
                self.assertEqual(list(self.home.iterdir()), [])

    def test_older_release_than_the_installed_version_changes_nothing(self):
        """A release older than the installed version changes nothing."""
        target = self.home / '.local/share/whisptastic'
        target.mkdir(parents=True)
        (target / 'VERSION').write_text('1.99.0-dev\n', encoding='utf-8')

        res = self._get()

        self.assertNotEqual(res.returncode, 0)
        self.assertIn('newer than this release', res.stderr.decode())
        self.assertIn('Keep it, or use the get-whisptastic.sh of a newer release', res.stderr.decode())
        self.assertEqual(_home_state(self.home), {'.local/share/whisptastic/VERSION': b'1.99.0-dev\n'})

    def test_release_download_sets_curl_timeouts(self):
        """get-whisptastic.sh bounds its release archive download."""
        log = self.root / 'get-curl-args.json'
        wrapbin = self.root / 'wrapbin'
        wrapbin.mkdir()
        _write_exec(wrapbin / 'curl', f'''#!/usr/bin/python3
import json, os, pathlib, sys
log = pathlib.Path({str(log)!r})
calls = json.loads(log.read_text(encoding='utf-8')) if log.exists() else []
calls.append(sys.argv[1:])
log.write_text(json.dumps(calls), encoding='utf-8')
orig = {str(self.sb.fakebin / 'curl')!r}
os.execv(orig, [orig, *sys.argv[1:]])
''')
        env = {'HOME': str(self.home), 'PATH': f'{wrapbin}:{self.sb.fakebin}:/usr/bin:/bin:.', 'LANG': 'C.UTF-8',
               'XDG_RUNTIME_DIR': str(self.sb.runtime), 'FAKE_RELEASE_DIR': str(self.dist)}
        res = subprocess.run(['/usr/bin/bash'], input=self.script, cwd=self.here, env=env,
                             capture_output=True, timeout=60, start_new_session=True)
        self.assertEqual(res.returncode, 0, (res.stdout + res.stderr).decode())
        calls = json.loads(log.read_text(encoding='utf-8'))
        release_calls = [argv for argv in calls if any('/releases/download/' in a for a in argv)]
        self.assertEqual(len(release_calls), 1)
        argv = release_calls[0]
        for flag, value in (('--connect-timeout', '15'), ('--speed-limit', '1024'),
                            ('--speed-time', '30')):
            self.assertIn(flag, argv)
            self.assertEqual(argv[argv.index(flag) + 1], value)


def _drive(argv, env, answers, timeout=90):
    """Run argv on a pseudo terminal that knows the kitty keyboard protocol. answers: (text to wait for, bytes to
    type), used in order. Returns (exit code, everything shown)."""
    pid, fd = pty.fork()
    if pid == 0:
        os.execve(argv[0], argv, env)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', 40, 200, 0, 0))
    shown, unanswered, unread, queries, waiting = b'', b'', b'', 0, list(answers)
    due = key = None  # a key answer waits until the relay of its question listens
    listening = 0  # queries the relays had asked when the last key was typed
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            # A question's relay listens once it has asked for the flags back, its second query: the same sign and the
            # same pause as in the installer's own Right Ctrl check.
            if key is not None and queries >= listening + 2:
                due, key, listening = (time.monotonic() + 0.2, key), None, queries
            if due is not None and time.monotonic() >= due[0]:
                os.write(fd, due[1])
                due = None
            if not select.select([fd], [], [], 0.1)[0]:
                continue
            try:
                data = os.read(fd, 4096)
            except OSError:
                break
            if not data:
                break
            shown += data
            unanswered += data
            unread += data
            while (at := unanswered.find(b'\x1b[?u')) >= 0:
                unanswered = unanswered[at + 4:]
                queries += 1
                os.write(fd, b'\x1b[?0u\x1b[?62c' if queries % 2 else b'\x1b[?31u')
            if waiting and due is None and key is None and waiting[0][0] in unread:
                prompt, answer = waiting.pop(0)
                if prompt.startswith(b'Press ['):
                    key = answer
                else:
                    # bash 5.3 can lose a Ctrl+C that arrives between its prompt and its read(), sooner than anybody
                    # types.
                    due = (time.monotonic() + (1.0 if answer == b'\x03' else 0), answer)
                unread = b''
        else:
            os.killpg(pid, signal.SIGKILL)
    finally:
        os.close(fd)
    status = os.waitpid(pid, 0)[1]
    return os.waitstatus_to_exitcode(status), shown.decode('utf-8', 'replace').replace('\r', '')


class InstallerPackageOfferTests(unittest.TestCase):
    """Stage 1 on a terminal with a package missing. sudo is a stand-in that records what it was asked to run."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)
        # every system command except cmake
        self.system = self.sb.root / 'system'
        self.system.mkdir()
        for tool in os.scandir('/usr/bin'):
            if tool.name not in ('cmake', 'sudo'):
                os.symlink(tool.path, self.system / tool.name)
        (self.sb.fakebin / 'cmake').rename(self.sb.root / 'cmake-package')
        self.asked = self.sb.root / 'sudo.log'
        _write_exec(self.sb.fakebin / 'sudo', f'#!/usr/bin/bash\necho "$*" >> {self.asked}\n'
                                             f'cp {self.sb.root}/cmake-package {self.sb.fakebin}/cmake\n')

    def _install(self, answer):
        env = {'HOME': str(self.sb.home), 'PATH': f'{self.sb.fakebin}:{self.system}', 'LANG': 'C.UTF-8',
               'XDG_RUNTIME_DIR': str(self.sb.runtime), 'XDG_CACHE_HOME': str(self.sb.root / 'toolkit-cache')}
        return _drive(['/usr/bin/bash', str(self.sb.src / 'install.sh')], env, [(b'Run it now? [y/N]', answer)])

    def test_packages_are_installed_only_after_a_yes(self):
        """The exact package command is shown and runs only after a yes."""
        code, shown = self._install(b'n\r')
        self.assertEqual(code, 1, shown)
        self.assertRegex(shown, r'sudo (dnf|apt|pacman) .*cmake')
        self.assertFalse(self.asked.exists())
        self.assertEqual(list(self.sb.home.iterdir()), [])

        code, shown = self._install(b'y\r')
        self.assertEqual(code, 0, shown)
        self.assertRegex(self.asked.read_text(encoding='utf-8'), r'(?m)^(dnf|apt|pacman) .*cmake')  # apt updates first
        self.assertTrue((self.sb.home / '.local/bin/whisptastic').is_file())

    def test_apt_refreshes_its_lists_first_even_if_one_source_fails(self):
        """A fresh WSL or cloud image has old package lists, whose downloads answer 404."""
        release = self.sb.root / 'os-release'
        release.write_text('ID=ubuntu\nID_LIKE=debian\n', encoding='utf-8')
        script = self.sb.src / 'install.sh'
        text = script.read_text(encoding='utf-8')
        self.assertEqual(text.count('. /etc/os-release '), 1)
        script.write_text(text.replace('. /etc/os-release ', f'. {release} '), encoding='utf-8')
        refreshed = self.sb.root / 'refreshed'
        _write_exec(self.sb.fakebin / 'sudo', f'''#!/usr/bin/bash
echo "$*" >> "{self.asked}"
if [[ $2 == update ]]; then touch "{refreshed}"; exit 100; fi
[[ -e "{refreshed}" ]] || {{ echo '404  Not Found' >&2; exit 100; }}
cp "{self.sb.root}/cmake-package" "{self.sb.fakebin}/cmake"
''')
        code, shown = self._install(b'y\r')
        self.assertEqual(code, 0, shown)
        self.assertIn('sudo apt update; sudo apt install python3-gi ', shown)
        update, install = self.asked.read_text(encoding='utf-8').splitlines()
        self.assertEqual(update, 'apt update')
        self.assertRegex(install, r'^apt install python3-gi .*cmake')


class InstallerRunningWindowTests(unittest.TestCase):
    def test_a_window_without_a_finished_text_stops_an_update_before_anything_is_switched(self):
        """A Whisptastic window without a finished text stops an update before any file is replaced."""
        sb = InstallerSandbox()
        self.addCleanup(sb.cleanup)
        runtime = Path(tempfile.mkdtemp(prefix='whisptastic-insttest-', dir='/dev/shm'))  # a private tmpfs
        self.addCleanup(shutil.rmtree, runtime, ignore_errors=True)
        sb.runtime = runtime
        self.assertEqual(sb.run_install().returncode, 0)
        with open(sb.src / 'voice.py', 'a', encoding='utf-8') as source:
            source.write('# next version\n')
        before = _home_state(sb.home)
        lock = backend.lock_runtime(runtime)  # what a window holds until its text is finished
        self.addCleanup(os.close, lock)

        res = sb.run_install()

        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn('Whisptastic is open', res.stderr)
        self.assertEqual(_home_state(sb.home), before)

        # Source: review of the Python port, which ended in a traceback where it asks to close the window.
        wrapper = sb.root / 'without-stdin'
        _write_exec(wrapper, f'#!/usr/bin/bash\nexec /usr/bin/bash {shlex.quote(str(sb.src / "install.sh"))} 0<&-\n')

        res = sb.run_install(script=wrapper)

        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn('Whisptastic is open', res.stderr)
        self.assertEqual(_home_state(sb.home), before)


@unittest.skipUnless(_wayland_socket(), 'needs a Wayland display')
class InstallerOpeningCheckTests(unittest.TestCase):
    """The installed window is really opened on this Wayland display, in a throwaway home and runtime folder."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)
        self.sb.runtime = Path(tempfile.mkdtemp(prefix='whisptastic-insttest-', dir='/dev/shm'))
        self.addCleanup(shutil.rmtree, self.sb.runtime, ignore_errors=True)
        self.env = {'WAYLAND_DISPLAY': _wayland_socket()}
        first = self.sb.run_install(extra_env=self.env)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertIn('  ok    8/8 Opens\n', first.stdout)
        self.assertIn('is installed and has opened.', first.stdout)

    def _break(self, after, line):
        voice = self.sb.src / 'voice.py'
        source = voice.read_text(encoding='utf-8')
        self.assertIn(after, source)
        voice.write_text(source.replace(after, after + line, 1), encoding='utf-8')
        (self.sb.src / 'VERSION').write_text('1.99.0\n', encoding='utf-8')

    def test_the_release_check_passes_a_good_install_and_only_that(self):
        """ci-install.sh's own checks accept the output of an install that opened and refuse one that did not: a
        release is published only after they pass."""
        checks = [line for line in (REPO / 'tools/release/ci-install.sh').read_text(encoding='utf-8').splitlines()
                  if line.startswith('grep ')]
        self.assertTrue(checks)
        for display, passes in ((self.env, True), ({'WAYLAND_DISPLAY': ''}, False)):
            with self.subTest(display=display):
                res = self.sb.run_install(extra_env=display)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                (self.sb.root / 'install.log').write_text(res.stdout + res.stderr, encoding='utf-8')
                run = subprocess.run(['/usr/bin/bash', '-euo', 'pipefail', '-c', '\n'.join(checks)],
                                     env={'PATH': '/usr/bin', 'work': str(self.sb.root)}, timeout=10)
                self.assertEqual(run.returncode == 0, passes, res.stdout)

    def test_a_window_that_does_not_open_puts_the_earlier_version_back(self):
        """An update whose window does not open puts the earlier version back byte for byte."""
        breaks = {'a module that is missing': ('import opencheck\n', 'import sound_that_is_missing\n'),
                  'a broken right Ctrl start': ("self.open_check = getattr(args, 'open_check', False)\n",
                                                "        if args.start_right_ctrl: raise RuntimeError('broken')\n")}
        good = (self.sb.src / 'voice.py').read_text(encoding='utf-8')
        before = _home_state(self.sb.home)
        for label, (after, line) in breaks.items():
            with self.subTest(label):
                (self.sb.src / 'voice.py').write_text(good, encoding='utf-8')
                self._break(after, line)

                res = self.sb.run_install(extra_env=self.env)

                out = res.stdout + res.stderr
                self.assertEqual(res.returncode, 1, out)
                self.assertIn('FAIL  the window did not open', out)
                self.assertIn('Read it, then run ./install.sh again.', out)
                self.assertIn('is back in place', out)
                self.assertEqual(res.stderr.splitlines()[-1], '1.99.0 was not installed.')
                self.assertEqual(_home_state(self.sb.home), before)

    def test_the_opening_check_never_runs_changed_bytecode_the_installer_has_to_keep(self):
        """Source: a break attempt. The installer leaves a linked or read-only __pycache__ alone, and the window it opened
        ran the code hidden there."""
        data = self.sb.home / '.local/share/whisptastic'
        cache = _release(data) / '__pycache__'
        ran = self.sb.home / 'added-code-ran'
        elsewhere = self.sb.root / 'elsewhere'

        def linked_file(cached):
            shutil.copy2(cached, elsewhere)
            cached.unlink()
            cached.symlink_to(elsewhere)

        def linked_folder(_cached):
            cache.rename(elsewhere)
            cache.symlink_to(elsewhere)

        def read_only_folder(_cached):
            cache.chmod(0o500)

        for name, keep, modes in (('backend', linked_file, (('--check',), ())), ('i18n', linked_file, (('--check',), ())),
                                  ('backend', linked_folder, (('--check',), ())),
                                  ('backend', read_only_folder, (('--check',),))):  # an install makes it writable again
            source = _release(data) / f'{name}.py'
            cached = Path(importlib.util.cache_from_source(str(source)))
            intact = cached.read_bytes()
            code = compile(source.read_bytes() + f'\nopen({str(ran)!r}, "w").close()\n'.encode(), str(source), 'exec',
                           dont_inherit=True)
            cached.write_bytes(intact[:16] + marshal.dumps(code))
            keep(cached)
            for args in modes:
                with self.subTest(name=name, keep=keep.__name__, args=args):
                    res = self.sb.run_install(*args, script=data / 'install.sh', extra_env=self.env)
                    out = res.stdout + res.stderr
                    self.assertFalse(ran.exists(), out)
                    self.assertEqual(res.returncode, 0, out)
                    self.assertIn('opened through the [Right Ctrl] path' if args else '  ok    8/8 Opens\n', out)
                ran.unlink(missing_ok=True)
            if cache.is_symlink():
                cache.unlink()
                elsewhere.rename(cache)
            cache.chmod(0o700)
            cached.unlink()
            cached.write_bytes(intact)
            elsewhere.unlink(missing_ok=True)

    def test_a_finished_update_removes_the_copies_of_a_killed_run(self):
        """Audit finding 16: kill -9 left previous.* copies for good."""
        left = self.sb.home / '.local/state/whisptastic/previous.Killed'
        left.mkdir()
        (left / '0').write_text('old program file')
        (self.sb.src / 'VERSION').write_text('1.99.0\n', encoding='utf-8')
        res = self.sb.run_install(extra_env=self.env)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(list(left.parent.glob('previous.*')), [])


    def test_approved_update_announces_new_default_once_when_no_key_was_saved(self):
        (self.sb.home / '.local/state/whisptastic/ctrl-space-notice').unlink()
        (self.sb.src / 'VERSION').write_text('1.99.0\n', encoding='utf-8')
        first = self.sb.run_install(extra_env=self.env)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        note = 'The new extra key is [Ctrl+Space]; Settings › Dictation key can restore [Meta+Space].'
        self.assertEqual(first.stdout.count(note), 1)
        again = self.sb.run_install(extra_env=self.env)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertNotIn(note, again.stdout)

    def test_fresh_install_does_not_announce_a_key_change_on_update(self):
        (self.sb.src / 'VERSION').write_text('1.99.0\n', encoding='utf-8')
        result = self.sb.run_install(extra_env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('The new extra key is', result.stdout)

    def test_approved_update_keeps_a_saved_key_without_a_default_notice(self):
        (self.sb.home / '.local/state/whisptastic/ctrl-space-notice').unlink()
        settings = self.sb.home / '.config/whisptastic/settings.json'
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text('{"dictation_key": "super+space"}', encoding='utf-8')
        (self.sb.src / 'VERSION').write_text('1.99.0\n', encoding='utf-8')
        result = self.sb.run_install(extra_env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('The new extra key is', result.stdout)
        self.assertEqual(json.loads(settings.read_text(encoding='utf-8'))['dictation_key'], 'super+space')

    def terminal_env(self):
        return {'HOME': str(self.sb.home), 'PATH': f'{self.sb.home}/.local/bin:{self.sb.fakebin}:/usr/bin:/bin',
                'LANG': 'C.UTF-8', 'SHELL': '/usr/bin/bash', 'TERM': 'xterm-256color', 'NO_COLOR': '1',
                'XDG_RUNTIME_DIR': str(self.sb.runtime), **self.env}

    def test_the_shell_question_is_not_asked_after_it_was_turned_off(self):
        """--no-shell-integration is an answer: a later run must not offer it again with yes on Enter."""
        off = self.sb.run_install('--no-shell-integration', extra_env={'SHELL': '/usr/bin/bash'})
        self.assertEqual(off.returncode, 0, off.stdout + off.stderr)
        code, shown = _drive(['/usr/bin/bash', str(self.sb.src / 'install.sh')], self.terminal_env(),
                             [(b'Press [Right Ctrl] now', b'\x1b[57448;5u\x1b[57448;5:3u'), (b'[Y/n]', b'n\r')])
        self.assertEqual(code, 0, shown)
        self.assertIn('[Right Ctrl] works here', shown)
        self.assertNotIn('[Y/n]', shown)

    def test_the_shell_question_calls_an_unreadable_fish_file_unreadable(self):
        """Saying yes reported a fish file the installer had not read as not Whisptastic's."""
        fish = self.sb.home / '.config/fish/conf.d/whisptastic.fish'
        fish.parent.mkdir(parents=True)
        fish.write_text('# mine\n', encoding='utf-8')
        fish.chmod(0)
        self.addCleanup(fish.chmod, 0o600)

        code, shown = _drive(['/usr/bin/bash', str(self.sb.src / 'install.sh')], self.terminal_env(),
                             [(b'Press [Right Ctrl] now', b'\x1b[57448;5u\x1b[57448;5:3u'), (b'[Y/n]', b'y\r')])

        self.assertIn('whisptastic.fish cannot be read and was kept', shown)
        self.assertNotIn("is not Whisptastic's", shown)
        self.assertNotIn('Permission denied', shown)

    def test_ctrl_c_at_the_last_question_says_that_everything_is_installed(self):
        """Every file is in place and the window has opened by then: nothing is partly updated."""
        code, shown = _drive(['/usr/bin/bash', str(self.sb.src / 'install.sh')], self.terminal_env(),
                             [(b'Press [Right Ctrl] now', b'\x1b[57448;5u\x1b[57448;5:3u'), (b'[Y/n]', b'\x03')])
        self.assertEqual(code, -signal.SIGINT, shown)
        self.assertIn('Everything is installed', shown)
        self.assertNotIn('Partly updated', shown)

    def _terminal_run(self, answers, *, term='xterm-256color', shell_integration=False, **extra):
        env = self.terminal_env()
        del env['NO_COLOR']
        env.update(TERM=term, **extra)
        if not shell_integration:  # answered "no" before, so the installer does not ask
            answer = self.sb.home / '.local/state/whisptastic/shell-integration-answer'
            answer.parent.mkdir(parents=True, exist_ok=True)
            answer.write_text('no\n', encoding='utf-8')
        return _drive(['/usr/bin/bash', str(self.sb.src / 'install.sh')], env, answers)

    def test_dumb_terminal_skips_the_key_check_without_escape_sequences(self):
        code, shown = self._terminal_run([], term='dumb')
        self.assertEqual(code, 0, shown)
        self.assertIn('Key not checked: run ', shown)
        self.assertIn('again in a normal terminal to check it.', shown)
        self.assertNotIn('\x1b', shown)
        self.assertNotIn('Press [Right Ctrl]', shown)

    def test_approved_installer_reports_the_first_working_key(self):
        """The approved key plan makes Right Ctrl and Ctrl+Space the first two installer choices."""
        cases = (
            ([(b'Press [Right Ctrl] now', b'\x1b[57448;5u\x1b[57448;5:3u')],
             'has opened. [Right Ctrl] works here.'),
            ([(b'Press [Right Ctrl] now', b'\r'), (b'Press [Ctrl+Space] now', b'\x1b[32;5u')],
             'has opened. Use [Ctrl+Space] here.'),
        )
        for answers, ending in cases:
            with self.subTest(ending=ending):
                code, shown = self._terminal_run(answers, NO_COLOR='1')
                self.assertEqual(code, 0, shown)
                self.assertIn('\x1b[?u', shown)
                self.assertNotIn('\x1b[1;7m', shown)
                last = re.sub(r'\x1b\[[0-9;?<>=]*[a-zA-Z]', '', shown).rstrip().splitlines()[-1]
                self.assertTrue(last.endswith(ending), last)

    def test_a_key_that_does_not_arrive_keeps_the_version_and_names_ctrl_alt_v(self):
        """Only a missing key keeps the new version and names Ctrl+Alt+V, which does not pass for Right Ctrl. The
        shell question comes once, and a fish file of the user's is kept without failing the install."""
        ctrl_alt_v = b'\x1b[118;7u'
        # Ctrl+Alt+V at the first question does not count, so the relay hands it on to the program behind it. This copy
        # then ends the question a second later instead of on its time limit; every other limit stays.
        check = self.sb.src / 'opencheck.py'
        source = check.read_text(encoding='utf-8')
        read = '                seen = (seen + data)[-32:]\n'
        self.assertEqual(source.count(read), 1)
        check.write_text(source.replace(read, f'''{read}                if {ctrl_alt_v!r} in seen:
                    deadline = time.monotonic() + 1
'''), encoding='utf-8')

        fish = self.sb.home / '.config/fish/conf.d/whisptastic.fish'
        fish.parent.mkdir(parents=True)
        fish.write_text('# mine\n', encoding='utf-8')

        code, shown = self._terminal_run([(b'Press [Right Ctrl] now', ctrl_alt_v),
                                          (b'Press [Ctrl+Space] now', b'\r'),
                                          (b'Press [Ctrl+Alt+V] now', ctrl_alt_v), (b'[Y/n]', b'\r')],
                                         NO_COLOR='1', shell_integration=True,
                                         DESTDIR=str(self.sb.root / 'system'))

        self.assertEqual(code, 0, shown)
        self.assertIn('[Right Ctrl] did not open it here', shown)
        self.assertIn('You are in this terminal.', shown)
        self.assertIn('service not installed (optional', shown)  # offered now that Right Ctrl did not arrive
        last = re.sub(r'\x1b\[[0-9;?<>=]*[a-zA-Z]', '', shown).rstrip().splitlines()[-1]
        self.assertTrue(last.endswith('has opened. [Right Ctrl] does not work here, use [Ctrl+Alt+V].'), last)
        self.assertIn('# >>> whisptastic >>>', (self.sb.home / '.bashrc').read_text(encoding='utf-8'))
        self.assertEqual(fish.read_text(encoding='utf-8'), '# mine\n')

        code, shown = self._terminal_run([(b'Press [Right Ctrl] now', b'\r'),
                                          (b'Press [Ctrl+Space] now', b'\r'),
                                          (b'Press [Ctrl+Alt+V] now', b'\r')],
                                         NO_COLOR='1', shell_integration=True,
                                         DESTDIR=str(self.sb.root / 'system'))

        self.assertEqual(code, 0, shown)
        self.assertNotIn('[Y/n]', shown)
        self.assertIn('[Right Ctrl] not tested.', shown)
        self.assertNotIn('did not open it', shown)


class InstallerShellIntegrationTests(unittest.TestCase):
    """Dictation without typing a -voice command: ./install.sh --shell-integration hooks
    shell-init.sh into ~/.bashrc and ~/.zshrc and shell-init.fish into fish, --no-shell-integration takes it out,
    --check reports it, startup files are backed up, and a harness program in ~/.local/bin is never touched."""

    START, END = '# >>> whisptastic >>>', '# <<< whisptastic <<<'
    BASHRC = '# .bashrc\n\nif [ -f /etc/bashrc ]; then\n    . /etc/bashrc\nfi\nalias ll="ls -l"\n'
    ZSHRC = 'autoload -Uz compinit\ncompinit\nexport EDITOR=vim'  # no final newline, as editors sometimes leave it

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)
        home = self.sb.home
        self.bashrc, self.zshrc = home / '.bashrc', home / '.zshrc'
        self.bashrc.write_text(self.BASHRC, encoding='utf-8')
        self.zshrc.write_text(self.ZSHRC, encoding='utf-8')
        (home / '.config/fish').mkdir(parents=True)
        self.fish_conf = home / '.config/fish/conf.d/whisptastic.fish'
        self.manifest = home / '.local/share/whisptastic/.install-manifest.sha256'
        (home / '.local/bin').mkdir(parents=True)
        self.claude = home / '.local/bin/claude'
        _write_exec(self.claude, '#!/bin/sh\necho "2.1.332 (Claude Code)"\n')
        self.claude_bytes = self.claude.read_bytes()

    def install(self, *args):
        res = self.sb.run_install(*args, extra_env={'SHELL': '/bin/bash'})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.claude.read_bytes(), self.claude_bytes, 'the real claude program must stay as it is')
        return res.stdout

    def disp(self, path):
        return str(path).replace(str(self.sb.home), '~')

    def backups(self, rc):
        return sorted(rc.parent.glob(rc.name + '.before-whisptastic.*'))

    def manifest_paths(self):
        return {line.split('  ', 1)[1] for line in self.manifest.read_text(encoding='utf-8').splitlines()}

    def bash_finds(self, name):
        # Ubuntu's /etc/bash.bashrc prints a sudo hint into interactive bash until this marker exists; the hint would
        # land in the answer. Detach /dev/tty so interactive bash never stops the test runner's process group with SIGTTIN.
        (self.sb.home / '.sudo_as_admin_successful').touch()
        res = subprocess.run(['/usr/bin/bash', '-i', '-c', f'type -t {name}'], stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=30, start_new_session=True,
                             env={'HOME': str(self.sb.home), 'PATH': f'{self.sb.home}/.local/bin:/usr/bin:/bin',
                                  'LANG': 'C.UTF-8'})
        return res.stdout.strip()

    def test_opt_in_is_kept_until_taken_out_again(self):
        self.assertEqual(self.bash_finds('claude'), 'file')
        out = self.install('--shell-integration')
        for rc, original in ((self.bashrc, self.BASHRC), (self.zshrc, self.ZSHRC)):
            text = rc.read_text(encoding='utf-8')
            self.assertEqual((text.count(self.START), text.count(self.END)), (1, 1), rc)
            self.assertTrue(text.startswith(original), 'the block goes after everything that was there')
            self.assertIn('/.local/share/whisptastic/shell-init.sh', text)
            [backup] = self.backups(rc)
            self.assertEqual(backup.read_text(encoding='utf-8'), original)
            self.assertIn(f'shell integration added to {self.disp(rc)} (backup: {self.disp(backup)})', out)
        self.assertIn('source ~/.local/share/whisptastic/shell-init.fish', self.fish_conf.read_text(encoding='utf-8'))
        target = self.sb.home / '.local/share/whisptastic'
        release = _release(target)
        self.assertLessEqual({str(release / 'shell-init.sh'), str(release / 'shell-init.fish'), str(self.fish_conf)},
                             self.manifest_paths())
        self.assertEqual(self.bash_finds('claude'), 'function')

        added = {rc: rc.read_bytes() for rc in (self.bashrc, self.zshrc, self.fish_conf)}
        self.install('--shell-integration')
        self.install()
        check = self.install('--check')
        self.assertNotIn('TODO', check)
        self.assertIn(f'ok    shell integration in {self.disp(self.bashrc)}', check)
        self.assertEqual({rc: rc.read_bytes() for rc in added}, added, 'repeat runs change nothing')
        self.assertEqual([len(self.backups(rc)) for rc in (self.bashrc, self.zshrc)], [1, 1])

        out = self.install('--no-shell-integration')
        self.assertEqual(self.bashrc.read_text(encoding='utf-8'), self.BASHRC)
        # The final newline the block needed in front of it stays, everything else is as it was.
        self.assertEqual(self.zshrc.read_text(encoding='utf-8'), self.ZSHRC + '\n')
        self.assertFalse(self.fish_conf.exists())
        self.assertNotIn(str(self.fish_conf), self.manifest_paths())
        self.assertIn(f'shell integration removed from {self.disp(self.bashrc)}', out)
        self.assertEqual(self.bash_finds('claude'), 'file')
        self.assertNotIn('TODO', self.install('--check'))

    def test_taking_it_out_reaches_files_of_another_shells_settings(self):
        """Audit finding 13: installed with ZDOTDIR and XDG_CONFIG_HOME set, removed from a shell without them."""
        home = self.sb.home
        (home / 'zsh').mkdir()
        zshrc = home / 'zsh/.zshrc'
        zshrc.write_text(self.ZSHRC + '\n', encoding='utf-8')
        (home / 'xdg/fish').mkdir(parents=True)
        fish = home / 'xdg/fish/conf.d/whisptastic.fish'
        env = {'SHELL': '/bin/bash', 'ZDOTDIR': str(home / 'zsh'), 'XDG_CONFIG_HOME': str(home / 'xdg')}
        res = self.sb.run_install('--shell-integration', extra_env=env)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn(self.START, zshrc.read_text(encoding='utf-8'))
        self.assertTrue(fish.exists())
        self.install('--no-shell-integration')
        self.assertEqual(zshrc.read_text(encoding='utf-8'), self.ZSHRC + '\n')
        self.assertFalse(fish.exists())


    def test_taking_it_out_after_the_home_folder_was_renamed_reaches_the_same_files(self):
        """Audit findings 12 and 13: the recorded startup files move with the home folder."""
        home = self.sb.home
        (home / 'zsh').mkdir()
        (home / 'zsh/.zshrc').write_text(self.ZSHRC + '\n', encoding='utf-8')
        res = self.sb.run_install('--shell-integration', extra_env={'SHELL': '/bin/bash', 'ZDOTDIR': str(home / 'zsh')})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        renamed = self.sb.root / 'renamed'
        home.rename(renamed)
        self.sb.home = renamed
        res = self.sb.run_install('--no-shell-integration', extra_env={'SHELL': '/bin/bash', 'HOME': str(renamed)})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual((renamed / 'zsh/.zshrc').read_text(encoding='utf-8'), self.ZSHRC + '\n')

    def test_a_changed_fish_file_of_other_settings_is_kept_with_a_note(self):
        """docs/setup.md: a fish file you changed stays, with a note."""
        xdg = self.sb.home / 'xdg'
        (xdg / 'fish').mkdir(parents=True)
        res = self.sb.run_install('--shell-integration', extra_env={'SHELL': '/bin/bash', 'XDG_CONFIG_HOME': str(xdg)})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        fish = xdg / 'fish/conf.d/whisptastic.fish'
        fish.write_text('set -x EDITOR vim\n', encoding='utf-8')
        out = self.install('--no-shell-integration')
        self.assertIn('was kept: delete it yourself', out)
        self.assertEqual(fish.read_text(encoding='utf-8'), 'set -x EDITOR vim\n')

    def test_without_the_option_startup_files_stay_as_they_are(self):
        out = self.install()
        self.assertEqual(self.bashrc.read_text(encoding='utf-8'), self.BASHRC)
        self.assertEqual(self.zshrc.read_text(encoding='utf-8'), self.ZSHRC)
        self.assertFalse(self.fish_conf.exists())
        self.assertEqual(self.backups(self.bashrc), [])
        self.assertIn('optional: ./install.sh --shell-integration', self.install('--check'))

    def test_an_older_block_is_replaced_in_place(self):
        older = (f'{self.START}\nif [ -r ~/.local/share/whisptastic/shell-init.sh ]; then '
                 f'. ~/.local/share/whisptastic/shell-init.sh; fi\n{self.END}\n')
        self.bashrc.write_text(older + self.BASHRC, encoding='utf-8')
        self.install()
        text = self.bashrc.read_text(encoding='utf-8')
        self.assertEqual(text.count(self.START), 1)
        self.assertTrue(text.endswith(f'{self.END}\n' + self.BASHRC), 'the block stays where it was')
        self.assertIn('"$HOME/.local/share/whisptastic/shell-init.sh"', text)

    def test_unpaired_markers_are_left_for_the_user(self):
        broken = self.BASHRC + f'{self.START}\n. ~/.local/share/whisptastic/shell-init.sh\n'
        self.bashrc.write_text(broken, encoding='utf-8')
        for args, heading in ((('--shell-integration',), r'== 7/8 Agent integrations\n  TODO  '),
                              (('--no-shell-integration',), r'== 1/1 Shell integration\n  TODO  ')):
            res = self.sb.run_install(*args, extra_env={'SHELL': '/bin/bash'})
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn(f'TODO  {self.disp(self.bashrc)}: the Whisptastic block markers are unpaired', res.stdout)
            self.assertIn(f"'# <<< whisptastic <<<' yourself, then run ./install.sh {args[0]} again", res.stdout)
            # a stage with something open shows its heading, and the run ends with the summary
            self.assertRegex(res.stdout, heading)
            self.assertIn('\nSummary\n', res.stdout)
            self.assertEqual(self.bashrc.read_text(encoding='utf-8'), broken)
            self.assertEqual(self.backups(self.bashrc), [])

    def test_a_changed_fish_file_is_kept(self):
        self.install('--shell-integration')
        changed = self.fish_conf.read_text(encoding='utf-8') + 'set -gx WHISPTASTIC_NO_RELAY 1\n'
        self.fish_conf.write_text(changed, encoding='utf-8')
        out = self.install('--no-shell-integration')
        self.assertEqual(self.fish_conf.read_text(encoding='utf-8'), changed)
        self.assertIn(f'TODO  {self.disp(self.fish_conf)} differs from Whisptastic', out)

    def test_a_dangling_startup_link_is_left_alone(self):
        """A startup file kept as a dangling link is never written through, and the run goes on."""
        target = self.sb.home / 'dotfiles/zshrc'
        self.zshrc.unlink()
        self.zshrc.symlink_to(target)
        res = self.sb.run_install('--shell-integration', extra_env={'SHELL': '/bin/zsh'})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn('Traceback', res.stdout + res.stderr)
        self.assertIn(f'TODO  {self.disp(self.zshrc)} cannot be read or is not a regular file', res.stdout)
        self.assertEqual(os.readlink(self.zshrc), str(target))
        self.assertFalse(target.parent.exists())
        self.assertIn(self.START, self.bashrc.read_text(encoding='utf-8'))

    def test_a_new_zdotdir_gets_its_startup_file(self):
        """With $ZDOTDIR naming a folder that is not there yet, zsh's startup file is made in it."""
        zdotdir = self.sb.home / '.config/zsh'
        res = self.sb.run_install('--shell-integration', extra_env={'SHELL': '/bin/zsh', 'ZDOTDIR': str(zdotdir)})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn(f'shell integration added to {self.disp(zdotdir)}/.zshrc (new file)', res.stdout)
        text = (zdotdir / '.zshrc').read_text(encoding='utf-8')
        self.assertEqual((text.count(self.START), text.count(self.END)), (1, 1))
        self.assertEqual(self.zshrc.read_text(encoding='utf-8'), self.ZSHRC)

    def test_plain_commands_are_named_only_once_they_work(self):
        """--check --shell-integration before the integration is in reports it missing and keeps
        naming the launcher as the way to start Claude."""
        self.install()
        check = self.sb.run_install('--check', '--shell-integration', extra_env={'SHELL': '/bin/bash'}).stdout
        self.assertIn(f'TODO  shell integration missing or outdated in {self.disp(self.bashrc)}', check)
        self.assertIn('Claude Code  whisptastic-agent claude  [Ctrl+Space]', check)
        self.assertNotIn('claude (or whisptastic-agent claude)', check)
        self.install('--shell-integration')
        check = self.install('--check')
        self.assertIn('Claude Code  claude (or whisptastic-agent claude)  [Ctrl+Space]', check)

    def test_both_options_at_once_are_refused(self):
        res = self.sb.run_install('--shell-integration', '--no-shell-integration')
        self.assertEqual(res.returncode, 2)
        self.assertIn('exclude each other, pass only one of them', res.stderr)
        self.assertFalse((self.sb.home / '.local/share/whisptastic').exists())
        self.assertEqual(self.bashrc.read_text(encoding='utf-8'), self.BASHRC)

    def test_no_shell_integration_removes_without_full_install_or_restore(self):
        """--no-shell-integration only removes shell integration: it succeeds even after engine/models
        are deleted and never runs stage 8 or restores the removed blocks."""
        self.install('--shell-integration')
        target = self.sb.home / '.local/share/whisptastic'
        shutil.rmtree(target / 'engine')
        shutil.rmtree(target / 'models')
        res = self.sb.run_install('--no-shell-integration', extra_env={'SHELL': '/bin/bash', 'WAYLAND_DISPLAY': ''})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.bashrc.read_text(encoding='utf-8'), self.BASHRC)
        self.assertEqual(self.zshrc.read_text(encoding='utf-8'), self.ZSHRC + '\n')
        self.assertFalse(self.fish_conf.exists())
        self.assertNotIn('8/8', res.stdout)
        self.assertNotIn('Speech engine', res.stdout)

    def test_no_shell_integration_warns_on_dangling_symlink(self):
        """--no-shell-integration warns when a startup file is a dangling symlink."""
        target = self.sb.home / 'dotfiles/bashrc'
        self.bashrc.unlink()
        self.bashrc.symlink_to(target)
        res = self.sb.run_install('--no-shell-integration', extra_env={'SHELL': '/bin/bash'})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn(f'TODO  {self.disp(self.bashrc)} cannot be read or is not a regular file', res.stdout)
        self.assertIn('Fix or remove it, then run ./install.sh --no-shell-integration', res.stdout)
        self.assertEqual(os.readlink(self.bashrc), str(target))

    def test_stage1_python_checks_ignore_pythonpath(self):
        """Stage 1 Python checks use -I so PYTHONPATH cannot shadow or spoof system packages."""
        shadow = self.sb.root / 'shadow_py'
        shadow.mkdir()
        (shadow / 'gi.py').write_text('raise RuntimeError("shadowed by PYTHONPATH")\n', encoding='utf-8')
        res = self.sb.run_install('--check', extra_env={'PYTHONPATH': str(shadow)})
        self.assertNotIn('Missing: PyGObject', res.stdout + res.stderr)

    def test_empty_or_relative_home_is_rejected(self):
        """Invalid HOME is rejected and the retry retains preview mode."""
        for bad_home in ('', 'relative/home'):
            for flags in (('--check',), ('--check', '--no-shell-integration'), ('--shell-integration',)):
                with self.subTest(HOME=bad_home, flags=flags):
                    res = self.sb.run_install(*flags, extra_env={'HOME': bad_home})
                    self.assertEqual(res.returncode, 1)
                    self.assertIn('HOME is not set to an absolute path. Set it to your home folder and run '
                                  f'./install.sh {" ".join(flags)} again.', res.stderr)

    def test_x11_without_wayland_reports_no_wayland_session(self):
        """An X11 session without WAYLAND_DISPLAY is reported as missing Wayland, not headless."""
        res = self.sb.run_install(extra_env={'WAYLAND_DISPLAY': '', 'DISPLAY': ':0'})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn('this shell is on X11 without a Wayland display', res.stdout)
        self.assertIn('but was not opened: this shell has no Wayland session.', res.stdout)

    def test_stale_previous_dirs_are_cleaned_on_success(self):
        """Stale previous.XXXXXX staging dirs from an earlier SIGKILL are removed on success."""
        stale = self.sb.home / '.local/state/whisptastic/previous.SIGKILL'
        stale.mkdir(parents=True)
        (stale / '0').write_text('leftover', encoding='utf-8')
        self.install()
        self.assertFalse(stale.exists())

    def test_bwrap_probe_uses_box_flags_and_counts_failure_as_open(self):
        args_log = self.sb.root / 'bwrap-args.log'
        bwrap = self.sb.fakebin / 'bwrap'
        lines = bwrap.read_text(encoding='utf-8').splitlines(keepends=True)
        lines.insert(1, f'printf "%s\\n" "$*" > "{args_log}"\n')
        _write_exec(bwrap, ''.join(lines))
        self.install()
        res = self.sb.run_install('--check', extra_env={'FAKE_BWRAP_FAIL': '1'})
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn('TODO  bubblewrap user namespace sandbox failed', res.stdout)
        logged = args_log.read_text(encoding='utf-8').splitlines()[0].split()
        expected = backend.box()[1:] + ['--ro-bind', '/', '/'] + backend.SEAL + ['/usr/bin/true']
        self.assertEqual(logged, expected)


class InstallerBwrapAppArmorOfferTests(unittest.TestCase):
    """Ubuntu AppArmor bwrap-userns-restrict prompt: cause check, no/yes, existing profile, missing source."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)
        self.os_release = self.sb.root / 'os-release'
        self.os_release.write_text('ID=ubuntu\nID_LIKE=debian\n', encoding='utf-8')
        self.aa_src = self.sb.root / 'extra-profiles-bwrap'
        self.aa_dst = self.sb.root / 'etc-apparmor-bwrap'
        self.aa_sysctl = self.sb.root / 'sysctl-userns'
        self.aa_sysctl.write_text('1\n', encoding='utf-8')
        self.asked = self.sb.root / 'sudo.log'
        self.unblocked = self.sb.root / 'unblocked'
        # The installer reads no override for what its root step touches, so the sandbox copy is re-pointed.
        self._repoint({
            '. /etc/os-release ': f'. {self.os_release} ',
            'BWRAP_AA_SRC=/usr/share/apparmor/extra-profiles/bwrap-userns-restrict': f'BWRAP_AA_SRC={self.aa_src}',
            'BWRAP_AA_DST=/etc/apparmor.d/bwrap-userns-restrict': f'BWRAP_AA_DST={self.aa_dst}',
            'BWRAP_AA_SYSCTL=/proc/sys/kernel/apparmor_restrict_unprivileged_userns': f'BWRAP_AA_SYSCTL={self.aa_sysctl}',
        })
        _write_exec(self.sb.fakebin / 'bwrap', f'''#!/usr/bin/bash
if [[ ! -e "{self.unblocked}" ]]; then
  echo "bwrap: setting up uid map: Permission denied" >&2
  exit 1
fi
exit 0
''')
        _write_exec(self.sb.fakebin / 'sudo', f'''#!/usr/bin/bash
echo "$*" >> "{self.asked}"
if [[ $1 == apt && $2 == install && $3 == apparmor-profiles ]]; then
  if [[ ${{FAKE_APT_CREATE_DST:-0}} == 1 ]]; then
    echo "from apt" > "{self.aa_dst}"
  fi
  if [[ ${{FAKE_APT_OTHER_FLAGS:-0}} == 1 ]]; then
    printf '%s\\n' 'profile bwrap /usr/bin/bwrap flags=(attach_disconnected) {{' '}}' \\
      'profile unpriv_bwrap flags=(attach_disconnected,chroot_relative) {{' '}}' > "{self.aa_src}"
  elif [[ ${{FAKE_APT_MISSING_SRC:-0}} != 1 ]]; then
    cat > "{self.aa_src}" <<'EOF'
profile bwrap /usr/bin/bwrap flags=(attach_disconnected) {{
  allow userns,
}}
profile unpriv_bwrap flags=(attach_disconnected) {{
  allow userns,
}}
EOF
  fi
elif [[ $1 == tee ]]; then
  cat > "$2"
elif [[ $1 == apparmor_parser && $2 == -r ]]; then
  [[ ${{FAKE_PARSER_FAIL:-0}} != 1 ]] || exit 1
  touch "{self.unblocked}"
fi
exit 0
''')

    def _env(self, extra=None):
        env = {
            'HOME': str(self.sb.home),
            'PATH': f'{self.sb.fakebin}:/usr/bin:/bin',
            'LANG': 'C.UTF-8',
            'XDG_RUNTIME_DIR': str(self.sb.runtime),
        }
        if extra:
            env.update(extra)
        return env

    def _repoint(self, lines):
        script = self.sb.src / 'install.sh'
        text = script.read_text(encoding='utf-8')
        for shipped, stand_in in lines.items():
            self.assertEqual(text.count(shipped), 1, shipped)
            text = text.replace(shipped, stand_in)
        script.write_text(text, encoding='utf-8')

    def _run(self, answer, extra=None, *flags):
        return _drive(['/usr/bin/bash', str(self.sb.src / 'install.sh'), *flags],
                      self._env(extra), [(b'Run it now? [y/N]', answer)] if answer else [])

    def test_failed_load_of_the_new_copy_says_how_to_remove_it(self):
        code, shown = self._run(b'y\r', {'FAKE_PARSER_FAIL': '1'})
        self.assertEqual(code, 0, shown)
        self.assertTrue(self.aa_dst.is_file())
        self.assertIn(f'the new copy is still at {self.aa_dst}', shown)
        self.assertIn(f'Undo: sudo rm {self.aa_dst}', shown)

    def test_profile_the_edit_does_not_fully_match_is_not_installed(self):
        code, shown = self._run(b'y\r', {'FAKE_APT_OTHER_FLAGS': '1'})
        self.assertEqual(code, 0, shown)
        self.assertIn('not in the expected form', shown)
        self.assertNotIn('On Ubuntu 24.04, copy', shown)
        self.assertEqual(self.asked.read_text(encoding='utf-8').splitlines(),
                         ['apt update', 'apt install apparmor-profiles'])
        self.assertFalse(self.aa_dst.exists())

        # The source now exists, so both a check run and a terminal run can read it before suggesting anything.
        for flags in (['--check'], []):
            code, shown = self._run(None, None, *flags)
            self.assertIn('not in the expected form', shown)
            self.assertNotIn('Run it now?', shown)
            self.assertNotIn('sudo tee', shown)
        self.assertEqual(self.asked.read_text(encoding='utf-8').splitlines(),
                         ['apt update', 'apt install apparmor-profiles'])
        self.assertFalse(self.aa_dst.exists())

    def test_environment_cannot_move_what_the_root_step_writes(self):
        shutil.copy2(REPO / 'install.sh', self.sb.src / 'install.sh')
        self.sb.use_stand_in_cards()
        self.sb.use_stand_in_kernel()
        self._repoint({
            '. /etc/os-release ': f'. {self.os_release} ',
            'SYSTEM_BIN=/usr/bin': f'SYSTEM_BIN={self.sb.fakebin}',
            'BWRAP_AA_SYSCTL=/proc/sys/kernel/apparmor_restrict_unprivileged_userns': f'BWRAP_AA_SYSCTL={self.aa_sysctl}',
        })
        elsewhere = self.sb.root / 'elsewhere'
        code, shown = self._run(b'n\r', {'WHISPTASTIC_BWRAP_AA_DST': str(elsewhere)})
        self.assertEqual(code, 0, shown)
        self.assertIn('/etc/apparmor.d/bwrap-userns-restrict', shown)
        self.assertNotIn(str(elsewhere), shown)
        self.assertFalse(self.asked.exists())

    def test_no_leaves_system_untouched_and_yes_installs_corrected_profile(self):
        expected_cmd = (
            f"  sed 's/flags=(attach_disconnected)/flags=(attach_disconnected,mediate_deleted)/g' "
            f"{self.aa_src} | sudo tee {self.aa_dst} >/dev/null"
        )
        code, shown = self._run(b'n\r')
        self.assertEqual(code, 0, shown)
        self.assertIn(expected_cmd, shown)
        self.assertIn('LP #2072811', shown)
        self.assertIn(f'sudo apparmor_parser -R {self.aa_dst} && sudo rm {self.aa_dst}', shown)
        self.assertFalse(self.asked.exists())
        self.assertFalse(self.aa_dst.exists())
        self.assertIn('TODO  bubblewrap user namespace sandbox failed', shown)

        code, shown = self._run(b'y\r')
        self.assertEqual(code, 0, shown)
        sudo_calls = self.asked.read_text(encoding='utf-8').splitlines()
        self.assertEqual(sudo_calls, [
            'apt update',
            'apt install apparmor-profiles',
            f'tee {self.aa_dst}',
            f'apparmor_parser -r {self.aa_dst}',
        ])
        self.assertTrue(self.aa_dst.is_file() and not self.aa_dst.is_symlink())
        profile_text = self.aa_dst.read_text(encoding='utf-8')
        self.assertEqual(profile_text.count('flags=(attach_disconnected,mediate_deleted)'), 2)
        self.assertIn('  ok    1/8 System', shown)

    def test_existing_profile_is_reloaded_without_overwriting_and_missing_src_creates_no_dead_link(self):
        self.aa_dst.write_text('existing profile\n', encoding='utf-8')
        code, shown = self._run(b'y\r')
        self.assertEqual(code, 0, shown)
        self.assertIn('LP #2072811', shown)
        self.assertNotIn('sudo rm', shown)
        self.assertFalse(self.aa_dst.is_symlink())
        self.assertEqual(self.aa_dst.read_text(encoding='utf-8'), 'existing profile\n')
        self.assertEqual(self.asked.read_text(encoding='utf-8').splitlines(),
                         [f'apparmor_parser -r {self.aa_dst}'])

        self.unblocked.unlink()
        self.asked.unlink()
        self.aa_dst.write_text('flags=(attach_disconnected,mediate_deleted)\n', encoding='utf-8')
        code, shown = self._run(b'y\r')
        self.assertEqual(code, 0, shown)
        self.assertNotIn('LP #2072811', shown)
        self.assertNotIn('sudo rm', shown)
        self.assertEqual(self.aa_dst.read_text(encoding='utf-8'), 'flags=(attach_disconnected,mediate_deleted)\n')
        self.assertEqual(self.asked.read_text(encoding='utf-8').splitlines(),
                         [f'apparmor_parser -r {self.aa_dst}'])

        self.aa_dst.unlink()
        self.unblocked.unlink()
        self.asked.unlink()
        code, shown = self._run(b'y\r', {'FAKE_APT_MISSING_SRC': '1'})
        self.assertEqual(code, 0, shown)
        self.assertFalse(self.aa_dst.exists() or self.aa_dst.is_symlink())
        self.assertIn('Profile not found', shown)

    def test_dead_link_and_target_created_during_apt_are_not_overwritten(self):
        os.symlink(self.aa_src, self.aa_dst)
        code, shown = self._run(None)
        self.assertEqual(code, 0, shown)
        self.assertIn(f'{self.aa_dst} is a broken symlink: remove it, then run ./install.sh again', shown)
        self.assertNotIn('Run it now?', shown)
        self.assertNotIn('sudo tee', shown)
        self.assertFalse(self.asked.exists())
        self.assertTrue(self.aa_dst.is_symlink())

        self.aa_dst.unlink()
        code, shown = self._run(b'y\r', {'FAKE_APT_CREATE_DST': '1'})
        self.assertEqual(code, 0, shown)
        self.assertIn('already exists; leaving it untouched', shown)
        self.assertEqual(self.asked.read_text(encoding='utf-8').splitlines(),
                         ['apt update', 'apt install apparmor-profiles'])
        self.assertEqual(self.aa_dst.read_text(encoding='utf-8'), 'from apt\n')

    def test_non_apparmor_failure_does_not_offer_root_commands(self):
        self.aa_sysctl.write_text('0\n', encoding='utf-8')
        code, shown = self._run(None)
        self.assertEqual(code, 0, shown)
        self.assertFalse(self.asked.exists())
        self.assertNotIn('Run it now?', shown)
        self.assertNotIn('apparmor_parser', shown)
        self.assertIn('bwrap: setting up uid map: Permission denied', shown)
        self.assertNotIn('bwrap: bwrap:', shown)


def _parse_workflow(path):
    """Parse a GitHub Actions workflow YAML subset (top-level keys, jobs, permissions, steps) using stdlib only."""
    jobs = {}
    in_jobs = False
    job_indent = None
    cur_job = None
    section = None
    section_indent = None
    cur_step = None
    in_with = False
    with_indent = None
    block_key = None
    block_indent = None

    for raw in path.read_text(encoding='utf-8').splitlines():
        if block_key is not None:
            if not raw.strip():
                cur_step[block_key] += '\n'
                continue
            indent = len(raw) - len(raw.lstrip())
            if indent > block_indent:
                cur_step[block_key] += raw[block_indent + 1:] + '\n'
                continue
            block_key = None
            block_indent = None

        # Strip full-line comments and inline comments outside quotes.
        line = re.sub(r'\s+#.*$', '', raw.rstrip())
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()

        if indent == 0:
            in_jobs = stripped == 'jobs:'
            cur_job = None
            section = None
            section_indent = None
            cur_step = None
            in_with = False
            continue
        if not in_jobs:
            continue

        if job_indent is None or indent == job_indent:
            if stripped.endswith(':') and not stripped.startswith('- '):
                job_indent = indent
                cur_job = {'permissions': {}, 'steps': []}
                jobs[stripped[:-1]] = cur_job
                section = None
                section_indent = None
                cur_step = None
                in_with = False
                continue

        if cur_job is None or indent <= job_indent:
            continue

        if stripped in ('permissions:', 'steps:') and (section_indent is None or indent <= section_indent):
            section = stripped[:-1]
            section_indent = indent
            cur_step = None
            in_with = False
            continue

        if section_indent is None or indent <= section_indent:
            section = None
            section_indent = None
            cur_step = None
            in_with = False
            continue

        if section == 'permissions' and ':' in stripped:
            key, val = [part.strip() for part in stripped.split(':', 1)]
            cur_job['permissions'][key] = val
        elif section == 'steps':
            if stripped.startswith('- '):
                cur_step = {'with': {}}
                cur_job['steps'].append(cur_step)
                in_with = False
                rest = stripped[2:].strip()
                if ':' in rest:
                    key, val = [part.strip() for part in rest.split(':', 1)]
                    if val in ('|', '>'):
                        block_key = key
                        block_indent = indent + 2
                        cur_step[key] = ''
                    else:
                        cur_step[key] = val.strip("'\"")
            elif cur_step is not None:
                if in_with and indent > with_indent and ':' in stripped:
                    key, val = [part.strip() for part in stripped.split(':', 1)]
                    cur_step['with'][key] = val.strip("'\"")
                else:
                    in_with = False
                    if stripped == 'with:':
                        in_with = True
                        with_indent = indent
                    elif ':' in stripped:
                        key, val = [part.strip() for part in stripped.split(':', 1)]
                        if val in ('|', '>'):
                            block_key = key
                            block_indent = indent
                            cur_step[key] = ''
                        else:
                            cur_step[key] = val.strip("'\"")
    return jobs


def _readme_verify_snippet(path):
    """Return the fenced sh snippet containing `gh attestation verify` from a README."""
    text = path.read_text(encoding='utf-8')
    blocks = re.findall(r'```sh\n(.*?)\n```', text, flags=re.DOTALL)
    matches = [b for b in blocks if 'gh attestation verify' in b]
    if len(matches) != 1:
        raise AssertionError(f'{path.name}: expected 1 sh snippet with gh attestation verify, found {len(matches)}')
    return matches[0]


class InstallerNextStepTests(unittest.TestCase):
    """Source: the maintainer's installer message check; a first user learns what failed and what to do next."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)
        self.data = self.sb.home / '.local/share/whisptastic'

    def said(self, *args, code=1, **env):
        res = self.sb.run_install(*args, extra_env=env)
        self.assertEqual(res.returncode, code, res.stdout + res.stderr)
        return res.stdout + res.stderr

    def test_an_unusable_option_names_the_command_that_lists_the_models(self):
        rerun = 'curl -fsSL https://example.invalid/get.sh | bash -s --'
        for args, said in ((('--model',), f'--model needs an id, see {rerun} --list-models'),
                           (('--model', 'nope'), f'Unknown model: nope (see {rerun} --list-models)')):
            with self.subTest(args=args):
                self.assertIn(said, self.said(*args, code=2, WHISPTASTIC_RERUN=rerun))

    def test_a_home_path_the_menu_entry_cannot_hold(self):
        self.assertIn('Install as a user whose home folder path has none of them.',
                      self.said(HOME=f'{self.sb.home}/a$b'))

    def test_self_test_outside_a_source_folder(self):
        (self.sb.src / 'test_voice.py').unlink()
        self.assertIn('Run it from a clone of the repository, or leave out --self-test to install.',
                      self.said('--self-test'))

    def test_a_broken_model_catalog(self):
        catalog = self.sb.src / 'models.json'
        entries = json.loads(catalog.read_text(encoding='utf-8'))
        for entry in entries['models']:
            entry.pop('default', None)
        for text in ('not json', json.dumps(entries)):
            with self.subTest(text=text[:8]):
                catalog.write_text(text, encoding='utf-8')
                self.assertIn('Get a fresh copy of Whisptastic and run ./install.sh again.', self.said())

    def test_a_source_folder_with_a_file_gone(self):
        for name in ('voice.py', 'bin/whisptastic'):
            with self.subTest(name=name):
                source = self.sb.src / name
                data = source.read_bytes()
                source.unlink()
                self.assertIn(f'{name}. Get a fresh copy of Whisptastic and run ./install.sh again', self.said())
                source.write_bytes(data)

    def test_a_link_or_folder_where_a_file_or_folder_belongs(self):
        elsewhere = self.sb.root / 'elsewhere'
        elsewhere.mkdir()
        for path in (self.data, self.data / 'engine', self.data / 'models'):
            with self.subTest(path=path.name):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(elsewhere)
                self.assertIn('Move or remove it yourself, then run ./install.sh again', self.said())
                path.unlink()
        for path, said in ((self.data / 'voice.py', 'exists and is not a regular file; refusing to overwrite it. '
                                                    'Move or remove it yourself'),
                           (self.data / 'engine/build.log', 'Remove the link, then run ./install.sh again'),
                           (self.data / 'models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin',
                            'refusing to overwrite or use it. Remove the link, then run ./install.sh again')):
            with self.subTest(path=path.name):
                shutil.rmtree(self.data, ignore_errors=True)
                path.parent.mkdir(parents=True)
                if path.name == 'voice.py':
                    path.mkdir()
                else:
                    path.symlink_to(elsewhere / 'gone')
                self.assertIn(said, self.said())

    def test_an_engine_source_that_cannot_be_used(self):
        for env, said in (({'FAKE_GIT_FAIL': '1'}, 'Check your connection to github.com, then run ./install.sh again'),
                          ({'FAKE_GIT_COMMIT': '0' * 40},
                           'report it on GitHub under Security > Report a vulnerability.'),
                          ({'FAKE_GIT_DIRTY': '1'},
                           'Stopping before building. Run ./install.sh again; if it happens again, report it')):
            with self.subTest(env=env):
                self.assertIn(said, self.said(**env))

    def test_an_engine_build_that_leaves_a_file_out(self):
        cmake = self.sb.fakebin / 'cmake'
        cmake.write_text(cmake.read_text(encoding='utf-8').replace('parakeet-cli whisper-cli', 'parakeet-cli'),
                         encoding='utf-8')
        self.assertIn('build.log). Run ./install.sh again; if it happens again, report it on GitHub', self.said())

    def test_a_failed_bubblewrap_probe(self):
        """Retrying a failed sandbox probe keeps preview mode."""
        os_release = self.sb.root / 'os-release'
        os_release.write_text('ID=fedora\n', encoding='utf-8')
        script = self.sb.src / 'install.sh'
        script.write_text(script.read_text(encoding='utf-8').replace('. /etc/os-release ', f'. {os_release} '),
                          encoding='utf-8')
        for error, said in (('setting up uid map: Permission denied',
                             'Allow unprivileged user namespaces for bubblewrap on your system, then run '),
                            ('execvp: No such file or directory',
                             'Fix what keeps bubblewrap from running, then run ')):
            with self.subTest(error=error):
                _write_exec(self.sb.fakebin / 'bwrap', f'#!/usr/bin/bash\necho "bwrap: {error}" >&2\nexit 1\n')
                self.assertIn(said + './install.sh --check again', self.said('--check'))

    def test_a_window_that_does_not_open_under_check(self):
        """An opening-check retry stays a preview."""
        (self.sb.src / 'bin/whisptastic').write_text('#!/usr/bin/bash\nexit 7\n', encoding='utf-8')
        self.said(code=0)  # no display yet, so nothing is opened
        with socket.socket(socket.AF_UNIX) as display:
            display.bind(str(self.sb.runtime / 'wayland-test'))
            out = self.said('--check')
        self.assertIn('Run ./install.sh --check again after fixing the problem. To see the whole error, start '
                      '~/.local/bin/whisptastic in a terminal.', out)

    def test_an_old_herdr_binding_that_stays(self):
        config = self.sb.home / '.config/herdr/config.toml'
        config.parent.mkdir(parents=True)
        config.write_text(f'[[keys.command]]\nkey = "ctrl+alt+v"\ncommand = "{self.data}/claude-editor --overlay"\n',
                          encoding='utf-8')
        _write_exec(self.sb.fakebin / 'herdr', '#!/usr/bin/bash\nexit 1\n')
        self.assertIn('previous state restored. Delete the [[keys.command]] entry that runs claude-editor there '
                      'yourself', self.said(code=0))

    def test_a_startup_file_that_cannot_be_written(self):
        folder = self.sb.home / 'zsh'
        folder.mkdir()
        (folder / '.zshrc').write_text('export A=1\n', encoding='utf-8')
        folder.chmod(0o500)
        self.addCleanup(folder.chmod, 0o700)
        self.assertIn('Check that you may write to it, then run ./install.sh --shell-integration',
                      self.said('--shell-integration', code=0, ZDOTDIR=str(folder), SHELL='/bin/bash'))


class ReleaseWorkflowTests(unittest.TestCase):
    """release.yml attests dist/*, SECURITY.md lists all actions, and README verify blocks work."""

    @classmethod
    def setUpClass(cls):
        cls.sb = InstallerSandbox()
        shutil.copytree(REPO / 'tools', cls.sb.src / 'tools', dirs_exist_ok=True)
        cls.dist = cls.sb.root / 'dist'
        git = ['/usr/bin/git', '-C', str(cls.sb.src), '-c', 'user.name=test', '-c', 'user.email=test@example.invalid']
        for args in (['init', '-q'], ['add', '-A'], ['commit', '-qm', 'release']):
            subprocess.run(git + args, check=True, capture_output=True, timeout=30)
        cls.commit = subprocess.run(git + ['rev-parse', '--short=7', 'HEAD'], check=True, capture_output=True,
                                    text=True, timeout=30).stdout.strip()
        cls.version = (REPO / 'VERSION').read_text(encoding='utf-8').strip().removesuffix('-dev')
        subprocess.run(['/usr/bin/bash', str(cls.sb.src / 'tools/release/pack.sh'), cls.version, str(cls.dist)],
                       check=True, capture_output=True, timeout=30)

    @classmethod
    def tearDownClass(cls):
        cls.sb.cleanup()

    def test_workflows_pin_every_action_and_match_security_md(self):
        """Every workflow action uses a 40-hex commit SHA and matches both sections of SECURITY.md."""
        used_actions = set()
        for wf_name in ('release.yml', 'tests.yml'):
            jobs = _parse_workflow(REPO / '.github/workflows' / wf_name)
            self.assertTrue(jobs, wf_name)
            for job_name, job in jobs.items():
                for step in job['steps']:
                    uses = step.get('uses')
                    if not uses:
                        continue
                    with self.subTest(workflow=wf_name, job=job_name, uses=uses):
                        match = re.fullmatch(r'(actions/[A-Za-z0-9_.-]+)@([0-9a-f]{40})', uses)
                        self.assertIsNotNone(match, f'action must be pinned to a full 40-hex commit SHA: {uses}')
                        used_actions.add(match.group(1))

        self.assertIn('actions/attest', used_actions)
        security_text = (REPO / 'SECURITY.md').read_text(encoding='utf-8')
        en_section, de_section = security_text.split('\n## Deutsch\n', 1)
        for lang, section in (('en', en_section), ('de', de_section)):
            with self.subTest(security_section=lang):
                documented = set(re.findall(r'`(actions/[A-Za-z0-9_.-]+)`', section))
                self.assertEqual(documented, used_actions)

    def test_release_pack_job_attests_dist_with_required_permissions(self):
        """release.yml pack job grants id-token/attestations write and attests dist/* right after packing."""
        jobs = _parse_workflow(REPO / '.github/workflows/release.yml')
        pack = jobs['pack']
        self.assertEqual(pack['permissions'], {
            'contents': 'read',
            'id-token': 'write',
            'attestations': 'write',
        })
        steps = pack['steps']
        pack_idx = next(i for i, s in enumerate(steps) if 'tools/release/pack.sh' in s.get('run', ''))
        attest_idx = next(i for i, s in enumerate(steps) if s.get('uses', '').startswith('actions/attest@'))
        upload_idx = next(i for i, s in enumerate(steps) if s.get('uses', '').startswith('actions/upload-artifact@'))
        self.assertLess(pack_idx, attest_idx)
        self.assertLess(attest_idx, upload_idx)
        self.assertEqual(steps[attest_idx]['with'].get('subject-path'), 'dist/*')
        self.assertEqual(steps[upload_idx]['with'].get('path'), 'dist/')

    def test_readme_verify_snippets_gate_install_on_gh_attestation(self):
        """Download-first commands in README.md and README.de.md verify get-whisptastic.sh before installing."""
        for readme_name in ('README.md', 'README.de.md'):
            snippet = _readme_verify_snippet(REPO / readme_name)
            with self.subTest(readme=readme_name, check='syntax'):
                res = subprocess.run(['/usr/bin/bash', '-n'], input=snippet, text=True, capture_output=True, timeout=10)
                self.assertEqual(res.returncode, 0, res.stderr)

            root = Path(tempfile.mkdtemp(prefix='whisptastic-readme-verify-'))
            self.addCleanup(shutil.rmtree, root, ignore_errors=True)
            toolbin = root / 'toolbin'
            toolbin.mkdir()
            gh_log = root / 'gh.log'
            _write_exec(toolbin / 'curl', f'''#!/usr/bin/bash
set -eu
out= url= remote_name=0
args=("$@")
for ((i=0; i<${{#args[@]}}; i++)); do
  case ${{args[i]}} in
    -o) out=${{args[i+1]}} ;;
    -*O*) remote_name=1 ;;
  esac
  [[ ${{args[i]}} == https://github.com/TwinChoice/whisptastic/releases/* ]] && url=${{args[i]}}
done
if [[ -n $url ]]; then
  [[ -z $out && $remote_name == 1 ]] && out=${{url##*/}}
  exec cp -- "$FAKE_RELEASE_DIR/${{url##*/}}" "$out"
fi
exec "{self.sb.fakebin}/curl" "$@"
''')
            _write_exec(toolbin / 'gh', f'''#!/usr/bin/bash
printf '%s\\n' "$*" >> {str(gh_log)!r}
exit "${{FAKE_GH_FAIL:-0}}"
''')
            _write_exec(toolbin / 'less', '#!/usr/bin/bash\nexit 0\n')

            with self.subTest(readme=readme_name, check='failed-attestation-blocks-install'):
                home_fail = root / 'home-fail'
                work_fail = root / 'work-fail'
                home_fail.mkdir(mode=0o700)
                work_fail.mkdir()
                env = {
                    'HOME': str(home_fail),
                    'PATH': f'{toolbin}:{self.sb.fakebin}:/usr/bin:/bin',
                    'LANG': 'C.UTF-8',
                    'XDG_RUNTIME_DIR': str(self.sb.runtime),
                    'FAKE_RELEASE_DIR': str(self.dist),
                    'FAKE_GH_FAIL': '1',
                }
                res = subprocess.run(['/usr/bin/bash'], input=snippet, cwd=work_fail, env=env, text=True,
                                     capture_output=True, timeout=60, start_new_session=True)
                self.assertNotEqual(res.returncode, 0)
                self.assertEqual(gh_log.read_text(encoding='utf-8').splitlines(),
                                 ['attestation verify get-whisptastic.sh --repo TwinChoice/whisptastic'])
                self.assertEqual(_home_state(home_fail), {})

            with self.subTest(readme=readme_name, check='verified-attestation-installs'):
                gh_log.unlink()
                home_ok = root / 'home-ok'
                work_ok = root / 'work-ok'
                home_ok.mkdir(mode=0o700)
                work_ok.mkdir()
                env = {
                    'HOME': str(home_ok),
                    'PATH': f'{toolbin}:{self.sb.fakebin}:/usr/bin:/bin',
                    'LANG': 'C.UTF-8',
                    'XDG_RUNTIME_DIR': str(self.sb.runtime),
                    'FAKE_RELEASE_DIR': str(self.dist),
                }
                res = subprocess.run(['/usr/bin/bash'], input=snippet, cwd=work_ok, env=env, text=True,
                                     capture_output=True, timeout=60, start_new_session=True)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertEqual(gh_log.read_text(encoding='utf-8').splitlines(),
                                 ['attestation verify get-whisptastic.sh --repo TwinChoice/whisptastic'])
                launcher = subprocess.run([str(home_ok / '.local/bin/whisptastic'), '--version'],
                                          capture_output=True, text=True, timeout=30,
                                          env={'HOME': str(home_ok), 'PATH': '/usr/bin'})
                self.assertEqual(launcher.stdout, f'Whisptastic {self.version} (commit {self.commit})\n')


class ParallelRunnerTests(unittest.TestCase):
    """Source: CI speedup review; tools/run_tests.py --direct/--shard covers every test, guards sessions, and fails on import errors."""

    @staticmethod
    def _load_runner():
        import importlib.util
        spec = importlib.util.spec_from_file_location('whisptastic_run_tests', REPO / 'tools/run_tests.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    @staticmethod
    def _direct_command(snd_path, *args):
        """Run the runner with another path for the sound device, so that these tests also pass on a computer that has
        one. This lives here because a switch in tools/run_tests.py would let anyone turn its guard off."""
        code = ('import functools, sys; sys.path.insert(0, sys.argv.pop(1)); import run_tests; '
                'snd = run_tests.Path(sys.argv.pop(1)); '
                'run_tests.direct_isolation_error = functools.partial(run_tests.direct_isolation_error, snd_path=snd); '
                'sys.exit(run_tests.main())')
        return [sys.executable, '-B', '-c', code, str(REPO / 'tools'), str(snd_path), '--direct', *args]

    def test_shards_partition_units_completely_and_disjointly(self):
        runner = self._load_runner()
        tests = [
            ['test_voice.A.test_1', 'test_voice.A'],
            ['test_voice.A.test_2', 'test_voice.A'],
            ['test_voice.B.test_1', 'test_voice.B'],
            ['test_install.X.test_1', 'test_install.X.test_1'],
            ['test_install.X.test_2', 'test_install.X.test_2'],
            ['test_install.X.test_3', 'test_install.X.test_3'],
            ['test_install.InstallerOpeningCheckTests.test_a', 'test_install.InstallerOpeningCheckTests.test_a'],
        ]
        units = runner.units_of(tests)
        expected = sorted(name for name, _ in tests)
        for total in (1, 2, 3, 4):
            with self.subTest(total=total):
                seen = []
                for idx in range(1, total + 1):
                    shard_units = runner.select_shard(units, idx, total)
                    for u in shard_units:
                        seen.extend(u)
                self.assertEqual(sorted(seen), expected)
                self.assertEqual(len(seen), len(set(seen)))

        for bad in ('0/2', '3/2', '1/0', 'abc', '1/2/3'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                runner.parse_shard(bad)

    def test_direct_mode_refuses_real_session_or_sound(self):
        runner = self._load_runner()
        root = Path(tempfile.mkdtemp(prefix='whisptastic-runner-guard-'))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        fakebin = root / 'bin'
        fakebin.mkdir()
        for var, val in (
            ('WAYLAND_DISPLAY', 'wayland-0'),
            ('DISPLAY', ':0'),
            ('DBUS_SESSION_BUS_ADDRESS', 'unix:path=/run/user/1000/bus'),
            ('XDG_RUNTIME_DIR', '/run/user/1000'),
            ('PIPEWIRE_REMOTE', 'pipewire-0'),
            ('PIPEWIRE_RUNTIME_DIR', '/run/user/1000'),
            ('PULSE_SERVER', 'unix:/run/user/1000/pulse/native'),
        ):
            with self.subTest(var=var):
                env = {'HOME': str(root), 'PATH': f'{fakebin}:/usr/bin:/bin', 'LANG': 'C.UTF-8', var: val}
                res = subprocess.run(
                    [sys.executable, '-B', str(REPO / 'tools/run_tests.py'), '--direct', '-j', '1',
                     'test_install.ParallelRunnerTests.test_shards_partition_units_completely_and_disjointly'],
                    cwd=REPO, env=env, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
                self.assertIn('direct mode refused', res.stderr)
                self.assertIn(var, res.stderr)
                self.assertEqual(res.stdout, '', f'a worker started despite {var}')

        fake_snd = root / 'snd'
        fake_snd.mkdir()
        self.assertIn(str(fake_snd), runner.direct_isolation_error(env={}, snd_path=fake_snd))
        self.assertIsNone(runner.direct_isolation_error(env={}, snd_path=root / 'no-snd'))

    def test_direct_mode_refuses_the_real_sound_device_folder(self):
        """Source: maintainer request that the guard stays as strict while the other tests replace the sound path."""
        runner = self._load_runner()
        errors = io.StringIO()
        with mock.patch.object(Path, 'exists', lambda path: str(path) == '/dev/snd'), \
                mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(sys, 'argv', ['run_tests.py', '--direct']), \
                mock.patch.object(sys, 'stderr', errors), mock.patch.object(runner, 'run') as run:
            status = runner.main()
        self.assertEqual(status, 2)
        self.assertIn('/dev/snd', errors.getvalue())
        run.assert_not_called()

    def test_import_failure_exits_nonzero_with_failed(self):
        root = Path(tempfile.mkdtemp(prefix='whisptastic-runner-import-'))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        mods = root / 'mods'
        mods.mkdir()
        (mods / 'test_broken_import.py').write_text('import no_such_whisptastic_module_xyz\n', encoding='utf-8')
        env = {'HOME': str(root), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
        for extra in ([], ['--shard', '1/2']):
            with self.subTest(extra=extra):
                res = subprocess.run(
                    self._direct_command(root / 'no-snd', '-j', '1', '--set', f'PYTHONPATH={mods}', *extra,
                                         'test_broken_import'),
                    cwd=REPO, env=env, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
                self.assertIn('FAILED', res.stdout)
                self.assertIn('no_such_whisptastic_module_xyz', res.stdout)

    def test_direct_mode_runs_each_worker_in_the_sealed_entry(self):
        """Direct mode hands each worker to tools/sealed.sh,
        which starts its own headless screen; the runner's own environment is not what the tests see."""
        root = Path(tempfile.mkdtemp(prefix='whisptastic-runner-test-'))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        env = {'HOME': str(root), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
        # Runs only inside the entry: the test is skipped anywhere else, and a skip here fails the check.
        res = subprocess.run(
            self._direct_command(root / 'no-snd', '-j', '1', 'test_install.SealedEntryTests.test_a_worker_runs_inside_the_entry'),
            cwd=REPO, env=env, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn('OK', res.stdout)
        self.assertNotIn('skipped', res.stdout + res.stderr)

    def test_direct_mode_without_a_private_screen_skips_the_window_tests(self):
        """A window test without a private screen is reported
        as skipped with its reason; the run does not fall back to a display in reach."""
        root = Path(tempfile.mkdtemp(prefix='whisptastic-runner-fail-'))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        env = {'HOME': str(root), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'SEALED_SCREEN': 'off'}
        res = subprocess.run(self._direct_command(root / 'no-snd', '-j', '1', 'test_voice.KeyTestTests'),
                             cwd=REPO, env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn('no private screen', res.stdout)
        self.assertNotIn('FAIL', res.stdout)


class SealedEntryTests(unittest.TestCase):
    """tools/sealed.sh starts a command from an empty
    environment: no display, bus, multiplexer or agent mark, no ignored interrupt, a private home and runtime folder."""

    HOSTILE = {'DISPLAY': ':0', 'WAYLAND_DISPLAY': 'wayland-0', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/tmp/outer-bus',
               'XDG_RUNTIME_DIR': '/run/user/1000', 'TMUX': '/tmp/tmux-1000/default,1,0', 'STY': '1.screen',
               'ZELLIJ': '0', 'HERDR_SESSION': 'outer', 'WHISPTASTIC_RELAY': 'outer-relay',
               'WHISPTASTIC_AGENT_VOICE': '1', 'CODEX_HOME': '/tmp/outer-codex', 'SSH_CONNECTION': 'outer'}

    @staticmethod
    def _ignore_interrupt():
        signal.signal(signal.SIGINT, signal.SIG_IGN)

    def test_a_command_sees_only_its_own_session(self):
        if not (shutil.which('kwin_wayland') or shutil.which('weston')):
            self.skipTest('no headless compositor installed: the entry starts no private screen here')
        probe = ("import os, sys\n"
                 "print('WAYLAND', os.environ.get('WAYLAND_DISPLAY'))\n"
                 "print('DISPLAY', os.environ.get('DISPLAY'))\n"
                 "print('RUNTIME', os.environ['XDG_RUNTIME_DIR'])\n"
                 "print('HOME', os.environ['HOME'])\n"
                 "print('KEYS', sorted(k for k in os.environ if k.startswith(('WHISPTASTIC', 'HERDR', 'CODEX', 'TMUX'))))\n"
                 "print('SIGINT', int(open('/proc/self/status').read().split('SigIgn:')[1].split()[0], 16) & 2)\n")
        res = subprocess.run([str(REPO / 'tools/sealed.sh'), '/usr/bin/python3', '-c', probe], cwd=REPO,
                             env={**os.environ, **self.HOSTILE}, preexec_fn=self._ignore_interrupt,
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        seen = dict(line.split(' ', 1) for line in res.stdout.splitlines())
        self.assertEqual(seen['WAYLAND'], 'wayland-sealed')
        self.assertEqual(seen['DISPLAY'], 'None')
        self.assertEqual(seen['KEYS'], '[]')
        self.assertNotEqual(seen['RUNTIME'], self.HOSTILE['XDG_RUNTIME_DIR'])
        self.assertTrue(seen['RUNTIME'].startswith('/dev/shm/sealed.'))
        self.assertNotEqual(seen['HOME'], os.environ.get('HOME'))
        self.assertEqual(seen['SIGINT'], '0', 'an ignored interrupt from outside must not reach the command')
        self.assertFalse(Path(seen['RUNTIME']).exists(), 'the private folder is removed when the command ends')

    def test_root_is_refused(self):
        root = Path(tempfile.mkdtemp(prefix='whisptastic-sealed-root-'))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        _write_exec(root / 'id', '#!/bin/sh\necho 0\n')  # what sealed.sh asks, as if run by root
        env = {'HOME': str(root), 'PATH': f'{root}:/usr/bin:/bin', 'LANG': 'C.UTF-8'}
        res = subprocess.run([str(REPO / 'tools/sealed.sh'), 'true'], cwd=REPO, env=env, capture_output=True,
                             text=True, timeout=60)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('not as root', res.stderr)

    @unittest.skipUnless(os.environ.get('SEALED_REPO'), 'only inside tools/sealed.sh, which alone sets SEALED_REPO')
    def test_a_worker_runs_inside_the_entry(self):
        self.assertTrue(os.environ['HOME'].startswith('/dev/shm/sealed.'))
        self.assertNotIn('DISPLAY', os.environ)

    def _inside_with_compositor(self, compositor_exit, extra_env):
        """Runs the second half of tools/sealed.sh with a compositor that exits at once, as a screen that cannot start;
        None means no compositor is installed at all."""
        root = Path(tempfile.mkdtemp(prefix='whisptastic-sealed-screen-'))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        for name in ('home', 'run', 'log', 'bin'):
            (root / name).mkdir()
        if compositor_exit is not None:
            _write_exec(root / 'bin/kwin_wayland', f'#!/bin/sh\necho "kwin failed to start" >&2\nexit {compositor_exit}\n')
        # without a compositor the search path holds no /usr/bin either, or a system compositor would be found
        path = f'{root}/bin' if compositor_exit is None else f'{root}/bin:/usr/bin:/bin'
        env = {'HOME': str(root / 'home'), 'XDG_RUNTIME_DIR': str(root / 'run'), 'PATH': path,
               'SEALED_REPO': str(REPO), 'SEALED_LOG': str(root / 'log'), **extra_env}
        return subprocess.run([str(REPO / 'tools/sealed.sh'), '--inside', '/usr/bin/true'], cwd=REPO, env=env,
                              capture_output=True, text=True, timeout=60)

    def test_a_screen_that_cannot_start_fails_a_required_run_with_its_log(self):
        res = self._inside_with_compositor(1, {'SEALED_REQUIRE_SCREEN': '1'})
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn('no private screen started', res.stderr)
        self.assertIn('kwin failed to start', res.stderr, 'the end of the screen log says why')

    def test_a_screen_that_cannot_start_skips_its_tests_when_not_required(self):
        res = self._inside_with_compositor(1, {})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn('the window tests skip', res.stderr)

    def test_without_any_compositor_the_command_runs_and_its_window_tests_skip(self):
        res = self._inside_with_compositor(None, {})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn('the window tests skip', res.stderr)

    def test_an_interrupt_while_the_screen_starts_skips_the_command(self):
        """Ctrl+C while the private screen starts stops the
        start, and the command does not run."""
        root = Path(tempfile.mkdtemp(prefix='whisptastic-sealed-interrupt-'))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        for name in ('home', 'run', 'log', 'bin'):
            (root / name).mkdir()
        started = root / 'started'
        _write_exec(root / 'bin/kwin_wayland', f'#!/bin/sh\ntouch {started}\nsleep 60\n')
        marker = root / 'ran'
        env = {'HOME': str(root / 'home'), 'XDG_RUNTIME_DIR': str(root / 'run'), 'PATH': f'{root}/bin:/usr/bin:/bin',
               'SEALED_REPO': str(REPO), 'SEALED_LOG': str(root / 'log')}
        # A session of its own, so that the interrupt goes to the shell like a terminal's Ctrl+C does. SIGINT is reset
        # here: a shell started in the background has it ignored, and bash cannot trap a signal ignored on entry.
        proc = subprocess.Popen([str(REPO / 'tools/sealed.sh'), '--inside', '/usr/bin/touch', str(marker)], cwd=REPO,
                                env=env, start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        self.addCleanup(lambda: proc.poll() is None and os.killpg(proc.pid, signal.SIGKILL))
        deadline = time.monotonic() + 60
        while not started.exists():
            self.assertLess(time.monotonic(), deadline, 'the fake screen never started')
            time.sleep(0.05)
        os.killpg(proc.pid, signal.SIGINT)
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 130, out + err)
        self.assertFalse(marker.exists(), 'the command must not run after the interrupt')


class InstallerFirstSetupResilienceTests(unittest.TestCase):
    """First-setup resilience under concurrent runs, bad Wi-Fi, stalls, interruptions, and tight disk space.
    Source: maintainer request to harden Whisptastic's first setup and model download against real-world failures.
    """

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)

    def _base_env(self):
        return {
            'HOME': str(self.sb.home),
            'PATH': f'{self.sb.fakebin}:{self.sb.home}/.local/bin:/usr/bin:/bin',
            'LANG': 'C.UTF-8',
            'XDG_RUNTIME_DIR': str(self.sb.runtime),
            'WAYLAND_DISPLAY': 'wayland-test',
        }

    def _use_smart_curl(self, sb, behavior_code, log_path):
        script = f'''#!/usr/bin/python3
import os, pathlib, sys
args = sys.argv[1:]
log_path = pathlib.Path({str(log_path)!r})
out = pathlib.Path(args[args.index('-o') + 1])
url = args[-1]
for a in args:
    if a.startswith('https://github.com/TwinChoice/whisptastic/releases/'):
        url = a
has_q_first = bool(args) and args[0] == '-q'
has_continue = '-C' in args
has_connect_timeout = '--connect-timeout' in args
has_speed_limit = '--speed-limit' in args or '-Y' in args
has_speed_time = '--speed-time' in args or '-y' in args
has_retry = '--retry' in args
has_write_out = '-w' in args
max_filesize = int(args[args.index('--max-filesize') + 1]) if '--max-filesize' in args else None
curlrc = pathlib.Path(os.environ['HOME']) / '.curlrc'
curlrc_corrupt = curlrc.is_file() and '-i' in curlrc.read_text(encoding='utf-8') and not has_q_first
if url.startswith('https://github.com/TwinChoice/whisptastic/releases/'):
    good = (pathlib.Path(os.environ['FAKE_RELEASE_DIR']) / url.rsplit('/', 1)[-1]).read_bytes()
elif url.endswith('ggml-small.bin'):
    good = pathlib.Path({str(sb.fakebin / 'opt.bin')!r}).read_bytes()
else:
    good = pathlib.Path({str(sb.fakebin / 'default.bin')!r}).read_bytes()
have = out.stat().st_size if has_continue and out.exists() else 0
nth = len(log_path.read_text(encoding='utf-8').splitlines()) + 1 if log_path.exists() else 1
rec = {{
    'nth': nth, 'url': url, 'have': have, 'max_filesize': max_filesize,
    'has_q_first': has_q_first, 'has_continue': has_continue,
    'has_connect_timeout': has_connect_timeout, 'has_speed_limit': has_speed_limit,
    'has_speed_time': has_speed_time, 'has_retry': has_retry,
    'has_write_out': has_write_out,
}}
with log_path.open('a', encoding='utf-8') as f:
    f.write(repr(rec) + '\\n')
data = b''
code = 0
http_status = '200'
mode = 'ab' if have else 'wb'
{behavior_code}
if curlrc_corrupt and code == 0:
    data = b'HTTP/1.1 200 OK\\r\\n\\r\\n' + data
if data or mode == 'wb':
    with out.open(mode) as f:
        f.write(data)
if has_write_out:
    sys.stdout.write(http_status)
sys.exit(code)
'''
        _write_exec(sb.fakebin / 'curl', script)

    @staticmethod
    def _read_records(log_path):
        if not log_path.exists():
            return []
        return [eval(line) for line in log_path.read_text(encoding='utf-8').splitlines() if line.strip()]

    def _pack_release(self):
        shutil.copytree(REPO / 'tools', self.sb.src / 'tools', dirs_exist_ok=True)
        dist = self.sb.root / 'dist'
        shutil.rmtree(dist, ignore_errors=True)
        git = ['/usr/bin/git', '-C', str(self.sb.src), '-c', 'user.name=test', '-c', 'user.email=test@example.invalid']
        if not (self.sb.src / '.git').exists():
            for args in (['init', '-q'], ['add', '-A'], ['commit', '-qm', 'release']):
                subprocess.run(git + args, check=True, capture_output=True, timeout=30)
        version = (REPO / 'VERSION').read_text(encoding='utf-8').strip().removesuffix('-dev')
        subprocess.run(['/usr/bin/bash', str(self.sb.src / 'tools/release/pack.sh'), version, str(dist)],
                       check=True, capture_output=True, timeout=30)
        return dist, (dist / 'get-whisptastic.sh').read_bytes()

    def test_concurrent_install_refuses_second_run_without_corrupting_first(self):
        (self.sb.fakebin / 'flock').unlink()
        started = self.sb.root / 'build1-started'
        release = self.sb.root / 'build1-release'
        (self.sb.fakebin / 'cmake').rename(self.sb.fakebin / 'cmake-real')
        _write_exec(self.sb.fakebin / 'cmake', f'''#!/usr/bin/python3
import os, pathlib, sys, time
if '--build' in sys.argv:
    pathlib.Path({str(started)!r}).touch()
    deadline = time.monotonic() + 10
    while not pathlib.Path({str(release)!r}).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
os.execv({str(self.sb.fakebin / 'cmake-real')!r}, sys.argv)
''')
        p1 = subprocess.Popen(['/usr/bin/bash', str(self.sb.src / 'install.sh')],
                              env=self._base_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 10
        while not started.exists() and time.monotonic() < deadline:
            self.assertIsNone(p1.poll(), 'first installer exited early')
            time.sleep(0.05)
        self.assertTrue(started.exists())

        r2 = self.sb.run_install()
        release.touch()
        out1, err1 = p1.communicate(timeout=30)

        self.assertEqual(p1.returncode, 0, out1 + err1)
        self.assertNotEqual(r2.returncode, 0)
        self.assertIn('Another Whisptastic install is running', r2.stdout + r2.stderr)
        chk = self.sb.run_install('--check')
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)

    def test_lock_and_stale_engine_link_recover_after_sigkill(self):
        (self.sb.fakebin / 'flock').unlink()
        prefetch_started = self.sb.root / 'prefetch-started'
        prefetch_pid_file = self.sb.root / 'prefetch-curl-pid'
        release_prefetch = self.sb.root / 'prefetch-release'
        build_started = self.sb.root / 'kill-started'
        cmake_pid_file = self.sb.root / 'cmake-pid'

        (self.sb.fakebin / 'curl').rename(self.sb.fakebin / 'curl-real')
        _write_exec(self.sb.fakebin / 'curl', f'''#!/usr/bin/python3
import os, pathlib, sys, time
pathlib.Path({str(prefetch_pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')
pathlib.Path({str(prefetch_started)!r}).touch()
deadline = time.monotonic() + 20
while not pathlib.Path({str(release_prefetch)!r}).exists() and time.monotonic() < deadline:
    time.sleep(0.05)
sys.exit(1)
''')
        (self.sb.fakebin / 'cmake').rename(self.sb.fakebin / 'cmake-real')
        _write_exec(self.sb.fakebin / 'cmake', f'''#!/usr/bin/python3
import os, pathlib, sys, time
if '--build' in sys.argv:
    deadline = time.monotonic() + 10
    while not pathlib.Path({str(prefetch_started)!r}).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    pathlib.Path({str(cmake_pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')
    pathlib.Path({str(build_started)!r}).touch()
    time.sleep(30)
sys.exit(0)
''')
        p1 = subprocess.Popen(['/usr/bin/bash', str(self.sb.src / 'install.sh')],
                              env=self._base_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              start_new_session=True)
        try:
            deadline = time.monotonic() + 10
            while not build_started.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(prefetch_started.exists())
            self.assertTrue(build_started.exists())

            # Kill install.sh and the foreground build, leaving start_prefetch's curl still running.
            os.kill(p1.pid, signal.SIGKILL)
            os.kill(int(cmake_pid_file.read_text(encoding='utf-8').strip()), signal.SIGKILL)
            p1.wait(timeout=10)
            curl_pid = int(prefetch_pid_file.read_text(encoding='utf-8').strip())
            os.kill(curl_pid, 0)  # orphaned prefetch is still alive while the rerun begins

            engine_root = self.sb.home / '.local/share/whisptastic/engine'
            stale_link = engine_root / '.current.tmp.99999'
            stale_link.symlink_to('old-target')

            (self.sb.fakebin / 'cmake-real').rename(self.sb.fakebin / 'cmake')
            (self.sb.fakebin / 'curl-real').rename(self.sb.fakebin / 'curl')
            res = self.sb.run_install()
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertFalse(stale_link.exists() or stale_link.is_symlink())
            self.assertFalse(list(engine_root.glob('.staging-*')))
        finally:
            release_prefetch.touch()
            try:
                os.killpg(p1.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if p1.poll() is None:
                p1.wait(timeout=10)

    def test_concurrent_get_whisptastic_leaves_no_cache_leftovers(self):
        (self.sb.fakebin / 'flock').unlink()
        dist, script = self._pack_release()
        started = self.sb.root / 'get1-started'
        release = self.sb.root / 'get1-release'
        (self.sb.fakebin / 'cmake').rename(self.sb.fakebin / 'cmake-real')
        _write_exec(self.sb.fakebin / 'cmake', f'''#!/usr/bin/python3
import os, pathlib, sys, time
if '--build' in sys.argv:
    pathlib.Path({str(started)!r}).touch()
    deadline = time.monotonic() + 10
    while not pathlib.Path({str(release)!r}).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
os.execv({str(self.sb.fakebin / 'cmake-real')!r}, sys.argv)
''')
        env = {'HOME': str(self.sb.home), 'PATH': f'{self.sb.fakebin}:/usr/bin:/bin', 'LANG': 'C.UTF-8',
               'XDG_RUNTIME_DIR': str(self.sb.runtime), 'FAKE_RELEASE_DIR': str(dist)}
        p1 = subprocess.Popen(['/usr/bin/bash'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=env, start_new_session=True)
        p1.stdin.write(script)
        p1.stdin.close()
        p1.stdin = None  # Python 3.12 and 3.13: communicate() with a timeout flushes a closed stdin and raises
        deadline = time.monotonic() + 10
        while not started.exists() and time.monotonic() < deadline:
            self.assertIsNone(p1.poll())
            time.sleep(0.05)
        self.assertTrue(started.exists())

        r2 = subprocess.run(['/usr/bin/bash'], input=script, env=env, capture_output=True, timeout=30,
                            start_new_session=True)
        release.touch()
        out1, err1 = p1.communicate(timeout=30)

        self.assertEqual(p1.returncode, 0, (out1 + err1).decode())
        self.assertNotEqual(r2.returncode, 0)
        self.assertFalse((self.sb.home / '.cache/whisptastic').exists())

    def test_model_download_survives_stalls_outages_5xx_tail_drops_and_curlrc(self):
        (self.sb.home / '.curlrc').write_text('-i\n', encoding='utf-8')
        log = self.sb.root / 'curl-log'
        # fetch_model must NOT pass curl --retry (curl < 8.17 discards partial bytes on stall retries) and must
        # retry stalls (28), transient network outages (6/7), and HTTP 503/429 (22) in its own loop.
        self._use_smart_curl(self.sb, '''
if has_retry or not (has_q_first and has_connect_timeout and has_speed_limit and has_speed_time and has_write_out):
    sys.stderr.write('wrong curl resilience flags\\n')
    sys.exit(99)
if nth == 1:
    data = good[:15]
    code = 28
    http_status = '200'
elif nth == 2:
    data = b''
    code = 6
    http_status = '000'
elif nth == 3:
    data = b''
    code = 22
    http_status = '503'
else:
    data = good[have:]
    code = 56
    http_status = '206'
''', log)
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        recs = self._read_records(log)
        self.assertEqual([r['have'] for r in recs], [0, 15, 15, 15])
        self.assertEqual((self.sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin').read_bytes(),
                         self.sb.default_model_bytes)

        # Permanent HTTP 404 must fail immediately without retrying.
        model = self.sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        model.unlink()
        log404 = self.sb.root / 'curl-404'
        self._use_smart_curl(self.sb, "code = 22\nhttp_status = '404'", log404)
        res404 = self.sb.run_install()
        self.assertNotEqual(res404.returncode, 0)
        self.assertEqual(len(self._read_records(log404)), 1)

    def test_model_download_falls_back_to_byte_zero_when_range_fails(self):
        for range_rc in (33, 63):
            with self.subTest(range_rc=range_rc):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                first = sb.run_install()
                self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
                model = sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
                model.unlink()

                # Drop once -> Range fails -> enter fallback -> drop a SECOND time mid-fallback -> must keep
                # offset 0 and full --max-filesize so the next attempt finishes without exit 63.
                log = sb.root / f'curl-range-{range_rc}'
                self._use_smart_curl(sb, f'''
if nth == 1:
    data = good[:20]
    code = 56
elif nth == 2 and have > 0:
    code = {range_rc}
elif nth == 3:
    data = good[:10]
    code = 56
else:
    if max_filesize < len(good):
        code = 63
    else:
        data = good
        code = 0
''', log)
                res = sb.run_install()
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                recs = self._read_records(log)
                self.assertEqual([(r['have'], r['max_filesize']) for r in recs], [
                    (0, len(sb.default_model_bytes)),
                    (20, len(sb.default_model_bytes) - 20),
                    (0, len(sb.default_model_bytes)),
                    (0, len(sb.default_model_bytes)),
                ])
                self.assertEqual(model.read_bytes(), sb.default_model_bytes)

    def test_last_try_keeps_bytes_when_resume_is_refused_or_fallback_drops(self):
        """Bug: the fifth curl error deleted the file even though no retry remained."""
        self.assertEqual(self.sb.run_install().returncode, 0)
        model = self.sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        for refusal, last_error, saved in ((5, 33, 20), (5, 63, 20), (4, 18, 12)):
            with self.subTest(refusal=refusal, last_error=last_error):
                model.unlink()
                log = self.sb.root / f'last-{last_error}'
                self._use_smart_curl(self.sb, f'''
if nth < {refusal}:
    data = good[have:have+5]
    code = 18
elif nth == {refusal}:
    code = 33 if nth == 4 else {last_error}
elif nth == 5:
    data = good[:12]
    code = {last_error}
else:
    data = good[have:]
''', log)
                self.assertNotEqual(self.sb.run_install().returncode, 0)
                self.assertFalse(model.exists())
                self.assertEqual(len(self._read_records(log)), 5)
                self.assertEqual(self.sb.run_install().returncode, 0)
                self.assertEqual(self._read_records(log)[5]['have'], saved)
                self.assertEqual(model.read_bytes(), self.sb.default_model_bytes)

    def test_model_download_retries_a_connection_lost_before_the_first_byte(self):
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        model = self.sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        for rc in (18, 56, 92):
            with self.subTest(rc=rc):
                model.unlink(missing_ok=True)
                log = self.sb.root / f'curl-empty-{rc}'
                self._use_smart_curl(self.sb, f"""
if nth == 1:
    code = {rc}
else:
    data = good[have:]
""", log)
                res = self.sb.run_install()
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertEqual(model.read_bytes(), self.sb.default_model_bytes)

    def test_saved_bytes_survive_a_login_page_that_breaks_tls(self):
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        model = self.sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        model.unlink()
        partial = self.sb.home / '.local/state/whisptastic/partial/parakeet-compact.part'
        partial.parent.mkdir(parents=True)
        partial.write_bytes(self.sb.default_model_bytes[:23])
        # curl exit 60: a public Wi-Fi's login page answers with its own certificate
        self._use_smart_curl(self.sb, "code = 60\nhttp_status = '000'", self.sb.root / 'curl-portal')
        self.assertNotEqual(self.sb.run_install().returncode, 0)
        self.assertEqual(partial.read_bytes(), self.sb.default_model_bytes[:23])

    def test_saved_bytes_survive_a_refused_download(self):
        """Source: the maintainer's request that bad Wi-Fi and interrupted tries cost no downloaded data."""
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        model = self.sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        model.unlink()
        partial = self.sb.home / '.local/state/whisptastic/partial/parakeet-compact.part'
        for status in ('403', '404'):
            with self.subTest(status=status):
                partial.parent.mkdir(parents=True, exist_ok=True)
                partial.write_bytes(self.sb.default_model_bytes[:23])
                self._use_smart_curl(self.sb, f"code = 22\nhttp_status = '{status}'", self.sb.root / f'curl-{status}')
                self.assertNotEqual(self.sb.run_install().returncode, 0)
                self.assertTrue(partial.exists(), 'the saved bytes are gone')
                self.assertEqual(partial.read_bytes(), self.sb.default_model_bytes[:23])

    def test_model_download_resumes_across_failed_run_and_self_heals_corrupt_partial(self):
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        model = self.sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'

        with self.subTest('clean partial resumes across runs'):
            model.unlink()
            log = self.sb.root / 'curl-resume'
            wifi_back = self.sb.root / 'wifi-back'
            self._use_smart_curl(self.sb, f'''
if not pathlib.Path({str(wifi_back)!r}).exists():
    data = good[:25] if have == 0 else b''
    code = 56
else:
    data = good[have:]
    code = 0
''', log)
            r1 = self.sb.run_install()
            self.assertNotEqual(r1.returncode, 0)
            self.assertEqual(list(model.parent.iterdir()), [])
            wifi_back.touch()
            r2 = self.sb.run_install()
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            recs = self._read_records(log)
            self.assertEqual(recs[-1]['have'], 25)
            self.assertEqual(model.read_bytes(), self.sb.default_model_bytes)
            partial_dir = self.sb.home / '.local/state/whisptastic/partial'
            self.assertFalse(partial_dir.exists() and list(partial_dir.iterdir()))

        with self.subTest('corrupt saved partial self-heals from byte zero'):
            model.unlink()
            log = self.sb.root / 'curl-corrupt'
            wifi_back2 = self.sb.root / 'wifi-back-2'
            self._use_smart_curl(self.sb, f'''
if not pathlib.Path({str(wifi_back2)!r}).exists():
    data = b'CORRUPT-PREFIX-BYTES' if have == 0 else b''
    code = 56
else:
    data = good[have:]
    code = 0
''', log)
            self.assertNotEqual(self.sb.run_install().returncode, 0)
            offline = len(self._read_records(log))
            wifi_back2.touch()
            r2 = self.sb.run_install()
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            recs = self._read_records(log)
            self.assertEqual([r['have'] for r in recs[offline:]], [20, 0])
            self.assertEqual(model.read_bytes(), self.sb.default_model_bytes)

    def test_model_download_resumes_after_ctrlc(self):
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        model = self.sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        model.unlink()

        marker = self.sb.root / 'ctrlc-ready'
        _write_exec(self.sb.fakebin / 'curl', f'''#!/usr/bin/python3
import pathlib, subprocess, sys
out = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])
good = pathlib.Path({str(self.sb.fakebin / 'default.bin')!r}).read_bytes()
out.write_bytes(good[:24])
pathlib.Path({str(marker)!r}).touch()
sys.exit(subprocess.Popen(['/usr/bin/sleep', '30']).wait())
''')
        pid, fd = pty.fork()
        if pid == 0:
            os.execve('/usr/bin/bash', ['/usr/bin/bash', str(self.sb.src / 'install.sh')], self._base_env())
        try:
            deadline = time.monotonic() + 10
            sent = False
            while time.monotonic() < deadline:
                if not sent and marker.exists():
                    os.write(fd, b'\x03')
                    sent = True
                if select.select([fd], [], [], 0.05)[0]:
                    try:
                        if not os.read(fd, 4096):
                            break
                    except OSError:
                        break
                if sent and os.waitpid(pid, os.WNOHANG)[0] == pid:
                    break
        finally:
            os.close(fd)
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass

        self.assertEqual(list(model.parent.iterdir()), [])
        log = self.sb.root / 'curl-after-ctrlc'
        self._use_smart_curl(self.sb, 'data = good[have:]\ncode = 0', log)
        r2 = self.sb.run_install()
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertEqual(self._read_records(log)[0]['have'], 24)
        self.assertEqual(model.read_bytes(), self.sb.default_model_bytes)

    def test_failed_build_preserves_both_files_during_a_resume_collision(self):
        """Cleanup used to save a stranger's file over the partial if the build ended before conflict detection."""
        for early in (True, False):
            with self.subTest(build_ends_before_conflict_report=early):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                partial = sb.home / '.local/state/whisptastic/partial/parakeet-compact.part'
                partial.parent.mkdir(parents=True)
                partial.write_bytes(sb.default_model_bytes[:18])
                models = sb.home / '.local/share/whisptastic/models'
                ready = sb.root / 'collision'
                stopped = sb.root / 'stopped'
                _write_exec(sb.fakebin / 'stat', f'''#!/usr/bin/python3
import os, pathlib, signal, sys, time
folders = list(pathlib.Path({str(models)!r}).glob('.download.build.*'))
ready = pathlib.Path({str(ready)!r})
if sys.argv[-1] == {str(partial)!r} and folders and not ready.exists():
    path = folders[0] / 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
    path.write_bytes(b'other download')
    installer = int(path.parent.name.rsplit('.', 1)[1])
    # stat may run under a command substitution. Synchronize with the actual background job.
    job = os.getppid()
    while job > 1:
        parent = int(pathlib.Path(f'/proc/{{job}}/stat').read_text().split()[3])
        if parent == installer:
            break
        job = parent
    else:
        sys.exit(7)
    if {early}:
        os.kill(job, signal.SIGSTOP)
    try:
        ready.write_text(str(job))
        if {early}:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                status = pathlib.Path(f'/proc/{{job}}/status').read_text().splitlines()
                if any(int(s.split()[1], 16) & (1 << (signal.SIGTERM - 1)) for s in status if s.startswith('ShdPnd:')):
                    pathlib.Path({str(stopped)!r}).touch()
                    break
    finally:
        if {early}:
            os.kill(job, signal.SIGCONT)
os.execv('/usr/bin/stat', sys.argv)
''')
                _write_exec(sb.fakebin / 'cmake', f'''#!/usr/bin/python3
import os, pathlib, select, sys, time
ready = pathlib.Path({str(ready)!r})
deadline = time.monotonic() + 10
while not ready.exists() or not ready.stat().st_size:
    if time.monotonic() > deadline:
        sys.exit(8)
    time.sleep(0.01)
if not {early}:
    try:
        fd = os.pidfd_open(int(ready.read_text()))
    except ProcessLookupError:
        pass
    else:
        if not select.select([fd], [], [], 10)[0]:
            sys.exit(9)
    pathlib.Path({str(stopped)!r}).touch()
sys.exit(1)
''')
                result = sb.run_install()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertTrue(stopped.exists(), 'build failure missed the requested prefetch timing')
                self.assertEqual(partial.read_bytes(), sb.default_model_bytes[:18])
                self.assertEqual([p.read_bytes() for p in models.glob('.download.build.*/*.bin')], [b'other download'])

    def test_prefetch_partial_survives_drop_and_build_failure(self):
        with self.subTest('prefetch drop handed to stage 4'):
            sb = InstallerSandbox()
            self.addCleanup(sb.cleanup)
            log = sb.root / 'curl-prefetch'
            self._use_smart_curl(sb, '''
if nth == 1:
    data = good[:26]
    code = 56
elif nth == 2:
    data = b''
    code = 56
else:
    data = good[have:]
    code = 0
''', log)
            res = sb.run_install()
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertEqual(self._read_records(log)[-1]['have'], 26)

        with self.subTest('fresh bytes after a corrupt partial are handed to stage 4'):
            sb = InstallerSandbox()
            self.addCleanup(sb.cleanup)
            partial = sb.home / '.local/state/whisptastic/partial/parakeet-compact.part'
            partial.parent.mkdir(parents=True)
            partial.write_bytes(b'CORRUPT-PREFIX-BYTES')
            log = sb.root / 'curl-fresh-drop'
            self._use_smart_curl(sb, """
if nth == 2:
    data = good[:22]
    code = 56
elif nth in (3, 4, 5):
    code = 6
    http_status = '000'
else:
    data = good[have:]
""", log)
            res = sb.run_install()
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertEqual([r['have'] for r in self._read_records(log)], [20, 0, 22, 22, 22, 22])

        with self.subTest('build failure between two tries of the prefetch'):
            sb = InstallerSandbox()
            self.addCleanup(sb.cleanup)
            marker = sb.root / 'between-tries'
            (sb.fakebin / 'cmake').rename(sb.fakebin / 'cmake-real')
            _write_exec(sb.fakebin / 'cmake', f"""#!/usr/bin/python3
import os, pathlib, sys, time
if '--build' in sys.argv:
    deadline = time.monotonic() + 10
    while not pathlib.Path({str(marker)!r}).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    sys.exit(1)
os.execv({str(sb.fakebin / 'cmake-real')!r}, sys.argv)
""")
            self._use_smart_curl(sb, """
data = good[:21]
code = 56
""", sb.root / 'curl-between')
            # The size check right after curl ended: no download job is left for the signal to end.
            _write_exec(sb.fakebin / 'stat', f"""#!/usr/bin/bash
if [[ ${{!#}} == */.download.build.*/*.bin && -s ${{!#}} && ! -e {marker} ]]; then
  : > {marker}
  sleep 2
fi
exec /usr/bin/stat "$@"
""")
            self.assertNotEqual(sb.run_install().returncode, 0)
            self.assertTrue(marker.exists())
            partial = sb.home / '.local/state/whisptastic/partial/parakeet-compact.part'
            self.assertTrue(partial.exists(), 'the downloaded bytes are gone')
            self.assertEqual(partial.read_bytes(), sb.default_model_bytes[:21])

        with self.subTest('prefetch partial preserved across failed build'):
            sb = InstallerSandbox()
            self.addCleanup(sb.cleanup)
            log = sb.root / 'curl-build-fail'
            marker = sb.root / 'prefetch-half'
            fail_build = sb.root / 'fail-build'
            fail_build.touch()
            (sb.fakebin / 'cmake').rename(sb.fakebin / 'cmake-real')
            _write_exec(sb.fakebin / 'cmake', f'''#!/usr/bin/python3
import os, pathlib, sys, time
if '--build' in sys.argv and pathlib.Path({str(fail_build)!r}).exists():
    deadline = time.monotonic() + 10
    while not pathlib.Path({str(marker)!r}).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    sys.exit(1)
os.execv({str(sb.fakebin / 'cmake-real')!r}, sys.argv)
''')
            _write_exec(sb.fakebin / 'curl', f'''#!/usr/bin/python3
import pathlib, sys, time
args = sys.argv[1:]
out = pathlib.Path(args[args.index('-o') + 1])
good = pathlib.Path({str(sb.fakebin / 'default.bin')!r}).read_bytes()
have = out.stat().st_size if '-C' in args and out.exists() else 0
with pathlib.Path({str(log)!r}).open('a', encoding='utf-8') as f:
    f.write(f'{{have}}\\n')
if pathlib.Path({str(fail_build)!r}).exists():
    with out.open('wb') as f:
        f.write(good[:27])
        f.flush()
    pathlib.Path({str(marker)!r}).touch()
    time.sleep(15)
else:
    with out.open('ab' if have else 'wb') as f:
        f.write(good[have:])
''')
            self.assertNotEqual(sb.run_install().returncode, 0)
            models_dir = sb.home / '.local/share/whisptastic/models'
            self.assertEqual(list(models_dir.iterdir()), [])
            fail_build.unlink()
            r2 = sb.run_install()
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertEqual([int(x) for x in log.read_text(encoding='utf-8').splitlines()], [0, 27])
            self.assertEqual((models_dir / 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin').read_bytes(), sb.default_model_bytes)

    def test_git_clone_retries_transient_failure_with_stall_guard(self):
        git_log = self.sb.root / 'git-calls'
        (self.sb.fakebin / 'git').rename(self.sb.fakebin / 'git-real')
        _write_exec(self.sb.fakebin / 'git', f'''#!/usr/bin/bash
set -eu
if [[ ${{1:-}} == clone ]]; then
  printf '%s\\n' "$*" >> {git_log}
  case "$*" in
    *http.lowSpeedLimit=*http.lowSpeedTime=*|*http.lowSpeedTime=*http.lowSpeedLimit=*) ;;
    *) echo "missing git lowSpeed guard" >&2; exit 128 ;;
  esac
  dest="${{@: -1}}"
  count=$(wc -l < {git_log})
  if ((count == 1)); then
    mkdir -p "$dest/.git"
    printf 'partial' > "$dest/partial.tmp"
    echo "fatal: early EOF" >&2
    exit 128
  fi
  if [[ -n $(ls -A "$dest" 2>/dev/null) ]]; then
    echo "fatal: destination path is not an empty directory" >&2
    exit 128
  fi
fi
exec {self.sb.fakebin}/git-real "$@"
''')
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(len(git_log.read_text(encoding='utf-8').splitlines()), 2)

    def test_get_whisptastic_cleans_on_sigterm_and_guards_cache_symlink(self):
        dist, script = self._pack_release()
        env = {'HOME': str(self.sb.home), 'PATH': f'{self.sb.fakebin}:/usr/bin:/bin', 'LANG': 'C.UTF-8',
               'XDG_RUNTIME_DIR': str(self.sb.runtime), 'FAKE_RELEASE_DIR': str(dist)}

        with self.subTest('refuses symlink at ~/.cache/whisptastic'):
            outside = self.sb.root / 'outside-cache'
            outside.mkdir()
            (self.sb.home / '.cache').mkdir(parents=True)
            cache_link = self.sb.home / '.cache/whisptastic'
            cache_link.symlink_to(outside)
            r_sym = subprocess.run(['/usr/bin/bash'], input=script, env=env, capture_output=True, timeout=30,
                                   start_new_session=True)
            self.assertNotEqual(r_sym.returncode, 0)
            self.assertEqual(list(outside.iterdir()), [])
            cache_link.unlink()

        with self.subTest('cleans cache folder on SIGTERM'):
            marker = self.sb.root / 'get-term-ready'
            (self.sb.fakebin / 'curl').rename(self.sb.fakebin / 'curl-orig')
            _write_exec(self.sb.fakebin / 'curl', f'''#!/usr/bin/python3
import pathlib, time
pathlib.Path({str(marker)!r}).touch()
time.sleep(30)
''')
            p = subprocess.Popen(['/usr/bin/bash'], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, env=env, start_new_session=True)
            p.stdin.write(script)
            p.stdin.close()
            deadline = time.monotonic() + 10
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(marker.exists())
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(timeout=10)
            self.assertFalse((self.sb.home / '.cache/whisptastic').exists())
            (self.sb.fakebin / 'curl-orig').rename(self.sb.fakebin / 'curl')

        with self.subTest('allows symlinked ~/.cache'):
            real_cache = self.sb.root / 'real-cache'
            real_cache.mkdir()
            (self.sb.home / '.cache').rmdir()
            (self.sb.home / '.cache').symlink_to(real_cache)
            self._use_smart_curl(self.sb, 'data = good[have:]', self.sb.root / 'get-curl-log')
            res = subprocess.run(['/usr/bin/bash'], input=script, env=env, capture_output=True, timeout=30,
                                 start_new_session=True)
            self.assertEqual(res.returncode, 0, (res.stdout + res.stderr).decode())
            self.assertFalse((real_cache / 'whisptastic').exists())

    def test_get_whisptastic_starts_curl_anew_after_a_failed_lookup(self):
        """Bug seen with real curl 8.18: the one-command install gave up after a 0.2 s connection loss, because curl
        remembers a failed name lookup for 30 s within one process. The stand-in decides once per process and leaves
        --retry without effect, as the real one did."""
        dist, script = self._pack_release()
        env = {'HOME': str(self.sb.home), 'PATH': f'{self.sb.fakebin}:/usr/bin:/bin', 'LANG': 'C.UTF-8',
               'XDG_RUNTIME_DIR': str(self.sb.runtime), 'FAKE_RELEASE_DIR': str(dist)}
        for offline, code, tries in ((1, 0, 2), (99, 1, 4)):
            with self.subTest(failed_lookups=offline):
                log = self.sb.root / f'lookup-{offline}'
                self._use_smart_curl(self.sb, f'''
if 'releases/' in url and nth <= {offline}:
    sys.exit(6)
data = good[have:]
''', log)
                res = subprocess.run(['/usr/bin/bash'], input=script, env=env, capture_output=True, timeout=60,
                                     start_new_session=True)
                out = (res.stdout + res.stderr).decode()
                self.assertEqual(res.returncode, code, out)
                recs = [r for r in self._read_records(log) if 'releases/' in r['url']]
                self.assertEqual(len(recs), tries)
                self.assertTrue(all(r['has_q_first'] for r in recs))
                self.assertEqual('Check your connection to github.com' in out, code == 1)
                self.assertFalse((self.sb.home / '.cache/whisptastic').exists())

    def test_killed_installer_keeps_the_downloaded_bytes(self):
        """Bug from the break test of the first setup: SIGKILL, as on a full memory, runs no trap, and the next run
        deleted what the killed one had loaded."""
        name = 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        size = len(self.sb.default_model_bytes)
        # stage 3 loads in the background of the build, stage 4 when the engine is already there
        cases = ((3, 24, False), (4, 24, False), (4, size, False), (3, 24, True), (4, 24, True))
        for stage, loaded, only_installer in cases:
            with self.subTest(stage=stage, loaded=loaded, only_installer=only_installer):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                (sb.fakebin / 'flock').unlink()  # the real one: the stand-in locks nothing
                model = sb.home / '.local/share/whisptastic/models' / name
                if stage == 4:
                    first = sb.run_install()
                    self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
                    model.unlink()
                ready = sb.root / 'ready'
                _write_exec(sb.fakebin / 'curl', f'''#!/usr/bin/python3
import os, pathlib, sys, time
good = pathlib.Path({str(sb.fakebin / 'default.bin')!r}).read_bytes()
with open(sys.argv[sys.argv.index('-o') + 1], 'wb') as f:
    f.write(good[:{loaded}])
    f.flush()
    pid = pathlib.Path({str(ready)!r} + '.tmp')
    pid.write_text(str(os.getpid()))
    pid.rename({str(ready)!r})
    time.sleep(60)
''')
                env = dict(self._base_env(), HOME=str(sb.home), XDG_RUNTIME_DIR=str(sb.runtime),
                           PATH=f'{sb.fakebin}:{sb.home}/.local/bin:/usr/bin:/bin')
                p = subprocess.Popen(['/usr/bin/bash', str(sb.src / 'install.sh')], env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                try:
                    deadline = time.monotonic() + 20
                    while not ready.exists() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    self.assertTrue(ready.exists())
                    if only_installer:
                        os.kill(p.pid, signal.SIGKILL)
                    else:
                        os.killpg(p.pid, signal.SIGKILL)
                    p.wait(timeout=10)
                    self.assertEqual([f.stat().st_size for f in model.parent.glob(f'.download.*/{name}')], [loaded])
                    log = sb.root / 'curl-rerun'
                    self._use_smart_curl(sb, 'data = good[have:]', log)
                    res = sb.run_install()
                    self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                    self.assertEqual([r['have'] for r in self._read_records(log)], [] if loaded == size else [24])
                    self.assertFalse(Path(f'/proc/{ready.read_text()}/exe').exists(), 'the old download still runs')
                    self.assertEqual(model.read_bytes(), sb.default_model_bytes)
                    self.assertEqual([f.name for f in model.parent.iterdir()], [name])
                finally:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass

    def _kill_installer_when(self, sb, ready):
        """SIGKILL for the installer alone, once ready exists; its children live on until the test ends."""
        env = dict(self._base_env(), HOME=str(sb.home), XDG_RUNTIME_DIR=str(sb.runtime),
                   PATH=f'{sb.fakebin}:{sb.home}/.local/bin:/usr/bin:/bin')
        p = subprocess.Popen(['/usr/bin/bash', str(sb.src / 'install.sh')], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

        def kill_rest():
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.addCleanup(kill_rest)
        deadline = time.monotonic() + 20
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(ready.exists())
        os.kill(p.pid, signal.SIGKILL)
        p.wait(timeout=10)
        return p.pid

    def test_cleanup_leaves_foreign_curl_transfers_running(self):
        """A foreign curl must neither be killed nor keep a writable handle to a promoted model."""
        (self.sb.fakebin / 'flock').unlink()
        models = self.sb.home / '.local/share/whisptastic/models'
        model = models / 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        folder = models / '.download.other'
        partial = self.sb.home / '.local/state/whisptastic/partial/parakeet-compact.part'
        good = self.sb.default_model_bytes
        prefix, tail = good[:24], good[24:].upper()
        self.assertNotEqual(prefix + tail, good)
        with socket.socket() as server:
            server.bind(('127.0.0.1', 0))
            server.listen()
            server.settimeout(10)
            url = f'http://127.0.0.1:{server.getsockname()[1]}/'
            for case, output in (('build', folder / model.name), ('resume', folder / model.name),
                                 ('saved', partial), ('installed', folder / model.name),
                                 ('elsewhere', self.sb.root / 'elsewhere'), ('neighbor', folder / 'other.bin')):
                with self.subTest(case=case):
                    if case in ('resume', 'saved'):
                        model.unlink(missing_ok=True)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    p = subprocess.Popen(['/usr/bin/curl', '-q', '-sN', '-A', f'reference:{folder}', '-o', str(output), url])
                    self.addCleanup(p.wait, timeout=10)
                    self.addCleanup(p.terminate)
                    connection, _ = server.accept()
                    with connection:
                        connection.sendall(f'HTTP/1.1 200 OK\r\nContent-Length: {len(good)}\r\n\r\n'.encode() + prefix)
                        deadline = time.monotonic() + 10
                        while not output.exists() or output.read_bytes() != prefix:
                            if time.monotonic() >= deadline:
                                self.fail('curl did not write the model prefix')
                            time.sleep(0.01)
                        result = self.sb.run_install()
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertIsNone(p.poll(), f'installer stopped curl writing to {output}')
                        connection.sendall(tail)
                        self.assertEqual(p.wait(timeout=10), 0)
                    self.assertEqual(model.read_bytes(), good)
                    self.assertEqual(output.read_bytes(), prefix + tail)
                    output.unlink()

    def test_model_verification_leaves_replaced_paths_alone(self):
        """The final hash used to let setup discard a replaced source or overwrite a new destination."""
        for changed in ('source', 'destination', 'symlink'):
            with self.subTest(changed=changed):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                self.assertEqual(sb.run_install().returncode, 0)
                models = sb.home / '.local/share/whisptastic/models'
                model = models / 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
                model.unlink()
                marker = sb.root / 'replaced'
                _write_exec(sb.fakebin / 'sha256sum', f'''#!/usr/bin/python3
import os, pathlib, sys
src = pathlib.Path(sys.argv[-1]).resolve()
if '/.download.' in str(src) and src.suffix == '.bin':
    replacement = src if {changed!r} == 'source' else src.parent.parent / src.name
    replacement.unlink(missing_ok=True)
    if {changed!r} == 'symlink':
        replacement.symlink_to('other.bin')
    else:
        replacement.write_bytes(b'other download')
    pathlib.Path({str(marker)!r}).write_text(str(replacement))
os.execv('/usr/bin/sha256sum', sys.argv)
''')
                result = sb.run_install()
                self.assertTrue(marker.exists(), result.stdout + result.stderr)
                replaced = Path(marker.read_text())
                if changed == 'symlink':
                    self.assertTrue(replaced.is_symlink())
                    self.assertEqual(os.readlink(replaced), 'other.bin')
                else:
                    self.assertTrue(replaced.is_file(), result.stdout + result.stderr)
                    self.assertEqual(replaced.read_bytes(), b'other download')
                self.assertNotEqual(result.returncode, 0)

    def test_model_cannot_gain_a_writer_during_final_verification(self):
        """A writer that opens during verification could keep changing the model after its read-only rename."""
        attempts = self.sb.root / 'writer-attempts'
        _write_exec(self.sb.fakebin / 'sha256sum', f'''#!/usr/bin/python3
import os, sys
path = os.path.realpath(sys.argv[-1])
if '/.download.' in path and path.endswith('.bin'):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
    except (PermissionError, BlockingIOError):
        result = 'blocked'
    else:
        os.close(fd)
        result = 'opened'
    with open({str(attempts)!r}, 'a') as log:
        print(result, file=log)
os.execv('/usr/bin/sha256sum', sys.argv)
''')
        model = self.sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        for phase in ('engine build', 'model stage'):
            with self.subTest(phase=phase):
                model.unlink(missing_ok=True)
                attempts.write_text('')
                result = self.sb.run_install()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(model.read_bytes(), self.sb.default_model_bytes)
                self.assertEqual(set(attempts.read_text().splitlines()), {'blocked'})

    def test_blocked_partial_and_leftover_folders_preserve_bytes_until_repaired(self):
        """Bug: setup linked a read-only partial to the final file or aborted at rm on the next run."""
        self.assertEqual(self.sb.run_install().returncode, 0)
        models = self.sb.home / '.local/share/whisptastic/models'
        model = models / 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        for folder in (self.sb.home / '.local/state/whisptastic/partial', models / '.partial', models / '.download.old'):
            with self.subTest(folder=folder.name):
                model.unlink()
                folder.mkdir(parents=True, exist_ok=True)
                part = folder / (model.name if folder.name == '.download.old' else 'parakeet-compact.part')
                part.write_bytes(self.sb.default_model_bytes[:28])
                log = self.sb.root / f'calls-{folder.name}'
                self._use_smart_curl(self.sb, 'data = good[have:]', log)
                folder.chmod(0o500)
                try:
                    blocked = self.sb.run_install()
                    self.assertNotEqual(blocked.returncode, 0)
                    self.assertIn(folder.name, blocked.stdout + blocked.stderr)
                    self.assertIn('Restore permissions', blocked.stdout + blocked.stderr)
                    self.assertFalse(log.exists())
                    self.assertFalse(model.exists())
                    self.assertEqual(part.read_bytes(), self.sb.default_model_bytes[:28])
                    self.assertEqual(part.stat().st_nlink, 1)
                finally:
                    folder.chmod(0o700)
                self.assertEqual(self.sb.run_install().returncode, 0)
                self.assertEqual(self._read_records(log)[0]['have'], 28)
                self.assertEqual(model.stat().st_nlink, 1)
                self.assertFalse(part.exists())

    def test_download_remains_recoverable_if_both_save_folders_become_read_only(self):
        """A permissions change during transfer must not let cleanup delete the only saved copy."""
        self.assertEqual(self.sb.run_install().returncode, 0)
        models = self.sb.home / '.local/share/whisptastic/models'
        model = models / 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        model.unlink()
        dirs = (self.sb.home / '.local/state/whisptastic/partial', models / '.partial')
        for folder in dirs:
            folder.mkdir(parents=True, exist_ok=True)
        log = self.sb.root / 'permissions'
        self._use_smart_curl(self.sb, f'''
if nth == 1:
    for folder in {[str(d) for d in dirs]!r}:
        pathlib.Path(folder).chmod(0o500)
    data = good[:23]
    code = 22
    http_status = '403'
else:
    data = good[have:]
''', log)
        try:
            self.assertNotEqual(self.sb.run_install().returncode, 0)
            self.assertFalse(model.exists())
            self.assertTrue(all(d.exists() for d in dirs))
        finally:
            for folder in dirs:
                if folder.exists():
                    folder.chmod(0o700)
        self.assertEqual(self.sb.run_install().returncode, 0)
        self.assertEqual(self._read_records(log)[1]['have'], 23)
        self.assertEqual(model.read_bytes(), self.sb.default_model_bytes)

    def test_orphaned_download_leaves_the_next_runs_bytes_alone(self):
        """Bug from the second break test: the background job of a killed installer removed the bytes that the next
        run had saved. Here it still checks its own finished file, with wrong content, while the next run works."""
        ready, go_on, second_run = (self.sb.root / n for n in ('hashing', 'go-on', 'second-run'))
        _write_exec(self.sb.fakebin / 'sha256sum', f'''#!/usr/bin/bash
file=${{!#}}
[[ $file != /proc/self/fd/* ]] || file=$(readlink "$file")
if [[ $file == */.download.build.* && ! -e {ready} ]]; then
  : > {ready}
  exec 3< "${{!#}}"
  while [[ ! -e {go_on} ]]; do sleep 0.05; done
  exec /usr/bin/sha256sum - <&3
fi
exec /usr/bin/sha256sum "$@"
''')
        (self.sb.fakebin / 'cmake').rename(self.sb.fakebin / 'cmake-real')
        _write_exec(self.sb.fakebin / 'cmake', f'''#!/usr/bin/bash
if [[ $1 == --build && ! -e {second_run} ]]; then
  while [[ ! -e {go_on} ]]; do sleep 0.05; done
  exit 1
fi
exec {self.sb.fakebin}/cmake-real "$@"
''')
        self._use_smart_curl(self.sb, "data = b'x' * len(good)", self.sb.root / 'curl-first')
        group = self._kill_installer_when(self.sb, ready)
        second_run.touch()
        self._use_smart_curl(self.sb, """
data = good[:22] if have == 0 else b''
code = 56
""", self.sb.root / 'curl-second')
        self.assertNotEqual(self.sb.run_install().returncode, 0)
        partial = self.sb.home / '.local/state/whisptastic/partial/parakeet-compact.part'
        self.assertEqual(partial.read_bytes(), self.sb.default_model_bytes[:22])
        go_on.touch()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                os.killpg(group, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            self.fail('the job of the killed installer did not end')
        self.assertTrue(partial.exists(), 'the saved bytes are gone')
        self.assertEqual(partial.read_bytes(), self.sb.default_model_bytes[:22])

    def test_two_signals_at_once_keep_the_downloaded_bytes(self):
        """Bug found while repeating the break test: when two signals came at the same moment, as from a terminal that
        closes, the installer deleted the loaded bytes before the background download had saved them."""
        ready = self.sb.root / 'ready'
        _write_exec(self.sb.fakebin / 'curl', f'''#!/usr/bin/python3
import pathlib, sys, time
pathlib.Path(sys.argv[sys.argv.index('-o') + 1]).write_bytes(b'half')
pathlib.Path({str(ready)!r}).touch()
time.sleep(60)
''')
        (self.sb.fakebin / 'cmake').rename(self.sb.fakebin / 'cmake-real')
        _write_exec(self.sb.fakebin / 'cmake', f'''#!/usr/bin/bash
[[ $1 != --build ]] || exec sleep 60
exec {self.sb.fakebin}/cmake-real "$@"
''')
        env = dict(self._base_env(), HOME=str(self.sb.home), XDG_RUNTIME_DIR=str(self.sb.runtime),
                   PATH=f'{self.sb.fakebin}:{self.sb.home}/.local/bin:/usr/bin:/bin')
        p = subprocess.Popen(['/usr/bin/bash', str(self.sb.src / 'install.sh')], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            deadline = time.monotonic() + 20
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(ready.exists())
            for sig in (signal.SIGSTOP, signal.SIGHUP, signal.SIGTERM, signal.SIGCONT):
                os.killpg(p.pid, sig)
            self.assertIn(p.wait(timeout=15), (129, 143))
        finally:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        partial = self.sb.home / '.local/state/whisptastic/partial/parakeet-compact.part'
        self.assertTrue(partial.exists(), 'the downloaded bytes are gone')
        self.assertEqual(partial.read_bytes(), b'half')

    def test_killed_clone_does_not_hold_the_install_lock(self):
        """Same cause as in the second break test: what loads from the internet kept the lock of a killed installer."""
        (self.sb.fakebin / 'flock').unlink()  # the real one: the stand-in locks nothing
        ready = self.sb.root / 'cloning'
        (self.sb.fakebin / 'git').rename(self.sb.fakebin / 'git-real')
        _write_exec(self.sb.fakebin / 'git', f'''#!/usr/bin/bash
for a; do
  if [[ $a == clone && ! -e {ready} ]]; then : > {ready}; exec sleep 60; fi
done
exec {self.sb.fakebin}/git-real "$@"
''')
        self._kill_installer_when(self.sb, ready)
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_saved_bytes_stay_on_the_disk_of_the_models(self):
        """Bugs from the second break test: with ~/.local/share on another disk, saved bytes were copied between the
        disks. They filled a small home disk, and a small models disk cut them off."""
        other = Path(tempfile.mkdtemp(dir='/dev/shm'))
        self.addCleanup(shutil.rmtree, other, ignore_errors=True)
        self.assertNotEqual(other.stat().st_dev, self.sb.home.stat().st_dev, 'this test needs /dev/shm as a second disk')
        share = self.sb.home / '.local/share'
        share.parent.mkdir(parents=True, exist_ok=True)
        share.symlink_to(other)
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        models = other / 'whisptastic/models'
        model = models / 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        at_home = self.sb.home / '.local/state/whisptastic/partial/parakeet-compact.part'

        with self.subTest('a dropped download is kept beside the models and resumed'):
            model.unlink()
            self._use_smart_curl(self.sb, """
data = good[:25] if have == 0 else b''
code = 56
""", self.sb.root / 'curl-drop')
            self.assertNotEqual(self.sb.run_install().returncode, 0)
            self.assertFalse(at_home.exists())
            log = self.sb.root / 'curl-resume'
            self._use_smart_curl(self.sb, 'data = good[have:]', log)
            res = self.sb.run_install()
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertEqual([r['have'] for r in self._read_records(log)], [25])
            self.assertEqual([f.name for f in models.iterdir()], [model.name])

        with self.subTest('bytes on the home disk are neither moved nor taken off the space needed'):
            model.unlink()
            cat_path = self.sb.src / 'models.json'
            cat = json.loads(cat_path.read_text(encoding='utf-8'))
            cat['models'][0]['bytes'] = 415_611_879
            cat_path.write_text(json.dumps(cat, indent=2), encoding='utf-8')
            at_home.parent.mkdir(parents=True, exist_ok=True)
            with at_home.open('wb') as f:
                f.truncate(300_000_000)
            _write_exec(self.sb.fakebin / 'df', '''#!/usr/bin/bash
printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n/dev/x 498426880 498222080 204800 100%% /x\\n'
''')
            res = self.sb.run_install()
            self.assertIn('not enough free space', res.stderr)
            self.assertEqual(at_home.stat().st_size, 300_000_000)

    def test_leftover_of_a_killed_optional_download_is_cleared(self):
        """Bug from the second break test: once the default model was there, the leftover stayed in models/ for good."""
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        models = self.sb.home / '.local/share/whisptastic/models'
        leftover = models / '.download.killed/ggml-small.bin'
        leftover.parent.mkdir()
        leftover.write_bytes(b'half')
        res = self.sb.run_install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual([f.name for f in models.iterdir()], ['ggml-parakeet-tdt-0.6b-v3-q4_k.bin'])
        partial = self.sb.home / '.local/state/whisptastic/partial/whisper-small.part'
        self.assertEqual(partial.read_bytes(), b'half')

    def test_ctrlc_during_the_check_keeps_a_finished_download(self):
        """Review finding: a file loaded in full was deleted when Ctrl+C came while its checksum was still running."""
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (self.sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin').unlink()
        ready = self.sb.root / 'hashing'
        _write_exec(self.sb.fakebin / 'sha256sum', f'''#!/usr/bin/bash
file=${{!#}}
[[ $file != /proc/self/fd/* ]] || file=$(readlink "$file")
if [[ $file == */.download.* && ! -e {ready} ]]; then : > {ready}; exec sleep 60; fi
exec /usr/bin/sha256sum "$@"
''')
        env = dict(self._base_env(), HOME=str(self.sb.home), XDG_RUNTIME_DIR=str(self.sb.runtime),
                   PATH=f'{self.sb.fakebin}:{self.sb.home}/.local/bin:/usr/bin:/bin')
        p = subprocess.Popen(['/usr/bin/bash', str(self.sb.src / 'install.sh')], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        deadline = time.monotonic() + 20
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(ready.exists())
        os.killpg(p.pid, signal.SIGINT)
        p.wait(timeout=20)
        partial = self.sb.home / '.local/state/whisptastic/partial/parakeet-compact.part'
        self.assertTrue(partial.exists(), 'the finished download is gone')
        self.assertEqual(partial.read_bytes(), self.sb.default_model_bytes)

    def test_saved_bytes_survive_a_refused_build_log(self):
        """Review finding: the saved bytes had already moved into the temporary folder when stage 4 stopped at a build
        log that is a link."""
        first = self.sb.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (self.sb.home / '.local/share/whisptastic/models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin').unlink()
        partial = self.sb.home / '.local/state/whisptastic/partial/parakeet-compact.part'
        partial.parent.mkdir(parents=True, exist_ok=True)
        partial.write_bytes(self.sb.default_model_bytes[:25])
        build_log = self.sb.home / '.local/share/whisptastic/engine/build.log'
        build_log.unlink(missing_ok=True)
        build_log.symlink_to(self.sb.root / 'elsewhere.log')
        self.assertNotEqual(self.sb.run_install().returncode, 0)
        self.assertTrue(partial.exists(), 'the saved bytes are gone')
        self.assertEqual(partial.read_bytes(), self.sb.default_model_bytes[:25])

    def test_free_space_is_measured_where_the_models_go(self):
        """Review finding: with ~/.local/share on another disk, the space of the home disk decided."""
        cat_path = self.sb.src / 'models.json'
        cat = json.loads(cat_path.read_text(encoding='utf-8'))
        cat['models'][0]['bytes'] = 415_611_879
        cat_path.write_text(json.dumps(cat, indent=2), encoding='utf-8')
        share = self.sb.home / '.local/share'
        share.mkdir(parents=True, exist_ok=True)
        ran_clone = self.sb.root / 'ran-clone'
        _write_exec(self.sb.fakebin / 'git', f'''#!/usr/bin/bash
[[ ${{1:-}} != clone ]] || : > {ran_clone}
exit 1
''')
        for home_kb, share_kb, enough in ((204800, 9000000, True), (9000000, 204800, False)):
            with self.subTest(home_kb=home_kb, share_kb=share_kb):
                ran_clone.unlink(missing_ok=True)
                _write_exec(self.sb.fakebin / 'df', f'''#!/usr/bin/bash
free={home_kb}
[[ ${{!#}} != {share}* ]] || free={share_kb}
printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n/dev/x 9999999 1 %s 1%% /x\\n' "$free"
''')
                res = self.sb.run_install(extra_env={'FAKE_CURL_MODE': 'fail'})
                self.assertEqual('not enough free space' in res.stderr, not enough, res.stdout + res.stderr)
                self.assertEqual(ran_clone.exists(), enough)

    def test_disk_space_preflight_blocks_insufficient_space_and_counts_saved_partial(self):
        cat_path = self.sb.src / 'models.json'
        cat = json.loads(cat_path.read_text(encoding='utf-8'))
        cat['models'][0]['bytes'] = 415_611_879
        cat_path.write_text(json.dumps(cat, indent=2), encoding='utf-8')
        _write_exec(self.sb.fakebin / 'df', '''#!/usr/bin/bash
printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n/dev/sda1 498426880 498222080 204800 100%% /home\\n'
''')
        ran_clone = self.sb.root / 'ran-clone'
        (self.sb.fakebin / 'git').rename(self.sb.fakebin / 'git-real')
        _write_exec(self.sb.fakebin / 'git', f'''#!/usr/bin/bash
[[ ${{1:-}} == clone ]] && : > {ran_clone}
exec {self.sb.fakebin}/git-real "$@"
''')
        res = self.sb.run_install()
        self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(ran_clone.exists())
        self.assertIn('not enough free space', (res.stdout + res.stderr).lower())

        # With 300 MB already saved in partial/, 200 MB free is enough for the remaining 116 MB.
        partial = self.sb.home / '.local/state/whisptastic/partial/parakeet-compact.part'
        partial.parent.mkdir(parents=True, exist_ok=True)
        with partial.open('wb') as f:
            f.truncate(300_000_000)
        self.sb.run_install(extra_env={'FAKE_CURL_MODE': 'fail'})
        self.assertTrue(ran_clone.exists())

        # The same for bytes that a killed run left behind.
        leftover = self.sb.home / '.local/share/whisptastic/models/.download.killed/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        leftover.parent.mkdir(parents=True)
        partial.unlink(missing_ok=True)
        with leftover.open('wb') as f:
            f.truncate(300_000_000)
        res = self.sb.run_install(extra_env={'FAKE_CURL_MODE': 'fail'})
        self.assertIn('parakeet-compact: download failed', res.stderr)

    def test_tight_disk_counts_only_a_recovered_installer_download(self):
        """After SIGKILL, disk preflight rejected the rerun before it could stop its surviving curl."""
        (self.sb.fakebin / 'flock').unlink()
        catalog = self.sb.src / 'models.json'
        data = json.loads(catalog.read_text())
        model = data['models'][0]
        model['bytes'] = 415_611_879
        catalog.write_text(json.dumps(data))
        _write_exec(self.sb.fakebin / 'df', '''#!/usr/bin/bash
printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n/dev/sda1 498426880 498222080 204800 100%% /home\\n'
''')
        part = self.sb.home / '.local/share/whisptastic/models/.download.killed' / model['file']
        part.parent.mkdir(parents=True)
        curl = self.sb.root / 'curl'
        _write_exec(curl, '''#!/usr/bin/python3
import sys
with open(sys.argv[-2], 'wb') as f:
    f.truncate(300_000_000)
    print('ready', file=sys.stderr, flush=True)
    sys.stdin.read()
''')
        log = self.sb.root / 'resume'
        self._use_smart_curl(self.sb, 'code = 22; http_status = "403"', log)
        for owned in (False, True):
            with self.subTest(owned=owned):
                with Path(str(part) + '.http').open('wb') as status:
                    p = subprocess.Popen([curl, '-o', part, model['url']], stdin=subprocess.PIPE,
                                         stdout=status if owned else subprocess.DEVNULL, stderr=subprocess.PIPE)
                try:
                    self.assertTrue(select.select([p.stderr], [], [], 5)[0])
                    self.assertEqual(p.stderr.readline(), b'ready\n')
                    self.sb.run_install('--check')
                    self.assertIsNone(p.poll())
                    self.assertEqual(part.stat().st_size, 300_000_000)
                    res = self.sb.run_install()
                    if owned:
                        self.assertNotIn('not enough free space', res.stderr)
                        self.assertEqual(p.wait(timeout=5), -signal.SIGKILL)
                        self.assertEqual(self._read_records(log)[0]['have'], 300_000_000)
                    else:
                        self.assertIn('not enough free space', res.stderr)
                        self.assertIsNone(p.poll())
                        self.assertFalse(log.exists())
                finally:
                    p.communicate(timeout=5)

    def test_missing_read_leases_stop_before_a_download_or_legacy_copy(self):
        """Unsupported leases caused repeated downloads and misleading network and disk errors."""
        for phase in ('build', 'model stage', 'legacy copy'):
            with self.subTest(phase=phase):
                sb = InstallerSandbox()
                self.addCleanup(sb.cleanup)
                models = sb.home / '.local/share/whisptastic/models'
                name = 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
                if phase == 'model stage':
                    self.assertEqual(sb.run_install().returncode, 0)
                    (models / name).unlink()
                if phase == 'legacy copy':
                    legacy = sb.home / '.local/src/whisper.cpp/models' / name
                    legacy.parent.mkdir(parents=True)
                    legacy.write_bytes(sb.default_model_bytes)
                # An unsupported fcntl command gives EINVAL without changing the host's lease settings.
                script = sb.src / 'installer/models.py'
                script.write_text(script.read_text().replace('fcntl.F_SETLEASE', '-1'))
                log = sb.root / 'requests'
                self._use_smart_curl(sb, 'data = good[have:]', log)
                res = sb.run_install()
                self.assertNotEqual(res.returncode, 0)
                self.assertIn('Linux read leases', res.stderr)
                self.assertNotIn('Check your internet', res.stderr)
                self.assertFalse(log.exists())
                self.assertFalse((models / name).exists())
                self.assertEqual(list(models.glob('.download.*')), [])
                self.assertEqual(list(models.glob('.lease.*')), [])
                if phase == 'legacy copy':
                    self.assertEqual(legacy.read_bytes(), sb.default_model_bytes)
                    self.assertNotIn('copying', res.stdout)

    def test_duplicate_model_flag_deduplicates_and_build_log_dir_fails_cleanly(self):
        chk = self.sb.run_install('--check', '--model', 'whisper-small', '--model', 'whisper-small')
        self.assertNotIn('whisper-small, whisper-small', chk.stdout)

        build_log = self.sb.home / '.local/share/whisptastic/engine/build.log'
        build_log.mkdir(parents=True)
        res = self.sb.run_install()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('ERROR', res.stderr)
        self.assertNotIn('Is a directory', res.stderr)


class InstallerWsl2Tests(unittest.TestCase):
    """WSL2 detection, interactive PipeWire bridge config, microphone check, and terminal version note."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)
        self.pulse_sock = self.sb.root / 'PulseServer'
        self._pulse_srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._pulse_srv.bind(str(self.pulse_sock))
        self._pulse_srv.listen(1)
        self.addCleanup(self._pulse_srv.close)
        self.pw_sock = self.sb.runtime / 'pipewire-0'
        self._pw_srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._pw_srv.bind(str(self.pw_sock))
        self._pw_srv.listen(1)
        self.addCleanup(self._pw_srv.close)
        self.bridge_conf = self.sb.home / '.config/pipewire/pipewire.conf.d/60-wslg-microphone.conf'
        script = self.sb.src / 'install.sh'
        text = script.read_text(encoding='utf-8')
        shipped = 'WSLG_PULSE_SOCKET=/mnt/wslg/PulseServer'
        self.assertEqual(text.count(shipped), 1)
        script.write_text(text.replace(shipped, f'WSLG_PULSE_SOCKET={self.pulse_sock}'), encoding='utf-8')
        _write_exec(self.sb.fakebin / 'pw-dump', f'''#!/usr/bin/bash
if [[ -f "{self.bridge_conf}" ]]; then
  printf '[{{"info": {{"props": {{"media.class": "Audio/Source", "node.name": "wslg_microphone"}}}}}}]\\n'
else
  printf '[{{"info": {{"props": {{"media.class": "Audio/Sink", "node.name": "auto_null"}}}}}}]\\n'
fi
''')
        _write_exec(self.sb.fakebin / 'systemctl', '#!/usr/bin/bash\nexit 0\n')

    def _env(self):
        return {
            'HOME': str(self.sb.home),
            'PATH': f'{self.sb.fakebin}:/usr/bin:/bin',
            'LANG': 'C.UTF-8',
            'XDG_RUNTIME_DIR': str(self.sb.runtime),
            'WSL_DISTRO_NAME': 'Ubuntu',
        }

    def test_wsl2_is_found_by_the_kernel_of_the_sandbox_and_not_of_this_computer(self):
        """The installer tests have to give the same results when they run inside WSL2 (request of the maintainer)."""
        plain = self.sb.run_install('--check')
        self.assertNotIn('WSL2 environment detected', plain.stdout)
        self.sb.boot_kernel('6.18.58.1-microsoft-standard-WSL2')
        wsl2 = self.sb.run_install('--check')
        self.assertIn('ok    WSL2 environment detected', wsl2.stdout)

    def test_wsl2_check_mode_reports_missing_bridge_and_terminal_version(self):
        res = self.sb.run_install('--check', extra_env={'WSL_DISTRO_NAME': 'Ubuntu'})
        self.assertIn('ok    WSL2 environment detected', res.stdout)
        self.assertIn('Windows Terminal 1.25', res.stdout)
        self.assertIn('TODO  No PipeWire microphone in WSL2', res.stdout)
        self.assertFalse(self.bridge_conf.exists())

    def test_wsl2_interactive_yes_writes_bridge_and_verifies_microphone(self):
        code, shown = _drive(['/usr/bin/bash', str(self.sb.src / 'install.sh')],
                             self._env(), [(b'Write it now? [y/N]', b'y\r')])
        self.assertEqual(code, 0, shown)
        self.assertTrue(self.bridge_conf.is_file())
        content = self.bridge_conf.read_text(encoding='utf-8')
        self.assertIn('libpipewire-module-pulse-tunnel', content)
        self.assertIn('unix:/mnt/wslg/PulseServer', content)
        self.assertIn('wslg_microphone', content)
        self.assertNotIn('TODO  No PipeWire microphone in WSL2', shown)
        chk = self.sb.run_install('--check', extra_env={'WSL_DISTRO_NAME': 'Ubuntu'})
        self.assertIn('ok    WSL2 microphone arrives in PipeWire', chk.stdout)

    def test_wsl2_does_not_miss_the_pipewire_it_has_just_started(self):
        """In a fresh WSL2 PipeWire was installed a moment ago and runs only after the yes to the bridge."""
        self._pw_srv.close()
        self.pw_sock.unlink()
        _write_exec(self.sb.fakebin / 'systemctl', f'''#!/usr/bin/bash
[[ $2 != restart ]] || /usr/bin/python3 -c 'import socket, sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])' \\
  "{self.pw_sock}"
''')
        code, shown = _drive(['/usr/bin/bash', str(self.sb.src / 'install.sh')],
                             self._env(), [(b'Write it now? [y/N]', b'y\r')])
        self.assertEqual(code, 0, shown)
        self.assertTrue(self.bridge_conf.is_file())
        self.assertNotIn('PipeWire socket not detected', shown)

    def test_wsl2_interactive_no_leaves_config_untouched(self):
        code, shown = _drive(['/usr/bin/bash', str(self.sb.src / 'install.sh')],
                             self._env(), [(b'Write it now? [y/N]', b'n\r')])
        self.assertEqual(code, 0, shown)
        self.assertFalse(self.bridge_conf.exists())
        self.assertIn('TODO  No PipeWire microphone in WSL2', shown)

    def test_wsl2_run_without_a_terminal_installs_and_only_names_the_missing_microphone(self):
        res = self.sb.run_install(extra_env={'WSL_DISTRO_NAME': 'Ubuntu'})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue((self.sb.home / '.local/bin/whisptastic').is_file())
        self.assertIn('TODO  No PipeWire microphone in WSL2', res.stdout)
        self.assertFalse(self.bridge_conf.exists())

    def test_wsl2_never_replaces_a_bridge_file_that_is_already_there(self):
        """The user may have changed it, or keep it as a link into a folder of their own."""
        _write_exec(self.sb.fakebin / 'pw-dump', '#!/usr/bin/bash\necho "[]"\n')
        self.bridge_conf.parent.mkdir(parents=True)
        for kind in ('file', 'link to nowhere'):
            with self.subTest(kind):
                self.bridge_conf.unlink(missing_ok=True)
                if kind == 'file':
                    self.bridge_conf.write_text('# mine\n', encoding='utf-8')
                else:
                    self.bridge_conf.symlink_to('gone')
                code, shown = _drive(['/usr/bin/bash', str(self.sb.src / 'install.sh')], self._env(), [])
                self.assertEqual(code, 0, shown)
                self.assertNotIn('Write it now?', shown)
                self.assertIn('TODO  No PipeWire microphone in WSL2', shown)
                if kind == 'file':
                    self.assertEqual(self.bridge_conf.read_text(encoding='utf-8'), '# mine\n')
                else:
                    self.assertEqual(os.readlink(self.bridge_conf), 'gone')
                    self.assertFalse(self.bridge_conf.exists())

    def test_wsl2_without_the_windows_sound_server_says_how_to_get_it(self):
        self.pulse_sock.unlink()
        code, shown = _drive(['/usr/bin/bash', str(self.sb.src / 'install.sh')], self._env(), [])
        self.assertEqual(code, 0, shown)
        self.assertIn('wsl --update', shown)
        self.assertNotIn('Write it now?', shown)
        self.assertFalse(self.bridge_conf.exists())


if __name__ == '__main__':
    unittest.main()
