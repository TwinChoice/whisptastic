"""The macOS code that runs on any system. Intent (the maintainer's request for macOS support): dictation on macOS
records, recognizes and hands the text over unsent, installing and updating is as safe as on Linux, and mac/README.md
names what is weaker. What needs a Mac is checked by tools/mac on a hosted one."""
import ast
import errno
import importlib.util
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import i18n
import mac_launch
import macos
from test_install import InstallerSandbox, WHISPER_COMMIT, _drive, _write_exec

HERE = Path(__file__).resolve().parent


def mac_backend():
    """A backend of its own with the Mac functions put in, so the one the other tests use stays untouched."""
    spec = importlib.util.spec_from_file_location('backend_for_mac', HERE / 'backend.py')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # on a Mac backend.py looks itself up there while it loads
    spec.loader.exec_module(module)
    macos.replace(module)
    return module


class Folder(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.folder.chmod(0o700)


class BackendTests(Folder):
    @classmethod
    def setUpClass(cls):
        cls.backend = mac_backend()

    def test_file_size_limit_ends_a_writer(self):
        target = self.folder / 'out'
        command = self.backend.limited(['/usr/bin/head', '-c', '4096', '/dev/zero'], 2048)
        with open(target, 'wb') as out:
            result = subprocess.run(command, stdout=out, stderr=subprocess.DEVNULL)
        self.assertEqual(result.returncode, -signal.SIGXFSZ)
        self.assertEqual(target.stat().st_size, 2048)

    def test_the_view_of_a_recording_reads_from_its_own_start(self):
        with mock.patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.folder)), \
                self.backend.anonymous_file(self.folder) as recording:
            recording.write(b'RIFF1234')
            view = self.backend.reopen(recording.fileno())
            try:
                self.assertEqual(os.read(view, 16), b'RIFF1234')
                self.assertEqual(recording.tell(), 8)
                with self.assertRaises(OSError):
                    os.write(view, b'x')
            finally:
                os.close(view)
            self.assertEqual(os.listdir(self.folder), [])

    def test_no_free_descriptor_for_the_view_is_an_ordinary_error(self):
        """Recognizing while recording survives an OSError; any other exception would stop the recording."""
        with mock.patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.folder)), \
                self.backend.anonymous_file(self.folder) as recording:
            recording.write(b'RIFF1234')
            before = resource.getrlimit(resource.RLIMIT_NOFILE)
            free = os.dup(recording.fileno())
            os.close(free)
            try:
                resource.setrlimit(resource.RLIMIT_NOFILE, (free + 1, before[1]))  # room for the copy, not for its view
                with self.assertRaises(OSError) as raised:
                    self.backend.reopen(recording.fileno())
            finally:
                resource.setrlimit(resource.RLIMIT_NOFILE, before)
            self.assertEqual(raised.exception.errno, errno.EMFILE)
            self.assertEqual(os.listdir(self.folder), [])

    def test_a_runtime_folder_others_can_read_is_refused(self):
        with mock.patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.folder)):
            self.assertEqual(self.backend.runtime_dir(), self.folder.resolve())
            self.folder.chmod(0o755)
            with self.assertRaises(self.backend.VoiceError):
                self.backend.runtime_dir()

    def test_refused_microphone_has_its_own_words(self):
        self.assertEqual(self.backend.recorder_error(b'microphone-denied\n'), 'error.mic_permission')
        self.assertIsNone(self.backend.recorder_error(b'error: the input device is gone\n'))

    def test_the_recorder_gets_the_chosen_device_and_no_other(self):
        name = macos.mic_name('AppleUSBAudioEngine:Maker:USB Mic:1100:1', self.backend.NODE_NAME)
        self.assertRegex(name, self.backend.NODE_NAME.pattern)
        command = self.backend.recorder_command(self.folder, name)
        self.assertEqual(command[0], '/usr/bin/sandbox-exec')
        self.assertEqual(command[-3:], ['record', 'AppleUSBAudioEngine:Maker:USB Mic:1100:1', '902'])

    def test_recognition_runs_in_the_sandbox_on_the_processor(self):
        model = self.folder / 'model.bin'
        model.touch()
        for command in (self.backend.parakeet_command(4, model), self.backend.whisper_command('de', 4, model)):
            self.assertEqual(command[0], '/usr/bin/sandbox-exec')
            self.assertIn('-ng', command)

    def test_dictionary_words_are_on_no_command_line(self):
        model = self.folder / 'model.bin'
        model.touch()
        command = self.backend.whisper_command('de', 4, model, prompt='Frau Özdemir')
        self.assertNotIn('Özdemir', ' '.join(map(str, command)))
        options = command[-1]
        self.assertEqual(options.prefix, '@/dev/fd/')
        self.assertEqual(options.data.decode().split('\n')[-2:], ['--prompt', 'Frau Özdemir'])


class DeviceListTests(unittest.TestCase):
    def test_devices_become_microphones(self):
        backend = mac_backend()
        # names and transports as CoreAudio reports them
        inventory = macos.parse_devices([
            {'uid': 'BuiltInMicrophoneDevice', 'name': 'MacBook Pro Microphone', 'transport': 'bltn', 'default': False},
            {'uid': 'AC-12-34-56-78-90:input', 'name': 'AirPods', 'transport': 'blue', 'default': True},
            {'uid': '', 'name': 'broken'},
        ], backend)
        self.assertEqual([(m.name, m.label, m.kind) for m in inventory.microphones],
                         [('BuiltInMicrophoneDevice', 'MacBook Pro Microphone', 'internal'),
                          ('AC-12-34-56-78-90:input', 'AirPods', 'bluetooth')])
        self.assertEqual(inventory.default, 'AC-12-34-56-78-90:input')

    def test_device_uid_fallback_strips_control_and_bidi_characters(self):
        backend = mac_backend()
        spoofed_uid = 'Mic\x1b[31m\u202e\nID'
        invisible_uid = '\x1b\u202e\x07'
        inventory = macos.parse_devices([
            {'uid': spoofed_uid, 'name': '', 'transport': 'usb', 'default': False},
            {'uid': invisible_uid, 'name': '\u202e\x07', 'transport': 'usb', 'default': False},
        ], backend)
        first, second = inventory.microphones
        self.assertEqual(first.label, 'Mic[31mID')
        self.assertEqual(macos.mic_uid(first.name), spoofed_uid)
        self.assertEqual(second.label, second.name)
        self.assertRegex(second.label, backend.NODE_NAME.pattern)
        self.assertEqual(macos.mic_uid(second.name), invisible_uid)


class WordTests(unittest.TestCase):
    def test_mac_texts_name_the_mac_keys(self):
        strings = i18n.mac_strings(i18n.STRINGS)
        self.assertEqual(strings['key.mod.alt']['en'], 'Option')
        self.assertIn('Control+Option+V', strings['info.key.note']['en'])
        self.assertIn('Control+Option+V', strings['info.key.note']['de'])
        texts = [text for value in strings.values() for text in value.values()]
        self.assertFalse([text for text in texts if 'Ctrl+Alt+V' in text or 'Strg+Alt+V' in text])

    def test_notification_text_is_never_part_of_the_script(self):
        command, _options = macos.notification('Draft not taken\nPress "R" \' & do shell script "x"')
        self.assertEqual(command[-2:], ['Draft not taken', 'Press "R" \' & do shell script "x"'])


class LauncherTests(Folder):
    def program(self, folder, name, second_line=''):
        folder.mkdir(exist_ok=True)
        path = folder / name
        path.write_text(f'#!/bin/bash\n{second_line}\n')
        path.chmod(0o755)
        return path

    def test_a_launcher_never_starts_itself(self):
        self.program(self.folder / 'own', 'codex', mac_launch.MARK)
        real = self.program(self.folder / 'real', 'codex')
        path = os.pathsep.join([str(self.folder / 'own'), str(self.folder / 'real')])
        self.assertEqual(mac_launch.find_program('codex', path), str(real))
        with self.assertRaises(mac_launch.Refused) as raised:
            mac_launch.find_program('codex', str(self.folder / 'own'))
        self.assertEqual(raised.exception.status, 127)

    def test_a_draft_folder_stays_while_a_program_holds_it(self):
        work, lock = mac_launch.draft_folder(self.folder, 'aider')
        self.assertRegex(work.name, r'^whisptastic-aider\.[A-Za-z0-9]{8}$')
        mac_launch.remove_unused(work)
        self.assertTrue(work.is_dir())
        (work / 'module-cache').mkdir(mode=0o500)
        os.close(lock)
        mac_launch.remove_unused(work)
        self.assertFalse(work.exists())

    def test_claude_writes_its_draft_into_the_private_folder(self):
        self.program(self.folder / 'bin', 'claude')
        seen = {}

        def relay(args, lock):
            seen.update(args=args, env=dict(os.environ))

        env = {'PATH': str(self.folder / 'bin'), 'XDG_RUNTIME_DIR': str(self.folder), 'EDITOR': 'vim'}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(mac_launch, 'relay', relay):
            mac_launch.main(['claude', '--continue'])
        work = Path(seen['env']['CLAUDE_CODE_TMPDIR'])
        self.assertEqual(work.parent, self.folder.resolve())
        self.assertEqual(seen['env']['WHISPTASTIC_CLAUDE_TMP'], str(work))
        self.assertEqual(seen['env']['VISUAL'], str(HERE / 'agent-editor'))
        self.assertEqual(seen['env']['WHISPTASTIC_USER_EDITOR'], 'vim')
        self.assertEqual(seen['args'], ['--agent', 'claude', '--', str(self.folder / 'bin/claude'), '--continue'])
        self.assertFalse(work.exists())

    def test_the_agent_keeps_the_users_umask(self):
        """What the agent writes for a user with umask 077 stays unreadable to others, as on Linux."""
        self.program(self.folder / 'bin', 'claude')
        seen = []

        def relay(args, lock):
            seen.append(os.umask(0o077))

        self.addCleanup(os.umask, os.umask(0o077))
        env = {'PATH': str(self.folder / 'bin'), 'XDG_RUNTIME_DIR': str(self.folder)}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(mac_launch, 'relay', relay):
            mac_launch.main(['claude'])
        self.assertEqual(seen, [0o077])

    def test_a_leftover_that_cannot_be_changed_does_not_stop_the_next_start(self):
        work, lock = mac_launch.draft_folder(self.folder, 'aider')
        (work / 'made-by-root').mkdir()
        os.close(lock)
        # what chmod answers for a folder another user owns, which a test cannot create
        with mock.patch.object(os, 'chmod', side_effect=PermissionError(1, 'Operation not permitted')):
            fresh, held = mac_launch.draft_folder(self.folder, 'aider')
        os.close(held)
        self.assertTrue(fresh.is_dir())

    def test_opencode_keeps_the_users_keys_and_gets_the_editor_key(self):
        env = {'OPENCODE_CLI_CONFIG_CONTENT': json.dumps({'theme': 'x', 'keybinds': {'prompt.editor': 'ctrl+e'}})}
        mac_launch.opencode_config(env)
        self.assertEqual(json.loads(env['OPENCODE_CLI_CONFIG_CONTENT']),
                         {'theme': 'x', 'keybinds': {'prompt.editor': 'ctrl+e,ctrl+alt+g'}})

    def launch(self, *args, env=()):
        """The launcher's exit status or refusal, and what it handed to the relay."""
        seen = {}

        def relay(command, lock=None):
            seen.update(args=command, env=dict(os.environ))
            return 0

        given = {'PATH': str(self.folder / 'bin'), 'XDG_RUNTIME_DIR': str(self.folder), 'HOME': str(self.folder), **dict(env)}
        with mock.patch.dict(os.environ, given, clear=True), mock.patch.object(mac_launch, 'relay', relay), \
                mock.patch.object(sys, 'stderr'):
            return mac_launch.main(list(args)), seen

    def test_codex_drafts_go_into_a_folder_only_the_user_can_read(self):
        self.program(self.folder / 'bin', 'codex')
        drafts = self.folder / '.codex/editor'
        drafts.mkdir(parents=True)
        drafts.chmod(0o755)  # as Codex leaves it under umask 022
        status, seen = self.launch('codex', 'resume')
        self.assertEqual(status, 0)
        self.assertEqual(drafts.stat().st_mode & 0o777, 0o700)
        self.assertEqual(seen['env']['VISUAL'], str(HERE / 'codex-editor'))
        self.assertEqual(seen['args'], ['--agent', 'codex', '--', str(self.folder / 'bin/codex'), 'resume'])

    def test_a_linked_codex_draft_folder_is_left_alone(self):
        self.program(self.folder / 'bin', 'codex')
        elsewhere = self.folder / 'elsewhere'
        elsewhere.mkdir()
        elsewhere.chmod(0o755)
        (self.folder / '.codex').mkdir()
        (self.folder / '.codex/editor').symlink_to(elsewhere)
        self.launch('codex')
        self.assertEqual(elsewhere.stat().st_mode & 0o777, 0o755)

    def test_a_launcher_inside_its_own_agent_is_refused(self):
        for name, mark in (('codex', {'WHISPTASTIC_CODEX_VOICE': '1'}), ('aider', {'WHISPTASTIC_AGENT_VOICE': ' aider'})):
            with self.subTest(name):
                self.program(self.folder / 'bin', name)
                self.assertEqual(self.launch(name, env=mark), (1, {}))

    def test_a_wrapper_that_calls_the_launcher_again_ends_after_three_starts(self):
        program = self.program(self.folder / 'bin', 'claude')
        status, seen = self.launch('claude', env={'WHISPTASTIC_AGENT_STARTS': f'2:{program}'})
        self.assertEqual((status, seen['env']['WHISPTASTIC_AGENT_STARTS']), (0, f'3:{program}'))
        self.assertEqual(self.launch('claude', env={'WHISPTASTIC_AGENT_STARTS': f'3:{program}'}), (1, {}))

    def test_an_agent_that_dictation_cannot_reach_still_starts(self):
        """OpenCode 1 has no editor to hand a draft to, and an editor command cannot hold a folder with a space."""
        opencode = self.program(self.folder / 'bin', 'opencode', 'echo 1.19.6')
        aider = self.program(self.folder / 'bin', 'aider')
        spaced = self.folder / 'run time'
        spaced.mkdir(mode=0o700)
        for name, program, env in (('opencode', opencode, {}), ('aider', aider, {'XDG_RUNTIME_DIR': str(spaced)})):
            with self.subTest(name), mock.patch.object(os, 'execv', side_effect=SystemExit) as started:
                with self.assertRaises(SystemExit):
                    self.launch(name, '--help', env=env)
                started.assert_called_once_with(str(program), [str(program), '--help'])

    def test_grok_runs_in_minimal_mode_the_only_one_with_an_editor_key(self):
        program = str(self.program(self.folder / 'bin', 'grok'))
        for given in ([], ['-c'], ['--', '--fullscreen']):  # after -- it is the prompt
            with self.subTest(given):
                status, seen = self.launch('grok', *given)
                self.assertEqual((status, seen['args']), (0, ['--agent', 'grok', '--', program, '--minimal', *given]))
        for given, passed in ((['-c', '--minimal'], ['-c', '--minimal']),  # given already
                              (['--', '--minimal'], ['--minimal', '--', '--minimal'])):
            with self.subTest(given):
                _, seen = self.launch('grok', *given)
                self.assertEqual(seen['args'], ['--agent', 'grok', '--', program, *passed])
        with mock.patch.object(os, 'execv', side_effect=SystemExit) as started, self.assertRaises(SystemExit):
            self.launch('grok', '--fullscreen')
        started.assert_called_once_with(program, [program, '--fullscreen'])

    def test_closing_the_terminal_ends_the_agent_and_removes_its_drafts(self):
        """The hang-up reaches launcher and relay together, and undelivered text must not stay behind."""
        share = self.folder / 'share'
        share.mkdir()
        for name in ('mac_launch.py', 'macos.py', 'i18n.py'):
            shutil.copy(HERE / name, share)
        # stands in for the relay, which passes the hang-up on to the agent and ends with it
        (share / 'start_relay.py').write_text(
            'import os, pathlib, signal, sys, time\n'
            'signal.signal(signal.SIGHUP, lambda *_: sys.exit(129))\n'
            'pathlib.Path(os.environ["TMPDIR"], "draft.md").write_text("private words")\n'
            'print("ready", flush=True)\n'
            'time.sleep(60)\n')
        self.program(self.folder / 'bin', 'aider')
        env = {'PATH': str(self.folder / 'bin'), 'XDG_RUNTIME_DIR': str(self.folder), 'HOME': str(self.folder)}
        launcher = subprocess.Popen([sys.executable, '-B', str(share / 'mac_launch.py'), 'aider'], env=env,
                                    stdout=subprocess.PIPE, start_new_session=True)
        self.addCleanup(launcher.stdout.close)
        try:
            self.assertEqual(launcher.stdout.readline(), b'ready\n')
            self.assertEqual(len(list(self.folder.glob('whisptastic-aider.*/draft.md'))), 1)
            os.killpg(launcher.pid, signal.SIGHUP)
            self.assertEqual(launcher.wait(timeout=20), 129)
        finally:
            if launcher.poll() is None:
                os.killpg(launcher.pid, signal.SIGKILL)
                launcher.wait()
        self.assertEqual(list(self.folder.glob('whisptastic-aider.*')), [])


@unittest.skipUnless(sys.platform.startswith('linux'), 'the installer refuses to run here on purpose')
class InstallerTests(Folder):
    def test_the_mac_installer_changes_nothing_on_linux(self):
        result = subprocess.run(['/bin/bash', str(HERE / 'install-macos.sh')], env={'HOME': str(self.folder)},
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('./install.sh', result.stderr)
        self.assertEqual(os.listdir(self.folder), [])

    def run_on_mac(self, *args, apple_chip):
        """The installer on a stand-in Mac whose shell reports x86_64, as Intel Macs and Rosetta terminals do."""
        tools, home = self.folder / 'tools', self.folder / 'home'
        tools.mkdir()
        home.mkdir(exist_ok=True)
        programs = {'uname': '[ "$1" = -m ] && echo x86_64 || echo Darwin',
                    'sysctl': 'echo 1' if apple_chip else 'exit 1',
                    'brew': f'echo "$@" >>"{self.folder}/brew-calls"; exit 1',
                    'xcode-select': 'exit 0'}
        for name, body in programs.items():
            (tools / name).write_text(f'#!/bin/sh\n{body}\n')
            (tools / name).chmod(0o755)
        return subprocess.run(['/bin/bash', str(HERE / 'install-macos.sh'), *args], stdin=subprocess.DEVNULL,
                              env={'HOME': str(home), 'PATH': f'{tools}:/usr/bin:/bin'}, capture_output=True, text=True)

    def assert_refused_as_intel(self, result):
        self.assertEqual(result.returncode, 1)
        self.assertIn('Intel Macs are not supported', result.stderr)
        self.assertEqual(os.listdir(self.folder / 'home'), [])
        self.assertFalse((self.folder / 'brew-calls').exists())

    def test_an_intel_mac_is_refused_before_homebrew_runs(self):
        self.assert_refused_as_intel(self.run_on_mac(apple_chip=False))

    def test_the_check_names_an_intel_mac_too(self):
        self.assert_refused_as_intel(self.run_on_mac('--check', apple_chip=False))

    def test_an_apple_chip_under_rosetta_is_not_taken_for_intel(self):
        result = self.run_on_mac('--check', apple_chip=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('missing packages: python3', result.stdout)

    def test_an_intel_mac_can_still_uninstall(self):
        installed = self.folder / 'home/.local/share/whisptastic'
        installed.mkdir(parents=True)
        result = self.run_on_mac('--uninstall', apple_chip=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(installed.exists())


@unittest.skipUnless(sys.platform.startswith('linux'), 'on a Mac this would install Homebrew packages')
class InstallationTests(unittest.TestCase):
    """install-macos.sh from start to end on a stand-in Mac: Homebrew, the compilers and the download are replaced, the
    script, the files and the commands it writes are the real ones."""

    def setUp(self):
        self.sb = InstallerSandbox()
        self.addCleanup(self.sb.cleanup)
        self.share = self.sb.home / '.local/share/whisptastic'
        self.bin = self.sb.home / '.local/bin'
        self.model = self.share / 'models/ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
        for name in ('install-macos.sh', 'mac_launch.py', 'macos.py'):
            shutil.copy2(HERE / name, self.sb.src / name)
        shutil.copytree(HERE / 'mac', self.sb.src / 'mac')
        self.brew = self.sb.root / 'brew'
        (self.brew / 'bin').mkdir(parents=True)
        # Homebrew's Python; a command of Whisptastic only notes that it was started
        _write_exec(self.brew / 'bin/python3', f'''#!/usr/bin/bash
for arg; do [[ $arg != */mac_launch.py ]] || {{ echo "$@" >> "{self.sb.root}/started"; exit 0; }}; done
exec /usr/bin/python3 "$@"
''')
        for name, body in {
                'uname': '[[ $1 == -m ]] && echo arm64 || echo Darwin',
                'sysctl': 'echo 8',
                'xcode-select': 'exit 0',
                'brew': f'case $1 in --prefix) echo "{self.brew}" ;; list) [[ ! -e "{self.sb.root}/no-$3" ]] ;; '
                        f'install) echo "$@" >> "{self.sb.root}/brew-installs"; rm -f "{self.sb.root}"/no-* ;; esac',
                'stat': '[[ $1 == -f && $2 == %z ]] || exit 64; exec /usr/bin/stat -c %s -- "$3"',
                'shasum': '[[ $1 == -a && $2 == 256 ]] || exit 64; shift 2; exec /usr/bin/sha256sum "$@"',
                'swiftc': 'for ((i = 1; i < $#; i++)); do [[ ${!i} != -o ]] || { ((++i)); touch "${!i}"; chmod 755 "${!i}"; }; done',
        }.items():
            _write_exec(self.sb.fakebin / name, f'#!/usr/bin/bash\n{body}\n')

    def install(self, *args, **env):
        return self.sb.run_install(*args, extra_env=env, script=self.sb.src / 'install-macos.sh')

    def installed(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)

    def home_files(self):
        return {str(path.relative_to(self.sb.home)): (os.readlink(path) if path.is_symlink() else path.read_bytes())
                for path in self.sb.home.rglob('*') if path.is_symlink() or path.is_file()}

    def test_every_module_a_program_imports_is_installed(self):
        """A module added for Linux and missing here would stop the window or the relay from starting on a Mac."""
        self.installed()
        own = {path.stem for path in HERE.glob('*.py')}
        programs = [*self.share.glob('*.py'), *(self.share / name for name in ('agent-editor', 'codex-editor', 'draft-editor'))]
        needed = set()
        for path in programs:
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.Import):
                    needed.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    needed.add(node.module)
        self.assertIn('backend', needed & own)
        self.assertEqual({name for name in needed & own if not (self.share / f'{name}.py').is_file()}, set())

    def test_the_commands_start_the_installed_programs(self):
        self.installed()
        self.assertEqual(self.model.read_bytes(), self.sb.default_model_bytes)
        for command, start in (('whisptastic', 'window'), ('whisptastic-agent', 'claude'), ('codex-voice', 'codex'),
                               ('opencode-voice', 'opencode'), ('aider-voice', 'aider'), ('agy-voice', 'agy'),
                               ('pi-voice', 'pi'), ('omp-voice', 'omp'), ('grok-voice', 'grok')):
            with self.subTest(command):
                given = ['claude', 'a b'] if command == 'whisptastic-agent' else ['a b']
                subprocess.run([self.bin / command, *given], env={'HOME': str(self.sb.home)}, check=True)
                last = (self.sb.root / 'started').read_text().splitlines()[-1]
                self.assertEqual(last, f'-EsB {self.share}/mac_launch.py {start} a b')

    def test_an_update_needs_no_answer_and_no_network(self):
        self.installed()
        settings = self.sb.home / '.config/whisptastic/settings.json'
        settings.parent.mkdir(parents=True)
        settings.write_text('{"ui_language": "de"}')
        (self.share / 'voice.py').write_text('an older version')
        before = self.home_files()
        result = self.install(FAKE_CURL_MODE='fail', FAKE_GIT_FAIL='1', FAKE_CMAKE_FAIL='1')
        self.assertEqual(result.returncode, 0, result.stderr)
        after = self.home_files()
        changed = {name for name in before | after if before.get(name) != after.get(name)}
        # COMMIT needs git, which this run has not got
        self.assertEqual(changed - {'.local/share/whisptastic/COMMIT'}, {'.local/share/whisptastic/voice.py'})
        self.assertEqual((self.share / 'voice.py').read_bytes(), (HERE / 'voice.py').read_bytes())

    def test_a_damaged_or_cut_off_download_never_becomes_the_model(self):
        for mode in ('corrupt', 'truncate', 'fail'):
            with self.subTest(mode):
                self.assertNotEqual(self.install(FAKE_CURL_MODE=mode).returncode, 0)
                self.assertFalse(self.model.exists())
        self.installed()
        self.assertEqual(self.model.read_bytes(), self.sb.default_model_bytes)

    def test_an_engine_update_that_fails_leaves_the_old_engine_in_use(self):
        self.installed()
        current = self.share / 'engine/current'
        old = os.readlink(current)
        self.assertTrue(old.endswith(WHISPER_COMMIT[:12]))
        script = self.sb.src / 'install.sh'
        pin = 'f' * 40
        script.write_text(script.read_text(encoding='utf-8').replace(WHISPER_COMMIT, pin), encoding='utf-8')
        for name, env in (('another commit behind the tag', {}),
                          ('no compiler', {'FAKE_GIT_COMMIT': pin, 'FAKE_CMAKE_FAIL': '1'})):
            with self.subTest(name):
                self.assertNotEqual(self.install(**env).returncode, 0)
                self.assertEqual(os.readlink(current), old)
                self.assertTrue((current / 'build/bin/parakeet-cli').is_file())
        result = self.install(FAKE_GIT_COMMIT=pin)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.readlink(current).endswith(pin[:12]))

    def test_someone_elses_command_stops_the_install_before_any_change(self):
        self.bin.mkdir(parents=True)
        for kind in ('file', 'link to nowhere'):
            with self.subTest(kind):
                foreign = self.bin / 'pi-voice'
                if kind == 'file':
                    foreign.write_text('#!/bin/sh\necho mine\n')
                else:
                    foreign.unlink()
                    foreign.symlink_to('gone')
                before = self.home_files()
                result = self.install()
                self.assertEqual(result.returncode, 1)
                self.assertIn('Nothing was changed', result.stderr)
                self.assertEqual(self.home_files(), before)

    def test_missing_packages_are_installed_only_after_a_yes(self):
        env = {'HOME': str(self.sb.home), 'PATH': f'{self.sb.fakebin}:/usr/bin:/bin', 'LANG': 'C.UTF-8',
               'XDG_RUNTIME_DIR': str(self.sb.runtime)}
        command = ['/usr/bin/bash', str(self.sb.src / 'install-macos.sh')]
        (self.sb.root / 'no-gtk4').touch()
        code, shown = _drive(command, env, [(b'[y/N]', b'\r')])
        self.assertEqual(code, 1, shown)
        self.assertEqual(self.home_files(), {})
        self.assertFalse((self.sb.root / 'brew-installs').exists())
        code, shown = _drive(command, env, [(b'[y/N]', b'y\r')])
        self.assertEqual(code, 0, shown)
        self.assertEqual((self.sb.root / 'brew-installs').read_text(), 'install gtk4\n')

    def test_the_uninstaller_removes_only_what_was_installed(self):
        own = self.sb.home / '.pi/agent/extensions/whisptastic.ts'
        users = self.sb.home / '.omp/agent/extensions/whisptastic.ts'
        own.parent.parent.mkdir(parents=True)
        users.parent.mkdir(parents=True)
        users.write_text('export default () => "my own"\n')
        settings = self.sb.home / '.config/whisptastic/dictionary.txt'
        settings.parent.mkdir(parents=True)
        settings.write_text('Whisptastic\n')
        kept = self.home_files()
        self.installed()
        self.assertTrue(own.is_file())
        self.assertEqual(users.read_text(), 'export default () => "my own"\n')
        foreign = self.bin / 'pi-voice'
        foreign.unlink()
        foreign.write_text('#!/bin/sh\necho mine\n')
        kept['.local/bin/pi-voice'] = foreign.read_bytes()
        result = self.install('--uninstall')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.home_files(), kept)
        self.assertFalse(self.share.exists())

    def test_a_linked_program_folder_is_never_written_or_removed(self):
        elsewhere = self.sb.root / 'elsewhere'
        elsewhere.mkdir()
        (elsewhere / 'photo.jpg').write_bytes(b'mine')
        self.share.parent.mkdir(parents=True)
        self.share.symlink_to(elsewhere)
        for args in ([], ['--uninstall']):
            with self.subTest(args):
                result = self.install(*args)
                self.assertEqual(result.returncode, 1)
                self.assertIn('Nothing was changed', result.stderr)
                self.assertEqual(os.listdir(elsewhere), ['photo.jpg'])
                self.assertTrue(self.share.is_symlink())


if __name__ == '__main__':
    unittest.main()
