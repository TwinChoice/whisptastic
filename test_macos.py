"""The macOS code that runs on any system. Intent (WHIS-85 goal): dictation on macOS records, recognizes and hands the
text over unsent, with the limits of the trial's findings. What needs a Mac is checked by tools/mac on a hosted one."""
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import i18n
import mac_launch
import macos

HERE = Path(__file__).resolve().parent


def mac_backend():
    """A backend of its own with the Mac functions put in, so the one the other tests use stays untouched."""
    spec = importlib.util.spec_from_file_location('backend_for_mac', HERE / 'backend.py')
    module = importlib.util.module_from_spec(spec)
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


if __name__ == '__main__':
    unittest.main()
