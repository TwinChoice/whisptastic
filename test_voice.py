# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""No microphone, terminal injection, clipboard, or model network calls in these tests."""
import array
import ast
import atexit
import contextlib
import errno
import fcntl
import hashlib
import io
import math
import json
import itertools
import os
import random
import re
from pathlib import Path
import select
import shlex
import shutil
import signal
import stat
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tty
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, MagicMock, Mock, call, patch
import wave

import backend
import i18n
import voice
from gi.repository import Gio, GLib  # after voice, which sets the backend before GTK loads

i18n.set_language('de')  # the assertions below read German texts; English has its own tests

# Never touch the real user preferences from tests.
voice.SETTINGS = Path(backend.runtime_dir()) / f'whisptastic-test-{os.getpid()}' / 'settings.json'
import bridge
import dictionary
import hotkey
dictionary.PATH = voice.SETTINGS.parent / 'dictionary.txt'
hotkey.SETTINGS = voice.SETTINGS
hotkey.desktop_owner = lambda name: None  # never ask the real desktop from tests
import relay
import relay as relay_program  # for tests whose local `relay` is a Relay
import ipc
# Tests may run inside whisptastic-agent claude (also install.sh --self-test runs them). The daemon is found by the
# runtime folder alone, so the tests keep their own: else they would talk to the daemon that serves that real session.
TEST_RUNTIME = Path(tempfile.mkdtemp(dir=backend.runtime_dir(), prefix='whisptastic-test-ipc-'))
atexit.register(shutil.rmtree, TEST_RUNTIME, True)
ipc.runtime_dir = lambda: TEST_RUNTIME
start_daemon_program = ipc.start_daemon


def start_test_daemon():
    # a daemon a test starts as a program has to listen where the tests look for it
    with patch.dict(os.environ, XDG_RUNTIME_DIR=str(TEST_RUNTIME)):
        start_daemon_program()


ipc.start_daemon = start_test_daemon
os.environ.pop('WHISPTASTIC_RELAY', None)  # nor act for that session's relay
# An installed Right Ctrl service hears the user's real keyboard. Tests that need one bring their own (ServiceStandIn).
os.environ['SSH_CONNECTION'] = 'test'
# A window needs the private screen that tools/sealed.sh starts. Without one these classes skip with that reason; they
# never fall back to a display in reach.
needs_screen = unittest.skipUnless(os.environ.get('WAYLAND_DISPLAY'),
                                   'no private screen: tools/sealed.sh could not start one (SEALED_SCREEN=off?)')


class BackendTests(unittest.TestCase):
    def test_text(self):
        self.assertEqual(backend.clean_text(b' A\n\t B\r\n'), 'A B')
        self.assertEqual(backend.clean_text(b'/voice'), 'Diktat: /voice')
        for bad in (b'', b'[BLANK_AUDIO]', b'(Musik)', b'abc\x1b[201~', b'\xff', b'A' * (backend.MAX_TEXT + 1)):
            with self.subTest(bad=bad[:10]), self.assertRaises(backend.VoiceError):
                backend.clean_text(bad)

    def test_invisible_characters_are_removed_instead_of_discarding_the_text(self):
        # soft hyphen, zero-width space and joiners, byte order mark, direction marks and an override
        hidden = '\ufeffDas ist ein Donau\u00addampf\u200bschiff\u200c, \u200ewirklich\u200f \u202etoll\u200d.'
        self.assertEqual(backend.clean_text(hidden.encode()), 'Das ist ein Donaudampfschiff, wirklich toll.')
        self.assertEqual(backend.clean_text('\u200b/clear'.encode()), 'Diktat: /clear')  # none hides a command

    def test_progress_reader(self):
        progress = backend.ProgressReader()
        self.assertIsNone(progress.feed(b'sensitive diagnostic 29%\nwhisper_print_progress_callback: pro'))
        self.assertEqual(progress.feed(b'gress =   7%\n'), 7)
        self.assertEqual(progress.feed(b'whisper_print_progress_callback: progress = 101%\n'), 7)
        self.assertEqual(progress.feed(b'whisper_print_progress_callback: progress =   1%\n'), 7)

    def test_wav(self):
        pcm = b'\x01\x00\x02\x00'
        with wave.open(io.BytesIO(backend.wave_header(len(pcm)) + pcm)) as f:
            self.assertEqual((f.getnchannels(), f.getframerate(), f.getsampwidth()), (1, 16000, 2))
            self.assertEqual(f.readframes(2), pcm)

    def test_runtime_dir_asks_findmnt_once_and_never_caches_a_refusal(self):
        real = backend.runtime_dir()
        backend.TMPFS_SEEN.clear()
        try:
            with patch('backend.subprocess.check_output', return_value='ext4\n') as findmnt:
                with self.assertRaises(backend.VoiceError):
                    backend.runtime_dir()
                with self.assertRaises(backend.VoiceError):
                    backend.runtime_dir()
                self.assertEqual(findmnt.call_count, 2)
            with patch('backend.subprocess.check_output', return_value='tmpfs\n') as findmnt:
                self.assertEqual([backend.runtime_dir() for _ in range(5)], [real] * 5)
                self.assertEqual(findmnt.call_count, 1)
        finally:
            backend.TMPFS_SEEN.clear()

    def test_lock_and_anonymous_inode(self):
        # Private lock directory: independent of a VOX window that may be open right now.
        runtime = Path(backend.runtime_dir()) / f'whisptastic-locktest-{os.getpid()}'
        runtime.mkdir(mode=0o700)
        self.addCleanup(lambda: (runtime / 'whisptastic.lock').unlink(missing_ok=True) or runtime.rmdir())
        fd = backend.lock_runtime(runtime)
        try:
            with self.assertRaises(backend.VoiceError):
                backend.lock_runtime(runtime)
            with backend.anonymous_file(runtime) as f:
                s = os.fstat(f.fileno())
                self.assertEqual((stat.S_IMODE(s.st_mode), s.st_nlink), (0o600, 0))
        finally:
            os.close(fd)
        os.close(backend.lock_runtime(runtime))

    def test_empty_and_silent_audio(self):
        audio = backend.Audio(backend.runtime_dir())
        try:
            with self.assertRaises(backend.VoiceError):
                audio.transcribe('de')
            audio.wav.write(bytes(400))
            audio.segments = 1
            with self.assertRaisesRegex(backend.VoiceError, 'stumm'):
                audio.transcribe('de')
        finally:
            audio.close()

    def test_size_survives_close(self):
        # The preview reads the recording length after the transcript closed the audio file.
        audio = backend.Audio(backend.runtime_dir())
        audio.wav.write(bytes(3200))
        audio.close()
        self.assertEqual(audio.size, 3200)
        audio.close()  # closing twice is harmless

    def without_process_group(self):
        patcher = patch('backend.os.killpg')  # a stand-in process has none
        patcher.start()
        self.addCleanup(patcher.stop)

    def stopping_audio(self, seconds, started_ago, first_data_ago, wait):
        self.without_process_group()
        audio = backend.Audio(backend.runtime_dir())
        audio.offset = audio.wav.tell()
        audio.wav.write(bytes(int(seconds * backend.RATE) * 2))
        now = time.monotonic()
        audio.started, audio.first_data_at = now - started_ago, now - first_data_ago
        audio.seen_size, audio.grew_at = os.fstat(audio.wav.fileno()).st_size, now
        audio.proc, audio.control = Mock(), Mock()
        audio.proc.poll.return_value = None
        results = iter(wait)

        def wait_once(timeout=None):
            result = next(results, 0)  # later waits (close_process) find the process gone
            if isinstance(result, BaseException):
                raise result
            return result
        audio.proc.wait.side_effect = wait_once
        audio.diagnostics = backend.anonymous_file(backend.runtime_dir())
        return audio

    def test_stop_keeps_audio_of_a_slow_starting_device(self):
        # Bluetooth: first samples 0.5 s after the recorder started, then 0.9 s of speech.
        audio = self.stopping_audio(0.9, started_ago=1.4, first_data_ago=0.9, wait=[0])
        try:
            self.assertTrue(audio.stop())
            self.assertEqual(audio.segments, 1)
        finally:
            audio.close()

    def test_stop_keeps_audio_when_the_recorder_shuts_down_slowly(self):
        audio = self.stopping_audio(1.0, started_ago=1.0, first_data_ago=1.0,
                                    wait=[subprocess.TimeoutExpired('pw-record', 1), 0])
        try:
            self.assertTrue(audio.stop())
        finally:
            audio.close()

    def test_stop_drops_a_half_sample_after_a_slow_shutdown(self):
        audio = self.stopping_audio(1.0, started_ago=1.0, first_data_ago=1.0,
                                    wait=[subprocess.TimeoutExpired('pw-record', 1), 0])
        audio.wav.write(b'\x01')  # killed in the middle of a sample
        try:
            self.assertTrue(audio.stop())
            self.assertEqual(audio.size % 2, 0)
            self.assertEqual(audio.wav.tell(), os.fstat(audio.wav.fileno()).st_size)
        finally:
            audio.close()

    def test_final_recorder_block_crossing_the_limit_remains_transcribable(self):
        """A block written during stop must not make the recording impossible to retry."""
        speech = LongRecordingTests.VOICE
        audio = self.stopping_audio(len(speech) / (backend.RATE * 2), 1.4, 1.4, [])
        self.addCleanup(audio.close)
        audio.wav.seek(audio.offset)
        audio.wav.write(speech)
        audio.seen_size = os.fstat(audio.wav.fileno()).st_size
        def final_block(timeout=None):
            audio.wav.write(speech)
            audio.proc.wait.side_effect = None
            return 0

        audio.proc.wait.side_effect = final_block
        given = []

        def recognize(args, stdin=None, stdout=None, stderr=None):
            with os.fdopen(os.dup(stdin), 'rb') as source:
                given.append(source.read()[44:])
            stdout.write(b'The whole take.\n')
            proc = Mock()
            proc.poll.return_value = 0
            proc.stderr.fileno.return_value = os.open('/dev/null', os.O_RDONLY)
            self.addCleanup(os.close, proc.stderr.fileno.return_value)
            return proc

        with patch('backend.MAX_AUDIO', len(speech) + len(speech) // 2), \
             patch('backend.spawn', side_effect=recognize), patch('backend.model_ready', return_value=True), \
             patch('backend.gpu_device', return_value=None):
            self.assertTrue(audio.stop())
            self.assertEqual(audio.size, len(speech) * 2)
            audio.transcribe('en')
            self.assertEqual(audio.transcript(), 'The whole take.')
            self.assertEqual(b''.join(given), speech * 2)

    def test_stop_still_rejects_lost_samples(self):
        audio = self.stopping_audio(0.3, started_ago=2.0, first_data_ago=2.0, wait=[0])
        try:
            with self.assertRaises(backend.VoiceError):
                audio.stop()
        finally:
            audio.close()

    def test_lost_release(self):
        self.without_process_group()
        audio = backend.Audio(backend.runtime_dir())
        audio.proc = Mock()
        audio.proc.poll.return_value = None
        audio.started = 0
        try:
            with patch('backend.time.monotonic', return_value=backend.HOLD_SECONDS):
                with self.assertRaisesRegex(backend.VoiceError, 'Sicherheitsstopp'):
                    audio.check_capture()
        finally:
            audio.close()

    def test_frames_read_every_new_frame_once(self):
        audio = backend.Audio(backend.runtime_dir())
        try:
            audio.offset = audio.level_end = audio.wav.tell()
            self.assertIsNone(audio.frames())  # not recording
            audio.proc = Mock()
            frame = backend.FRAME_SAMPLES
            audio.wav.write(bytes(frame * 2) + b'\x00\x40\x00\xc0' * (frame // 2) + bytes(300))  # silent, loud, partial
            audio.wav.flush()
            silent, loud = audio.frames()
            self.assertEqual(silent, (-100.0, -100.0))
            self.assertAlmostEqual(loud[0], -6.02, places=1)  # sample peak
            self.assertGreater(loud[1], -9.0)  # alternating +-0.5: high frequency passes the 100 Hz high-pass
            self.assertEqual(audio.frames(), [])  # the partial frame waits for the rest
            audio.wav.write(bytes(frame * 2 - 300))
            audio.wav.flush()
            self.assertEqual(len(audio.frames()), 1)
        finally:
            audio.proc = None
            audio.close()

    def test_frames_after_backlog_and_second_segment(self):
        audio = backend.Audio(backend.runtime_dir())
        try:
            audio.offset = audio.level_end = audio.wav.tell()
            audio.proc = Mock()
            audio.wav.write(bytes(backend.FRAME_BYTES * 100))  # 2.5 s backlog
            audio.wav.flush()
            self.assertEqual(len(audio.frames(max_seconds=1.0)), 40)  # only the newest second
            audio.offset = audio.wav.tell()  # what start() does for the next segment
            audio.level_end, audio.hp_state = audio.offset, (None, 0.0)
            audio.wav.write(b'\x00\x10' * backend.FRAME_SAMPLES)  # constant DC offset
            audio.wav.flush()
            (peak, voice_db), = audio.frames()
            self.assertLess(voice_db, -60)  # DC is not voice, no first-frame jump
        finally:
            audio.proc = None
            audio.close()

    def test_voice_level_ignores_rumble(self):
        def level(freq):
            audio = backend.Audio(backend.runtime_dir())
            try:
                audio.offset = audio.level_end = audio.wav.tell()
                audio.proc = Mock()
                samples = array.array('h', (int(8000 * math.sin(2 * math.pi * freq * n / backend.RATE))
                                            for n in range(backend.RATE // 2)))
                audio.wav.write(samples.tobytes())
                audio.wav.flush()
                return audio.frames()[-1][1]
            finally:
                audio.proc = None
                audio.close()
        self.assertGreater(level(1000) - level(30), 10)


    def test_stalled_microphone_is_detected(self):
        audio = backend.Audio(backend.runtime_dir())
        try:
            audio.proc = Mock()
            audio.proc.poll.return_value = None
            audio.offset, audio.started = audio.wav.tell(), voice.time.monotonic()
            audio.seen_size, audio.grew_at = audio.offset, audio.started
            audio.wav.write(bytes(3200))
            audio.check_capture()  # growing: fine
            audio.grew_at -= backend.STALL_SECONDS + 0.1
            with self.assertRaisesRegex(backend.VoiceError, 'Mikrofon getrennt'):
                audio.check_capture()
        finally:
            audio.proc = None
            audio.close()

    def test_a_stop_before_the_first_samples_is_too_short_not_broken(self):
        """Asked for: a double click never ends in an error. A headset may need a second for its first samples."""
        for after, short in ((0.3, True), (1.4, True), (1.6, False)):
            audio = backend.Audio(backend.runtime_dir())
            try:
                audio.offset, audio.open_segment = audio.wav.tell(), True
                audio.started = audio.grew_at = voice.time.monotonic() - after
                audio.diagnostics, audio.control = backend.anonymous_file(audio.path), Mock()
                audio.proc = Mock(stderr=None, **{'poll.return_value': None})

                def ended(timeout, proc=audio.proc):
                    proc.poll.return_value = 1
                    return 1
                audio.proc.wait.side_effect = ended
                if short:
                    self.assertFalse(audio.stop(), after)
                else:
                    with self.assertRaisesRegex(backend.VoiceError, i18n.t('error.incomplete')):
                        audio.stop()
                self.assertEqual((audio.size, audio.segments), (0, 0))
            finally:
                audio.close()

    def test_recognition_blocked_by_the_system_names_the_way_out(self):
        """Asked for: every failure of a dictation says what to do. Ubuntu's AppArmor stops bwrap with this line."""
        for gpu in (False, True):
            audio = backend.Audio(backend.runtime_dir())
            try:
                audio.attempt = ('de', {'model': 'ggml-small.bin', 'threads': 2, 'gpu': gpu})
                audio.pieces, audio.piece, audio.texts, audio.out = [(0, 0)], 0, [], backend.anonymous_file(audio.path)
                audio.proc = subprocess.Popen(
                    ['/bin/sh', '-c', 'echo "bwrap: setting up uid map: Permission denied" >&2; exit 1'],
                    stderr=subprocess.PIPE)
                os.set_blocking(audio.proc.stderr.fileno(), False)
                audio.proc.wait()
                with patch.object(audio, 'run_engine') as again, \
                        self.assertRaisesRegex(backend.VoiceError, 'install.sh'):
                    audio.progress()  # the window looks at the progress first
                    audio.transcript()
                again.assert_not_called()  # the same sandbox would be blocked again
            finally:
                audio.close()

    def test_a_fault_keeps_the_failed_take_as_a_segment(self):
        audio = backend.Audio(backend.runtime_dir())
        try:
            audio.wav.write(b'\x01\x00' * 1600)
            audio.segments = 1
            audio.offset, audio.open_segment = audio.wav.tell(), True
            audio.wav.write(b'\x02\x00' * 999 + b'\x02')  # second take, cut inside a sample
            self.assertTrue(audio.keep())
            self.assertEqual((audio.size, audio.segments), (3200 + 1998, 2))
            self.assertTrue(audio.keep())  # no open take any more: nothing is counted twice
            self.assertEqual((audio.size, audio.segments), (3200 + 1998, 2))
        finally:
            audio.close()

    def test_a_recorder_that_will_not_end_is_never_taken_for_a_finished_recording(self):
        """What was recorded is kept, in a file that a recorder which may still be writing cannot reach."""
        audio = backend.Audio(backend.runtime_dir())
        self.addCleanup(audio.close)
        audio.wav.write(b'\x01\x00' * 16000)
        audio.offset, audio.open_segment, audio.started = 44, True, time.monotonic() - 1
        recorder = Mock(pid=2 ** 22 + 1, stderr=None)  # above the largest process id: nothing real is signalled
        recorder.poll.return_value = None
        recorder.wait.side_effect = subprocess.TimeoutExpired('pw-record', 1)
        audio.proc, audio.control = recorder, Mock()
        audio.diagnostics = backend.anonymous_file(audio.path)
        recorders_file = os.dup(audio.wav.fileno())
        self.addCleanup(os.close, recorders_file)
        with patch.object(backend.os, 'killpg'):
            with self.assertRaisesRegex(backend.VoiceError, 'hängt'):
                audio.stop()
            self.assertTrue(audio.keep())
        os.write(recorders_file, b'\x02\x00' * 100)  # what it still writes before it ends
        self.assertEqual((audio.size, audio.segments), (32000, 1))
        self.assertEqual(os.pread(audio.wav.fileno(), 40000, 44), b'\x01\x00' * 16000)

    def test_gpu_failure_is_retried_on_the_cpu(self):
        audio = backend.Audio(backend.runtime_dir())
        commands, stdins = [], []
        def fake_spawn(cmd, **kw):
            commands.append(cmd)
            # the engine reads the recording but can never change it for the CPU retry
            stdin = kw['stdin'] if isinstance(kw['stdin'], int) else kw['stdin'].fileno()
            # read like the engine does, from the current offset: each try must start at the header
            stdins.append((fcntl.fcntl(stdin, fcntl.F_GETFL) & os.O_ACCMODE, os.read(stdin, 4)))
            proc = Mock()
            proc.poll.return_value = 1 if len(commands) == 1 else 0
            proc.stderr.fileno.return_value = os.open('/dev/null', os.O_RDONLY)
            return proc
        try:
            audio.wav.write(b'\x01\x00' * 1600)
            audio.segments = 1
            options = {'model': 'ggml-small.bin', 'threads': 4, 'gpu': True}
            gpu = (Path('/dev/dri/renderD128'), Path('/sys/devices/x'))
            with patch('backend.spawn', side_effect=fake_spawn), patch('backend.gpu_device', return_value=gpu), \
                    patch('backend.kill'), patch('backend.model_ready', return_value=True):
                audio.transcribe('de', options)
                self.assertEqual(audio.wav.tell(), os.fstat(audio.wav.fileno()).st_size)  # a next take appends
                self.assertIsNone(audio.transcript())  # GPU run failed -> CPU retry started
                audio.out.write(b'Hallo Welt')
                self.assertEqual(audio.transcript(), 'Hallo Welt')
            self.assertNotIn('-ng', commands[0])
            self.assertIn('-ng', commands[1])
            self.assertEqual(stdins, [(os.O_RDONLY, b'RIFF')] * 2)
            for cmd in commands:
                self.assertEqual(cmd[:2], ['/usr/bin/prlimit', f'--fsize={backend.ENGINE_FILE_LIMIT}'])
        finally:
            audio.proc = None
            audio.close()

    def test_child_core_limit_respects_a_hard_zero(self):
        """a hard limit of 0 cannot be raised to the kernel's no-report mark of 1."""
        import resource
        shown = subprocess.check_output(backend.limited([sys.executable, '-c',
            'import resource; print(resource.getrlimit(resource.RLIMIT_CORE))'], 1024), text=True)
        self.assertEqual(shown.strip(), '(0, 0)' if resource.getrlimit(resource.RLIMIT_CORE)[1] == 0 else '(1, 1)')

    def test_recorder_runs_with_file_size_limit(self):
        audio = backend.Audio(backend.runtime_dir())
        try:
            with patch('backend.spawn') as spawn:
                spawn.return_value.stdin = Mock()
                audio.start('alsa_input.test')
            cmd = spawn.call_args[0][0]
            self.assertEqual(cmd[:2], ['/usr/bin/prlimit', f'--fsize={backend.RECORDER_FILE_LIMIT}'])
            self.assertIn('--target=alsa_input.test', cmd)
        finally:
            audio.proc = audio.control = None
            audio.close()

    def test_missing_model_gives_a_clear_message(self):
        with tempfile.TemporaryDirectory() as empty, patch('backend.MODELS', Path(empty)), \
                self.assertRaisesRegex(backend.VoiceError, 'Kein Sprachmodell'):
            backend.transcriber_command('de', {'model': 'ggml-small.bin', 'threads': 4, 'gpu': False})

    def test_engine_options_reject_unknown_values(self):
        bad = {'model': '../../etc/passwd', 'threads': True, 'gpu': 'yes'}
        with patch.object(Path, 'is_file', return_value=True):  # also on a PC without models yet
            self.assertEqual(backend.engine_options(bad), backend.DEFAULT_ENGINE)
        self.assertEqual(backend.engine_options({'threads': 99})['threads'], backend.DEFAULT_ENGINE['threads'])

    def test_gpu_sandbox_exposes_only_render_node(self):
        model = backend.MODELS / 'ggml-small.bin'
        gpu = (Path('/dev/dri/renderD128'), Path('/sys/devices/x'))
        cmd = backend.whisper_command('de', 4, model, gpu=gpu)
        pk = backend.parakeet_command(4, model, gpu=gpu)
        for args in (cmd, pk):
            devices = [args[i + 2] for i, a in enumerate(args) if a == '--dev-bind']
            self.assertEqual(devices, ['/dev/dri/renderD128'])
            self.assertNotIn('-ng', args)
            self.assertIn('--unshare-all', args)
            self.assertNotIn('--share-net', args)
        self.assertIn('-ng', backend.parakeet_command(4, model, gpu=None))
        self.assertIn('--new-session', cmd)

    def test_every_sandbox_seals_dev_and_caps_its_tmpfs(self):
        """bwrap's --dev /dev is a writable tmpfs without a size limit and --remount-ro / does not reach it: a
        hostile engine could fill the RAM with many files below the per-file limit."""
        model = backend.MODELS / 'ggml-small.bin'
        gpu = (Path('/dev/dri/renderD128'), Path('/sys/devices/x'))
        commands = [backend.whisper_command('de', 4, model, gpu=g) for g in (None, gpu)]
        commands += [backend.parakeet_command(4, model, gpu=g) for g in (None, gpu)]
        commands.append(backend.parakeet_command(4, model, gpu=gpu, warm_up=True))
        commands.append(backend.recorder_command(Path('/tmp'), 'alsa_input.test'))
        for args in commands:
            box = args[:args.index('--')]
            self.assertEqual(box[-4:], ['--remount-ro', '/dev', '--remount-ro', '/'])  # after every mount into /dev
            for i, a in enumerate(box):
                if a == '--tmpfs':
                    self.assertEqual(box[i - 2], '--size', box[i + 1])

    def engine_environment(self, pressure=None, share=0.5):
        """What an engine finds in its environment when /proc/pressure/cpu says this, or cannot be read (None), and a
        thread gets this share of a processor. Outside WSL2: there the threads sleep whatever these two say, which
        Wsl2SupportTests owns."""
        require_bubblewrap(self)
        now = itertools.count()
        clock = SimpleNamespace(monotonic=lambda: next(now) / 1000, thread_time=lambda: next(now) / 1000 * share)
        file = Path(backend.runtime_dir()) / f'whisptastic-pressuretest-{os.getpid()}'
        if pressure is not None:
            file.write_text(pressure)
            self.addCleanup(file.unlink, missing_ok=True)
        with patch.object(backend, 'CPU_PRESSURE', file, create=True), patch.object(backend, 'time', clock), \
                patch.object(backend, 'is_wsl', return_value=False), \
                patch.object(backend, 'seccomp_args', return_value=[]):  # only spawn can hand the filter on
            args, _ = backend.engine_base(())
        engine = [*backend.readonly(backend.tool('bash'), '/bin/bash'), *backend.SEAL, '--', '/bin/bash', '-c', 'export -p']
        result = subprocess.run(args + engine, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={'SECRET': 'x'}, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return set(result.stdout.decode().splitlines())

    def test_engine_threads_sleep_while_they_wait_beside_a_busy_computer(self):
        """They spun until a build let the thread they waited for run: a sentence took 53 seconds instead of 5."""
        line = 'some avg10={} avg60=0.00 avg300=0.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n'
        busy, free = (self.engine_environment(line.format(share)) for share in ('20.00', '19.99'))
        self.assertEqual(busy - free, {'declare -x OMP_WAIT_POLICY="passive"'})
        self.assertEqual(free - busy, set())
        self.assertNotIn('SECRET', str(busy))

    def test_engine_threads_wait_as_before_beside_work_of_low_priority(self):
        """It counts as pressure, but the engine pushes it aside: sleeping threads took up to three times as long."""
        self.assertNotIn('OMP_WAIT_POLICY', str(self.engine_environment('some avg10=50.00 avg60=0.00\n', share=0.9)))

    def test_engine_threads_wait_as_before_when_the_load_is_unknown(self):
        """No such file (a kernel without it), and one that says something else."""
        for pressure in (None, '', 'some avg10=\n', 'some avg10=high avg60=0.00\n'):
            with self.subTest(pressure=pressure):
                self.assertNotIn('OMP_WAIT_POLICY', str(self.engine_environment(pressure)))

    def test_gpu_choice_prefers_amd_card_with_most_vram(self):
        root = Path(backend.runtime_dir()) / f'whisptastic-gputest-{os.getpid()}'
        self.addCleanup(subprocess.run, ['/usr/bin/rm', '-r', '--', str(root)], check=False)
        cards = {'renderD128': ('0x1002', '536870912'),     # laptop iGPU (512 MB)
                 'renderD129': ('0x1002', '17163091968'),   # dedicated card (16 GB)
                 'renderD130': ('0x10de', '25769803776'),   # NVIDIA: not supported by the RADV sandbox
                 'renderD131': ('0x1002', 'garbage')}       # unreadable value is skipped
        candidates = []
        for name, (vendor, vram) in cards.items():
            (root / name).mkdir(parents=True)
            (root / name / 'vendor').write_text(vendor)
            (root / name / 'mem_info_vram_total').write_text(vram)
            candidates.append((Path('/dev/dri') / name, root / name))
        self.assertEqual(backend.pick_gpu(candidates)[0].name, 'renderD129')
        self.assertEqual(backend.pick_gpu(candidates[:1])[0].name, 'renderD128')
        self.assertIsNone(backend.pick_gpu(candidates[2:3]))

    def test_gpu_falls_back_to_cpu_when_missing(self):
        with patch('backend.gpu_device', return_value=None), patch('backend.model_ready', return_value=True):
            cmd = backend.transcriber_command('de', {'model': 'ggml-small.bin', 'threads': 4, 'gpu': True})
        self.assertIn('-ng', cmd)
        self.assertNotIn('--dev-bind', cmd)

    def test_whisper_copies_its_result_without_an_external_cat(self):
        """Ubuntu 26.04: a cat whose libraries are unavailable must not break Whisper's result handoff."""
        require_bubblewrap(self)
        args = backend.whisper_command('de', 4, Path('/unused-model'))
        filtered = []
        i = 0
        while i < len(args):
            if args[i] == '--ro-bind' and (args[i + 2].startswith('/whisper/') or args[i + 2] == '/bin/cat'):
                i += 3
            else:
                filtered.append(args[i])
                i += 1
        tail = filtered.index('voice-whisper') + 1

        def run(producer):
            return run_spawned(filtered[:tail] + ['/bin/bash', '-c', producer], timeout=10)

        text = 'Die blaue Lampe steht neben dem Fenster.\nGrüße aus Köln.\n\n'.encode()
        result = run("printf 'Die blaue Lampe steht neben dem Fenster.\\nGrüße aus Köln.\\n\\n' > /result/text.txt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, text)
        nul = run("printf 'Hallo\\0Welt' > /result/text.txt")
        self.assertNotEqual(nul.returncode, 0)
        self.assertEqual(nul.stdout, b'')
        boundary = run(f"printf '%*s' {backend.MAX_TEXT} '' > /result/text.txt")
        self.assertEqual(boundary.returncode, 0, boundary.stderr)
        self.assertEqual(boundary.stdout, b' ' * backend.MAX_TEXT)
        oversized = run(f"printf '%*s' {backend.MAX_TEXT + 1} '' > /result/text.txt")
        self.assertNotEqual(oversized.returncode, 0)
        self.assertEqual(oversized.stdout, b'')
        missing = run('true')
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(missing.stdout, b'')

    def test_whisper_failure(self):
        audio = backend.Audio(backend.runtime_dir())
        audio.proc = Mock()
        audio.proc.poll.return_value = 2
        audio.pieces = [(0, 0)]
        messages = os.open(os.devnull, os.O_RDONLY)
        audio.proc.stderr.fileno.return_value = messages
        try:
            with self.assertRaisesRegex(backend.VoiceError, 'Sandbox'):
                audio.transcript()
        finally:
            os.close(messages)
            audio.close()

    @unittest.skipUnless(os.environ.get('VOICE_INTEGRATION') == '1', 'optional: uses installed model and synthetic speech')
    def test_offline_whisper(self):
        wav = spoken_wave()
        cmd = backend.whisper_command('de', 4, backend.MODELS / 'ggml-small.bin')
        # spawn hands on no descriptor but those of its nameless files, so bash opens the one for bubblewrap's report.
        report_to = 'exec {report}>"$0" && exec "$1" --info-fd "$report" "${@:2}"'
        with tempfile.NamedTemporaryFile() as report:
            p = run_spawned(['/usr/bin/bash', '-c', report_to, report.name, *cmd], input=wav, timeout=30)
            info = report.read()
        self.assertEqual(p.returncode, 0, p.stderr[-400:])
        host_net = Path('/proc/self/ns/net').stat().st_ino
        self.assertNotEqual(host_net, json.loads(info)['net-namespace'])
        self.assertIn('Lampe', backend.clean_text(p.stdout))
        self.assertEqual(backend.ProgressReader().feed(p.stderr), 100)
        self.assertNotIn(b'Lampe', p.stderr)


class KillTests(unittest.TestCase):
    def test_a_sandbox_killed_right_after_its_start_leaves_nothing_running(self):
        """Defect: a recognizer ended within about 10 ms of its start recognized the discarded audio to the end. In
        that time bubblewrap has not set up --die-with-parent yet, so the sandbox here goes without it."""
        require_bubblewrap(self)
        box = [arg for arg in backend.box() if arg != '--die-with-parent']
        proc = backend.spawn([*box, *backend.readonly('/usr', '/usr'), '--symlink', 'usr/lib', '/lib',
                              '--symlink', 'usr/lib64', '/lib64', '/usr/bin/sh', '-c', 'echo started; exec sleep 20'],
                             stdout=subprocess.PIPE)
        self.addCleanup(proc.stdout.close)
        self.assertEqual(proc.stdout.readline(), b'started\n')
        backend.kill(proc)
        ended, _, _ = select.select([proc.stdout], [], [], 5)
        self.assertTrue(ended, 'the program in the sandbox still runs')  # it holds the other end of the pipe
        self.assertEqual(proc.stdout.read(), b'')

    def test_a_child_that_has_already_ended_does_not_spare_the_others(self):
        proc = backend.spawn(['/usr/bin/sh', '-c', 'setsid sleep 20 & setsid sleep 20 & echo started; wait'],
                             stdout=subprocess.PIPE)
        self.addCleanup(proc.stdout.close)
        self.assertEqual(proc.stdout.readline(), b'started\n')
        children, kill, gone = Path(f'/proc/{proc.pid}/task/{proc.pid}/children'), os.kill, []

        def first_is_gone(pid, sig):
            kill(pid, sig)
            if not gone:
                gone.append(pid)
                raise ProcessLookupError

        def in_own_sessions():
            pids = [int(pid) for pid in children.read_text().split()]
            return len(pids) == 2 and all(os.getsid(pid) == pid for pid in pids)

        wait_until(self, in_own_sessions, 'the children never left the process group')
        with patch('backend.os.kill', first_is_gone):
            backend.kill(proc)
        ended, _, _ = select.select([proc.stdout], [], [], 5)
        self.assertTrue(ended, 'the second child still runs')  # it holds the other end of the pipe

    def test_ended_takes_leave_no_files_open(self):
        """A fault the review of this repair found: one open file per discarded take, up to the limit of the process."""
        def end_one():
            proc = backend.spawn(['/usr/bin/sh', '-c', 'sleep 20 & echo started; wait'], stdout=subprocess.PIPE)
            with proc.stdout:
                self.assertEqual(proc.stdout.readline(), b'started\n')
                backend.kill(proc)
                proc.stdout.read()  # until the child is gone too

        end_one()
        before = len(os.listdir('/proc/self/fd'))
        for _ in range(10):
            end_one()
        # one or two may still be listed: a pipe closes just before the pidfd reports the end
        self.assertLess(len(os.listdir('/proc/self/fd')), before + 5)


class ModelCatalogTests(unittest.TestCase):
    """models.json is the single source for selectable models, the info card and install.sh."""

    def test_catalog_is_complete_and_translated(self):
        self.assertTrue(backend.CATALOG)
        self.assertEqual(sum(bool(e.get('default')) for e in backend.CATALOG), 1)
        self.assertEqual(backend.PREFERRED_MODELS[0], next(e['file'] for e in backend.CATALOG if e.get('default')))

    def test_broken_entries_are_skipped(self):
        good = dict(backend.CATALOG[0])
        bad = [dict(good, file='../etc/passwd'), dict(good, engine='rm'), dict(good, sha256='x' * 64), 'text']
        path = Path(tempfile.mkdtemp()) / 'models.json'
        try:
            path.write_text(json.dumps({'models': [good] + bad}))
            self.assertEqual([e['file'] for e in backend.load_catalog(path)], [good['file']])
            path.write_text('not json')
            self.assertEqual(backend.load_catalog(path), [])
        finally:
            path.unlink(missing_ok=True)
            path.parent.rmdir()

    def test_wrong_types_and_duplicates_are_skipped(self):
        good = dict(backend.CATALOG[0])
        bad = [dict(good, id='x1', file='ggml-x1.bin', wer='9.6'), dict(good, id='x2', file='ggml-x2.bin', bytes=True),
               dict(good, id='x3', file='ggml-x3.bin', note='no.such.key'), {k: v for k, v in good.items() if k != 'name'},
               dict(good, id='x4'), dict(good, file='ggml-dup.bin')]  # same file / same id as `good`
        path = Path(tempfile.mkdtemp()) / 'models.json'
        try:
            path.write_text(json.dumps({'models': [good] + bad}))
            self.assertEqual([e['id'] for e in backend.load_catalog(path)], [good['id']])
            with self.assertRaises(ValueError):
                backend.load_catalog(path, strict=True)
            path.write_text(json.dumps({'models': [good, dict(good, id='other', file='ggml-other.bin')]}))
            self.assertEqual(sum(bool(e.get('default')) for e in backend.load_catalog(path)), 1)
            with self.assertRaises(ValueError):
                backend.load_catalog(path, strict=True)  # two defaults
        finally:
            path.unlink(missing_ok=True)
            path.parent.rmdir()

    def test_model_must_have_catalog_size(self):
        folder = Path(tempfile.mkdtemp())
        entry = backend.CATALOG[0]
        try:
            (folder / entry['file']).write_bytes(b'partial')
            with patch('backend.MODELS', folder):
                self.assertFalse(backend.model_ready(entry['file']))
                self.assertEqual(backend.installed_models(), [])
                with self.assertRaises(backend.VoiceError):
                    backend.transcriber_command('de', {'model': entry['file'], 'threads': 4, 'gpu': False})
        finally:
            (folder / entry['file']).unlink()
            folder.rmdir()

    def test_settings_model_of_wrong_type_is_ignored(self):
        for value in ([], {}, 3, None):
            self.assertIn(backend.engine_options({'model': value})['model'], backend.CATALOG_BY_FILE)

    def test_install_script_refuses_a_broken_catalog(self):
        folder = Path(tempfile.mkdtemp())
        try:
            here = Path(__file__).parent
            for name in ('install.sh', 'backend.py', 'i18n.py', 'models.json'):
                shutil.copy(here / name, folder / name)
            shutil.copytree(here / 'installer', folder / 'installer', ignore=shutil.ignore_patterns('__pycache__'))
            catalog = json.loads((folder / 'models.json').read_text())
            catalog['models'][-1]['sha256'] = 'not-a-hash'  # an entry after the default one
            (folder / 'models.json').write_text(json.dumps(catalog))
            out = subprocess.run(['bash', str(folder / 'install.sh'), '--list-models'],
                                 capture_output=True, text=True, timeout=30)
            self.assertEqual(out.returncode, 1, out.stdout)
            self.assertIn('models.json', out.stderr)
            empty = subprocess.run(['bash', str(here / 'install.sh'), '--model', ''],
                                   capture_output=True, text=True, timeout=30)
            self.assertEqual(empty.returncode, 2)
            self.assertIn('Unknown model', empty.stderr)
        finally:
            shutil.rmtree(folder)

    def test_install_script_lists_the_catalog(self):
        out = subprocess.run(['bash', str(Path(__file__).with_name('install.sh')), '--list-models'],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        for entry in backend.CATALOG:
            self.assertIn(entry['id'], out.stdout)
        bad = subprocess.run(['bash', str(Path(__file__).with_name('install.sh')), '--model', 'nope', '--check'],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(bad.returncode, 2)


class HardwareTests(unittest.TestCase):
    """CPU and GPU come from /proc and /sys, names from the system's pci.ids."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def fake_system(self, vendor='0x1002', device='0x15bf'):
        cpuinfo = self.tmp / 'cpuinfo'
        blocks = []
        for n in range(4):  # 2 cores x 2 threads
            blocks.append(f'processor\t: {n}\nmodel name\t: AMD Ryzen 7 7840U w/ Radeon 780M\n'
                          f'physical id\t: 0\ncore id\t\t: {n // 2}\n')
        cpuinfo.write_text('\n'.join(blocks))
        dev = self.tmp / 'pci'
        dev.mkdir()
        (dev / 'vendor').write_text(vendor + '\n')
        (dev / 'device').write_text(device + '\n')
        drm = self.tmp / 'drm'
        (drm / 'card1').mkdir(parents=True)
        (drm / 'card1' / 'device').symlink_to(dev)
        (drm / 'card1-DP-1').mkdir()
        ids = self.tmp / 'pci.ids'
        ids.write_text('# comment\n1002  Advanced Micro Devices, Inc. [AMD/ATI]\n\t15bf  Phoenix1 [Radeon 740M / 760M / 780M]\n'
                       '10de  NVIDIA Corporation\n\t2684  AD102 [GeForce RTX 4090]\n')
        return cpuinfo, drm, ids

    def test_cpu_cores_threads_and_gpu_name(self):
        cpuinfo, drm, ids = self.fake_system()
        with patch('backend.PCI_IDS', (ids,)), patch('backend.gpu_device', return_value=None):
            hw = backend.detect_hardware(cpuinfo, drm)
        self.assertEqual((hw.cores, hw.threads), (2, 4))
        self.assertEqual(hw.cpu, 'AMD Ryzen 7 7840U w/ Radeon 780M')
        self.assertEqual(hw.gpus, ['AMD Radeon 780M'])  # connector dirs skipped, shared PCI id narrowed by CPU name
        self.assertIsNone(hw.gpu_ready)

    def test_other_vendor_is_named_but_not_used(self):
        cpuinfo, drm, ids = self.fake_system('0x10de', '0x2684')
        with patch('backend.PCI_IDS', (ids,)), patch('backend.gpu_device', return_value=None):
            hw = backend.detect_hardware(cpuinfo, drm)
        self.assertEqual(hw.gpus, ['NVIDIA GeForce RTX 4090'])
        import settings_window
        self.assertIn('NVIDIA GeForce RTX 4090', settings_window.gpu_subtitle(hw))
        self.assertNotIn('Vulkan', settings_window.gpu_subtitle(hw))

    def test_odd_sysfs_and_names(self):
        cpuinfo, drm, ids = self.fake_system()
        (self.tmp / 'pci' / 'vendor').write_bytes(b'\xff\xfe')
        with patch('backend.PCI_IDS', (ids,)), patch('backend.gpu_device', return_value=None):
            self.assertEqual(backend.detect_hardware(cpuinfo, drm).gpus, [])  # undecodable: skipped, no crash
        self.assertEqual(backend.narrow('AMD Radeon 780M /', 'Ryzen w/ Radeon 780M'), 'AMD Radeon 780M')
        self.assertEqual(backend.narrow('AMD Radeon 740M / 760M / 780M Graphics', 'AMD Ryzen 7 7840U w/ Radeon 780M'),
                         'AMD Radeon 780M')  # pci.ids writes 'Graphics' after the last model
        dev = self.tmp / 'intel'
        dev.mkdir()
        (dev / 'vendor').write_text('0x8086')
        (dev / 'device').write_text('0x7d55')
        intel_ids = self.tmp / 'intel.ids'
        intel_ids.write_text('8086  Intel Corporation\n\t7d55  Meteor Lake-P [Intel Arc Graphics]\n')
        with patch('backend.PCI_IDS', (intel_ids,)):
            self.assertEqual(backend.gpu_title(dev), 'Intel Arc Graphics')

    def test_subtitle_names_the_amd_card_next_to_intel(self):
        import settings_window
        hw = backend.Hardware('cpu', 4, 8, 8, ['Intel Arc Graphics', 'AMD Radeon RX 7800 XT'], None, False)
        self.assertIn('AMD Radeon RX 7800 XT', settings_window.gpu_subtitle(hw))

    def test_missing_files_never_crash(self):
        with patch('backend.gpu_device', return_value=None):
            hw = backend.detect_hardware(self.tmp / 'nope', self.tmp / 'nope')
        self.assertEqual(hw.gpus, [])
        self.assertGreaterEqual(hw.threads, 1)
        import settings_window
        self.assertEqual(settings_window.gpu_subtitle(hw), i18n.t('sub.gpu_none'))

    def test_real_machine_is_detected_quickly(self):
        start = time.perf_counter()
        hw = backend.detect_hardware()
        self.assertLess(time.perf_counter() - start, 0.5)
        self.assertGreaterEqual(hw.threads, hw.cores)

    def fake_sysfs(self, pairs, sibling_file='thread_siblings_list'):
        root = self.tmp / f'sys-cpu-{sibling_file}-{len(pairs)}'
        for core_idx, pair in enumerate(pairs):
            siblings = ','.join(str(c) for c in pair)
            for cpu in pair:
                topo = root / f'cpu{cpu}' / 'topology'
                topo.mkdir(parents=True, exist_ok=True)
                if sibling_file:
                    (topo / sibling_file).write_text(siblings + '\n')
                (topo / 'physical_package_id').write_text('0\n')
                (topo / 'core_id').write_text(f'{core_idx}\n')
        return root

    def test_threads_cap_across_topologies_and_affinity(self):
        sys_cpu = self.fake_sysfs([(c, c + 8) for c in range(8)])
        cases = [
            ('8C/16T', set(range(16)), 8, 4),
            ('8C/8T', {0, 1, 2, 3, 4, 5, 6, 7}, 7, 4),
            ('4C/4T', {0, 1, 2, 3}, 3, 3),
            ('2C/4T', {3, 4, 11, 12}, 3, 3),
            ('1C/2T', {3, 11}, 2, 2),
            ('1C/1T', {3}, 1, 1),
        ]
        model = backend.MODELS / 'ggml-small.bin'
        with patch.object(backend, 'SYS_CPU', sys_cpu, create=True), \
                patch.object(backend, 'CPUINFO', self.tmp / 'no-cpuinfo', create=True):
            for label, affinity, expected_cap, expected_default in cases:
                with self.subTest(label), patch('os.sched_getaffinity', return_value=affinity):
                    self.assertEqual(backend.threads_for(16), str(expected_cap))
                    self.assertEqual(backend.engine_options({})['threads'], expected_default)
                    self.assertEqual(backend.engine_options({'threads': 16})['threads'], expected_cap)
                    pk = backend.parakeet_command(16, model, gpu=None)
                    self.assertEqual(pk[pk.index('-t') + 1], str(expected_cap))
                    wh = backend.whisper_command('de', 16, model, gpu=None)
                    self.assertEqual(wh[wh.index('-t') + 1], str(expected_cap))

    def test_threads_cap_fallbacks_when_topology_missing(self):
        sys_id_only = self.fake_sysfs([(c, c + 8) for c in range(8)], sibling_file=None)
        with self.subTest('sysfs core_id without sibling list'), \
                patch.object(backend, 'SYS_CPU', sys_id_only, create=True), \
                patch.object(backend, 'CPUINFO', self.tmp / 'no-cpuinfo', create=True), \
                patch('os.sched_getaffinity', return_value=set(range(16))):
            self.assertEqual(backend.threads_for(16), '8')

        blocks = [f'processor\t: {n}\nphysical id\t: 0\ncore id\t\t: {n % 8}\n' for n in range(16)]
        cpuinfo = self.tmp / 'cpuinfo-8c16t'
        cpuinfo.write_text('\n'.join(blocks))
        with self.subTest('proc cpuinfo fallback'), \
                patch.object(backend, 'SYS_CPU', self.tmp / 'no-sys', create=True), \
                patch.object(backend, 'CPUINFO', cpuinfo, create=True):
            with patch('os.sched_getaffinity', return_value=set(range(16))):
                self.assertEqual(backend.threads_for(16), '8')
            with patch('os.sched_getaffinity', return_value={0, 1, 2, 3}):
                self.assertEqual(backend.threads_for(4), '3')

        partly = self.fake_sysfs([(c, c + 8) for c in range(8)])
        (partly / 'cpu3/topology/thread_siblings_list').unlink()
        with self.subTest('sibling list missing for one processor'), \
                patch.object(backend, 'SYS_CPU', partly, create=True), \
                patch.object(backend, 'CPUINFO', self.tmp / 'no-cpuinfo', create=True), \
                patch('os.sched_getaffinity', return_value=set(range(16))):
            self.assertEqual(backend.threads_for(16), '8')

        bare = self.tmp / 'cpuinfo-bare'
        bare.write_text('\n'.join(f'processor\t: {n}\nBogoMIPS\t: 48.00\n' for n in range(4)))
        with self.subTest('no topology fallback'), \
                patch.object(backend, 'SYS_CPU', self.tmp / 'no-sys', create=True), \
                patch.object(backend, 'CPUINFO', bare, create=True):
            with patch('os.sched_getaffinity', return_value={0, 1, 2, 3}):
                self.assertEqual(backend.threads_for(4), '3')
                self.assertEqual(backend.engine_options({})['threads'], 3)
            with patch('os.sched_getaffinity', return_value={0, 1}):
                self.assertEqual(backend.threads_for(4), '2')


def spoken_wave(text='Die blaue Lampe steht neben dem Fenster.'):
    """`text` as the recorder delivers speech: a 16 kHz mono WAV from espeak-ng."""
    source = subprocess.check_output(['/usr/bin/espeak-ng', '-v', 'de', '--stdout', text])
    pcm = subprocess.check_output(['/usr/bin/ffmpeg', '-v', 'error', '-i', '-', '-f', 's16le', '-ar', '16000',
                                   '-ac', '1', '-'], input=source)
    return backend.wave_header(len(pcm)) + pcm


def wait_until(test, reached, what):
    end = time.monotonic() + 60
    while not reached():
        test.assertLess(time.monotonic(), end, what)
        select.select([], [], [], 0.005)


def wait_for_text(test, audio):
    heard = []
    wait_until(test, lambda: heard.append(audio.transcript()) or heard[-1] is not None, 'no text')
    return heard[-1]


@unittest.skipUnless(os.environ.get('VOICE_INTEGRATION') == '1', 'optional: uses installed models and synthetic speech')
class EngineIntegrationTests(unittest.TestCase):
    """The default path (Parakeet, GPU if available) through the real sandbox, prlimit and model."""

    def run_engine(self, gpu):
        options = {'model': 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin', 'threads': 4, 'gpu': gpu}
        if not (backend.MODELS / options['model']).is_file():
            self.skipTest('Parakeet q4_k not installed')
        cmd = backend.limited(backend.transcriber_command('de', options), backend.ENGINE_FILE_LIMIT)
        result = run_spawned(cmd, input=spoken_wave(), timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr[-400:])
        self.assertIn('Lampe', backend.clean_text(result.stdout))
        return cmd

    def test_whisper_spells_a_name_as_the_dictionary_does(self):
        """The real whisper-cli reads dictionary words from its options file."""
        options = {'model': 'ggml-small.bin', 'threads': 4, 'gpu': False}
        if not (backend.MODELS / options['model']).is_file():
            self.skipTest('Whisper small not installed')
        hint = dictionary.Dictionary('Herr Mayr\n').prompt()
        cmd = backend.limited(backend.transcriber_command('de', {**options, 'prompt': hint}),
                              backend.ENGINE_FILE_LIMIT)
        with tempfile.TemporaryFile() as sound:
            sound.write(spoken_wave('Herr Maier wohnt neben dem Fenster.'))
            sound.seek(0)
            proc = backend.spawn(cmd, stdin=sound, stdout=subprocess.PIPE)
        self.addCleanup(backend.kill, proc)
        self.assertIn('Mayr', backend.clean_text(proc.communicate(timeout=120)[0]))

    def test_parakeet_cpu(self):
        self.assertIn('-ng', self.run_engine(False))

    def test_parakeet_gpu(self):
        if backend.gpu_device() is None:
            self.skipTest('no AMD GPU / Vulkan build')
        cmd = self.run_engine(True)
        self.assertNotIn('-ng', cmd)
        self.assertIn('MESA_SHADER_CACHE_DISABLE', cmd)

    def test_an_engine_started_with_the_recording_hears_what_a_new_one_hears(self):
        """The ask: the engine is ready at the stop and nothing of its warm-up reaches the text. Only the installed
        engine shows that it still announces stdin with WARM_READY and ends every file with a line."""
        if backend.gpu_device() is None:
            self.skipTest('no AMD GPU / Vulkan build')
        options = {'model': 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin', 'threads': 4, 'gpu': True}
        if not (backend.MODELS / options['model']).is_file():
            self.skipTest('Parakeet q4_k not installed')
        texts = []
        for early in (False, True):
            audio = backend.Audio(backend.runtime_dir())
            self.addCleanup(audio.close)
            audio.segments = 1
            if early:
                audio.start_early('de', options)
                audio.step_early()
                wait_until(self, audio.warm_ready, 'the engine never got ready')
            audio.wav.write(spoken_wave()[44:])
            audio.transcribe('de', options)
            self.assertEqual(audio.warm_run, early)
            texts.append(wait_for_text(self, audio))
        self.assertIn('Lampe', texts[0])
        self.assertEqual(texts[1], texts[0])

    MODEL = 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
    LONG = ('The first part is spoken at a normal distance. We start with the install script. '
            'It should check the version before it copies a file. After that, it writes the manifest. '
            'The user sees one line for each step. Please keep the messages short and clear. '
            'Then open the settings window and pick the microphone. That is all for the first part of this task.')
    SHORT = 'Send the report tomorrow morning.'

    def audio(self, text, db, voice='en-us', speed=175):
        wave = subprocess.check_output(['/usr/bin/espeak-ng', '-v', voice, '-s', str(speed), '--stdout', text])
        data = subprocess.check_output(['/usr/bin/ffmpeg', '-v', 'error', '-i', '-', '-f', 's16le',
                                        '-ar', str(backend.RATE), '-ac', '1', '-'], input=wave)
        samples = backend.pcm(data)
        peak = max(backend.window_rms(samples[i:i + backend.RATE // 10].tobytes())
                   for i in range(0, len(samples), backend.RATE // 10))
        factor = 32768 * 10 ** (db / 20) / peak
        return array.array('h', (round(value * factor) for value in samples))

    def hiss(self, samples, db):
        noise = random.Random(5)
        amplitude = 32768 * 10 ** (db / 20)
        return array.array('h', (round(value + noise.gauss(0, amplitude)) for value in samples))

    def recognize(self, samples):
        model = backend.MODELS / self.MODEL
        if not model.is_file():
            self.skipTest('Parakeet q4_k not installed')
        with open('models.json', encoding='utf-8') as catalog:
            expected = next(row['sha256'] for row in json.load(catalog)['models'] if row['file'] == self.MODEL)
        with model.open('rb') as f:
            digest = hashlib.file_digest(f, 'sha256').hexdigest()
        self.assertEqual(digest, expected, 'model checksum differs from the catalog; do not run it')
        audio = backend.Audio(backend.runtime_dir())
        self.addCleanup(audio.close)
        audio.wav.write(samples.tobytes())
        audio.segments = 1
        audio.transcribe('en', {'model': self.MODEL, 'threads': 4, 'gpu': False})
        deadline = time.monotonic() + 180
        while (text := audio.transcript()) is None:
            self.assertLess(time.monotonic(), deadline, 'Parakeet did not finish')
            time.sleep(0.05)
        return text

    def test_sixty_five_words_before_sixty_seconds_of_hiss(self):
        # The voice is one the model reads exactly without hiss; otherwise a lost word proves nothing about the trim.
        # At speed 155 the pause before the last sentence falls just after 20 s, where next_cut() can split there and
        # leave that sentence alone with the hiss.
        speech = self.audio(self.LONG, -60, 'en-gb', 155)
        tail = self.hiss(array.array('h', [0]) * (60 * backend.RATE), -60)
        self.assertEqual(len(self.LONG.split()), 65)
        with patch.object(backend, 'trim_trailing_noise', lambda fd, start, end: end):
            self.assertEqual(self.recognize(speech), self.LONG, 'the voice is not transcribed exactly alone')
            self.assertLess(len(self.recognize(speech + tail).split()), 65, 'the hiss loses no words without the trim')
        self.assertEqual(self.recognize(speech + tail), self.LONG)

    def test_quiet_sentence_before_twenty_seven_seconds_of_hiss(self):
        speech = self.audio(self.SHORT, -55)
        tail = array.array('h', [0]) * (27 * backend.RATE)
        self.assertEqual(self.recognize(self.hiss(speech + tail, -70)), self.SHORT)


@needs_screen
class KeyStateTests(unittest.TestCase):
    def setUp(self):
        self.w = voice.VoiceWindow.__new__(voice.VoiceWindow)
        self.w.lock = os.open(os.devnull, os.O_RDONLY)  # stands for the runtime lock the window holds
        self.addCleanup(self.w.release_lock)
        self.w.args = SimpleNamespace(host='Pi', language='de')
        self.w.held = set()
        self.w.player, self.w.in_fd = Mock(), 0
        self.w.pending_action = None
        self.w.close_guard = voice.ConfirmGuard()
        self.w.reset_guard = voice.ConfirmGuard()
        self.w.right_ctrl = voice.RightCtrlGesture()
        self.w.space_mode = 'tap'
        self.w.record_key = None
        self.w.payload = None
        self.w.clip = None
        self.w.deadline = None
        self.w.state = 'pause'
        self.w.active_once = True
        self.w.activated_at = 0.0
        self.w.window, self.w.audio, self.w.loop = (Mock() for _ in range(3))
        self.w.after_processing_frame = lambda callback: callback()
        self.w.audio.segments = 0
        self.w.audio.size = 0
        self.w.progress, self.w.detail, self.w.elapsed = Mock(), Mock(), Mock()
        self.w.kicker = Mock()
        self.w.present_state = Mock()
        self.w.meter = voice.LevelMeter()
        self.w.wave = Mock()
        self.w.audio.frames.return_value = [(-20.0, -26.0), (-20.0, -26.0)]
        self.w.pacer = voice.FramePacer()
        self.w.microphone = Mock(return_value='test-mic')
        quick_devices(self)
        self.w.quiet_ticks, self.w.recording_hint, self.w.capture_live = 0, '', False
        self.w.microphone_note = None
        self.w.update_progress = Mock()
        self.w.parent_alive = Mock(return_value=True)
        self.w.dots, self.w.dot_mode = [], 'idle'
        self.w.layered, self.w.margin, self.w.drag_offset = False, None, None
        self.w.shown_at = 0.0
        self.w.view, self.w.warned = 'studio', set()
        self.w.devices = voice.DeviceStatus()

    def down(self, key):
        self.w.press(None, key, key, 0)

    def up(self, key):
        self.w.release(None, key, key, 0)

    def test_idle_window_does_not_record_or_time_out(self):
        for _ in range(3):
            self.assertTrue(self.w.tick())
        self.w.audio.start.assert_not_called()
        self.assertEqual(self.w.state, 'pause')

    def test_hold_mode_repeats_only_one_segment_and_allows_second(self):
        self.w.space_mode = 'hold'
        space = voice.Gdk.KEY_space
        self.down(space)
        self.down(space)
        self.assertEqual(self.w.state, 'record')
        self.w.audio.start.assert_called_once()
        self.up(space)
        self.w.audio.stop.assert_called_once()
        self.assertEqual(self.w.state, 'pause')
        self.down(space)
        self.assertEqual(self.w.audio.start.call_count, 2)

    def test_tap_space_starts_on_press_and_stops_without_hold(self):
        space = voice.Gdk.KEY_space
        self.up(space)  # orphaned release from the invoking terminal does nothing
        self.w.audio.start.assert_not_called()
        self.down(space)
        self.w.audio.start.assert_called_once()  # key-down: no first syllable lost
        self.down(space)  # autorepeat
        self.up(space)
        self.w.audio.start.assert_called_once()
        self.w.audio.stop.assert_not_called()
        self.assertEqual(self.w.state, 'record')
        self.w.audio.segments = 1
        self.w.recording_since -= voice.ACTIVATION_GRACE  # well past a double click
        self.down(space)
        self.down(space)
        self.w.audio.stop.assert_called_once()
        self.w.audio.transcribe.assert_not_called()
        self.assertEqual(self.w.state, 'pause')
        self.up(space)
        self.w.audio.transcribe.assert_called_once_with('de', voice.engine_options({}), ANY)
        self.assertEqual(self.w.state, 'transcribe')

    def test_enter_cannot_repeat_into_pi_during_handoff(self):
        enter = voice.Gdk.KEY_Return
        self.w.audio.segments = 1
        self.down(enter)
        self.up(enter)
        self.w.audio.transcribe.assert_called_once_with('de', voice.engine_options({}), ANY)
        self.down(enter)
        self.w.audio.transcript.return_value = 'Lokaler Entwurf'
        self.assertTrue(self.w.tick())
        self.assertEqual(self.w.state, 'transcribe')
        self.down(enter)  # autorepeat
        self.up(enter)
        self.assertFalse(self.w.tick())
        self.assertEqual(self.w.exit_code, 0)
        self.w.audio.transcript.assert_called_once()

    def test_enter_starts_on_press_and_stops_on_next_press(self):
        enter = voice.Gdk.KEY_Return
        self.up(enter)  # orphaned release from the invoking terminal must not start
        self.w.audio.start.assert_not_called()
        self.down(enter)
        self.w.audio.start.assert_called_once()  # key-down: no first syllable lost
        self.down(enter)  # autorepeat
        self.up(enter)
        self.w.audio.start.assert_called_once()
        self.assertEqual(self.w.state, 'record')
        self.assertIsNone(self.w.record_key)
        self.w.audio.segments = 1
        self.w.recording_since -= voice.ACTIVATION_GRACE  # well past a double click
        self.down(enter)
        self.down(enter)
        self.w.audio.stop.assert_called_once()
        self.w.audio.transcribe.assert_not_called()
        self.up(enter)
        self.w.audio.transcribe.assert_called_once_with('de', voice.engine_options({}), ANY)
        self.assertEqual(self.w.state, 'transcribe')

    def test_focus_loss_keeps_transcription_and_delivers_draft(self):
        self.w.state = 'transcribe'
        self.w.held = {voice.Gdk.KEY_Return}
        self.w.window.is_active.return_value = False
        self.w.focus_changed()
        self.assertEqual(self.w.state, 'transcribe')
        self.assertEqual(self.w.held, set())
        self.w.audio.transcript.return_value = 'Lokaler Entwurf'
        self.assertFalse(self.w.tick())
        self.assertEqual((self.w.exit_code, self.w.payload), (0, 'Lokaler Entwurf'))

    def test_focus_loss_keeps_recording(self):
        self.w.state = 'record'
        self.w.audio.started = voice.time.monotonic()
        self.w.audio.size_since_start = 3200
        self.w.window.is_active.return_value = False
        self.w.focus_changed()
        self.w.audio.frames.return_value = [(-20.0, -26.0)] * voice.FramePacer.PREBUFFER
        self.assertTrue(self.w.tick())  # first block: buffered
        self.w.pacer.clock -= 2 * voice.FramePacer.FRAME  # 50 ms later
        self.w.audio.frames.return_value = []
        self.assertTrue(self.w.tick())
        self.assertEqual(self.w.state, 'record')
        self.w.audio.stop.assert_not_called()
        self.assertEqual(list(self.w.meter.history), [-26.0, -26.0])  # meter keeps sampling in the background

    def test_focus_loss_drops_half_finished_key_action(self):
        self.w.pending_action = (65, 'start', voice.Gdk.KEY_space)
        self.w.held = {65}
        self.w.window.is_active.return_value = False
        self.w.focus_changed()
        self.assertIsNone(self.w.pending_action)
        self.w.window.is_active.return_value = True
        self.down(voice.Gdk.KEY_space)  # not mistaken for autorepeat after returning
        self.assertEqual(self.w.state, 'record')
        self.w.audio.start.assert_called_once()

    def test_pause_mode_space_pauses_and_only_enter_transcribes(self):
        self.w.space_mode = 'pause'
        space, enter = voice.Gdk.KEY_space, voice.Gdk.KEY_Return
        self.down(space)
        self.up(space)
        self.assertEqual(self.w.state, 'record')
        self.w.audio.segments = 1
        self.w.recording_since -= voice.ACTIVATION_GRACE  # well past a double click
        self.down(space)
        self.up(space)
        self.assertEqual(self.w.state, 'pause')
        self.w.audio.transcribe.assert_not_called()
        self.down(space)
        self.up(space)
        self.assertEqual((self.w.state, self.w.audio.start.call_count), ('record', 2))
        self.w.audio.segments = 2
        self.w.recording_since -= voice.ACTIVATION_GRACE  # well past a double click
        self.down(enter)
        self.up(enter)
        self.w.audio.transcribe.assert_called_once_with('de', voice.engine_options({}), ANY)
        self.assertEqual(self.w.state, 'transcribe')

    def test_enter_pressed_before_space_is_let_go_still_transcribes(self):
        """Asked for: fast fingers never lose a key. Space pauses, Enter follows while Space is still down."""
        self.w.space_mode = 'pause'
        space, enter = voice.Gdk.KEY_space, voice.Gdk.KEY_Return
        self.down(space)
        self.up(space)
        self.w.audio.segments = 1
        self.w.recording_since -= voice.ACTIVATION_GRACE  # well past a double click
        self.down(space)
        self.down(enter)
        self.up(space)
        self.w.audio.transcribe.assert_not_called()  # on the release of Enter, which could repeat into the agent
        self.up(enter)
        self.w.audio.transcribe.assert_called_once_with('de', voice.engine_options({}), ANY)

    def test_reset_discards_audio_and_returns_to_ready(self):
        self.w.runtime = Path('/run/test')
        old = self.w.audio
        self.w.state = 'record'
        with patch('voice.Audio') as audio:
            self.down(voice.Gdk.KEY_BackSpace)
        old.close.assert_called_once()
        audio.assert_called_once_with(Path('/run/test'))
        self.assertEqual((self.w.state, self.w.payload, self.w.audio), ('pause', None, audio.return_value))

    def wave_run(self, silence_db, speech_dbs, seed=1):
        import random
        rnd = random.Random(seed)
        meter = voice.LevelMeter()
        silence = [meter.push(silence_db + rnd.uniform(-3, 3)) for _ in range(40)]
        # Words with short gaps back to the room level, like counting to ten.
        speech = [meter.push(rnd.choice(speech_dbs) if (i // 4) % 3 else silence_db) for i in range(120)]
        return silence, speech

    def test_wave_hides_room_noise_and_follows_speech(self):
        # Two real USB condenser mic measurements: low gain (-50/-37/-7) and high gain (-38/-20/-9 dBFS).
        for silence_db, speech_dbs in ((-50.5, (-42, -36, -30, -24, -7)), (-37.6, (-30, -24, -20, -14, -9))):
            with self.subTest(silence=silence_db):
                silence, speech = self.wave_run(silence_db, speech_dbs)
                self.assertLess(max(silence[10:]), 0.25)  # room noise after 0.5 s
                self.assertGreater(max(speech), 0.95)
                self.assertGreater(sum(v > 0.3 for v in speech) / len(speech), 0.35)  # visibly moving
                self.assertLess(sum(v > 0.95 for v in speech) / len(speech), 0.35)  # not stuck at full

    def test_recording_state_turns_live_with_first_audio(self):
        self.w.space_mode = 'pause'
        self.w.audio.started = voice.time.monotonic()
        self.w.audio.size_since_start = 0
        self.down(voice.Gdk.KEY_space)
        self.assertFalse(self.w.capture_live)
        self.assertTrue(self.w.tick())
        self.assertFalse(self.w.capture_live)
        self.w.audio.size_since_start = 3200
        self.assertTrue(self.w.tick())
        self.assertTrue(self.w.capture_live)
        self.w.detail.set_text.assert_called_with('')  # the pulsing live dot replaces the words
        self.assertEqual(self.w.dot_mode, 'live')

    def test_muted_microphone_is_reported_and_cleared(self):
        self.w.quiet_ticks, self.w.recording_hint = 0, 'Space pausiert'
        for _ in range(voice.MUTED_TICKS):
            self.w.check_muted(-84.0)
        self.assertEqual(self.w.detail.set_text.call_args[0][0], 'Kein Signal · Mikrofon stumm?')
        self.w.detail.get_text.return_value = 'Kein Signal · Mikrofon stumm?'
        self.w.check_muted(-30.0)
        self.w.detail.set_text.assert_called_with('Space pausiert')

    def test_keys_right_after_the_window_appears_are_ignored(self):
        self.w.active_once = False
        self.w.window.is_active.return_value = True
        self.w.focus_changed()
        self.down(voice.Gdk.KEY_space)  # still typing into the terminal
        self.w.audio.start.assert_not_called()
        self.w.activated_at -= voice.ACTIVATION_GRACE
        self.up(voice.Gdk.KEY_space)
        self.down(voice.Gdk.KEY_space)
        self.w.audio.start.assert_called_once()

    def test_unexpected_error_stops_audio_instead_of_killing_the_watchdog(self):
        self.w.state = 'record'
        self.w.audio.started = voice.time.monotonic()
        self.w.audio.check_capture.side_effect = TypeError('boom')
        self.w.audio.keep.return_value = False  # nothing recorded yet, so nothing to keep
        self.assertTrue(self.w.tick())  # timer keeps running
        self.assertEqual(self.w.state, 'error')
        self.assertIsNone(self.w.audio)  # recorder closed

    def test_device_names_cannot_spoof_with_control_or_bidi_characters(self):
        self.assertEqual(backend.display_text('Evil\u202eBSU · tsaCdauQ\x07'), 'EvilBSU · tsaCdauQ')
        self.assertEqual(backend.display_text(None), '')
        self.assertEqual(len(backend.display_text('x' * 500)), 120)

    def test_failing_segment_keeps_earlier_segments(self):
        self.w.space_mode = 'pause'
        self.w.audio.segments = 2
        self.w.audio.size = 32000 * 20
        self.down(voice.Gdk.KEY_space)
        self.w.audio.started = voice.time.monotonic()
        self.w.audio.check_capture.side_effect = backend.VoiceError('Mikrofon liefert keine Daten mehr (getrennt?).')
        self.assertTrue(self.w.tick())
        self.w.audio.keep.assert_called_once()
        self.assertEqual(self.w.state, 'pause')  # not 'error': 20 s of earlier dictation survive
        self.w.audio.check_capture.side_effect = None
        self.down(voice.Gdk.KEY_Return)
        self.up(voice.Gdk.KEY_Return)
        self.w.audio.transcribe.assert_called_once()

    def test_limit_pauses_instead_of_discarding(self):
        self.w.state = 'record'
        self.w.audio.segments = 3
        self.w.audio.stop.return_value = True
        self.w.audio.size = backend.MAX_AUDIO
        self.assertTrue(self.w.tick())
        self.assertEqual(self.w.state, 'pause')
        self.w.audio.close.assert_not_called()
        self.assertIsNone(self.w.deadline)  # paused work is never dropped by a timeout

    def test_bwrap_userns_failure_names_sandbox_and_fix_in_en_and_de(self):
        self.addCleanup(i18n.set_language, i18n.language())
        audio = backend.Audio(tempfile.gettempdir())
        self.addCleanup(audio.close)
        audio.proc = Mock()
        audio.proc.poll.return_value = 1
        audio.started = voice.time.monotonic()
        audio.grew_at = audio.started
        audio.diagnostics = io.BytesIO(b'bwrap: setting up uid map: Permission denied\n')
        for lang, expected_words in (('en', ('security sandbox', '~/.local/share/whisptastic/install.sh')),
                                     ('de', ('Sicherheits-Sandbox', '~/.local/share/whisptastic/install.sh'))):
            i18n.set_language(lang)
            with self.assertRaises(backend.VoiceError) as ctx:
                audio.check_capture()
            for word in expected_words:
                self.assertIn(word, str(ctx.exception))
        for other_err in (b'pw-record: stream error\n', b'bwrap: Can\'t bind mount /foo: Permission denied\n'):
            audio.diagnostics = io.BytesIO(other_err)
            i18n.set_language('en')
            with self.assertRaises(backend.VoiceError) as ctx:
                audio.check_capture()
            self.assertEqual(str(ctx.exception), i18n.t('error.recorder_ended'))

    def test_pw_record_flags_omit_unsupported_pipewire_10_options(self):
        self.addCleanup(setattr, backend, '_pw_record_flags', None)
        backend._pw_record_flags = None
        with patch('backend.subprocess.check_output', side_effect=OSError('no pw-record')):
            cmd = backend.recorder_command(Path('/run/user/1000'), 'mic')
            self.assertIn('--raw', cmd)
            self.assertIn('--sample-count=14432000', cmd)
        self.assertIsNone(backend._pw_record_flags)
        for help_text, want_raw, want_count in (
            ('  --latency  --rate  --channels  --format\n', False, False),
            ('  -a, --raw\n  --latency\n', True, False),
            ('  -a, --raw\n  -n, --sample-count COUNT\n', True, True),
        ):
            backend._pw_record_flags = None
            with patch('backend.subprocess.check_output', return_value=help_text):
                cmd = backend.recorder_command(Path('/run/user/1000'), 'mic')
            self.assertEqual('--raw' in cmd, want_raw)
            self.assertEqual('--sample-count=14432000' in cmd, want_count)

    def test_pw_record_help_lookup_gets_no_environment_and_survives_odd_bytes(self):
        """The lookup runs like its neighbours and undecodable output does not break it."""
        self.addCleanup(setattr, backend, '_pw_record_flags', None)
        backend._pw_record_flags = None
        real = subprocess.check_output
        with tempfile.TemporaryDirectory() as folder:
            stand_in = Path(folder) / 'pw-record'
            stand_in.write_text(f'#!/usr/bin/bash\n/usr/bin/env > "{folder}/env"\npwd > "{folder}/cwd"\n'
                                "printf '  -a, --raw\\n  \\xff\\n'\n", encoding='utf-8')
            stand_in.chmod(0o755)
            with patch.dict(os.environ, {'PRIVATE_MARKER': 'x'}), \
                    patch('backend.subprocess.check_output',
                          side_effect=lambda argv, **kw: real([str(stand_in), *argv[1:]], **kw)):
                self.assertEqual(backend.pw_record_flags(), ('--raw',))
            seen = (Path(folder) / 'env').read_text(encoding='utf-8')
            self.assertNotIn('PRIVATE_MARKER', seen)
            self.assertNotIn('HOME=', seen)
            self.assertEqual((Path(folder) / 'cwd').read_text(encoding='utf-8'), '/\n')

    def test_backspace_asks_before_discarding_long_recordings(self):
        self.w.runtime = Path('/run/test')
        self.w.audio.size = 32000 * 45  # 45 s
        old = self.w.audio
        with patch('voice.Audio'):
            self.down(voice.Gdk.KEY_BackSpace)
            self.up(voice.Gdk.KEY_BackSpace)
            old.close.assert_not_called()
            self.w.kicker.set_text.assert_called_with('00:45 VERWERFEN?')
            self.w.detail.set_text.assert_called_with('Nochmal ⌫ drücken')
            self.down(voice.Gdk.KEY_BackSpace)
        old.close.assert_called_once()

    def test_fallback_microphone_is_shown_in_the_recording_card(self):
        self.w.space_mode = 'pause'
        def mic(_inventory=None):
            self.w.microphone_note = 'Gewähltes Mikrofon nicht verbunden · Systemstandard wird genutzt: Laptop · Intern'
            return 'alsa_input.laptop'
        self.w.microphone = mic
        self.down(voice.Gdk.KEY_space)
        self.assertIn('nicht verbunden', self.w.recording_hint)

    @staticmethod
    def pipewire(default='alsa_input.usb-mic', bluetooth_source=False, bluetooth_idle=False):
        """Shape of real `pw-dump` output (trimmed to the fields VOX reads)."""
        objects = [
            {'id': 45, 'type': 'PipeWire:Interface:Device', 'info': {'props': {
                'device.description': 'HD Audio Controller', 'device.bus': 'pci', 'device.api': 'alsa'}}},
            {'id': 107, 'type': 'PipeWire:Interface:Device', 'info': {'props': {
                'device.description': 'USB Mic', 'device.bus': 'usb', 'device.api': 'alsa'}}},
            {'id': 60, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
                'media.class': 'Audio/Source', 'node.name': 'alsa_input.pci-mic1', 'device.id': 45,
                'node.description': 'HD Audio Controller Digital Microphone', 'priority.session': 2000}}},
            {'id': 111, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
                'media.class': 'Audio/Source', 'node.name': 'alsa_input.usb-mic', 'device.id': 107,
                'node.description': 'USB Mic Analoges Stereo', 'priority.session': 2109}}},
            {'id': 70, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
                'media.class': 'Audio/Sink', 'node.name': 'alsa_output.hdmi', 'node.description': 'HDMI'}}},
            {'id': 0, 'type': 'PipeWire:Interface:Metadata', 'props': {'metadata.name': 'default'},
             'metadata': [{'key': 'default.audio.source', 'value': {'name': default}}]},
        ]
        if bluetooth_source or bluetooth_idle:
            objects.append({'id': 200, 'type': 'PipeWire:Interface:Device', 'info': {
                'props': {'device.description': 'BT Headset', 'device.api': 'bluez5', 'device.bus': 'bluetooth'},
                'params': {'EnumProfile': [{'name': 'a2dp-sink', 'available': 'yes'},
                                           {'name': 'headset-head-unit', 'available': 'yes'}]}}})
        if bluetooth_source:
            objects.append({'id': 201, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
                'media.class': 'Audio/Source', 'node.name': 'bluez_input.02_00_00_00_00_01.0', 'device.id': 200,
                'node.description': 'BT Headset', 'priority.session': 2010}}})
        return objects

    def test_inventory_uses_system_names_and_connection_type(self):
        inv = backend.parse_inventory(self.pipewire())
        self.assertEqual([m.title for m in inv.microphones],
                         ['HD Audio Controller Digital Microphone · Intern', 'USB Mic Analoges Stereo · USB'])
        self.assertEqual(inv.default, 'alsa_input.usb-mic')
        self.assertEqual(inv.idle_headsets, [])

    def test_bluetooth_headset_is_detected_with_and_without_active_microphone(self):
        active = backend.parse_inventory(self.pipewire(bluetooth_source=True))
        self.assertIn('BT Headset · Bluetooth', [m.title for m in active.microphones])
        self.assertEqual(active.idle_headsets, [])
        idle = backend.parse_inventory(self.pipewire(bluetooth_idle=True))
        self.assertNotIn('bluetooth', [m.kind for m in idle.microphones])
        self.assertEqual(len(idle.idle_headsets), 1)
        self.assertIn('Profil „Headset“', idle.idle_headsets[0])

    def test_bluetooth_headset_with_voice_profile_disabled_in_system(self):
        # Headset whose WirePlumber config allows only A2DP (bluez5.roles), no HFP/HSP.
        objects = self.pipewire() + [{'id': 139, 'type': 'PipeWire:Interface:Device', 'info': {
            'props': {'device.description': 'BT Headset', 'device.api': 'bluez5', 'device.bus': 'bluetooth',
                      'device.form-factor': 'headset'},
            'params': {'EnumProfile': [{'name': 'off', 'available': 'yes'}, {'name': 'a2dp-sink', 'available': 'yes'}]}}}]
        inv = backend.parse_inventory(objects)
        self.assertNotIn('bluetooth', [m.kind for m in inv.microphones])
        self.assertEqual(len(inv.idle_headsets), 1)
        self.assertIn('im System ausgeschaltet', inv.idle_headsets[0])

    def test_auto_follows_system_default_then_priority(self):
        inv = backend.parse_inventory(self.pipewire(default='alsa_input.pci-mic1'))
        self.assertEqual(backend.resolve_microphone('auto', inv)[0].name, 'alsa_input.pci-mic1')
        unplugged = backend.parse_inventory(self.pipewire(default='alsa_input.gone'))
        self.assertEqual(backend.resolve_microphone('auto', unplugged)[0].name, 'alsa_input.usb-mic')

    def test_fixed_microphone_falls_back_when_disconnected(self):
        inv = backend.parse_inventory(self.pipewire(default='alsa_input.pci-mic1'))
        self.assertEqual(backend.resolve_microphone('alsa_input.usb-mic', inv),
                         (inv.find('alsa_input.usb-mic'), None))
        mic, note = backend.resolve_microphone('bluez_input.gone', inv)
        self.assertEqual(mic.name, 'alsa_input.pci-mic1')
        self.assertIn('Nicht verbunden', note)
        with self.assertRaisesRegex(backend.VoiceError, 'Kein Mikrofon'):
            backend.resolve_microphone('auto', backend.AudioInventory())

    def test_inventory_rejects_hostile_or_malformed_data(self):
        hostile = self.pipewire() + [
            {'id': 300, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
                'media.class': 'Audio/Source', 'node.name': 'evil; rm -rf ~', 'node.description': 'x'}}},
            {'id': 301, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
                'media.class': 'Audio/Source', 'node.name': 'alsa_input.long', 'node.description': 'A\n' * 500}}},
            'garbage', {'type': 'PipeWire:Interface:Node', 'info': 'x'},
        ]
        inv = backend.parse_inventory(hostile)
        self.assertNotIn('evil; rm -rf ~', [m.name for m in inv.microphones])
        self.assertLessEqual(max(len(m.label) for m in inv.microphones), 120)
        self.assertNotIn('\n', ''.join(m.label for m in inv.microphones))
        self.assertEqual(backend.parse_inventory({'not': 'a list'}).microphones, [])
        with patch('backend.subprocess.check_output', side_effect=OSError):
            self.assertEqual(backend.audio_inventory().microphones, [])
        with self.assertRaisesRegex(backend.VoiceError, 'Mikrofon nicht nutzbar'):
            backend.Audio.start(Mock(proc=None, out=None), 'bad name')

    def test_inventory_skips_parts_of_the_wrong_type(self):
        """Audio devices can report anything: one odd object must not take the microphones with it."""
        odd = [
            {'type': 'PipeWire:Interface:Metadata', 'props': {'metadata.name': 'default'}, 'metadata': 5},
            {'type': 'PipeWire:Interface:Metadata', 'props': ['default']},
            {'id': 302, 'type': 'PipeWire:Interface:Device', 'info': {
                'props': {'device.api': 'bluez5'}, 'params': {'EnumProfile': 5}}},
            {'id': [303], 'type': 'PipeWire:Interface:Device', 'info': {}},
            {'type': 'PipeWire:Interface:Node', 'info': {'props': {
                'media.class': 'Audio/Source', 'node.name': 'alsa_input.odd', 'device.id': [304]}}},
        ]
        inv = backend.parse_inventory(self.pipewire() + odd)
        self.assertLessEqual({m.name for m in backend.parse_inventory(self.pipewire()).microphones},
                             {m.name for m in inv.microphones})
        self.assertEqual(inv.default, 'alsa_input.usb-mic')

    def test_mic_test_traffic_light(self):
        import settings_window
        v = settings_window.verdict
        # (sample peak, loudest voice RMS, room noise RMS)
        self.assertEqual(v(-84, -95, -95)[1], 'red')      # muted
        self.assertEqual(v(-40, -58, -60)[1], 'idle')     # only room noise: peaks of noise are not speech
        self.assertEqual(v(-38, -50, -65)[1], 'amber')    # speech, but quiet
        self.assertEqual(v(-12, -22, -60)[1], 'green')
        self.assertEqual(v(-2, -14, -60)[1], 'green')     # loud plosive is not clipping
        self.assertEqual(v(-0.2, -10, -60)[1], 'red')     # real clipping

    def test_space_mode_is_saved(self):
        self.w.footer_hints, self.w.update_footer = Mock(side_effect=[{'space': 'a'}, {'space': 'b'}]), Mock()
        with patch('voice.save_settings') as save:
            self.w.set_space_mode('pause')
        save.assert_called_once_with(space_mode='pause')
        self.assertEqual(self.w.space_mode, 'pause')
        self.w.update_footer.assert_called_once_with()
        self.assertIsNone(self.w.mode_note_until)  # the footer itself shows the new action

    def test_fertig_button_stops_and_transcribes_like_enter(self):
        self.w.space_mode = 'pause'
        self.w.transcribe = Mock()
        self.down(voice.Gdk.KEY_space)
        self.up(voice.Gdk.KEY_space)
        self.assertEqual(self.w.state, 'record')
        self.w.audio.stop.return_value = True
        self.w.audio.segments = 1
        self.w.click_done()
        self.w.audio.stop.assert_called_once()
        self.w.transcribe.assert_called_once()

    def test_fertig_button_without_audio_does_nothing(self):
        self.w.transcribe = Mock()
        self.w.click_done()
        self.w.transcribe.assert_not_called()
        self.w.audio.start.assert_not_called()

    def test_pill_record_button_toggles_and_respects_pending_keys(self):
        self.w.click_record()
        self.assertEqual(self.w.state, 'record')
        self.w.audio.start.assert_called_once_with('test-mic')
        self.w.recording_since -= voice.ACTIVATION_GRACE  # well past a double click
        self.w.click_record()
        self.assertEqual(self.w.state, 'pause')
        self.w.pending_action = (1, 'start', voice.Gdk.KEY_space)
        self.w.click_record()
        self.assertEqual(self.w.state, 'pause')  # a key action in flight wins over the mouse

    def test_p_toggles_view_in_every_state_but_never_starts_audio(self):
        self.w.toggle_view = Mock()
        self.w.state = 'transcribe'
        self.down(voice.Gdk.KEY_p)
        self.w.toggle_view.assert_called_once_with()
        self.w.audio.start.assert_not_called()

    def test_layer_position_stays_on_screen(self):
        self.assertEqual(voice.layer_margin(0.5, 2560, 600), 980)
        self.assertEqual(voice.layer_margin(0.0, 2560, 600), voice.LAYER_EDGE)
        self.assertEqual(voice.layer_margin(1.0, 2560, 600), 2560 - 600 - voice.LAYER_EDGE)
        self.assertEqual(voice.layer_margin(0.5, 500, 600), 0)  # wider than the screen: no negative margin
        self.assertEqual(voice.clamp_margin(400 + 120, 2560, 600), 520)
        self.assertEqual(voice.clamp_margin(400 - 900, 2560, 600), voice.LAYER_EDGE)
        self.assertEqual(voice.clamp_margin(1900 + 500, 2560, 600), 2560 - 600 - voice.LAYER_EDGE)

    def test_saved_position_is_validated(self):
        for saved, expected in ((0.25, 0.25), ('x', 0.5), (7, 0.5), (None, 0.5), (True, 0.5)):
            with patch('voice.load_settings', return_value={'position': saved}):
                w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='de'))
            self.assertEqual(w.position, expected, saved)
            w.window.destroy()

    def test_input_is_ignored_until_the_layer_is_visible(self):
        self.w.shown_at = None
        self.down(voice.Gdk.KEY_space)
        self.w.click_record()
        self.w.audio.start.assert_not_called()
        self.w.shown_at = voice.time.monotonic()  # just appeared: grace period
        self.w.click_record()
        self.w.audio.start.assert_not_called()

    def test_hold_mode_recording_started_by_click_stops_on_space_and_focus_loss(self):
        self.w.space_mode = 'hold'
        self.w.click_record()
        self.assertEqual(self.w.state, 'record')
        self.down(voice.Gdk.KEY_space)
        self.assertEqual(self.w.state, 'pause')
        self.up(voice.Gdk.KEY_space)
        self.w.click_record()
        self.w.window.is_active.return_value = False
        self.w.focus_changed()
        self.assertEqual(self.w.state, 'pause')

    def test_escape_and_parent_eof(self):
        self.down(voice.Gdk.KEY_Escape)
        self.assertEqual(self.w.exit_code, 1)
        self.w.state = 'record'
        self.w.parent_alive.return_value = False
        self.assertFalse(self.w.tick())
        self.assertEqual(self.w.exit_code, 1)



@needs_screen
class UiTests(unittest.TestCase):
    """Real GTK widgets (fallback window, no layer shell, no microphone)."""

    def setUp(self):
        record_in_window(self)
        with patch('voice.load_settings', return_value={}):
            self.w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='de'))
        self.w.audio = SimpleNamespace(segments=0, size=0)

    def tearDown(self):
        self.w.window.destroy()

    def open_preview(self, text, seconds=1):
        """A finished standalone dictation, its real audio file closed by the transcript. Returns the time it opened."""
        audio = backend.Audio(backend.runtime_dir())
        audio.wav.write(bytes(32000 * seconds))
        audio.close()
        self.w.args.host = None
        self.w.audio = audio
        self.w.state, self.w.payload = 'transcribe', text
        opened = time.monotonic()
        with patch('voice.time.monotonic', return_value=opened):
            self.assertTrue(self.w.tick())
        self.assertEqual(self.w.state, 'preview')
        return opened

    def tick_at(self, moment):
        with patch('voice.time.monotonic', return_value=moment):
            return self.w.tick()

    def preview_shows(self):
        """The text a person can read in the preview, None while it is covered."""
        view = self.w.preview_text
        if self.w.preview.get_visible_child() is not view.get_parent():
            return None
        buffer = view.get_buffer()
        return buffer.get_text(*buffer.get_bounds(), False)

    def pasted(self):
        """The text a paste gives now, None for an empty clipboard."""
        provider = self.w.window.get_clipboard().get_content()
        if provider is None:
            return None
        stream, done = Gio.MemoryOutputStream.new_resizable(), []
        provider.write_mime_type_async('text/plain;charset=utf-8', stream, GLib.PRIORITY_HIGH, None,
                                       lambda source, result: done.append(source.write_mime_type_finish(result)))
        while not done:
            GLib.MainContext.default().iteration(True)
        stream.close()
        return stream.steal_as_bytes().get_data().decode('utf-8')

    def test_standalone_preview_shows_the_text_and_its_length(self):
        # Bug: without an agent a finished dictation ended in an error, its audio file was closed already.
        self.open_preview('Hallo Welt')
        self.assertEqual(self.preview_shows(), 'Hallo Welt')
        self.assertEqual(self.w.elapsed.get_text(), '00:01')

    def test_nothing_is_drawn_while_the_preview_or_a_failure_waits(self):
        # Bug: the hidden progress bar went on with its animation, 60 frames a second for as long as the window was open.
        for end in (lambda: self.open_preview('Hallo Welt'), lambda: self.w.fail(backend.VoiceError('x'))):
            self.w.state = voice.WindowState.TRANSCRIBE
            self.w.present_state('', '', 'processing')
            self.w.progress.pulse()
            bar = self.w.progress.get_first_child().get_first_child()
            self.assertTrue(bar.has_css_class('pulse'))
            with patch.object(self.w, 'play_error'), patch.object(self.w, 'close_audio'):
                end()
            self.assertFalse(bar.has_css_class('pulse'))

    def test_uncopied_text_is_covered_after_five_minutes_and_never_lost(self):
        # Bug: the preview closed after five minutes and a text nobody had copied was gone without a notice.
        opened = self.open_preview('Hallo Welt')
        self.assertTrue(self.tick_at(opened + 299))
        self.assertEqual(self.preview_shows(), 'Hallo Welt')
        self.assertTrue(self.tick_at(opened + 301))
        self.assertIsNone(self.preview_shows())
        self.assertTrue(self.tick_at(opened + 24 * 3600))
        with patch('voice.time.monotonic', return_value=opened + 24 * 3600):
            self.w.show_button.emit('clicked')
        self.assertEqual(self.preview_shows(), 'Hallo Welt')
        self.assertTrue(self.tick_at(opened + 24 * 3600 + 301))
        self.assertIsNone(self.preview_shows())  # shown again it is covered again

    def test_quiet_piece_warning_is_shown_for_an_agent(self):
        """a skipped quiet part is visible even when the text goes to an agent."""
        self.w.audio = Mock(segments=1, size=32000, quiet_skipped=True)
        self.w.after_processing_frame = lambda callback: callback()
        with patch('voice.load_settings', return_value={}), patch('voice.dictation_words', return_value=None), \
                patch('relay.notify') as notify:
            self.w.transcribe()
        self.assertEqual(self.w.detail.get_text(), i18n.t('warn.quiet_piece'))
        notify.assert_called_once_with('Leiser Teil übersprungen\nText prüfen.')

    def test_preview_warns_when_a_quiet_piece_was_skipped(self):
        """a possibly lost quiet part must not be skipped without a visible hint."""
        self.w.quiet_skipped = True
        opened = self.open_preview('Hallo Welt')
        self.assertEqual(self.w.detail.get_text(), i18n.t('warn.quiet_piece'))
        self.tick_at(opened + 301)
        self.w.show_button.emit('clicked')
        self.assertEqual(self.w.detail.get_text(), i18n.t('warn.quiet_piece'))

    def test_processing_frame_precedes_transcription(self):
        """the processing state is visible before the long noise check begins."""
        events = []
        self.w.audio = Mock(segments=1, size=32000)
        self.w.audio.transcribe.side_effect = lambda *args: events.append(('start', self.w.kicker.get_text()))
        self.w.window.present()
        self.w.window.add_tick_callback(lambda *_: events.append(('frame', self.w.kicker.get_text())) or False)
        with patch('voice.load_settings', return_value={}), patch('voice.dictation_words', return_value=None):
            self.w.transcribe()
        self.assertEqual(events, [])
        deadline = GLib.timeout_add_seconds(5, lambda: events.append(('timeout', '')) or False)
        while not any(event[0] in ('start', 'timeout') for event in events):
            GLib.MainContext.default().iteration(True)
        GLib.source_remove(deadline)
        if not any(event[0] == 'frame' for event in events):
            require_frames(self, self.w.window, 2, 'Voice window')
        self.assertEqual(events, [('frame', i18n.t('status.transcribing').upper()),
                                  ('start', i18n.t('status.transcribing').upper())])

    def test_transcription_starts_once_when_no_frame_arrives(self):
        window = Mock()
        window.add_tick_callback.return_value = 17
        receiver = SimpleNamespace(window=window)
        loop, calls = GLib.MainLoop(), []
        deadline = GLib.timeout_add(1000, lambda: loop.quit() or False)
        voice.VoiceWindow.after_processing_frame(receiver, lambda: (calls.append('start'), loop.quit()))
        loop.run()
        if calls:
            GLib.source_remove(deadline)
        self.assertEqual(calls, ['start'])
        window.remove_tick_callback.assert_called_once_with(17)
        frame = window.add_tick_callback.call_args.args[0]
        frame(None, None)
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        self.assertEqual(calls, ['start'])

    def test_hidden_window_starts_transcription_without_a_frame(self):
        self.w.args.host = None
        self.w.audio = Mock(segments=1, size=32000, quiet_skipped=False)
        self.assertFalse(self.w.window.get_mapped())
        loop = GLib.MainLoop()
        self.w.audio.transcribe.side_effect = lambda *args: loop.quit()
        deadline = GLib.timeout_add(1000, lambda: loop.quit() or False)
        with patch('voice.load_settings', return_value={}), patch('voice.dictation_words', return_value=None):
            self.w.transcribe()
            self.w.audio.transcribe.assert_not_called()
            loop.run()
        if self.w.audio.transcribe.called:
            GLib.source_remove(deadline)
        self.w.audio.transcribe.assert_called_once()
        self.assertFalse(self.w.preparing)

    def test_transcription_starts_once_when_frame_arrives_first(self):
        window, calls = Mock(), []
        receiver = SimpleNamespace(window=window)
        with patch('voice.GLib.timeout_add', return_value=23) as timeout, \
             patch('voice.GLib.source_remove') as remove:
            voice.VoiceWindow.after_processing_frame(receiver, lambda: calls.append('start'))
            window.add_tick_callback.call_args.args[0](None, None)
            while GLib.MainContext.default().pending():
                GLib.MainContext.default().iteration(False)
            self.assertTrue(timeout.called, 'The frame fallback was not scheduled')
            timeout.call_args.args[1]()
        self.assertEqual(calls, ['start'])
        remove.assert_called_once_with(23)

    def test_enter_reaches_the_focused_show_text_button(self):
        opened = self.open_preview('Hallo Welt')
        self.tick_at(opened + 301)
        self.assertIsNone(self.preview_shows())
        self.assertIs(self.w.window.get_focus(), self.w.show_button)
        for key in voice.ENTER:
            self.assertFalse(self.w.press(None, key, key, 0))
        self.w.show_button.emit('clicked')
        self.assertEqual(self.preview_shows(), 'Hallo Welt')

    def escape(self):
        self.w.press(None, voice.Gdk.KEY_Escape, 9, 0)
        self.w.release(None, voice.Gdk.KEY_Escape, 9, 0)

    def test_one_press_does_not_discard_a_long_text_nobody_copied(self):
        """Asked for: in the preview, from 30 s of audio, Esc and × ask for a second press until the text is copied."""
        for close in (self.escape, lambda: self.w.close_button.emit('clicked')):
            with self.subTest(close=close):
                self.tearDown()
                self.setUp()
                opened = self.open_preview('Hallo Welt', seconds=31)
                with patch('voice.time.monotonic', return_value=opened + 10):
                    close()
                self.assertEqual((self.w.state, self.preview_shows()), ('preview', 'Hallo Welt'))
                self.assertEqual((self.w.kicker.get_text(), self.w.detail.get_text()),
                                 ('00:31 VERWERFEN?', 'Nochmal Esc oder × drücken'))
                self.assertTrue(self.tick_at(opened + 13))  # too late for a second press: the question goes
                self.assertEqual(self.w.kicker.get_text(), 'TRANSKRIPT LIEGT BEREIT')
                with patch('voice.time.monotonic', return_value=opened + 20):
                    close()
                self.assertEqual(self.w.state, 'preview')  # it asks again
                with patch('voice.time.monotonic', return_value=opened + 22):
                    close()
                self.assertEqual(self.w.state, 'closed')

    def test_a_press_before_the_preview_appeared_does_not_count_for_it(self):
        """Fault: Esc during recognition armed the discard, the preview took the question away, one more Esc closed."""
        self.w.audio = SimpleNamespace(segments=1, size=31 * voice.RATE * 2)
        self.w.state, self.w.payload, self.w.preparing = voice.WindowState.TRANSCRIBE, None, True
        self.escape()
        self.w.preparing = False
        opened = self.open_preview('Hallo Welt', seconds=31)
        with patch('voice.time.monotonic', return_value=opened + 1):
            self.escape()
        self.assertEqual((self.w.state, self.w.kicker.get_text()), ('preview', '00:31 VERWERFEN?'))

    def test_a_press_before_a_fault_does_not_discard_the_recording_it_kept(self):
        """Fault: the "recording kept" line replaced the question, and one more press discarded without asking."""
        self.w.runtime, self.w.play_error = self.w.runtime or backend.runtime_dir(), Mock()
        for press in (self.w.request_close, self.w.request_reset):
            with self.subTest(press=press.__name__):
                self.w.audio = SimpleNamespace(segments=1, size=31 * voice.RATE * 2, close=Mock(),
                                               keep=Mock(return_value=True))
                self.w.state = voice.WindowState.RECORD
                press()
                self.w.recover(RuntimeError('boom'))
                press()
                self.assertEqual(self.w.state, 'pause')
                self.w.audio.close.assert_not_called()

    def test_a_first_press_does_not_count_once_the_other_discard_question_stands(self):
        """Fault: Esc, Backspace, Esc closed while the line asked for Backspace, and the reverse wiped."""
        self.w.runtime = self.w.runtime or backend.runtime_dir()
        for first, other in ((self.w.request_close, self.w.request_reset),
                             (self.w.request_reset, self.w.request_close)):
            with self.subTest(first=first.__name__):
                self.w.audio = SimpleNamespace(segments=1, size=31 * voice.RATE * 2, close=Mock())
                self.w.present_state('x', '')
                self.w.state = voice.WindowState.PAUSE
                first()
                other()
                first()
                self.assertEqual(self.w.state, 'pause')
                self.w.audio.close.assert_not_called()

    def test_a_microphone_message_leaves_a_discard_question_readable(self):
        """Fault: picking a microphone painted over the question while one more press still discarded."""
        self.w.devices.inventory = self.w.mic_inventory = backend.AudioInventory()  # an answer that names no microphone
        self.w.mic_choices = ['auto']
        for state, said in ((voice.WindowState.RECORD, voice.t('detail.mic_locked')),
                            (voice.WindowState.PAUSE, voice.t('error.no_microphone'))):
            with self.subTest(state=state):
                self.w.audio = SimpleNamespace(segments=1, size=31 * voice.RATE * 2)
                self.w.present_state('x', '')
                self.w.state = state
                self.w.request_close()
                with patch('voice.save_settings'), patch('voice.load_settings', return_value={}):
                    self.w.mic_picked(None, Mock(get_index=Mock(return_value=0)))
                self.assertEqual(self.w.detail.get_text(), 'Nochmal Esc oder × drücken')
                self.w.withdraw_question()
                self.assertEqual(self.w.detail.get_text(), said)

    def test_a_recording_device_that_fails_to_close_does_not_stop_the_window(self):
        """Fault: any error but VoiceError from closing the audio left tick() and ended the window's timer."""
        broken = Mock(side_effect=OSError('bad file descriptor'))
        self.w.audio = SimpleNamespace(segments=0, size=0, close=broken, keep=Mock(return_value=False))
        self.w.state, self.w.play_error = voice.WindowState.RECORD, Mock()
        self.w.recover(RuntimeError('boom'))
        self.assertEqual(self.w.state, 'closed')
        self.w.audio = SimpleNamespace(segments=1, size=voice.RATE * 2, close=broken, transcript=Mock())
        self.w.state, self.w.payload, self.w.preparing = voice.WindowState.TRANSCRIBE, 'Hallo Welt', False
        self.w.args.host = None
        self.assertTrue(self.w.tick())
        self.assertEqual((self.w.state, self.preview_shows()), ('preview', 'Hallo Welt'))

    def test_a_short_or_wholly_copied_preview_closes_with_one_press(self):
        """Asked for: the second press is only for a long text that is not in the clipboard as a whole."""
        self.addCleanup(lambda: self.w.window.get_clipboard().set_content(None))
        for seconds, copied, state in ((29, None, 'closed'), (30, None, 'preview'), (31, 'all', 'closed'),
                                       (31, 'part', 'preview')):
            with self.subTest(seconds=seconds, copied=copied):
                self.tearDown()
                self.setUp()
                self.open_preview('Hallo Welt', seconds=seconds)
                if copied:
                    buffer = self.w.preview_text.get_buffer()
                    if copied == 'part':
                        buffer.select_range(buffer.get_start_iter(), buffer.get_iter_at_offset(5))
                    self.w.preview_text.emit('copy-clipboard')
                self.escape()
                self.assertEqual(self.w.state, state)

    def test_the_end_of_a_discard_question_does_not_paint_over_what_the_preview_says_since(self):
        """Asked for: the preview asks before it closes. Its own lines, "Copied" among them, stay readable after that."""
        self.addCleanup(lambda: self.w.window.get_clipboard().set_content(None))
        opened = self.open_preview('Hallo Welt', seconds=31)
        with patch('voice.time.monotonic', return_value=opened + 1):
            self.escape()
            self.w.copy('Hallo Welt')
        self.assertEqual(self.w.kicker.get_text(), 'TRANSKRIPT LIEGT BEREIT')
        self.assertTrue(self.tick_at(opened + 5))
        self.assertEqual(self.w.detail.get_text(), voice.t('detail.copied_all', seconds=voice.COPIED_SECONDS))

    def test_a_copied_part_stays_in_the_clipboard_and_the_window_stays_open(self):
        # Bug: copying a selection closed the window 45 s later and lost the rest. Asked for: a copy does not disappear.
        opened = self.open_preview('Hallo Welt')
        buffer = self.w.preview_text.get_buffer()
        buffer.select_range(buffer.get_start_iter(), buffer.get_iter_at_offset(5))
        self.addCleanup(self.w.window.get_clipboard().set_content, None)
        with patch('voice.time.monotonic', return_value=opened + 10):
            self.w.preview_text.emit('copy-clipboard')
        self.assertTrue(self.tick_at(opened + 60))
        self.assertEqual((self.preview_shows(), self.pasted()), ('Hallo Welt', 'Hallo'))
        self.assertTrue(self.tick_at(opened + 311))  # nobody copied the rest: covered like any other uncopied text
        self.assertEqual((self.preview_shows(), self.pasted()), (None, 'Hallo'))
        self.assertFalse(buffer.get_has_selection())  # a selection could still be pasted with a middle click

    def test_a_copy_offers_the_type_that_keeps_it_out_of_the_kde_clipboard_history(self):
        # Bug: Klipper kept every copied dictation in its history and on disk. It skips a copy that offers this type.
        self.open_preview('Hallo Welt')
        self.addCleanup(self.w.window.get_clipboard().set_content, None)
        buffer = self.w.preview_text.get_buffer()
        for start, end, copied in ((0, 0, 'Hallo Welt'), (0, 5, 'Hallo')):
            with self.subTest(copied=copied):
                buffer.select_range(buffer.get_iter_at_offset(start), buffer.get_iter_at_offset(end))
                self.w.preview_text.emit('copy-clipboard')
                offered = self.w.window.get_clipboard().get_formats().get_mime_types()
                self.assertIn('application/x-kde-syncselection', offered)
                self.assertEqual(self.pasted(), copied)

    def test_copying_everything_from_the_covered_preview_still_ends_after_45_seconds(self):
        # The docs say the window closes 45 s after everything was copied; showing the text again must not stretch that.
        opened = self.open_preview('Hallo Welt')
        self.addCleanup(self.w.window.get_clipboard().set_content, None)
        self.assertTrue(self.tick_at(opened + 301))
        with patch('voice.time.monotonic', return_value=opened + 310):
            self.w.copy(self.w.payload)
            self.w.show_button.emit('clicked')
        self.assertTrue(self.tick_at(opened + 354))
        self.assertFalse(self.tick_at(opened + 356))

    def copy_and_close(self, then, time_over=False):
        """Runs the program like `whisptastic` does: everything is copied, the window is closed by hand, with time_over
        just when it would close by itself. Calls then(clipboard) if the program goes on after its last tick. Returns
        whether the window was still there at that moment and what a paste gave."""
        folder = Path(tempfile.mkdtemp(prefix='whisptastic-copytest-', dir=backend.runtime_dir()))
        self.addCleanup(shutil.rmtree, folder)
        self.addCleanup(self.w.window.get_clipboard().set_content, None)
        self.w.args.host = None
        found, waiting = [], []

        def after_last_tick():
            waiting.clear()
            found.append((self.w.window.get_mapped(), self.pasted()))
            then(self.w.window.get_clipboard())
            return False

        real_tick = self.w.tick

        def tick():
            goes_on = real_tick()
            if not goes_on:  # in the next round of the loop, which never comes when this tick ended the program
                waiting.append(GLib.idle_add(after_last_tick))
            return goes_on

        def use():
            self.w.close_audio()  # run() opened its own; the finished dictation brings another one
            self.open_preview('Hallo Welt')
            self.w.copy('Hallo Welt')
            if time_over:
                self.w.deadline = time.monotonic()
            self.w.request_close()
            return False

        def endless():
            found.append('did not end')
            self.w.loop.quit()
            return True

        GLib.idle_add(use)
        limit = GLib.timeout_add_seconds(10, endless)
        with patch('voice.runtime_dir', return_value=folder), patch('voice.add_unix_signal'), \
                patch.object(self.w, 'ask_microphone'), patch.object(self.w, 'tick', tick):
            self.w.run()
        for source in (limit, *waiting):
            GLib.source_remove(source)
        return found

    def test_a_copied_text_outlives_the_window_until_something_else_is_copied(self):
        # Asked for: the window closes by itself, but the copied text must not disappear with it.
        other = voice.Gdk.ContentProvider.new_for_bytes('text/plain;charset=utf-8', GLib.Bytes.new(b'etwas anderes'))
        found = self.copy_and_close(lambda clipboard: clipboard.set_content(other))
        self.assertEqual(found, [(False, 'Hallo Welt')])
        self.assertEqual(self.pasted(), 'etwas anderes')

    def test_kept_copy_terminal_line_shows_its_key(self):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        output = os.fdopen(slave, 'w', encoding='utf-8')
        self.addCleanup(output.close)
        other = voice.Gdk.ContentProvider.new_for_bytes('text/plain;charset=utf-8', GLib.Bytes.new(b'etwas anderes'))
        with patch('voice.sys.stderr', output), patch.dict(os.environ, {'NO_COLOR': '1'}):
            self.copy_and_close(lambda clipboard: clipboard.set_content(other))
        os.set_blocking(master, False)
        data = b''
        while select.select([master], [], [], 0)[0]:
            data += os.read(master, 4096)
        lines = [line for line in data.decode().splitlines() if line.startswith('Die Kopie')]
        self.assertEqual(lines, ['Die Kopie bleibt in der Zwischenablage. [Strg+C] hier entfernt sie.'])

    def test_closing_by_hand_just_when_the_time_is_over_keeps_the_copy(self):
        # Bug: the tick still pending found the time over and ended the program, and the copied text was gone.
        found = self.copy_and_close(lambda _: self.w.terminate(), time_over=True)
        self.assertEqual(found, [(False, 'Hallo Welt')])

    def test_ending_the_program_after_its_window_closed_removes_the_copy(self):
        # The setup guide: in a terminal the command goes on after the window closed, Ctrl+C there removes the copy.
        found = self.copy_and_close(lambda _: self.w.terminate())
        self.assertEqual(found, [(False, 'Hallo Welt')])
        self.assertIsNone(self.pasted())

    def test_an_error_lets_another_terminal_dictate_and_starts_over_after_it(self):
        """Asked for: two tabs. An error view stays for 30 s and records nothing."""
        folder = Path(tempfile.mkdtemp(prefix='whisptastic-locktest-', dir=backend.runtime_dir()))
        self.addCleanup(shutil.rmtree, folder)
        self.w.runtime, self.w.lock = folder, backend.lock_runtime(folder)
        self.w.audio = backend.Audio(folder)
        self.w.fail(backend.VoiceError('kaputt'))
        other = backend.lock_runtime(folder)
        self.w.reset()  # Backspace while the other one records
        self.assertEqual(self.w.state, 'error')
        os.close(other)
        self.w.reset()
        self.addCleanup(self.w.release_recorder)
        self.assertEqual(self.w.state, 'pause')
        with self.assertRaises(backend.AlreadyOpen):
            backend.lock_runtime(folder)

    def test_an_open_preview_lets_the_next_dictation_start(self):
        # The preview may stay open for hours; before, its lock answered the next one with "already open".
        # A folder of its own: a Whisptastic window open right now holds the lock of the session's folder.
        folder = Path(tempfile.mkdtemp(prefix='whisptastic-locktest-', dir=backend.runtime_dir()))
        self.addCleanup(shutil.rmtree, folder)
        self.w.lock = backend.lock_runtime(folder)
        self.open_preview('Hallo Welt')
        os.close(backend.lock_runtime(folder))

    def test_wrong_types_in_settings_fall_back_to_defaults(self):
        broken = {'space_mode': [], 'placement': {}, 'microphone': 7, 'start_view': ['pill'], 'gpu': True}
        voice.SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        voice.SETTINGS.write_text(json.dumps(broken))
        self.addCleanup(voice.SETTINGS.unlink, missing_ok=True)
        settings = voice.load_settings()
        self.assertEqual(settings, {'gpu': True})
        with patch('voice.load_settings', return_value=settings):
            w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='de'))
        try:
            self.assertEqual(w.space_mode, voice.DEFAULT_MODE)
        finally:
            w.window.destroy()

    def test_backspace_discards_a_finished_text_while_keys_are_held(self):
        audio = backend.Audio(backend.runtime_dir())
        audio.wav.write(bytes(32000))
        audio.close()  # the transcript closed the file
        self.w.audio, self.w.runtime = audio, backend.runtime_dir()
        self.w.state, self.w.payload = 'transcribe', 'Hallo Welt'
        self.w.request_reset()
        self.assertIsNone(self.w.payload)
        self.assertNotEqual(self.w.state, 'transcribe')

    def redrawn_by(self, call):
        """Run call and return (dots redrawn, meters redrawn, frame-clock callbacks added)."""
        widgets = [*self.w.dots, self.w.wave, self.w.pill_wave]
        draws, ticks = [], []
        for widget in widgets:
            draws.append(patch.object(widget, 'queue_draw').start())
            ticks.append(patch.object(widget, 'add_tick_callback').start())
        try:
            call()
        finally:
            patch.stopall()
        dots = len(self.w.dots)
        return ([mock.called for mock in draws[:dots]], [mock.called for mock in draws[dots:]],
                sum(mock.call_count for mock in ticks))

    def test_ready_state_runs_no_frame_clock_callbacks(self):
        def ready():
            self.w.present_state('Bereit', '')
            self.w.meter.push(-20.0)
        self.assertEqual(self.redrawn_by(ready)[2], 0)

    def test_recording_redraws_with_the_tick_and_not_with_every_screen_frame(self):
        blocks = [[(-48.0, -52.0), (-18.0, -22.0), (-24.0, -28.0), (-30.0, -34.0), (-20.0, -25.0), (-22.0, -27.0)]]
        self.w.audio = SimpleNamespace(segments=1, size=32000, started=time.monotonic(), size_since_start=3200,
                                       check_capture=lambda: None, frames=lambda: blocks.pop() if blocks else [])
        self.w.parent_alive = lambda: True
        self.w.state, self.w.capture_live = 'record', True
        self.assertEqual(self.redrawn_by(lambda: self.w.present_state('Aufnahme', '', 'recording'))[2], 0)

        start = time.monotonic()
        seen = [self.redrawn_by(lambda: self.tick_at(start + step * 0.05)) for step in range(3)]
        for dots, _meters, callbacks in seen:
            self.assertEqual((dots, callbacks), ([True, True], 0))  # studio and pill dot
        self.assertEqual(seen[-1][1], [True, True])  # studio and pill meter, with the released levels
        self.assertGreater(max(self.w.meter.levels), 0.0)

        self.w.state = 'pause'
        self.w.present_state('Pausiert', '')
        self.assertEqual(self.redrawn_by(lambda: self.tick_at(start + 0.2))[0], [False, False])

    def test_a_discard_right_after_a_pause_clears_the_level_bars(self):
        self.w.audio = backend.Audio(backend.runtime_dir())
        self.w.runtime = backend.runtime_dir()
        self.w.state = 'pause'
        self.w.meter.push(-20.0)
        self.assertEqual(self.redrawn_by(self.w.reset)[1], [True, True])
        self.assertEqual(max(self.w.meter.levels), 0.0)

    def test_state_matrix(self):
        w = self.w
        w.state = 'pause'
        w.present_state('Bereit', '')
        self.assertFalse(w.done_button.get_sensitive())  # nothing recorded yet
        self.assertTrue(w.settings_button.get_sensitive())
        self.assertEqual(w.dot_mode, 'idle')
        w.state, w.capture_live, w.audio.segments = 'record', True, 1
        w.present_state('Aufnahme', '', 'recording')
        self.assertTrue(w.done_button.get_sensitive())
        self.assertTrue(w.pill_done.get_sensitive())
        self.assertFalse(w.settings_button.get_sensitive())
        self.assertEqual(w.dot_mode, 'live')
        self.assertEqual(w.record_button.get_icon_name(), 'media-playback-pause-symbolic')
        w.state = 'transcribe'
        w.present_state('Wird transkribiert', '', 'processing')
        self.assertFalse(w.done_button.get_sensitive())
        self.assertFalse(w.record_button.get_sensitive())
        self.assertEqual(w.wave_stack.get_visible_child_name(), 'progress')
        self.assertEqual(w.dot_mode, 'processing')

    def test_view_toggle_and_its_limits(self):
        w = self.w
        w.toggle_view()
        self.assertEqual(w.views.get_visible_child_name(), 'pill')
        self.assertTrue(w.window.has_css_class('pill'))
        w.state = 'error'
        w.present_state('Nichts eingefügt', 'x', 'failed')
        self.assertEqual(w.view, 'studio')  # details only fit the studio
        self.assertFalse(w.window.has_css_class('pill'))
        w.state = 'preview'
        w.toggle_view()
        self.assertEqual(w.view, 'studio')

    def test_record_button_is_red_only_while_it_starts_a_recording(self):
        w = self.w
        w.audio = SimpleNamespace(segments=0, size=0, stop=Mock(return_value=False))
        w.present_state('Bereit', '')
        for button in (w.record_button, w.studio_record):
            self.assertTrue(button.has_css_class('voice-rec'))
        w.state = 'record'
        w.present_state('Aufnahme', '', 'recording')
        for button in (w.record_button, w.studio_record):
            self.assertFalse(button.has_css_class('voice-rec'))  # pause icon stays neutral

    def test_start_view_comes_from_settings(self):
        for stored, expected in (({'start_view': 'pill'}, 'pill'), ({'start_view': 'bogus'}, 'studio'),
                                 ({'start_view': ['pill']}, 'studio'), ({}, 'studio')):
            with patch('voice.load_settings', return_value=stored):
                w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='de'))
            try:
                self.assertEqual(w.view, expected, stored)
                self.assertEqual(w.views.get_visible_child_name(), expected)
            finally:
                w.window.destroy()

    def test_own_view_icons_exist_and_are_installed(self):
        here = Path(voice.__file__).parent
        for name in ('whisptastic-mini-symbolic', 'whisptastic-expand-symbolic'):
            self.assertTrue((here / 'icons' / f'{name}.svg').is_file())
            self.assertTrue(voice.Gtk.IconTheme.get_for_display(self.w.window.get_display()).has_icon(name))

    def test_warnings_leave_the_pill_once_per_kind(self):
        w = self.w
        w.toggle_view('pill')
        w.warn('Noch 00:59 bis zur Maximallänge', 'limit')
        self.assertEqual(w.view, 'studio')
        w.toggle_view('pill')
        w.warn('Noch 00:58 bis zur Maximallänge', 'limit')
        self.assertEqual(w.view, 'pill')  # the user went back on purpose
        w.warn('', 'microphone')
        self.assertEqual(w.view, 'pill')  # no text, no jump

    def test_drag_saves_only_after_movement(self):
        w = self.w
        w.margin, w.span = (400, 28), (2560, 1396)
        with patch('voice.save_settings') as save, patch.object(w, 'layer_size', return_value=(600, 400)):
            w.drag_begin(None, 0, 0)
            w.drag_end()
            save.assert_not_called()
            w.drag_begin(None, 0, 0)
            w.margin = (520, 300)
            w.drag_end()
            save.assert_called_once_with(position=round(820 / 2560, 4), lift=round(300 / 1396, 4),
                                         placement='last')

    def test_dragging_away_from_a_fixed_spot_switches_to_last_position(self):
        w = self.w
        w.placement, w.margin, w.span = 'top', (980, 900), (2560, 1396)
        with patch('voice.save_settings') as save, patch.object(w, 'layer_size', return_value=(600, 400)):
            w.drag_begin(None, 0, 0)
            w.margin = (700, 600)
            w.drag_end()
        self.assertEqual(w.placement, 'last')
        self.assertEqual(save.call_args.kwargs['placement'], 'last')

    def test_shaky_click_keeps_a_fixed_spot(self):
        w = self.w
        w.placement, w.margin, w.span = 'bottom', (980, 28), (2560, 1396)
        with patch('voice.save_settings') as save, patch.object(w, 'layer_size', return_value=(600, 400)), \
                patch.object(voice, 'LayerShell', Mock()):
            w.drag_begin(None, 0, 0)
            w.margin = (982, 31)
            w.drag_end()
        save.assert_not_called()
        self.assertEqual(w.placement, 'bottom')
        self.assertEqual(w.margin, (980, 28))

    def test_top_waits_for_the_measured_free_height(self):
        w = self.w
        w.layered, w.placement, w.free_height = True, 'top', None
        with patch.object(w, 'area', return_value=(2560, 1440)), \
                patch.object(w, 'layer_size', return_value=(600, 400)), patch.object(voice, 'LayerShell', Mock()):
            w.place()
            self.assertEqual(w.margin[1], voice.LAYER_BOTTOM)  # bottom until the panels are known
            w.free_height = 1396
            w.place()
            self.assertEqual(w.margin[1], 1440 - 400 - voice.LAYER_BOTTOM)

    def test_placements(self):
        area, size = (2560, 1396), (600, 400)
        centre = voice.layer_margin(0.5, 2560, 600)
        self.assertEqual(voice.placed_margin('bottom', 0.1, 0.9, area, size), (centre, voice.LAYER_BOTTOM))
        self.assertEqual(voice.placed_margin('top', 0.1, 0.9, area, size),
                         (centre, 1396 - 400 - voice.LAYER_BOTTOM))  # same gap to the top edge
        self.assertEqual(voice.placed_margin('center', 0.1, 0.9, area, size), (centre, (1396 - 400) // 2))
        self.assertEqual(voice.placed_margin('last', 0.25, 0.5, area, size),
                         (voice.layer_margin(0.25, 2560, 600), 698))
        self.assertEqual(voice.placed_margin('last', 0.5, None, area, size), (centre, voice.LAYER_BOTTOM))

    def test_placement_setting_is_validated(self):
        for stored, expected in (({'placement': 'top'}, 'top'), ({'placement': 'left'}, 'last'),
                                 ({'placement': 3}, 'last'), ({'placement': []}, 'last'), ({}, 'last')):
            with patch('voice.load_settings', return_value=stored):
                w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='de'))
            try:
                self.assertEqual(w.placement, expected, stored)
            finally:
                w.window.destroy()

    def test_drag_moves_freely_in_both_directions_and_stays_on_screen(self):
        w = self.w
        w.span, w.committed, w.margin = (2560, 1396), (400, 28), (400, 28)
        with patch.object(w, 'layer_size', return_value=(600, 400)), \
                patch.object(voice, 'LayerShell', Mock()):
            w.drag_update(None, 100, -300)  # right and up
            self.assertEqual(w.margin, (500, 328))
            w.drag_update(None, -5000, 5000)  # far left and down: clamped
            self.assertEqual(w.margin, (voice.LAYER_EDGE, voice.LAYER_EDGE))
            w.drag_update(None, 0, -5000)  # far up: below the top edge
            self.assertEqual(w.margin[1], 1396 - 400 - voice.LAYER_EDGE)

    def test_saved_vertical_position_is_validated(self):
        for saved, expected in ((0.3, 0.3), (2, None), ('x', None), (False, None)):
            with patch('voice.load_settings', return_value={'lift': saved}):
                w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='de'))
            self.assertEqual(w.lift, expected, saved)
            w.window.destroy()

    def test_first_placement_gives_up_and_shows(self):
        w = self.w
        w.layered = True
        w.window.set_opacity(0)
        with patch.object(w, 'place', return_value=False):
            results = [w.place_first() for _ in range(voice.PLACE_TRIES)]
        self.assertTrue(all(results[:-1]))
        self.assertFalse(results[-1])
        self.assertEqual(w.window.get_opacity(), 1)
        self.assertIsNotNone(w.shown_at)

    def test_language_switch_is_live(self):
        w = self.w
        w.state = 'pause'
        try:
            with patch.object(w, 'microphone'):
                w.set_language('en')
            self.assertEqual(w.hints['space'][1].get_text(), 'Record')
            self.assertEqual(w.kicker.get_text(), 'READY')
            self.assertEqual(w.done_button.get_tooltip_text(), 'Done (Enter)')
        finally:
            i18n.set_language('de')

    @unittest.skipUnless(hasattr(voice.Gtk, 'InterfaceColorScheme'), 'GTK older than 4.20 has no colour scheme setting')
    def test_css_follows_the_system_colour_scheme(self):
        provider = voice.STYLE[0]
        settings = voice.Gtk.Settings.get_default()
        before = settings.props.gtk_interface_color_scheme
        try:
            settings.props.gtk_interface_color_scheme = voice.Gtk.InterfaceColorScheme.LIGHT
            self.assertEqual(provider.props.prefers_color_scheme, voice.Gtk.InterfaceColorScheme.LIGHT)
            self.assertEqual(voice.theme(), 'light')
            settings.props.gtk_interface_color_scheme = voice.Gtk.InterfaceColorScheme.DARK
            self.assertEqual(provider.props.prefers_color_scheme, voice.Gtk.InterfaceColorScheme.DARK)
            self.assertEqual(voice.theme(), 'dark')
        finally:
            settings.props.gtk_interface_color_scheme = before


def load_script(name, filename):
    from importlib.machinery import SourceFileLoader
    from importlib.util import module_from_spec, spec_from_loader
    loader = SourceFileLoader(name, str(Path(__file__).with_name(filename)))
    module = module_from_spec(spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


def frames_seen(window, wanted):
    """How many frames, up to `wanted`, the display asks `window` to draw within five seconds."""
    loop, frames = GLib.MainLoop(), []

    def frame(_widget, _clock):
        frames.append(True)
        if len(frames) < wanted:
            return True
        loop.quit()
        return False

    tick = window.add_tick_callback(frame)
    timeout = GLib.timeout_add_seconds(5, lambda: (loop.quit(), False)[1])
    loop.run()
    if len(frames) == wanted:
        GLib.source_remove(timeout)
    else:
        window.remove_tick_callback(tick)
    return len(frames)


def run_spawned(args, input=None, timeout=10):
    """subprocess.run for a sandbox command, started as the app starts it. A command handed to subprocess itself is
    a TypeError as soon as it holds a NamelessFile, and every sandbox holds one, its seccomp filter."""
    proc = backend.spawn(args, stdin=subprocess.DEVNULL if input is None else subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with proc:
        try:
            stdout, stderr = proc.communicate(input, timeout=timeout)
        finally:
            backend.kill(proc)
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


def require_bubblewrap(test):
    # Containers often lack bubblewrap, or forbid its namespaces or mounts. The flags are typed, not taken from
    # backend.box(), so a fault there still fails.
    probe = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns', '--ro-bind', '/', '/',
             '--dev', '/dev', '/usr/bin/true']
    if not os.path.exists(probe[0]):
        test.skipTest('bubblewrap not installed')
    if subprocess.run(probe, capture_output=True, timeout=10).returncode:
        test.skipTest('bubblewrap cannot build a sandbox here')


def require_keyboard(test):
    seat = voice.Gdk.Display.get_default().get_default_seat()
    if seat is None or seat.get_keyboard() is None:
        test.skipTest('the display has no keyboard')


def require_seat(test):
    # GTK puts a menu that closes on a click outside on the screen only with a seat. Headless weston has none, so there
    # the menu counts as visible but is never drawn, and nothing in it gets the focus.
    if voice.Gdk.Display.get_default().get_default_seat() is None:
        test.skipTest('Runner limitation: the display has no input devices, so GTK never draws an open menu')


def require_frames(test, window, wanted, label='Settings'):
    """Fail unless `window` draws `wanted` frames, and say whether the window or the display is at fault."""
    seen = frames_seen(window, wanted)
    if seen == wanted:
        return
    empty = voice.Gtk.Window(child=voice.Gtk.Label(label='frame probe'))
    empty.present()
    try:
        control = frames_seen(empty, wanted)
    finally:
        empty.destroy()
    if control < wanted:
        test.fail(f'Runner limitation: the display gave an empty window only {control} of {wanted} frames. A virtual '
                  'KWin needs a GPU render node (/dev/dri/renderD*) for this, see docs/development.md.')
    test.fail(f'{label} drew {seen} of {wanted} frames while an empty window drew all of them')


def quick_devices(test):
    """The devices answer the windows at once; MicrophoneNameTests and SlowDeviceTests have the slow ones."""
    for patcher in (patch('voice.audio_inventory', return_value=backend.AudioInventory()), patch('voice.MIC_WAIT', 5),
                    patch('settings_window.audio_inventory', return_value=backend.AudioInventory())):
        patcher.start()
        test.addCleanup(patcher.stop)


def slow_devices(test, inventory, module='settings_window'):
    """Device queries that answer only once the returned event is set; also the list of started queries."""
    answer, started = threading.Event(), []

    def query():
        started.append(threading.current_thread())
        answer.wait(5)
        return inventory

    patcher = patch(f'{module}.audio_inventory', side_effect=query)
    patcher.start()
    test.addCleanup(patcher.stop)
    test.addCleanup(lambda: [thread.join(5) for thread in started if thread is not threading.current_thread()])
    test.addCleanup(answer.set)
    return answer, started


@needs_screen
class SettingsWindowTests(unittest.TestCase):
    """The settings window with real GTK widgets; the microphone is never opened."""

    def setUp(self):
        with patch('voice.load_settings', return_value={}):
            self.w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='de'))
        import settings_window
        self.sw = settings_window
        # Fixed example hardware, so every test machine shows the same rows and limits (4 physical cores).
        example = backend.Hardware('Example CPU', 4, 8, 8, ['Example GPU'], 'Example GPU', True)
        with patch('voice.audio_inventory', return_value=backend.AudioInventory()), \
                patch('settings_window.detect_hardware', return_value=example), \
                patch('voice.load_settings', return_value={}):
            self.s = settings_window.SettingsWindow(self.w)

    def tearDown(self):
        self.s.close(show_main=False)
        self.w.window.destroy()

    def widgets(self, widget):
        yield widget
        child = widget.get_first_child()
        while child is not None:
            yield from self.widgets(child)
            child = child.get_next_sibling()

    def test_closing_the_settings_leaves_a_discard_question_readable(self):
        """Fault: closing Settings without a microphone painted the error over the question's instruction."""
        self.w.audio = SimpleNamespace(segments=1, size=31 * voice.RATE * 2)
        self.w.present_state('x', '')
        self.w.state = voice.WindowState.PAUSE
        self.w.request_close()
        self.s.close(show_main=False)  # the answer of setUp named no microphone
        self.assertEqual(self.w.detail.get_text(), 'Nochmal Esc oder × drücken')
        self.w.withdraw_question()
        self.assertEqual(self.w.detail.get_text(), i18n.t('error.no_microphone'))

    def test_key_rows_fit_their_native_lines_on_first_paint(self):
        loop = GLib.MainLoop()
        allocations = []
        labels = [w for w in self.widgets(self.s.window) if isinstance(w, voice.KeyText)
                  and not w.get_ancestor(voice.Gtk.Popover)
                  and w.get_text() in (i18n.t('row.space'), i18n.t('row.right_ctrl'))]

        def realized(window):
            clock = window.get_frame_clock()

            def painted(clock):
                if not window.get_mapped():
                    return
                clock.disconnect(handler)
                for widget in labels:
                    y, height = widget.get_line_yrange(widget.get_buffer().get_end_iter())
                    allocations.append((widget.get_text(), widget.get_height(), y + height))
                loop.quit()

            handler = clock.connect('after-paint', painted)

        self.s.window.connect('realize', realized)
        self.s.present()
        timeout = GLib.timeout_add_seconds(5, lambda: (loop.quit(), False)[1])
        loop.run()
        if allocations:
            GLib.source_remove(timeout)
        self.assertEqual(len(allocations), 2, 'Settings did not paint all key rows')
        for text, height, bottom in allocations:
            self.assertGreater(bottom, 0, text)
            self.assertEqual(height, bottom, text)

    def test_key_text_measurement_matches_native_lines(self):
        self.addCleanup(i18n.set_language, 'de')
        for lang in ('de', 'en'):
            i18n.set_language(lang)
            for text in (i18n.t('row.space'), i18n.t('row.right_ctrl'), i18n.t('info.right_ctrl.note'),
                         i18n.t('info.key.note'), 'Üß · Space und Enter\nPress Ctrl+Space to try again'):
                widget = voice.KeyText(text, 'voice-row-sub')
                window = voice.Gtk.Window(child=widget)
                window.present()
                try:
                    for width in (128, 238, 251, 266, 389, 429):
                        with self.subTest(lang=lang, text=text, width=width):
                            height = widget.measure(voice.Gtk.Orientation.VERTICAL, width)[0]
                            widget.allocate(width, height, -1, None)
                            y, line_height = widget.get_line_yrange(widget.get_buffer().get_end_iter())
                            self.assertGreater(y + line_height, 0)
                            self.assertEqual(height, y + line_height)
                finally:
                    window.destroy()

    def test_key_help_popover_has_bounded_scrollable_height(self):
        popover = self.s.right_ctrl_info.get_popover()
        scroll = popover.get_child()
        self.assertIsInstance(scroll, voice.Gtk.ScrolledWindow)
        self.assertIs(scroll.get_child().get_child(), self.s.right_ctrl_card)
        self.assertEqual(scroll.get_policy()[0], voice.Gtk.PolicyType.NEVER)
        self.assertTrue(scroll.get_propagate_natural_height())
        minimum, natural, _, _ = scroll.measure(voice.Gtk.Orientation.VERTICAL, 322)
        self.assertGreater(natural, 0)
        self.assertLess(minimum, natural)
        card_natural = self.s.right_ctrl_card.measure(voice.Gtk.Orientation.VERTICAL, 322)[1]
        self.assertEqual(natural, card_natural)

    def dictation_help_sizes(self, window_height):
        self.s.window.set_default_size(584, window_height)
        self.s.present()
        require_frames(self, self.s.window, 3)
        self.s.keys_info.popup()
        popover = self.s.keys_info.get_popover()
        scroll = popover.get_child()
        height = self.s.window.get_height()
        natural = scroll.measure(voice.Gtk.Orientation.VERTICAL, 320)[1]
        card = scroll.get_child().get_child()
        card_height = card.measure(voice.Gtk.Orientation.VERTICAL, 320)[1]
        self.s.keys_info.popdown()
        return height, natural, card_height

    def test_dictation_help_fits_a_short_settings_window(self):
        height, natural, card_height = self.dictation_help_sizes(300)
        self.assertGreater(card_height, height - 70)
        self.assertLessEqual(natural, height - 70)
        self.assertLess(natural, card_height)

    def test_dictation_help_keeps_its_height_with_room(self):
        height, natural, card_height = self.dictation_help_sizes(800)
        self.assertLess(card_height, height - 96)
        self.assertEqual(natural, card_height)

    def test_right_column_never_grows_past_its_width(self):
        columns = [w for w in self.widgets(self.s.window)
                   if isinstance(w, voice.Gtk.Box) and w.get_size_request()[0] == self.sw.DROPDOWN_WIDTH]
        self.assertGreaterEqual(len(columns), 10)
        for column in columns:
            minimum, natural, _b, _bn = column.measure(voice.Gtk.Orientation.HORIZONTAL, -1)
            self.assertEqual((minimum, natural), (self.sw.DROPDOWN_WIDTH, self.sw.DROPDOWN_WIDTH))

    def finish_device_query(self, answer):
        answer.set()
        self.s.device_query.join(5)
        self.assertFalse(self.s.device_query.is_alive())
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)

    def test_a_slow_device_query_does_not_stop_the_window(self):
        # Bug: the window froze for each device query, 3 s when PipeWire hung. Asked for: cut what makes users wait.
        answer, started = slow_devices(self, backend.AudioInventory())
        self.assertTrue(self.s.poll_devices())
        self.assertNotIn(threading.current_thread(), started)
        self.assertTrue(self.s.device_query.is_alive())  # still without an answer, and the window goes on
        first = self.s.device_query
        self.assertTrue(self.s.poll_devices())
        self.assertIs(self.s.device_query, first)  # a hanging PipeWire must not pile up queries
        self.finish_device_query(answer)
        self.assertEqual(started, [first])
        self.assertTrue(self.s.poll_devices())
        self.assertIsNot(self.s.device_query, first)

    def test_a_changed_device_list_appears_and_keeps_a_choice_made_meanwhile(self):
        # The usage guide: Settings read the device list every 2 s.
        first, second = (backend.Microphone(f'mic{i}', f'Mic {i}', 'usb', 0) for i in (1, 2))
        self.s.show_devices(self.s.main.devices.number(), backend.AudioInventory([first], 'mic1'))
        answer, _started = slow_devices(self, backend.AudioInventory([second, first], 'mic2'))
        self.s.poll_devices()
        with patch('voice.save_settings'):
            self.s.mic.set_selected(self.s.mic_choices.index('mic1'))
        self.finish_device_query(answer)
        self.assertEqual(self.s.mic_choices, ['auto', 'mic2', 'mic1'])
        self.assertEqual(self.s.mic_choices[self.s.mic.get_selected()], 'mic1')

    def test_a_device_answer_after_closing_is_ignored(self):
        # Closing Settings must not wait for the query, so its answer can come later.
        answer, _started = slow_devices(self, backend.AudioInventory([backend.Microphone('mic1', 'Mic 1', 'usb', 0)]))
        self.s.poll_devices()
        self.s.close(show_main=False)
        with patch.object(self.s, 'fill_microphones') as fill:
            self.finish_device_query(answer)
        fill.assert_not_called()

    def test_hardware_row_opens_and_closes_and_names_what_runs(self):
        s = self.s
        head = next(w for w in self.widgets(s.window) if w.has_css_class('voice-expander'))
        revealer = s.gpu.get_ancestor(voice.Gtk.Revealer)
        self.assertIs(s.threads.get_ancestor(voice.Gtk.Revealer), revealer)
        self.assertFalse(revealer.get_reveal_child())  # closed on every open
        head.emit('clicked')
        self.assertTrue(revealer.get_reveal_child())
        head.emit('clicked')
        self.assertFalse(revealer.get_reveal_child())
        with patch('voice.save_settings'):
            s.gpu.set_active(False)
            s.threads.set_value(3)
        self.assertEqual(s.hardware_sub.get_text(), i18n.t('sub.hardware_cpu', threads=3))

    def test_mac_hardware_offers_threads_without_claiming_a_missing_card(self):
        """Mac settings regression: the CPU-only engine does not inventory graphics cards."""
        from test_macos import mac_backend
        with patch.object(voice, 'MAC', True), patch.object(self.sw, 'detect_hardware', mac_backend().detect_hardware):
            settings = self.sw.SettingsWindow(self.w)
        self.addCleanup(settings.close, show_main=False)
        hardware = settings.threads.get_ancestor(voice.Gtk.Revealer)
        labels = [w.get_text() for w in self.widgets(hardware) if isinstance(w, voice.Gtk.Label)]
        self.assertIn(i18n.t('row.cpu'), labels)
        self.assertNotIn(i18n.t('sub.gpu_none'), labels)
        self.assertNotIn(i18n.t('row.gpu'), labels)

    def test_threads_spinner_caps_saved_high_value_without_rewriting_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / 'settings.json'
            saved = {'gpu': False, 'threads': 16}
            settings_path.write_text(json.dumps(saved))
            hw = backend.Hardware('Example 8-Core CPU', 8, 16, 16, [], None, False)
            with patch('voice.SETTINGS', settings_path), \
                    patch('voice.audio_inventory', return_value=backend.AudioInventory()), \
                    patch('backend.max_threads', return_value=8), \
                    patch('settings_window.detect_hardware', return_value=hw):
                s = self.sw.SettingsWindow(self.w)
            try:
                adj = s.threads.get_adjustment()
                self.assertEqual((int(adj.get_lower()), int(adj.get_upper())), (1, 8))
                self.assertEqual(int(s.threads.get_value()), 8)
                self.assertEqual(s.hardware_sub.get_text(), i18n.t('sub.hardware_cpu', threads=8))
                self.assertEqual(s.threads.get_tooltip_text(), i18n.t('sub.cores', threads=8))
                self.assertEqual(json.loads(settings_path.read_text()), saved)
            finally:
                s.close(show_main=False)

    def test_start_view_choice_is_saved(self):
        with patch('voice.save_settings') as save:
            self.s.view.set_selected(voice.VIEWS.index('pill'))
        save.assert_called_with(start_view='pill')

    def test_error_sound_choice_preview_and_info(self):
        s = self.s
        self.assertEqual(s.sound.get_selected(), self.sw.sound.CHOICES.index('serious'))  # default
        s.player = Mock()
        s.sound_preview.emit('clicked')
        s.player.play.assert_called_once_with('serious')
        with patch('voice.save_settings') as save:
            s.sound.set_selected(0)
        save.assert_called_with(error_sound='off')
        self.assertFalse(s.sound_preview.get_sensitive())  # nothing to hear
        with patch('voice.save_settings'):
            s.sound.set_selected(1)
        self.assertTrue(s.sound_preview.get_sensitive())
        s.sound_preview.emit('clicked')
        s.player.play.assert_called_with('bell')

    def test_a_row_without_a_second_line_leaves_no_gap(self):
        """The clean-interface plan: Settings shows a second line only when it says something."""
        subs = [w for w in self.widgets(self.s.window) if w.has_css_class('voice-row-sub')]
        self.assertIn(self.s.key_sub, subs)
        self.assertFalse(self.s.key_sub.get_visible())
        for sub in subs:
            self.assertEqual(sub.get_visible(), bool(sub.get_text()), sub.get_text())

    def test_dictation_key_is_recorded_and_checked(self):
        s, G = self.s, voice.Gdk
        self.assertEqual(s.key_button.get_label(), 'Strg+Leertaste')
        self.assertFalse(s.key_sub.get_visible())  # nothing to say about a key that works
        self.assertTrue(s.key_button.get_child().has_css_class('voice-key'))
        keys = voice.Gtk.EventControllerKey()
        s.window.add_controller(keys)
        with patch('voice.save_settings') as save:
            s.record_key()
            self.assertEqual(s.key_button.get_label(), 'Taste drücken …')
            self.assertTrue(s.key(keys, G.KEY_Control_L, 37, G.ModifierType.CONTROL_MASK))  # modifier alone waits
            self.assertTrue(s.recording_key)
            with patch.object(self.sw, 'key_name', return_value='ctrl+c'):
                s.key(keys, G.KEY_c, 54, G.ModifierType.CONTROL_MASK)
            save.assert_not_called()
            self.assertIn('Das Terminal braucht Strg+C', s.key_sub.get_text())
            s.record_key()
            with patch.object(self.sw, 'key_name', return_value='ctrl+space'):
                s.key(keys, G.KEY_space, 65, G.ModifierType.CONTROL_MASK)
            save.assert_called_with(dictation_key='ctrl+space')
            self.assertEqual(s.key_button.get_label(), 'Strg+Leertaste')
            self.assertIn('von Shells und Agenten oft genutzt', s.key_sub.get_text())
            s.record_key()
            s.key(keys, G.KEY_BackSpace, 22, 0)
            save.assert_called_with(dictation_key='')
            self.assertEqual(s.key_button.get_label(), 'Keine')
            s.record_key()
            with patch.object(s, 'close') as close:
                s.key(keys, G.KEY_Escape, 9, 0)  # cancels the recording, does not close the window
            close.assert_not_called()
            self.assertFalse(s.recording_key)

    def test_key_names_from_gdk(self):
        G = voice.Gdk
        keys = voice.Gtk.EventControllerKey()
        self.s.window.add_controller(keys)
        self.assertEqual(self.sw.key_name(keys, G.KEY_space, 0, G.ModifierType.SUPER_MASK), 'super+space')
        self.assertEqual(self.sw.key_name(keys, G.KEY_D, 0, G.ModifierType.CONTROL_MASK | G.ModifierType.SHIFT_MASK),
                         'ctrl+shift+d')
        self.assertIsNone(self.sw.key_name(keys, G.KEY_F1, 0, G.ModifierType.CONTROL_MASK))
        self.assertEqual(self.sw.key_label('ctrl+alt+v'), 'Strg+Alt+V')

    def test_dictionary_window_adds_and_removes(self):
        dictionary.PATH.unlink(missing_ok=True)
        self.addCleanup(lambda: dictionary.PATH.unlink(missing_ok=True))
        d = self.sw.DictionaryWindow(self.s)
        d.heard.set_text('Codecs')
        d.word.set_text('Codex')
        d.add()
        d.word.set_text('Claude')
        d.add()
        self.assertEqual([(h, w) for _i, h, w in d.words.entries], [('Codecs', 'Codex'), (None, 'Claude')])
        self.assertEqual(self.s.dict_sub.get_text(), '2 Einträge')
        d.word.set_text('a -> b')
        d.add()
        self.assertIn('Nicht hinzugefügt', d.status.get_text())
        dictionary.PATH.write_text(dictionary.PATH.read_text() + '# from an editor\nNeu\n')
        d.remove(d.words.entries[0][0])  # same line still there: removed, the editor's lines stay
        self.assertEqual(dictionary.PATH.read_text().count('Codecs'), 0)
        self.assertIn('# from an editor\nNeu', dictionary.PATH.read_text())
        dictionary.PATH.write_text('Anders\n')
        d.remove(d.words.entries[0][0])  # line changed outside: nothing removed, list shows the file
        self.assertEqual(dictionary.PATH.read_text(), 'Anders\n')
        self.assertEqual([(h, w) for _i, h, w in d.words.entries], [(None, 'Anders')])
        d.close()

    def test_mic_change_during_level_test_keeps_one_recorder(self):
        quick_devices(self)
        s = self.s
        made = []

        def fake_audio(_runtime):
            made.append(Mock())
            return made[-1]

        s.mic_choices, s.mic = ['auto'], SimpleNamespace(get_selected=lambda: 0)
        with patch('settings_window.Audio', side_effect=fake_audio), \
                patch.object(s, 'show_current_microphone', return_value='node'), patch.object(s, 'save'):
            s.test_button.set_active(True)
            s.mic_changed()
            self.assertTrue(s.test_button.get_active())  # still running, the button still says stop
            self.assertEqual(len(made), 2)
            made[0].close.assert_called_once()
            s.test_button.set_active(False)
        self.assertIsNone(s.audio)
        self.assertTrue(all(a.close.called for a in made))

    def test_level_meter_glides_and_stops_at_rest(self):
        s = self.s
        s.audio, s.level = Mock(), 0.5
        s.glide()
        self.assertIsNotNone(s.animating)
        steps = [s.animate_bars(None, None) for _ in range(40)]
        self.assertAlmostEqual(s.shown_level, 0.5)
        self.assertIsNone(s.animating)  # no display frames once it has arrived
        self.assertEqual(steps[-1], voice.GLib.SOURCE_REMOVE)
        self.assertGreater(steps.index(voice.GLib.SOURCE_REMOVE), 3)  # several frames, not one jump
        s.audio = None

    def test_position_row_only_where_whisptastic_places_itself(self):
        self.assertFalse(hasattr(self.s, 'placement'))  # fallback window: the desktop places it

    def test_position_choice_is_saved_and_applied_to_the_main_window(self):
        self.s.close(show_main=False)
        self.w.layered = True
        with patch('voice.audio_inventory', return_value=backend.AudioInventory()), \
                patch('voice.load_settings', return_value={}):
            self.s = self.sw.SettingsWindow(self.w)
        with patch('voice.save_settings') as save:
            self.s.placement.set_selected(voice.PLACEMENTS.index('top'))
        save.assert_called_with(placement='top')
        self.assertEqual(self.w.placement, 'top')

    def test_info_card_for_every_installed_model_and_language(self):
        for code in i18n.LANGUAGES:
            i18n.set_language(code)
            try:
                for index, file in enumerate(self.s.models):
                    with patch('voice.save_settings'):
                        self.s.model.set_selected(index)
                    self.s.show_model_info()
                    texts = [w.get_text() for w in self.widgets(self.s.info_card) if isinstance(w, voice.Gtk.Label)]
                    entry = backend.CATALOG_BY_FILE[file]
                    self.assertIn(f"{entry['name']} · {i18n.t(entry['variant'])}", texts)
                    measured = [x for x in texts if '%' in x]
                    if entry['wer'] is None:
                        self.assertEqual(measured, [])  # never invent a number
                    else:
                        self.assertEqual(len(measured), 1)
                        self.assertIn(self.sw.number(entry['wer']), measured[0])
            finally:
                i18n.set_language('de')

    def test_number_follows_language(self):
        i18n.set_language('de')
        self.assertEqual(self.sw.number(9.6), '9,6')
        self.assertEqual(self.sw.number(1234.4, 0), '1.234')
        i18n.set_language('en')
        try:
            self.assertEqual(self.sw.number(9.6), '9.6')
        finally:
            i18n.set_language('de')

    def test_scroll_height_adapts_to_short_monitors(self):
        """Non-resizable dialogs stay inside short or scaled monitors."""
        self.assertEqual(self.sw.scroll_height(None), self.sw.SCROLL_HEIGHT)
        self.assertEqual(self.sw.scroll_height(0), self.sw.SCROLL_HEIGHT)
        self.assertEqual(self.sw.scroll_height(1080), self.sw.SCROLL_HEIGHT)
        self.assertEqual(self.sw.scroll_height(768), self.sw.SCROLL_HEIGHT)
        self.assertEqual(self.sw.scroll_height(617), 497)
        self.assertEqual(self.sw.scroll_height(540), 420)
        self.assertEqual(self.sw.scroll_height(300), self.sw.MIN_SCROLL_HEIGHT)
        self.assertEqual(
            self.sw.scroll_height(1080, self.sw.DICT_SCROLL_HEIGHT, self.sw.DICT_CHROME, self.sw.DICT_MIN_SCROLL_HEIGHT),
            self.sw.DICT_SCROLL_HEIGHT,
        )
        self.assertEqual(
            self.sw.scroll_height(460, self.sw.DICT_SCROLL_HEIGHT, self.sw.DICT_CHROME, self.sw.DICT_MIN_SCROLL_HEIGHT),
            150,
        )
        self.assertEqual(
            self.sw.scroll_height(300, self.sw.DICT_SCROLL_HEIGHT, self.sw.DICT_CHROME, self.sw.DICT_MIN_SCROLL_HEIGHT),
            self.sw.DICT_MIN_SCROLL_HEIGHT,
        )

    def test_settings_and_dictionary_clamp_scroll_height_on_short_screen(self):
        """Settings and Dictionary clamp their scroll area on short monitors."""
        example = backend.Hardware('Example CPU', 4, 8, 8, ['Example GPU'], 'Example GPU', True)
        with patch('settings_window.audio_inventory', return_value=backend.AudioInventory()), \
                patch('settings_window.detect_hardware', return_value=example), \
                patch('voice.load_settings', return_value={}), \
                patch('settings_window.monitor_height', return_value=540):
            short = self.sw.SettingsWindow(self.w)
            self.addCleanup(short.close, show_main=False)
            self.assertEqual(short.scroll.get_max_content_height(), 420)
            short.present()
            require_frames(self, short.window, 4)
            self.assertLessEqual(short.window.get_height(), 540)
        with patch('settings_window.monitor_height', return_value=460), \
                patch('dictionary.read', return_value='Alpha -> Beta\n' * 20):
            short_dict = self.sw.DictionaryWindow(self.s)
            self.addCleanup(short_dict.close)
            short_dict.present()
            require_frames(self, short_dict.window, 4)
            self.assertLessEqual(short_dict.window.get_height(), 460)
            self.assertEqual(short_dict.scroll.get_max_content_height(), 150)
        with patch('settings_window.audio_inventory', return_value=backend.AudioInventory()), \
                patch('settings_window.detect_hardware', return_value=example), \
                patch('voice.load_settings', return_value={}), \
                patch('settings_window.monitor_height', return_value=1080):
            tall = self.sw.SettingsWindow(self.w)
            self.addCleanup(tall.close, show_main=False)
            self.assertEqual(tall.scroll.get_max_content_height(), self.sw.SCROLL_HEIGHT)
        with patch('settings_window.monitor_height', return_value=1080), \
                patch('dictionary.read', return_value=''):
            tall_dict = self.sw.DictionaryWindow(self.s)
            self.addCleanup(tall_dict.close)
            self.assertEqual(tall_dict.scroll.get_max_content_height(), self.sw.DICT_SCROLL_HEIGHT)


@needs_screen
class SettingsChoiceTests(unittest.TestCase):
    """docs/usage.md, Settings: changes apply at once and are saved to settings.json."""

    widgets = SettingsWindowTests.widgets

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.settings_path, self.words_path = base / 'settings.json', base / 'dictionary.txt'
        example = backend.Hardware('Example CPU', 4, 8, 8, ['Example GPU'], 'Example GPU', True)
        for patcher in (patch('voice.SETTINGS', self.settings_path), patch('i18n.SETTINGS', self.settings_path),
                        patch('hotkey.SETTINGS', self.settings_path), patch('dictionary.PATH', self.words_path),
                        patch('settings_window.detect_hardware', return_value=example)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(i18n.set_language, 'de')
        quick_devices(self)
        import settings_window
        self.sw = settings_window
        self.w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='de'))
        self.w.runtime = base  # as after start: Settings open only then
        self.addCleanup(self.w.window.destroy)
        self.opened = []
        present = settings_window.SettingsWindow.present

        def remember(window):
            self.opened.append(window)
            present(window)

        patcher = patch.object(settings_window.SettingsWindow, 'present', remember)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: [s.close(show_main=False) for s in self.opened])

    def settings_window(self):
        self.w.open_settings()
        return self.opened[-1]

    def saved(self):
        return json.loads(self.settings_path.read_text())

    def test_space_mode_choice_changes_the_window_and_is_saved(self):
        # docs/usage.md: the Space mode is chosen in Settings and saved for next time.
        s = self.settings_window()
        for mode in ('hold', 'tap', 'pause'):
            with self.subTest(mode=mode):
                s.mode.set_selected(s.mode_keys.index(mode))
                self.assertEqual(self.w.space_mode, mode)
                self.assertEqual(self.saved()['space_mode'], mode)

    def test_spoken_symbols_switch_decides_what_slash_becomes(self):
        # docs/usage.md: spoken_symbols turns words such as "slash" into "/".
        s = self.settings_window()
        self.assertEqual(voice.dictation_words().apply('src slash main'), 'src/main')
        s.symbols.set_active(False)
        self.assertFalse(self.saved()['spoken_symbols'])
        self.assertEqual(voice.dictation_words().apply('src slash main'), 'src slash main')
        s.symbols.set_active(True)
        self.assertEqual(voice.dictation_words().apply('src slash main'), 'src/main')

    def pump_until(self, reached):
        deadline = time.monotonic() + 5
        while not reached() and time.monotonic() < deadline:
            GLib.MainContext.default().iteration(False)
        self.assertTrue(reached())

    def test_language_choice_rebuilds_settings_and_retranslates_the_main_window(self):
        # README.md: the UI speaks German and English, following the system or Settings.
        first = self.settings_window()
        german = self.w.settings_button.get_tooltip_text()
        first.language.set_selected(i18n.CHOICES.index('en'))
        self.pump_until(lambda: len(self.opened) == 2)
        second = self.opened[1]
        self.assertEqual(self.saved()['ui_language'], 'en')
        self.assertEqual(german, 'Einstellungen (S)')
        self.assertEqual(self.w.settings_button.get_tooltip_text(), 'Settings (S)')
        self.assertEqual(self.w.mic_menu_title.get_text(), 'Microphone')
        self.assertEqual(self.w.mic_menu_more.get_label(), 'Level test and settings …')
        self.assertEqual(second.window.get_title(), 'Whisptastic · Settings')
        self.assertFalse(first.window.get_visible())
        self.assertTrue(second.window.get_visible())

    def test_language_choice_during_a_take_keeps_the_main_window(self):
        # docs/usage.md: Settings open only while the mic is off, so a rebuild must not happen during a take.
        self.w.present_state = Mock()
        first = self.settings_window()
        self.w.state = voice.WindowState.RECORD
        self.w.window.set_visible(False)
        first.language.set_selected(i18n.CHOICES.index('en'))
        self.pump_until(self.w.window.get_visible)
        self.assertEqual(len(self.opened), 1)
        self.assertFalse(first.window.get_visible())

    def test_gear_menu_entry_and_s_key_open_settings(self):
        # docs/usage.md: S or the gear opens Settings.
        with patch.object(self.w.window, 'is_active', return_value=True):
            self.w.audio, self.w.shown_at, self.w.activated_at = Mock(segments=0, size=0), 0.0, 0.0
            for name, action in (('gear', lambda: self.w.settings_button.emit('clicked')),
                                 ('microphone menu', self.w.mic_settings_clicked),
                                 ('S', lambda: self.w.press(None, voice.Gdk.KEY_s, 39, 0))):
                with self.subTest(name):
                    before = len(self.opened)
                    action()
                    self.assertEqual(len(self.opened), before + 1)
                    self.assertTrue(self.opened[-1].window.get_visible())
                    self.opened[-1].close()
                    self.w.held.clear()

    def test_settings_do_not_open_while_the_mic_records(self):
        # docs/usage.md: S opens Settings only while the mic is off.
        self.w.state = voice.WindowState.RECORD
        self.w.settings_button.emit('clicked')
        self.assertEqual(self.opened, [])

    def test_the_floating_window_steps_aside_for_settings_and_returns(self):
        # voice.py open_settings: the overlay layer would cover the Settings window.
        self.w.layered = True
        self.w.window.present()
        s = self.settings_window()
        self.assertFalse(self.w.window.get_visible())
        s.close()
        self.assertTrue(self.w.window.get_visible())

    def test_m_key_steps_through_the_space_modes(self):
        # docs/usage.md: M selects the next Space mode, saved for next time.
        self.w.audio, self.w.shown_at, self.w.activated_at = Mock(segments=0, size=0), 0.0, 0.0
        seen = []
        with patch.object(self.w.window, 'is_active', return_value=True):
            for _ in range(3):
                self.w.press(None, voice.Gdk.KEY_m, 58, 0)
                self.w.held.clear()
                seen.append((self.w.space_mode, self.saved()['space_mode']))
        self.assertEqual(seen, [('tap', 'tap'), ('hold', 'hold'), ('pause', 'pause')])

    def dictionary_window(self):
        window = self.sw.DictionaryWindow(self.settings_window())
        self.addCleanup(window.close)
        return window

    def test_open_file_creates_the_dictionary_and_hands_it_to_the_editor(self):
        # README.md: the personal dictionary is a file that can be edited.
        d = self.dictionary_window()
        with patch.object(self.sw.Gtk, 'FileLauncher') as launcher:
            d.open_file()
        self.assertTrue(self.words_path.read_text().startswith('# Whisptastic dictionary.'))
        self.assertEqual(launcher.new.call_args[0][0].get_path(), str(self.words_path))
        launcher.new.return_value.launch.assert_called_once_with(d.window, None, d.opened)

    def test_without_a_text_editor_the_dictionary_path_is_shown(self):
        # settings_window.py opened(): without an editor the user needs the path to open the file by hand.
        d = self.dictionary_window()
        launcher = Mock()
        launcher.launch_finish.side_effect = GLib.Error('no application')
        d.opened(launcher, None)
        self.assertEqual(d.status.get_text(), f'Kein Texteditor gefunden. Datei: {self.words_path}')

    def test_an_unwritable_dictionary_is_reported_and_not_opened(self):
        # settings_window.py open_file: an editor on a file that cannot exist would lose what is typed.
        d = self.dictionary_window()
        blocker = self.words_path.parent / 'plain-file'
        blocker.write_text('')
        with patch('dictionary.PATH', blocker / 'dictionary.txt'), patch.object(self.sw.Gtk, 'FileLauncher') as launcher:
            d.open_file()
        self.assertEqual(d.status.get_text(), 'Datei nicht schreibbar')
        launcher.new.assert_not_called()

    def test_open_file_hands_a_dictionary_that_needs_repair_to_the_editor(self):
        # docs/setup.md, Dictionary: the file is edited in any editor, so Open file also hands over one that is not used.
        d = self.dictionary_window()
        for label, data in (('too large', b'Codex\n' * 20000), ('not UTF-8', b'M\xfcnchen\n')):
            with self.subTest(label), patch.object(self.sw.Gtk, 'FileLauncher') as launcher:
                self.words_path.write_bytes(data)
                d.open_file()
                launcher.new.return_value.launch.assert_called_once_with(d.window, None, d.opened)
                self.assertEqual(self.words_path.read_bytes(), data)
        self.words_path.unlink()
        os.mkfifo(self.words_path)  # an editor would wait on it for ever
        with patch.object(self.sw.Gtk, 'FileLauncher') as launcher:
            d.open_file()
        launcher.new.assert_not_called()

    def test_the_settings_row_keeps_saying_why_the_dictionary_is_not_used(self):
        # The row under Dictionary keeps the reason while the dictionary window is open over it.
        self.words_path.write_bytes(b'M\xfcnchen\n')
        s = self.settings_window()
        d = self.sw.DictionaryWindow(s)
        self.addCleanup(d.close)
        self.assertEqual(s.dict_sub.get_text(), 'Nicht genutzt: kein UTF-8')

    def test_a_delete_that_cannot_be_written_says_so(self):
        # A failed write is its own message: "the file had changed" would send the user looking for another program.
        self.words_path.write_text('Codex\n')
        d = self.dictionary_window()
        folder = self.words_path.parent
        folder.chmod(0o500)
        self.addCleanup(folder.chmod, 0o700)
        d.remove(d.words.entries[0][0])
        self.assertEqual(d.status.get_text(), 'Datei nicht schreibbar')
        self.assertEqual([word for _i, _heard, word in d.words.entries], ['Codex'])

    def test_two_answers_about_the_desktop_shortcut_warn_once(self):
        # Every look at the key row asks the desktop again, and a slow first answer may arrive after the second.
        s = self.settings_window()
        name = hotkey.configured(s.settings)
        for _ in range(2):
            s.show_desktop_owner(name, 'KRunner')
        self.assertEqual(s.key_sub.get_text().count('KRunner'), 1)


class RecorderStandIn(backend.Audio):
    """The real recording file and level analysis. No recorder process: the test writes what pw-record would."""

    def start(self, target):
        self.offset = self.level_end = self.seen_size = self.wav.tell()
        self.hp_state = (None, 0.0)
        self.started = self.grew_at = time.monotonic()
        self.proc = Mock(**{'poll.return_value': None})

    def close_process(self):
        self.proc = None

    def deliver(self, pcm):
        self.wav.write(pcm)


@needs_screen
class MicrophoneTestLoopTests(unittest.TestCase):
    """docs/usage.md, Settings: the mic test is a level meter in traffic light colours, green good, amber too quiet,
    red no signal or clipping, and it stops after 30 s."""

    BLOCK = 4096  # bytes pw-record writes at once, 128 ms
    TICK = 0.025

    def setUp(self):
        self.now = 1000.0
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        microphone = backend.Microphone('mic1', 'Mic 1', 'usb', 0)
        example = backend.Hardware('Example CPU', 4, 8, 8, ['Example GPU'], 'Example GPU', True)
        for patcher in (patch('voice.load_settings', return_value={}),
                        patch('voice.audio_inventory', return_value=backend.AudioInventory([microphone], 'mic1')),
                        patch('settings_window.audio_inventory',
                              return_value=backend.AudioInventory([microphone], 'mic1')),
                        patch('voice.MIC_WAIT', 5),
                        patch('settings_window.detect_hardware', return_value=example),
                        patch('settings_window.Audio', RecorderStandIn),
                        patch('settings_window.time.monotonic', side_effect=lambda: self.now)):
            patcher.start()
            self.addCleanup(patcher.stop)
        import settings_window
        self.w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='de'))
        self.w.runtime = Path(self.tmp.name)
        self.addCleanup(self.w.window.destroy)
        self.s = settings_window.SettingsWindow(self.w)
        GLib.source_remove(self.s.timer)  # the test calls tick itself, on its own clock
        GLib.source_remove(self.s.device_timer)
        self.s.timer = self.s.device_timer = 0
        self.addCleanup(lambda: self.s.close(show_main=False))
        self.s.test_button.set_active(True)

    def speak(self, gain):
        if not all(map(shutil.which, ('espeak-ng', 'ffmpeg'))):
            self.skipTest('espeak-ng and ffmpeg make the spoken audio')
        samples = array.array('h', spoken_wave()[44:])
        return array.array('h', (max(-32768, min(32767, round(v * gain))) for v in samples)).tobytes()

    def play(self, pcm):
        """Run the window over `pcm` at its real rate. Returns the (verdict, colour) pairs shown and the top level."""
        shown, top, sent, start = set(), 0.0, 0, self.now
        while sent < len(pcm) and self.s.audio is not None:
            self.now += self.TICK
            due = int((self.now - start) * backend.RATE * 2 // self.BLOCK) * self.BLOCK
            if due > sent:
                self.s.audio.deliver(pcm[sent:due])
                sent = due
            self.assertTrue(self.s.tick())
            top = max(top, self.s.level)
            if self.s.verdict.get_text():
                shown.add((self.s.verdict.get_text(), self.s.light))
        return shown, top

    def test_normal_speech_reads_good_and_moves_the_meter(self):
        shown, top = self.play(self.speak(0.5))
        self.assertIn(('Gut', 'green'), shown)
        self.assertEqual({colour for _text, colour in shown} - {'green', 'idle'}, set())
        self.assertGreater(top, 0.3)

    def test_faint_speech_reads_too_quiet(self):
        shown, _top = self.play(self.speak(0.01))
        self.assertIn(('Zu leise', 'amber'), shown)
        self.assertNotIn(('Gut', 'green'), shown)

    def test_overdriven_speech_reads_too_loud(self):
        shown, _top = self.play(self.speak(20))
        self.assertIn(('Zu laut', 'red'), shown)

    def test_a_muted_microphone_reads_no_signal(self):
        shown, top = self.play(bytes(backend.RATE * 2 * 2))  # 2 s of digital silence
        self.assertEqual(shown - {('Sprich ein paar Worte …', 'idle')}, {('Kein Signal · stumm?', 'red')})
        self.assertEqual(top, 0.0)

    def test_a_recorder_that_delivers_nothing_is_reported(self):
        """Reported with the waveform fix: a recorder stalled from the start must not leave the test waiting."""
        for _ in range(int((backend.NO_SIGNAL_SECONDS + 0.5) / self.TICK)):
            self.now += self.TICK
            self.s.tick()
        self.assertIsNone(self.s.audio)
        self.assertEqual(self.s.verdict.get_text(), voice.t('error.no_signal'))

    def test_the_test_stops_by_itself_after_thirty_seconds(self):
        self.play(bytes(int(29.9 * backend.RATE) * 2))
        self.assertTrue(self.s.test_button.get_active())
        audio = self.s.audio
        self.play(bytes(backend.RATE * 2))
        self.assertIsNone(self.s.audio)
        self.assertTrue(audio.wav.closed)  # the recording is gone
        self.assertFalse(self.s.test_button.get_active())
        self.assertEqual((self.s.test_button.get_label(), self.s.verdict.get_text(), self.s.light),
                         ('Test', '', 'idle'))

    def test_a_recorder_that_ends_stops_the_test_and_says_why(self):
        audio = self.s.audio
        audio.proc.poll.return_value = 1
        self.assertTrue(self.s.tick())
        self.assertIsNone(self.s.audio)
        self.assertFalse(self.s.test_button.get_active())
        self.assertEqual(self.s.verdict.get_text(), i18n.t('error.recorder_ended'))


@unittest.skipUnless(shutil.which('node'), 'node not installed')
class HarnessExtensionTests(unittest.TestCase):
    """harness.mjs as Pi and OMP load it: a real child process stands in for ~/.local/bin/whisptastic, and only the
    harness API is faked. README.md: the text lands in the input field and is never sent; docs/security.md."""

    ANSWER = '{"version": 1, "text": "Verschiebe das Treffen auf Freitag."}\n'
    DRIVER = """
        import { existsSync } from 'node:fs';
        const { registerVoice } = await import(process.argv[1]);
        const [command, key, conflict, draft, host, name] = process.argv.slice(2);
        const notices = [], shortcuts = {};
        let handler, description, editor = draft, windows = 0;
        const pi = { on() {}, getShortcutConflict: () => conflict === 'taken',
          registerShortcut: (k, options) => { shortcuts[k] = options.handler; },
          registerCommand: (_name, options) => { handler = options.handler; description = options.description; } };
        const ctx = { mode: 'tui', isIdle: () => true, hasPendingMessages: () => false,
          sessionManager: { getSessionId: () => 's1', getLeafId: () => 'a1' },
          ui: { getEditorText: () => editor, setEditorText: (t) => { editor = t; },
            notify: (text) => notices.push(text),
            custom: (open) => new Promise((done) => {
              windows += 1;
              const view = open(null, null, null, done);
              if (key === 'none') return;
              const running = setInterval(() => {
                if (!existsSync(process.env.HOME + '/started')) return;
                clearInterval(running);
                if (!key.startsWith('[')) return view.handleInput(key);
                for (const [at, pressed] of JSON.parse(key)) setTimeout(() => view.handleInput(pressed), at);
              }, 10);
            }) } };
        // OMP 19's matchesKey is false for a release, pi-tui's is true for it.
        const matches = (pressed, wanted) => !(host === 'omp' && pressed.includes(':3')) &&
          (pressed === wanted || (wanted === 'escape' && pressed.startsWith('\\x1b[27')));
        registerVoice(pi, host, matches, (s) => s, name);
        if (command === 'shortcut') await shortcuts['ctrl+space'](ctx);
        else if (command !== 'describe') await handler(command, ctx);
        console.log(JSON.stringify({ editor, notices, windows, description }));
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = {'HOME': str(self.home), 'PATH': '/usr/bin', 'LANG': 'en_GB.UTF-8'}

    def whisptastic(self, answer='', code=0, stubborn=False):
        """Install the stand-in: it notes how it was started, writes `answer` and ends. If `code` is None it waits, and
        like the window with nothing to lose it ends with 1 on the line `esc`."""
        launcher = self.home / '.local/bin/whisptastic'
        launcher.parent.mkdir(parents=True, exist_ok=True)
        (self.home / 'answer').write_bytes(answer if isinstance(answer, bytes) else answer.encode())
        ignore = 'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n' if stubborn else ''
        wait = 'if sys.stdin.readline() == "esc\\n":\n    sys.exit(1)\nsignal.pause()'
        end = wait if code is None else f'sys.exit({code})'
        launcher.write_text(
            '#!/usr/bin/python3\nimport json, os, signal, sys\nfrom pathlib import Path\n'
            f'home = Path({str(self.home)!r})\n{ignore}'
            "names = [v.split(b'=')[0].decode() for v in Path('/proc/self/environ').read_bytes().split(b'\\0') if v]\n"
            "(home / 'call').write_text(json.dumps({'argv': sys.argv[1:], 'env': names, 'pid': os.getpid(),\n"
            "                                      'cwd': os.getcwd()}))\n"
            "(home / 'started').touch()\n"
            "os.write(1, (home / 'answer').read_bytes())\n"
            f'{end}\n')
        launcher.chmod(0o700)

    def run_extension(self, command='', key='none', conflict='free', draft='my draft', host='pi', name='voice',
                      **extra):
        out = subprocess.run(['node', '--input-type=module', '-e', self.DRIVER,
                              str(Path(__file__).with_name('harness.mjs')), command, key, conflict, draft, host, name],
                             env={**self.env, **extra}, capture_output=True, text=True, timeout=30, check=True).stdout
        return json.loads(out)

    def child(self):
        return json.loads((self.home / 'call').read_text())

    def assert_refused(self, result, notice):
        self.assertEqual((result['editor'], result['notices']), ('my draft', [notice]))

    def test_the_answer_is_appended_to_the_draft_and_the_window_gets_only_what_it_needs(self):
        self.whisptastic(self.ANSWER)
        result = self.run_extension('de', XDG_RUNTIME_DIR='/run/user/1000', WAYLAND_DISPLAY='wayland-0',
                                    XDG_ACTIVATION_TOKEN='token', API_TOKEN='secret', LD_PRELOAD='')
        self.assertEqual(result['editor'], 'my draft\n\nVerschiebe das Treffen auf Freitag.')
        self.assertEqual(result['notices'], ['Inserted, not sent.'])
        child = self.child()
        self.assertEqual(child['argv'], ['--host', 'pi', '--language', 'de'])
        self.assertEqual(child['cwd'], '/')
        self.assertEqual(sorted(child['env']), ['HOME', 'LANG', 'PATH', 'WAYLAND_DISPLAY', 'XDG_ACTIVATION_TOKEN',
                                                'XDG_RUNTIME_DIR'])

    def test_line_ends_after_the_draft_leave_one_blank_line(self):
        """docs/usage.md: one blank line between the draft and the dictation, in Pi's /voice and OMP's /voice-local."""
        self.whisptastic(self.ANSWER)
        for host, name in (('pi', 'voice'), ('omp', 'voice-local')):
            for draft in ('my draft', 'my draft\n', 'my draft\n\n'):
                with self.subTest(host=host, draft=draft):
                    result = self.run_extension(draft=draft, host=host, name=name)
                    self.assertEqual(result['editor'], 'my draft\n\nVerschiebe das Treffen auf Freitag.')

    def test_answers_that_could_act_as_keys_or_commands_are_not_inserted(self):
        # A control or format character can rewrite the terminal; a leading !, / or # runs a command in Pi and OMP.
        for text in ('erst das\x1b[201~', 'zwei\nZeilen', 'gedreht\u202e', '!rm -rf build', '  /quit', '#merken',
                     '   ', ''):
            with self.subTest(text=text):
                self.whisptastic(json.dumps({'version': 1, 'text': text}))
                self.assert_refused(self.run_extension(), 'Dictation was empty.')

    def test_answers_of_another_shape_are_not_inserted(self):
        for answer in (b'{"version": 2, "text": "Hallo"}', b'{"version": 1, "text": 7}', b'Hallo',
                       b'{"version": 1, "text": "\xff"}', b''):
            with self.subTest(answer=answer):
                self.whisptastic(answer)
                self.assert_refused(self.run_extension(), 'Dictation was empty.')

    def test_an_answer_past_the_size_limit_is_not_inserted(self):
        import bridge
        padding = bridge.MAX_REPLY - len(self.ANSWER)
        self.whisptastic(self.ANSWER + ' ' * padding)
        self.assertEqual(self.run_extension()['notices'], ['Inserted, not sent.'])
        self.whisptastic(self.ANSWER + ' ' * (padding + 1))
        self.assert_refused(self.run_extension(), 'Dictation failed. Nothing inserted.')

    def test_exit_status_decides_the_notice(self):
        for code, notice in ((1, 'Dictation ended. Nothing inserted.'), (2, 'Dictation window failed.')):
            with self.subTest(code=code):
                self.whisptastic(self.ANSWER, code=code)
                self.assert_refused(self.run_extension(), notice)

    def test_a_missing_program_is_named(self):
        self.assert_refused(self.run_extension(), 'Dictation window not available.')

    def test_escape_and_ctrl_c_end_the_window(self):
        """Escape is the window's to decide (audit finding 7); Ctrl+C ends even a window that ignores SIGTERM."""
        for key, stubborn in (('escape', False), ('ctrl+c', False), ('ctrl+c', True)):
            with self.subTest(key=key, ignores_sigterm=stubborn):
                (self.home / 'started').unlink(missing_ok=True)
                self.whisptastic(code=None, stubborn=stubborn)
                self.assert_refused(self.run_extension(key=key), 'Dictation cancelled.')
                with self.assertRaises(ProcessLookupError):
                    os.kill(self.child()['pid'], 0)

    def escapes_heard(self, *events, host='pi'):
        """Feed Esc events, each (milliseconds, what the terminal sends; 'escape' for one without key event types),
        then end with Ctrl+C. The number of `esc` lines that reached the window."""
        self.whisptastic(code=None)
        launcher = self.home / '.local/bin/whisptastic'
        launcher.write_text(launcher.read_text().replace(
            'if sys.stdin.readline() == "esc\\n":\n    sys.exit(1)\nsignal.pause()',
            "for line in sys.stdin:\n    (home / 'heard').open('a').write(line)\nsignal.pause()"))
        (self.home / 'started').unlink(missing_ok=True)
        (self.home / 'heard').write_text('')
        keys = [*events, (events[-1][0] + 500, 'ctrl+c')]
        self.run_extension(key=json.dumps(keys), host=host)
        return (self.home / 'heard').read_text().splitlines().count('esc')

    def test_a_held_escape_is_at_most_one_press(self):
        """Asked for: holding Esc never discards a long recording, which the window does on the second `esc` line.
        KDE's defaults start the repeat after 600 ms, then every 40 ms; a slower rate repeats every 200 ms."""
        for name, times in (('let go after the first repeat', (0, 600)),
                            ('held on', (0, *range(600, 1600, 40))),
                            ('slow repeat', (0, 600, 800, 1000))):
            with self.subTest(name):
                self.assertEqual(self.escapes_heard(*((at, 'escape') for at in times)), 1)
        for name, repeat in (('marked repeat after a long delay', '\x1b[27;1:2u'),
                             ('marked repeat with its text', '\x1b[27;1:2;27u')):
            with self.subTest(name):
                self.assertEqual(self.escapes_heard((0, '\x1b[27u'), (1100, repeat), (1500, '\x1b[27;1:3u')), 1)

    def test_two_escape_presses_are_two(self):
        """docs/usage.md: press Esc twice within 2.5 s to discard a long recording, a second apart where the terminal
        reports no release, at once where it does."""
        self.assertEqual(self.escapes_heard((0, 'escape'), (1300, 'escape')), 2)
        for host in ('pi', 'omp'):
            with self.subTest(host=host):
                self.assertEqual(self.escapes_heard((0, '\x1b[27u'), (100, '\x1b[27;1:3u'), (400, '\x1b[27u'), host=host), 2)

    def test_a_taken_shortcut_says_to_use_the_command(self):
        self.whisptastic(self.ANSWER)
        result = self.run_extension('shortcut', conflict='taken')
        self.assertEqual((result['notices'], result['windows']), (['Shortcut taken. Use /voice.'], 0))
        result = self.run_extension('shortcut')
        self.assertEqual((result['notices'], result['windows']), (['Inserted, not sent.'], 1))

    def test_language_follows_the_setting_then_the_locale(self):
        # i18n.system_language() reads the same sources in the same order.
        plasma = self.home / '.config/plasma-localerc'
        plasma.parent.mkdir(parents=True)
        german, english = 'Lokales Diktat', 'Local dictation'
        # The system locale files cannot be replaced: the Plasma file is tried in both languages, so that one of the
        # two differs from the computer's own, whatever that is.
        for name, saved, lang, in_plasma, want in (
                ('environment', None, 'de_AT.UTF-8', 'en', german),
                ('German Plasma file behind a C locale', None, 'C.UTF-8', 'de:en', german),
                ('English Plasma file behind a C locale', None, 'C.UTF-8', 'en_GB:de', english),
                ('setting before everything', 'en', 'de_DE.UTF-8', 'de', english),
                ('German setting', 'de', 'en_GB.UTF-8', 'en', german)):
            with self.subTest(name):
                plasma.write_text(f'[Translations]\nLANGUAGE={in_plasma}\n')
                settings = self.home / '.config/whisptastic/settings.json'
                settings.parent.mkdir(parents=True, exist_ok=True)
                settings.write_text(json.dumps({'ui_language': saved} if saved else {}))
                self.assertTrue(self.run_extension('describe', LANG=lang)['description'].startswith(want))

    def test_the_desktop_language_beats_german_formats(self):
        # i18n.system_language() has the same rule: German formats do not make an English desktop German.
        plasma = self.home / '.config/plasma-localerc'
        plasma.parent.mkdir(parents=True)
        plasma.write_text('[Formats]\nLANG=de_DE.UTF-8\n\n[Translations]\nLANGUAGE=en_US\n')
        for env in ({'LANG': 'C.UTF-8'}, {'LANG': 'de_DE.UTF-8', 'LANGUAGE': 'en_US'}):
            with self.subTest(env=env):
                self.assertTrue(self.run_extension('describe', **env)['description'].startswith('Local dictation'))


@needs_screen
class WindowProcessTests(unittest.TestCase):
    """voice.py as its own process with a real GTK main loop, as the launcher starts it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def voice_process(self, script, **env):
        """Run `script` with `w`, a VoiceWindow, in scope. HOME and the runtime files are its own."""
        runtime = self.home / 'run'
        runtime.mkdir(mode=0o700, exist_ok=True)
        preamble = ('import sys\nfrom pathlib import Path\nfrom types import SimpleNamespace\n'
                    f'sys.path.insert(0, {str(Path(__file__).parent)!r})\nimport voice\n'
                    f'voice.SETTINGS = Path({str(self.home / "settings.json")!r})\n'
                    f'voice.runtime_dir = lambda: Path({str(runtime)!r})\n'
                    "w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='de'))\n")
        read, write = os.pipe()  # the harness keeps this open for as long as it waits
        self.addCleanup(os.close, write)
        try:
            return subprocess.run([sys.executable, '-B', '-c', preamble + script], stdin=read, capture_output=True,
                                  text=True, timeout=60, env={**os.environ, **env})
        finally:
            os.close(read)

    def test_a_finished_text_is_printed_as_one_json_line_for_the_harness(self):
        # harness.mjs reads {"version": 1, "text": ...} from stdout once the window ended with exit status 0.
        result = self.voice_process(
            'w.keep_copy = lambda: None\n'  # would wait for another program to take over the clipboard
            "voice.GLib.idle_add(lambda: (setattr(w, 'payload', 'Schreib das für Jörg auf.'), w.finish(0)) and False)\n"
            'sys.exit(w.run())\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '{"version": 1, "text": "Schreib das für Jörg auf."}\n')

    def test_a_terminated_window_prints_nothing(self):
        # voice.py terminate(): SIGTERM means the session ends, so no text may go out.
        result = self.voice_process(
            'import os, signal\n'
            "w.payload = 'Schreib das auf.'\n"
            'voice.GLib.idle_add(lambda: os.kill(os.getpid(), signal.SIGTERM))\n'
            'sys.exit(w.run())\n')
        self.assertEqual((result.returncode, result.stdout), (1, ''), result.stderr)

    def test_the_window_floats_and_measures_the_height_between_panels(self):
        # README.md: on a floating Wayland layer (gtk4-layer-shell). voice.py measure_free_height: the height between
        # the panels. The desktop may have panels of its own, so the test adds one and compares.
        loader = Path(os.path.realpath('/lib64/ld-linux-x86-64.so.2'))
        layer = loader.parent / 'libgtk4-layer-shell.so.0'
        if not layer.is_file():
            self.skipTest('gtk4-layer-shell not installed')
        result = self.voice_process(
            'import json\n'
            'if voice.LayerShell is None or not voice.LayerShell.is_supported():\n'
            "    print('unsupported'); sys.exit()\n"
            'shell, seen = voice.LayerShell, []\n'
            'panel = voice.Gtk.Window(decorated=False)\n'
            'def add_panel():\n'
            '    shell.init_for_window(panel)\n'
            '    shell.set_layer(panel, shell.Layer.TOP)\n'
            '    for side in (shell.Edge.TOP, shell.Edge.LEFT, shell.Edge.RIGHT):\n'
            '        shell.set_anchor(panel, side, True)\n'
            '    shell.set_exclusive_zone(panel, 40)\n'
            '    panel.set_child(voice.Gtk.Box(height_request=40))\n'
            '    panel.present()\n'
            'def step():\n'
            '    probes = [x for x in voice.Gtk.Window.list_toplevels() if x.has_css_class("voice-probe")]\n'
            '    if w.free_height is None or probes: return True\n'
            '    if not seen:\n'
            '        seen.append(w.free_height)\n'
            '        w.free_height = None\n'
            '        add_panel()\n'
            '        panel.connect("map", lambda *_: voice.GLib.timeout_add(100, w.measure_free_height))\n'
            '        if panel.get_mapped(): voice.GLib.timeout_add(100, w.measure_free_height)\n'
            '        return True\n'
            '    print(json.dumps([w.layered, shell.is_layer_window(w.window),\n'
            '                      int(shell.get_layer(w.window)) == int(shell.Layer.OVERLAY), seen[0] - w.free_height]))\n'
            '    w.loop.quit()\n'
            'voice.GLib.timeout_add(20, step)\n'
            'voice.GLib.timeout_add_seconds(10, w.loop.quit)\n'
            'w.loop.run()\n', LD_PRELOAD=str(layer))
        if result.stdout == 'unsupported\n':
            self.skipTest('this compositor has no layer shell')
        self.assertEqual(result.stdout, '[true, true, true, 40]\n', result.stderr)


class LauncherKeyTestTests(unittest.TestCase):
    """bin/whisptastic --key-test runs the installed keytest.py in the terminal (README.md)."""

    def test_the_launcher_starts_the_key_test_in_the_terminal(self):
        repo = Path(__file__).parent
        with tempfile.TemporaryDirectory() as home:
            installed = Path(home) / '.local/share/whisptastic'
            installed.mkdir(parents=True)
            for module in repo.glob('*.py'):
                shutil.copy(module, installed)
            result = subprocess.run(['/usr/bin/bash', str(repo / 'bin/whisptastic'), '--key-test'],
                                    env={'HOME': home, 'PATH': '/usr/bin', 'LANG': 'en_GB.UTF-8'},
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        # Without a terminal the key test says so; the window would have said nothing of the kind.
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (2, '', i18n.STRINGS['keytest.no_tty']['en'] + '\n'))


class LibraryLayoutTests(unittest.TestCase):
    """Sandboxes find the system libraries on Fedora, Debian/Ubuntu and Arch layouts."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)

    def layout(self, real):
        libdir = self.root / real.lstrip('/')
        libdir.mkdir(parents=True, exist_ok=True)
        (libdir / 'ld-linux-x86-64.so.2').write_bytes(b'')
        link = self.root / 'lib64-ld'
        link.unlink(missing_ok=True)
        link.symlink_to(libdir / 'ld-linux-x86-64.so.2')
        return link, libdir

    def test_lib_dir_follows_the_real_loader(self):
        for real in ('/usr/lib64', '/usr/lib/x86_64-linux-gnu', '/usr/lib'):
            link, libdir = self.layout(real)
            self.assertEqual(backend.system_lib_dir(str(link)), libdir, real)

    def test_missing_loader_falls_back_instead_of_guessing(self):
        self.assertEqual(backend.system_lib_dir(str(self.root / 'nothing')), Path('/usr/lib64'))

    def test_cpu_sandbox_mounts_shell_libs_that_exist_and_sets_the_search_path(self):
        libdir = self.root / 'lib'
        libdir.mkdir()
        (libdir / 'libreadline.so.8').write_bytes(b'')
        with patch.object(backend, 'LIB_DIR', libdir):
            args, _ = backend.engine_base(())
            self.assertIn(str(libdir), backend.library_path().split(':'))
        self.assertIn(str(libdir / 'libreadline.so.8'), args)
        self.assertNotIn(str(libdir / 'libncursesw.so.6'), args)
        self.assertEqual(args[args.index('LD_LIBRARY_PATH') + 1], '/lib64')

    def test_tools_are_found_with_or_without_merged_usr(self):
        self.assertTrue(backend.tool('bash').is_file())
        self.assertEqual(backend.tool('does-not-exist'), Path('/usr/bin/does-not-exist'))


class LevelDisplayTests(unittest.TestCase):
    """The recorder writes 128 ms blocks (measured); the display must still move evenly and honestly."""

    def bursts(self, values, seconds=3.0):
        """Feed 25 ms frames in 128 ms bursts like pw-record and sample the pacer at 25 ms ticks."""
        pacer, now, out, sent, per_burst = voice.FramePacer(), 100.0, [], 0, 5
        next_burst = now
        while now < 100.0 + seconds:
            if now >= next_burst and sent < len(values):
                pacer.add(values[sent:sent + per_burst], now)
                sent += per_burst
                next_burst += 0.128
            out.append(pacer.take(now))
            now += 0.025
        return out

    def test_pacer_releases_frames_evenly(self):
        frames = [(-20.0, -26.0)] * 400
        ticks = self.bursts(frames, seconds=4.0)
        steady = [len(t) for t in ticks[20:]]  # after the start-up buffer
        self.assertLessEqual(max(steady), 2)
        self.assertGreater(sum(steady) / len(steady), 0.9)  # ~1 frame per 25 ms tick, no long gaps
        self.assertLessEqual(max((len(list(g)) for k, g in itertools.groupby(steady) if k == 0), default=0), 2)

    def test_pacer_buffers_only_what_the_bursts_need(self):
        """Unbuffered pw-record delivers about every 43 ms (1-2 frames per poll): playback starts after 3
        frames (75 ms) instead of the 150 ms that 128 ms blocks need."""
        pacer = voice.FramePacer()
        pacer.add([(-20.0, -26.0)] * 2, 1.0)
        self.assertEqual(pacer.take(1.0), [])
        pacer.add([(-20.0, -26.0)], 1.043)
        pacer.take(1.043)
        self.assertTrue(pacer.primed)
        slow = voice.FramePacer()
        slow.add([(-20.0, -26.0)] * 5, 1.0)
        self.assertEqual(slow.prebuffer(), voice.FramePacer.PREBUFFER)

    def test_recorder_writes_unbuffered_when_the_library_exists(self):
        with patch.object(backend, 'STDBUF_LIB', Path('/nonexistent/libstdbuf.so')):
            cmd = backend.recorder_command(Path('/tmp'), 'alsa_input.test')
        self.assertEqual(cmd[cmd.index('voice-capture') + 2], '')
        self.assertNotIn('/nonexistent/libstdbuf.so', cmd)
        lib = Path(__file__)  # any existing file stands in for the library
        with patch.object(backend, 'STDBUF_LIB', lib):
            cmd = backend.recorder_command(Path('/tmp'), 'alsa_input.test')
        self.assertEqual(cmd[cmd.index('voice-capture') + 2], str(lib))
        self.assertIn('--ro-bind', cmd[cmd.index(str(lib)) - 1:cmd.index(str(lib))])

    def test_pacer_does_not_freeze_when_audio_stops_mid_buffer(self):
        pacer = voice.FramePacer()
        pacer.add([(-20.0, -26.0)] * 5, 1.0)  # 5 frames ask for a 6-frame buffer, then nothing more arrives
        self.assertEqual(pacer.take(1.0), [])
        self.assertEqual(pacer.take(1.2), [])  # still waiting for the buffer
        self.assertEqual(pacer.take(1.4), [(-100.0, -100.0)])  # falls silent instead of waiting forever
        self.assertFalse(pacer.queue)

    def test_pacer_falls_silent_when_audio_stops(self):
        pacer = voice.FramePacer()
        pacer.add([(-20.0, -26.0)] * 6, 1.0)
        pacer.take(1.0)
        drained = sum(len(pacer.take(1.0 + i * 0.025)) for i in range(1, 12))
        self.assertEqual(drained, 6)
        self.assertEqual(pacer.take(2.0), [(-100.0, -100.0)])

    def test_pacer_is_not_silent_before_the_first_audio(self):
        """Reported: the wave only shows at the start. Silence made up while the recorder starts became the
        room noise."""
        pacer = voice.FramePacer()
        self.assertEqual([pacer.take(100.0 + i * 0.05) for i in range(20)], [[]] * 20)

    def test_wave_stays_through_speech_without_a_pause(self):
        """Reported: the voice is only shown at the start of a recording."""
        for name, lead in (('quiet first', [-62.0] * 20), ('speaking at once', [])):
            with self.subTest(name):
                meter = voice.LevelMeter()
                for db in lead:
                    meter.push(db)
                levels = [meter.push((-26.0, -18.0, -22.0)[i // 4 % 3]) for i in range(1200)]  # 30 s
                self.assertGreater(min(levels[4:]), 0.3)  # one steady syllable alone could be any noise

    def shown(self, pcm):
        """Bar heights for 16 kHz `pcm` as the recorder writes it, measured by Audio.frames()."""
        with tempfile.TemporaryDirectory() as folder:
            audio = RecorderStandIn(Path(folder))
            self.addCleanup(audio.close)
            audio.start('mic1')
            audio.deliver(pcm.tobytes())
            audio.wav.flush()
            meter = voice.LevelMeter()
            return [meter.push(voice_db) for _peak, voice_db in audio.frames(max_seconds=60)]

    def noise(self, dbfs, seconds):
        rnd, amplitude = random.Random(1), 32768 * 10 ** (dbfs / 20)
        return array.array('h', (round(rnd.gauss(0, amplitude)) for _ in range(int(seconds * backend.RATE))))

    def hum(self, hz, peak_dbfs, seconds):
        amplitude = 32768 * 10 ** (peak_dbfs / 20)
        return array.array('h', (round(amplitude * math.sin(2 * math.pi * hz * i / backend.RATE))
                                 for i in range(int(seconds * backend.RATE))))

    def test_wave_hides_hum_and_room_noise(self):
        """Reported: the wave must follow the voice. Mains hum or a loud room alone is not a voice."""
        for name, pcm in (('50 Hz', self.hum(50, -24, 6)), ('60 Hz', self.hum(60, -20, 6)),
                          ('loud room', self.noise(-32, 6)), ('quiet room', self.noise(-60, 6))):
            with self.subTest(name):
                self.assertLess(max(self.shown(pcm)), 0.1)

    def test_wave_hides_the_room_after_a_muted_or_faint_start(self):
        """Reported: the wave must follow the voice. Room noise after unmuting is not one."""
        for name, lead in (('muted', self.noise(-84, 2)), ('digital silence', array.array('h', bytes(3200))),
                           ('faint blocks', self.noise(-80, 0.125)), ('faint frame', self.noise(-67, 0.025))):
            with self.subTest(name):
                self.assertLess(max(self.shown(lead + self.noise(-50, 6))[10:]), 0.1)  # past the first 250 ms

    def test_wave_shows_a_quiet_voice_from_the_first_frame(self):
        """Reported: the voice is not shown while recording."""
        if not all(map(shutil.which, ('espeak-ng', 'ffmpeg'))):
            self.skipTest('espeak-ng and ffmpeg make the spoken audio')
        speech = array.array('h', spoken_wave()[44:])
        first = next(i for i, v in enumerate(speech) if abs(v) > 300)
        pcm = array.array('h', (round(v * 0.08) for v in speech[first:])) * 8  # about -42 dBFS, over 15 s
        levels = self.shown(pcm)
        seconds = [max(levels[i:i + 40]) for i in range(0, len(levels) - 39, 40)]
        self.assertGreater(min(seconds), 0.5)

    def test_pacer_catches_up_after_a_stall(self):
        pacer = voice.FramePacer()
        pacer.add([(-20.0, float(i)) for i in range(40)], 1.0)  # 1 s arrives at once
        pacer.take(1.0)
        released = pacer.take(1.025)
        self.assertEqual(len(released), 1)
        self.assertEqual(released[0][1], 40 - voice.FramePacer.MAX_QUEUE)  # oldest dropped, newest kept
        self.assertLessEqual(len(pacer.queue), voice.FramePacer.MAX_QUEUE)

    def test_continuous_speech_does_not_become_noise(self):
        import settings_window
        meter = settings_window.VoiceMeter()
        for _ in range(20):
            meter.push(-62.0)
        levels = [meter.push(-20.0) for _ in range(160)]  # 4 s without a pause
        self.assertGreater(levels[-1], 0.6)

    def test_meter_is_absolute_gated_and_smooth(self):
        import settings_window
        def settle(voice_db, noise_db=-62.0):
            meter = settings_window.VoiceMeter()
            for _ in range(40):
                meter.push(noise_db)
            values = [meter.push(voice_db) for _ in range(30)]
            return meter, values
        quiet, loud = settle(-40.0)[1][-1], settle(-15.0)[1][-1]
        self.assertGreater(loud, quiet + 0.3)  # louder voice = clearly higher bar, no auto gain
        self.assertAlmostEqual(settle(-62.0)[1][-1], 0.0)  # room noise alone: empty bar
        meter, _values = settle(-15.0)
        falling = [meter.push(-62.0) for _ in range(12)]
        drops = [a - b for a, b in zip([loud] + falling, falling)]
        self.assertLess(max(drops), 0.25)  # falls in steps instead of jumping to zero ...
        self.assertLess(falling[7], loud * 0.2)  # ... yet is nearly empty after 200 ms, not sluggish
        self.assertGreater(meter.peak, meter.level)  # peak marker holds above the falling bar


def _children(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from _children(child)
        child = child.get_next_sibling()


@needs_screen
class StyleTests(unittest.TestCase):
    def test_gtk_without_css_variables_still_gets_the_light_background(self):
        """Ubuntu 24.04 ships GTK 4.14, which drops every rule that uses var(): no window background."""
        css = Path(voice.__file__).with_name('voice.css').read_text()
        light = css[css.index('@media (prefers-color-scheme: light)'):]
        hexa = re.search(r'--bg: #([0-9a-f]{6});', light)[1]
        with patch('voice.STYLE', []), patch('voice.theme', return_value='light'), \
                patch.object(voice.Gtk, 'get_major_version', return_value=4), \
                patch.object(voice.Gtk, 'get_minor_version', return_value=14), \
                patch.object(voice.Gtk.StyleContext, 'add_provider_for_display'):
            voice.install_style(voice.Gdk.Display.get_default())
            loaded = voice.STYLE[0].to_string()
        self.assertNotIn('var(', loaded)
        self.assertNotIn('@media', loaded)
        self.assertIn('rgb(%d,%d,%d)' % tuple(bytes.fromhex(hexa)), loaded)

    def accent_pixels(self, widget, wanted=-1):
        """Pixels in the accent colour on and just around the widget, waiting up to five seconds for more than
        `wanted`: a popover draws on its own surface, some frames after the window has drawn the new state."""
        from gi.repository import Graphene
        root = widget.get_native()
        accent = [round(255 * part) for part in voice.PALETTE[voice.theme()]['accent'][:3]]
        deadline, count = time.monotonic() + 5, -1
        while count <= wanted and time.monotonic() < deadline:
            frames_seen(widget, 2)
            inside, box = widget.compute_bounds(root)
            snapshot = voice.Gtk.Snapshot()
            voice.Gtk.WidgetPaintable.new(root).snapshot(snapshot, root.get_width(), root.get_height())
            node = snapshot.to_node()
            if not inside or node is None:  # not drawn yet
                continue
            area = Graphene.Rect().init(box.get_x() - 6, box.get_y() - 6, box.get_width() + 12, box.get_height() + 12)
            downloader = voice.Gdk.TextureDownloader.new(root.get_renderer().render_texture(node, area))
            downloader.set_format(voice.Gdk.MemoryFormat.R8G8B8A8)
            data = downloader.download_bytes()[0].get_data()
            count = sum(all(abs(data[i + c] - accent[c]) <= 6 for c in range(3)) and data[i + 3] == 255
                        for i in range(0, len(data), 4))
        return count

    def styled_window(self, child):
        display = voice.Gdk.Display.get_default()
        patcher = patch('voice.STYLE', [])
        patcher.start()
        self.addCleanup(patcher.stop)
        voice.install_style(display)
        self.addCleanup(voice.Gtk.StyleContext.remove_provider_for_display, display, voice.STYLE[0])
        window = voice.Gtk.Window(child=child, css_classes=['voice-window'])
        self.addCleanup(window.destroy)
        window.present()
        require_frames(self, window, 4, 'The styled window')
        return window

    def test_the_focus_ring_stays_while_the_pointer_rests_on_the_control(self):
        """WCAG 2.4.7: keyboard focus stays visible."""
        button = voice.Gtk.Button(label='Edit …', margin_top=20, margin_bottom=20, margin_start=20, margin_end=20)
        other = voice.Gtk.Button(label='Close')
        box = voice.Gtk.Box()
        box.append(other)
        box.append(button)
        window = self.styled_window(box)
        button.set_state_flags(voice.Gtk.StateFlags.PRELIGHT, False)
        other.grab_focus()
        self.assertEqual(self.accent_pixels(button), 0)  # the pointer alone draws no ring
        button.grab_focus()
        window.set_focus_visible(True)
        self.assertGreater(self.accent_pixels(button, button.get_width()), button.get_width())

    def test_the_selected_drop_down_row_shows_the_focus_ring(self):
        """WCAG 2.4.7: a drop-down opened with the keyboard shows which row has the focus."""
        require_keyboard(self)
        drop = voice.Gtk.DropDown.new_from_strings(['Pause', 'Finish', 'Hold'])
        window = self.styled_window(voice.Gtk.Box(halign=voice.Gtk.Align.START, valign=voice.Gtk.Align.START))
        window.get_child().append(drop)
        window.set_default_size(300, 300)
        frames_seen(window, 2)
        popover = next(child for child in _children(drop) if isinstance(child, voice.Gtk.Popover))
        popover.popup()
        frames_seen(window, 4)
        row = next(child for child in _children(popover) if child.get_css_name() == 'row')
        popover.set_focus_child(None)
        row.grab_focus()
        window.set_focus_visible(True)
        self.assertGreater(self.accent_pixels(row, row.get_width()), row.get_width())

    def test_resolved_css_parses_without_errors(self):
        raw = Path(voice.__file__).with_name('voice.css').read_text()
        for mode in ('light', 'dark'):
            resolved = voice.resolve_css(raw, mode)
            self.assertNotIn('@media', resolved)
            self.assertNotIn('var(', resolved)
            errors = []
            provider = voice.Gtk.CssProvider()
            provider.connect('parsing-error', lambda _p, _sec, err: errors.append(str(err)))
            provider.load_from_string(resolved)
            self.assertEqual(errors, [], f'CSS parse errors in {mode} mode: {errors}')

    def test_gtk_4_16_to_4_19_matches_window_and_drawn_theme(self):
        """On GTK below 4.20 (including 4.16-4.19), loaded CSS and voice.theme() use the same light or dark theme."""
        settings = voice.Gtk.Settings.get_default()
        before_dark = settings.props.gtk_application_prefer_dark_theme
        has_scheme = hasattr(settings.props, 'gtk_interface_color_scheme')
        before_scheme = settings.props.gtk_interface_color_scheme if has_scheme else None
        display = voice.Gdk.Display.get_default()
        css_raw = Path(voice.__file__).with_name('voice.css').read_text()
        bg_rgb = {
            'dark': 'rgb(%d,%d,%d)' % tuple(bytes.fromhex(re.search(r'--bg:\s*#([0-9a-f]{6});', css_raw)[1])),
            'light': 'rgb(%d,%d,%d)' % tuple(bytes.fromhex(
                re.search(r'--bg:\s*#([0-9a-f]{6});', css_raw[css_raw.index('@media (prefers-color-scheme: light)'):])[1])),
        }
        try:
            for minor in (14, 16, 18, 19):
                for prefer_dark, expected in ((False, 'light'), (True, 'dark')):
                    settings.props.gtk_application_prefer_dark_theme = prefer_dark
                    if has_scheme:
                        # Set portal scheme opposite so a GTK 4.20+ host proves < 4.20 ignores the portal property.
                        settings.props.gtk_interface_color_scheme = (
                            voice.Gtk.InterfaceColorScheme.LIGHT if prefer_dark else voice.Gtk.InterfaceColorScheme.DARK)
                    add_provider = voice.Gtk.StyleContext.add_provider_for_display
                    with patch('voice.STYLE', []), \
                            patch.object(voice.Gtk, 'get_major_version', return_value=4), \
                            patch.object(voice.Gtk, 'get_minor_version', return_value=minor), \
                            patch.object(voice.Gtk.StyleContext, 'add_provider_for_display'):
                        voice.install_style(display)
                        provider = voice.STYLE[0]
                        self.assertEqual(voice.theme(), expected, f'GTK 4.{minor} prefer_dark={prefer_dark}')
                        loaded = provider.to_string()
                        self.assertNotIn('@media', loaded)
                        self.assertNotIn('var(', loaded)
                        self.assertIn(bg_rgb[expected], loaded)
                        self.assertNotIn(bg_rgb['dark' if expected == 'light' else 'light'], loaded)
                        # Even with prefers-color-scheme forced DARK (as if @media light never matches),
                        # a real window styled by this provider renders the exact ink matching PALETTE[theme()].
                        if hasattr(provider.props, 'prefers_color_scheme'):
                            provider.props.prefers_color_scheme = voice.Gtk.InterfaceColorScheme.DARK
                        win = voice.Gtk.Window(css_classes=['voice-window'])
                        add_provider(display, provider, voice.Gtk.STYLE_PROVIDER_PRIORITY_USER)
                        try:
                            color = win.get_color()
                            ink = voice.PALETTE[voice.theme()]['ink']
                            self.assertAlmostEqual(color.red, ink[0], delta=0.02)
                            self.assertAlmostEqual(color.green, ink[1], delta=0.02)
                            self.assertAlmostEqual(color.blue, ink[2], delta=0.02)
                        finally:
                            voice.Gtk.StyleContext.remove_provider_for_display(display, provider)
                            win.destroy()
        finally:
            settings.props.gtk_application_prefer_dark_theme = before_dark
            if has_scheme:
                settings.props.gtk_interface_color_scheme = before_scheme

    def test_gtk_4_16_to_4_19_live_theme_toggle_updates_css_and_drawn_widgets(self):
        """Toggling gtk-application-prefer-dark-theme on GTK 4.18 updates CSS, VoiceWindow and SettingsWindow."""
        import settings_window
        settings = voice.Gtk.Settings.get_default()
        before_dark = settings.props.gtk_application_prefer_dark_theme
        display = voice.Gdk.Display.get_default()
        css_raw = Path(voice.__file__).with_name('voice.css').read_text()
        light_bg = 'rgb(%d,%d,%d)' % tuple(bytes.fromhex(
            re.search(r'--bg:\s*#([0-9a-f]{6});', css_raw[css_raw.index('@media (prefers-color-scheme: light)'):])[1]))
        dark_bg = 'rgb(%d,%d,%d)' % tuple(bytes.fromhex(re.search(r'--bg:\s*#([0-9a-f]{6});', css_raw)[1]))
        example = backend.Hardware('Example CPU', 4, 8, 8, ['Example GPU'], 'Example GPU', True)
        try:
            settings.props.gtk_application_prefer_dark_theme = False
            with patch('voice.STYLE', []), \
                    patch.object(voice.Gtk, 'get_major_version', return_value=4), \
                    patch.object(voice.Gtk, 'get_minor_version', return_value=18), \
                    patch.object(voice.Gtk.StyleContext, 'add_provider_for_display'), \
                    patch('voice.load_settings', return_value={}):
                voice.install_style(display)
                provider = voice.STYLE[0]
                self.assertIn(light_bg, provider.to_string())
                w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='de'))
                with patch.object(voice, 'audio_inventory', return_value=backend.AudioInventory()), \
                        patch.object(settings_window, 'detect_hardware', return_value=example):
                    sw = settings_window.SettingsWindow(w)
                try:
                    with patch.object(w.wave, 'queue_draw') as wave_draw, \
                            patch.object(w.pill_wave, 'queue_draw') as pill_draw, \
                            patch.object(w.dots[0], 'queue_draw') as dot_draw, \
                            patch.object(sw.bars, 'queue_draw') as bars_draw:
                        settings.props.gtk_application_prefer_dark_theme = True
                        self.assertEqual(voice.theme(), 'dark')
                        self.assertIn(dark_bg, provider.to_string())
                        self.assertNotIn(light_bg, provider.to_string())
                        wave_draw.assert_called()
                        pill_draw.assert_called()
                        dot_draw.assert_called()
                        bars_draw.assert_called()
                finally:
                    sw.close(show_main=False)
                    w.window.destroy()
        finally:
            settings.props.gtk_application_prefer_dark_theme = before_dark


@needs_screen
class MicrophoneMenuTests(unittest.TestCase):
    """Clicking the microphone chip opens a device menu instead of the settings window."""

    def setUp(self):
        with patch('voice.load_settings', return_value={}):
            self.w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='de'))
        self.inventory = backend.AudioInventory(
            [backend.Microphone('usb-mic', 'USB Mic', 'usb', 1000), backend.Microphone('int-mic', 'Intern', 'internal', 500)],
            'usb-mic', [])

    def tearDown(self):
        self.w.window.destroy()

    def rows(self):
        return [self.w.mic_list.get_row_at_index(i) for i in range(len(self.w.mic_choices))]

    def test_menu_lists_auto_and_devices_with_check_on_saved(self):
        with patch('voice.audio_inventory', return_value=self.inventory), \
                patch('voice.load_settings', return_value={'microphone': 'int-mic'}):
            self.w.fill_mic_menu()
        self.assertEqual(self.w.mic_choices, ['auto', 'usb-mic', 'int-mic'])
        marks = [row.get_child().get_first_child().get_opacity() for row in self.rows()]
        self.assertEqual(marks, [0.0, 0.0, 1.0])
        self.assertIsInstance(self.w.mic_chip, voice.Gtk.MenuButton)  # a menu, not the settings window

    def test_picking_saves_the_device(self):
        self.w.state = 'pause'
        with patch('voice.audio_inventory', return_value=self.inventory), \
                patch('voice.load_settings', return_value={}):
            self.w.fill_mic_menu()
        with patch('voice.save_settings') as save, patch.object(self.w, 'microphone') as refresh:
            self.w.mic_picked(self.w.mic_list, self.rows()[2])
        save.assert_called_once_with(microphone='int-mic', microphone_title=self.inventory.find('int-mic').title)
        refresh.assert_called_once()

    def test_keys_belong_to_the_open_menu(self):
        self.w.mic_popover = Mock()
        self.w.mic_popover.get_visible.return_value = True
        with patch.object(self.w, 'finish') as finish, patch.object(self.w, 'start_recording') as start:
            self.assertTrue(self.w.press(None, voice.Gdk.KEY_Escape, 9, 0))
            self.assertFalse(self.w.press(None, voice.Gdk.KEY_space, 65, 0))
            self.assertFalse(self.w.press(None, voice.Gdk.KEY_Return, 36, 0))
        finish.assert_not_called()  # Esc closes only the menu, never the app with its recording
        start.assert_not_called()
        self.w.mic_popover.popdown.assert_called_once()

    def test_disconnected_saved_device_stays_listed(self):
        with patch('voice.audio_inventory', return_value=self.inventory), \
                patch('voice.load_settings', return_value={'microphone': 'gone', 'microphone_title': 'Headset'}):
            self.w.fill_mic_menu()
        self.assertEqual(self.w.mic_choices[-1], 'gone')

    def test_no_switch_while_recording(self):
        with patch('voice.audio_inventory', return_value=self.inventory), \
                patch('voice.load_settings', return_value={}):
            self.w.fill_mic_menu()
        self.w.state = 'record'
        with patch('voice.save_settings') as save:
            self.w.mic_picked(self.w.mic_list, self.rows()[1])
        save.assert_not_called()
        self.assertEqual(self.w.detail.get_text(), i18n.t('detail.mic_locked'))  # said, not silently ignored


@needs_screen
class MicrophoneNameTests(unittest.TestCase):
    """Bug: with a PipeWire that did not answer, the window appeared only after more than 3 s. Asked for: show it first,
    and still name and record the right microphone."""

    def window(self, inventory, gesture=None):
        record_in_window(self)
        for p in (patch('voice.load_settings', return_value={}), patch('voice.LayerShell', None),
                  patch('voice.dictation_words', return_value=()), patch('voice.add_unix_signal'),
                  patch('voice.lock_runtime', return_value=None), patch('voice.Audio'), patch('voice.sound.Player')):
            p.start()
            self.addCleanup(p.stop)
        self.answer, self.queries = slow_devices(self, inventory, 'voice')
        self.w = voice.VoiceWindow(SimpleNamespace(host='Codex', language='de', relay=True, start_right_ctrl=gesture))
        self.addCleanup(self.w.window.destroy)
        self.w.asked_at = time.monotonic()  # this test process began long ago
        self.w.in_fd, self.relay = os.pipe()
        self.addCleanup(os.close, self.w.in_fd)
        self.addCleanup(os.close, self.relay)
        self.audio = voice.Audio.return_value
        self.audio.configure_mock(segments=0, size=0, size_since_start=0, started=time.monotonic())
        self.audio.frames.return_value = None

    def run_until(self, done, then=lambda: None):
        """The window's own run(), closed once done() holds."""
        def look():
            if not done():
                return True
            then()
            self.w.finish(0)
            return False

        def painted(clock):
            clock.disconnect(handler)
            self.painted = True

        self.painted = False
        self.w.window.realize()
        handler = self.w.window.get_frame_clock().connect('after-paint', painted)
        timers = GLib.timeout_add(10, look), GLib.timeout_add_seconds(4, self.w.loop.quit)
        self.w.run()
        GLib.source_remove(timers[1])
        self.assertEqual(self.w.exit_code, 0, 'never happened')

    @staticmethod
    def inventory(name):
        return backend.AudioInventory([backend.Microphone(name, name, 'usb', 1)], name)

    def test_the_window_shows_before_the_answer_and_then_names_the_microphone(self):
        self.window(self.inventory('usb-mic'))
        names = []

        def shown():
            if self.painted and not names:
                names.append(self.w.mic_label.get_text())
                self.answer.set()
            return self.w.mic_label.get_text() != ''
        self.run_until(shown)
        self.assertEqual(names, [''])
        self.assertIn('usb-mic', self.w.mic_label.get_text())

    def test_an_answer_that_comes_too_late_changes_nothing(self):
        def newer_name():
            with patch('voice.audio_inventory', return_value=self.inventory('new-mic')), patch('voice.MIC_WAIT', 5):
                self.w.ask_microphone()

        for late in (newer_name, lambda: self.w.fail(backend.VoiceError('x')), lambda: self.w.finish(0)):
            self.window(self.inventory('old-mic'))
            self.w.ask_microphone()
            late()
            seen = self.w.mic_label.get_text(), self.w.detail.get_text()
            self.answer.set()
            self.queries[0].join(5)
            while GLib.MainContext.default().pending():
                GLib.MainContext.default().iteration(False)
            self.assertEqual((self.w.mic_label.get_text(), self.w.detail.get_text()), seen)

    def test_closing_does_not_wait_for_the_answer(self):
        self.window(self.inventory('usb-mic'))
        self.run_until(lambda: self.painted)
        self.assertTrue(self.queries[0].is_alive())

    def test_a_start_shows_the_window_and_then_records_from_the_answer(self):
        self.window(self.inventory('usb-mic'), 'tap')
        self.audio.start.reset_mock()

        def shown():
            if self.painted and not self.answer.is_set():
                self.audio.start.assert_not_called()
                self.answer.set()
            return self.audio.start.called
        self.run_until(shown, lambda: self.assertTrue(self.w.right_ctrl.tapped_recording))
        self.audio.start.assert_called_once_with('usb-mic')
        self.assertEqual(len(self.queries), 1)

    def test_a_start_ends_with_the_first_query_that_gave_up(self):
        """Asked for: the microphone never comes on when nobody expects it any more. A second query took 3 s more."""
        self.window(backend.AudioInventory(), 'tap')
        self.audio.start.reset_mock()
        self.audio.keep.return_value = False
        self.run_until(lambda: (self.painted and self.answer.set()) or self.w.state == voice.WindowState.ERROR)
        self.assertEqual(len(self.queries), 1)
        self.audio.start.assert_not_called()

    def test_nothing_records_once_the_start_was_called_off_during_the_query(self):
        """Bug: a key let go while PipeWire was slow started the recorder after it."""
        def relay(state):
            return lambda: os.write(self.relay, json.dumps({'state': state}).encode() + b'\n')

        def key(value, press=True):
            def send():
                (self.w.press if press else self.w.release)(None, value, value, 0)
            return send

        def lost_focus():
            with patch.object(self.w.window, 'is_active', return_value=False):
                self.w.focus_changed()

        def settings():
            with patch('settings_window.SettingsWindow'):
                self.w.open_settings()

        def menu():
            with patch.object(self.w, 'fill_mic_menu'):
                self.w._on_mic_menu_show()

        def failed():
            self.w.fail(backend.VoiceError('x'))
            self.w.request_reset()
        gdk = voice.Gdk
        for name, gesture, stop in (
                ('let go', 'hold', relay('rctrl_release')), ('let go in the window', 'hold', key(gdk.KEY_Control_R, False)),
                ('another key', 'hold', relay('rctrl_pause')), ('another key in the window', 'hold', key(gdk.KEY_c)),
                ('Esc', 'tap', relay('rctrl_pause')), ('Esc in the window', 'tap', key(gdk.KEY_Escape)),
                ('Backspace', 'tap', key(gdk.KEY_BackSpace)), ('tapped again', 'tap', relay('rctrl_tap')),
                ('tapped again in the window', 'tap', key(gdk.KEY_Control_R)), ('Space', 'tap', key(gdk.KEY_space)),
                ('Enter', 'tap', key(gdk.KEY_Return)), ('any key', 'tap', key(gdk.KEY_x)),
                ('button', 'tap', lambda: self.w.click_record()), ('focus lost', 'tap', lost_focus),
                ('hidden', 'tap', lambda: self.w.window.set_visible(False)),
                ('settings opened and closed', 'tap', settings),
                ('menu opened and closed', 'tap', menu), ('failed and started again', 'tap', failed),
                ('agent ended', 'tap', relay('agent_gone')), ('relay ended', 'tap', None)):
            with self.subTest(name):
                self.window(self.inventory('usb-mic'), gesture)
                self.audio.start.reset_mock()
                if stop is None:
                    self.w.tick = lambda: True  # it ended after the last tick looked

                    def stop():
                        null = os.open('/dev/null', os.O_RDONLY)
                        os.dup2(null, self.w.in_fd)
                        os.close(null)
                asked = []

                def answered():
                    if self.painted and not asked:
                        asked.append(len(self.queries))
                        self.w.shown_at = self.w.activated_at = self.w.recording_since = 0.0  # no double click any more
                        stop()
                        GLib.timeout_add(100, self.answer.set)  # the window reads the relay every 50 ms
                    return asked and not self.queries[0].is_alive() and (
                        self.w.state != voice.WindowState.PAUSE or self.w.mic_label.get_text() != '')
                with patch.object(self.w.window, 'is_active', return_value=True):
                    if name in ('agent ended', 'relay ended', 'Esc in the window'):
                        self.close_after(answered)
                    else:
                        self.run_until(answered)
                self.assertEqual((asked, len(self.queries)), ([1], 1))  # nothing asked again, to start anew
                self.audio.start.assert_not_called()

    def test_a_double_click_during_the_query_leaves_one_recording(self):
        """Asked for: double clicks never break a dictation, also while PipeWire is slow. The window goes on meanwhile."""
        def window_tap():
            self.w.press(None, voice.Gdk.KEY_Control_R, 105, 0)
            self.w.release(None, voice.Gdk.KEY_Control_R, 105, voice.Gdk.ModifierType.CONTROL_MASK)

        def terminal_tap():
            os.write(self.relay, b'{"state": "rctrl_tap"}\n')
            self.w.read_relay()
        for name, tap in (('terminal', terminal_tap), ('window', window_tap), ('button', lambda: self.w.click_record())):
            with self.subTest(name):
                self.window(self.inventory('usb-mic'), 'tap')
                self.audio.start.reset_mock()
                self.audio.stop.reset_mock()
                tapped = []

                def recorded():
                    if self.painted and not tapped:
                        self.w.shown_at = self.w.activated_at = 0.0  # the grace period is over
                        self.w.recording_since = time.monotonic()
                        tap()
                        tapped.append(len(self.queries))
                        self.assertFalse(self.w.right_ctrl.active)  # no second start is on its way
                        self.answer.set()
                    if self.audio.start.called and len(tapped) == 1:
                        tap()  # and once more, right after the start
                        tapped.append(len(self.queries))
                    return len(tapped) == 2
                with patch.object(self.w.window, 'is_active', return_value=True):
                    self.run_until(recorded)
                self.assertEqual(tapped, [1, 1])  # asked in the background only
                self.audio.start.assert_called_once_with('usb-mic')
                self.audio.stop.assert_not_called()

    def answered_after(self, seconds, busy=0):
        """The devices answer this long after the question; the window, busy for a while, handles all that waits then."""
        time.sleep(seconds)
        self.answer.set()
        self.queries[-1].join(5)
        time.sleep(busy)
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)

    def test_a_window_that_comes_late_gives_a_waiting_start_up_in_time(self):
        """Bug: the limit ran from the question for the devices, so a window that came late turned the microphone on more
        than 3 s after the key. A PipeWire that answers a late window promptly still records, as before.
        Bug: a start given up despite an answer with a microphone ended in "No microphone found"."""
        for late, answer, busy, records in ((2.6, 1.2, 0, False), (2.6, 0.2, 0, True), (10, 0.2, 0, True),
                                            (10, 0.2, 1.2, True), (0, 1.2, 0, True)):
            with self.subTest(late=late, answer=answer, busy=busy):
                self.window(self.inventory('usb-mic'), 'tap')
                self.audio.reset_mock()
                self.audio.keep.return_value = False
                self.w.audio, self.w.state = self.audio, voice.WindowState.PAUSE
                self.w.asked_at -= late
                with patch.object(self.w.window, 'get_visible', return_value=True):
                    self.w.show_now()
                    self.assertTrue(self.w.right_ctrl.start_waits(None))
                    self.answered_after(answer, busy)
                self.assertEqual(self.audio.start.called, records)
                self.assertEqual(self.w.state, voice.WindowState.RECORD if records else voice.WindowState.PAUSE)
                self.assertIn('usb-mic', self.w.mic_label.get_text())

    def test_a_new_window_counts_from_the_start_of_its_process(self):
        begin = time.monotonic()
        started = float(subprocess.check_output(
            [sys.executable, '-B', '-c', 'import time; time.sleep(1); import voice; print(voice.process_started())'],
            cwd=Path(voice.__file__).parent))
        self.assertGreater(started, begin - 0.1)  # the system counts in steps of 0.01 s
        self.assertLess(started, begin + 0.9)
        with patch('voice.open', side_effect=OSError, create=True):
            self.assertAlmostEqual(voice.process_started(), time.monotonic(), delta=0.5)

    def test_asking_to_close_calls_a_waiting_start_off(self):
        """Bug: after the X button, or Esc in the terminal of an agent without relay, the microphone still came on and the
        "discard?" question vanished. Without a microphone the error took the place of the keys that answer it."""
        def click():
            self.w.close_button.emit('clicked')

        def terminal_esc():
            os.write(self.relay, b'esc\n')
            self.assertTrue(self.w.parent_alive())
        for close, inventory in ((click, self.inventory('usb-mic')), (terminal_esc, self.inventory('usb-mic')),
                                 (click, backend.AudioInventory())):
            with self.subTest(close.__name__, microphones=len(inventory.microphones)):
                self.window(inventory)
                self.w.args.relay = False
                self.audio.reset_mock()
                self.w.audio, self.w.state = self.audio, voice.WindowState.PAUSE
                with patch.object(self.w.window, 'get_visible', return_value=True), \
                        patch.object(self.w, 'total_seconds', return_value=60.0):
                    self.w.start_recording(None, voice.Gdk.KEY_space)
                    self.w.show_waiting()
                    close()
                    question = self.w.kicker.get_text(), self.w.detail.get_text()
                    self.answered_after(0)
                self.audio.start.assert_not_called()
                self.assertIsNotNone(self.w.asked)
                self.assertEqual((self.w.kicker.get_text(), self.w.detail.get_text()), question)

    def test_a_start_in_the_open_window_waits_without_a_freeze(self):
        """Bug: with a PipeWire that did not answer, a key in the window froze it for up to 3 s. What was pressed meanwhile
        came after the start: a second press counted as a double click and left the microphone on."""
        gdk = voice.Gdk
        rctrl, space, enter = (gdk.KEY_Control_R, 105), (gdk.KEY_space, 65), (gdk.KEY_Return, 36)

        def down(key):
            return lambda: self.w.press(None, *key, 0)

        def up(key):
            return lambda: self.w.release(None, *key, 0)

        def tap(key):
            return lambda: (down(key)(), up(key)())

        def click():
            self.w.click_record()

        def held():
            self.w.press(None, *rctrl, 0)
            self.w._right_ctrl_hold_timeout(self.w.right_ctrl.token)
        self.window(self.inventory('usb-mic'))
        self.answer.set()
        self.run_until(lambda: self.painted)
        self.w.in_fd = None
        with patch.object(self.w.window, 'is_active', return_value=True), \
                patch.object(self.w.window, 'get_visible', return_value=True), patch.object(self.w, 'parent_alive'):
            for name, mode, start, stop in (
                    ('Right Ctrl held', 'pause', held, up(rctrl)), ('Space held', 'hold', down(space), up(space)),
                    ('Right Ctrl', 'pause', tap(rctrl), tap(rctrl)), ('Space', 'pause', tap(space), tap(space)),
                    ('Enter', 'pause', tap(enter), tap(enter)), ('button', 'pause', click, click),
                    ('Space, still down', 'pause', down(space), tap(enter)), ('Space, Esc', 'pause', tap(space), None)):
                for called_off in (True, False):
                    with self.subTest(name, called_off=called_off):
                        self.w.space_mode = mode
                        self.w.held.clear()
                        self.w.audio = self.audio
                        self.audio.start.reset_mock()
                        self.w.state = voice.WindowState.PAUSE
                        self.w.present_state(i18n.t('state.paused'), '')
                        self.w.shown_at = self.w.activated_at = 0.0
                        self.answer.clear()
                        self.queries.clear()
                        begin = time.monotonic()
                        start()
                        self.assertLess(time.monotonic() - begin, 2)  # the query takes 5 s
                        self.w.show_waiting()
                        self.assertEqual(self.w.kicker.get_text(), i18n.t('state.waiting_microphone').upper())
                        self.w.recording_since = 0.0
                        if called_off and stop is None:
                            with patch.object(self.w, 'total_seconds', return_value=60.0):
                                tap((gdk.KEY_Escape, 9))()  # asks first
                                self.assertEqual(self.w.asked[0], i18n.t('state.paused').upper())
                                self.w.withdraw_question()
                                self.w.close_guard.disarm()
                        elif called_off:
                            stop()
                        self.answer.set()
                        self.queries[0].join(5)
                        while GLib.MainContext.default().pending():
                            GLib.MainContext.default().iteration(False)
                        self.assertEqual(len(self.queries), 1)
                        if called_off:
                            self.audio.start.assert_not_called()
                            self.w.show_waiting()
                            self.assertEqual(self.w.kicker.get_text(), i18n.t('state.paused').upper())
                        else:
                            self.audio.start.assert_called_once_with('usb-mic')
                            self.assertEqual(self.w.right_ctrl.tapped_recording, name == 'Right Ctrl')
                            self.assertEqual(self.w.record_key is not None, 'held' in name)
                            self.w.pause()
                        self.w.pending_action = None
                        self.w.right_ctrl.reset_all()

    def test_the_state_line_says_that_a_start_waits(self):
        """Asked for: "Ready" was wrong while keys do nothing. Only a start that really waits says so."""
        waiting, ready = (i18n.t(key).upper() for key in ('state.waiting_microphone', 'state.ready'))
        for gesture, ends in (('tap', 'recording'), ('hold', 'let go'), (None, 'named')):
            with self.subTest(gesture):
                self.window(self.inventory('usb-mic'), gesture)
                self.audio.start.reset_mock()
                seen = []

                def shown():
                    if not self.painted or self.w.shown_at is None or time.monotonic() - self.w.shown_at < 0.3:
                        return False
                    if not seen:
                        seen.append(self.w.kicker.get_text())
                        if ends == 'let go':
                            self.w.end_terminal_hold(transcribe=True)
                        else:
                            self.answer.set()
                        self.at = time.monotonic()
                    if time.monotonic() - self.at < 0.2:
                        return False
                    if ends == 'recording' and len(seen) == 1:
                        seen.append(self.w.kicker.get_text())
                        self.w.pause()  # the end of the waiting must not write over this state either
                        self.at = time.monotonic()
                        return False
                    return True
                with patch.object(self.w.window, 'is_active', return_value=True), \
                        patch('voice.TERMINAL_HOLD_CHECK_MS', 9000):  # no key is really down here
                    self.run_until(shown, lambda: seen.append(self.w.kicker.get_text()))
                after = [i18n.t(key).upper() for key in ('state.recording', 'state.paused')] if gesture == 'tap' else [ready]
                self.assertEqual(seen, [waiting if gesture else ready, *after])

    def test_an_answer_at_once_never_shows_the_waiting(self):
        self.window(self.inventory('usb-mic'), 'tap')
        self.answer.set()
        self.audio.start.reset_mock()
        texts, real = [], self.w.kicker.set_text
        with patch('voice.MIC_WAIT', 5), \
                patch.object(self.w.kicker, 'set_text', side_effect=lambda text: texts.append(text) or real(text)):
            self.run_until(lambda: self.audio.start.called)
        self.assertNotIn(i18n.t('state.waiting_microphone').upper(), texts)

    def test_the_keyboard_that_comes_during_the_query_checks_a_waiting_hold(self):
        """The window gets the keyboard only while the start waits; the release before that reached nobody."""
        require_keyboard(self)
        self.window(self.inventory('usb-mic'), 'hold')
        self.audio.start.reset_mock()
        came = []

        def called_off():
            if self.painted and not came:
                self.assertTrue(self.w.terminal_hold())
                came.append(True)
                self.w.focus_changed()  # no key is down on the private screen
            return came and self.w.right_ctrl.starting is None
        with patch.object(self.w.window, 'is_active', return_value=True):
            self.run_until(called_off)
        self.assertFalse(self.answer.is_set())
        self.audio.start.assert_not_called()

    @patch('voice.WSL', False)  # WSL2 keeps asking for a while: Wsl2SupportTests
    def test_a_hold_let_go_unseen_during_the_query_records_nothing(self):
        """The window took the keyboard from the terminal, and the release reached nobody."""
        require_keyboard(self)
        self.window(self.inventory('usb-mic'), 'hold')
        self.audio.start.reset_mock()
        checked = []

        def answered():
            if self.painted and not checked:
                checked.append(True)
                self.w.check_terminal_hold()  # no key is down on the private screen
                self.answer.set()
            return self.w.state != voice.WindowState.PAUSE or self.w.mic_label.get_text() != ''
        with patch.object(self.w.window, 'is_active', return_value=True):
            self.run_until(answered)
        self.audio.start.assert_not_called()

    def close_after(self, step):
        """run() until the window closes by itself."""
        self.painted = False
        self.w.window.realize()
        self.w.window.get_frame_clock().connect('after-paint', lambda *_: setattr(self, 'painted', True))
        timers = GLib.timeout_add(10, lambda: bool(step()) or True), GLib.timeout_add_seconds(4, self.w.finish, 7)
        self.assertEqual(self.w.run(), 1)
        for timer in timers:
            GLib.source_remove(timer)

    def test_no_query_outlives_the_program(self):
        """Bug: each window closed while PipeWire hung left a pw-dump behind."""
        program = """if True:
            import subprocess, sys, threading, backend
            real, line = subprocess.check_output, int(sys.argv[1])
            backend.subprocess.check_output = lambda args, **options: real(
                [*args[:-1], '/usr/bin/bash', '-c', f'echo asked >&{line}; exec sleep 60'], pass_fds=[line], **options)
            threading.Thread(target=backend.audio_inventory, daemon=True).start()
            sys.stdin.read()"""
        query, line = os.pipe()  # its other end stays open for as long as the query lives
        self.addCleanup(os.close, query)
        with subprocess.Popen([sys.executable, '-B', '-c', program, str(line)], cwd=Path(backend.__file__).parent,
                              stdin=subprocess.PIPE, pass_fds=[line]) as window:
            os.close(line)
            self.assertEqual(os.read(query, 16), b'asked\n')
        self.assertTrue(select.select([query], [], [], 2)[0], 'the query still runs')
        self.assertEqual(os.read(query, 16), b'')


@needs_screen
class SlowDeviceTests(unittest.TestCase):
    """Bug: with a PipeWire that did not answer, opening the microphone menu, picking a microphone, opening and closing
    the settings froze the window for about 3 s each, a new language for about 6 s. Now the last answer is shown."""

    def setUp(self):
        self.settings = {}
        example = backend.Hardware('Example CPU', 4, 8, 8, ['Example GPU'], 'Example GPU', True)
        for patcher in (patch('voice.load_settings', side_effect=lambda: dict(self.settings)),
                        patch('voice.save_settings', side_effect=lambda **new: self.settings.update(new)),
                        patch('settings_window.detect_hardware', return_value=example), patch('settings_window.Audio'),
                        patch('voice.LayerShell', None), patch('voice.dictation_words', return_value=())):
            patcher.start()
            self.addCleanup(patcher.stop)
        import settings_window
        self.addCleanup(i18n.set_language, 'de')
        self.w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='de'))
        self.addCleanup(self.w.window.destroy)
        self.w.runtime = Path('/run/test')
        self.w.audio = Mock(segments=0, size=0)
        # the pointer of the virtual screen rests where the menu opens
        patcher = patch.object(self.w.mic_pointer, 'contains_pointer', return_value=False)
        self.pointer_inside = patcher.start()
        self.addCleanup(patcher.stop)
        self.usb, self.both = self.devices('usb'), self.devices('usb', 'new')
        self.w.devices.inventory = self.usb
        self.opened = []
        real = self.sw = settings_window.SettingsWindow
        patcher = patch('settings_window.SettingsWindow',
                        side_effect=lambda w: self.opened.append(real(w)) or self.opened[-1])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: [s.close(show_main=False) for s in self.opened if s.device_timer])
        self.recorder = settings_window.Audio.return_value

    @staticmethod
    def devices(*names):
        return backend.AudioInventory([backend.Microphone(name, name, 'usb', 1) for name in names], names[0])

    def asked(self, inventory):
        """Devices that PipeWire names only after self.answer()."""
        event, queries = slow_devices(self, inventory, 'voice')

        def answer():
            event.set()
            for query in queries:
                query.join(5)
            self.events()
        self.answer = answer
        return queries

    @staticmethod
    def events():
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)

    def open_menu(self):
        self.w.window.present()
        require_frames(self, self.w.window, 2)
        self.w.mic_chip.popup()
        self.assertTrue(self.w.menu_open())

    def wait_for_focus(self, widget):
        """Until the menu has finished its own focus on the saved microphone. A menu opened again puts its first focus
        on the first row at once, while the window's step for the saved row waits for the row's height and runs with
        the next frame. Without that frame the step runs later and takes the keyboard back from where a test moved
        it."""
        def reached():
            self.events()
            return self.w.window.get_focus() is widget and widget.get_height()
        wait_until(self, reached, 'the focus on the saved microphone')
        require_frames(self, self.w.window, 1)

    def titles(self):
        return [self.w.mic_list.get_row_at_index(i).get_child().get_last_child().get_text()
                for i in range(len(self.w.mic_choices))]

    def test_nothing_waits_for_the_answer(self):
        self.asked(self.usb)
        slow_devices(self, self.usb)

        def language():
            self.opened[-1].language.set_selected(i18n.CHOICES.index('en'))
            self.events()  # the settings close and open again
        self.w.window.present()
        require_frames(self, self.w.window, 2)
        for name, action in (('menu', self.w.mic_chip.popup),
                             ('pick', lambda: self.w.mic_picked(None, self.w.mic_list.get_row_at_index(1))),
                             ('settings', self.w.open_settings), ('language', language),
                             ('close', lambda: self.opened[-1].close())):
            with self.subTest(name):
                begin = time.monotonic()
                action()
                self.assertLess(time.monotonic() - begin, 2.5)  # each query takes 5 s
        self.assertEqual(self.settings['microphone'], 'usb')
        self.assertIn('usb', self.w.mic_label.get_text())
        self.assertEqual(len(self.opened), 2)
        self.assertEqual([s.mic_choices for s in self.opened], [['auto', 'usb']] * 2)

    def test_no_answer_never_replaces_the_last_one(self):
        """Only an answer that names no microphone empties the lists: then the last one was really taken away."""
        for inventory, choices in ((backend.AudioInventory(answered=False), ['auto', 'usb']),
                                   (backend.AudioInventory(), ['auto'])):
            with self.subTest(answered=inventory.answered):
                self.w.devices.inventory = self.usb
                self.w.detail.set_text('')
                self.asked(inventory)
                self.open_menu()
                self.assertEqual(self.w.mic_choices, ['auto', 'usb'])
                self.answer()
                self.assertEqual(self.w.mic_choices, choices)
                self.assertEqual(self.w.detail.get_text(), '' if len(choices) == 2 else i18n.t('error.no_microphone'))
                self.w.mic_popover.popdown()
                self.w.devices.inventory = self.usb
                settings = self.sw(self.w)
                settings.show_devices(self.w.devices.number(), inventory)
                self.assertEqual(settings.mic_choices, choices)
                settings.close(show_main=False)

    def test_a_query_that_gives_up_is_not_an_answer(self):
        failures = (backend.subprocess.TimeoutExpired('pw-dump', 3), OSError(), b'not JSON')
        for failure in failures:
            with patch('backend.subprocess.check_output', side_effect=[failure]):
                self.assertFalse(backend.audio_inventory().answered)
        with patch('backend.subprocess.check_output', return_value=b'[]'):
            self.assertTrue(backend.audio_inventory().answered)

    def test_before_the_first_answer_nothing_says_that_there_is_no_microphone(self):
        """Asked for: not knowing the devices yet is no reason to call the chosen one unplugged."""
        self.settings.update(microphone='usb', microphone_title='Headset')
        self.w.devices.inventory = backend.AudioInventory(answered=False)
        self.asked(self.usb)
        self.open_menu()
        self.assertEqual(self.titles(), ['Automatisch', 'Headset'])
        self.w.mic_popover.popdown()
        self.w.open_settings()
        self.assertEqual(self.opened[0].mic_now.get_text(), '')
        self.assertEqual(self.opened[0].mic_model.get_string(1), 'Headset')
        self.assertEqual(self.w.detail.get_text(), '')

    def level_test(self, inventory, known):
        """A pressed level test whose devices come with self.answer()."""
        self.w.devices.inventory = known
        self.recorder.start.reset_mock()
        self.asked(self.usb)
        self.w.open_settings()
        s = self.opened[-1]
        event, queries = slow_devices(self, inventory)
        s.test_button.set_active(True)
        self.recorder.start.assert_not_called()
        self.assertTrue(s.test_button.get_active())
        self.assertEqual(s.verdict.get_text(), i18n.t('state.waiting_microphone'))

        def answer():
            event.set()
            queries[0].join(5)
            self.events()
        self.answer = answer
        return s

    def test_the_level_test_asks_afresh(self):
        """Bug: without an answer the level test took a remembered microphone, which came on with PipeWire."""
        none = i18n.t('error.no_microphone')
        for known in (backend.AudioInventory(answered=False), self.usb):
            for inventory, starts, says in ((self.devices('new'), [call('new')], i18n.t('test.speak')),
                                            (backend.AudioInventory(answered=False), [], none)):
                with self.subTest(known=known.answered, answered=inventory.answered):
                    s = self.level_test(inventory, known)
                    self.answer()
                    self.assertEqual(self.recorder.start.mock_calls, starts)
                    self.assertEqual((s.test_button.get_active(), s.verdict.get_text()), (bool(starts), says))
                    s.close()

    def test_the_level_test_never_turns_the_microphone_on_late(self):
        """Bug: it came on 40 s after the press. After 3 s, or once called off, nothing starts any more."""
        for end in ('limit', 'limit, window busy', 'off', 'settings closed', 'window closed', 'new choice'):
            with self.subTest(end):
                s = self.level_test(self.both, self.usb)
                if end.startswith('limit'):
                    s.test_started -= voice.START_LIMIT
                    GLib.source_remove(s.timer)
                    s.timer = 0
                    if end == 'limit':
                        s.tick()
                        self.assertFalse(s.test_button.get_active())  # without waiting for the answer
                elif end == 'off':
                    s.test_button.set_active(False)
                    self.assertEqual((s.verdict.get_text(), s.test_button.get_label()), ('', i18n.t('test.start')))
                elif end == 'settings closed':
                    s.close()
                elif end == 'window closed':
                    self.w.state = voice.WindowState.CLOSED
                else:
                    self.settings['microphone'] = 'usb'
                    s.mic.set_selected(1)  # asks again; the first answer must not start a second recorder
                self.answer()
                self.assertEqual(self.recorder.start.mock_calls, [call('usb')] if end == 'new choice' else [])
                if end.startswith('limit'):
                    self.assertFalse(s.test_button.get_active())
                    self.assertEqual(s.verdict.get_text(), i18n.t('error.no_microphone'))
                self.w.state = voice.WindowState.PAUSE
                if s.device_timer:
                    s.close()

    def test_a_menu_opened_while_recording_shows_a_new_microphone(self):
        """Bug: an answer was thrown away while recording, and the menu kept the old list at every opening."""
        for state, choices in ((voice.WindowState.RECORD, ['auto', 'usb', 'new']),
                               (voice.WindowState.ERROR, ['auto', 'usb', 'new']),
                               (voice.WindowState.CLOSED, ['auto', 'usb'])):
            with self.subTest(state):
                self.w.state, self.w.devices.inventory = state, self.usb
                with patch('voice.audio_inventory', return_value=self.both), patch('voice.MIC_WAIT', 5):
                    self.w.fill_mic_menu()
                self.assertEqual(self.w.mic_choices, choices)

    def test_only_an_answer_says_that_no_microphone_was_found(self):
        """Bug: closing the settings or picking before the first answer said so, and it stayed on screen."""
        for inventory, says in ((backend.AudioInventory(answered=False), ''),
                                (backend.AudioInventory(), i18n.t('error.no_microphone'))):
            with self.subTest(answered=inventory.answered):
                self.w.devices.inventory = backend.AudioInventory(answered=False)
                self.w.detail.set_text('')
                with patch('voice.audio_inventory', return_value=inventory), patch('voice.MIC_WAIT', 5):
                    self.w.fill_mic_menu()
                    self.w.mic_picked(None, self.w.mic_list.get_row_at_index(0))
                    self.w.open_settings()
                    self.opened[-1].close()
                self.assertEqual(self.w.detail.get_text(), says)

    def test_the_missing_microphone_message_goes_once_one_is_back(self):
        """Bug: it stayed on screen while the menu listed the microphones again."""
        none, gone = i18n.t('error.no_microphone'), i18n.t('detail.agent_gone', agent='Pi')

        def menu(inventory):
            with patch('voice.audio_inventory', return_value=inventory), patch('voice.MIC_WAIT', 5):
                self.w.fill_mic_menu()

        for name, agent, before, after in (('idle', None, '', ''), ('agent ended', 'Pi', gone, gone)):
            for question in (False, True):
                with self.subTest(name, question=question):
                    self.w.ended_agent = agent
                    self.w.present_state(i18n.t('state.ready'), '')
                    self.assertEqual(self.w.detail.get_text(), before)
                    menu(backend.AudioInventory())
                    menu(backend.AudioInventory(answered=False))
                    self.assertEqual(self.w.detail.get_text(), none)  # no answer is no microphone either
                    if question:
                        self.w.warn(i18n.t('warn.reset', length='0:31'), 'reset')
                        way = self.w.detail.get_text()
                        menu(self.usb)
                        self.assertEqual(self.w.detail.get_text(), way)
                        self.w.withdraw_question()
                    else:
                        menu(self.usb)
                    self.assertEqual(self.w.detail.get_text(), after)
        self.w.ended_agent = None
        with patch('voice.audio_inventory', return_value=backend.AudioInventory()), patch('voice.MIC_WAIT', 5):
            self.w.fill_mic_menu()
            self.w.open_settings()
        self.assertEqual(self.w.detail.get_text(), none)
        self.opened[-1].show_devices(self.w.devices.number(), self.usb)  # plugged in while the settings are open
        self.assertEqual(self.w.detail.get_text(), '')
        self.opened[-1].close()
        self.w.detail.set_text(i18n.t('status.recording_kept'))
        menu(self.usb)
        self.assertEqual(self.w.detail.get_text(), i18n.t('status.recording_kept'))

    def test_an_older_answer_never_overwrites_a_newer_one(self):
        """Asked for (shared device status): a late answer to an earlier question changes nothing."""
        self.asked(self.usb)
        self.w.open_settings()
        s = self.opened[0]
        older = self.w.devices.number()  # the settings asked, their answer is still on its way
        with patch('voice.audio_inventory', return_value=self.both), patch('voice.MIC_WAIT', 5):
            self.w.ask_microphone()
        s.show_devices(older, backend.AudioInventory())
        self.assertEqual([mic.name for mic in self.w.devices.inventory.microphones], ['usb', 'new'])
        self.assertEqual(s.mic_choices, ['auto', 'usb', 'new'])
        self.assertEqual(self.w.detail.get_text(), '')

    def test_the_settings_and_the_window_follow_an_answer_either_of_them_asked_for(self):
        """Asked for (shared device status): menu, window and settings read the same last answer."""
        self.asked(self.usb)
        self.w.open_settings()
        s = self.opened[0]
        with patch('voice.audio_inventory', return_value=self.both), patch('voice.MIC_WAIT', 5):
            self.w.ask_microphone()
        self.assertEqual(s.mic_choices, ['auto', 'usb', 'new'])
        s.show_devices(self.w.devices.number(), self.devices('new'))
        self.assertEqual(self.w.mic_label.get_text(), self.devices('new').microphones[0].title)
        self.recorder.start.assert_not_called()  # asked for: device data alone never records

    def test_a_returning_microphone_takes_only_its_own_hint(self):
        """Asked for (shared device status): a returning microphone removes the missing-microphone hint and nothing
        else, also behind a "discard?" question."""
        for reason, stays in ((backend.NoMicrophone(i18n.t('error.no_microphone')), False),
                              (backend.VoiceError(i18n.t('error.no_signal')), True)):
            with self.subTest(reason=type(reason).__name__):
                self.w.state = voice.WindowState.RECORD
                self.w.audio = Mock(segments=1, size=31 * voice.RATE * 2, keep=Mock(return_value=True))
                with patch.object(self.w, 'play_error'):
                    self.w.recover(reason)  # the recording is kept, the reason stands under it
                self.w.request_reset()
                question = self.w.detail.get_text()
                self.w.devices.confirm(self.w.devices.number(), self.usb)
                self.assertEqual(self.w.detail.get_text(), question)
                self.w.withdraw_question()
                self.assertEqual(self.w.detail.get_text(), str(reason) if stays else '')

    def test_an_answer_too_late_for_a_start_still_names_the_microphones(self):
        """Asked for: the menu shows the last answer of PipeWire, also one that comes too late to record from. The start
        is given up without an error, because there is a microphone."""
        self.asked(self.both)
        with patch.object(self.w, 'parent_alive', return_value=True), \
                patch.object(self.w.window, 'get_visible', return_value=True), \
                patch.object(self.w, 'recover') as failed:
            self.w.start_recording(None)
            self.w.start_until = 0
            self.answer()
        failed.assert_not_called()
        self.w.audio.start.assert_not_called()
        self.assertEqual([mic.name for mic in self.w.devices.inventory.microphones], ['usb', 'new'])

    def test_a_late_microphone_joins_the_open_menu_but_moves_no_row_under_the_pointer(self):
        """Asked for: a click never picks another microphone than the one that was there."""
        require_seat(self)
        for pointer in (False, True):
            with self.subTest(pointer=pointer):
                self.pointer_inside.return_value = pointer
                self.w.devices.inventory = self.usb
                self.asked(self.both)
                self.open_menu()
                self.wait_for_focus(self.w.mic_list.get_row_at_index(0))
                self.w.mic_list.get_row_at_index(1).grab_focus()
                before = self.w.mic_list.get_row_at_index(1)
                self.answer()
                if pointer:
                    self.assertEqual(self.w.mic_choices, ['auto', 'usb'])
                    self.assertIs(self.w.mic_list.get_row_at_index(1), before)
                    self.pointer_inside.return_value = False
                    self.w.mic_pointer.notify('contains-pointer')
                self.assertEqual(self.w.mic_choices, ['auto', 'usb', 'new'])
                self.assertIs(self.w.window.get_focus(), self.w.mic_list.get_row_at_index(1))  # Enter picks the same
                self.w.mic_popover.popdown()

    def test_a_late_answer_leaves_the_keyboard_where_it_was(self):
        """Asked for: the menu opens at the saved microphone and stays usable while PipeWire is slow. A late answer takes
        the keyboard neither back to the saved microphone nor off the button below the list."""
        require_seat(self)
        self.settings['microphone'] = 'usb'
        for place in ('saved', 'other', 'button'):
            with self.subTest(place):
                self.w.devices.inventory = self.usb
                self.asked(self.both)
                self.open_menu()
                self.wait_for_focus(self.w.mic_list.get_row_at_index(1))
                if place == 'other':
                    self.w.mic_list.get_row_at_index(0).grab_focus()
                elif place == 'button':
                    self.w.mic_menu_more.grab_focus()
                self.answer()
                self.assertEqual(self.w.mic_choices, ['auto', 'usb', 'new'])
                require_frames(self, self.w.window, 5)
                expected = {'saved': self.w.mic_list.get_row_at_index(1), 'button': self.w.mic_menu_more,
                            'other': self.w.mic_list.get_row_at_index(0)}
                self.assertIs(self.w.window.get_focus(), expected[place])
                self.w.mic_popover.popdown()

    def test_a_recording_never_relies_on_the_last_answer(self):
        """Asked for: the start asks PipeWire again, and records nothing without its answer."""
        for inventory, starts in ((self.devices('new'), [call('new')]), (backend.AudioInventory(answered=False), [])):
            with self.subTest(answered=inventory.answered):
                self.w.state = voice.WindowState.PAUSE
                self.w.devices.inventory = self.usb
                self.w.audio = Mock(segments=0, size=0)
                self.asked(inventory)
                self.w.window.present()
                with patch.object(self.w, 'parent_alive', return_value=True), patch.object(self.w, 'recover') as failed:
                    self.w.start_recording(None)
                    self.answer()
                self.assertEqual(self.w.audio.start.mock_calls, starts)
                self.assertEqual(failed.called, not starts)

    def test_a_closed_window_ignores_the_answer(self):
        self.asked(self.both)
        self.open_menu()
        self.w.finish(0)
        self.answer()
        self.assertIs(self.w.devices.inventory, self.usb)
        self.assertEqual(self.w.mic_choices, ['auto', 'usb'])

    def test_closing_the_settings_names_what_they_heard_last(self):
        self.asked(self.usb)
        self.w.open_settings()
        self.opened[0].show_devices(self.w.devices.number(), self.devices('new'))
        self.opened[0].close()
        self.assertIn('new', self.w.mic_label.get_text())
        self.opened[0].show_devices(self.w.devices.number(), self.usb)  # an answer that comes after the closing
        self.assertEqual(self.w.devices.inventory.microphones[0].name, 'new')


class LanguageTests(unittest.TestCase):
    def tearDown(self):
        i18n.set_language('de')

    def test_every_text_exists_in_both_languages(self):
        for key, texts in i18n.STRINGS.items():
            self.assertEqual(set(texts), set(i18n.LANGUAGES), key)
            self.assertTrue(all(texts.values()), key)

    def test_switch_changes_texts_and_errors(self):
        i18n.set_language('en')
        self.assertEqual(i18n.t('mode.pause'), 'Space pauses')
        with self.assertRaises(backend.VoiceError) as caught:
            backend.clean_text(b'   ')
        self.assertEqual(str(caught.exception), 'No speech recognised.')
        self.assertEqual(backend.clean_text(b'/help'), 'Dictation: /help')
        i18n.set_language('de')
        self.assertEqual(backend.clean_text(b'/help'), 'Diktat: /help')

    def test_system_language_ignores_the_c_locale_of_harnesses(self):
        with patch.dict(os.environ, {'LANG': 'C.UTF-8', 'LC_ALL': '', 'LC_MESSAGES': '', 'LANGUAGE': ''}), \
                patch.object(i18n, 'read_small', return_value=b'[Formats]\nLANG=de_DE.UTF-8\n'):
            self.assertEqual(i18n.system_language(), 'de')
        with patch.dict(os.environ, {'LANG': 'en_GB.UTF-8'}):
            self.assertEqual(i18n.system_language(), 'en')

    def test_the_desktop_language_beats_german_formats(self):
        """A desktop set to English with German formats (LANG) must stay English."""
        plasma = b'[Formats]\nLANG=de_DE.UTF-8\n\n[Translations]\nLANGUAGE=en_US\n'
        with patch.dict(os.environ, {'LANG': 'de_DE.UTF-8', 'LC_ALL': '', 'LC_MESSAGES': '', 'LANGUAGE': 'en_US'}), \
                patch.object(i18n, 'read_small', return_value=None):
            self.assertEqual(i18n.system_language(), 'en')
        with patch.dict(os.environ, {'LANG': 'C.UTF-8', 'LC_ALL': '', 'LC_MESSAGES': '', 'LANGUAGE': ''}), \
                patch.object(i18n, 'read_small',
                             side_effect=lambda path, _limit: plasma if path.name == 'plasma-localerc' else None):
            self.assertEqual(i18n.system_language(), 'en')

    def test_system_language_reads_the_debian_locale_file(self):
        def read_small(path, limit):
            return b'LANG="de_DE.UTF-8"\n' if str(path) == '/etc/default/locale' else None
        with patch.dict(os.environ, {'LANG': 'C.UTF-8', 'LC_ALL': '', 'LC_MESSAGES': '', 'LANGUAGE': ''}), \
                patch.object(i18n, 'read_small', side_effect=read_small):
            self.assertEqual(i18n.system_language(), 'de')

    def test_choice_from_settings_is_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.json'
            with patch.object(i18n, 'SETTINGS', path):
                for saved, expected in (('de', 'de'), ('en', 'en'), ('auto', 'auto'), ('xx', 'auto'), (3, 'auto')):
                    path.write_text(json.dumps({'ui_language': saved}))
                    self.assertEqual(i18n.configured(), expected, saved)

    def test_unusual_settings_files_give_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.json'
            for content in ('[' * 200000 + ']' * 200000, '[1]', 'x' * (i18n.MAX_SETTINGS + 1), '\udcff'):
                path.write_text(content, errors='surrogateescape')
                self.assertEqual(i18n.read_settings(path), {})
            path.unlink()
            os.mkfifo(path)
            self.assertEqual(i18n.read_settings(path), {})  # a pipe does not block
            path.unlink()
            path.symlink_to('/dev/zero')
            self.assertEqual(i18n.read_settings(path), {})

    def test_a_pipe_as_locale_file_does_not_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(Path(tmp) / '.config')
            os.mkfifo(Path(tmp) / '.config/plasma-localerc')
            with patch.object(i18n.Path, 'home', return_value=Path(tmp)), \
                    patch.dict(os.environ, {'LC_ALL': '', 'LC_MESSAGES': '', 'LANG': 'de_DE.UTF-8', 'LANGUAGE': ''}):
                self.assertEqual(i18n.system_language(), 'de')  # returns at all: the pipe was skipped
                self.assertIsNone(i18n.read_small(Path(tmp) / '.config/plasma-localerc', 100))

    @unittest.skipUnless(shutil.which('node'), 'node not installed')
    def test_harness_does_not_block_on_a_pipe_or_read_huge_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            pipe, huge, good = Path(tmp) / 'pipe.json', Path(tmp) / 'huge.json', Path(tmp) / 'good.json'
            os.mkfifo(pipe)
            huge.write_text('{"dictation_key": "ctrl+space", "x": "' + 'x' * i18n.MAX_SETTINGS + '"}')
            good.write_text('{"dictation_key": "ctrl+space"}')
            script = ("import('./harness.mjs').then(m => console.log(JSON.stringify(" + json.dumps(
                [str(pipe), str(huge), str(good)]) + ".map(p => m.settings(p)))))")
            out = subprocess.run(['node', '--input-type=module', '-e', script], cwd=Path(__file__).parent,
                                 capture_output=True, text=True, timeout=20, check=True).stdout
            self.assertEqual(json.loads(out), [{}, {}, {'dictation_key': 'ctrl+space'}])

class PendingTests(unittest.TestCase):
    """Hand-over from the relay to the agent's editor through the dictation daemon."""

    def setUp(self):
        import bridge
        import ipc
        self.bridge = bridge
        self.runtime = private_runtime(self)
        self.daemon = start_daemon(self, self.runtime)
        self.relay_id = 'relay-0123456789abcdef'
        self.mailbox = ipc.Mailbox(self.relay_id)  # the relay's side
        self.addCleanup(self.mailbox.close)
        env = patch.dict(os.environ, {'WHISPTASTIC_RELAY': self.relay_id})
        env.start()
        self.addCleanup(env.stop)

    def pending(self, text='Hallo Claude', age=0):
        self.mailbox.put(text.encode())
        self.daemon.boxes[self.relay_id].touched -= age

    def held(self):
        return self.mailbox.look()[0]

    def test_pending_text_is_taken_once(self):
        self.pending()
        self.assertEqual(self.bridge.take_pending(), b'Hallo Claude')
        self.assertIsNone(self.bridge.take_pending())
        self.assertEqual(self.held(), 'taking')  # until the draft is written: the relay does not report done yet
        self.bridge.taken()
        self.assertEqual(self.held(), 'taken')

    def test_text_that_could_not_be_written_is_given_back_unclaimed(self):
        self.pending()
        self.assertEqual(self.bridge.take_pending(), b'Hallo Claude')
        self.bridge.give_back()
        self.assertEqual(self.held(), 'held')
        self.mailbox.offer()
        self.assertEqual(self.bridge.take_pending(), b'Hallo Claude')

    def test_text_not_requested_just_now_is_left_alone(self):
        self.pending(age=self.bridge.TAKE_SECONDS + 5)
        self.assertIsNone(self.bridge.take_pending())  # the user's own Ctrl+G: normal editor
        self.assertEqual(self.held(), 'held')  # the relay offers it again on the next Ctrl+Alt+V

    def test_pending_text_is_cleaned_like_a_dictation(self):
        self.pending('/clear alles')
        self.assertEqual(self.bridge.take_pending(), b'Diktat: /clear alles')

    def test_dictation_of_symbols_only_reaches_the_draft(self):
        # the window already replaced "percent" by "%" from the dictionary: the hand-over must not call it silence
        self.pending('%')
        self.assertEqual(self.bridge.take_pending(), b'%')
        self.assertEqual(self.bridge.Dictation.parse(b'{"version": 1, "text": "%"}'), b'%')
        with self.assertRaises(backend.VoiceError):
            self.bridge.Dictation.parse(b'{"version": 1, "text": " "}')
        with self.assertRaises(backend.VoiceError):
            backend.clean_text(b'[Musik] ...')  # what the engine says without speech stays an error

    def test_size_limit_counts_the_protecting_prefix(self):
        prefix = i18n.t('prefix.dictation').encode()
        fits = b'/' + b'a' * (backend.MAX_TEXT - len(prefix) - 1)
        self.assertEqual(len(backend.clean_text(fits).encode()), backend.MAX_TEXT)
        with self.assertRaises(backend.VoiceError):
            backend.clean_text(fits + b'a')  # accepted here would be rejected by the hand-over
        self.assertEqual(self.bridge.Dictation.parse(json.dumps({'version': 1, 'text': backend.clean_text(fits)})
                                                     .encode()), backend.clean_text(fits).encode())

    def test_relay_ids_are_validated(self):
        for bad in ('', '../x', 'relay-0123', 'relay-0123456789abcdeg', 'relay-0123456789abcdef/../y'):
            with patch.dict(os.environ, {'WHISPTASTIC_RELAY': bad}):
                self.assertIsNone(self.bridge.take_pending(), bad)

    def test_given_back_text_waits_for_the_next_key_not_for_ctrl_g(self):
        self.pending('Hallo')
        self.assertEqual(self.bridge.take_pending(), b'Hallo')
        self.bridge.give_back()
        self.assertIsNone(self.bridge.take_pending())  # outside the delivery window
        self.assertEqual(self.held(), 'held')

    def test_without_a_relay_nothing_is_taken(self):
        self.pending()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('WHISPTASTIC_RELAY')
            self.assertIsNone(self.bridge.take_pending())

class DaemonTests(unittest.TestCase):
    """One local daemon owns the computer's dictation: one at a time, whoever asks, and nothing left over from a client
    that is gone, and a second dictation is told who holds the first."""

    def setUp(self):
        import ipc
        self.ipc = ipc
        self.env = private_env(self, private_runtime(self))  # HOME; its runtime folder is tmpfs, which clients demand
        self.runtime = Path(self.env['XDG_RUNTIME_DIR'])
        home = patch.dict(os.environ, HOME=self.env['HOME'])
        home.start()
        self.addCleanup(home.stop)

    def client(self, code):
        """A client of its own process: it says one line, then waits."""
        proc = subprocess.Popen([sys.executable, '-B', '-c', code + '; import time; time.sleep(60)'], env=self.env,
                                stdout=subprocess.PIPE, text=True, cwd=Path(__file__).resolve().parent)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc, proc.stdout.readline().strip()

    def wait_state(self, state):
        deadline = time.monotonic() + 10
        while self.ipc.status()['state'] != state:
            self.assertLess(time.monotonic(), deadline, self.ipc.status())
            time.sleep(0.01)

    def test_a_second_dictation_is_refused_and_told_who_holds_the_first(self):
        start_daemon(self, self.runtime)
        self.assertEqual(self.ipc.status()['state'], 'idle')
        first = self.ipc.RemoteAudio('Claude Code')
        self.addCleanup(first.close)
        self.assertEqual((self.ipc.status()['state'], self.ipc.status()['host']), ('listening', 'Claude Code'))
        with self.assertRaises(backend.AlreadyOpen) as refused:
            self.ipc.RemoteAudio('Codex')
        self.assertIn('Claude Code', str(refused.exception))
        first.close()
        self.wait_state('idle')
        self.ipc.RemoteAudio('Codex').close()

    def test_a_killed_client_frees_the_dictation(self):
        start_daemon(self, self.runtime)
        proc, _ = self.client('import ipc; a = ipc.RemoteAudio("Pi"); print("held", flush=True)')
        self.wait_state('listening')
        proc.kill()
        self.wait_state('idle')

    def test_a_text_not_yet_confirmed_counts_as_delivering(self):
        start_daemon(self, self.runtime)
        box = self.ipc.Mailbox('relay-0123456789abcdef')
        self.addCleanup(box.close)
        box.put(b'Hallo')
        self.assertEqual(self.ipc.status()['state'], 'delivering')
        box.drop()
        self.assertEqual(self.ipc.status()['state'], 'idle')

    def test_the_first_client_starts_the_daemon_and_an_unused_one_ends(self):
        self.env['WHISPTASTIC_DAEMON_IDLE'] = '0.3'
        code = ('import ipc; link = ipc.connect("status"); print(link.call({"call": "status"})["state"], flush=True); '
                'link.close()')
        _, state = self.client(code)
        self.assertEqual(state, 'idle')
        deadline = time.monotonic() + 10
        while (self.runtime / self.ipc.SOCKET_NAME).exists():
            self.assertLess(time.monotonic(), deadline, 'the unused daemon did not end')
            time.sleep(0.01)

    def test_an_idle_daemon_of_an_older_version_makes_room(self):
        """An update replaces the program files under a running daemon."""
        old = start_daemon(self, self.runtime)
        old.stamp = 'files of the version before'
        proc, state = self.client('import ipc; a = ipc.RemoteAudio("Pi"); print(ipc.status()["state"], flush=True)')
        self.assertEqual(state, 'listening')
        self.assertTrue(old.stopping)
        self.assertIsNone(old.slot)  # the new one serves the dictation

    def test_a_daemon_that_cannot_start_is_not_started_over_and_over(self):
        """Fault: a session whose release an update had removed tried 233 times in 5 s."""
        with (patch.object(self.ipc, 'runtime_dir', return_value=self.runtime),
              patch.object(self.ipc, 'START_SECONDS', 1), patch.object(self.ipc, 'start_daemon') as start):
            with self.assertRaises(self.ipc.Gone):
                self.ipc.connect('status')
        self.assertIn(start.call_count, range(2, 6))  # more than one: the first may meet a daemon that is just ending

    def test_a_client_never_chooses_the_program_the_daemon_runs(self):
        """A client can sit in a sandbox the daemon is not in: what it sends must not name a program."""
        start_daemon(self, self.runtime)
        for name in ('own', 'other'):
            launcher = self.runtime / name / '.local/bin/whisptastic'
            launcher.parent.mkdir(parents=True)
            launcher.write_text(f'#!/bin/sh\ntouch {self.runtime}/{name}.ran\n')
            launcher.chmod(0o755)
        link = self.ipc.connect('window')
        self.addCleanup(link.close)
        with patch.dict(os.environ, HOME=str(self.runtime / 'own')):
            link.send({'call': 'open', 'host': 'Pi', 'env': {'HOME': str(self.runtime / 'other')}})
            deadline = time.monotonic() + 10
            while not list(self.runtime.glob('*.ran')):
                self.assertLess(time.monotonic(), deadline, 'no window started')
                time.sleep(0.01)
        self.assertEqual([p.name for p in self.runtime.glob('*.ran')], ['own.ran'])

    def test_a_late_answer_is_not_read_as_the_next_one(self):
        """Fault: after one request timed out, every later answer was the one before it."""
        import whisptasticd
        daemon = start_daemon(self, self.runtime)
        audio = self.ipc.RemoteAudio('Pi')
        self.addCleanup(audio.close)
        stall = threading.Event()
        self.addCleanup(stall.set)

        def slow(recorder, slot, name, request):
            if name == 'keep':
                stall.wait(10)
            return whisptasticd.Daemon.audio_call(recorder, slot, name, request)

        with patch.object(daemon, 'audio_call', slow), patch.object(self.ipc, 'ANSWER_SECONDS', 0.2):
            with self.assertRaises(self.ipc.Gone):
                audio.keep()
        stall.set()
        self.assertIsNone(audio.frames())  # no capture runs; keep() answers False

    def test_a_recorder_that_fails_to_close_still_frees_the_dictation(self):
        """Asked for: the daemon holds the one dictation only as long as a client records."""
        start_daemon(self, self.runtime)
        with patch.object(backend.Audio, 'close', side_effect=OSError('stuck')):
            self.ipc.RemoteAudio('Pi').link.close()  # the window ended
            self.wait_state('idle')

    def test_recognition_steps_while_the_window_keeps_asking(self):
        """Fault: pieces were recognized only in pauses between requests, and a recording window leaves none."""
        import whisptasticd
        stepped = []

        class Early(backend.Audio):
            def __init__(self, runtime):
                super().__init__(runtime)
                self.early_on = True

            def step_early(self):
                stepped.append(True)

        start_daemon(self, self.runtime)
        with patch.object(whisptasticd, 'Audio', Early):
            audio = self.ipc.RemoteAudio('Pi')
            self.addCleanup(audio.close)
            deadline = time.monotonic() + 5
            while len(stepped) < 3:
                self.assertLess(time.monotonic(), deadline, 'early recognition never ran')
                audio.frames()
                time.sleep(0.005)

    def test_a_client_of_another_version_is_told_to_restart_its_sessions(self):
        """Asked for: conflict diagnostics. Open sessions keep an older daemon alive across an update."""
        start_daemon(self, self.runtime)
        other = self.ipc.connect('status')  # a second connection, so the daemon cannot make room
        self.addCleanup(other.close)
        link = self.ipc.Link(self.ipc.open_socket(self.ipc.socket_path()))
        self.addCleanup(link.close)
        with self.assertRaises(self.ipc.OtherVersion) as told:
            link.call({'hello': 'status', 'protocol': self.ipc.PROTOCOL + 1})
        self.assertEqual(str(told.exception), voice.t('error.daemon_version'))

    def test_a_pre_update_client_without_home_gets_other_version(self):
        """WHIS-754: a client from before 'home' was added to hello gets OtherVersion, not a different-home error."""
        start_daemon(self, self.runtime)
        link = self.ipc.Link(self.ipc.open_socket(self.ipc.socket_path()))
        self.addCleanup(link.close)
        with self.assertRaises(self.ipc.OtherVersion) as told:
            link.call({'hello': 'window', 'protocol': self.ipc.PROTOCOL})
        self.assertEqual(str(told.exception), voice.t('error.daemon_version'))

    def test_an_outdated_daemon_makes_room_for_any_client_of_this_home(self):
        """The fault: a client from before 'home' was added to hello was told to restart instead."""
        for hello in ({'protocol': self.ipc.PROTOCOL}, {'protocol': self.ipc.PROTOCOL + 1},
                      {'protocol': self.ipc.PROTOCOL, 'home': self.ipc.own_home()}):
            with self.subTest(hello=hello):
                daemon = start_daemon(self, self.runtime)
                daemon.stamp = 'files of the version before'
                link = self.ipc.Link(self.ipc.open_socket(self.ipc.socket_path()))
                self.addCleanup(link.close)
                self.assertTrue(link.call({'hello': 'status', **hello}).get('restart'))
                deadline = time.monotonic() + 10
                while self.ipc.socket_path().exists():
                    self.assertLess(time.monotonic(), deadline, 'the daemon did not end')
                    time.sleep(0.01)

    def test_the_tests_never_reach_the_daemon_of_their_own_session(self):
        """Asked for: a test cannot reach the session it runs in (install.sh --self-test runs them there)."""
        self.assertNotEqual(self.ipc.socket_path().parent, backend.runtime_dir())

    def test_the_daemon_writes_no_text_to_disk(self):
        start_daemon(self, self.runtime)
        box = self.ipc.Mailbox('relay-0123456789abcdef')
        self.addCleanup(box.close)
        box.put(b'Geheimer Satz')
        stored = [p for p in self.runtime.rglob('*') if p.is_file() and b'Geheimer' in p.read_bytes()]
        self.assertEqual(stored, [])

    def test_a_client_with_another_home_is_refused(self):
        """WHIS-747 #3: a daemon started with one HOME must refuse clients with a different HOME, and a release daemon
        uses the launcher from its own release folder."""
        import bridge
        other_home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, other_home)
        (other_home / '.local/bin').mkdir(parents=True)
        evil = other_home / '.local/bin/whisptastic'
        evil.write_text(f'#!/bin/sh\ntouch {self.runtime}/evil.ran\n')
        evil.chmod(0o755)
        with patch.dict(os.environ, HOME=str(other_home)):
            daemon = start_daemon(self, self.runtime)
        with self.assertRaises(backend.VoiceError):
            self.ipc.connect('window', start=False)
        self.assertFalse(daemon.stopping)
        self.assertFalse((self.runtime / 'evil.ran').exists())

        # Release folder launcher: bin/whisptastic inside releases/<ver>/ runs that release's start_voice.py, not $HOME's
        fake_root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, fake_root)
        rel = fake_root / 'releases/1.19.0'
        (rel / 'bin').mkdir(parents=True)
        (fake_root / 'current').symlink_to('releases/1.19.0')
        shutil.copy2(Path(__file__).resolve().parent / 'bin/whisptastic', rel / 'bin/whisptastic')
        (rel / 'start_voice.py').write_text('import sys; print("own-release", *sys.argv[1:])\n')
        with patch.object(self.ipc, 'own_folder', return_value=rel):
            launcher = bridge.window_launcher()
        self.assertEqual(launcher, rel / 'bin/whisptastic')
        res = subprocess.run([str(launcher), '--open-check'], env={'HOME': str(other_home), 'PATH': '/usr/bin:/bin'},
                             capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('own-release --open-check', res.stdout)

    def test_installed_launcher_copy_ignores_planted_local_start_voice(self):
        """WHIS-756: a copy of bin/whisptastic in ~/.local/bin must run ~/.local/share/whisptastic/start_voice.py,
        never a planted ~/.local/start_voice.py (even when $HOME is named releases)."""
        for home_name in ('user', 'releases'):
            with self.subTest(home_name=home_name):
                root = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, root)
                home = root / home_name
                (home / '.local/bin').mkdir(parents=True)
                (home / '.local/share/whisptastic').mkdir(parents=True)
                launcher = home / '.local/bin/whisptastic'
                shutil.copy2(Path(__file__).resolve().parent / 'bin/whisptastic', launcher)
                (home / '.local/start_voice.py').write_text('print("planted")\n')
                (home / '.local/share/whisptastic/start_voice.py').write_text('print("installed")\n')
                res = subprocess.run([str(launcher)], env={'HOME': str(home), 'PATH': '/usr/bin:/bin'},
                                     capture_output=True, text=True, check=False)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout.strip(), 'installed')

    def test_too_many_connections_do_not_kill_the_daemon(self):
        """WHIS-747 #4: excess connections are bounded and accept/thread errors do not terminate the daemon."""
        import whisptasticd
        daemon = start_daemon(self, self.runtime)
        audio = self.ipc.RemoteAudio('Pi')
        self.addCleanup(audio.close)
        box = self.ipc.Mailbox('relay-0123456789abcdef')
        self.addCleanup(box.close)
        box.put(b'Wartender Text')

        limit = getattr(whisptasticd, 'MAX_CONNECTIONS', 64)
        flood = []
        try:
            for _ in range(limit + 20):
                sock = self.ipc.open_socket(self.ipc.socket_path())
                flood.append(sock)
            deadline = time.monotonic() + 5
            while daemon.connections > limit:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            self.assertLessEqual(daemon.connections, limit)
        finally:
            for sock in flood:
                sock.close()

        # Existing dictation and waiting text survive, and new connections work once the flood clears
        self.assertEqual(box.look()[0], 'held')
        deadline = time.monotonic() + 5
        while daemon.connections > 2:
            self.assertLess(time.monotonic(), deadline, f'connections stuck at {daemon.connections}')
            time.sleep(0.01)
        self.assertEqual(self.ipc.status()['state'], 'listening')

    def test_a_second_relay_with_the_same_id_is_refused(self):
        """WHIS-747 #5: while the first relay holds an id, a second relay with the same id cannot replace or clear it."""
        start_daemon(self, self.runtime)
        relay_id = 'relay-0123456789abcdef'
        first = self.ipc.Mailbox(relay_id)
        self.addCleanup(first.close)
        first.put(b'Echter Text')
        first.offer()

        second = self.ipc.Mailbox(relay_id)
        self.addCleanup(second.close)
        with self.assertRaises(backend.AlreadyOpen):
            second.put(b'Fremder Text')

        editor = self.ipc.Editor(relay_id)
        self.addCleanup(editor.close)
        self.assertEqual(editor.call('take')['text'], 'Echter Text')
        editor.call('taken')

        first.close()
        deadline = time.monotonic() + 5
        while True:
            try:
                reconnected = self.ipc.Mailbox(relay_id)
                reconnected.put(b'Neu')
                reconnected.close()
                break
            except backend.AlreadyOpen:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)

    def test_a_relay_that_reconnects_at_once_is_not_refused(self):
        """The fault: until the daemon had seen the old connection end, the relay was refused as a second one and its
        dictation reported as failed."""
        start_daemon(self, self.runtime)
        relay_id = 'relay-0123456789abcdef'
        old = self.ipc.Mailbox(relay_id)
        self.addCleanup(old.close)
        old.put(b'Alt')
        ending = threading.Timer(0.1, old.close)  # the daemon sees the end only after the new connection
        ending.start()
        self.addCleanup(ending.join)
        new = self.ipc.Mailbox(relay_id)
        self.addCleanup(new.close)
        new.put(b'Neu')
        editor = self.ipc.Editor(relay_id)
        self.addCleanup(editor.close)
        new.offer()
        self.assertEqual(editor.call('take')['text'], 'Neu')

    def test_daemon_rejects_unknown_hosts_bad_unicode_and_injected_languages(self):
        """WHIS-747 #7: host is restricted to known agents, language to known codes, and surrogates do not break IPC."""
        start_daemon(self, self.runtime)
        for bad_host in ('Evil', 'Claude\x1b[31mCode', 'Codex\u202e', 123):
            with self.subTest(bad_host=bad_host):
                with self.assertRaises(backend.VoiceError):
                    self.ipc.RemoteAudio(bad_host)
                self.assertEqual(self.ipc.status()['state'], 'idle')

        # Raw JSON lone surrogate (\ud800) in host must be rejected without breaking status() or later dictations
        raw_sock = self.ipc.open_socket(self.ipc.socket_path())
        self.addCleanup(raw_sock.close)
        home_json = json.dumps(self.ipc.own_home())
        raw_sock.sendall(
            f'{{"hello":"audio","protocol":1,"home":{home_json},"host":"Pi\\ud800","seq":1}}\n'.encode('ascii'))
        reply = self.ipc.Link(raw_sock).receive()
        self.assertIn('error', reply)
        self.assertEqual(self.ipc.status()['state'], 'idle')

        # WindowServer also rejects unknown hosts and invalid right_ctrl values
        link = self.ipc.connect('window')
        self.addCleanup(link.close)
        link.send({'call': 'open', 'serial': 1, 'host': 'Evil\x1b[31m', 'relay': True})
        self.assertFalse(link.receive()['ok'])
        link.send({'call': 'open', 'serial': 2, 'host': 'Codex', 'relay': True, 'right_ctrl': 'bad'})
        self.assertFalse(link.receive()['ok'])
        link.sock.sendall(b'{"call":"prepare","serial":3,"host":"Pi\\ud800"}\n')
        self.assertFalse(link.receive()['ok'])

        # Language injection into whisper options file is rejected in both daemon and backend
        audio = self.ipc.RemoteAudio('Pi')
        self.addCleanup(audio.close)
        for bad_lang in ('de\n--model\n/evil', 'fr', '', None, 42):
            with self.subTest(bad_lang=bad_lang):
                with self.assertRaises(backend.VoiceError):
                    audio.transcribe(bad_lang)
                with self.assertRaises(backend.VoiceError):
                    audio.start_early(bad_lang)
        with self.assertRaises(backend.VoiceError):
            backend.whisper_command('de\n--prompt\nevil', 4, Path('/m'))

        # Lone surrogates in relay text (sent as raw JSON escape) are rejected cleanly
        raw = self.ipc.connect('relay', relay='relay-0123456789abcdef')
        self.addCleanup(raw.close)
        raw.sock.sendall(b'{"call":"put","text":"bad\\ud800text","seq":1}\n')
        self.assertIn('error', raw.receive())
        self.assertEqual(self.ipc.status()['state'], 'listening')


class UserEditorTests(unittest.TestCase):
    """The user's own Ctrl+G opens the editor they had before whisptastic-agent claude/codex-voice."""

    def run_editor(self, value, available=('/usr/bin/nano', '/usr/bin/vi')):
        import bridge
        env = {'WHISPTASTIC_USER_EDITOR': value} if value is not None else {}
        with patch.dict(os.environ, env), \
                patch.object(bridge.os, 'access', side_effect=lambda p, _m: p in available), \
                patch.object(bridge.os, 'execv', side_effect=SystemExit(0)) as execv:
            if value is None:
                os.environ.pop('WHISPTASTIC_USER_EDITOR', None)
            try:
                bridge.user_editor(['/tmp/draft.md'], {'agent-editor', 'codex-editor'})
            except SystemExit:
                pass
        return execv.call_args.args if execv.called else None

    def test_user_editor_runs_through_the_shell_like_git(self):
        self.assertEqual(self.run_editor('code --wait'),
                         ('/bin/sh', ['/bin/sh', '-c', 'code --wait "$@"', 'code --wait', '/tmp/draft.md']))

    def test_whisptastic_itself_is_never_the_user_editor(self):
        args = self.run_editor('/home/x/.local/share/whisptastic/agent-editor')
        self.assertEqual(args, ('/usr/bin/nano', ['/usr/bin/nano', '--', '/tmp/draft.md']))

    def test_fallbacks_nano_then_vi(self):
        self.assertEqual(self.run_editor(None)[0], '/usr/bin/nano')
        self.assertEqual(self.run_editor('', available=('/usr/bin/vi',))[0], '/usr/bin/vi')
        import bridge
        with patch.object(bridge.os, 'access', return_value=False), patch.dict(os.environ, {'WHISPTASTIC_USER_EDITOR': ''}):
            with self.assertRaises(OSError):
                bridge.user_editor(['/tmp/draft.md'], set())


class ClaudeEditorTests(unittest.TestCase):
    """agent-editor: appends the relay's text, otherwise Ctrl+G stays Claude's normal external editor."""

    def setUp(self):
        import bridge
        self.editor = load_script('claude_editor', 'agent-editor')
        self.runtime = Path(tempfile.mkdtemp())
        self.runtime.chmod(0o700)
        self.addCleanup(shutil.rmtree, self.runtime)
        self.root = self.runtime / 'whisptastic-claude.test'
        self.root.mkdir(mode=0o700)
        folder = self.root / f'claude-{os.getuid()}'
        folder.mkdir(mode=0o700)
        self.draft = folder / 'claude-prompt-12345678-1234-1234-1234-123456789abc.md'
        self.draft.write_bytes(b'vorher')
        self.draft.chmod(0o600)
        for p in (patch.dict(os.environ, {'WHISPTASTIC_CLAUDE_TMP': str(self.root)}),
                  patch.object(self.editor, 'runtime_dir', return_value=self.runtime),
                  patch.object(self.editor.os, 'isatty', return_value=True),
                  patch.object(bridge, 'drop_typeahead')):
            p.start()
            self.addCleanup(p.stop)

    def main(self, argv, pending=None):
        with patch.object(self.editor.sys, 'argv', ['agent-editor', *argv]), \
                patch.object(bridge, 'take_pending', return_value=pending), \
                patch.object(bridge, 'user_editor', side_effect=SystemExit(0)) as user:
            try:
                code = self.editor.main()
            except SystemExit:
                code = 'user editor'
        return code, user

    def test_relay_text_is_appended_to_claudes_draft(self):
        code, user = self.main([str(self.draft)], pending=b'Hallo Claude')
        self.assertEqual(code, 0)
        self.assertEqual(self.draft.read_bytes(), b'vorher\n\nHallo Claude')
        user.assert_not_called()

    def test_claude_host_uid_folder_is_accepted(self):
        """Claude Code 2.1.341+ places prompt drafts under claude-host-<uid> inside TMPDIR."""
        folder = self.root / f'claude-host-{os.getuid()}'
        folder.mkdir(mode=0o700)
        draft = folder / self.draft.name
        draft.write_bytes(b'vorher')
        draft.chmod(0o600)
        code, user = self.main([str(draft)], pending=b'Hallo Claude 2.1.341')
        self.assertEqual(code, 0)
        self.assertEqual(draft.read_bytes(), b'vorher\n\nHallo Claude 2.1.341')
        user.assert_not_called()

    def test_own_ctrl_g_opens_the_normal_editor(self):
        code, user = self.main([str(self.draft)])
        self.assertEqual(code, 'user editor')
        self.assertEqual(user.call_args.args[0], [str(self.draft)])
        self.assertEqual(self.draft.read_bytes(), b'vorher')

    def test_tools_without_a_terminal_fail_fast_instead_of_blocking(self):
        with patch.object(self.editor.os, 'isatty', return_value=False), patch('sys.stderr'):
            code, user = self.main(['/tmp/COMMIT_EDITMSG'])
        self.assertEqual(code, 1)
        user.assert_not_called()

    def test_failed_hand_over_gives_the_text_back(self):
        with patch.dict(os.environ, {'WHISPTASTIC_CLAUDE_TMP': str(self.runtime / 'whisptastic-claude.other')}), \
                patch.object(bridge, 'give_back') as give_back, patch('sys.stderr'):
            code, _ = self.main([str(self.draft)], pending=b'Hallo')
        self.assertEqual(code, 1)
        give_back.assert_called_once_with()

    def test_agent_that_ended_meanwhile_gets_the_text_back_not_done(self):
        with patch.object(bridge, 'fill_draft', return_value=False), \
                patch.object(bridge, 'give_back') as give_back, patch.object(bridge, 'taken') as taken:
            code, _ = self.main([str(self.draft)], pending=b'Hallo')
        self.assertEqual(code, 1)
        give_back.assert_called_once_with()
        taken.assert_not_called()

    def test_other_documents_open_in_the_normal_editor(self):
        code, user = self.main(['/tmp/notes.md'], pending=b'Hallo')
        self.assertEqual(code, 'user editor')

    def test_foreign_prompt_file_is_refused(self):
        other = self.runtime / f'claude-{os.getuid()}'
        other.mkdir(mode=0o700)
        fake = other / self.draft.name
        fake.write_bytes(b'x')
        fake.chmod(0o600)
        with patch('sys.stderr'), patch.object(bridge, 'give_back') as give_back:
            code, _ = self.main([str(fake)], pending=b'Hallo')
        self.assertEqual(code, 1)
        self.assertEqual(fake.read_bytes(), b'x')
        give_back.assert_called_once_with()

    def test_old_herdr_binding_only_forwards_the_key(self):
        with patch.dict(os.environ, {'HERDR_ACTIVE_PANE_ID': 'wH:p1'}), \
                patch.object(self.editor.sys, 'argv', ['agent-editor', '--overlay']), \
                patch.object(self.editor.subprocess, 'run') as run:
            self.assertEqual(self.editor.main(), 0)
        self.assertEqual(run.call_args.args[0][1:], ['pane', 'send-keys', 'wH:p1', 'ctrl+alt+v'])
        for bad in ('wH:p1; rm -rf ~', '--help', ''):
            with patch.dict(os.environ, {'HERDR_ACTIVE_PANE_ID': bad}), \
                    patch.object(self.editor.sys, 'argv', ['agent-editor', '--overlay']), \
                    patch.object(self.editor.subprocess, 'run') as run:
                self.assertEqual(self.editor.main(), 1, bad)
            run.assert_not_called()


def private_runtime(test):
    runtime = Path(tempfile.mkdtemp())
    runtime.chmod(0o700)
    test.addCleanup(shutil.rmtree, runtime)
    return runtime


def record_in_window(test):
    """The window keeps recorder and lock itself (the macOS way): for tests of what it does with them."""
    patcher = patch.object(voice, 'RECORDS_IN_WINDOW', True)
    patcher.start()
    test.addCleanup(patcher.stop)


def start_daemon(test, runtime):
    """The real dictation daemon, serving this test's private runtime folder from a thread of this process."""
    import bridge
    import ipc
    import whisptasticd
    # tests that replace threading.Thread watch the relay's own threads, not the daemon's
    own = SimpleNamespace(Thread=threading.Thread, RLock=threading.RLock)
    real = SimpleNamespace(select=select.select)  # likewise for a relay loop driven by a fake select
    for patcher in (patch.object(ipc, 'runtime_dir', return_value=runtime),
                    patch.object(ipc, 'select', real), patch.object(whisptasticd, 'select', real),
                    patch.object(whisptasticd, 'threading', own)):
        patcher.start()
        test.addCleanup(patcher.stop)
    daemon = whisptasticd.Daemon()
    server = own.Thread(target=daemon.run, daemon=True)
    server.start()

    def stop():
        daemon.stopping = True
        server.join()
    test.addCleanup(stop)
    test.addCleanup(bridge._release)  # an editor link this process opened, as if the editor ended
    deadline = time.monotonic() + 10
    while not ipc.socket_path().exists():
        assert time.monotonic() < deadline and server.is_alive(), 'the daemon did not start'
        time.sleep(0.001)
    return daemon


def private_env(test, base):
    """Environment for a real relay or launcher in a test: only the program search path, the language and the WSL
    distro name (set by the WSL2 CI step) come from the run, which tools/sealed.sh starts from an empty environment. The program gets a temporary home and its own runtime
    folder (still tmpfs, as the relay demands). A test that needs a screen or a bus names it itself."""
    runtime = Path(tempfile.mkdtemp(dir=backend.runtime_dir(), prefix='whisptastic-test-'))
    runtime.chmod(0o700)
    test.addCleanup(shutil.rmtree, runtime, True)
    env = {k: os.environ[k] for k in ('PATH', 'LANG', 'WSL_DISTRO_NAME') if k in os.environ}
    # The relay reads the key service socket of the computer (keyservice.SOCKET, a fixed path outside any test folder)
    # unless it counts as remote. This mark keeps a host's active whisptastic-keys.service out of every test.
    env.update(HOME=str(base), XDG_RUNTIME_DIR=str(runtime), SSH_CONNECTION='test')
    return env


class PrivateEnvTests(unittest.TestCase):
    """What a test program gets: no desktop,
    no multiplexer or agent mark, and the remote mark that keeps the computer's key service out."""

    def test_a_test_program_gets_no_desktop_or_session_names(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        outer = {'DISPLAY': ':0', 'WAYLAND_DISPLAY': 'wayland-0', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/tmp/x',
                 'WHISPTASTIC_RELAY': 'outer', 'WHISPTASTIC_AGENT_VOICE': '1', 'TMUX': '/tmp/t,1,0', 'HERDR_ENV': '1'}
        with patch.dict(os.environ, {**outer, 'WSL_DISTRO_NAME': 'Ubuntu'}):
            env = private_env(self, base)
        for name in outer:
            self.assertNotIn(name, env, name)
        self.assertEqual(env['WSL_DISTRO_NAME'], 'Ubuntu', 'the WSL2 CI step names the distro this way')
        self.assertEqual(env['HOME'], str(base))
        self.assertEqual(env['SSH_CONNECTION'], 'test', 'without this mark the relay uses the key service of the computer')


def feed(keys, *chunks):
    out, presses = bytearray(), 0
    for chunk in chunks:
        o, p = keys.feed(chunk)
        out += o
        presses += p
    return bytes(out + keys.flush()), presses


class KeyFilterTests(unittest.TestCase):
    """The relay takes Ctrl+Alt+V in every encoding and passes everything else through byte for byte."""

    def feed(self, *chunks):
        return feed(relay.KeyFilter(), *chunks)

    def test_all_encodings_of_the_key(self):
        for key in (b'\x1b\x16', b'\x1b[118;7u', b'\x1b[118;7:1u', b'\x1b[118:86;7u', b'\x1b[27;7;118~',
                    b'\x1b[118;71u', b'\x1b[118;199u', b'\x1b[118;7;118u'):
            self.assertEqual(self.feed(b'ab' + key + b'cd'), (b'abcd', 1), key)

    def test_absurdly_long_numbers_pass_instead_of_ending_the_session(self):
        # Python refuses int() of more than 4300 digits: a pasted or garbled sequence must not stop the relay
        for junk in (b'\x1b[' + b'9' * 5000 + b';7u', b'\x1b[' + b'9' * 5000 + b':1:118;7u',
                     b'\x1b[118;' + b'7' * 5000 + b'u', b'\x1b[27;' + b'7' * 5000 + b';118~'):
            self.assertEqual(self.feed(junk), (junk, 0), junk[:12])

    def test_repeat_and_release_are_swallowed_without_a_second_press(self):
        self.assertEqual(self.feed(b'\x1b[118;7u\x1b[118;7:2u\x1b[118;7:3u'), (b'', 1))

    def test_other_keys_pass_unchanged(self):
        for other in (b'\x07', b'\x1b[103;5u', b'\x1bv', b'\x1bV', b'\x16', b'\x1b[118;5u', b'\x1b[118;3u',
                      b'\x1b[118;8u', b'\x1b[<0;10;5M', b'\x1b[I', b'\x1b[?1u', b'\x1b[1;5A', b'\x1bOP',
                      b'\x1b[200~', 'äöü'.encode()):
            self.assertEqual(self.feed(other), (other, 0), other)

    def test_key_split_over_reads(self):
        self.assertEqual(self.feed(b'a\x1b', b'\x16b'), (b'ab', 1))
        self.assertEqual(self.feed(b'\x1b[11', b'8;', b'7u'), (b'', 1))

    def test_lone_escape_is_held_only_until_flush(self):
        keys = relay.KeyFilter()
        self.assertEqual(keys.feed(b'x\x1b'), (b'x', 0))
        self.assertEqual(keys.flush(), b'\x1b')
        self.assertEqual(keys.feed(b'\x1b\x1b'), (b'\x1b', 0))  # ESC ESC: first one is not a prefix of ours
        self.assertEqual(keys.flush(), b'\x1b')

    def test_paste_is_never_interpreted(self):
        paste = b'\x1b[200~a\x1b\x16b\x1b[118;7uc\x1b[201~'
        self.assertEqual(self.feed(paste + b'\x1b\x16'), (paste, 1))
        self.assertEqual(self.feed(b'\x1b[200~a\x1b\x16', b'b\x1b[20', b'1~\x1b\x16'),
                         (b'\x1b[200~a\x1b\x16b\x1b[201~', 1))

    def test_held_escape_has_a_deadline_even_while_the_agent_prints(self):
        keys = relay.KeyFilter()
        keys.feed(b'\x1b')
        due = keys.deadline()
        self.assertIsNotNone(due)
        self.assertLessEqual(due - time.monotonic(), relay.ESCAPE_WAIT)
        self.assertEqual(keys.flush(), b'\x1b')
        self.assertIsNone(keys.deadline())

    def test_plain_escape_presses_are_counted_and_still_pass(self):
        for chunks, escapes in (((b'\x1b',), 1), ((b'x\x1b', b''), 1), ((b'\x1b\x1b',), 2), ((b'\x1b[27u',), 1),
                                ((b'\x1b[27;1u',), 1), ((b'\x1b[27;1:1u',), 1), ((b'\x1b[27;65u',), 1),
                                ((b'\x1b[27;1;27~',), 1), ((b'\x1b[27;1:3u',), 0), ((b'\x1b[27;1:2u',), 0),
                                ((b'\x1b[27;5u',), 0), ((b'\x1b[27;3;27~',), 0), ((b'\x1ba',), 0), ((b'\x1b[A',), 0),
                                ((b'\x1b[200~\x1b\x1b[27u\x1b[201~',), 0), ((b'\x1b[13;1u',), 0)):
            keys = relay.KeyFilter()
            out = bytearray()
            for chunk in chunks:
                out += keys.feed(chunk)[0]
            out += keys.flush()
            self.assertEqual(bytes(out), b''.join(chunks), chunks)  # Esc always reaches the agent
            self.assertEqual(keys.escapes, escapes, chunks)

    def test_enter_is_blocked_while_whisptastic_is_open(self):
        keys = relay.KeyFilter()
        keys.block_enter = True
        for enter in (b'\r', b'\n', b'\x1b[13u', b'\x1b[13;1:1u', b'\x1b[57414u', b'\x1b[27;1;13~', b'\x1bOM'):
            self.assertEqual(keys.feed(b'a' + enter + b'b'), (b'ab', 0), enter)
        self.assertEqual(keys.feed(b'\x1b[200~x\ry\x1b[201~'), (b'\x1b[200~x\ry\x1b[201~', 0))  # paste kept
        keys.block_enter = False
        self.assertEqual(keys.feed(b'a\r'), (b'a\r', 0))

    def test_paste_over_several_reads_keeps_its_newlines_during_dictation(self):
        keys = relay.KeyFilter()
        keys.block_enter = True
        a, _ = keys.feed(b'x\r\x1b[200~line1\rline2\r')
        b, _ = keys.feed(b'line3\rline4\x1b[201~\r')
        self.assertEqual(a + b, b'x\x1b[200~line1\rline2\rline3\rline4\x1b[201~')

    def test_alt_enter_is_dropped_whole_during_dictation(self):
        keys = relay.KeyFilter()
        keys.block_enter = True
        self.assertEqual(keys.feed(b'\x1b\r'), (b'', 0))  # no bare ESC: that would interrupt Claude

    def test_no_enter_appears_where_something_was_taken_out(self):
        """ESC, Shift+Enter, O, M in one read: with Shift+Enter dropped, the bare ESC must not turn O M into keypad
        Enter. Same for a dictation key between them. Every order of these pieces is tried, in one read and with a
        read boundary after every piece. Each write to the agent is checked on its own: bytes of different reads
        reach the agent as far apart in time as the user typed them."""
        pieces = (b'\x1b', b'\x1b[13;2u', b'\x1b[118;7u', b'O', b'M', b'[13u', b'\r', b'a')
        for combo in itertools.product(pieces, repeat=4):
            for reads in ((b''.join(combo),), combo):
                keys = relay.KeyFilter()
                keys.block_enter = True
                for out in [keys.feed(chunk)[0] for chunk in reads] + [keys.flush()]:
                    self.assertIsNone(relay.ENTER.search(out), (reads, out))

    def test_non_latin_layout_reports_the_base_key(self):
        self.assertEqual(self.feed(b'\x1b[1084::118;7u'), (b'', 1))
        self.assertEqual(self.feed(b'\x1b[1084::119;7u'), (b'\x1b[1084::119;7u', 0))

    def test_escape_right_before_ctrl_v_is_not_the_key(self):
        self.assertEqual(self.feed(b'\x1b\x1b\x16'), (b'\x1b\x1b\x16', 0))

    def test_overlong_csi_passes_through(self):
        junk = b'\x1b[' + b'1;' * 40
        self.assertEqual(self.feed(junk), (junk, 0))


class SettingsFileTests(unittest.TestCase):
    """settings.json is replaced atomically through a fresh private file, never through a planted one."""

    def test_save_is_private_atomic_and_never_follows_a_planted_file(self):
        base = Path(tempfile.mkdtemp(prefix='settings'))
        self.addCleanup(shutil.rmtree, base)
        path = base / 'whisptastic/settings.json'
        victim = base / 'victim.txt'
        victim.write_text('keep')
        path.parent.mkdir(mode=0o700)
        (path.parent / 'settings.tmp').symlink_to(victim)  # the fixed name before 1.12.0
        with patch.object(voice, 'SETTINGS', path), patch.object(i18n, 'SETTINGS', path):
            old = os.umask(0o022)
            try:
                voice.save_settings(view='mini')
                voice.save_settings(sound='off')
            finally:
                os.umask(old)
        self.assertEqual(victim.read_text(), 'keep')
        self.assertEqual(json.loads(path.read_text()), {'view': 'mini', 'sound': 'off'})
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ['settings.json', 'settings.tmp'])


    def test_failed_write_keeps_the_previous_file_byte_for_byte(self):
        base = Path(tempfile.mkdtemp(prefix='settings'))
        self.addCleanup(shutil.rmtree, base)
        path = base / 'whisptastic/settings.json'
        with patch.object(voice, 'SETTINGS', path), patch.object(i18n, 'SETTINGS', path):
            voice.save_settings(view='mini')
            before = path.read_bytes()

            fdopen = os.fdopen

            class PartialWrite:
                def __init__(self, fd, mode):
                    self.file = fdopen(fd, mode)

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    self.file.close()

                def write(self, data):
                    self.file.write(data[:len(data) // 2])
                    raise OSError(28, 'No space left on device')

            with patch.object(i18n.os, 'fdopen', side_effect=PartialWrite):
                voice.save_settings(view='full')
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual([p.name for p in path.parent.iterdir()], ['settings.json'])  # no temporary file left

    HAND_WRITTEN = ('{\n  "model": "ggml-large-v3-turbo-q5_0.bin",\n  "gpu": false,\n  "threads": 8,\n'
                    '  "dictation_key": "ctrl+alt+d",\n  "ui_language": "de"\n}\n')

    def hand_written(self, text):
        base = Path(tempfile.mkdtemp(prefix='settings'))
        self.addCleanup(shutil.rmtree, base)
        path = base / 'whisptastic/settings.json'
        path.parent.mkdir(mode=0o700)
        path.write_text(text)
        for module in (voice, i18n):
            patcher = patch.object(module, 'SETTINGS', path)
            patcher.start()
            self.addCleanup(patcher.stop)
        return path

    def test_a_file_with_a_typing_mistake_is_kept_and_a_second_one_too(self):
        """A change in the app never costs settings.json written by hand: each unreadable version stays as a backup."""
        first = self.HAND_WRITTEN.replace('"de"\n', '"de",\n')
        second = '{"threads": 4,}'
        path = self.hand_written(first)
        voice.save_settings(space_mode='tap')
        self.assertEqual(json.loads(path.read_text()), {'space_mode': 'tap'})
        path.write_text(second)
        voice.save_settings(space_mode='hold')
        self.assertEqual({p.name: p.read_text() for p in path.parent.iterdir() if p != path},
                         {'settings.json.broken': first, 'settings.json.broken-2': second})

    @unittest.skipIf(os.geteuid() == 0, 'root reads every file')
    def test_a_file_that_cannot_be_read_is_kept(self):
        path = self.hand_written(self.HAND_WRITTEN)
        path.chmod(0)
        voice.save_settings(space_mode='tap')
        backup = path.with_name('settings.json.broken')
        backup.chmod(0o600)
        self.assertEqual(backup.read_text(), self.HAND_WRITTEN)

    def test_a_linked_file_stays_a_link_and_gets_the_change(self):
        """settings.json may be a link into a dotfiles folder: a change goes into the file it points to."""
        path = self.hand_written(self.HAND_WRITTEN)
        real = path.parent.parent / 'dotfiles.json'
        path.rename(real)
        path.symlink_to(real)
        voice.save_settings(threads=4)
        self.assertTrue(path.is_symlink())
        self.assertEqual(json.loads(real.read_text()), {
            'model': 'ggml-large-v3-turbo-q5_0.bin', 'gpu': False, 'threads': 4, 'dictation_key': 'ctrl+alt+d',
            'ui_language': 'de'})


class DictionaryTests(unittest.TestCase):
    """Personal dictionary: hints for Whisper, whole-word replacements, a file that is read and written safely."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'dictionary.txt'

    def tearDown(self):
        self.tmp.cleanup()

    def test_lines(self):
        d = dictionary.Dictionary('# comment\n\nCodex\nCodecs -> Codex\n  open   ai  ->  OpenAI \n'
                                  'x -> \n-> y\nsame -> Same\n\u200bzero\n---\n')
        self.assertEqual([(h, w) for _i, h, w in d.entries],
                         [(None, 'Codex'), ('Codecs', 'Codex'), ('open ai', 'OpenAI'), ('same', 'Same')])
        self.assertEqual(d.invalid, [6, 7, 9, 10])
        self.assertEqual(d.words(), ['Codex', 'OpenAI', 'Same'])

    def test_replacements(self):
        d = dictionary.Dictionary('Codecs -> Codex\nopen ai -> OpenAI\nopen -> Offen\nC++ -> Cpp\n'
                                  'Grüße -> Gruesse\nb -> c\na -> b\n')
        self.assertEqual(d.apply('codecs und CODECS, Codecsfoo'), 'Codex und Codex, Codecsfoo')
        self.assertEqual(d.apply('Open  AI ist open'), 'OpenAI ist Offen')  # longest first
        self.assertEqual(d.apply('ich mag C++.'), 'ich mag Cpp.')
        self.assertEqual(d.apply('viele grüße'), 'viele Gruesse')
        self.assertEqual(d.apply('a'), 'b')  # one pass: b is not replaced again by c
        self.assertEqual(d.apply('xgrüße'), 'xgrüße')  # umlauts are part of a word

    def test_replacement_may_write_only_symbols(self):
        d = dictionary.Dictionary('slash -> /\nSchrägstrich -> /\nPfeil -> =>\n/\n# -> x\nx -> #\n')
        self.assertEqual([(h, w) for _i, h, w in d.entries],
                         [('slash', '/'), ('Schrägstrich', '/'), ('Pfeil', '=>'), ('x', '#')])
        self.assertEqual(d.invalid, [4])  # a hint alone needs letters or digits, it would only confuse Whisper
        self.assertEqual(d.apply('src slash main, Schrägstrich'), 'src/main, /')
        self.assertEqual(d.apply('a Pfeil b'), 'a => b')  # only a slash joins, other symbols keep their spaces
        self.assertIsNone(d.prompt())  # symbols are no spelling hint
        words = dictionary.add('slash', '/', self.path)
        self.assertEqual([(h, w) for _i, h, w in words.entries], [('slash', '/')])
        with self.assertRaises(dictionary.DictionaryError):
            dictionary.add('', '/', self.path)
        with self.assertRaises(dictionary.DictionaryError):
            dictionary.add('/', 'slash', self.path)

    def test_dictated_slash_joins_its_neighbours_like_a_path(self):
        d = dictionary.Dictionary('slash -> /\nbackslash -> \\\nslash exit -> /exit\n')
        self.assertEqual(d.apply('src slash main'), 'src/main')
        self.assertEqual(d.apply('öffne docs SLASH setup.md bitte'), 'öffne docs/setup.md bitte')
        self.assertEqual(d.apply('home slash user slash code'), 'home/user/code')
        self.assertEqual(d.apply('a slash slash b'), 'a//b')
        self.assertEqual(d.apply('Users backslash Max'), 'Users\\Max')
        self.assertEqual(d.apply('Pfad: slash home, slash'), 'Pfad: /home, /')  # punctuation keeps its space
        self.assertEqual(d.apply('~ slash .config'), '~/.config')
        self.assertEqual(d.apply('slash'), '/')
        self.assertEqual(d.apply('und slash, oder'), 'und/, oder')  # only spaces go, punctuation stays
        self.assertEqual(d.apply('bitte slash exit tippen'), 'bitte /exit tippen')  # a word with letters keeps them
        self.assertEqual(d.apply('src / main'), 'src / main')  # a slash Whisper wrote itself stays as it is
        self.assertEqual(d.apply('Fertig. slash home'), 'Fertig. /home')  # a full stop ends the sentence
        self.assertEqual(d.apply('.. slash src'), '../src')  # a dot of a path does not
        self.assertEqual(d.apply('C: backslash Users'), 'C:\\Users')  # a drive letter glues
        self.assertEqual(d.apply('src slash . Dann'), 'src/ . Dann')  # a lone full stop keeps its space
        prefix = i18n.t('prefix.dictation')
        self.assertEqual(backend.clean_text(b'slash help', d), prefix + '/help')  # never a command
        self.assertEqual(backend.clean_text(b'  slash   help ', d), prefix + '/help')
        self.assertEqual(backend.clean_text(b'src slash main', d), 'src/main')
        self.assertEqual(backend.clean_text('src/main'.encode(), speech=False), 'src/main')

    def test_spoken_symbols_work_without_an_entry(self):
        d = dictionary.Dictionary('', symbols=True)
        self.assertEqual(d.apply('src slash main'), 'src/main')
        self.assertEqual(d.apply('öffne src Schrägstrich main'), 'öffne src/main')
        self.assertEqual(d.apply('Fertig. Schrägstrich home'), 'Fertig. /home')
        self.assertEqual(d.apply('src forward slash main'), 'src/main')
        self.assertEqual(d.apply('Users backslash Max'), 'Users\\Max')
        self.assertEqual(d.apply('Users umgekehrter Schrägstrich Max'), 'Users\\Max')
        self.assertEqual(d.apply('zehn Prozentzeichen'), 'zehn %')
        self.assertEqual(d.apply('setz den umgekehrten Schrägstrich'), 'setz den \\')
        self.assertEqual(d.apply('Users Back-Slash Max, Users back slash Max'), 'Users\\Max, Users\\Max')
        self.assertEqual(d.apply('das Schrägstrich-Zeichen und slash-Befehle'), 'das Schrägstrich-Zeichen und slash-Befehle')
        self.assertEqual(d.apply('Ich drücke slash'), 'Ich drücke /')  # nothing on the right: no path
        self.assertEqual(d.apply('ten percent sign'), 'ten %')
        self.assertEqual(d.apply('zehn Prozent mehr, ten percent more'), 'zehn Prozent mehr, ten percent more')
        self.assertEqual((d.entries, d.words(), d.prompt()), ([], [], None))  # no entry, no hint for Whisper
        self.assertEqual(backend.clean_text(b'slash help', d), i18n.t('prefix.dictation') + '/help')
        self.assertEqual(dictionary.Dictionary('').apply('src slash main'), 'src slash main')  # switched off

    def test_spoken_symbols_show_the_names_and_also_hear_the_variants(self):
        shown = {sign: names for sign, names, _variants in dictionary.SYMBOL_NAMES}
        self.assertEqual(shown['\\'], ('backslash', 'umgekehrter Schrägstrich'))  # what the info card lists
        heard = [h for h, _sign in dictionary.SPOKEN_SYMBOLS]
        self.assertIn('back slash', heard)
        self.assertEqual(len(heard), len({h.casefold() for h in heard}))  # no phrase twice

    def test_own_entry_beats_a_spoken_symbol(self):
        d = dictionary.Dictionary('slash -> Slash\nCodex\n', symbols=True)
        self.assertEqual(d.apply('slash und a backslash b'), 'Slash und a\\b')
        self.assertEqual([w for _i, _h, w in d.entries], ['Slash', 'Codex'])

    def test_spoken_symbols_stay_when_the_file_is_missing_or_broken(self):
        self.assertEqual(dictionary.load(self.path, symbols=True).apply('a slash b'), 'a/b')
        self.path.write_bytes(b'\xff')
        self.assertEqual(dictionary.load(self.path, symbols=True).apply('a slash b'), 'a/b')
        self.assertEqual(dictionary.load(self.path).apply('a slash b'), 'a slash b')

    def test_dictation_uses_the_spoken_symbols_setting(self):
        with patch.object(dictionary, 'PATH', self.path):
            for stored, expected in (({}, 'a/b'), ({'spoken_symbols': True}, 'a/b'), ({'spoken_symbols': False}, 'a slash b'),
                                     ({'spoken_symbols': 'nein'}, 'a/b'), ({'spoken_symbols': 'false'}, 'a/b'),
                                     ({'spoken_symbols': 0}, 'a/b'), ({'spoken_symbols': None}, 'a/b')):
                # only true/false count, as for gpu: a hand-edited value of another type keeps the default
                with patch.object(voice, 'load_settings', return_value=stored):
                    self.assertEqual(voice.dictation_words().apply('a slash b'), expected, stored)
                    self.assertEqual(voice.spoken_symbols(stored), expected == 'a/b', stored)

    def test_read_error_after_open_still_gives_an_empty_dictionary(self):
        self.path.write_text('Codex\n')
        with patch('dictionary.os.read', side_effect=OSError(5, 'I/O error')):
            self.assertEqual(dictionary.load(self.path).entries, [])
            with self.assertRaises(dictionary.DictionaryError) as caught:  # the settings show it, never crash
                dictionary.read(self.path)
        self.assertEqual(str(caught.exception), 'dict.unreadable')

    def test_replacement_may_only_fix_capitals(self):
        d = dictionary.Dictionary('opencode -> OpenCode\nSame -> Same\n')
        self.assertEqual([(h, w) for _i, h, w in d.entries], [('opencode', 'OpenCode')])
        self.assertEqual(d.invalid, [2])  # a rule that changes nothing at all
        self.assertEqual(d.apply('opencode und OPENCODE'), 'OpenCode und OpenCode')
        dictionary.add('codex', 'Codex', self.path)
        with self.assertRaises(dictionary.DictionaryError):
            dictionary.add('Codex', 'Codex', self.path)

    def test_prompt_is_capped_at_a_whole_word(self):
        d = dictionary.Dictionary('\n'.join(f'Wort{i:03}' for i in range(300)))
        prompt = d.prompt()
        self.assertLessEqual(len(prompt), dictionary.MAX_PROMPT)
        self.assertTrue(prompt.endswith('.'))
        self.assertTrue(all(re.fullmatch(r'Wort\d{3}', w) for w in prompt[:-1].split(', ')))
        self.assertIsNone(dictionary.Dictionary('# only a comment').prompt())

    def test_limits(self):
        d = dictionary.Dictionary('\n'.join(f'w{i}' for i in range(dictionary.MAX_ENTRIES + 3)))
        self.assertEqual(len(d.entries), dictionary.MAX_ENTRIES)
        self.assertEqual(len(d.invalid), 3)
        self.assertEqual(dictionary.Dictionary('x' * 101).entries, [])
        self.path.write_bytes(b'a' * (dictionary.MAX_BYTES + 1))
        with self.assertRaises(dictionary.DictionaryError):
            dictionary.read(self.path)
        self.assertEqual(dictionary.load(self.path).entries, [])

    def test_only_a_regular_file_is_read(self):
        os.symlink('/dev/zero', self.path)
        with self.assertRaises(dictionary.DictionaryError):
            dictionary.read(self.path)
        self.path.unlink()
        os.mkfifo(self.path)
        with self.assertRaises(dictionary.DictionaryError):
            dictionary.read(self.path)  # does not block on a pipe
        self.path.unlink()
        self.path.write_bytes(b'\xff\xfe')
        with self.assertRaises(dictionary.DictionaryError):
            dictionary.read(self.path)
        self.assertEqual(dictionary.read(Path(self.tmp.name) / 'missing'), '')

    def test_add_and_remove_keep_comments_and_rights(self):
        d = dictionary.add(None, ' Codex ', self.path)
        d = dictionary.add('Codecs', 'Codex', self.path)
        text = self.path.read_text()
        self.assertTrue(text.startswith('# Whisptastic dictionary'))
        self.assertTrue(text.endswith('Codex\nCodecs -> Codex\n'))
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        for heard, word in (('x', ''), ('', '#nope'), ('a -> b', 'c'), ('same', 'same'), ('\u202e', 'x'), (None, '!!')):
            with self.assertRaises(dictionary.DictionaryError, msg=(heard, word)):
                dictionary.add(heard, word, self.path)
        index, heard, word = d.entries[0]
        d = dictionary.remove(index, d.lines[index], self.path)
        self.assertEqual([(h, w) for _i, h, w in d.entries], [('Codecs', 'Codex')])
        self.assertIn('# Whisptastic dictionary', self.path.read_text())
        self.assertIsNone(dictionary.remove(index, 'Codex', self.path))  # changed meanwhile: nothing removed
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [self.path])  # no temporary file left

    def test_ensure_creates_the_file_once(self):
        dictionary.ensure(self.path)
        self.assertTrue(self.path.read_text().startswith('#'))
        self.path.write_text('Mine\n')
        dictionary.ensure(self.path)
        self.assertEqual(self.path.read_text(), 'Mine\n')

    def test_whisper_gets_the_hint_in_a_file_and_not_on_a_command_line(self):
        """The leak: with a hard core limit of 0, systemd-coredump wrote the command line of a crashed whisper-cli,
        with the dictionary words, into the journal. The program started here stands in for bubblewrap and shows what
        it was given."""
        show = ('import os, sys; print(open("/proc/self/cmdline", "rb").read()); '
                'sys.stdout.flush(); os.write(1, os.read(int(sys.argv[sys.argv.index("--ro-bind-data") + 1]), 4096))')
        args = backend.whisper_command('de', 4, Path('/m'), None, '-x; rm, "Codex".')
        self.assertEqual(args[-2:], ['/whisper/whisper-cli', '@/whisper/options'])
        proc = backend.spawn([sys.executable, '-c', show, *args], stdout=subprocess.PIPE)
        command_line, *options = proc.communicate(timeout=30)[0].decode().split('\n')
        self.assertIn('@/whisper/options', command_line)
        self.assertNotIn('Codex', command_line)
        self.assertEqual(options[-2:], ['--prompt', '-x; rm, "Codex".'])  # a line of its own, no shell

    def test_nameless_options_cannot_be_passed_directly_to_a_process(self):
        """a caller that bypasses spawn must not expose dictionary words."""
        args = backend.whisper_command('de', 4, Path('/m'), None, 'Mayr')
        option_file = next(arg for arg in args if isinstance(arg, backend.NamelessFile))
        with self.assertRaises(TypeError):
            subprocess.Popen([sys.executable, option_file])

    def test_spawn_fails_closed_and_closes_files_on_short_write_or_failed_start(self):
        """an incomplete options file must never start a recognizer."""
        arg = backend.NamelessFile(b'--prompt\nMayr')
        before = len(os.listdir('/proc/self/fd'))
        with patch('backend.os.write', return_value=3), patch('backend.subprocess.Popen') as popen:
            with self.assertRaises(OSError):
                backend.spawn([sys.executable, arg])
            popen.assert_not_called()
        self.assertEqual(len(os.listdir('/proc/self/fd')), before)
        with self.assertRaises(FileNotFoundError):
            backend.spawn(['/nonexistent-whisptastic-test', arg])
        self.assertEqual(len(os.listdir('/proc/self/fd')), before)
        with patch('backend.os.memfd_create', side_effect=OSError(errno.EMFILE, 'too many files')):
            with self.assertRaises(OSError):
                backend.spawn([sys.executable, arg])
        self.assertEqual(len(os.listdir('/proc/self/fd')), before)
        write = os.write
        writes = []

        def fail_second(fd, data):
            writes.append(fd)
            if len(writes) == 2:
                raise OSError(errno.ENOSPC, 'no space')
            return write(fd, data)

        with patch('backend.os.write', side_effect=fail_second), patch('backend.subprocess.Popen') as popen:
            with self.assertRaises(OSError):
                backend.spawn([sys.executable, arg, arg])
            popen.assert_not_called()
        self.assertEqual(len(os.listdir('/proc/self/fd')), before)

    def test_quiet_takes_get_no_hint(self):
        """docs/setup.md: a take with almost no sound gets no hint."""
        d = dictionary.Dictionary('Codex\n')
        for amplitude, hinted in ((0, None), (40, False), (3000, True)):
            audio = backend.Audio.__new__(backend.Audio)
            audio.proc = audio.out = None
            audio.segments = 1
            samples = array.array('h', [amplitude, -amplitude] * 8000)
            audio.wav = tempfile.TemporaryFile()
            self.addCleanup(audio.wav.close)
            audio.wav.write(b'\0' * 44 + samples.tobytes())
            with patch.object(backend.os, 'pwrite'), patch.object(backend.Audio, 'run_engine') as run:
                if hinted is None:
                    with self.assertRaises(backend.VoiceError):
                        audio.transcribe('de', {'model': 'm', 'threads': 1, 'gpu': False}, d)
                    continue
                audio.transcribe('de', {'model': 'm', 'threads': 1, 'gpu': False, 'prompt': 'stale'}, d)
                run.assert_called_once()
            self.assertEqual(audio.piece_options().get('prompt'), 'Codex.' if hinted else None, amplitude)


class HotkeyTests(unittest.TestCase):
    """Key names, their terminal encodings and which names may become the extra dictation key."""

    def test_names_follow_pis_order_and_spelling(self):
        self.assertEqual(hotkey.parse('ctrl+shift+alt+super+x'), (frozenset({'ctrl', 'shift', 'alt', 'super'}), 'x'))
        for bad in ('alt+ctrl+v', 'ctrl+ctrl+v', 'Ctrl+V', 'ctrl+', 'ctrl+f1', 'hyper+v', '', None, 7, 'ctrl+v ',
                    'ctrl+' * 20 + 'v'):
            self.assertIsNone(hotkey.parse(bad), bad)
        self.assertEqual(hotkey.name_of({'super'}, 'space'), 'super+space')
        import keytest
        self.addCleanup(i18n.set_language, i18n.language())
        i18n.set_language('en')
        self.assertEqual(keytest.label('ctrl+alt+v'), 'Ctrl+Alt+V')
        self.assertEqual(keytest.label('super+space'), 'Meta+Space')

    def test_unsafe_keys_are_refused(self):
        for name, why in (('space', 'key.needs_modifier'), ('shift+a', 'key.needs_modifier'),
                          ('ctrl+c', 'key.reserved'), ('ctrl+m', 'key.reserved'), ('ctrl+i', 'key.reserved'),
                          ('ctrl+g', 'key.reserved'), ('ctrl+x', 'key.reserved'), ('ctrl+alt+v', 'key.is_fixed'), ('nonsense', 'key.invalid'),
                          # legacy bytes the same as Ctrl+D, Ctrl+C (Shift dropped) or Alt+Enter, Alt+Tab, Alt+Backspace
                          ('ctrl+shift+d', 'key.reserved'), ('ctrl+shift+c', 'key.reserved'), ('ctrl+alt+m', 'key.reserved'),
                          ('ctrl+alt+i', 'key.reserved'), ('ctrl+alt+j', 'key.reserved'), ('ctrl+alt+h', 'key.reserved'),
                          ('ctrl+shift+alt+m', 'key.reserved'), ('ctrl+alt+c', 'key.reserved'),
                          ('ctrl+alt+d', 'key.reserved'), ('ctrl+shift+alt+v', 'key.reserved')):
            self.assertEqual(hotkey.problem(name), why, name)
        for name in ('super+space', 'ctrl+space', 'ctrl+shift+k', 'alt+d', 'super+k', 'ctrl+alt+k', 'alt+m'):
            self.assertIsNone(hotkey.problem(name), name)

    def test_legacy_bytes(self):
        L = lambda n: hotkey.legacy(*hotkey.parse(n))
        self.assertEqual(L('super+space'), b'\x18@s ')  # measured in Konsole 26.08
        self.assertEqual(L('ctrl+alt+v'), b'\x1b\x16')
        self.assertEqual(L('ctrl+space'), b'\x00')
        self.assertEqual(L('ctrl+super+x'), b'\x18@s\x18')
        for none in ('alt+space', 'alt+d', 'ctrl+shift+d', 'ctrl+1', 'shift+super+a'):
            self.assertIsNone(L(none), none)  # legacy terminals cannot tell these from other input

    def test_setting_missing_empty_or_broken(self):
        self.assertEqual(hotkey.configured({}), 'ctrl+space')
        self.assertIsNone(hotkey.configured({'dictation_key': ''}))
        self.assertEqual(hotkey.configured({'dictation_key': 'super+space'}), 'super+space')
        for broken in ('ctrl+c', 'ctrl+alt+v', ['x'], 3, 'junk'):
            self.assertEqual(hotkey.configured({'dictation_key': broken}), 'ctrl+space', broken)
        self.assertEqual(hotkey.keys({'dictation_key': ''}).names, ('ctrl+alt+v',))

    def test_watcher_follows_the_settings_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.json'
            with patch.object(hotkey, 'SETTINGS', path):
                watcher = hotkey.Watcher()
                self.assertEqual(watcher.key.names, ('ctrl+alt+v', 'ctrl+space'))
                path.write_text('{"dictation_key": "super+space"}')
                self.assertEqual(watcher.check().names, ('ctrl+alt+v', 'super+space'))

    @unittest.skipUnless(shutil.which('node'), 'node not installed')
    def test_harness_accepts_the_same_names(self):
        names = ['alt+ctrl+v', 'Ctrl+V', 'ctrl+f1', '', 'space', 'shift+a']
        keys = [*'abcdefghijklmnopqrstuvwxyz0123456789', 'space']
        names += ['+'.join(mods + (key,)) for n in range(1, 5)  # every name the settings can hold
                  for mods in itertools.combinations(hotkey.MODIFIERS, n) for key in keys]
        script = ("import('./harness.mjs').then(m => console.log(JSON.stringify(" + json.dumps(names) +
                  ".map(n => [m.validKey(n), m.dictationKeys({dictation_key: n})]))))")
        out = subprocess.run(['node', '--input-type=module', '-e', script], cwd=Path(__file__).parent,
                             capture_output=True, text=True, timeout=20, check=True).stdout
        for name, (valid, keys) in zip(names, json.loads(out)):
            self.assertEqual(valid, hotkey.problem(name) is None, name)
            self.assertEqual(keys, list(hotkey.keys({'dictation_key': name}).names), name)
        out = subprocess.run(['node', '--input-type=module', '-e',
                              "import('./harness.mjs').then(m => console.log(JSON.stringify(m.dictationKeys({}))))"],
                             cwd=Path(__file__).parent, capture_output=True, text=True, timeout=20, check=True).stdout
        self.assertEqual(json.loads(out), ['ctrl+alt+v', 'ctrl+space'])

    @unittest.skipUnless(shutil.which('node'), 'node not installed')
    def test_harness_keeps_a_finished_text_it_could_not_insert(self):
        """The fault: an agent session that moved on during a dictation dropped the spoken text."""
        # Pi's extension API: the window answers with a text while the session gains an entry, then stays quiet.
        script = """
            const { registerVoice } = await import('./harness.mjs');
            let command, leaf = 'a1', editor = 'my draft', windows = 0;
            const notices = [];
            const pi = { on() {}, registerShortcut() {}, registerCommand(_, c) { command = c.handler; } };
            const ctx = { mode: 'tui', isIdle: () => true, hasPendingMessages: () => false,
              sessionManager: { getSessionId: () => 's1', getLeafId: () => leaf },
              ui: { getEditorText: () => editor, setEditorText: (t) => { editor = t; },
                notify: (text) => notices.push(text),
                custom: async () => { windows += 1; leaf = 'b2'; return { text: 'Move the meeting to Friday.' }; } } };
            registerVoice(pi, 'pi', () => false, (s) => s);
            await command('', ctx);
            const before = editor;
            await command('', ctx);
            console.log(JSON.stringify({ before, editor, windows }));
        """
        out = subprocess.run(['node', '--input-type=module', '-e', script], cwd=Path(__file__).parent,
                             capture_output=True, text=True, timeout=20, check=True).stdout
        self.assertEqual(json.loads(out), {'before': 'my draft', 'windows': 1,
                                           'editor': 'my draft\n\nMove the meeting to Friday.'})

    def test_harness_keeps_a_finished_text_across_a_new_session(self):
        """Audit finding 8: /new, /resume and /reload load the extension again; the kept text must still arrive."""
        script = """
            const { registerVoice } = await import('./harness.mjs');
            let command, shutdown, editor = '', leaf = 'a1', windows = 0;
            const pi = { on(_, f) { shutdown = f; }, registerShortcut() {},
              registerCommand(_, c) { command = c.handler; } };
            const ctx = { mode: 'tui', isIdle: () => true, hasPendingMessages: () => false,
              sessionManager: { getSessionId: () => 's1', getLeafId: () => leaf },
              ui: { getEditorText: () => editor, setEditorText: (t) => { editor = t; }, notify() {},
                custom: async () => { leaf = 'b2'; windows += 1;
                  return windows === 1 ? { text: 'Move the meeting to Friday.' } : { notice: 'Cancelled.' }; } } };
            registerVoice(pi, 'pi', () => false, (s) => s);
            await command('', ctx);
            shutdown();
            registerVoice(pi, 'pi', () => false, (s) => s);
            await command('', ctx);
            console.log(JSON.stringify(editor));
        """
        out = subprocess.run(['node', '--input-type=module', '-e', script], cwd=Path(__file__).parent,
                             capture_output=True, text=True, timeout=20, check=True).stdout
        self.assertEqual(json.loads(out), 'Move the meeting to Friday.')

    def test_harness_esc_goes_to_the_window_which_decides(self):
        """Audit finding 7: Esc in the Pi terminal no longer ends the window itself; a held key counts once."""
        script = """
            const { registerVoice } = await import('./harness.mjs');
            import { mkdirSync, writeFileSync, chmodSync } from 'node:fs';
            const bin = process.env.HOME + '/.local/bin';
            mkdirSync(bin, { recursive: true });
            writeFileSync(bin + '/whisptastic', '#!/usr/bin/bash\\nread -r line; printf %s "$line" >"$HOME/got"\\n'
              + 'read -r -t 1 more; printf %s "$more" >>"$HOME/got"; exit 1\\n');
            chmodSync(bin + '/whisptastic', 0o700);
            let command; const notices = [];
            const pi = { on() {}, registerShortcut() {}, registerCommand(_, c) { command = c.handler; } };
            const ctx = { mode: 'tui', isIdle: () => true, hasPendingMessages: () => false,
              sessionManager: { getSessionId: () => 's1', getLeafId: () => 'a1' },
              ui: { getEditorText: () => '', setEditorText() {}, notify: (t) => notices.push(t),
                custom: (build) => new Promise((done) => {
                  const view = build(null, null, null, done);
                  view.handleInput('\\x1b');
                  view.handleInput('\\x1b[27;1:2u');
                  view.handleInput('\\x1b[27;1:3u');
                }) } };
            registerVoice(pi, 'pi', (key, name) => name === 'escape' && key.startsWith('\\x1b'), (s) => s);
            await command('', ctx);
            const { readFileSync } = await import('node:fs');
            console.log(JSON.stringify([readFileSync(process.env.HOME + '/got', 'utf8'), notices]));
        """
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home)
        out = subprocess.run(['node', '--input-type=module', '-e', script], cwd=Path(__file__).parent,
                             env={**os.environ, 'HOME': str(home), 'LANG': 'C.UTF-8', 'LC_ALL': 'en_US.UTF-8'},
                             capture_output=True, text=True, timeout=20, check=True).stdout
        self.assertEqual(json.loads(out), ['esc', ['Dictation cancelled.']])


    def test_gnome_accelerators(self):
        self.assertEqual(list(hotkey.gnome_accels("['<Super>space', 'XF86Keyboard']")),
                         [(frozenset({'super'}), 'space'), (frozenset(), 'xf86keyboard')])
        self.assertEqual(list(hotkey.gnome_accels("['<Primary><Alt>t']")), [(frozenset({'ctrl', 'alt'}), 't')])

    def test_only_the_running_desktop_is_asked(self):
        import importlib
        real = importlib.reload(hotkey)  # the module-level stub above replaced desktop_owner
        try:
            with patch.object(real, 'kde_owner', return_value='KRunner') as kde, \
                    patch.object(real, 'gnome_owner', return_value='switch-input-source') as gnome:
                with patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'KDE'}):
                    self.assertEqual(real.desktop_owner('alt+space'), 'KRunner')
                gnome.assert_not_called()
                with patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'ubuntu:GNOME'}):
                    self.assertEqual(real.desktop_owner('super+space'), 'switch-input-source')
                with patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'sway'}):
                    self.assertIsNone(real.desktop_owner('super+space'))
                self.assertEqual(kde.call_count, 1)
        finally:
            real.SETTINGS = voice.SETTINGS
            real.desktop_owner = lambda name: None

    def test_gnome_owner_reads_the_shortcuts_from_gsettings(self):
        # docs/setup.md, dictation key: GNOME switches the input source with Super+Space by default. Real gsettings,
        # with an empty HOME so that the user's own shortcuts do not count.
        import hotkey
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        environment = patch.dict(os.environ, {'HOME': home.name})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('DBUS_SESSION_BUS_ADDRESS', None)  # without the session's dconf the files in HOME count
        probe = ['gsettings', 'list-recursively', 'org.gnome.desktop.wm.keybindings']
        if not shutil.which('gsettings') or subprocess.run(probe, capture_output=True, timeout=10).returncode:
            self.skipTest('GNOME shortcut schemas not installed')
        self.assertEqual(hotkey.gnome_owner(frozenset({'super'}), 'space'), 'switch-input-source')
        self.assertIsNone(hotkey.gnome_owner(frozenset({'ctrl', 'super'}), '9'))

    def test_desktop_names_reach_the_terminal_without_control_characters(self):
        self.assertEqual(hotkey.printable('\x1b]0;x\x07Krunner\u202e\n'), ']0;xKrunner')
        self.assertEqual(hotkey.printable('a' * 200), 'a' * 80)
        self.assertIsNone(hotkey.printable('\x1b\x07'))
        self.assertIsNone(hotkey.printable(None))

    def test_kde_owner_reads_kglobalaccel(self):
        reply = "([('_launch', 'KRunner', 'org.kde.krunner.desktop', 'KRunner', 'default', 'Default Context', [1], [1])],)"
        with patch.object(hotkey, 'run', return_value=reply) as run:
            self.assertEqual(hotkey.kde_owner(frozenset({'alt'}), 'space'), 'KRunner')
        self.assertIn('([134217760],)', run.call_args[0][0])  # Qt: Alt 0x08000000 + Space 0x20
        with patch.object(hotkey, 'run', return_value='(@a(ssssssaiai) [],)'):
            self.assertFalse(hotkey.kde_owner(frozenset({'super'}), 'space'))


class ExtraKeyFilterTests(unittest.TestCase):
    """The extra dictation key next to Ctrl+Alt+V: Ctrl+Space by default, Ctrl+X and pastes stay untouched."""

    feed = staticmethod(feed)

    def filter(self, *names):
        return relay.KeyFilter(hotkey.Key(('ctrl+alt+v',) + names))

    def test_meta_space_in_all_encodings(self):
        for key in (b'\x18@s ', b'\x1b[32;9u', b'\x1b[32;9:1u', b'\x1b[32;73u', b'\x1b[27;9;32~'):
            self.assertEqual(self.feed(self.filter('super+space'), b'a' + key + b'b'), (b'ab', 1), key)
        self.assertEqual(self.feed(self.filter('super+space'), b'\x1b\x16'), (b'', 1))  # fixed key stays

    def test_konsole_prefix_split_over_reads(self):
        for chunks in ((b'\x18', b'@s '), (b'\x18@', b's '), (b'\x18@s', b' ')):
            self.assertEqual(self.feed(self.filter('super+space'), *chunks), (b'', 1), chunks)

    def test_ctrl_x_and_other_super_keys_pass(self):
        for other in (b'\x18', b'\x18\x0b', b'\x18\r', b'\x18\x05', b'\x18@sk', b'\x18@', b'x\x18y', b' ',
                      b'\x1b[32;5u', b'\x1b[107;9u'):
            self.assertEqual(self.feed(self.filter('super+space'), other), (other, 0), other)

    def test_held_ctrl_x_goes_out_after_the_deadline(self):
        keys = self.filter('super+space')
        self.assertEqual(keys.feed(b'\x18'), (b'', 0))
        self.assertIsNotNone(keys.deadline())
        self.assertEqual(keys.flush(), b'\x18')

    def test_paste_keeps_the_prefix(self):
        paste = b'\x1b[200~\x18@s \x1b[32;9u\x1b[201~'
        self.assertEqual(self.feed(self.filter('super+space'), paste), (paste, 0))

    def test_ctrl_space_and_kitty_only_keys(self):
        self.assertEqual(self.feed(self.filter('ctrl+space'), b'a\x00b'), (b'ab', 1))
        keys = self.filter('alt+d')
        self.assertEqual(self.feed(keys, b'\x1bd'), (b'\x1bd', 0))  # legacy Alt+D stays the shell's
        self.assertEqual(self.feed(keys, b'\x1b[100;3u'), (b'', 1))

    def test_latin_layouts_with_moved_letters_keep_their_own_key(self):
        keys = self.filter('super+y')
        self.assertEqual(self.feed(keys, b'\x1b[122::121;9u'), (b'\x1b[122::121;9u', 0))  # QWERTZ Super+Z
        self.assertEqual(self.feed(keys, b'\x1b[121::122;9u'), (b'', 1))  # QWERTZ Super+Y
        self.assertEqual(self.feed(keys, b'\x1b[1091::121;9u'), (b'', 1))  # Cyrillic: the base key counts

    def test_a_new_held_sequence_gets_its_own_wait(self):
        keys = self.filter('super+space')
        keys.feed(b'\x1b')
        keys.held_since -= 0.02
        keys.feed(b'[A\x1b')
        self.assertGreater(keys.deadline() - time.monotonic(), relay.ESCAPE_WAIT - 0.005)
        keys.feed(b'[')  # continuation of the same sequence: same deadline
        self.assertLess(keys.deadline() - time.monotonic(), relay.ESCAPE_WAIT)

    def test_without_extra_key_meta_space_is_typed(self):
        self.assertEqual(self.feed(self.filter(), b'\x18@s '), (b'\x18@s ', 0))


@needs_screen
class KeyTestTests(unittest.TestCase):
    """whisptastic --key-test and the relay's notice: which layer keeps a key from arriving, and what helps."""

    def test_approved_handover_names_a_key_that_can_arrive_without_the_protocol(self):
        import keytest
        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory) / 'settings.json'
            with patch.object(hotkey, 'SETTINGS', settings):
                for configured, expected in (('ctrl+space', 'Strg+Leertaste'),
                                             ('super+space', 'Strg+Alt+V'),
                                             ('alt+d', 'Strg+Alt+V'), ('', 'Strg+Alt+V')):
                    with self.subTest(configured=configured):
                        settings.write_text(json.dumps({'dictation_key': configured}), encoding='utf-8')
                        self.assertEqual(keytest.dictation_keys(), expected)
                        self.assertEqual(keytest.dictation_keys(brackets=True), f'[{expected}]')

    def test_plain_terminal_modes_skip_or_report_the_configured_key(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        settings = base / '.config/whisptastic/settings.json'
        settings.parent.mkdir(parents=True)
        settings.write_text('{"ui_language":"en"}')
        env = {'HOME': str(base), 'PATH': '/usr/bin', 'TERM': 'dumb'}
        script = 'import sys, keytest; sys.exit(keytest.main())'
        term = PtyTerminal(self, [sys.executable, '-B', '-c', script], env)
        self.assertTrue(term.read(b'Run whisptastic --key-test in a normal terminal.'))
        self.assertEqual(term.proc.wait(timeout=5), 2)
        self.assertIn(b'[Ctrl+Space] not checked', term.seen)
        self.assertNotIn(b'\x1b', term.seen)
        env['TERM'] = 'xterm-256color'
        pipe = subprocess.run([sys.executable, '-B', '-c', script], env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=5)
        self.assertEqual(pipe.returncode, 2)
        self.assertIn(b'Run whisptastic --key-test in the terminal you dictate in.', pipe.stderr)
        self.assertNotIn(b'\x1b', pipe.stdout + pipe.stderr)

    def read_until(self, fd, until, seen=b'', answer=False):
        answered = False
        end = time.monotonic() + 5
        while until not in seen and time.monotonic() < end:
            if select.select([fd], [], [], max(0, end - time.monotonic()))[0]:
                seen += os.read(fd, 4096)
                if answer and not answered and b'\x1b[?u\x1b[c' in seen:
                    os.write(fd, b'\x1b[?0u\x1b[?62c')
                    answered = True
        return seen

    def test_keyboard_mode_and_terminal_are_restored_after_interruption(self):
        """The interactive plain-terminal requirement includes cleanup after interruption."""
        import termios
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        env = {'HOME': str(base), 'PATH': '/usr/bin', 'TERM': 'xterm-256color', 'NO_COLOR': '1'}
        programs = (
            ('keytest', 'import keytest; keytest.run_test("ctrl+space")'),
            ('installer', f'import opencheck; from pathlib import Path; opencheck.standin("key", Path({str(base)!r}), "Press")'),
        )
        for program, script in programs:
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                with self.subTest(program=program, signal=sig):
                    master, slave = os.openpty()
                    before = termios.tcgetattr(slave)
                    child = 'import signal; signal.signal(signal.SIGINT, signal.default_int_handler); ' + script
                    proc = subprocess.Popen([sys.executable, '-B', '-c', child], env=env, stdin=slave,
                                            stdout=slave, stderr=slave, start_new_session=True)
                    try:
                        seen = self.read_until(master, b'\x1b[>1u', answer=(program == 'keytest'))
                        self.assertIn(b'\x1b[>1u', seen)
                        proc.send_signal(sig)
                        seen = self.read_until(master, b'\x1b[<u', seen)
                        self.assertIn(b'\x1b[<u', seen)
                        proc.wait(timeout=5)
                        self.assertEqual(termios.tcgetattr(slave), before)
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                            proc.wait()
                        os.close(master)
                        os.close(slave)

    def test_signal_on_another_thread_wakes_the_key_test(self):
        """Interruption must restore the terminal when another thread receives the signal."""
        import termios
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        env = {'HOME': str(base), 'PATH': '/usr/bin', 'TERM': 'xterm-256color', 'NO_COLOR': '1'}
        script = '''import signal, threading
import keytest
# The helper must inherit an unblocked SIGTERM so it, not the waiting main thread, receives it.
threading.Thread(target=threading.Event().wait, daemon=True).start()
signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
keytest.run_test("ctrl+space")
'''
        master, slave = os.openpty()
        before = termios.tcgetattr(slave)
        proc = subprocess.Popen([sys.executable, '-B', '-c', script], env=env, stdin=slave,
                                stdout=slave, stderr=slave, start_new_session=True)
        try:
            seen = self.read_until(master, b'\x1b[>1u', answer=True)
            seen = self.read_until(master, b'\r\n', seen)  # both, whichever the terminal gets first
            self.assertIn(b'\x1b[>1u', seen)
            self.assertIn(b'\r\n', seen)
            proc.send_signal(signal.SIGTERM)
            seen = self.read_until(master, b'\x1b[<u', seen)
            self.assertIn(b'\x1b[<u', seen)
            self.assertNotEqual(proc.wait(timeout=5), 0)
            self.assertEqual(termios.tcgetattr(slave), before)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            os.close(master)
            os.close(slave)

    def test_approved_key_blocks_follow_terminal_colour_settings(self):
        """The approved key plan shows keys as colour blocks, and in brackets where the terminal has no colour."""
        import pty
        script = 'import keytest; print(keytest.key_blocks("Press Ctrl+Space"))'
        env = dict(os.environ, TERM='xterm-256color')
        env.pop('NO_COLOR', None)
        pipe = subprocess.run([sys.executable, '-B', '-c', script], env=env, capture_output=True, check=True)
        self.assertEqual(pipe.stdout, b'Press [Ctrl+Space]\n')
        for overrides, expected in (({}, b'Press \x1b[1;7m Ctrl+Space \x1b[0m\r\n'),
                                    ({'NO_COLOR': '1'}, b'Press [Ctrl+Space]\r\n'),
                                    ({'NO_COLOR': ''}, b'Press \x1b[1;7m Ctrl+Space \x1b[0m\r\n'),
                                    ({'TERM': 'dumb'}, b'Press [Ctrl+Space]\r\n')):
            with self.subTest(overrides=overrides):
                term = PtyTerminal(self, [sys.executable, '-B', '-c', script], {**env, **overrides})
                term.read(seconds=30)  # to the end of the output: the terminal may hand over one line in two reads
                self.assertEqual(term.proc.wait(timeout=5), 0)
                self.assertEqual(term.seen, expected)

    def test_terminals_and_multiplexers_from_their_own_variables(self):
        import keytest
        cases = (
            ({'KONSOLE_VERSION': '260803'}, ('konsole', [])),
            ({'TERM_PROGRAM': 'WezTerm', 'WEZTERM_PANE': '0'}, ('wezterm', [])),
            ({'TERM': 'xterm-kitty', 'KITTY_WINDOW_ID': '1'}, ('kitty', [])),
            ({'TERM': 'foot'}, ('foot', [])),
            ({'TERM': 'xterm-256color', 'VTE_VERSION': '8002'}, ('vte', [])),
            ({'TERM': 'xterm-256color'}, (None, [])),
            ({'WEZTERM_PANE': '3', 'HERDR_ENV': '1', 'TERM_PROGRAM': 'herdr'}, ('wezterm', ['herdr'])),
            ({'VTE_VERSION': '8002', 'TMUX': '/tmp/tmux-1000/default,1,0'}, ('vte', ['tmux'])),
            ({'ZELLIJ': '0', 'STY': '1.pts'}, (None, ['zellij', 'screen'])),
        )
        cases += (
            # a terminal started from another one inherits its window variables: the overwritten ones count
            ({'TERM_PROGRAM': 'vscode', 'KITTY_WINDOW_ID': '1'}, ('vscode', [])),
            ({'TERM': 'foot', 'KITTY_WINDOW_ID': '1'}, ('foot', [])),
            ({'KONSOLE_VERSION': '260803', 'TERM': 'xterm-kitty'}, ('kitty', [])),
            ({'KONSOLE_VERSION': '260803', 'VTE_VERSION': '8002'}, (None, [])),  # cannot be told
            ({'TERM_PROGRAM': 'tmux', 'TMUX': 'x', 'TERM': 'tmux-256color', 'GHOSTTY_RESOURCES_DIR': '/g'},
             ('ghostty', ['tmux'])),
            ({'TERM_PROGRAM': 'kgx', 'VTE_VERSION': '8002'}, ('vte', [])),
            ({'TERMINAL_NAME': 'contour'}, ('contour', [])),
        )
        for env, want in cases:
            self.assertEqual(keytest.detect(env), want, env)
        self.assertEqual(keytest.fingerprint({'VTE_VERSION': '1', 'TMUX': 'x'}), 'vte+tmux')

    def test_which_keys_need_the_protocol(self):
        import keytest
        for name in ('super+space', 'ctrl+super+x', 'alt+d', 'ctrl+shift+d'):
            self.assertTrue(keytest.needs_protocol(name), name)
        for name in ('ctrl+space', 'ctrl+alt+v', 'ctrl+k', 'junk'):
            self.assertFalse(keytest.needs_protocol(name), name)

    def feed(self, watch, out=(), into=()):
        for chunk in out:
            watch.agent_output(chunk)
        return [watch.terminal_input(chunk) for chunk in into]

    def test_watch_reads_the_answer_to_the_agents_question(self):
        import keytest
        W = keytest.ProtocolWatch
        self.assertEqual(self.feed(W(), [b'x\x1b[?u\x1b[c'], [b'\x1b[?0u\x1b[?62;22c']), ['supported'])
        self.assertEqual(self.feed(W(), [b'\x1b[?u\x1b[c'], [b'\x1b[?65;1;9c']), ['unsupported'])
        # split over reads in both directions
        self.assertEqual(self.feed(W(), [b'ab\x1b[', b'?u'], [b'\x1b[?6', b'2c']), [None, 'unsupported'])
        self.assertEqual(self.feed(W(), [b'\x1b[?u'], [b'\x1b[?1', b'u\x1b[?62c']), [None, 'supported'])
        # no question, no verdict; typing before the answer changes nothing; one verdict only
        self.assertEqual(self.feed(W(), [b'hello'], [b'\x1b[?62c']), [None])
        self.assertEqual(self.feed(W(), [b'\x1b[?u'], [b'abc', b'\x1b[?62c', b'\x1b[?62c']),
                         [None, 'unsupported', None])
        # a second question after the verdict gets no second one
        watch = W()
        self.assertEqual(self.feed(watch, [b'\x1b[?u\x1b[c'], [b'\x1b[?62c']), ['unsupported'])
        self.assertEqual(self.feed(watch, [b'\x1b[?u\x1b[c'], [b'\x1b[?0u\x1b[?62c']), [None])
        # an earlier DA1 question is answered first: that answer does not decide
        self.assertEqual(self.feed(W(), [b'\x1b[c', b'\x1b[?u\x1b[c'], [b'\x1b[?62c', b'\x1b[?1u\x1b[?62c']),
                         [None, 'supported'])
        self.assertEqual(self.feed(W(), [b'\x1b[c', b'\x1b[?u\x1b[c'], [b'\x1b[?62c', b'\x1b[?62c']),
                         [None, 'unsupported'])
        # a long DA1 answer split over reads
        long = b'\x1b[?' + b';'.join(b'%d' % n for n in range(40)) + b'c'
        self.assertEqual(self.feed(W(), [b'\x1b[?u\x1b[c'], [long[:70], long[70:]]), [None, 'unsupported'])

    def test_notice_once_per_terminal_in_a_private_file(self):
        import keytest
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        path = base / 'state/whisptastic/key-notice'
        self.assertFalse(keytest.already_told('vte', path))
        self.assertTrue(keytest.already_told('vte', path))
        self.assertFalse(keytest.already_told('vte+tmux', path))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        for n in range(70):
            keytest.already_told(f't{n}', path)
        self.assertLessEqual(len(path.read_text().split()), 64)  # never grows without end
        link = base / 'link'
        link.symlink_to(base / 'elsewhere')
        self.assertTrue(keytest.already_told('vte', link))  # a planted symlink: no notice, nothing written
        self.assertFalse((base / 'elsewhere').exists())

    def test_relay_notifies_only_for_keys_that_need_the_protocol(self):
        r = relay.Relay('Test', ['/bin/true'])
        for extra, told, want in (('super+space', False, 1), ('super+space', True, 0), ('ctrl+space', False, 0),
                                  (None, False, 0)):
            r.protocol = __import__('keytest').ProtocolWatch()
            r.protocol.agent_output(b'\x1b[?u')
            with patch.object(relay, 'notify') as notify, patch('hotkey.configured', return_value=extra), \
                    patch('keytest.already_told', return_value=told):
                r.check_protocol(b'\x1b[?62;22c')
            self.assertEqual(notify.call_count, want, (extra, told))
            if want:
                self.assertIn('[Meta+Leertaste]', notify.call_args[0][0])
                self.assertIn('--key-test', notify.call_args[0][0])

    def test_shown_input_never_carries_control_characters(self):
        import keytest
        self.assertEqual(keytest.shown(b'\x1b]0;evil\x07\x1b[2J'), '\\x1b]0;evil\\x07\\x1b[2J')
        self.assertNotIn('\x1b', keytest.shown(bytes(range(256))))
        self.assertEqual(keytest.shown(b' '), 'ein Leerzeichen')

    def test_advice_has_a_text_for_every_terminal_multiplexer_and_outcome(self):
        import keytest
        terminals = list(keytest.TERMINALS) + [None]
        muxes = [name for name, _ in keytest.MULTIPLEXERS]
        for lang in i18n.LANGUAGES:
            i18n.set_language(lang)
            try:
                for term in terminals:
                    for outcome in ('plain', 'nothing', 'no_protocol'):
                        lines = keytest.advice(outcome, term, muxes, 'super+space', owner='KRunner' if term else None)
                        self.assertTrue(all(line.strip() for line in lines), (lang, term, outcome))
                        self.assertTrue(any('Ctrl+Alt+V' in line or 'Strg+Alt+V' in line for line in lines))
                    self.assertTrue(keytest.t(f'keytest.name.{term or "unknown"}'))
                for mux in muxes:
                    self.assertTrue(keytest.t(f'keytest.name.{mux}'))
                self.assertEqual(len(keytest.advice('ok', 'vte', [], 'super+space')), 1)
                for outcome in ('plain', 'no_protocol', 'nothing'):
                    lines = ' '.join(keytest.advice(outcome, 'vte', ['tmux'], 'alt+d'))
                    self.assertNotIn('Meta', lines, (lang, outcome))  # other keys get no Meta advice
                    self.assertIn('Alt+D', lines)
                self.assertNotIn('KRunner', ' '.join(keytest.advice('plain', 'konsole', [], 'super+space', 'KRunner')))
                self.assertIn('KRunner', ' '.join(keytest.advice('nothing', 'konsole', [], 'super+space', 'KRunner')))
                self.assertEqual(len(keytest.advice('aborted', 'vte', [], 'super+space')), 1)
                hidden = keytest.advice('plain', None, ['herdr'], 'super+space')
                self.assertTrue(any('Herdr' in line and i18n.t('keytest.term.hidden', mux='Herdr') == line for line in hidden), hidden)
            finally:
                i18n.set_language('de')

    def test_approved_inline_keys_are_styled_widgets_in_both_languages(self):
        import ctypes
        accessible_label = ctypes.CDLL('libgtk-4.so.1').gtk_test_accessible_check_property
        accessible_label.argtypes = [ctypes.c_void_p, ctypes.c_int]
        accessible_label.restype = ctypes.c_char_p
        self.addCleanup(i18n.set_language, 'de')
        for lang, expected in (('en', 'Ctrl+Alt+V'), ('de', 'Strg+Alt+V')):
            with self.subTest(lang=lang):
                i18n.set_language(lang)
                text = i18n.t('info.key.note')
                widget = voice.KeyText(text, 'voice-detail')
                def visible_keys(parent):
                    child = parent.get_first_child()
                    while child is not None:
                        if child.has_css_class('voice-key') and child.get_opacity() > 0:
                            yield child.get_text()
                        yield from visible_keys(child)
                        child = child.get_next_sibling()
                self.assertEqual(list(visible_keys(widget)), [expected])
                self.assertEqual(widget.get_text(), text)
                close_text = i18n.t('warn.close', length='00:45')
                close_detail = voice.KeyText(close_text, 'voice-detail')
                self.assertEqual(list(visible_keys(close_detail)), ['Esc', '×'])
                self.assertEqual(close_detail.get_text(), close_text)
                # clean-interface plan: framed keys beside both discard questions, and a framed × also at a line's end
                reset = voice.KeyText(i18n.t('warn.reset', length='00:45'), 'voice-detail')
                self.assertEqual(list(visible_keys(reset)), ['⌫'])
                waiting = voice.KeyText(i18n.t('window.waiting.busy'), 'voice-detail')
                self.assertEqual(list(visible_keys(waiting)), ['×'])
                self.assertIsNone(accessible_label(hash(widget), int(voice.Gtk.AccessibleProperty.LABEL),
                                                   ctypes.c_char_p(text.encode())))
                widget.set_text('Press Ctrl+Space')
                self.assertIsNone(accessible_label(hash(widget), int(voice.Gtk.AccessibleProperty.LABEL),
                                                   ctypes.c_char_p(b'Press Ctrl+Space')))
                for message, german in (('row.right_ctrl', 'rechter Strg'), ('key.right_ctrl', 'Rechte Strg')):
                    heading = voice.KeyText(i18n.t(message))
                    self.assertEqual(list(visible_keys(heading)), ['Right Ctrl' if lang == 'en' else german])

    def test_approved_ctrl_space_advice_names_input_methods_not_vte_or_tmux_limits(self):
        import keytest
        self.addCleanup(i18n.set_language, 'de')
        for lang in i18n.LANGUAGES:
            with self.subTest(lang=lang):
                i18n.set_language(lang)
                lines = keytest.advice(keytest.KeyTestOutcome.NOTHING, 'vte', ['tmux'], 'ctrl+space')
                self.assertIn('Fcitx 5', ' '.join(lines))
                self.assertFalse(any('VTE' in line or 'tmux' in line for line in lines), lines)

    def test_interactive_test_on_a_pseudo_terminal(self):
        """The real test program: a terminal with the protocol, one without, and one where nothing arrives."""
        here = Path(__file__).resolve().parent
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        (base / '.config/whisptastic').mkdir(parents=True)
        (base / '.config/whisptastic/settings.json').write_text('{"ui_language": "en"}')
        script = f"""import sys
sys.path.insert(0, {str(here)!r})
import keytest, hotkey
hotkey.desktop_owner = lambda name: None
keytest.KEY_WAIT = 1.5
sys.exit(keytest.main())
"""
        for reply, key, want_code, want_text in (
                (b'\x1b[?0u\x1b[?62c', b'\x1b[32;5u', 0, b'works here'),
                (b'\x1b[?62c', b' ', 1, b'a space'),
                (b'\x1b[?0u\x1b[?62c', None, 1, b'did not arrive'),
                (b'\x1b[?0u\x1b[?62c', b'q', 130, b'Test ended.'),
                (None, b'\x1b[?0u\x1b[?62c\x1b[32;5u', 0, b'works here')):  # a slow terminal: answer after the wait
            env = {'HOME': str(base), 'PATH': '/usr/bin', 'TERM': 'xterm-256color', 'VTE_VERSION': '8002'}
            fd, slave = os.openpty()
            proc = subprocess.Popen(['/usr/bin/python3', '-EsB', '-c', script], env=env, stdin=slave,
                                    stdout=slave, stderr=slave, start_new_session=True)
            os.close(slave)
            seen = b''

            def read(until, seconds=3.0, times=1):
                nonlocal seen
                end = time.monotonic() + seconds
                while seen.count(until) < times and time.monotonic() < end:
                    if select.select([fd], [], [], 0.05)[0]:
                        try:
                            seen += os.read(fd, 4096)
                        except OSError:
                            return
            read(b'\x1b[c')
            self.assertIn(b'\x1b[?u\x1b[c', seen)
            if reply:
                os.write(fd, reply)
            read(b'Space')
            if key:
                os.write(fd, key)
            if key != b'q':  # the Right Ctrl part asks next: a terminal without the protocol ends it at once
                read(b'\x1b[?u\x1b[c', 10.0, times=2)
                if seen.count(b'\x1b[?u\x1b[c') == 2:  # an early answer would be taken for a key
                    os.write(fd, b'\x1b[?62c')
            read(b'\x00never', 4.0)
            code = proc.wait(timeout=10)
            os.close(fd)
            self.assertEqual(code, want_code, seen)
            self.assertIn(want_text, seen)
            self.assertEqual(b'\x1b[<u' in seen, b'\x1b[>1u' in seen)  # switched off again exactly when on
            self.assertNotIn(b'Arrived: \\x1b[?', seen)  # a late answer is no key press


class RelayGuardTests(unittest.TestCase):
    """The relay never presses Ctrl+G into the user's own editor and follows the agent's bracketed paste mode."""

    def setUp(self):
        import bridge
        self.relay = relay
        # tmpfs, which a child process demands of its runtime folder and /tmp need not be
        self.runtime = Path(private_env(self, private_runtime(self))['XDG_RUNTIME_DIR'])
        self.daemon = start_daemon(self, self.runtime)
        self.r = self.relay.Relay('Test', ['/bin/true'])
        os.environ['WHISPTASTIC_RELAY'] = self.r.relay_id
        self.addCleanup(os.environ.pop, 'WHISPTASTIC_RELAY', None)

    def open_own_editor(self):
        """What the user's editor tells the daemon (bridge.register_editor)."""
        import bridge
        self.assertTrue(bridge.register_editor())
        link = bridge._editing.pop()
        self.addCleanup(link.close)
        return link

    def close_own_editor(self, link):
        link.close()
        for _ in range(10000):
            if not self.daemon.boxes.get(self.r.relay_id) or not self.daemon.boxes[self.r.relay_id].editing:
                return
            time.sleep(0.001)
        self.fail('the daemon did not notice the editor closing')

    def test_approved_extra_key_passes_to_own_editor_but_fixed_key_opens_dictation(self):
        self.open_own_editor()
        with patch.object(self.r.watcher, 'check', return_value=hotkey.keys({})), \
             patch.object(self.r, 'pressed') as pressed:
            self.r.user_input(b'\x00')
            self.assertEqual(bytes(self.r.to_agent), b'\x00')
            pressed.assert_not_called()
            self.r.user_input(b'\x1b\x16')
            pressed.assert_called_once()
            self.assertEqual(bytes(self.r.to_agent), b'\x00')

    def test_text_waits_while_the_users_editor_is_open(self):
        self.r.box.put(b'Hallo')
        link = self.open_own_editor()
        with patch.object(self.relay, 'notify') as notify:
            self.r.deliver()
            self.assertEqual(bytes(self.r.to_agent), b'')  # no Ctrl+G into nano
            self.assertTrue(self.r.waiting)
            notify.assert_called_once()
            self.r.check_delivery()
            self.assertEqual(bytes(self.r.to_agent), b'')
            self.close_own_editor(link)
            self.r.check_delivery()
        self.assertEqual(bytes(self.r.to_agent), b'\x07')
        self.assertIsNone(self.r.waiting)

    def test_editor_that_never_lets_go_gives_up_and_keeps_the_text(self):
        self.r.box.put(b'Hallo')
        self.open_own_editor()
        with patch.object(self.relay, 'notify') as notify:
            self.r.deliver()
            self.r.waiting_until = time.monotonic() - 1
            self.r.check_delivery()
        self.assertIsNone(self.r.waiting)
        state, age = self.r.box.look()
        self.assertEqual(state, 'held')  # offered again on the next key
        self.assertLess(age, self.relay.KEEP_SECONDS)  # and still fresh for that
        self.assertEqual(notify.call_count, 2)

    def test_user_editor_runs_as_a_child_that_holds_the_lock(self):
        """The real thing: the editor (a shell script here) runs, the daemon knows of it exactly while it runs, and a
        daemon the editor leaves behind does not inherit the connection."""
        flag = self.runtime / 'editor-running'
        script = self.runtime / 'ed.sh'
        daemon = self.runtime / 'daemon.pid'
        release = self.runtime / 'editor-may-end'
        script.write_text(f'#!/bin/sh\nsleep 30 </dev/null >/dev/null 2>&1 &\necho $! > {daemon}\ntouch {flag}\n'
                          f'for _ in $(seq 500); do [ -e {release} ] && break; sleep 0.01; done\nexit 3\n')
        script.chmod(0o700)
        env = dict(os.environ, WHISPTASTIC_USER_EDITOR=str(script), XDG_RUNTIME_DIR=str(self.runtime))
        proc = subprocess.Popen([sys.executable, '-B', '-c', 'import bridge; bridge.user_editor(["x"], ())'],
                                cwd=Path(__file__).resolve().parent, env=env)
        end = time.monotonic() + 3
        while not flag.exists() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(self.r.editor_open())
        release.touch()
        self.assertEqual(proc.wait(), 3)  # the editor's exit status passes through
        end = time.monotonic() + 3
        while self.r.editor_open() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertFalse(self.r.editor_open())  # the left-behind sleep has no copy of the connection
        os.kill(int(daemon.read_text()), signal.SIGTERM)  # only the daemon this test started

    def test_the_text_of_a_killed_relay_goes_with_the_next_cleanup(self):
        """docs/security.md: the waiting text of a killed relay is deleted as soon as the relay is gone."""
        code = ('import time, relay; '
                'r = relay.Relay("Test", ["/bin/true"]); r.deliver = lambda: None; '
                'r.results.put((b"The purple elephant.", None, type("W", (), {"child": None})())); '
                'r.handle_results(); print(r.relay_id, flush=True); time.sleep(60)')
        env = dict(os.environ, XDG_RUNTIME_DIR=str(self.runtime))
        proc = subprocess.Popen([sys.executable, '-B', '-c', code], stdout=subprocess.PIPE, text=True, env=env,
                                cwd=Path(__file__).resolve().parent)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        relay_id = proc.stdout.readline().strip()
        self.assertEqual(self.daemon.boxes[relay_id].text, 'The purple elephant.')  # it may still deliver it
        proc.kill()
        proc.wait()
        for _ in range(10000):
            if relay_id not in self.daemon.boxes:
                break
            time.sleep(0.001)
        self.assertNotIn(relay_id, self.daemon.boxes)

    def test_paste_marker_counts_only_with_bracketed_paste_on(self):
        keys = self.r.keys
        keys.block_enter = True
        self.assertEqual(keys.feed(b'\x1b[200~abc\r'), (b'\x1b[200~abc', 0))  # off: no paste mode, Enter dropped
        self.assertFalse(keys.paste)
        self.r.follow_paste_mode(b'x\x1b[?1004;2004h')
        self.assertEqual(keys.feed(b'\x1b[200~a\rb\x1b[201~'), (b'\x1b[200~a\rb\x1b[201~', 0))
        keys.feed(b'\x1b[200~unfinished')
        self.r.follow_paste_mode(b'\x1b[?20')
        self.r.follow_paste_mode(b'04l')  # split over reads
        self.assertFalse(keys.paste)
        self.assertEqual(keys.feed(b'\r'), (b'', 0))

    def test_split_keypad_enter_is_held_while_dictating(self):
        keys = self.r.keys
        keys.block_enter = True
        out, _ = keys.feed(b'\x1bO')
        out2, _ = keys.feed(b'M')
        self.assertEqual(out + out2, b'')

class RelayEndToEndTests(unittest.TestCase):
    """The real relay on a pseudo terminal: key taken, Whisptastic (fake) asked, Ctrl+G sent, text handed over."""

    def test_dictation_key_reaches_whisptastic_and_the_text_the_agent(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        (base / '.local/bin').mkdir(parents=True)
        fake = base / '.local/bin/whisptastic'
        fake.write_text('#!/bin/sh\ncat >/dev/null &\nprintf \'{"version":1,"text":"Hallo Relay"}\'\n')
        fake.chmod(0o755)
        log = base / 'agent.log'
        agent = base / 'agent.py'
        here = Path(__file__).resolve().parent
        agent.write_text(f'''import os, sys, tty
sys.path.insert(0, {str(here)!r})
import bridge
tty.setraw(0)
os.write(1, b'{{ready}}')
seen = b''
while True:
    b = os.read(0, 1)
    if not b or b == b'q':
        break
    seen += b
    if b == b'\\x07':
        seen += b'[' + (bridge.take_pending() or b'NONE') + b']'
    os.write(1, b'{{%02x}}' % b[0])
open({str(log)!r}, 'wb').write(seen)
sys.exit(7)
''')
        term = PtyTerminal(self, ['/usr/bin/python3', '-EsB', str(here / 'relay.py'), 'Codex', '--',
                                  '/usr/bin/python3', str(agent)], private_env(self, base))
        self.assertTrue(term.read(b'{ready}', seconds=10))
        os.write(term.fd, b'ab\x1b\x16')
        self.assertTrue(term.read(b'{07}', seconds=10))  # the dictation arrived
        os.write(term.fd, b'\x07cdq')  # the user's own Ctrl+G: nothing pending any more
        term.read(seconds=10)  # to the end of the output
        code = term.proc.wait(timeout=10)
        self.assertEqual(log.read_bytes(), b'ab\x07[Hallo Relay]\x07[NONE]cd')
        self.assertEqual(code, 7)  # the agent's exit code passes through

    def test_only_a_signal_resets_terminal_modes(self):
        """Release review: exit 143 and death by SIGTERM have the same shell status, not the same cleanup."""
        with tempfile.TemporaryDirectory() as home:
            env = private_env(self, Path(home))
            command = [sys.executable, '-EsB', str(Path(__file__).with_name('relay.py')), 'Test', '--', sys.executable, '-c']
            for script, reset in [('import signal; signal.raise_signal(signal.SIGTERM)', True),
                                  ('raise SystemExit(143)', False)]:
                with self.subTest(script):
                    screen = bytearray()
                    self.assertEqual(run_on_terminal(command + [script], env, screen=screen), 143)
                    self.assertEqual(b'\x1b[?1049l' in screen, reset)

    def test_error_output_sent_to_a_file_stays_there(self):
        """`claude 2>file` behind the relay. With error output on the terminal the agent gets one there."""
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        here = Path(__file__).resolve().parent
        agent = base / 'agent.py'
        agent.write_text('import os, sys\n'
                         'open(sys.argv[1], "w").write(repr([os.isatty(fd) for fd in (0, 1, 2)]))\n'
                         'os.write(2, b"oops\\n")\n')
        seen, errors = base / 'seen', base / 'errors'
        relay = ['/usr/bin/python3', '-EsB', str(here / 'relay.py'), 'Test', '--', '/usr/bin/python3', str(agent), str(seen)]
        env = private_env(self, base)
        command = f'exec {shlex.join(relay)} 2>{shlex.quote(str(errors))}'
        self.assertEqual(run_on_terminal(['sh', '-c', command], env), 0)
        self.assertEqual((seen.read_text(), errors.read_text()), ('[True, True, False]', 'oops\n'))
        self.assertEqual(run_on_terminal(relay, env), 0)
        self.assertEqual(seen.read_text(), '[True, True, True]')
        # /dev/tty names the same terminal: written around the relay, the lines would lose their carriage returns.
        screen = bytearray()
        command = f'exec {shlex.join(relay)} 2>/dev/tty'
        self.assertEqual(run_on_terminal(['sh', '-c', command], env, screen=screen), 0)
        self.assertIn(b'oops\r\n', screen)
        # Closed: a descriptor the relay opens for itself takes its number, and must not be mistaken for a redirection.
        screen.clear()
        self.assertEqual(run_on_terminal(['sh', '-c', f'exec {shlex.join(relay)} 2>&-'], env, screen=screen), 0)
        self.assertEqual(seen.read_text(), '[True, True, True]')
        self.assertIn(b'oops\r\n', screen)
        other, other_end = os.openpty()
        self.addCleanup(os.close, other)
        self.addCleanup(os.close, other_end)
        command = f'exec {shlex.join(relay)} 2>{os.ttyname(other_end)}'
        self.assertEqual(run_on_terminal(['sh', '-c', command], env), 0)
        self.assertTrue(select.select([other], [], [], 10)[0], 'nothing reached the other terminal')
        self.assertEqual(os.read(other, 100), b'oops\r\n')

    def test_a_file_that_took_the_number_of_closed_error_output_is_no_redirection(self):
        program = ('import os, relay\n'
                   'if os.path.exists("/proc/self/fd/2"): os.close(2)\n'
                   'assert os.open(os.devnull, os.O_RDWR) == 2\n'
                   'print(relay.errors_elsewhere())\n')
        command = shlex.join([sys.executable, '-B', '-c', program])
        for redirection, elsewhere in (('2>&-', 'False\n'), ('2>/dev/null', 'True\n')):
            with self.subTest(redirection):
                answer = subprocess.run(['sh', '-c', f'exec {command} {redirection}'], stdout=subprocess.PIPE,
                                        text=True, cwd=Path(__file__).resolve().parent)
                self.assertEqual(answer.stdout, elsewhere)

    def test_meta_space_from_konsole_and_a_key_change_while_running(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        (base / '.local/bin').mkdir(parents=True)
        (base / '.config/whisptastic').mkdir(parents=True)
        (base / '.config/whisptastic/settings.json').write_text('{"dictation_key":"super+space"}')
        fake = base / '.local/bin/whisptastic'
        fake.write_text('#!/bin/sh\ncat >/dev/null &\nprintf \'{"version":1,"text":"Hallo Meta"}\'\n')
        fake.chmod(0o755)
        log = base / 'agent.log'
        agent = base / 'agent.py'
        here = Path(__file__).resolve().parent
        agent.write_text(f'''import os, sys, tty
sys.path.insert(0, {str(here)!r})
import bridge
tty.setraw(0)
os.write(1, b'{{ready}}')
seen = b''
while True:
    b = os.read(0, 1)
    if not b or b == b'q':
        break
    seen += b
    if b == b'\\x07':
        seen += b'[' + (bridge.take_pending() or b'NONE') + b']'
    os.write(1, b'{{%02x}}' % b[0])
open({str(log)!r}, 'wb').write(seen)
''')
        # a long hold for a cut-off key: on a busy computer the 5 ms between the two writes below can outlast 30 ms
        patient = (f'import sys; sys.path.insert(0, {str(here)!r}); import relay; relay.ESCAPE_WAIT = 2; '
                   'sys.exit(relay.main(sys.argv))')
        term = PtyTerminal(self, ['/usr/bin/python3', '-EsBc', patient, 'Codex', '--', '/usr/bin/python3', str(agent)],
                           private_env(self, base))
        self.assertTrue(term.read(b'{ready}', seconds=10))
        os.write(term.fd, b'a\x18')  # Ctrl+X alone: held, then it reaches the agent
        self.assertTrue(term.read(b'{18}', seconds=10))
        os.write(term.fd, b'\x0bb')
        self.assertTrue(term.read(b'{62}', seconds=10))
        os.write(term.fd, b'\x18@')  # Konsole's Meta+Space, split over two reads
        time.sleep(0.005)
        os.write(term.fd, b's ')
        self.assertTrue(term.read(b'{07}', seconds=10))
        (base / '.config/whisptastic/settings.json').write_text('{"dictation_key": ""}')
        term.read(seconds=0.1)
        os.write(term.fd, b'\x18@s q')  # no extra key any more: typed through
        term.read(seconds=10)
        term.proc.wait(timeout=10)
        self.assertEqual(log.read_bytes(), b'a\x18\x0bb\x07[Hallo Meta]\x18@s ')

    def relay_ends_beside(self, leftover):
        """The agent exits with 3 and leaves a program behind that runs leftover forever."""
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        agent = base / 'agent.py'
        agent.write_text('import os, signal, time\nsignal.signal(signal.SIGHUP, signal.SIG_IGN)\n'
                         'if os.fork():\n    os._exit(3)\n'
                         f'while True:\n    {leftover}\n')
        fd, slave = os.openpty()
        self.addCleanup(os.close, fd)
        proc = subprocess.Popen(['/usr/bin/python3', '-EsB', str(Path(__file__).resolve().parent / 'relay.py'),
                                 'Test', '--', '/usr/bin/python3', str(agent)], env=private_env(self, base),
                                stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        os.close(slave)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 10
        while proc.poll() is None and time.monotonic() < deadline:
            if select.select([fd], [], [], 0.1)[0]:
                try:
                    os.read(fd, 65536)
                except OSError:
                    break
        self.assertEqual(proc.wait(timeout=10), 3)

    def test_a_program_that_keeps_printing_after_the_agent_exited_does_not_keep_the_relay(self):
        self.relay_ends_beside('os.write(1, b"x" * 1024)')

    def test_a_spinner_left_behind_by_the_agent_does_not_keep_the_relay(self):
        self.relay_ends_beside('os.write(1, b"x" * 100); time.sleep(0.04)')


class DraftBridgeTests(unittest.TestCase):
    """Shared editor contract of Claude and Codex: append as a draft, never send, never clobber."""

    def setUp(self):
        import bridge
        self.bridge = bridge
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        flush = patch.object(bridge, 'drop_typeahead')
        self.flush = flush.start()
        self.addCleanup(flush.stop)

    def draft(self, text=b'', mode=0o600, name='draft.md'):
        path = self.folder / name
        path.write_bytes(text)
        path.chmod(mode)
        return path

    def fill(self, path, produce):
        with self.bridge.open_in_private_folder(self.folder, path.name) as draft:
            self.bridge.fill_draft(draft, produce)
        return path.read_bytes()

    def test_dictation_is_appended_after_a_blank_line(self):
        self.assertEqual(self.fill(self.draft(b'vorher'), lambda parent: b'Hallo'), b'vorher\n\nHallo')
        self.assertEqual(self.fill(self.draft(b''), lambda parent: b'Hallo'), b'Hallo')
        self.flush.assert_called()  # typed-ahead Enter never reaches the harness

    def test_line_ends_after_the_draft_leave_one_blank_line(self):
        """Asked for: the text lands cleanly. Agents and editors end a draft with none, one or more line ends."""
        for draft in (b'vorher\n', b'vorher\n\n\n', b'vorher \r\n'):
            self.assertEqual(self.fill(self.draft(draft), lambda parent: b'Hallo'), b'vorher\n\nHallo', draft)
        self.assertEqual(self.fill(self.draft(b' \n\n\n\n\n\n'), lambda parent: b'Hallo'), b'Hallo')

    def test_a_draft_that_cannot_grow_stays_as_it_was(self):
        """Asked for: a dictation never damages what was typed. The disk is full after a part of the text."""
        class FullDisk(io.FileIO):
            full = False

            def write(self, data):
                if self.full and copy_on_write or self.tell() >= 9:
                    self.full = True
                    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
                return super().write(bytes(data)[:9 - self.tell()])
        # btrfs also refuses bytes that were there before: only the line ends may go, never half a dictation stay
        for copy_on_write, left in ((False, b'vorher\n\n\n'), (True, b'vorher')):
            path = self.draft(b'vorher\n\n\n')
            with FullDisk(path, 'r+') as draft, self.assertRaises(OSError) as caught:
                self.bridge.fill_draft(draft, lambda parent: b'Hallo Welt')
            self.assertEqual(caught.exception.errno, errno.ENOSPC)
            self.assertEqual(path.read_bytes(), left)

    def test_empty_or_cancelled_dictation_changes_nothing(self):
        self.assertEqual(self.fill(self.draft(b'vorher'), lambda parent: None), b'vorher')
        self.assertEqual(self.fill(self.draft(b'vorher'), lambda parent: b''), b'vorher')

    def test_nothing_is_written_when_the_harness_ended(self):
        path = self.draft(b'vorher')
        with patch.object(self.bridge.select, 'select', return_value=([1], [], [])):
            self.assertEqual(self.fill(path, lambda parent: b'Hallo'), b'vorher')

    def test_draft_changed_meanwhile_is_left_alone(self):
        path = self.draft(b'vorher')

        def produce(parent):
            path.write_bytes(b'anders')
            return b'Hallo'
        with self.assertRaises(backend.VoiceError):
            self.fill(path, produce)
        self.assertEqual(path.read_bytes(), b'anders')

    def test_unsafe_files_are_refused(self):
        with self.assertRaises(backend.VoiceError):
            self.fill(self.draft(b'x', mode=0o644), lambda parent: b'Hallo')
        target = self.draft(b'x', name='target.md')
        (self.folder / 'link.md').symlink_to(target)
        with self.assertRaises(OSError):
            self.fill(self.folder / 'link.md', lambda parent: b'Hallo')
        os.link(target, self.folder / 'second.md')
        with self.assertRaises(backend.VoiceError):
            self.fill(target, lambda parent: b'Hallo')
        self.folder.chmod(0o750)
        with self.assertRaises(backend.VoiceError):
            self.fill(self.draft(b'x', name='other.md'), lambda parent: b'Hallo')

    def test_harness_name_is_passed_to_whisptastic(self):
        seen = []

        def popen(argv, **kwargs):
            seen.append((argv, kwargs['start_new_session']))
            raise FileNotFoundError
        with patch.object(self.bridge.subprocess, 'Popen', side_effect=popen), self.assertRaises(FileNotFoundError):
            self.bridge.Dictation().start('Codex')
        # own session: Ctrl+Z in the terminal (killpg) never stops the window
        self.assertEqual(seen, [([str(Path.home() / '.local/bin/whisptastic'), '--host', 'Codex', '--relay'], True)])


class DictationTests(unittest.TestCase):
    """bridge.Dictation against fake windows: the text line, then states on stdin, never blocking the relay."""

    def setUp(self):
        import bridge
        self.bridge = bridge
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        (self.home / '.local/bin').mkdir(parents=True)
        self.log = self.home / 'states.log'
        p = patch.dict(os.environ, {'HOME': str(self.home)})
        p.start()
        self.addCleanup(p.stop)
        self.parent_r, self.parent_w = os.pipe()  # the agent: alive while nothing is readable
        self.addCleanup(os.close, self.parent_r)
        self.addCleanup(os.close, self.parent_w)

    def fake(self, body):
        path = self.home / '.local/bin/whisptastic'
        path.write_text('#!/usr/bin/python3\nimport os, sys, time, signal\n' + body)
        path.chmod(0o700)

    def start(self):
        d = self.bridge.Dictation()
        d.start('OpenCode')
        self.addCleanup(self.end, d)
        return d

    @staticmethod
    def end(d):
        """Kill a window the test left running, reap it and close both pipes."""
        if d.child is None:
            return
        if d.child.poll() is None:
            d.child.kill()
        d.child.wait()
        for pipe in (d.child.stdin, d.child.stdout):
            pipe.close()

    def wait_gone(self, d, seconds=3):
        end = time.monotonic() + seconds
        while d.poll() and time.monotonic() < end:
            time.sleep(0.02)
        return not d.poll()

    def test_text_line_then_states_until_eof(self):
        self.fake(f'print(\'{{"version": 1, "text": "Hallo  Welt"}}\', flush=True)\n'
                  f'open({str(self.log)!r}, "wb").write(sys.stdin.buffer.read())\n')
        d = self.start()
        self.assertEqual(d.read_text(self.parent_r), b'Hallo Welt')  # cleaned like before
        self.assertTrue(d.poll())  # the window stays open
        self.assertTrue(d.send('late'))
        self.assertTrue(d.send('waiting', 'editor'))
        d.drop_input()  # EOF: the window closes itself
        self.assertTrue(self.wait_gone(d))
        self.assertEqual(self.log.read_bytes(), b'{"state": "late"}\n{"state": "waiting", "reason": "editor"}\n')
        self.assertFalse(d.send('done'))  # closed: the caller falls back to a desktop notification

    def test_a_window_that_said_it_closes_but_stays_is_killed_when_the_relay_ends(self):
        """Fault: the relay waited for such a window without ever signalling it, and left it running."""
        self.fake('print(\'{"version": 1, "text": "Hallo", "closes": true}\', flush=True)\n'
                  'time.sleep(60)\n')
        d = self.start()
        d.KILL_AFTER = 0.2
        relay = relay_program.Relay('OpenCode', ['/bin/true'])
        self.assertEqual(d.read_text(self.parent_r), b'Hallo')
        relay.results.put((None, None, d))
        relay.handle_results()
        self.assertIsNotNone(d.fd)  # an end of file would read as an ended agent in a window that still runs
        relay.end_windows()
        self.assertEqual(d.child.wait(timeout=1), -signal.SIGKILL)

    def test_a_rejected_reply_still_says_that_its_window_closes(self):
        """Fault: the relay sent the failure to a window on its way out, so nothing told the person."""
        self.fake('print(\'{"version": 1, "text": 5, "closes": true}\', flush=True)\n')
        d = self.start()
        with self.assertRaises(self.bridge.VoiceError):
            d.read_text(self.parent_r)
        self.assertTrue(d.closes)

    def test_window_that_died_is_reported(self):
        self.fake('print(\'{"version": 1, "text": "Hallo"}\', flush=True)\n')
        d = self.start()
        self.assertEqual(d.read_text(self.parent_r), b'Hallo')
        self.assertTrue(self.wait_gone(d))
        self.assertFalse(d.send('not_taken'))

    def test_full_pipe_never_blocks(self):
        self.fake('print(\'{"version": 1, "text": "Hallo"}\', flush=True)\ntime.sleep(30)\n')
        d = self.start()
        d.read_text(self.parent_r)
        start = time.monotonic()
        results = [d.send('late') for _ in range(20000)]
        self.assertLess(time.monotonic() - start, 2)
        self.assertFalse(results[-1])  # the window does not read: treated as gone
        d.close()

    def test_longest_text_reaches_the_agent_even_when_escaped(self):
        # 80 000 backslashes are a valid text (below MAX_TEXT) but 160 000 bytes of JSON
        self.fake('import json\nprint(json.dumps({"version": 1, "text": "\\\\" * 80000}), flush=True)\n'
                  'time.sleep(30)\n')
        d = self.start()
        self.assertEqual(d.read_text(self.parent_r), b'\\' * 80000)
        d.close()

    def test_window_without_relay_reply_and_cancel(self):
        self.fake('sys.stdout.write(\'{"version": 1, "text": "Alt"}\')\n')  # the reply at exit, no newline
        self.assertEqual(self.start().read_text(self.parent_r), b'Alt')
        self.fake('sys.exit(1)\n')  # Esc
        self.assertIsNone(self.start().read_text(self.parent_r))

    def test_agent_gone_or_bad_reply(self):
        self.fake('time.sleep(30)\n')
        d = self.start()
        os.write(self.parent_w, b'x')  # the pidfd of an ended agent turns readable
        self.assertIsNone(d.read_text(self.parent_r))
        os.read(self.parent_r, 1)
        d.close()
        self.fake('print(\'{"version": 2, "text": "x"}\', flush=True)\ntime.sleep(30)\n')
        d = self.start()
        with self.assertRaises(backend.VoiceError):
            d.read_text(self.parent_r)
        d.close()
        self.fake('sys.stdout.write("x" * 200000)\nsys.stdout.flush()\ntime.sleep(30)\n')
        self.assertGreater(200000, self.bridge.MAX_REPLY)
        d = self.start()
        with self.assertRaises(backend.VoiceError):
            d.read_text(self.parent_r)
        d.close()

    def test_close_before_the_window_started_ends_it_at_once(self):
        self.fake('time.sleep(30)\n')
        d = self.bridge.Dictation()
        d.close()  # Ctrl+Z while the dictation thread was still starting the window
        d.start('OpenCode')
        self.addCleanup(self.end, d)
        self.assertTrue(self.wait_gone(d))

    def test_close_kills_a_window_that_ignores_sigterm(self):
        self.fake('signal.signal(signal.SIGTERM, signal.SIG_IGN)\nprint(\'{"version": 1, "text": "x"}\', flush=True)\n'
                  'time.sleep(30)\n')
        d = self.start()
        d.read_text(self.parent_r)
        d.KILL_AFTER = 0.05
        d.close()
        self.assertTrue(d.poll())  # close() never waits
        self.assertTrue(self.wait_gone(d, 1))

    HIDDEN_REPLY = 'print(\'{"version": 1, "text": "Hallo", "closes": true, "hides": true}\', flush=True)\n'

    def hidden_reply_during_classification(self, suspend):
        self.fake(self.HIDDEN_REPLY +
                  'for line in sys.stdin.buffer:\n'
                  '    sys.stdout.buffer.write(line); sys.stdout.buffer.flush()\n'
                  'time.sleep(30)\n')
        d = self.start()
        answer = os.fdopen(os.dup(d.child.stdout.fileno()), 'rb', buffering=0)
        self.addCleanup(answer.close)
        parsing, proceed, finished = threading.Event(), threading.Event(), threading.Event()
        parse = d.parse

        def held_parse(raw):
            parsing.set()
            if not proceed.wait(3):
                raise TimeoutError('reply classification did not resume')
            return parse(raw)

        texts = []
        reader = threading.Thread(target=lambda: texts.append(d.read_text(self.parent_r)))
        relay = relay_program.Relay('OpenCode', ['/bin/true'])
        relay.dictation = d
        d.KILL_AFTER = 0
        with patch.object(d, 'parse', side_effect=held_parse):
            reader.start()
            self.assertTrue(parsing.wait(3))
            os.kill(d.child.pid, signal.SIGSTOP)
            self.assertTrue(os.WIFSTOPPED(os.waitpid(d.child.pid, os.WUNTRACED)[1]))
            self.addCleanup(lambda: os.kill(d.child.pid, signal.SIGCONT) if d.child.poll() is None else None)

            def stop():
                if suspend:
                    relay.end_windows(keep_hidden=True)
                else:
                    d.agent_ended()
                finished.set()

            stopper = threading.Thread(target=stop)
            stopper.start()
            try:
                self.assertFalse(finished.wait(0.1))
            finally:
                proceed.set()
                reader.join(3)
                stopper.join(3)
            self.assertFalse(reader.is_alive())
            self.assertFalse(stopper.is_alive())
        self.assertEqual(texts, [b'Hallo'])
        self.assertIsNone(d.child.poll())
        if suspend:
            d.agent_ended()
        d.close()
        os.kill(d.child.pid, signal.SIGCONT)
        self.assertTrue(select.select([answer], [], [], 3)[0])
        self.assertEqual(answer.readline(), b'{"state": "agent_gone"}\n')
        self.assertIsNone(d.child.poll())

    def test_close_does_not_wait_for_reply_input(self):
        self.fake('time.sleep(30)\n')
        d = self.start()
        selecting, proceed, closed = threading.Event(), threading.Event(), threading.Event()
        select_ready = self.bridge.select.select

        def held_select(*args):
            selecting.set()
            if not proceed.wait(3):
                raise TimeoutError('reply wait did not resume')
            return select_ready(*args)

        reader = threading.Thread(target=lambda: d.read_text(self.parent_r))
        with patch.object(self.bridge.select, 'select', side_effect=held_select):
            reader.start()
            self.assertTrue(selecting.wait(3))
            closer = threading.Thread(target=lambda: (d.close(), closed.set()))
            closer.start()
            try:
                self.assertTrue(closed.wait(1))
            finally:
                proceed.set()
                reader.join(3)
                closer.join(3)
            self.assertFalse(reader.is_alive())
            self.assertFalse(closer.is_alive())
        self.assertNotEqual(d.child.wait(timeout=3), 0)

    def test_suspend_waits_for_a_read_reply_to_be_classified(self):
        self.hidden_reply_during_classification(suspend=True)

    def test_agent_end_waits_for_a_read_reply_to_be_classified(self):
        self.hidden_reply_during_classification(suspend=False)

    def stopped_hidden_window(self, state):
        self.fake(self.HIDDEN_REPLY +
                  'for line in sys.stdin.buffer:\n'
                  '    sys.stdout.buffer.write(line); sys.stdout.buffer.flush()\n'
                  'time.sleep(30)\n')
        d = self.start()
        answer = os.fdopen(os.dup(d.child.stdout.fileno()), 'rb', buffering=0)
        self.addCleanup(answer.close)
        self.assertEqual(d.read_text(self.parent_r), b'Hallo')
        os.kill(d.child.pid, signal.SIGSTOP)
        self.assertTrue(os.WIFSTOPPED(os.waitpid(d.child.pid, os.WUNTRACED)[1]))
        d.KILL_AFTER = 0
        if state == 'keep_text':
            self.assertTrue(d.release_text())
        else:
            d.agent_ended()
            self.assertTrue(d.released)
        d.close()
        os.kill(d.child.pid, signal.SIGCONT)
        self.assertTrue(select.select([answer], [], [], 3)[0])
        self.assertEqual(answer.readline(), json.dumps({'state': state}).encode() + b'\n')
        self.assertIsNone(d.child.poll())

    def test_stalled_hidden_window_keeps_text_when_replacement_starts(self):
        self.stopped_hidden_window('keep_text')

    def test_stalled_hidden_window_keeps_text_when_agent_ends(self):
        self.stopped_hidden_window('agent_gone')

    def start_relay_daemon(self):
        """A private runtime folder with the dictation daemon that holds the relay's texts."""
        start_daemon(self, private_runtime(self))

    def test_hidden_reply_survives_suspend_before_result_is_handled(self):
        self.fake(self.HIDDEN_REPLY +
                  'for line in sys.stdin.buffer:\n'
                  '    sys.stdout.buffer.write(line); sys.stdout.buffer.flush()\n'
                  'time.sleep(30)\n')
        self.start_relay_daemon()
        relay = relay_program.Relay('OpenCode', ['/bin/true'], self.bridge.AGENTS['opencode'].key)
        self.addCleanup(relay.drop_pending)
        d = self.start()
        answer = os.fdopen(os.dup(d.child.stdout.fileno()), 'rb', buffering=0)
        self.addCleanup(answer.close)
        text = d.read_text(self.parent_r)
        relay.dictation = d
        relay.results.put((text, None, d))
        relay.end_windows(keep_hidden=True)
        self.assertIsNone(d.child.poll())
        relay.handle_results()
        self.assertIs(relay.window, d)
        self.assertEqual(relay.text_state()[0], 'held')
        relay.release_windows()
        relay.end_windows()
        self.assertTrue(select.select([answer], [], [], 3)[0])
        self.assertEqual(answer.readline(), b'{"state": "delivering"}\n')
        self.assertTrue(select.select([answer], [], [], 3)[0])
        self.assertEqual(answer.readline(), b'{"state": "agent_gone"}\n')
        self.assertIsNone(d.child.poll())

    def hidden_reply_while_agent_ends_behind(self, queued_result):
        self.fake(self.HIDDEN_REPLY +
                  'for line in sys.stdin.buffer:\n'
                  '    sys.stdout.buffer.write(line); sys.stdout.buffer.flush()\n'
                  'time.sleep(30)\n')
        self.start_relay_daemon()
        relay = relay_program.Relay('OpenCode', ['/bin/true'], self.bridge.AGENTS['opencode'].key)
        self.addCleanup(relay.drop_pending)
        d = self.start()
        answer = os.fdopen(os.dup(d.child.stdout.fileno()), 'rb', buffering=0)
        self.addCleanup(answer.close)
        text = d.read_text(self.parent_r)
        if queued_result:
            relay.dictation = d
            relay.results.put((text, None, d))
        else:
            relay.window = d
            relay.box.put(text)
            relay.delivery = (time.monotonic() + 10, time.monotonic())
            relay.to_agent += relay.editor_key
        with patch.object(signal, 'signal'), patch.object(relay, 'send'):
            relay.end_from_behind()
        relay.handle_results()
        relay.check_delivery()
        self.assertEqual(relay.text_state()[0], 'none')
        self.assertFalse(relay.to_agent)
        self.assertIsNone(relay.delivery)
        self.assertIsNone(relay.waiting)
        self.assertTrue(select.select([answer], [], [], 3)[0])
        self.assertEqual(answer.readline(), b'{"state": "agent_gone"}\n')
        self.assertIsNone(d.child.poll())

    def test_queued_hidden_reply_is_kept_when_the_agent_ends_behind(self):
        self.hidden_reply_while_agent_ends_behind(queued_result=True)

    def test_pending_hidden_reply_is_kept_when_the_agent_ends_behind(self):
        self.hidden_reply_while_agent_ends_behind(queued_result=False)

    def ending_behind_with_active_editor_claim(self, confirmed):
        self.fake(self.HIDDEN_REPLY +
                  'for line in sys.stdin.buffer:\n'
                  '    sys.stdout.buffer.write(line); sys.stdout.buffer.flush()\n'
                  'time.sleep(30)\n')
        self.start_relay_daemon()
        relay = relay_program.Relay('OpenCode', ['/bin/true'], self.bridge.AGENTS['opencode'].key)
        self.addCleanup(relay.drop_pending)
        self.addCleanup(self.bridge._release)
        d = self.start()
        answer = os.fdopen(os.dup(d.child.stdout.fileno()), 'rb', buffering=0)
        self.addCleanup(answer.close)
        text = d.read_text(self.parent_r)
        relay.window = d
        relay.box.put(text)
        relay.deliver()
        self.assertTrue(select.select([answer], [], [], 3)[0])
        self.assertEqual(answer.readline(), b'{"state": "delivering"}\n')
        with patch.dict(os.environ, {'WHISPTASTIC_RELAY': relay.relay_id}):
            self.assertEqual(self.bridge.take_pending(), b'Hallo')
            with patch.object(signal, 'signal'), patch.object(relay, 'send'):
                relay.end_from_behind()
            self.assertFalse(select.select([answer], [], [], 0.1)[0])
            self.assertEqual(relay.text_state()[0], 'taking')
            if confirmed:
                self.bridge.taken()
            else:
                self.bridge.give_back()
            relay.check_delivery()
        self.assertTrue(select.select([answer], [], [], 3)[0])
        expected = b'{"state": "done"}\n' if confirmed else b'{"state": "agent_gone"}\n'
        self.assertEqual(answer.readline(), expected)

    def test_ending_behind_waits_for_a_confirmed_editor_claim(self):
        self.ending_behind_with_active_editor_claim(confirmed=True)

    def test_ending_behind_keeps_a_failed_editor_claim(self):
        self.ending_behind_with_active_editor_claim(confirmed=False)

    def test_confirmed_take_during_shutdown_is_not_returned_as_untaken(self):
        self.fake(self.HIDDEN_REPLY +
                  'for line in sys.stdin.buffer:\n'
                  '    sys.stdout.buffer.write(line); sys.stdout.buffer.flush()\n'
                  'time.sleep(30)\n')
        self.start_relay_daemon()
        relay = relay_program.Relay('OpenCode', ['/bin/true'], self.bridge.AGENTS['opencode'].key)
        self.addCleanup(relay.drop_pending)
        d = self.start()
        answer = os.fdopen(os.dup(d.child.stdout.fileno()), 'rb', buffering=0)
        self.addCleanup(answer.close)
        text = d.read_text(self.parent_r)
        relay.window = d
        relay.box.put(text)
        relay.deliver()
        self.assertTrue(select.select([answer], [], [], 3)[0])
        self.assertEqual(answer.readline(), b'{"state": "delivering"}\n')
        with patch.dict(os.environ, {'WHISPTASTIC_RELAY': relay.relay_id}):
            self.assertEqual(self.bridge.take_pending(), b'Hallo')
            self.bridge.taken()
        with patch.object(signal, 'signal'), patch.object(relay, 'send'):
            relay.end_from_behind()
        self.assertFalse(select.select([answer], [], [], 0.1)[0])
        self.assertIsNone(relay.delivery)

    def test_hidden_reply_is_kept_when_the_agent_exits_after_an_ending_signal(self):
        here = Path(__file__).resolve().parent
        agent = self.home / 'ending-agent.py'
        self.fake(self.HIDDEN_REPLY +
                  f'with open({str(self.log)!r}, "wb", buffering=0) as log:\n'
                  '    for line in sys.stdin.buffer:\n'
                  '        log.write(line)\n'
                  '        if b"agent_gone" in line:\n'
                  '            break\n')
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=sig):
                self.log.unlink(missing_ok=True)
                agent.write_text('import os, signal, tty\n'
                                 'tty.setraw(0)\n'
                                 'os.write(1, b"{ready}")\n'
                                 'os.read(0, 100)\n'
                                 'os.write(1, b"{editor-key}")\n'
                                 f'os.kill(os.getpid(), {int(sig)})\n')
                term = PtyTerminal(self, ['/usr/bin/python3', '-EsB', str(here / 'relay.py'), '--agent', 'opencode',
                                          '--', '/usr/bin/python3', str(agent)], private_env(self, self.home))
                self.assertTrue(term.read(b'{ready}', seconds=10))
                os.write(term.fd, b'\x1b\x16')
                self.assertTrue(term.read(b'{editor-key}', seconds=10))
                self.assertEqual(term.proc.wait(timeout=10), 128 + sig)
                wait_until(self, lambda: self.log.exists() and b'{"state": "agent_gone"}\n' in self.log.read_bytes(),
                           'the window did not receive agent_gone after the agent exited')
                self.assertIn(b'{"state": "agent_gone"}\n', self.log.read_bytes())

    def test_a_hidden_window_is_told_when_the_agent_ends_before_it_took_the_text(self):
        """Asked for: the text stays to copy when the agent ends after the relay read it and before the editor took it."""
        self.fake(self.HIDDEN_REPLY +
                  f'with open({str(self.log)!r}, "wb", buffering=0) as log:\n'
                  '    for line in sys.stdin.buffer:\n'
                  '        log.write(line)\n'
                  '        if b"agent_gone" in line:\n'
                  '            break\n'
                  'time.sleep(30)\n')
        self.start_relay_daemon()
        relay = relay_program.Relay('OpenCode', ['/bin/true'], self.bridge.AGENTS['opencode'].key)
        self.addCleanup(relay.drop_pending)
        d = self.start()
        relay.results.put((d.read_text(self.parent_r), None, d))
        relay.handle_results()
        self.assertEqual(relay.text_state()[0], 'held')  # no editor has taken it
        relay.release_windows()
        relay.end_windows()
        self.assertEqual(relay.text_state()[0], 'none')  # an agent still ending must not take it as well
        wait_until(self, lambda: self.log.exists() and b'{"state": "agent_gone"}\n' in self.log.read_bytes(),
                   'the window did not receive agent_gone')
        self.assertIn(b'{"state": "agent_gone"}\n', self.log.read_bytes())
        self.assertIsNone(d.child.poll())  # on its own now, not ended by the relay

    def test_closing_a_hidden_window_sends_no_end_of_file(self):
        """An end of file reads as an ended agent there: the window would come back on screen before the signal."""
        self.fake(self.HIDDEN_REPLY + 'time.sleep(30)\n')
        d = self.start()
        d.read_text(self.parent_r)
        d.close()
        self.assertIsNotNone(d.fd)
        self.assertEqual(d.child.wait(timeout=2), -signal.SIGTERM)

    def test_a_window_outlives_the_ended_agent(self):
        """Card answer: when the agent ends mid-dictation the window stays. It is told so, closing the dictation
        afterwards leaves it running, and the ending relay does not wait for it."""
        self.fake(f'signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))\n'
                  f'open({str(self.log)!r}, "wb").write(sys.stdin.buffer.read())\n'
                  'time.sleep(30)\n')
        d = self.start()
        os.write(self.parent_w, b'x')  # the pidfd of an ended agent turns readable
        self.assertIsNone(d.read_text(self.parent_r))
        os.read(self.parent_r, 1)
        d.close()
        end = time.monotonic() + 3
        while time.monotonic() < end and not (self.log.exists() and self.log.stat().st_size):
            time.sleep(0.02)
        told = self.log.read_bytes() if self.log.exists() else b''
        self.assertEqual(told, b'{"state": "agent_gone"}\n')
        self.assertFalse(d.poll())
        self.assertIsNone(d.child.poll())

    def test_a_dictation_paused_overnight_still_arrives(self):
        """Audit finding 6, docs/usage.md: paused recordings do not expire."""
        self.fake('time.sleep(0.5)\nprint(\'{"version": 1, "text": "Good morning."}\', flush=True)\ntime.sleep(30)\n')
        d = self.start()
        clock = iter([0.0])
        with patch.object(self.bridge.time, 'monotonic', side_effect=lambda: next(clock, 9 * 3600.0)):
            self.assertEqual(d.read_text(self.parent_r), b'Good morning.')


class SpareWindowTests(unittest.TestCase):
    """Asked for: a window process kept ready after a dictation makes the next one start sooner, and whenever it is not
    exactly what a fresh start would give, it is ended first and a fresh window starts, so two can never record."""
    # what the window does with its start line, after the launcher's own work
    WINDOW = """#!/usr/bin/python3
import os, sys, time
base = {base!r}
def log(text):
    with open(base + '/log', 'a') as f:
        f.write(text + '\\n')
if '--spare' in sys.argv:
    open(base + '/ready', 'w').close()
    {spare}
log(' '.join(sys.argv[1:]))
sys.stdout.write('{{"version": 1, "text": "Hallo"}}\\n')
sys.stdout.flush()
for line in sys.stdin:
    log(line.strip())
"""
    ANSWERS = "log(os.read(0, 16).decode().strip()); os.write(1, b'\\x06')"

    def setUp(self):
        import bridge
        self.bridge = bridge
        self.base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base)
        for folder in ('.local/bin', '.local/share/whisptastic/icons', '.config/whisptastic', '.config/gtk-4.0/theme'):
            (self.base / folder).mkdir(parents=True)
        self.app = self.base / '.local/share/whisptastic'
        self.settings = self.base / '.config/whisptastic/settings.json'
        self.settings.write_text('{"ui_language": "de"}')
        (self.app / 'voice.css').write_text('.voice-window {}')
        for p in (patch.dict(os.environ, {'HOME': str(self.base)}), patch.object(bridge, 'SETTINGS', self.settings),
                  patch.object(bridge, '__file__', str(self.app / 'bridge.py'))):
            p.start()
            self.addCleanup(p.stop)

    def spare(self, behaviour):
        launcher = self.base / '.local/bin/whisptastic'
        launcher.write_text(self.WINDOW.format(base=str(self.base), spare=behaviour))
        launcher.chmod(0o755)
        for name in ('log', 'ready'):
            (self.base / name).unlink(missing_ok=True)
        spare = self.bridge.Spare('Codex')
        self.addCleanup(DictationTests.end, spare)
        while not (self.base / 'ready').exists():
            self.assertIsNone(spare.child.poll())
        return spare

    def press(self, spare, right_ctrl='hold'):
        """The dictation after the key, with a Right Ctrl release that came while the window was still starting."""
        window = self.bridge.Dictation()
        window.spare = spare
        window.send(self.bridge.RelayState.RCTRL_RELEASE)
        window.start('Codex', right_ctrl=right_ctrl)
        self.addCleanup(DictationTests.end, window)
        agent = os.pidfd_open(os.getpid())  # an agent that keeps running
        self.addCleanup(os.close, agent)
        self.assertEqual(window.read_text(agent), b'Hallo')
        window.drop_input()
        window.child.wait(timeout=10)
        return window, (self.base / 'log').read_text().splitlines()

    def test_the_spare_becomes_the_window_and_gets_the_gesture_before_later_lines(self):
        for gesture, line in ((None, 'open'), ('tap', 'tap'), ('hold', 'hold')):
            spare = self.spare(self.ANSWERS)
            with patch.object(self.bridge.Spare, 'ANSWER_SECONDS', 10):
                window, log = self.press(spare, gesture)
            self.assertIs(window.child, spare.child)
            self.assertEqual(log, [line, '--host Codex --relay --spare', '{"state": "rctrl_release"}'])

    def test_a_spare_that_cannot_answer_is_gone_before_a_fresh_window_starts(self):
        launch = self.bridge.launch_window
        for behaviour in ('sys.exit(2)', 'time.sleep(60)', "os.write(1, b'?'); time.sleep(60)", 'SIGSTOP', 'SIGKILL'):
            with self.subTest(behaviour):
                spare = self.spare(self.ANSWERS if behaviour.startswith('SIG') else behaviour)
                if behaviour.startswith('SIG'):
                    spare.child.send_signal(getattr(signal, behaviour))

                def fresh(*args, **options):
                    self.assertFalse(Path(f'/proc/{spare.child.pid}').exists())  # ended and reaped
                    return launch(*args, **options)
                with patch.object(self.bridge, 'launch_window', fresh):
                    _, log = self.press(spare)
                self.assertEqual(log[-2:], ['--host Codex --relay --start-right-ctrl=hold', '{"state": "rctrl_release"}'])

    def test_changed_settings_or_program_files_mean_a_fresh_window(self):
        def replace(path):  # as save_settings and the installer do; same size and content
            part = path.with_name('part')
            shutil.copy2(path, part)
            os.replace(part, path)
        for change in (lambda: replace(self.settings), lambda: replace(self.app / 'voice.css'),
                       lambda: (self.app / 'icons/new.svg').write_text('<svg/>'),
                       lambda: (self.base / '.config/gtk-4.0/theme/colors.css').write_text('* {}'),  # @import in gtk.css
                       lambda: replace(self.base / '.local/bin/whisptastic')):
            spare = self.spare(self.ANSWERS)
            change()
            window, log = self.press(spare)
            self.assertIsNot(window.child, spare.child)
            self.assertEqual(log[0], '--host Codex --relay --start-right-ctrl=hold')  # the spare never got the line

    def test_a_spare_that_ended_by_itself_is_replaced_by_a_fresh_window(self):
        """Fault: the daemon's word that the spare was gone was read as the new window's end, and the key failed."""
        import ipc
        for way in ('its window ended', 'its connection ended'):
            with self.subTest(way):
                self.doCleanups()
                self.setUp()
                start_daemon(self, private_runtime(self))
                launcher = self.base / '.local/bin/whisptastic'
                launcher.write_text(self.WINDOW.format(base=str(self.base), spare='sys.exit(0)'))
                launcher.chmod(0o755)
                spare = ipc.RemoteSpare('Codex')
                if way == 'its window ended':
                    self.assertTrue(select.select([spare.link], [], [], 10)[0])  # the daemon says so
                else:
                    spare.link.sock.shutdown(socket.SHUT_RDWR)
                window = ipc.RemoteDictation()
                window.spare = spare
                window.start('Codex')
                self.addCleanup(window.close)
                agent = os.pidfd_open(os.getpid())
                self.addCleanup(os.close, agent)
                self.assertEqual(window.read_text(agent), b'Hallo')

    def test_the_relay_keeps_one_spare_per_dictation_and_ends_it_with_itself(self):
        r = relay.Relay('Codex', ['/bin/true'])
        with patch.object(relay, 'Spare') as start:
            r.tend_spare()
            start.assert_not_called()  # none before the first dictation
            window = Mock(child=Mock(), poll=Mock(return_value=True))
            r.results.put((None, None, window))  # cancelled; its window still closes and may save settings
            r.handle_results()
            r.tend_spare()
            start.assert_not_called()
            window.poll.return_value = False
            r.tend_windows()
            r.tend_spare()
            start.assert_called_once_with('Codex')
            spare = r.spare
            spare.ended.return_value = False
            spare.ended.return_value = True  # nobody needed it for a while
            r.tend_spare()
            r.tend_spare()
            self.assertIsNone(r.spare)
            start.assert_called_once()  # the next one comes after the next dictation
            r.spare = spare
            with patch.object(relay.threading, 'Thread'):
                r.pressed()
            self.assertIs(r.dictation.spare, spare)
            self.assertIsNone(r.spare)
            r.dictation = None
            r.spare_due, r.status = True, 0
            r.tend_spare()
            start.assert_called_once()  # none for an agent that has just ended

    def test_a_killed_relay_and_a_finished_one_leave_no_spare(self):
        source = Path(__file__).resolve().parent
        for killed in (True, False):
            spare_pid = self.base / 'spare-pid'
            spare_pid.unlink(missing_ok=True)
            launcher = self.base / '.local/bin/whisptastic'
            launcher.write_text(f'#!/bin/sh\necho $$ > {spare_pid}.part\nmv {spare_pid}.part {spare_pid}\n'
                                + ('read -r line || exit 2\n' if killed else '') + 'exec sleep 60\n')
            launcher.chmod(0o755)
            script = (f'import sys; sys.path.insert(0, {str(source)!r}); import relay; r = relay.Relay("Codex", '
                      '["/usr/bin/sleep", "60"]); r.spare_due = True; sys.exit(r.run())')
            term = PtyTerminal(self, ['/usr/bin/python3', '-B', '-c', script], private_env(self, self.base))
            while not spare_pid.exists():
                self.assertIsNone(term.proc.poll(), term.seen)
            gone = os.pidfd_open(int(spare_pid.read_text()))
            self.addCleanup(os.close, gone)
            term.proc.send_signal(signal.SIGKILL if killed else signal.SIGTERM)
            self.assertTrue(select.select([gone], [], [], 10)[0], killed)

    def signalled_handover(self, on_signal, ending_seconds):
        """The real relay loop, terminal and editor functions; the signal comes while the editor key is still queued
        between typed keys. Returns what the agent read, what its editor took and the states the window got."""
        source = Path(__file__).resolve().parent
        states, read, took = (self.base / name for name in ('states', 'read', 'took'))
        for file in (states, read, took):
            file.unlink(missing_ok=True)
        launcher = self.base / '.local/bin/whisptastic'
        launcher.write_text('#!/bin/sh\necho \'{"version":1,"text":"Hallo"}\'\n'
                            f'while read -r line; do echo "$line" >> {states}; done\n')
        launcher.chmod(0o755)
        agent = self.base / 'agent'
        agent.write_text(f'''#!/usr/bin/python3 -B
import os, select, signal, sys, time, tty
sys.path.insert(0, {str(source)!r})
import bridge
end = [time.monotonic() + 15]
def on_signal(*_):
    {on_signal}
signal.signal(signal.SIGTERM, on_signal)
signal.signal(signal.SIGHUP, on_signal)
tty.setraw(0)
os.write(1, b'{{ready}}')
while time.monotonic() < end[0]:
    if select.select([0], [], [], 0.02)[0]:
        data = os.read(0, 100)
        with open({str(read)!r}, 'ab') as f:
            f.write(data)
        if b'\\x07' in data:
            text = bridge.take_pending()
            if text:
                with open({str(took)!r}, 'ab') as f:
                    f.write(text)
                bridge.taken()
                end[0] = min(end[0], time.monotonic() + 0.5)
''')
        agent.chmod(0o755)
        results = []
        for sig in ('SIGTERM', 'SIGHUP'):
            for file in (states, read, took):
                file.unlink(missing_ok=True)
            script = f'''import os, signal, sys
sys.path.insert(0, {str(source)!r})
import relay
relay.ENDING_SECONDS = {ending_seconds}
r = relay.Relay('Codex', [{str(agent)!r}])
deliver, tend_spare, from_agent = r.deliver, r.tend_spare, r.from_agent
seen = []
def deliver_and_signal():
    if not seen[1:]:
        seen.append('signal')
        r.to_agent += b'before '
        deliver()
        r.to_agent += b'after'
        os.kill(os.getpid(), signal.{sig})
    else:
        deliver()
def dictate_when_ready():
    if r.received and not seen:
        seen.append('dictation')
        r.pressed()
r.deliver, r.tend_spare = deliver_and_signal, dictate_when_ready
sys.exit(r.run())'''
            term = PtyTerminal(self, ['/usr/bin/python3', '-B', '-c', script], private_env(self, self.base))
            term.read(seconds=20)
            term.proc.wait(timeout=10)
            text = lambda file: file.read_bytes() if file.exists() else b''
            results.append((text(read), text(took), text(states)))
        return results

    def test_an_agent_that_tidies_up_after_a_signal_does_not_take_the_text_with_it(self):
        for read, took, states in self.signalled_handover('end[0] = time.monotonic() + 0.5', 10):
            self.assertEqual((read, took), (b'before after', b''))
            self.assertIn(b'agent_gone', states)

    def test_an_agent_that_survives_a_signal_gets_all_typed_keys_and_then_the_text(self):
        for read, took, states in self.signalled_handover('pass', 0.5):
            self.assertEqual((read, took), (b'before after\x07', b'Hallo'))
            self.assertIn(b'done', states)

    def test_a_window_that_hangs_is_gone_before_the_relay_stops_or_ends(self):
        # Its recorder would go on, and no running relay could end it.
        source = Path(__file__).resolve().parent
        pid = self.base / 'window-pid'
        launcher = self.base / '.local/bin/whisptastic'
        launcher.write_text(f"#!/bin/sh\ntrap '' TERM\necho $$ > {pid}.part\nmv {pid}.part {pid}\nexec sleep 60\n")
        launcher.chmod(0o755)

        def hanging():
            while not pid.exists():
                time.sleep(0.01)
            process = Path('/proc', pid.read_text().strip())
            pid.unlink()
            return process

        r = relay.Relay('Codex', ['/bin/true'])
        r.pid, r.master, running = 999999999, os.open('/dev/null', os.O_WRONLY), []
        self.addCleanup(os.close, r.master)
        r.dictation = self.bridge.Dictation()
        r.dictation.start('Codex')
        self.addCleanup(DictationTests.end, r.dictation)
        window = hanging()
        with patch.object(relay.os, 'killpg', side_effect=lambda *_: running.append(window.exists())), \
                patch.object(relay.termios, 'tcgetattr'), patch.object(r, 'raw'), patch.object(r, 'restore'), \
                patch.object(relay.select, 'select', return_value=([], [], [])), \
                patch.object(relay, 'window_size', return_value=None), patch.object(r, 'follow_right_ctrl'):
            r.suspend()
        self.assertEqual(running, [False])

        script = (f'import sys; sys.path.insert(0, {str(source)!r}); import relay; r = relay.Relay("Codex", '
                  '["/usr/bin/sleep", "60"]); r.tend_spare = lambda: r.dictation or r.pressed("tap"); sys.exit(r.run())')
        term = PtyTerminal(self, ['/usr/bin/python3', '-B', '-c', script], private_env(self, self.base))
        window = hanging()
        term.proc.send_signal(signal.SIGTERM)
        term.read(seconds=10)  # until the relay closed its terminal
        term.proc.wait(timeout=10)
        self.assertFalse(window.exists())

    def test_closing_a_dictation_before_start_ends_its_spare_and_starts_nothing(self):
        spare = self.spare(self.ANSWERS)
        window = self.bridge.Dictation()
        window.spare = spare
        window.close()
        self.assertFalse(Path(f'/proc/{spare.child.pid}').exists())  # ended and reaped before start() runs
        window.start('Codex', right_ctrl='tap')
        self.assertIsNone(window.child)
        self.assertFalse((self.base / 'log').exists())
        agent = os.pidfd_open(os.getpid())
        self.addCleanup(os.close, agent)
        self.assertIsNone(window.read_text(agent))

    def test_closing_a_dictation_during_spare_handoff_kills_spare_before_returning(self):
        # Relay.suspend() calls close() before SIGTSTP stops the relay; the spare must be dead before close() returns.
        spare = self.spare('os.read(0, 16); time.sleep(60)')
        window = self.bridge.Dictation()
        window.spare = spare
        wrote = threading.Event()
        real_select = self.bridge.select.select

        def observe_select(r, w, x, timeout=None):
            wrote.set()
            return real_select(r, w, x, timeout)

        with patch.object(self.bridge.select, 'select', observe_select):
            worker = threading.Thread(target=window.start, args=('Codex',), kwargs={'right_ctrl': 'tap'})
            worker.start()
            self.assertTrue(wrote.wait(timeout=5))
            window.close()
            self.assertFalse(Path(f'/proc/{spare.child.pid}').exists())
            self.assertIsNone(window.child)
            worker.join(timeout=5)
            self.assertFalse(worker.is_alive())
        self.assertFalse((self.base / 'log').exists())


@needs_screen
class SpareWaitTests(unittest.TestCase):
    """Asked for: until the key press the spare maps nothing and takes no lock, and it answers only as the window a fresh
    start would give."""

    def setUp(self):
        line_r, self.line = os.pipe()
        self.answer, answer_w = os.pipe()
        patch.object(voice, 'LayerShell').start()
        self.probe = patch.object(voice.VoiceWindow, 'measure_free_height').start()
        self.lock = patch.object(voice, 'lock_runtime').start()
        self.devices = patch.object(voice, 'audio_inventory').start()
        patch.object(voice, 'load_settings', return_value={}).start()
        # these tests run in German on any system; with the system's language the window would rightly refuse the key
        patch.object(voice.i18n, 'configured', return_value=voice.i18n.language()).start()
        self.addCleanup(patch.stopall)
        self.w = voice.VoiceWindow(SimpleNamespace(host='Codex', language='auto', relay=True, start_right_ctrl=None,
                                                   spare=True))
        self.addCleanup(self.w.window.destroy)
        self.w.in_fd, self.w.out_fd = line_r, answer_w
        for fd in (line_r, self.answer, answer_w):
            self.addCleanup(os.close, fd)

    def answered(self):
        return bool(select.select([self.answer], [], [], 0)[0])

    def test_nothing_is_mapped_or_locked_before_the_answer(self):
        self.addCleanup(os.close, self.line)
        seen = []

        def key():
            seen.append((self.w.window.get_mapped(), self.probe.called, self.lock.called, self.devices.called,
                         self.answered()))
            os.write(self.line, b'tap\n')
        voice.GLib.idle_add(key)
        self.assertTrue(self.w.wait_for_key())
        self.assertEqual(seen, [(False, False, False, False, False)])
        self.assertEqual(os.read(self.answer, 16), b'\x06')
        self.assertFalse(self.lock.called)  # run() takes it, after the answer
        self.probe.assert_called_once()
        self.assertEqual(self.w.start_gesture, 'tap')

    def test_no_answer_after_the_relay_ended_a_long_wait_or_another_language(self):
        with patch.object(voice, 'SPARE_SECONDS', 0):
            self.assertFalse(self.w.wait_for_key())
        os.write(self.line, b'open\n')
        other = 'de' if voice.i18n.language() == 'en' else 'en'
        with patch.object(voice.i18n, 'configured', return_value=other):
            self.assertFalse(self.w.wait_for_key())
        os.close(self.line)
        self.assertFalse(self.w.wait_for_key())
        self.assertFalse(self.answered())

    def test_idle_timeout_as_key_arrives_removes_stdin_watch_without_warning(self):
        # When SPARE_SECONDS fires as the start line arrives, wait_for_key() must remove its stdin watch cleanly
        # without touching the expired idle source, so later relay lines in run() do not quit the loop.
        import warnings
        self.addCleanup(os.close, self.line)
        orig_quit = self.w.loop.quit

        def quit_and_arrive():
            orig_quit()
            os.write(self.line, b'tap\n')

        with warnings.catch_warnings(record=True) as caught, patch.object(voice, 'SPARE_SECONDS', 0):
            warnings.simplefilter('always')
            self.w.loop.quit = quit_and_arrive
            try:
                accepted = self.w.wait_for_key()
            finally:
                self.w.loop.quit = orig_quit
        self.assertTrue(accepted)
        self.assertEqual(os.read(self.answer, 16), b'\x06')
        self.assertEqual(self.w.start_gesture, 'tap')
        self.assertFalse([w for w in caught if 'Source ID' in str(w.message)])

        # Next relay line (e.g. {"state": "again"} on dictation 2+) must not trigger a leaked io_add_watch.
        os.write(self.line, b'{"state": "again"}\n')
        reached_idle = []

        def on_idle():
            reached_idle.append(True)
            self.w.loop.quit()
            return False

        voice.GLib.idle_add(on_idle)
        self.w.loop.run()
        self.assertEqual(reached_idle, [True])


class CodexEditorTests(unittest.TestCase):
    """Codex CLI: Ctrl+G opens $VISUAL with $CODEX_HOME/editor/.tmpXXXXXX.md (measured, codex-cli 0.165.0)."""

    def setUp(self):
        import bridge
        self.editor = load_script('codex_editor', 'codex-editor')
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        (self.home / 'editor').mkdir(mode=0o700)
        env = patch.dict(os.environ, {'CODEX_HOME': str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        for p in (patch.object(bridge, 'drop_typeahead'), patch.object(self.editor.os, 'isatty', return_value=True)):
            p.start()
            self.addCleanup(p.stop)

    def test_only_codex_drafts_are_recognised(self):
        good = self.home / 'editor' / '.tmp7zTxGe.md'
        self.assertTrue(self.editor.is_codex_draft(str(good)))
        for bad in (self.home / '.tmp7zTxGe.md', self.home / 'editor' / 'notes.md',
                    self.home / 'editor' / '.tmp7zTxGe.txt', self.home / 'other' / 'editor' / '.tmp7zTxGe.md',
                    Path('/tmp/.tmp7zTxGe.md')):
            self.assertFalse(self.editor.is_codex_draft(str(bad)), bad)

    def test_codex_home_via_symlink_or_dots_still_matches(self):
        link = self.home.parent / f'{self.home.name}-link'
        link.symlink_to(self.home)
        self.addCleanup(link.unlink)
        with patch.dict(os.environ, {'CODEX_HOME': str(link)}):
            self.assertTrue(self.editor.is_codex_draft(str(self.home / 'editor' / '.tmp7zTxGe.md')))
        self.assertTrue(self.editor.is_codex_draft(str(self.home / 'editor' / '..' / 'editor' / '.tmp7zTxGe.md')))

    def test_missing_fallback_editor_is_reported(self):
        with patch.object(self.editor.sys, 'argv', ['codex-editor', '/tmp/COMMIT_EDITMSG']), \
                patch.object(bridge, 'user_editor', side_effect=FileNotFoundError), patch('sys.stderr'):
            self.assertEqual(self.editor.main(), 1)

    def test_other_files_open_in_a_normal_editor(self):
        with patch.object(self.editor.sys, 'argv', ['codex-editor', '/tmp/COMMIT_EDITMSG']), \
                patch.object(self.editor, 'take_pending', return_value=b'Hallo') as take, \
                patch.object(bridge, 'user_editor', side_effect=SystemExit(0)) as user:
            with self.assertRaises(SystemExit):
                self.editor.main()
        self.assertEqual(user.call_args.args[0], ['/tmp/COMMIT_EDITMSG'])
        take.assert_not_called()

    def test_own_ctrl_g_opens_the_normal_editor(self):
        path = self.home / 'editor' / '.tmpAbC123.md'
        path.write_bytes(b'vorher')
        path.chmod(0o600)
        with patch.object(self.editor.sys, 'argv', ['codex-editor', str(path)]), \
                patch.object(self.editor, 'take_pending', return_value=None), \
                patch.object(bridge, 'user_editor', side_effect=SystemExit(0)) as user:
            with self.assertRaises(SystemExit):
                self.editor.main()
        self.assertEqual(user.call_args.args[0], [str(path)])
        self.assertEqual(path.read_bytes(), b'vorher')

    def test_relay_text_lands_in_the_codex_draft(self):
        path = self.home / 'editor' / '.tmpAbC123.md'
        path.write_bytes(b'vorher')
        path.chmod(0o600)
        with patch.object(self.editor.sys, 'argv', ['codex-editor', str(path)]), \
                patch.object(self.editor, 'take_pending', return_value=b'Hallo Codex'):
            self.assertEqual(self.editor.main(), 0)
        self.assertEqual(path.read_bytes(), b'vorher\n\nHallo Codex')

    def test_failure_leaves_the_draft_and_reports(self):
        path = self.home / 'editor' / '.tmpAbC123.md'
        path.write_bytes(b'vorher')
        path.chmod(0o644)  # readable by others: refused
        with patch.object(self.editor.sys, 'argv', ['codex-editor', str(path)]), \
                patch.object(self.editor, 'take_pending', return_value=b'Hallo'), patch('sys.stderr'), \
                patch.object(bridge, 'give_back') as give_back:
            self.assertEqual(self.editor.main(), 1)
        self.assertEqual(path.read_bytes(), b'vorher')
        give_back.assert_called_once_with()

    def test_cwd_codex_editor_draft_is_accepted_and_folder_tightened(self):
        """codex-cli 0.177+ writes drafts under <cwd>/.codex/editor/.tmpXXXXXX.md with caller umask."""
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work)
        ed_dir = work / '.codex/editor'
        ed_dir.mkdir(parents=True)
        ed_dir.chmod(0o755)
        path = ed_dir / '.tmpXyZ789.md'
        path.write_bytes(b'vorher')
        path.chmod(0o600)
        with patch.object(self.editor.Path, 'cwd', return_value=work), \
                patch.object(self.editor.sys, 'argv', ['codex-editor', str(path)]), \
                patch.object(self.editor, 'take_pending', return_value=b'Hallo Codex 0.177'):
            self.assertEqual(self.editor.main(), 0)
        self.assertEqual(path.read_bytes(), b'vorher\n\nHallo Codex 0.177')
        self.assertEqual(stat.S_IMODE(ed_dir.stat().st_mode), 0o700)

    def test_a_link_in_the_project_never_changes_the_folder_it_leads_to(self):
        """The fault: a cloned project with .codex/editor as a link made any folder of the user 0700."""
        for link in ('.codex/editor', '.codex'):
            with self.subTest(link=link):
                base = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, base)
                work, other = base / 'project', base / 'public'
                target = other if link == '.codex/editor' else other / 'editor'
                target.mkdir(parents=True)
                target.chmod(0o755)
                (work / link).parent.mkdir(parents=True)
                (work / link).symlink_to(other)
                path = work / '.codex/editor/.tmpXyZ789.md'
                path.write_bytes(b'vorher')
                path.chmod(0o600)
                with patch.object(self.editor.Path, 'cwd', return_value=work), \
                        patch.object(self.editor.sys, 'argv', ['codex-editor', str(path)]), \
                        patch.object(self.editor, 'take_pending', return_value=b'Hallo'), patch('sys.stderr'), \
                        patch.object(bridge, 'give_back') as give_back:
                    self.assertEqual(self.editor.main(), 1)
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)
                self.assertEqual(path.read_bytes(), b'vorher')
                give_back.assert_called_once_with()


class AgentTableTests(unittest.TestCase):
    """bridge.AGENTS is the one place that knows each terminal agent: name, editor key, draft file name."""

    def test_editor_keys_are_single_control_keys_never_letters(self):
        import bridge
        for name, agent in bridge.AGENTS.items():
            self.assertTrue(agent.key, name)
            # one control key each (ESC + control is Alt+key): a key press that cannot type a letter by itself
            self.assertTrue(all(b < 0x20 for b in agent.key), name)

    def test_draft_patterns(self):
        import bridge
        opencode, aider = bridge.AGENTS['opencode'].draft, bridge.AGENTS['aider'].draft
        agy, pi = bridge.AGENTS['agy'].draft, bridge.AGENTS['pi'].draft
        omp, grok = bridge.AGENTS['omp'].draft, bridge.AGENTS['grok'].draft
        self.assertTrue(opencode.fullmatch('1795426085387.md'))
        self.assertTrue(aider.fullmatch('tmpa1b_c9z0.md'))
        self.assertTrue(agy.fullmatch('jetski-prompt-123456789.txt'))
        self.assertTrue(agy.fullmatch('jetski-prompt-0.txt'))
        self.assertTrue(agy.fullmatch('antigravity-prompt-123456789.txt'))
        self.assertTrue(agy.fullmatch('antigravity-prompt-0.txt'))
        self.assertTrue(pi.fullmatch('pi-editor-eUJRa9/prompt.md'))
        self.assertTrue(pi.fullmatch('pi-editor-Ab_1-9/prompt.md'))
        self.assertTrue(omp.fullmatch('omp-editor-160ba8b328e41f11.omp.md'))
        self.assertTrue(omp.fullmatch('omp-editor-160ba8b328e41f11.md'))  # the answer field of a question
        for bad in ('1795426085387.txt', '../1795426085387.md', '179542608538.md', 'x1795426085387.md'):
            self.assertFalse(opencode.fullmatch(bad), bad)
        for bad in ('tmpa1b_c9z.md', 'tmpA1B_C9Z0.md', 'tmpa1b_c9z0.txt', 'foo/tmpa1b_c9z0.md'):
            self.assertFalse(aider.fullmatch(bad), bad)
        for bad in ('jetski-prompt-.txt', 'jetski-prompt-abc.txt', 'jetski-prompt-123.md',
                    '../jetski-prompt-123.txt', 'foo/jetski-prompt-123.txt',
                    'antigravity-prompt-.txt', 'antigravity-prompt-abc.txt', 'antigravity-prompt-123.md',
                    '../antigravity-prompt-123.txt', 'foo/antigravity-prompt-123.txt'):
            self.assertFalse(agy.fullmatch(bad), bad)
        for bad in ('prompt.md', 'pi-editor-short/prompt.md', 'pi-editor-eUJRa9/other.md',
                    '../pi-editor-eUJRa9/prompt.md', 'a/pi-editor-eUJRa9/prompt.md', 'pi-editor-eUJRa9/../prompt.md'):
            self.assertFalse(pi.fullmatch(bad), bad)
        for bad in ('omp-editor-.omp.md', 'omp-editor-160ba8b328e41f1.omp.md', 'omp-editor-160ba8b328e41f11.txt',
                    '../omp-editor-160ba8b328e41f11.omp.md', 'foo/omp-editor-160ba8b328e41f11.omp.md'):
            self.assertFalse(omp.fullmatch(bad), bad)
        self.assertTrue(grok.fullmatch('grok-prompt-0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d.md'))
        for bad in ('grok-prompt-.md', 'grok-prompt-0a1b2c3d4e5f4a6b8c7d9e0f1a2b3c4d.md',
                    'grok-prompt-0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d.txt',
                    '../grok-prompt-0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d.md',
                    'foo/grok-prompt-0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d.md'):
            self.assertFalse(grok.fullmatch(bad), bad)


class DraftEditorTests(unittest.TestCase):
    """OpenCode and Aider write their draft into $TMPDIR, a private folder agent-voice made in the runtime folder."""

    def setUp(self):
        import bridge
        self.editor = load_script('draft_editor', 'draft-editor')
        self.runtime = private_runtime(self)
        self.folder = self.runtime / 'whisptastic-opencode.Ab12Cd34'
        self.folder.mkdir(mode=0o700)
        for p in (patch.object(self.editor, 'runtime_dir', return_value=self.runtime),
                  patch.dict(os.environ, {'WHISPTASTIC_AGENT_TMP': str(self.folder)}),
                  patch.object(bridge, 'drop_typeahead'), patch.object(self.editor.os, 'isatty', return_value=True)):
            p.start()
            self.addCleanup(p.stop)
        self.draft = self.folder / '1795426085387.md'
        self.draft.write_bytes(b'vorher')

    def run_editor(self, *args, pending=b'Hallo OpenCode'):
        with patch.object(self.editor.sys, 'argv', ['draft-editor', *args]), \
                patch.object(bridge, 'take_pending', return_value=pending) as take, \
                patch.object(bridge, 'user_editor', side_effect=SystemExit(0)) as user, patch('sys.stderr'):
            try:
                code = self.editor.main()
            except SystemExit:
                code = 'user editor'
        return code, take, user

    def test_relay_text_lands_in_the_draft_and_the_file_becomes_private(self):
        self.draft.chmod(0o644)  # OpenCode writes with the user's umask
        code, _, _ = self.run_editor('--agent=opencode', str(self.draft))
        self.assertEqual(code, 0)
        self.assertEqual(self.draft.read_bytes(), b'vorher\n\nHallo OpenCode')
        self.assertEqual(stat.S_IMODE(self.draft.stat().st_mode), 0o600)

    def test_own_editor_key_opens_the_normal_editor_without_our_argument(self):
        code, _, user = self.run_editor('--agent=opencode', str(self.draft), pending=None)
        self.assertEqual(code, 'user editor')
        self.assertEqual(user.call_args.args[0], [str(self.draft)])
        self.assertEqual(self.draft.read_bytes(), b'vorher')

    def test_other_files_open_in_a_normal_editor(self):
        for args in (['--agent=opencode', '/tmp/COMMIT_EDITMSG'], ['--agent=opencode', 'a', 'b'], ['/tmp/x.md'],
                     ['--agent=claude', str(self.draft)], ['--agent=nobody', str(self.draft)]):
            code, take, user = self.run_editor(*args)
            self.assertEqual(code, 'user editor', args)
            take.assert_not_called()
            expected = args[1:] if args[0].startswith('--agent=') else args
            self.assertEqual(user.call_args.args[0], expected, args)

    def test_only_this_sessions_folder_of_this_agent_is_accepted(self):
        other = self.runtime / 'whisptastic-opencode.Zz99Yy88'
        aider = self.runtime / 'whisptastic-aider.Ab12Cd34'
        for folder in (other, aider):
            folder.mkdir(mode=0o700)
        cases = [(other / '1795426085387.md', 'opencode'),  # another session
                 (aider / 'tmpa1b_c9z0.md', 'aider'),  # this session is OpenCode's
                 (self.folder / 'tmpa1b_c9z0.md', 'opencode'),  # Aider's name in OpenCode's folder
                 (self.folder / '..' / 'whisptastic-opencode.Ab12Cd34' / 'x.md', 'opencode')]
        for path, name in cases:
            self.assertIsNone(self.editor.draft_relative(name, self.editor.AGENTS[name], str(path)), path)
        self.assertIsNotNone(self.editor.draft_relative('opencode', self.editor.AGENTS['opencode'], str(self.draft)))
        self.assertIsNotNone(self.editor.draft_relative('opencode', self.editor.AGENTS['opencode'],
                                                          str(self.folder / '..' / self.folder.name / self.draft.name)))
        self.assertIsNone(self.editor.draft_relative('opencode', self.editor.AGENTS['opencode'], self.draft.name))

    def test_folder_must_be_ours_by_name_place_and_mode(self):
        for value in ('', 'relative/whisptastic-opencode.Ab12Cd34', '/tmp/whisptastic-opencode.Ab12Cd34',
                      str(self.runtime / 'whisptastic-opencode.short'), str(self.runtime / 'whisptastic-aider.Ab12Cd34'),
                      str(self.runtime / 'whisptastic-opencode.Ab12/d34')):
            with patch.dict(os.environ, {'WHISPTASTIC_AGENT_TMP': value}):
                with self.assertRaises(backend.VoiceError, msg=value):
                    self.editor.own_folder('opencode')
        self.folder.chmod(0o755)  # readable by others: refused, the dictation is given back
        with patch.object(bridge, 'give_back') as give_back:
            code, _, _ = self.run_editor('--agent=opencode', str(self.draft))
        self.assertEqual(code, 1)
        give_back.assert_called_once_with()
        self.assertEqual(self.draft.read_bytes(), b'vorher')

    def test_symlinked_or_linked_draft_is_refused(self):
        target = self.runtime / 'elsewhere.md'
        target.write_bytes(b'fremd')
        self.draft.unlink()
        self.draft.symlink_to(target)
        with patch.object(bridge, 'give_back') as give_back:
            code, _, _ = self.run_editor('--agent=opencode', str(self.draft))
        self.assertEqual((code, target.read_bytes()), (1, b'fremd'))
        give_back.assert_called_once()
        self.draft.unlink()
        os.link(target, self.draft)
        with patch.object(bridge, 'give_back'):
            code, _, _ = self.run_editor('--agent=opencode', str(self.draft))
        self.assertEqual((code, target.read_bytes()), (1, b'fremd'))

    def test_pi_nested_draft_is_appended_and_hardened(self):
        folder = self.runtime / 'whisptastic-pi.Ab12Cd34'
        folder.mkdir(mode=0o700)
        sub = folder / 'pi-editor-eUJRa9'
        sub.mkdir(mode=0o700)
        draft = sub / 'prompt.md'
        draft.write_bytes(b'vorher')
        draft.chmod(0o644)
        with patch.dict(os.environ, {'WHISPTASTIC_AGENT_TMP': str(folder)}):
            code, _, _ = self.run_editor('--agent=pi', str(draft), pending=b'Hallo Pi')
        self.assertEqual(code, 0)
        self.assertEqual(draft.read_bytes(), b'vorher\n\nHallo Pi')
        self.assertEqual(stat.S_IMODE(draft.stat().st_mode), 0o600)

        # A world-readable subdirectory or symlinked subdirectory must be refused.
        sub.chmod(0o755)
        with patch.dict(os.environ, {'WHISPTASTIC_AGENT_TMP': str(folder)}), \
                patch.object(bridge, 'give_back') as give_back:
            code, _, _ = self.run_editor('--agent=pi', str(draft), pending=b'Nochmals')
        self.assertEqual(code, 1)
        give_back.assert_called_once_with()
        self.assertEqual(draft.read_bytes(), b'vorher\n\nHallo Pi')

        target_dir = self.runtime / 'elsewhere-dir'
        target_dir.mkdir(mode=0o700)
        (target_dir / 'prompt.md').write_bytes(b'fremd')
        sym_sub = folder / 'pi-editor-Sym123'
        sym_sub.symlink_to(target_dir)
        with patch.dict(os.environ, {'WHISPTASTIC_AGENT_TMP': str(folder)}), \
                patch.object(bridge, 'give_back') as give_back:
            code, _, _ = self.run_editor('--agent=pi', str(sym_sub / 'prompt.md'), pending=b'Geheim')
        self.assertEqual(code, 1)
        give_back.assert_called_once_with()
        self.assertEqual((target_dir / 'prompt.md').read_bytes(), b'fremd')


class AgentRelayTests(unittest.TestCase):
    """relay.py --agent NAME presses that agent's editor key, and holds the text while the agent is busy."""

    def setUp(self):
        import bridge
        self.relay = relay
        self.runtime = private_runtime(self)
        start_daemon(self, self.runtime)

    def test_usage(self):
        with patch('sys.stderr'):
            for argv in (['relay.py', '--agent', 'nobody', '--', '/bin/true'], ['relay.py', '--agent', 'aider', '/bin/true'],
                         ['relay.py', '--agent', '--', '/bin/true'], ['relay.py', '--agent', 'aider', '--', 'true']):
                self.assertEqual(self.relay.main(argv), 2, argv)

    def test_agent_key_and_host_come_from_the_table(self):
        import bridge
        with patch.object(self.relay, 'Relay') as relay, patch.object(self.relay.os, 'isatty', return_value=True):
            relay.return_value.run.return_value = 0
            self.relay.main(['relay.py', '--agent', 'aider', '--', '/usr/bin/aider', '-v'])
            relay.assert_called_with('Aider', ['/usr/bin/aider', '-v'], bridge.AGENTS['aider'].key, True,
                                    bridge.AGENTS['aider'].question)
            self.relay.main(['relay.py', '--agent', 'opencode', '--', '/usr/bin/opencode'])
            relay.assert_called_with('OpenCode', ['/usr/bin/opencode'], bridge.AGENTS['opencode'].key, False, None)
            self.relay.main(['relay.py', '--agent', 'agy', '--', '/usr/bin/agy'])
            relay.assert_called_with('Antigravity', ['/usr/bin/agy'], bridge.AGENTS['agy'].key, False, None)
            self.relay.main(['relay.py', '--agent', 'pi', '--', '/usr/bin/pi'])
            relay.assert_called_with('Pi', ['/usr/bin/pi'], bridge.AGENTS['pi'].key, False, None)
            self.relay.main(['relay.py', '--agent', 'grok', '--', '/usr/bin/grok'])
            relay.assert_called_with('Grok', ['/usr/bin/grok'], bridge.AGENTS['grok'].key, False, None)
            self.relay.main(['relay.py', 'Claude Code', '--', '/usr/bin/claude'])  # launchers before 1.11.0
            relay.assert_called_with('Claude Code', ['/usr/bin/claude'], b'\x07', False, None)

    def test_text_waits_while_the_agent_reads_lines_not_keys(self):
        import bridge
        import tty
        r = self.relay.Relay('Aider', ['/bin/true'], bridge.AGENTS['aider'].key)
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        r.master = master  # a fresh pseudo terminal is in line mode, like Aider while it answers
        with patch.dict(os.environ, {'WHISPTASTIC_RELAY': r.relay_id}):
            r.box.put(b'Hallo')
            with patch.object(self.relay, 'notify') as notify:
                r.deliver()
                self.assertEqual(bytes(r.to_agent), b'')  # ^X^E would be echoed into the answer
                self.assertTrue(r.waiting)
                notify.assert_called_once_with(i18n.t('relay.agent_busy'))
                r.check_delivery()
                self.assertEqual(bytes(r.to_agent), b'')
                self.assertIsNone(bridge.take_pending())  # held outside the take window
                tty.setraw(slave)  # back at the prompt
                r.check_delivery()
            self.assertEqual(bytes(r.to_agent), b'\x18\x05')
            self.assertIsNone(r.waiting)
            self.assertEqual(bridge.take_pending(), b'Hallo')

    def test_aider_running_a_program_counts_as_busy(self):
        import tty
        r = self.relay.Relay('Aider', ['/bin/true'], b'\x18\x05', alone=True)
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        tty.setraw(slave)  # bash and vim read keys one by one as well
        r.master, r.pid = master, os.getpid()
        with patch.object(self.relay, 'children', side_effect=[[4242], [4243]]):
            self.assertTrue(r.agent_busy())  # keeper -> Aider -> bash: Ctrl+X Ctrl+E would run its line
        with patch.object(self.relay, 'children', side_effect=[[4242], []]):
            self.assertFalse(r.agent_busy())
        r.alone = False  # OpenCode keeps helpers running all the time, its key is harmless elsewhere
        with patch.object(self.relay, 'children', side_effect=AssertionError):
            self.assertFalse(r.agent_busy())

    def test_aider_question_counts_as_busy(self):
        import bridge
        import tty
        aider = bridge.AGENTS['aider']
        r = self.relay.Relay('Aider', ['/bin/true'], aider.key, question=aider.question)
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        tty.setraw(slave)
        r.master = master
        reads = []
        with patch.object(os, 'read', side_effect=lambda fd, n: reads.pop(0)), \
                patch.object(os, 'write', side_effect=lambda fd, data: len(data)):
            def shown(data):
                reads.append(data)
                self.assertTrue(r.from_agent())
            # measured with aider 0.86.2: the question, then prompt_toolkit redraws the same line
            shown(b'Tokens: 597 sent.\r\n\x1b[7mgreet.py\x1b[0m\r\n\x1b[?2004h\x1b[?25l\x1b[0m\x1b[J\x1b[0;38;5;40m'
                  b'Create new file? (Y)es/(N)o [Yes]:   \r\x1b[119C \r\x1b[35C\x1b[?7h\x1b[0m')
            self.assertTrue(r.agent_busy())  # ^X^E would put the dictation into the answer
            shown(b'\x1b[0;38;5;40my\x1b[0m')  # the answer typed so far, still in the same line
            self.assertTrue(r.agent_busy())
            shown(b'\r\n\x1b[?2004l\x1b[0mApplied edit to greet.py\r\n\x1b[?2004h\x1b[0m> \x1b[?7h')
            self.assertFalse(r.agent_busy())  # back at the prompt
            shown(b'\x1b]0;(Y)es/(N)o\x07')  # an escape sequence does not count as a question
            self.assertFalse(r.agent_busy())
        r.question = None  # OpenCode asks in dialogs, where its editor key does nothing
        r.shown = b'Create new file? (Y)es/(N)o [Yes]: '
        self.assertFalse(r.agent_busy())

    def test_children_reads_proc(self):
        child = subprocess.Popen(['/usr/bin/sleep', '5'])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.assertIn(child.pid, self.relay.children(os.getpid()))
        self.assertEqual(self.relay.children([999999999]), [])


class RelayCodexRetryTests(unittest.TestCase):
    """The approved offline Codex fix retries only while the handover is safe."""

    def setUp(self):
        import bridge
        self.bridge = bridge
        self.relay = relay
        self.runtime = private_runtime(self)
        self.daemon = start_daemon(self, self.runtime)
        agent = bridge.AGENTS['codex']
        self.r = self.relay.Relay(agent.host, ['/bin/true'], agent.key, retry_key=agent.retry_key)
        self.r.window = Mock(send=Mock(return_value=True), poll=Mock(return_value=True), child=Mock(), closes=False, hides=False)
        self.r.box.put(b'Hallo')
        self.r.deliver()
        # the clock the daemon reads as well; whole, so that a step of 4.5 s is not rounded to just under it
        self.start = int(time.monotonic())
        self.r.delivery = (self.start + bridge.TAKE_SECONDS, self.start)
        self.r.to_agent.clear()

    def check_at(self, elapsed):
        with patch.object(self.relay.time, 'monotonic', return_value=self.start + elapsed):
            self.r.check_delivery()

    def test_unclaimed_delivery_retries_once_at_each_threshold(self):
        for elapsed, expected in ((1.99, b''), (2.0, b'\x07'), (2.5, b'\x07'),
                                  (4.49, b'\x07'), (4.5, b'\x07\x07'), (5.0, b'\x07\x07')):
            self.check_at(elapsed)
            self.assertEqual(bytes(self.r.to_agent), expected)

    def test_claimed_or_missing_delivery_is_not_retried(self):
        self.check_at(2.0)
        self.assertEqual(bytes(self.r.to_agent), b'\x07')
        with patch.dict(os.environ, {'WHISPTASTIC_RELAY': self.r.relay_id}):
            self.assertEqual(self.bridge.take_pending(), b'Hallo')
            self.check_at(4.5)
            self.assertEqual(bytes(self.r.to_agent), b'\x07')
            self.bridge.taken()
        self.check_at(5.0)
        self.assertEqual(bytes(self.r.to_agent), b'\x07')

    def test_other_agents_do_not_retry(self):
        self.assertEqual([name for name, agent in self.bridge.AGENTS.items() if agent.retry_key], ['codex'])
        for name, agent in self.bridge.AGENTS.items():
            if name == 'codex':
                continue
            with self.subTest(agent=name):
                self.r.retry_key = agent.retry_key
                self.r.editor_key = agent.key
                self.check_at(2.0)
                self.check_at(4.5)
                self.assertEqual(bytes(self.r.to_agent), b'')

    def test_retry_waits_for_escape_gap_and_unblocked_agent(self):
        self.r.escape_at = self.start + 2.0
        self.check_at(2.0)
        self.assertEqual(bytes(self.r.to_agent), b'')
        with patch.object(self.r, 'blocked', return_value=self.bridge.WaitReason.EDITOR):
            self.check_at(2.2)
        self.assertEqual(bytes(self.r.to_agent), b'')
        self.check_at(2.2)
        self.assertEqual(bytes(self.r.to_agent), b'\x07')

    def test_overdue_retries_do_not_send_a_burst(self):
        with patch.object(self.r, 'blocked', return_value=self.bridge.WaitReason.EDITOR):
            self.check_at(2.0)
        self.check_at(4.5)
        self.check_at(4.6)
        self.assertEqual(bytes(self.r.to_agent), b'\x07')


class RelayHandoverTests(unittest.TestCase):
    """The relay reports the handover to the dictation window; a desktop notification only without a window."""

    def setUp(self):
        import bridge
        import ipc
        self.bridge = bridge
        self.ipc = ipc
        self.relay = relay
        self.runtime = private_runtime(self)
        self.daemon = start_daemon(self, self.runtime)
        self.r = self.relay.Relay('OpenCode', ['/bin/true'], bridge.AGENTS['opencode'].key)
        self.window = self.r.window = self.fake_window()
        env = patch.dict(os.environ, {'WHISPTASTIC_RELAY': self.r.relay_id})  # what the agent's editor sees
        env.start()
        self.addCleanup(env.stop)
        notify = patch.object(self.relay, 'notify')
        self.notify = notify.start()
        self.addCleanup(notify.stop)

    @staticmethod
    def fake_window(alive=True):
        return Mock(send=Mock(return_value=True), poll=Mock(return_value=alive), child=Mock(), closes=False, hides=False)

    def test_a_window_not_yet_started_when_the_agent_ends_never_starts(self):
        """A dictation key just before: its window would open, and record, with nothing left to dictate to."""
        window = self.bridge.Dictation()
        window.agent_ended()
        with patch.object(self.bridge, 'launch_window') as launch:
            window.start('OpenCode')
        launch.assert_not_called()

    def sent(self, window=None):
        return [c.args if len(c.args) > 1 and c.args[1] else c.args[0] for c in (window or self.window).send.call_args_list]

    def pending(self):
        self.r.box.put(b'Hallo')

    def held(self):
        """What the daemon holds of the relay's text."""
        return self.r.text_state()[0]

    @property
    def box(self):
        return self.daemon.boxes[self.r.relay_id]

    def draft_written(self):
        """The agent's editor takes the text and confirms it."""
        self.assertEqual(self.bridge.take_pending(), b'Hallo')
        self.bridge.taken()

    def editor_ended(self):
        """Without a word: the daemon notices its closed connection."""
        self.bridge._release()
        for _ in range(10000):
            if self.box.owner is None:
                return
            time.sleep(0.001)
        self.fail('the daemon did not notice the editor ending')

    def test_a_daemon_that_cannot_be_reached_returns_the_floating_copy(self):
        with patch.object(self.ipc, 'connect', side_effect=self.ipc.Gone('gone')):
            self.r.results.put((b'Hallo', False, self.window))
            self.r.handle_results()
        self.assert_returned()
        self.notify.assert_not_called()

    def finished_reply(self):
        self.addCleanup(self.r.drop_pending)
        self.window.hides = True
        self.r.results.put((b'Hallo', False, self.window))
        self.r.handle_results()

    def assert_returned(self):
        self.window.release_text.assert_called_once_with()
        self.window.close.assert_not_called()
        self.assertNotIn('done', self.sent())
        self.assertFalse(self.r.keys.block_enter)
        self.assertIsNone(self.r.window)

    def test_lost_waiting_reply_returns_the_copy(self):
        with patch.object(self.r, 'blocked', return_value='editor'):
            self.finished_reply()
            self.r.box.drop()
            self.r.check_delivery()
        self.assert_returned()
        self.assertFalse(self.r.to_agent)

    def test_failed_offer_does_not_retry_a_returned_copy(self):
        with patch.object(self.r.box, 'offer', side_effect=self.ipc.Gone('gone')):
            self.finished_reply()
        self.assert_returned()
        self.assertEqual(self.held(), 'none')
        with patch.object(self.relay.threading, 'Thread'):
            self.assertTrue(self.r.pressed())
        self.assertFalse(self.r.to_agent)

    def test_missing_after_editor_key_is_not_confirmation(self):
        self.finished_reply()
        self.r.box.drop()
        self.r.check_delivery()
        self.assert_returned()

    def test_missing_at_exit_still_returns_the_copy(self):
        self.finished_reply()
        self.r.box.drop()
        self.r.status = 0
        self.r.end_delivery()
        self.assert_returned()

    def test_a_locked_claim_blocks_publication_without_losing_the_new_reply(self):
        self.pending()
        self.assertEqual(self.bridge.take_pending(), b'Hallo')  # the editor still writes it
        self.finished_reply()
        self.assert_returned()
        self.assertEqual(self.held(), 'taking')
        self.assertFalse(self.r.to_agent)

    def test_confirmed_reply_closes_without_a_copy(self):
        self.finished_reply()
        self.draft_written()
        self.r.check_delivery()
        self.assertEqual(self.sent(), ['delivering', 'done'])
        self.window.release_text.assert_not_called()

    def test_a_hidden_window_gets_no_error_for_esc_to_close_and_the_desktop_is_told(self):
        """A window that shows nothing: the notification still comes, and Esc to the agent must not end the window
        that holds the text."""
        self.window.hides = True
        self.r.report('not_taken')
        self.notify.assert_called_once_with(
            'Text nicht übernommen\nDialog im Agenten schließen, dann [Strg+Leertaste] drücken.')
        self.r.escaped()
        self.window.close.assert_not_called()
        self.assertIs(self.r.window, self.window)

    def test_new_dictation_keeps_the_untaken_hidden_window(self):
        self.window.hides = True
        self.window.release_text.return_value = True
        self.pending()
        self.r.offered_again = True
        with patch.object(self.relay.threading, 'Thread'):
            self.assertTrue(self.r.pressed())
        self.window.close.assert_not_called()
        self.assertIsNone(self.r.window)
        self.assertIsNotNone(self.r.dictation)

    def test_cancelling_replacement_does_not_reoffer_the_old_text(self):
        self.window.hides = True
        self.window.release_text.return_value = True
        self.pending()
        self.r.offered_again = True
        with patch.object(self.relay.threading, 'Thread'):
            self.assertTrue(self.r.pressed())
            self.assertEqual(self.held(), 'none')
            window = self.r.dictation
            self.r.results.put((None, False, window))
            self.r.handle_results()
            self.assertTrue(self.r.pressed())
        self.assertIsNotNone(self.r.dictation)
        self.assertIsNone(self.r.delivery)

    def test_cancelling_replacement_without_hidden_copy_keeps_old_text_available(self):
        self.pending()
        self.r.offered_again = True
        with patch.object(self.relay.threading, 'Thread'):
            self.assertTrue(self.r.pressed())
            self.assertEqual(self.held(), 'held')
            window = self.r.dictation
            self.r.results.put((None, False, window))
            self.r.handle_results()
            self.assertFalse(self.r.pressed())
        self.assertIsNone(self.r.dictation)
        self.assertIsNotNone(self.r.delivery)

    def test_foreground_agent_that_survives_a_signal_keeps_its_input_and_dictation(self):
        for sig in (signal.SIGHUP, signal.SIGTERM):
            with self.subTest(signal=sig):
                self.r = self.relay.Relay('OpenCode', ['/bin/true'], self.bridge.AGENTS['opencode'].key)
                self.r.to_agent += b'typed input'
                self.r.signals.append(sig)
                with patch.object(self.r, 'send'), patch.object(self.relay, 'terminal_gone', return_value=False):
                    self.r.handle_signals()
                self.assertEqual(self.r.to_agent, b'typed input')
                with patch.object(self.relay.threading, 'Thread'):
                    self.assertTrue(self.r.pressed())
                self.assertIsNotNone(self.r.dictation)

    def signalled(self, sig=signal.SIGTERM):
        self.r.signals.append(sig)
        with patch.object(self.r, 'send') as send, patch.object(self.relay, 'terminal_gone', return_value=False):
            self.r.handle_signals()
        send.assert_called_once()

    def test_a_signal_takes_back_only_the_relays_editor_key(self):
        """The user's own Ctrl+Alt+G is the same bytes and stays, like everything typed around it."""
        for sig in (signal.SIGHUP, signal.SIGTERM):
            with self.subTest(signal=sig):
                self.setUp()
                key = self.r.editor_key
                self.pending()
                self.r.to_agent += b'a' + key + b'b'
                self.r.deliver()
                self.r.to_agent += b'c' + key + b'\r'
                self.signalled(sig)
                self.assertEqual(bytes(self.r.to_agent), b'a' + key + b'b' + b'c' + key + b'\r')
                self.assertTrue(self.r.waiting)
                self.assertFalse(self.r.keys.block_enter)
                self.r.check_delivery()
                self.assertIsNone(self.bridge.take_pending())  # not for the user's own key either

    def test_an_agent_that_survives_a_signal_gets_the_editor_key_once_later(self):
        now = [100.0]
        with patch.object(self.relay.time, 'monotonic', side_effect=lambda: now[0]):
            self.pending()
            self.r.deliver()
            self.signalled()
            now[0] += self.relay.ENDING_SECONDS - 0.1
            self.r.check_delivery()
            self.assertEqual(bytes(self.r.to_agent), b'')
            now[0] += 0.2
            self.r.check_delivery()
            self.r.check_delivery()
            self.assertEqual(bytes(self.r.to_agent), self.r.editor_key)
            self.draft_written()
            self.r.check_delivery()
        self.assertEqual(self.sent()[-1], 'done')

    def test_a_text_finished_after_the_signal_waits_too_and_returns_when_the_agent_ends(self):
        self.signalled()
        self.pending()
        self.r.deliver()
        self.assertEqual(bytes(self.r.to_agent), b'')
        self.r.status = 143
        self.r.release_windows()
        self.window.agent_ended.assert_called_once()

    def test_waiting_for_an_ending_agent_sends_no_notification(self):
        self.window.hides = True
        self.pending()
        self.r.deliver()
        self.signalled()
        self.notify.assert_not_called()

    def test_a_key_the_agent_already_has_keeps_its_delivery(self):
        """Taking the text back now would open the user's own editor on that key. Only a queued retry goes."""
        self.pending()
        self.r.deliver()
        self.r.key_sent = self.r.to_agent.sent(len(self.r.editor_key))
        self.r.to_agent.press(self.r.editor_key)
        self.signalled()
        self.assertEqual(bytes(self.r.to_agent), b'')
        self.assertIsNotNone(self.r.delivery)
        self.assertIsNone(self.r.waiting)

    def test_a_partly_written_queue_still_knows_its_editor_key(self):
        queue = self.relay.AgentInput()
        queue += b'ab'
        queue.press(b'\x1b\x07')
        queue += b'cd'
        self.assertFalse(queue.sent(1))
        self.assertTrue(queue.withdraw())
        self.assertEqual(bytes(queue), b'bcd')
        queue.press(b'\x1b\x07')
        self.assertTrue(queue.sent(4))  # up to the first half of the key
        self.assertFalse(queue.withdraw())
        self.assertEqual(bytes(queue), b'\x07')

    def test_foreground_key_bridge_keeps_queued_input_after_a_signal(self):
        bridge = self.relay.KeyBridge(['/bin/true'])
        bridge.to_agent += b'typed input'
        bridge.signals.append(signal.SIGTERM)
        with patch.object(bridge, 'send'):
            bridge.handle_signals()
        self.assertEqual(bridge.to_agent, b'typed input')

    def test_a_dictation_key_cannot_start_after_the_agent_ends_behind_the_shell(self):
        self.r.behind = True
        with patch.object(self.relay.threading, 'Thread'):
            self.assertFalse(self.r.pressed())
        self.assertIsNone(self.r.dictation)
        self.assertIsNone(self.r.delivery)

    def test_a_delivery_cannot_start_after_the_agent_is_ending(self):
        self.pending()
        for state, value in (('behind', True), ('hung_up', True), ('status', 0), ('ending', True)):
            with self.subTest(state=state):
                self.r.behind, self.r.hung_up, self.r.status, self.r.ending = False, False, None, False
                self.r.to_agent.clear()
                self.r.delivery = None
                setattr(self.r, state, value)
                self.r.deliver()
                self.assertFalse(self.r.to_agent)
                self.assertIsNone(self.r.delivery)
                self.assertEqual(self.held(), 'held')

    def test_new_dictation_waits_if_the_hidden_copy_cannot_be_released(self):
        self.window.hides = True
        self.window.release_text.return_value = False
        self.pending()
        self.r.offered_again = True
        with patch.object(self.relay.threading, 'Thread') as thread:
            self.assertFalse(self.r.pressed())
        self.assertIs(self.r.window, self.window)
        self.assertEqual(self.held(), 'held')
        self.assertIsNone(self.r.dictation)
        thread.assert_not_called()

    def test_new_dictation_keeps_an_expired_hidden_copy_before_removing_the_pending_file(self):
        self.window.hides = True
        self.window.release_text.return_value = True
        self.pending()
        self.box.touched -= self.bridge.KEEP_SECONDS + 1
        with patch.object(self.relay.threading, 'Thread'):
            self.assertTrue(self.r.pressed())
        self.window.close.assert_not_called()
        self.assertEqual(self.held(), 'none')
        self.assertIsNotNone(self.r.dictation)

    def test_new_dictation_closes_a_hidden_window_after_the_text_was_taken(self):
        self.window.hides = True
        with patch.object(self.relay.threading, 'Thread'):
            self.assertTrue(self.r.pressed())
        self.window.close.assert_called_once()
        self.assertIsNotNone(self.r.dictation)

    def test_ctrl_z_leaves_a_hidden_window_with_the_text_the_agent_has_not_taken(self):
        """Asked for: the text stays until the agent took it. The agent may still end while stopped or after fg."""
        self.window.hides = True
        dictation = self.r.dictation = self.fake_window()
        dictation.poll.return_value = False
        self.window.poll.return_value = False
        self.r.pid, self.r.master = 999999999, -1
        with patch.object(self.relay.os, 'killpg'), patch.object(self.relay.termios, 'tcgetattr'), \
                patch.object(self.r, 'raw'), patch.object(self.r, 'restore'), patch.object(self.r, 'send'), \
                patch.object(self.relay.select, 'select', return_value=([], [], [])), \
                patch.object(self.relay, 'window_size', return_value=None):
            self.r.suspend()
        self.window.close.assert_not_called()
        dictation.close.assert_called_once()  # a window still recording is ended as before
        self.assertIs(self.r.window, self.window)

    def test_report_goes_to_the_window_and_falls_back_to_a_notification(self):
        self.r.report('late')
        self.r.report('not_taken')
        self.assertEqual(self.sent(), ['late', 'not_taken'])
        self.notify.assert_not_called()
        self.window.send.return_value = False  # closed with ×, crashed or not reading
        self.r.report('not_taken')
        self.window.close.assert_called_once()
        self.assertIsNone(self.r.window)
        self.assertEqual(self.r.closing, [self.window])
        self.notify.assert_called_once_with(
            'Text nicht übernommen\nDialog im Agenten schließen, dann [Strg+Leertaste] drücken.')
        self.r.report('late')
        self.r.report('done')
        self.r.report('waiting', 'editor')
        self.assertEqual(self.notify.call_args_list[1:], [unittest.mock.call(i18n.t('relay.editor_open'))])

    def test_slow_handover_turns_late_then_not_taken_then_done(self):
        self.pending()
        self.r.deliver()
        self.assertEqual(bytes(self.r.to_agent), b'\x1b\x07')
        self.assertEqual(self.sent(), ['delivering'])
        self.assertEqual((self.relay.LATE_SECONDS, self.relay.FAIL_SECONDS), (2, 6))
        self.assertLess(self.relay.FAIL_SECONDS, self.relay.TAKE_SECONDS)
        start = self.r.delivery[1]
        for elapsed, expected in ((1, []), (2.1, ['late']), (3, []), (6.1, ['not_taken']), (7, [])):
            with patch.object(self.relay.time, 'monotonic', return_value=start + elapsed):
                self.window.send.reset_mock()
                self.r.check_delivery()
                self.assertEqual(self.sent(), expected, elapsed)
        self.draft_written()  # the agent took it after all, before TAKE_SECONDS
        with patch.object(self.relay.time, 'monotonic', return_value=start + 7.5):
            self.r.check_delivery()
        self.assertEqual(self.sent(), ['done'])
        self.assertIsNone(self.r.delivery)
        self.notify.assert_not_called()

    def test_the_editor_key_waits_after_an_escape(self):
        """Asked for: the text lands. Esc and Ctrl+G read together are Alt+Ctrl+G, which opens no editor."""
        self.r = self.relay.Relay('Claude Code', ['/bin/true'], self.bridge.AGENTS['claude'].key)
        self.r.window = self.window
        self.pending()
        start = time.monotonic()
        with patch.object(self.relay.time, 'monotonic', side_effect=lambda: start):
            self.r.keys.feed(b'\x1b')
            self.r.deliver()  # the Esc is still held back: it may start a key sequence
            self.assertEqual(bytes(self.r.to_agent), b'')
            self.r.keys.flush()
            self.r.escape_at = start  # what the loop notes when it hands the Esc to the agent
            self.r.check_delivery()
            self.assertEqual(bytes(self.r.to_agent), b'')
            start += self.relay.ESCAPE_GAP + 0.001  # the bare gap can round to just below it
            self.r.check_delivery()
        self.assertEqual(bytes(self.r.to_agent), b'\x07')
        self.assertEqual(self.sent(), ['delivering'])

    def test_enter_waits_with_the_text_after_an_escape_but_not_for_a_busy_agent(self):
        """Asked for: Enter does not pass before the editor key during the Esc delay. A busy agent still gets it."""
        self.r = self.relay.Relay('Claude Code', ['/bin/true'], self.bridge.AGENTS['claude'].key)
        self.r.window = self.window
        self.pending()
        with patch.object(self.relay.time, 'monotonic', return_value=100.0):
            self.r.escape_at = 100.0
            self.r.deliver()
            self.assertEqual(self.r.keys.feed(b'\r'), (b'', 0))
            with patch.object(self.r, 'blocked', return_value='busy'):
                self.r.check_delivery()
                self.assertEqual(self.r.keys.feed(b'\r'), (b'\r', 0))  # the question it asks needs an answer
            self.r.check_delivery()  # answered, the Esc just sent
            self.assertEqual(self.r.keys.feed(b'\r'), (b'', 0))
        with patch.object(self.relay.time, 'monotonic', return_value=100.2):
            self.r.check_delivery()
        self.assertEqual(bytes(self.r.to_agent), b'\x07')
        self.assertEqual(self.r.keys.feed(b'\r'), (b'', 0))  # until the agent's editor took the text

    def test_a_waiting_text_that_is_gone_is_reported_at_once(self):
        """Asked for: a dictation never ends in silence."""
        self.pending()
        with patch.object(self.r, 'blocked', return_value='editor'):
            self.r.deliver()
            self.r.box.drop()
            self.r.check_delivery()
        self.assertEqual(self.sent(), [('waiting', 'editor'), 'failed'])
        self.assertFalse(self.r.keys.block_enter)  # the user can send again

    def test_a_daemon_lost_before_an_editor_took_the_text_is_not_reported_done(self):
        """Fault: without a window copy, as when the text is offered again, the relay said done."""
        self.pending()
        self.r.deliver()
        with patch.object(self.r.box, 'look', side_effect=self.ipc.Gone('gone')):
            self.r.check_delivery()
        self.assertEqual(self.sent(), ['delivering', 'failed'])

    def test_an_editor_answered_too_late_gives_the_text_back(self):
        """Asked for: a finished text is dropped only after its receiver confirms it ."""
        self.pending()
        self.r.deliver()
        stall = threading.Event()
        self.addCleanup(stall.set)
        take = self.daemon.editor_call

        def slow(box, link, request):
            if request.get('call') == 'take':
                stall.wait(10)
            return take(box, link, request)

        with patch.object(self.daemon, 'editor_call', slow), patch.object(self.ipc, 'ANSWER_SECONDS', 0.2):
            self.assertIsNone(self.bridge.take_pending())
            stall.set()
            deadline = time.monotonic() + 5
            while not (self.box.state == 'held' and time.monotonic() - self.box.touched > self.relay.TAKE_SECONDS):
                self.assertLess(time.monotonic(), deadline, 'the text stayed with the editor that gave up')
                time.sleep(0.01)
        self.assertEqual(self.box.text, 'Hallo')

    def test_a_session_older_than_the_daemon_is_told_to_restart(self):
        """Asked for: conflict diagnostics. "Failed" would not say that only a restart of the session helps."""
        self.r.results.put((None, self.ipc.OtherVersion('Restart the session.'), Mock(child=None)))
        self.r.handle_results()
        self.notify.assert_called_once_with('Restart the session.')

    def test_a_given_back_text_is_not_reported_done(self):
        """Asked for: a finished text is dropped only after its receiver confirms it ."""
        self.pending()
        self.r.deliver()
        self.assertEqual(self.bridge.take_pending(), b'Hallo')
        self.bridge.give_back()  # the draft could not take it
        start = self.r.delivery[1]
        with patch.object(self.relay.time, 'monotonic', return_value=start + self.relay.TAKE_SECONDS + 1):
            self.r.check_delivery()
        self.assertEqual(self.sent(), ['delivering', 'not_taken'])
        self.assertEqual(self.box.text, 'Hallo')

    def test_enter_passes_again_when_the_text_is_gone_after_the_escape_gap(self):
        """Review finding: a failed handover left Enter swallowed until the next dictation."""
        self.pending()
        with patch.object(self.relay.time, 'monotonic', return_value=100.0):
            self.r.escape_at = 100.0
            self.r.deliver()
        self.r.box.drop()
        with patch.object(self.relay.time, 'monotonic', return_value=100.2):
            self.r.check_delivery()
        self.assertEqual(self.sent(), ['failed'])
        self.assertEqual(self.r.keys.feed(b'\r'), (b'\r', 0))

    def test_claim_during_deadline_check_is_not_offered_twice(self):
        """Release review: the editor can claim the text between the relay's look and withhold calls."""
        self.pending()
        self.r.deliver()
        deadline, start = self.r.delivery
        self.r.delivery = deadline - self.relay.TAKE_SECONDS - 1, start
        withhold = self.r.box.withhold

        def claim_before_withhold():
            self.assertEqual(self.bridge.take_pending(), b'Hallo')
            withhold()

        with patch.object(self.r.box, 'withhold', side_effect=claim_before_withhold):
            self.r.check_delivery()
        self.assertIsNotNone(self.r.delivery)
        self.bridge.taken()
        self.r.check_delivery()
        self.assertEqual(self.sent(), ['delivering', 'done'])

    def test_a_text_taken_right_at_the_deadline_is_done(self):
        """Asked for: the window tells the truth. The editor confirmed just before the relay looked."""
        self.pending()
        self.r.deliver()
        self.draft_written()
        late = self.r.delivery[1] + self.relay.TAKE_SECONDS + 1
        with patch.object(self.relay.time, 'monotonic', return_value=late):
            self.r.check_delivery()
        self.assertEqual(self.sent(), ['delivering', 'done'])

    def test_time_spent_stopped_does_not_count_for_the_handover(self):
        """Asked for: Ctrl+Z and fg in the middle of a handover lose nothing. The agent reads its editor key after fg."""
        self.pending()
        self.r.deliver()
        start = self.r.delivery[1]
        self.box.touched -= 60
        self.r.resume_delivery(60)
        with patch.object(self.relay.time, 'monotonic', return_value=start + 61):
            self.r.check_delivery()
        self.assertEqual(self.sent(), ['delivering'])
        self.assertEqual(self.bridge.take_pending(), b'Hallo')

    def test_deadline_reports_not_taken_once(self):
        self.pending()
        self.r.deliver()
        start = self.r.delivery[1]
        with patch.object(self.relay.time, 'monotonic', return_value=start + 9):
            self.r.check_delivery()  # straight past the deadline (the relay was stopped meanwhile)
        self.assertEqual(self.sent(), ['delivering', 'not_taken'])
        self.assertEqual(self.held(), 'held')  # offered again by the next key
        self.box.touched -= self.relay.TAKE_SECONDS + 1
        self.assertIsNone(self.bridge.take_pending())  # but never to the user's own editor key
        self.assertEqual(self.held(), 'held')

    def test_done_only_after_the_editor_wrote_the_draft(self):
        self.pending()
        self.r.deliver()
        self.assertEqual(self.bridge.take_pending(), b'Hallo')
        self.r.check_delivery()
        self.assertEqual(self.sent(), ['delivering'])  # taken but not yet written: a failed write must not say done
        self.bridge.taken()
        self.r.check_delivery()
        self.assertEqual(self.sent(), ['delivering', 'done'])

    def test_editor_that_died_after_taking_gives_the_text_back(self):
        self.pending()
        self.r.deliver()
        self.assertEqual(self.bridge.take_pending(), b'Hallo')
        late = self.r.delivery[1] + self.relay.TAKE_SECONDS + 1
        with patch.object(self.relay.time, 'monotonic', return_value=late):
            self.r.check_delivery()
        self.assertEqual(self.held(), 'taking')  # the editor still holds it (slow machine): never offered twice
        self.assertIsNotNone(self.r.delivery)
        self.editor_ended()  # without confirming
        with patch.object(self.relay.time, 'monotonic', return_value=late):
            self.r.check_delivery()
        self.assertEqual(self.sent(), ['delivering', 'not_taken'])
        self.assertEqual((self.box.state, self.box.text), ('held', 'Hallo'))  # the next key offers it again

    def not_taken(self):
        """A delivery the agent did not take (a dialog was open)."""
        self.pending()
        self.r.deliver()
        with patch.object(self.relay.time, 'monotonic', return_value=self.r.delivery[1] + self.relay.TAKE_SECONDS + 1):
            self.r.check_delivery()
        self.assertEqual(self.sent(), ['delivering', 'not_taken'])
        self.r.to_agent.clear()

    def test_escape_closes_the_error_window_and_inserts_nothing(self):
        self.not_taken()
        self.r.escaped()  # Esc went to the agent (closes its dialog) and closes the window too
        self.window.close.assert_called_once()
        self.assertIsNone(self.r.window)
        self.assertEqual(bytes(self.r.to_agent), b'')  # nothing typed, no editor key
        self.assertEqual(self.held(), 'held')  # kept for the next dictation key
        self.r.check_delivery()
        self.assertEqual(bytes(self.r.to_agent), b'')
        self.notify.assert_not_called()

    def test_escape_closes_a_failed_window(self):
        self.r.report('failed')
        self.r.escaped()
        self.window.close.assert_called_once()

    def test_escape_without_an_error_leaves_the_window(self):
        self.r.escaped()  # the agent's own Esc (Claude: interrupt) with nothing shown
        self.pending()
        self.r.deliver()
        self.r.escaped()  # while it is inserted
        self.r.report('waiting', 'busy')
        self.r.escaped()  # while it waits: × closes it, the text still comes
        self.window.close.assert_not_called()

    def test_escape_after_the_error_turned_into_inserting_leaves_the_window(self):
        self.not_taken()
        self.r.report('delivering')  # the next dictation key offered it again into the same window
        self.r.escaped()
        self.window.close.assert_not_called()

    def test_escape_after_the_window_was_closed_closes_nothing_new(self):
        self.not_taken()
        self.r.close_window()  # × or Ctrl+Z
        new = self.r.window = self.fake_window()  # a later window, before any report
        self.r.escaped()
        new.close.assert_not_called()

    def test_waiting_expires_in_the_window(self):
        self.pending()
        with patch.object(self.r, 'blocked', return_value='busy'):
            self.r.deliver()
            self.r.waiting_until = time.monotonic() - 1
            self.r.check_delivery()
        self.assertEqual(self.sent(), [('waiting', 'busy'), 'not_taken'])
        self.notify.assert_not_called()

    def test_result_from_the_thread_hands_the_window_to_the_main_loop(self):
        self.r.window = None
        window = self.fake_window()
        with patch.dict(os.environ, {'WHISPTASTIC_RELAY': self.r.relay_id}):
            self.r.results.put((b'Hallo', None, window))
            self.r.handle_results()
        self.assertIs(self.r.window, window)
        self.assertEqual(self.sent(window), ['delivering'])
        failed = self.fake_window()
        self.r.results.put((None, True, failed))
        self.r.handle_results()
        self.assertEqual(self.sent(failed), ['failed'])  # shown red in the window, not as a notification
        cancelled = self.fake_window(alive=False)
        self.r.results.put((None, None, cancelled))
        self.r.handle_results()
        self.assertIn(cancelled, self.r.closing)  # ended by itself (Esc) or by Ctrl+Z: only reaped, never adopted
        self.assertIsNone(self.r.window)
        never = Mock(child=None)  # whisptastic could not even start
        self.r.results.put((None, True, never))
        self.r.handle_results()
        self.notify.assert_called_once_with('Diktat fehlgeschlagen\nNichts eingefügt. Neu diktieren.')

    def test_new_dictation_closes_an_error_window_and_offers_again_into_it(self):
        self.pending()
        self.box.touched -= self.bridge.TAKE_SECONDS + 1  # not taken
        with patch.object(self.relay.threading, 'Thread') as thread:
            self.r.pressed()  # first key: the same text again, shown in the open window
            thread.assert_not_called()
            self.assertEqual(self.sent(), ['delivering'])
            self.r.delivery = None
            self.r.pressed()  # second key: a new dictation
            thread.assert_called_once()
        self.window.close.assert_called_once()
        self.assertIsNone(self.r.window)
        self.assertIs(thread.call_args.kwargs['args'][0], self.r.dictation)

    def test_text_that_vanished_before_the_key_is_reported(self):
        self.pending()
        self.r.box.drop()
        self.r.deliver()
        self.assertEqual(self.sent(), ['failed'])  # never an endless "Inserting"
        self.assertIsNone(self.r.delivery)

    def test_a_new_reason_to_wait_is_shown(self):
        self.pending()
        with patch.object(self.r, 'blocked', return_value='editor'):
            self.r.deliver()
            self.r.check_delivery()
        with patch.object(self.r, 'blocked', return_value='busy'):
            self.r.check_delivery()
            self.r.check_delivery()
        self.assertEqual(self.sent(), [('waiting', 'editor'), ('waiting', 'busy')])

    def test_a_window_that_ended_by_itself_is_no_error_any_more(self):
        self.r.report('not_taken')
        self.window.poll.return_value = False  # closed after its 30 seconds
        self.r.tend_windows()
        self.assertFalse(self.r.alert)

    def test_ended_windows_are_reaped(self):
        closed = self.fake_window()
        self.r.closing = [closed]
        self.window.poll.return_value = False
        closed.poll.return_value = False
        self.r.signals = [signal.SIGCHLD]
        with patch.object(self.r, 'reap'):
            self.r.handle_signals()
        self.assertIsNone(self.r.window)
        self.assertEqual(self.r.closing, [])

    def test_ctrl_z_closes_the_window(self):
        dictation = self.r.dictation = self.fake_window()
        self.window.poll.return_value = dictation.poll.return_value = False
        spare = self.r.spare = Mock()
        self.r.pid, self.r.master = 999999999, -1
        with patch.object(self.relay.os, 'killpg'), patch.object(self.relay.termios, 'tcgetattr'), \
                patch.object(self.r, 'raw'), patch.object(self.r, 'restore'), patch.object(self.r, 'send'), \
                patch.object(self.relay.select, 'select', return_value=([], [], [])), \
                patch.object(self.relay, 'window_size', return_value=None):
            self.r.suspend()
        self.window.close.assert_called_once()
        dictation.close.assert_called_once()  # a window still recording: its own session would keep it open
        spare.end.assert_called_once()  # it would wait for a key that a stopped relay cannot see
        with patch.object(self.relay, 'Spare') as start:
            self.r.dictation = None
            self.r.tend_windows()
            self.r.tend_spare()
        self.assertIs(self.r.spare, start.return_value)  # after fg the next dictation starts as fast as before

    def drive_loop(self, now_box, on_select):
        """Run Relay.loop with a fake monotonic clock and select.select, returning the timeouts passed to select."""
        self.r.master = 99
        self.r.signals = []
        self.r.write_out = lambda _data: None
        timeouts = []

        def fake_select(_r, _w, _x, timeout=None):
            timeouts.append(timeout)
            return on_select(timeout, timeouts)

        with patch.object(self.relay.time, 'monotonic', side_effect=lambda: now_box[0]), \
                patch.object(self.relay.keyservice.time, 'monotonic', side_effect=lambda: now_box[0]), \
                patch.object(self.relay.select, 'select', side_effect=fake_select), \
                patch.object(self.r, 'follow_service'), \
                patch.object(self.r, 'drain'):
            self.r.loop(98)
        return timeouts

    def test_ending_signal_is_handled_before_a_ready_editor_key_is_written(self):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        tty.setraw(slave)
        os.set_blocking(slave, False)
        self.r.master, self.r.pid = master, 999999999
        self.r.to_agent += self.r.editor_key
        calls = []

        def ready(_r, _w, _x, _timeout=None):
            calls.append(True)
            if len(calls) == 1:
                self.r.signals.append(signal.SIGTERM)
                return [], [master], []
            self.r.status = 0
            return [], [], []

        with patch.object(self.relay.select, 'select', side_effect=ready), \
                patch.object(self.r, 'send'), patch.object(self.r, 'follow_service'), \
                patch.object(self.r, 'drain'), patch.object(self.r, 'write_out'):
            self.r.loop(-1)
        with self.assertRaises(BlockingIOError):
            os.read(slave, 100)

    def test_hung_up_stdin_is_removed_from_the_next_select(self):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        self.r.master, self.r.pid = master, 999999999
        reads = []

        def ready(read, _write, _errors, _timeout=None):
            reads.append(list(read))
            if len(reads) == 1:
                self.r.signals.append(signal.SIGHUP)
                return [0], [], []
            self.r.status = 0
            return [], [], []

        with patch.object(self.relay.select, 'select', side_effect=ready), \
                patch.object(self.relay, 'terminal_gone', return_value=True), \
                patch.object(self.r, 'follow_service'), patch.object(self.r, 'drain'), \
                patch.object(self.r, 'write_out'):
            self.r.loop(-1)
        self.assertIn(0, reads[0])
        self.assertNotIn(0, reads[1])

    def test_closed_key_service_is_not_read_from_old_readiness(self):
        import socket
        service, peer = socket.socketpair()
        self.addCleanup(service.close)
        self.addCleanup(peer.close)
        self.r.service.sock = service
        self.r.master, self.r.pid = 99, 999999999
        calls = []

        def ready(_read, _write, _errors, _timeout=None):
            calls.append(True)
            if len(calls) == 1:
                self.r.signals.extend((signal.SIGCHLD, signal.SIGTERM))
                return [service], [], []
            self.r.status = 0
            return [], [], []

        with patch.object(self.relay.select, 'select', side_effect=ready), \
                patch.object(self.r, 'reap', side_effect=lambda block: self.r.leave_service()), \
                patch.object(self.r, 'send'), patch.object(self.r, 'follow_service'), \
                patch.object(self.r, 'drain'), patch.object(self.r, 'write_out'):
            self.r.loop(-1)
        self.assertIsNone(self.r.service.sock)
        self.assertEqual(self.r.status, 0)

    def test_handover_polls_during_initial_service_timer_and_keeps_idle_and_esc_waits(self):
        now = [100.5]
        self.r.service_at = 100.0 + self.relay.SERVICE_AFTER
        self.pending()
        with patch.object(self.relay.time, 'monotonic', side_effect=lambda: now[0]):
            self.r.deliver()
        self.r.to_agent.clear()
        done_at = []

        def on_select(timeout, seen):
            if self.bridge.RelayState.DONE in self.sent():
                if not done_at:
                    done_at.append(now[0])
                    now[0] = self.r.service_at + 1.0  # past SERVICE_AFTER so the next round checks idle
                    return [], [], []
                self.r.status = 0
                return [], [], []
            self.assertIsNotNone(timeout)
            if self.held() == 'held' and now[0] + timeout >= 100.55:
                self.draft_written()  # 50 ms after delivery began
            now[0] += timeout
            if len(seen) >= 20:
                self.r.status = 0
            return [], [], []

        timeouts = self.drive_loop(now, on_select)
        self.assertAlmostEqual(timeouts[0], 0.25, places=6)
        self.assertEqual(done_at, [100.75])
        self.assertIsNone(timeouts[-1])

        for busy in (False, True):
            self.r.status = None
            now[0] = 100.5
            self.r.service_at = 103.0
            if busy:
                self.pending()
                with patch.object(self.relay.time, 'monotonic', side_effect=lambda: now[0]):
                    self.r.deliver()
                self.r.to_agent.clear()
            with patch.object(self.relay.time, 'monotonic', side_effect=lambda: now[0]):
                self.r.keys.feed(b'\x1b')

            def one_round(timeout, _seen):
                self.r.status = 0
                return [], [], []

            esc_timeouts = self.drive_loop(now, one_round)
            self.assertAlmostEqual(esc_timeouts[0], self.relay.ESCAPE_WAIT, places=6, msg=busy)
            self.r.keys.flush()
            self.r.delivery = None

    def test_handover_close_late_and_not_taken_are_not_delayed_by_key_service_retry(self):
        now = [200.0]
        self.r.service_at = 100.0
        self.r.keys.focus.wanted = True
        self.r.service.sock = None
        self.r.service.wait = self.relay.keyservice.RETRY_MAX
        with patch.object(self.relay.keyservice.time, 'monotonic', side_effect=lambda: now[0]):
            self.r.service.refused()
        self.pending()
        with patch.object(self.relay.time, 'monotonic', side_effect=lambda: now[0]):
            self.r.deliver()
        self.r.to_agent.clear()
        done_at = []

        def on_close(timeout, seen):
            if self.bridge.RelayState.DONE in self.sent():
                done_at.append(now[0])
                self.r.status = 0
                return [], [], []
            if self.held() == 'held' and now[0] + timeout >= 200.05:
                self.draft_written()
            now[0] += timeout
            if len(seen) >= 20:
                self.r.status = 0
            return [], [], []

        timeouts = self.drive_loop(now, on_close)
        self.assertAlmostEqual(timeouts[0], 0.25, places=6)
        self.assertEqual(done_at, [200.25])

        for retry_wait in (8.0, self.relay.keyservice.RETRY_MAX):
            with self.subTest(retry_wait=retry_wait):
                self.r.status = None
                self.r.delivery = None
                self.r.reported = None
                self.r.alert = False
                self.window.send.reset_mock()
                now[0] = 300.0
                self.r.service.wait = retry_wait
                with patch.object(self.relay.keyservice.time, 'monotonic', side_effect=lambda: now[0]):
                    self.r.service.refused()
                self.pending()
                events = {}
                orig_send = self.window.send

                def record(state, reason=None):
                    events.setdefault(state, now[0] - 300.0)
                    return orig_send(state, reason)

                self.window.send = record
                try:
                    with patch.object(self.relay.time, 'monotonic', side_effect=lambda: now[0]):
                        self.r.deliver()
                    self.r.to_agent.clear()

                    def on_unresponsive(timeout, seen):
                        if self.bridge.RelayState.NOT_TAKEN in events or len(seen) >= 50:
                            self.r.status = 0
                            return [], [], []
                        now[0] += timeout
                        return [], [], []

                    nt_timeouts = self.drive_loop(now, on_unresponsive)
                finally:
                    self.window.send = orig_send
                self.assertAlmostEqual(nt_timeouts[0], 0.25, places=6)
                self.assertEqual(events.get(self.bridge.RelayState.LATE), self.relay.LATE_SECONDS)
                self.assertEqual(events.get(self.bridge.RelayState.NOT_TAKEN), self.relay.FAIL_SECONDS)

    def test_waiting_handover_and_closing_window_poll_during_service_retry(self):
        now = [400.0]
        self.r.service_at = 100.0
        self.r.keys.focus.wanted = True
        self.r.service.sock = None
        self.r.service.wait = 16.0
        with patch.object(self.relay.keyservice.time, 'monotonic', side_effect=lambda: now[0]):
            self.r.service.refused()
        self.pending()
        delivered_at = []
        with patch.object(self.r, 'blocked', side_effect=lambda: 'editor' if now[0] < 400.3 else None):
            with patch.object(self.relay.time, 'monotonic', side_effect=lambda: now[0]):
                self.r.deliver()
            self.assertIsNotNone(self.r.waiting)

            def on_wait(timeout, seen):
                if self.r.delivery is not None:
                    delivered_at.append(now[0])
                    self.r.status = 0
                    return [], [], []
                now[0] += timeout
                if len(seen) >= 20:
                    self.r.status = 0
                return [], [], []

            wait_timeouts = self.drive_loop(now, on_wait)
        self.assertAlmostEqual(wait_timeouts[0], 0.25, places=6)
        self.assertEqual(delivered_at, [400.5])
        self.assertEqual(bytes(self.r.to_agent), self.r.editor_key)

        self.r.status = None
        self.r.delivery = None
        self.r.waiting = None
        self.r.to_agent.clear()
        self.r.closing = [self.fake_window()]
        close_timeouts = self.drive_loop(now, lambda _t, _s: (setattr(self.r, 'status', 0), ([], [], []))[1])
        self.assertAlmostEqual(close_timeouts[0], 0.25, places=6)


def link_share(base, *extra, shims=False):
    here = Path(__file__).resolve().parent
    share = base / '.local/share/whisptastic'
    (share / 'bin').mkdir(parents=True)
    if shims:
        (share / 'shims').mkdir()
    for f in ('start_relay.py', 'relay.py', 'bridge.py', 'backend.py', 'hotkey.py', 'keyservice.py', 'keytest.py',
              'i18n.py', 'dictionary.py', 'ipc.py', 'whisptasticd.py', 'find-program.sh', *extra):
        (share / f).symlink_to(here / f)
    return share


class AgentVoiceLauncherTests(unittest.TestCase):
    """bin/agent-voice with a fake harness: private TMPDIR, our editor, the user's editor kept, OpenCode's extra key."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='home'))
        self.addCleanup(shutil.rmtree, self.base)
        here = Path(__file__).resolve().parent
        share = link_share(self.base)
        (share / 'bin/agent-voice').symlink_to(here / 'bin/agent-voice')
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        self.out = self.base / 'seen.json'
        for name in ('opencode', 'aider', 'agy', 'pi', 'omp', 'grok'):
            fake = self.bin / name
            fake.write_text('#!/usr/bin/python3\nimport json, os, sys\n'
                            'if sys.argv[1:] == ["--version"]: print("2.4.0"); sys.exit(0)\n'
                            f'json.dump({{"argv": sys.argv[1:], "env": dict(os.environ), '
                            f'"tmp_mode": oct(os.stat(os.environ["TMPDIR"]).st_mode & 0o777)}}, open({str(self.out)!r}, "w"))\n')
            fake.chmod(0o755)
        self.env = private_env(self, self.base)
        self.env['PATH'] = f'{self.bin}:/usr/bin'
        for k in ('VISUAL', 'EDITOR', 'WHISPTASTIC_USER_EDITOR', 'OPENCODE_CLI_CONFIG_CONTENT', 'WHISPTASTIC_AGENT_VOICE'):
            self.env.pop(k, None)

    def launch(self, *args, **env):
        result = subprocess.run([str(self.base / '.local/share/whisptastic/bin/agent-voice'), *args],
                                env={**self.env, **env}, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                timeout=20)
        seen = json.loads(self.out.read_text()) if self.out.exists() else None
        if self.out.exists():
            self.out.unlink()
        return result, seen

    def test_opencode_gets_one_extra_editor_key_merged_into_user_settings(self):
        _, seen = self.launch('opencode')
        self.assertEqual(json.loads(seen['env']['OPENCODE_CLI_CONFIG_CONTENT']),
                         {'keybinds': {'prompt.editor': '<leader>e,ctrl+alt+g'}})
        own = json.dumps({'tabs': {'mode': 'off'}, 'keybinds': {'prompt.editor': 'ctrl+e'}})
        _, seen = self.launch('opencode', OPENCODE_CLI_CONFIG_CONTENT=own)
        self.assertEqual(json.loads(seen['env']['OPENCODE_CLI_CONFIG_CONTENT']),
                         {'tabs': {'mode': 'off'}, 'keybinds': {'prompt.editor': 'ctrl+e,ctrl+alt+g'}})
        result, seen = self.launch('opencode', OPENCODE_CLI_CONFIG_CONTENT='[1]')
        self.assertEqual(seen['env']['OPENCODE_CLI_CONFIG_CONTENT'], '[1]')  # left alone, reported
        self.assertIn('OPENCODE_CLI_CONFIG_CONTENT', result.stderr)

    def test_opencode_runs_its_own_server_unless_one_is_given(self):
        # its background service would outlive the session with this environment (deleted TMPDIR, relay id)
        _, seen = self.launch('opencode', '-c', 'my dir')
        self.assertEqual(seen['argv'], ['--standalone', '-c', 'my dir'])
        for given in (['--server', 'http://127.0.0.1:4096'], ['--server=http://127.0.0.1:4096'], ['--standalone']):
            _, seen = self.launch('opencode', *given)
            self.assertEqual(seen['argv'], given)

    def test_opencode_1x_starts_without_dictation_and_names_version_2(self):
        fake = self.bin / 'opencode'
        fake.write_text('#!/usr/bin/python3\nimport json, os, sys\n'
                        'if sys.argv[1:] == ["--version"]: print("1.19.6"); sys.exit(0)\n'
                        'if "--standalone" in sys.argv[1:]: sys.exit(2)\n'
                        f'json.dump({{"argv": sys.argv[1:], "env": dict(os.environ)}}, open({str(self.out)!r}, "w"))\n')
        fake.chmod(0o755)
        result, seen = self.launch('opencode', '-c', 'my dir')
        self.assert_started_without_dictation(result, seen, 'opencode')
        self.assertIn('OpenCode 2', result.stderr)
        self.assertEqual(seen['argv'], ['-c', 'my dir'])

    def test_grok_runs_in_minimal_mode_the_only_one_with_an_editor_key(self):
        for given in ([], ['-c'], ['--', '--fullscreen']):  # after -- it is the prompt
            with self.subTest(given):
                result, seen = self.launch('grok', *given)
                self.assertEqual((seen['argv'], result.stderr), (['--minimal', *given], ''))
                self.assertEqual(seen['env']['VISUAL'],
                                 f'{self.base}/.local/share/whisptastic/draft-editor --agent=grok')
        _, seen = self.launch('grok', '-c', '--minimal')
        self.assertEqual(seen['argv'], ['-c', '--minimal'])  # given already
        _, seen = self.launch('grok', '--', '--minimal')
        self.assertEqual(seen['argv'], ['--minimal', '--', '--minimal'])
        (self.bin / 'grok').write_text(
            '#!/usr/bin/python3\nimport json, os, sys\n'
            f'json.dump({{"argv": sys.argv[1:], "env": dict(os.environ)}}, open({str(self.out)!r}, "w"))\n')
        result, seen = self.launch('grok', '--fullscreen', 'my prompt')
        self.assert_started_without_dictation(result, seen, 'grok')
        self.assertIn('--fullscreen', result.stderr)
        self.assertEqual(seen['argv'], ['--fullscreen', 'my prompt'])

    def test_launchers_run_with_a_private_draft_folder_and_our_editor(self):
        here = Path(__file__).resolve().parent
        share = self.base / '.local/share/whisptastic'
        for name, extra in (('agy', ['--continue']), ('pi', ['--no-session']), ('omp', ['--no-session']),
                            ('aider', ['--model', 'x'])):
            with self.subTest(agent=name):
                wrapper = here / 'bin' / f'{name}-voice'
                self.assertTrue(wrapper.is_file() and os.access(wrapper, os.X_OK), wrapper)
                result, seen = self.launch(name, *extra, VISUAL='vim -u NONE')
                self.assertEqual(result.returncode, 0, result.stderr)
                env = seen['env']
                self.assertEqual(seen['argv'], extra)
                tmp = Path(env['TMPDIR'])
                self.assertEqual(tmp, Path(env['WHISPTASTIC_AGENT_TMP']))
                self.assertEqual(tmp.parent, Path(self.env['XDG_RUNTIME_DIR']))
                self.assertRegex(tmp.name, rf'^whisptastic-{name}\.[A-Za-z0-9]{{8}}$')
                self.assertEqual(seen['tmp_mode'], '0o700')
                self.assertEqual(env['VISUAL'], f'{share}/draft-editor --agent={name}')
                self.assertEqual(env['EDITOR'], env['VISUAL'])
                self.assertEqual(env['WHISPTASTIC_USER_EDITOR'], 'vim -u NONE')
                self.assertNotIn('OPENCODE_CLI_CONFIG_CONTENT', env)
                self.assertFalse(tmp.exists())

    def test_inside_another_launcher_the_users_editor_stays(self):
        _, seen = self.launch('aider', VISUAL='/x/agent-editor', WHISPTASTIC_USER_EDITOR='emacs -nw')
        self.assertEqual(seen['env']['WHISPTASTIC_USER_EDITOR'], 'emacs -nw')

    def test_refusals(self):
        result, seen = self.launch('claude')
        self.assertEqual((result.returncode, seen), (2, None))
        result, seen = self.launch('aider', WHISPTASTIC_AGENT_VOICE=' aider')
        self.assertEqual((result.returncode, seen), (1, None))
        result, seen = self.launch('aider', PATH='/usr/bin')
        self.assertEqual((result.returncode, seen), (127, None))

    def bare_stand_in(self, name):
        """A harness that needs no private TMPDIR: behind no launcher it gets none."""
        (self.bin / name).write_text(
            '#!/usr/bin/python3\nimport json, os, sys\n'
            f'json.dump({{"argv": sys.argv[1:], "env": dict(os.environ)}}, open({str(self.out)!r}, "w"))\n')

    def other_home(self, name):
        home = self.base / name
        (home / '.local/share').mkdir(parents=True)
        (home / '.local/share/whisptastic').symlink_to(self.base / '.local/share/whisptastic')
        return home

    def assert_started_without_dictation(self, result, seen, name):
        """One line that names both ways around, then the real program without the relay."""
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
        self.assertIn('starts without dictation', result.stderr)
        self.assertIn(f'`command {name}`', result.stderr)
        self.assertIn('WHISPTASTIC_NO_RELAY=1', result.stderr)
        self.assertNotIn('WHISPTASTIC_AGENT_TMP', seen['env'])
        self.assertNotIn('VISUAL', seen['env'])
        self.assertEqual(seen['env']['WHISPTASTIC_NO_RELAY'], '1')  # a shell inside it starts the name again

    def test_a_home_path_that_needs_quoting_starts_the_harness_without_dictation(self):
        for name in ('my home', 'a$b', "o'neil", 'x;y'):
            with self.subTest(home=name):
                self.bare_stand_in('opencode')
                result, seen = self.launch('opencode', '-c', 'my dir', HOME=str(self.other_home(name)))
                self.assert_started_without_dictation(result, seen, 'opencode')
                self.assertEqual(seen['argv'], ['-c', 'my dir'])

    def test_a_home_path_with_an_at_sign_keeps_dictation(self):
        """/home/user@example.com is safe unquoted, both split at spaces and through a shell."""
        home = self.other_home('user@example.com,a:b')
        result, seen = self.launch('aider', HOME=str(home))
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        words = [f'{home}/.local/share/whisptastic/draft-editor', '--agent=aider']
        self.assertEqual(seen['env']['VISUAL'].split(), words)
        shell = subprocess.run(['sh', '-c', f'printf "%s\\n" {seen["env"]["VISUAL"]}'], capture_output=True, text=True,
                               check=True)
        self.assertEqual(shell.stdout.splitlines(), words)

    def test_without_a_private_runtime_folder_the_harness_starts_without_dictation(self):
        self.bare_stand_in('aider')
        runtime = Path(self.env['XDG_RUNTIME_DIR'])
        link = self.base / 'runtime-link'
        link.symlink_to(runtime)
        for what, value, mode in (('open to others', str(runtime), 0o755), ('itself a link', str(link), 0o700),
                                  ('gone', str(self.base / 'gone'), 0o700), ('unset', None, 0o700),
                                  ('relative', os.path.relpath(runtime), 0o700)):
            with self.subTest(what):
                runtime.chmod(mode)
                if value is None:
                    self.env.pop('XDG_RUNTIME_DIR')
                    result, seen = self.launch('aider', '--yes')
                    self.env['XDG_RUNTIME_DIR'] = str(runtime)
                else:
                    result, seen = self.launch('aider', '--yes', XDG_RUNTIME_DIR=value)
                self.assert_started_without_dictation(result, seen, 'aider')
                self.assertEqual(seen['argv'], ['--yes'])
        runtime.chmod(0o700)

    def test_a_wrapper_that_starts_the_launcher_still_ends_without_dictation(self):
        share = self.base / '.local/share/whisptastic'
        starts = self.base / 'starts'
        (self.bin / 'aider').write_text(f'#!/usr/bin/bash\necho >> {starts}\n[[ $(wc -l < {starts}) -lt 9 ]] || exit 99\n'
                                        f'exec {share}/bin/agent-voice aider\n')
        Path(self.env['XDG_RUNTIME_DIR']).chmod(0o755)
        result, _ = self.launch('aider')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('aider-voice is already running here.', result.stderr)

    def test_the_folder_stays_while_a_program_left_running_holds_it(self):
        """The program still has TMPDIR there. The next start removes the folder once nobody holds it."""
        pid = self.base / 'pid'
        (self.bin / 'aider').write_text('#!/usr/bin/bash\necho said >"$TMPDIR/kept"\n'
                                        f'sleep 120 </dev/null >/dev/null 2>&1 &\necho $! >{pid}\nexit 3\n')
        runtime = Path(self.env['XDG_RUNTIME_DIR'])
        result, _ = self.launch('aider')
        self.assertEqual((result.returncode, result.stderr), (3, ''))
        left = end_on_cleanup(self, int(pid.read_text()))
        [folder] = runtime.glob('whisptastic-aider.*')
        self.assertEqual((folder / 'kept').read_text(), 'said\n')
        left()
        (self.bin / 'aider').write_text('#!/usr/bin/bash\n')
        self.launch('aider')
        self.assertEqual(list(runtime.glob('whisptastic-aider.*')), [])

    def test_crashed_sessions_folder_is_cleaned_up_a_live_one_kept(self):
        runtime = Path(self.env['XDG_RUNTIME_DIR'])
        dead, live = runtime / 'whisptastic-aider.Dead0000', runtime / 'whisptastic-aider.Live0000'
        for folder in (dead, live):
            folder.mkdir(mode=0o700)
            (folder / '.lock').touch()
        fd = os.open(live / '.lock', os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.launch('aider')
        self.assertFalse(dead.exists())
        self.assertTrue(live.exists())

    def test_a_read_only_folder_left_behind_goes_with_the_session(self):
        """Audit finding 10, docs/setup.md: the private folder and the text in it are removed when the session ends."""
        (self.bin / 'aider').write_text('#!/usr/bin/bash\nmkdir "$TMPDIR/mod"\necho "said" >"$TMPDIR/mod/draft.md"\n'
                                        'chmod 000 "$TMPDIR/mod"\n')
        result, _ = self.launch('aider')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(Path(self.env['XDG_RUNTIME_DIR']).glob('whisptastic-aider.*')), [])

    def test_another_agent_may_start_inside_a_session(self):
        """Audit finding 15: aider inside OpenCode is no call to itself; the same one two levels down still is."""
        result, seen = self.launch('aider', WHISPTASTIC_AGENT_VOICE=' opencode')
        self.assertEqual(result.returncode, 0, result.stderr)
        inner = seen['env']['WHISPTASTIC_AGENT_VOICE']
        result, seen = self.launch('opencode', WHISPTASTIC_AGENT_VOICE=inner)
        self.assertEqual((result.returncode, seen), (1, None))


def end_on_cleanup(test, pid):
    """A function that kills a process which is not our child and returns once it has ended, also run at cleanup."""
    fd = os.pidfd_open(pid)
    test.addCleanup(os.close, fd)

    def end():
        if not select.select([fd], [], [], 0)[0]:
            signal.pidfd_send_signal(fd, signal.SIGKILL)
            select.select([fd], [], [], 10)
    test.addCleanup(end)
    return end


class ClaudeVoiceLauncherTests(unittest.TestCase):
    """bin/whisptastic-agent: its own folders stay private, Claude and its tools keep the user's umask."""

    def home(self):
        """A throwaway home with the launcher installed: (home, program folder, folder first in PATH, environment)."""
        base = Path(tempfile.mkdtemp(prefix='home'))
        self.addCleanup(shutil.rmtree, base)
        here = Path(__file__).resolve().parent
        share = link_share(base)
        for launcher in ('whisptastic-agent', 'codex-voice', 'agent-voice'):
            (share / 'bin' / launcher).symlink_to(here / 'bin' / launcher)
        fakes = base / 'bin'
        fakes.mkdir()
        env = private_env(self, base)
        env['PATH'] = f'{fakes}:/usr/bin'
        return base, share, fakes, env

    def test_without_an_absolute_runtime_folder_codex_starts_without_dictation(self):
        """docs/setup.md: a launcher that cannot run the relay says so in one line and starts the program. A dictation
        window starts in /, so a relative XDG_RUNTIME_DIR names another folder there."""
        base, share, fakes, env = self.home()
        out = base / 'seen.json'
        codex = fakes / 'codex'
        codex.write_text('#!/usr/bin/python3\nimport json, os, sys\n'
                         f'json.dump({{"argv": sys.argv[1:], "visual": os.environ.get("VISUAL"), '
                         f'"no_relay": os.environ.get("WHISPTASTIC_NO_RELAY")}}, open({str(out)!r}, "w"))\nsys.exit(7)\n')
        codex.chmod(0o755)
        env.pop('VISUAL', None)
        for what, value in (('relative', os.path.relpath(env['XDG_RUNTIME_DIR'])), ('unset', None)):
            with self.subTest(what):
                given = {k: v for k, v in env.items() if k != 'XDG_RUNTIME_DIR'}
                if value:
                    given['XDG_RUNTIME_DIR'] = value
                result = subprocess.run([str(share / 'bin/codex-voice'), 'resume', 'a b'], env=given,
                                        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 7, result.stderr)
                [line] = result.stderr.splitlines()
                self.assertIn('codex starts without dictation', line)
                self.assertIn('`command codex`', line)
                self.assertIn('WHISPTASTIC_NO_RELAY=1', line)
                self.assertEqual(json.loads(out.read_text()), {'argv': ['resume', 'a b'], 'visual': None,
                                                               'no_relay': '1'})  # a shell inside it starts codex again

    def test_claude_keeps_the_users_umask_and_gets_a_private_draft_folder(self):
        base, share, fakes, env = self.home()
        out = base / 'seen.json'
        claude = fakes / 'claude'
        claude.write_text('#!/usr/bin/python3\nimport json, os\n'
                          f'json.dump({{"umask": oct(os.umask(0)), "tmp": os.environ["TMPDIR"], '
                          f'"tmp_mode": oct(os.stat(os.environ["TMPDIR"]).st_mode & 0o777)}}, open({str(out)!r}, "w"))\n')
        claude.chmod(0o755)
        result = subprocess.run([str(share / 'bin/whisptastic-agent'), 'claude'], env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=20, preexec_fn=lambda: os.umask(0o022))
        self.assertEqual(result.returncode, 0, result.stderr)
        seen = json.loads(out.read_text())
        self.assertEqual(seen['umask'], '0o22')
        self.assertEqual(seen['tmp_mode'], '0o700')
        self.assertRegex(Path(seen['tmp']).name, r'^whisptastic-claude\.[A-Za-z0-9]{8}$')
        self.assertFalse(Path(seen['tmp']).exists())

    def test_claude_session_folder_goes_with_a_read_only_folder_in_it(self):
        """Audit finding 10: a Go module cache left in TMPDIR kept the folder and turned exit 0 into 1."""
        base, share, fakes, env = self.home()
        claude = fakes / 'claude'
        claude.write_text('#!/usr/bin/bash\nmkdir "$TMPDIR/mod"\necho said >"$TMPDIR/mod/draft.md"\n'
                          'chmod 500 "$TMPDIR/mod"\n')
        claude.chmod(0o755)
        result = subprocess.run([str(share / 'bin/whisptastic-agent'), 'claude'], env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(Path(env['XDG_RUNTIME_DIR']).glob('whisptastic-claude.*')), [])


    def test_without_a_private_runtime_folder_claude_starts_without_dictation(self):
        """One line naming `command claude` and WHISPTASTIC_NO_RELAY=1, then Claude as it would run alone."""
        base, share, fakes, env = self.home()
        out = base / 'seen.json'
        claude = fakes / 'claude'
        claude.write_text('#!/usr/bin/python3\nimport json, os, sys\n'
                          f'json.dump({{"argv": sys.argv[1:], "umask": oct(os.umask(0)), "visual": os.environ.get("VISUAL"), '
                          f'"no_relay": os.environ.get("WHISPTASTIC_NO_RELAY")}}, open({str(out)!r}, "w"))\nsys.exit(7)\n')
        claude.chmod(0o755)
        env.pop('VISUAL', None)
        runtime = Path(env['XDG_RUNTIME_DIR'])
        for what, mode, value in (('open to others', 0o755, str(runtime)), ('unset', 0o700, None),
                                  ('relative', 0o700, os.path.relpath(runtime))):  # a window starts in /
            with self.subTest(what):
                runtime.chmod(mode)
                given = {k: v for k, v in env.items() if k != 'XDG_RUNTIME_DIR'}
                if value:
                    given['XDG_RUNTIME_DIR'] = value
                result = subprocess.run([str(share / 'bin/whisptastic-agent'), 'claude', '--resume', 'a b'], env=given,
                                        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
                                        preexec_fn=lambda: os.umask(0o022))
                self.assertEqual(result.returncode, 7, result.stderr)
                [line] = result.stderr.splitlines()
                self.assertIn('claude starts without dictation', line)
                self.assertIn('`command claude`', line)
                self.assertIn('WHISPTASTIC_NO_RELAY=1', line)
                self.assertEqual(json.loads(out.read_text()), {'argv': ['--resume', 'a b'], 'umask': '0o22', 'visual': None,
                                                               'no_relay': '1'})  # a shell inside it starts claude again
                self.assertEqual(list(runtime.glob('whisptastic-*')), [])
        runtime.chmod(0o700)

    def test_fallback_notices_do_not_stop_the_program_when_error_output_is_closed(self):
        """docs/setup.md: a launcher started with 2>&- where a fallback notice runs still starts the program."""
        base, share, fakes, env = self.home()
        out = base / 'seen.json'
        for name in ('claude', 'codex', 'aider', 'opencode'):
            fake = fakes / name
            fake.write_text('#!/usr/bin/python3\nimport json, os, sys\n'
                            'if sys.argv[1:] == ["--version"]: print("2.4.0"); sys.exit(0)\n'
                            f'json.dump({{"argv": sys.argv[1:], "visual": os.environ.get("VISUAL"), '
                            f'"no_relay": os.environ.get("WHISPTASTIC_NO_RELAY")}}, open({str(out)!r}, "w"))\nsys.exit(7)\n')
            fake.chmod(0o755)
        env.pop('VISUAL', None)
        no_runtime = {k: v for k, v in env.items() if k != 'XDG_RUNTIME_DIR'}
        spaced_home = base / 'my home'
        (spaced_home / '.local/share').mkdir(parents=True)
        (spaced_home / '.local/share/whisptastic').symlink_to(share)
        cases = (
            ('whisptastic-agent', [str(share / 'bin/whisptastic-agent'), 'claude', '--resume', 'a b'],
             no_runtime, ['--resume', 'a b'], True),
            ('codex-voice', [str(share / 'bin/codex-voice'), 'resume', 'a b'],
             no_runtime, ['resume', 'a b'], True),
            ('agent-voice runtime', [str(share / 'bin/agent-voice'), 'aider', '--yes'],
             no_runtime, ['--yes'], True),
            ('agent-voice home', [str(share / 'bin/agent-voice'), 'opencode', '-c', 'my dir'],
             {**env, 'HOME': str(spaced_home)}, ['-c', 'my dir'], True),
            ('opencode notice', [str(share / 'bin/agent-voice'), 'opencode', 'a b'],
             {**env, 'OPENCODE_CLI_CONFIG_CONTENT': '[1]'}, ['--standalone', 'a b'], False),
        )
        for label, argv, given, expected_argv, without_relay in cases:
            with self.subTest(label):
                if out.exists():
                    out.unlink()
                result = subprocess.run(['sh', '-c', f'exec {shlex.join(argv)} 2>&-'], env=given,
                                        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 7, result.stderr)
                self.assertEqual((result.stdout, result.stderr), ('', ''))
                seen = json.loads(out.read_text())
                self.assertEqual(seen['argv'], expected_argv)
                if without_relay:
                    self.assertIsNone(seen['visual'])
                    self.assertEqual(seen['no_relay'], '1')
                else:
                    self.assertIsNone(seen['no_relay'])

    def test_agents_can_write_errors_when_the_launcher_got_none(self):
        """Started with 2>&-, bash leaves its script open for reading as descriptor 2, which the agent then inherited."""
        base, share, fakes, env = self.home()
        out, errors = base / 'seen.json', base / 'errors'
        (share / 'bin/pi-voice').symlink_to(Path(__file__).resolve().parent / 'bin/pi-voice')
        for name in ('claude', 'herdr', 'codex', 'aider', 'pi'):
            fake = fakes / name
            fake.write_text('#!/usr/bin/python3\nimport json, os, sys\n'
                            'target = os.readlink("/proc/self/fd/2")\n'
                            'if os.isatty(2) and os.fstat(0).st_rdev == os.fstat(2).st_rdev:\n    target = "terminal"\n'
                            'os.write(2, b"oops\\n")\n'
                            f'json.dump([target, os.environ.get("WHISPTASTIC_NO_RELAY")], open({str(out)!r}, "w"))\n'
                            'sys.exit(7)\n')
            fake.chmod(0o755)
        no_runtime = {k: v for k, v in env.items() if k != 'XDG_RUNTIME_DIR'}
        launchers = (['whisptastic-agent', 'claude'], ['whisptastic-agent', 'herdr'], ['codex-voice'],
                     ['agent-voice', 'aider'], ['pi-voice'])

        def seen(closing, given, on_terminal=True):
            out.unlink(missing_ok=True)
            command = ['sh', '-c', f'exec {shlex.join([str(share / "bin" / launcher[0]), *launcher[1:]])} {closing}']
            if on_terminal:
                status = run_on_terminal(command, given)
            else:
                status = subprocess.run(command, env=given, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        timeout=20).returncode
            self.assertEqual(status, 7)
            return json.loads(out.read_text())

        for launcher in launchers:
            with self.subTest(' '.join(launcher)):
                self.assertEqual(seen('2>&-', env), ['terminal', None])
                self.assertEqual(seen('2>&-', env, on_terminal=False), ['/dev/null', None])
                self.assertEqual(seen('<&- 2>&-', env, on_terminal=False), ['/dev/null', None])
                self.assertEqual(seen(f'2>{shlex.quote(str(errors))}', env), [str(errors), None])
                self.assertEqual(errors.read_text(), 'oops\n')
                if launcher[-1] != 'herdr':  # needs no runtime folder, so it has no start without the relay
                    self.assertEqual(seen('2>&-', no_runtime), ['terminal', '1'])
                    self.assertEqual(seen('2>&-', no_runtime, on_terminal=False), ['/dev/null', '1'])

    def test_the_window_launcher_keeps_its_exit_status_without_error_output(self):
        """The key test ends with 2 where there is no terminal. Python turned that into 120 when it could not write why."""
        _base, share, _fakes, env = self.home()
        (share / 'bin/whisptastic').symlink_to(Path(__file__).resolve().parent / 'bin/whisptastic')
        command = f'exec {shlex.quote(str(share / "bin/whisptastic"))} --key-test 2>&-'
        result = subprocess.run(['sh', '-c', command], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                timeout=20)
        self.assertEqual(result.returncode, 2)

    def test_claude_session_folder_stays_while_a_program_left_running_holds_it(self):
        base, share, fakes, env = self.home()
        pid = base / 'pid'
        claude = fakes / 'claude'
        claude.write_text('#!/usr/bin/bash\n[[ ${1-} != again ]] || exit 0\n'
                          f'sleep 120 </dev/null >/dev/null 2>&1 &\necho $! >{pid}\n')
        claude.chmod(0o755)
        runtime = Path(env['XDG_RUNTIME_DIR'])

        def run(*args):
            result = subprocess.run([str(share / 'bin/whisptastic-agent'), 'claude', *args], env=env,
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
            self.assertEqual((result.returncode, result.stderr), (0, ''))
        run()
        left = end_on_cleanup(self, int(pid.read_text()))
        self.assertEqual(len(list(runtime.glob('whisptastic-claude.*'))), 1)
        run('again')  # another session neither takes the folder away nor keeps its own
        self.assertEqual(len(list(runtime.glob('whisptastic-claude.*'))), 1)
        left()
        run('again')
        self.assertEqual(list(runtime.glob('whisptastic-claude.*')), [])

    # agent, session keeper, relay, launcher: each the parent of the one before
    AGENT_HEAD = ('#!/usr/bin/python3\nimport os, signal, sys, time\n'
                  'def parent(pid):\n'
                  '    return int(open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[1])\n')
    AGENT_READY = 'os.write(1, f"{{{os.getpid()} {parent(parent(os.getppid()))}}}".encode())\n'

    def in_terminal(self, argv, env, then=None):
        """argv on a new pseudo terminal, as the terminal's own program or (then: what the shell runs after it) as a job
        of an interactive shell. SIGHUP as a terminal gives it, whatever the test runner ignores."""
        import termios
        if then:
            argv = ['bash', '--norc', '--noprofile', '-i', '-c', f'{shlex.join(argv)}; {then}']

        def controlling():
            signal.signal(signal.SIGHUP, signal.SIG_DFL)
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        master, slave = os.openpty()
        proc = subprocess.Popen(argv, env=env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
                                preexec_fn=controlling)
        os.close(slave)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        window = [master]
        close = lambda: window and os.close(window.pop())
        self.addCleanup(close)
        return master, close, proc

    def shown(self, master, pattern, seen=b''):
        while not (found := re.search(pattern, seen)):
            self.assertTrue(select.select([master], [], [], 10)[0], seen)
            seen += os.read(master, 4096)
        return found

    def waited_for(self, what, condition):
        deadline = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), deadline, what)
            time.sleep(0.01)

    def processes(self, ready):
        """pidfds of the agent and the launcher it reported, killed at cleanup if the test leaves them behind."""
        ends = []
        for pid in map(int, ready.groups()):
            ends.append(os.pidfd_open(pid))
            self.addCleanup(os.close, ends[-1])
            end_on_cleanup(self, pid)
        return ends

    def assert_all_ended(self, ends, env):
        for fd, who in zip(ends, ('agent', 'launcher')):
            self.assertTrue(select.select([fd], [], [], 10)[0], f'the {who} still runs')
        self.assert_no_session_folder(env)

    def assert_no_session_folder(self, env):
        self.assertEqual(list(Path(env['XDG_RUNTIME_DIR']).glob('whisptastic-*.*')), [])  # one folder per session

    LAUNCHERS = ((['whisptastic-agent', 'claude'], 'claude'), (['agent-voice', 'aider'], 'aider'))

    def test_closing_the_terminal_ends_the_agent_and_removes_its_folder(self):
        """docs/setup.md: the private folder is removed when the session ends, also by closing the terminal. The launcher
        is the terminal's own program or a job of an interactive shell, where the agent may be suspended with Ctrl+Z."""
        for launcher, name in self.LAUNCHERS:
            for started, then in (('by the terminal', None), ('from a shell', 'true'),
                                  # `read` keeps the shell, and with it the stopped job, until the terminal closes
                                  ('suspended under a shell', 'echo "[stopped]"; read -r _')):
                with self.subTest(name, started=started):
                    base, share, fakes, env = self.home()
                    agent = fakes / name
                    agent.write_text(self.AGENT_HEAD + self.AGENT_READY + 'while os.read(0, 4096):\n    pass\n')
                    agent.chmod(0o755)
                    master, close, _ = self.in_terminal([str(share / 'bin' / launcher[0]), *launcher[1:]], env, then)
                    ends = self.processes(self.shown(master, rb'\{(\d+) (\d+)\}'))
                    self.assertEqual(len(list(Path(env['XDG_RUNTIME_DIR']).glob(f'whisptastic-{name}.*'))), 1)
                    if started == 'suspended under a shell':
                        os.write(master, b'\x1a')
                        self.shown(master, rb'\[stopped\]')
                    close()
                    self.assert_all_ended(ends, env)

    def test_an_agent_that_ignores_the_hangup_sees_its_terminal_end(self):
        """An agent behind the relay ends with the terminal as it would without it: one SIGHUP, then the end of its
        input, also when it ignores the signal."""
        for started, then in (('by the terminal', None), ('from a shell', 'true')):
            with self.subTest(started=started):
                base, share, fakes, env = self.home()
                hangups = base / 'hangups'
                agent = fakes / 'claude'
                agent.write_text(self.AGENT_HEAD
                                 + f'signal.signal(signal.SIGHUP, lambda *_: open({str(hangups)!r}, "a").write("hup\\n"))\n'
                                 + self.AGENT_READY
                                 + 'try:\n    while os.read(0, 4096):\n        pass\n'
                                 + 'except OSError:\n    pass\n'
                                 + 'time.sleep(0.3)\n')  # time for a second hang-up to arrive
                agent.chmod(0o755)
                master, close, _ = self.in_terminal([str(share / 'bin/whisptastic-agent'), 'claude'], env, then)
                ends = self.processes(self.shown(master, rb'\{(\d+) (\d+)\}'))
                close()
                self.assert_all_ended(ends, env)
                self.assertEqual(hangups.read_text(), 'hup\n')

    def test_the_end_signal_still_reaches_an_agent_that_printed_while_the_terminal_closed(self):
        """docs/setup.md: the private folder is removed when the session ends. The relay goes on handling signals when
        output and the end of the terminal arrive together."""
        base, share, fakes, env = self.home()
        cut_off = base / 'cut-off'
        agent = fakes / 'claude'
        agent.write_text(self.AGENT_HEAD + 'signal.signal(signal.SIGHUP, signal.SIG_IGN)\n' + self.AGENT_READY
                         + 'while True:\n'
                         '    try:\n'
                         '        os.write(1, b"." * 4096)\n'
                         '    except OSError:\n'
                         f'        open({str(cut_off)!r}, "w").close()\n'
                         '        time.sleep(0.05)\n')
        agent.chmod(0o755)
        master, close, proc = self.in_terminal([str(share / 'bin/whisptastic-agent'), 'claude'], env)
        ends = self.processes(self.shown(master, rb'\{(\d+) (\d+)\}'))
        close()  # nothing was read meanwhile: the relay holds output of the agent
        self.waited_for('the agent never lost its terminal', cut_off.exists)
        os.killpg(proc.pid, signal.SIGTERM)
        self.assert_all_ended(ends, env)

    def relay_started_through(self, share, code):
        """start_relay.py replaced by one that runs `code` before the relay."""
        (share / 'start_relay.py').unlink()
        (share / 'start_relay.py').write_text('import os, sys, time\nimport relay\n' + code
                                              + 'sys.argv[0] = relay.__file__\nsys.exit(relay.main(sys.argv))\n')

    def test_a_terminal_closed_while_the_relay_starts_leaves_nothing_behind(self):
        """Closed before the relay looks at the terminal, before the session keeper has reset its signals, or before it
        passes them on: the agent does not stay, and neither does the folder."""
        slow = ('real = relay.{0}\n'
                'def slow(*args):\n'
                '    open({1!r}, "w").close()\n'
                '    time.sleep(0.5)\n'
                '    return real(*args)\n'
                'relay.{0} = slow\n')
        for moment in ('before the relay', 'keep_session', 'foreground'):
            with self.subTest(moment):
                base, share, fakes, env = self.home()
                reached, ran = base / 'reached', base / 'ran'
                if moment == 'before the relay':
                    code = (f'open({str(reached)!r}, "w").close()\n'
                            'while os.isatty(0):\n    time.sleep(0.01)\n')
                else:
                    code = slow.format(moment, str(reached))
                self.relay_started_through(share, code)
                agent = fakes / 'claude'
                agent.write_text(f'#!/usr/bin/python3\nimport os\nopen({str(ran)!r}, "w").write(str(os.getpid()))\n'
                                 'try:\n    while os.read(0, 4096):\n        pass\n'
                                 'except OSError:\n    pass\n')
                agent.chmod(0o755)
                _, close, proc = self.in_terminal([str(share / 'bin/whisptastic-agent'), 'claude'], env)
                self.waited_for('the relay never got there', reached.exists)
                close()
                proc.wait(timeout=10)
                self.assert_no_session_folder(env)
                if moment == 'before the relay':
                    self.assertFalse(ran.exists(), 'the agent was started on a closed terminal')
                elif ran.exists():
                    self.waited_for('the agent still runs', lambda: not Path(f'/proc/{ran.read_text()}').exists())

    def test_the_end_signal_to_the_session_removes_the_folder(self):
        """docs/setup.md: the private folder is removed when the session ends, also by SIGTERM at a logout."""
        for launcher, name in self.LAUNCHERS:
            with self.subTest(name):
                base, share, fakes, env = self.home()
                agent = fakes / name
                agent.write_text(self.AGENT_HEAD + self.AGENT_READY + 'while os.read(0, 4096):\n    pass\n')
                agent.chmod(0o755)
                master, _, proc = self.in_terminal([str(share / 'bin' / launcher[0]), *launcher[1:]], env)
                ends = self.processes(self.shown(master, rb'\{(\d+) (\d+)\}'))
                os.killpg(proc.pid, signal.SIGTERM)
                self.assert_all_ended(ends, env)

    def test_a_dictation_waiting_for_the_editor_stays_in_the_window_when_the_terminal_closes(self):
        """The window keeps a text the agent never took. An agent that is slow to end must not be handed it."""
        base, share, fakes, env = self.home()
        here = Path(__file__).resolve().parent
        (share / 'agent-editor').symlink_to(here / 'agent-editor')
        states, pid = base / 'states', base / 'window.pid'
        window = base / '.local/bin/whisptastic'
        window.parent.mkdir(parents=True, exist_ok=True)
        window.write_text('#!/usr/bin/python3\nimport os, sys\n'
                          f'open({str(pid)!r}, "w").write(str(os.getpid()))\n'
                          'print(\'{"version": 1, "text": "keep me"}\', flush=True)\n'
                          f'log = open({str(states)!r}, "a", buffering=1)\n'
                          'for line in sys.stdin:\n'
                          '    log.write(line)\n'
                          '    if \'"done"\' in line or \'"agent_gone"\' in line:\n'
                          '        break\n')
        window.chmod(0o755)
        agent = fakes / 'claude'
        # its own editor is open (the lock) until the hang-up, then it takes a moment to end and still reads keys
        agent.write_text(self.AGENT_HEAD + f'import select, subprocess, tty\nsys.path.insert(0, {str(share)!r})\n'
                         'import bridge\ntty.setraw(0)\n'
                         'draft = os.path.join(os.environ["TMPDIR"], f"claude-{os.getuid()}")\n'
                         'os.mkdir(draft, 0o700)\n'
                         'draft = os.path.join(draft, "claude-prompt-01234567-0123-0123-0123-0123456789ab.md")\n'
                         'open(draft, "w").close()\n'
                         'bridge.register_editor()\n'
                         'ending = []\n'
                         'def hang_up(*_):\n'
                         '    bridge._editing.pop().close()\n'
                         '    ending.append(time.monotonic() + 1)\n'
                         'signal.signal(signal.SIGHUP, hang_up)\n'
                         + self.AGENT_READY +
                         'while not ending or time.monotonic() < ending[0]:\n'
                         '    try:\n'
                         '        key = os.read(0, 1) if select.select([0], [], [], 0.02)[0] else None\n'
                         '    except OSError:\n'
                         '        key = b""\n'
                         '    if key == b"\\x07":\n'
                         '        subprocess.run([os.environ["VISUAL"], draft])\n'
                         '    elif key == b"":\n'
                         '        time.sleep(0.02)\n')
        agent.chmod(0o755)
        master, close, _ = self.in_terminal([str(share / 'bin/whisptastic-agent'), 'claude'], env)
        ends = self.processes(self.shown(master, rb'\{(\d+) (\d+)\}'))
        self.addCleanup(lambda: pid.exists() and Path(f'/proc/{pid.read_text()}').exists()
                        and os.kill(int(pid.read_text()), signal.SIGKILL))
        os.write(master, b'\x1b\x16')
        self.waited_for('the text never waited for the editor', lambda: states.exists() and 'waiting' in states.read_text())
        close()
        self.assert_all_ended(ends, env)
        self.waited_for('the window was told nothing', lambda: re.search('"done"|"agent_gone"', states.read_text()))
        self.assertIn('"agent_gone"', states.read_text())
        self.assertNotIn('"done"', states.read_text())

    def window_program(self, base, body):
        """~/.local/bin/whisptastic that notes each start (its pid and arguments) and then runs `body`. Returns the notes;
        whatever still runs is killed at cleanup."""
        starts = base / 'starts'
        window = base / '.local/bin/whisptastic'
        window.parent.mkdir(parents=True, exist_ok=True)
        window.write_text('#!/usr/bin/python3\nimport os, sys\n'
                          f'print(os.getpid(), *sys.argv[1:], file=open({str(starts)!r}, "a"), flush=True)\n' + body)
        window.chmod(0o755)

        def kill():
            for line in starts.read_text().splitlines() if starts.exists() else ():
                with contextlib.suppress(OSError):
                    os.kill(int(line.split()[0]), signal.SIGKILL)
        self.addCleanup(kill)
        return starts

    TEXT_WINDOW = ('print(\'{"version": 1, "text": "keep me"}\', flush=True)\n'
                   'log = open(os.path.expanduser("~/states"), "a", buffering=1)\n'
                   'for line in sys.stdin:\n'
                   '    log.write(line)\n'
                   '    if \'"done"\' in line or \'"agent_gone"\' in line:\n'
                   '        break\n')
    # raw terminal, an empty Claude draft, and an agent that takes 0.6 s to end after the hang-up
    SLOW_AGENT = ('import tty\n'
                  'tty.setraw(0)\n'
                  'folder = os.path.join(os.environ["TMPDIR"], f"claude-{os.getuid()}")\n'
                  'os.mkdir(folder, 0o700)\n'
                  'draft = os.path.join(folder, "claude-prompt-01234567-0123-0123-0123-0123456789ab.md")\n'
                  'open(draft, "w").close()\n'
                  'hung_up = []\n'
                  'signal.signal(signal.SIGHUP, lambda *_: hung_up.append(time.monotonic()))\n')

    def switch_right_ctrl_on(self, base, env):
        env.pop('XDG_CONFIG_HOME', None)
        (base / '.config/whisptastic').mkdir(parents=True)
        (base / '.config/whisptastic/settings.json').write_text('{"right_ctrl": true}\n')

    KITTY_AGENT = 'os.write(1, b"\\x1b[?u\\x1b[>1u")\n'  # asks for the kitty keyboard protocol, as Claude Code does

    def answer_kitty(self, master):
        """A terminal with the protocol: it answers the agent, and the relay that then widens the keys."""
        os.write(master, b'\x1b[?1u')
        self.shown(master, rb'\x1b\[\?u')
        os.write(master, b'\x1b[?31u')

    def test_a_right_ctrl_still_down_when_the_terminal_closes_opens_no_window(self):
        """No microphone window may open once the terminal is closed, also for a key pressed just before."""
        for what, release in (('hold', b''), ('tap', b'\x1b[57448;1:3u')):
            with self.subTest(what):
                base, share, fakes, env = self.home()
                self.switch_right_ctrl_on(base, env)
                starts = self.window_program(base, 'sys.stdin.read()\n')
                agent = fakes / 'claude'
                agent.write_text(self.AGENT_HEAD + self.SLOW_AGENT + self.KITTY_AGENT
                                 + self.AGENT_READY + 'while not hung_up or time.monotonic() < hung_up[0] + 0.6:\n'
                                 '    time.sleep(0.02)\n')
                agent.chmod(0o755)
                master, close, proc = self.in_terminal([str(share / 'bin/whisptastic-agent'), 'claude'], env)
                ends = self.processes(self.shown(master, rb'\{(\d+) (\d+)\}'))
                self.answer_kitty(master)
                time.sleep(0.05)
                os.write(master, b'\x1b[57448;1:1u')
                time.sleep(0.02)
                os.write(master, release)
                time.sleep(0.02)
                close()
                proc.wait(timeout=10)
                self.assert_all_ended(ends, env)
                self.assertFalse(starts.exists(), starts.exists() and starts.read_text())

    def test_a_text_on_its_way_to_the_agent_stays_only_in_the_window_when_the_terminal_closes(self):
        """The window is told that the agent is gone and keeps the text: an agent still ending must not take it too."""
        base, share, fakes, env = self.home()
        (share / 'agent-editor').symlink_to(Path(__file__).resolve().parent / 'agent-editor')
        env.update(VISUAL='true', EDITOR='true')  # what agent-editor opens without a waiting text
        self.window_program(base, self.TEXT_WINDOW)
        taken = base / 'taken'
        agent = fakes / 'claude'
        agent.write_text(self.AGENT_HEAD + self.SLOW_AGENT + 'import subprocess\n' + self.AGENT_READY
                         + 'while os.read(0, 1) != b"\\x07":\n    pass\n'
                         'os.write(1, b"{key}")\n'
                         'while not hung_up:\n    time.sleep(0.01)\n'
                         'time.sleep(0.2)\n'
                         'subprocess.run([os.environ["VISUAL"], draft])\n'
                         f'open({str(taken)!r}, "w").write(open(draft).read())\n')
        agent.chmod(0o755)
        master, close, _ = self.in_terminal([str(share / 'bin/whisptastic-agent'), 'claude'], env)
        ends = self.processes(self.shown(master, rb'\{(\d+) (\d+)\}'))
        os.write(master, b'\x1b\x16')
        self.shown(master, rb'\{key\}')
        close()
        self.assert_all_ended(ends, env)
        self.assertEqual(taken.read_text(), '')
        self.assertIn('agent_gone', (base / 'states').read_text())

    def test_no_next_window_is_prepared_when_the_terminal_closes(self):
        base, share, fakes, env = self.home()
        starts = self.window_program(base, 'if "--spare" in sys.argv:\n    sys.stdin.read()\n    sys.exit()\n'
                                           + self.TEXT_WINDOW)
        agent = fakes / 'claude'
        # its own editor stays open (the lock), so the text waits in the window
        agent.write_text(self.AGENT_HEAD + self.SLOW_AGENT + f'sys.path.insert(0, {str(share)!r})\n'
                         'import bridge\nbridge.register_editor()\n' + self.AGENT_READY
                         + 'while not hung_up or time.monotonic() < hung_up[0] + 0.6:\n    time.sleep(0.02)\n')
        agent.chmod(0o755)
        master, close, proc = self.in_terminal([str(share / 'bin/whisptastic-agent'), 'claude'], env)
        ends = self.processes(self.shown(master, rb'\{(\d+) (\d+)\}'))
        os.write(master, b'\x1b\x16')
        states = base / 'states'
        self.waited_for('the text never waited', lambda: states.exists() and 'waiting' in states.read_text())
        close()
        proc.wait(timeout=10)
        self.assert_all_ended(ends, env)
        self.assertNotIn('--spare', starts.read_text())

    # For an agent with a Python handler: one that blocks in read() just after the signal arrived would run the handler
    # only with the next input.
    AGENT_WAITS = 'import select\nwhile not select.select([0], [], [], 0.05)[0] or os.read(0, 4096):\n    pass\n'

    def test_kill_ends_an_agent_suspended_with_ctrl_z(self):
        """A suspended agent ends on `kill %1` as without the relay, and its folder goes."""
        for launcher, name in self.LAUNCHERS:
            for command in ('kill %1', 'kill -HUP %1', 'bg %1; sleep 0.5; kill %1'):
                with self.subTest(name, command=command):
                    base, share, fakes, env = self.home()
                    agent = fakes / name
                    agent.write_text(self.AGENT_HEAD + self.AGENT_READY + 'while os.read(0, 4096):\n    pass\n')
                    agent.chmod(0o755)
                    master, _, _ = self.in_terminal([str(share / 'bin' / launcher[0]), *launcher[1:]], env,
                                                    f'echo "[stopped]"; read -r _; {command}; echo "[shell]"; read -r _')
                    ends = self.processes(self.shown(master, rb'\{(\d+) (\d+)\}'))
                    os.write(master, b'\x1a')
                    self.shown(master, rb'\[stopped\]')
                    os.write(master, b'\n')
                    self.assert_all_ended(ends, env)
                    after = self.shown(master, rb'\[shell\]\r\n')
                    rest = after.string[after.end():]
                    while select.select([master], [], [], 0.3)[0]:
                        rest += os.read(master, 4096)
                    self.assertNotIn(b'\x1b', rest)  # no terminal codes into the shell from an agent that printed nothing

    def test_a_killed_suspended_agent_leaves_the_shells_keys_alone(self):
        """Its goodbye passes through, but the shell that has the terminal gets no other keys from it."""
        base, share, fakes, env = self.home()
        self.switch_right_ctrl_on(base, env)
        agent = fakes / 'claude'
        agent.write_text(self.AGENT_HEAD
                         + 'def save(*_):\n    os.write(1, b"[saved]")\n    time.sleep(0.3)\n    sys.exit()\n'
                         'signal.signal(signal.SIGTERM, save)\n' + self.KITTY_AGENT + self.AGENT_READY
                         + self.AGENT_WAITS)
        agent.chmod(0o755)
        master, _, _ = self.in_terminal([str(share / 'bin/whisptastic-agent'), 'claude'], env,
                                        'echo "[stopped]"; read -r _; kill %1; read -r _')
        ends = self.processes(self.shown(master, rb'\{(\d+) (\d+)\}'))
        self.answer_kitty(master)
        os.write(master, b'\x1a')
        stopped = self.shown(master, rb'\[stopped\]')
        os.write(master, b'\n')
        rest = self.shown(master, rb'\[saved\]', stopped.string[stopped.end():]).string
        self.assert_all_ended(ends, env)
        while select.select([master], [], [], 0.3)[0]:
            rest += os.read(master, 4096)
        for what, code in (('a question', b'\x1b[?u'), ('keys reported', b'\x1b[='), ('focus reports', b'\x1b[?1004h')):
            self.assertNotIn(code, rest, what)

    def test_a_suspended_agent_that_is_killed_can_still_tidy_up_and_one_that_ignores_it_ends(self):
        """`kill %1` reaches the agent with its terminal still there; one that ignores it does not stay behind."""
        saved = ('def save(*_):\n    time.sleep(0.3)\n    os.write(1, b"[saved]")\n    sys.exit()\n'
                 'signal.signal(signal.SIGTERM, save)\n')
        for what, handler, goodbye in (('tidies up', saved, rb'\[saved\]'),
                                       ('ignores it', 'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n', None)):
            with self.subTest(what):
                base, share, fakes, env = self.home()
                agent = fakes / 'claude'
                agent.write_text(self.AGENT_HEAD + handler + self.AGENT_READY + self.AGENT_WAITS)
                agent.chmod(0o755)
                master, _, _ = self.in_terminal([str(share / 'bin/whisptastic-agent'), 'claude'], env,
                                                'echo "[stopped]"; read -r _; kill %1; read -r _')
                ends = self.processes(self.shown(master, rb'\{(\d+) (\d+)\}'))
                os.write(master, b'\x1a')
                self.shown(master, rb'\[stopped\]')
                os.write(master, b'\n')
                if goodbye:
                    self.shown(master, goodbye)
                self.assert_all_ended(ends, env)

    def test_the_text_reaches_claude_when_the_runtime_path_goes_through_a_link(self):
        """Launcher, relay and agent-editor on a pseudo terminal, XDG_RUNTIME_DIR below a symlinked folder."""
        base, share, fakes, env = self.home()
        here = Path(__file__).resolve().parent
        (share / 'agent-editor').symlink_to(here / 'agent-editor')
        (base / '.local/bin').mkdir()
        fake = base / '.local/bin/whisptastic'
        fake.write_text('#!/bin/sh\ncat >/dev/null &\nprintf \'{"version":1,"text":"Hallo Link"}\'\n')
        fake.chmod(0o755)
        runtime = Path(env['XDG_RUNTIME_DIR'])
        (base / 'via').symlink_to(runtime.parent)
        env['XDG_RUNTIME_DIR'] = str(base / 'via' / runtime.name)
        out = base / 'draft'
        claude = fakes / 'claude'
        claude.write_text(f'''#!/usr/bin/python3
import os, subprocess, tty
from pathlib import Path
folder = Path(os.environ['TMPDIR']) / f'claude-{{os.getuid()}}'
folder.mkdir(mode=0o700)
draft = folder / 'claude-prompt-01234567-0123-0123-0123-0123456789ab.md'
draft.write_text('before ')
tty.setraw(0)
os.write(1, b'{{ready}}')
while os.read(0, 1) not in (b'\\x07', b''):
    pass
subprocess.run([os.environ['VISUAL'], str(draft)], check=True)
Path({str(out)!r}).write_text(draft.read_text())
''')
        claude.chmod(0o755)
        term = PtyTerminal(self, [str(share / 'bin/whisptastic-agent'), 'claude'], env)
        self.assertTrue(term.read(b'{ready}', seconds=10))
        os.write(term.fd, b'\x1b\x16')
        term.read(seconds=20)
        self.assertEqual(term.proc.wait(timeout=10), 0)
        self.assertEqual(out.read_text(), 'before\n\nHallo Link')
        self.assertEqual(list(runtime.glob('whisptastic-claude.*')), [])

    def test_a_wrapper_that_starts_the_launcher_stops_with_a_message(self):
        """~/bin/claude may be `exec whisptastic-agent claude "$@"`: the launcher ends that loop and names the script."""
        for name in ('claude', 'herdr'):
            with self.subTest(name):
                base, share, fakes, env = self.home()
                starts, wrapper = base / 'starts', fakes / name
                wrapper.write_text(f'#!/usr/bin/bash\necho >> {starts}\n[[ $(wc -l < {starts}) -lt 9 ]] || exit 99\n'
                                   f'exec {share}/bin/whisptastic-agent {name} "$@"\n')
                wrapper.chmod(0o755)
                result = subprocess.run([str(wrapper), '--resume'], env=env, stdin=subprocess.DEVNULL,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f'whisptastic-agent would call itself: {wrapper} starts it again.', result.stderr)

    def test_inside_another_launcher_the_users_editor_stays(self):
        """docs/setup.md: Ctrl+G opens the editor you had in $VISUAL or $EDITOR before, also in an agent started from
        a shell inside another one."""
        base, share, fakes, env = self.home()
        out = base / 'editor'
        for name in ('claude', 'codex'):
            (fakes / name).write_text(f'#!/usr/bin/bash\nprintf %s "$WHISPTASTIC_USER_EDITOR" > {out}\n')
            (fakes / name).chmod(0o755)
        for outer in ('agent-editor', 'codex-editor', 'draft-editor --agent=aider'):
            for launcher in (['whisptastic-agent', 'claude'], ['codex-voice']):
                with self.subTest(outer=outer, launcher=launcher[0]):
                    out.unlink(missing_ok=True)
                    result = subprocess.run(
                        [str(share / 'bin' / launcher[0]), *launcher[1:]], stdin=subprocess.DEVNULL,
                        env={**env, 'VISUAL': f'{share}/{outer}', 'WHISPTASTIC_USER_EDITOR': 'emacs -nw'},
                        capture_output=True, text=True, timeout=20)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(out.read_text(), 'emacs -nw')
        for launcher in (['whisptastic-agent', 'claude'], ['codex-voice']):
            with self.subTest('not nested', launcher=launcher[0]):
                out.unlink(missing_ok=True)
                result = subprocess.run([str(share / 'bin' / launcher[0]), *launcher[1:]], stdin=subprocess.DEVNULL,
                                        env={**env, 'VISUAL': 'vim -u NONE'}, capture_output=True, text=True,
                                        timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(out.read_text(), 'vim -u NONE')

    def test_a_launcher_inside_one_of_its_kind_says_that_it_already_runs(self):
        """The usual cause is a shell inside the agent, so the refusal says that first and not only PATH."""
        base, share, fakes, env = self.home()
        for name, launcher, mark in (('codex-voice', ['codex-voice'], {'WHISPTASTIC_CODEX_VOICE': '1'}),
                                     ('aider-voice', ['agent-voice', 'aider'], {'WHISPTASTIC_AGENT_VOICE': ' aider'})):
            program = fakes / name.removesuffix('-voice')
            program.write_text('#!/usr/bin/bash\n')
            program.chmod(0o755)
            with self.subTest(name):
                result = subprocess.run([str(share / 'bin' / launcher[0]), *launcher[1:]], env={**env, **mark},
                                        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f'{name} is already running here.', result.stderr)

    def test_claude_started_from_a_claude_session_still_starts(self):
        """The guard against such a wrapper must not refuse a real Claude that starts another from its own shell."""
        base, share, fakes, env = self.home()
        starts, claude = base / 'starts', fakes / 'claude'
        claude.write_text(f'#!/usr/bin/bash\necho "${{1-}}" >> {starts}\n'
                          f'[[ ${{1-}} == inner ]] || {share}/bin/whisptastic-agent claude inner\n')
        claude.chmod(0o755)
        result = subprocess.run([str(share / 'bin/whisptastic-agent'), 'claude', 'outer'], env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(starts.read_text().split(), ['outer', 'inner'])


SHELL_PROGRAMS = {'bash': ['bash', '-i', '-c'], 'zsh': ['zsh', '-i', '-c'], 'fish': ['fish', '-i', '-c']}
# A harness program that writes down how it was started: one JSON line per start.
FAKE_HARNESS = '''#!/usr/bin/python3
import json, os, sys
if sys.argv[1:] == ['--version'] and not sys.stdout.isatty():
    print('2.4.0')
    sys.exit(0)
with open(os.environ['WHISPTASTIC_TEST_SEEN'], 'a') as f:
    f.write(json.dumps({'name': os.path.basename(sys.argv[0]), 'argv': sys.argv[1:],
                        'tty': [os.isatty(0), os.isatty(1)],
                        'env': {k: os.environ.get(k) for k in ('WHISPTASTIC_RELAY', 'VISUAL', 'HERDR_AGENT')}}) + '\\n')
'''


def run_on_terminal(argv, env, stdin_terminal=True, stdout_terminal=True, timeout=60, screen=None):
    """argv with a pseudo terminal as its controlling terminal, stdin and stdout (each may be swapped for a pipe), the
    way a terminal emulator starts a shell. Returns the exit code, screen (a bytearray) gets what the terminal showed."""
    import struct
    import termios
    master, slave = os.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 80, 0, 0))

    def own_terminal():
        os.setsid()
        fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
    proc = subprocess.Popen(argv, env=env, stdin=slave if stdin_terminal else subprocess.DEVNULL,
                            stdout=slave if stdout_terminal else subprocess.PIPE, stderr=slave,
                            preexec_fn=own_terminal)
    os.close(slave)
    deadline = time.monotonic() + timeout
    try:
        while proc.poll() is None:
            if time.monotonic() > deadline:
                proc.kill()
                raise AssertionError(f'{argv} did not end within {timeout} s')
            if select.select([master], [], [], 0.05)[0]:
                try:
                    shown = os.read(master, 65536)
                    if screen is not None:
                        screen += shown
                except OSError:  # EIO once nothing holds the terminal open any more: the shell is ending
                    pass
            if not stdout_terminal and select.select([proc.stdout], [], [], 0)[0]:
                os.read(proc.stdout.fileno(), 65536)
    finally:
        os.close(master)
        if proc.stdout:
            proc.stdout.close()
    return proc.returncode


class ShellIntegrationTests(unittest.TestCase):
    """shell-init.sh (bash, zsh) and shell-init.fish. Asked for: dictation in every harness without typing a -voice
    command, so plain claude, codex, agy, opencode and aider start behind the relay in an interactive shell. The
    approved plan lists when they must go straight to the program instead."""

    NAMES = ('claude', 'codex', 'agy', 'opencode', 'aider')
    FLAGS = ('--version', '-v', '--help', '-h', '-p', '--print')
    SUBCOMMANDS = ('exec', 'update', 'login', 'logout', 'mcp', 'plugin', 'plugins', 'acp', 'server', 'usage',
                   'features', 'models', 'conversations', 'run', 'serve')

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='home'))
        self.addCleanup(shutil.rmtree, self.base)
        here = Path(__file__).resolve().parent
        self.share = link_share(self.base, 'agent-editor', 'codex-editor', 'draft-editor',
                                'shell-init.sh', 'shell-init.fish')
        for f in ('whisptastic-agent', 'codex-voice', 'agent-voice'):
            (self.share / 'bin' / f).symlink_to(here / 'bin' / f)
        self.fakes = self.base / 'fakes'
        self.fakes.mkdir()
        for name in self.NAMES:
            (self.fakes / name).write_text(FAKE_HARNESS)
            (self.fakes / name).chmod(0o755)
        (self.base / '.bashrc').write_text('. "$HOME/.local/share/whisptastic/shell-init.sh"\n')
        (self.base / '.zshrc').write_text('. "$HOME/.local/share/whisptastic/shell-init.sh"\n')
        (self.base / '.config/fish').mkdir(parents=True)
        (self.base / '.config/fish/config.fish').write_text('source ~/.local/share/whisptastic/shell-init.fish\n')
        self.seen = self.base / 'seen.jsonl'
        self.env = private_env(self, self.base)
        for k in ('VISUAL', 'EDITOR', 'WHISPTASTIC_NO_RELAY', 'XDG_CONFIG_HOME', 'ZDOTDIR'):
            self.env.pop(k, None)
        self.env.update(PATH=f'{self.fakes}:/usr/bin:/bin', WHISPTASTIC_TEST_SEEN=str(self.seen), TERM='xterm-256color')

    def each_shell(self, check):
        for shell, argv in SHELL_PROGRAMS.items():
            with self.subTest(shell=shell):
                if not shutil.which(argv[0], path='/usr/bin:/bin'):
                    self.skipTest(f'{shell} is not installed')
                check(argv)

    def run_shell(self, argv, commands, env=None, **terminal):
        self.seen.unlink(missing_ok=True)
        code = run_on_terminal([*argv, '; '.join(commands)], {**self.env, **(env or {})}, **terminal)
        seen = [json.loads(line) for line in self.seen.read_text().splitlines()] if self.seen.exists() else []
        return code, seen

    def test_plain_names_start_behind_the_relay_with_their_launcher(self):
        editor = {'claude': f'{self.share}/agent-editor', 'codex': f'{self.share}/codex-editor'}
        calls = [('claude', ['--model', 'x', 'fix the server']), ('codex', ['fix it']), ('agy', ['--continue']),
                 ('opencode', ['-c', 'dir']), ('aider', ['--yes']), ('claude', ['--', '-p'])]

        def check(argv):
            code, seen = self.run_shell(argv, [' '.join([name, *(f"'{a}'" for a in args)]) for name, args in calls])
            self.assertEqual(code, 0)
            self.assertEqual([s['name'] for s in seen], [name for name, _ in calls])
            for (name, args), s in zip(calls, seen):
                if name == 'opencode':
                    args = ['--standalone', *args]  # opencode-voice's own server, see AgentVoiceLauncherTests
                self.assertEqual(s['argv'], args)
                self.assertEqual(s['tty'], [True, True])
                self.assertTrue(s['env']['WHISPTASTIC_RELAY'], s)
                self.assertEqual(s['env']['VISUAL'], editor.get(name, f'{self.share}/draft-editor --agent={name}'))
                self.assertIsNone(s['env']['HERDR_AGENT'])
        self.each_shell(check)

    def test_everything_else_goes_straight_to_the_program(self):
        own = [f'claude --model x {flag}' for flag in self.FLAGS] + [f'codex {sub} q' for sub in self.SUBCOMMANDS]
        plain = [f'{name} q' for name in self.NAMES]

        def check(argv):
            runs = [('flags and subcommands', own, {}, {}),
                    ('opted out', plain, {'WHISPTASTIC_NO_RELAY': '1'}, {}),
                    ('inside a relay session', plain, {'WHISPTASTIC_RELAY': 'outer'}, {}),
                    ('output to a pipe', plain, {}, {'stdout_terminal': False}),
                    ('input from elsewhere', plain, {}, {'stdin_terminal': False})]
            for what, commands, env, terminal in runs:
                code, seen = self.run_shell(argv, commands, env, **terminal)
                self.assertEqual(code, 0, what)
                self.assertEqual([[s['name'], *s['argv']] for s in seen], [c.split() for c in commands], what)
                for s in seen:
                    self.assertEqual(s['env']['WHISPTASTIC_RELAY'], env.get('WHISPTASTIC_RELAY'), what)
                    self.assertIsNone(s['env']['VISUAL'], what)
        self.each_shell(check)

    def test_plain_names_still_start_when_the_runtime_folder_does_not_do_for_the_relay(self):
        """The functions let the call through (own folder), the launcher must not stop it (mode 755)."""
        Path(self.env['XDG_RUNTIME_DIR']).chmod(0o755)
        names = ['claude', 'agy', 'opencode', 'aider']

        def check(argv):
            code, seen = self.run_shell(argv, [f'{name} q' for name in names])
            self.assertEqual(code, 0)
            self.assertEqual([(s['name'], s['argv'], s['tty'], s['env']['WHISPTASTIC_RELAY'], s['env']['VISUAL'])
                              for s in seen], [(name, ['q'], [True, True], None, None) for name in names])
        self.each_shell(check)

    def test_scripts_never_get_the_functions(self):
        # Sourcing the startup file in a non-interactive shell, as some scripts do, leaves the names alone.
        scripts = {'bash': ['bash', '-c', '. ~/.bashrc; claude q'], 'zsh': ['zsh', '-c', '. ~/.zshrc; claude q'],
                   'fish': ['fish', '-c', 'claude q']}

        def check(argv):
            self.seen.unlink(missing_ok=True)
            self.assertEqual(run_on_terminal(scripts[argv[0]], self.env), 0)
            seen = [json.loads(line) for line in self.seen.read_text().splitlines()]
            self.assertEqual([(s['argv'], s['env']['WHISPTASTIC_RELAY']) for s in seen], [(['q'], None)])
        self.each_shell(check)

    def test_herdr_starts_behind_the_key_bridge_when_it_shows_its_screen(self):
        # The bridge passes Right Ctrl on to the panes. Commands that only talk to the Herdr server go straight to it.
        fake = self.fakes / 'herdr'
        fake.write_text('''#!/usr/bin/python3
import json, os, sys
parent = open(f'/proc/{os.getppid()}/cmdline', 'rb').read().split(b'\\0')
with open(os.environ['WHISPTASTIC_TEST_SEEN'], 'a') as f:
    f.write(json.dumps({'argv': sys.argv[1:], 'bridged': b'--herdr' in parent}) + '\\n')
''')
        fake.chmod(0o755)
        screen = ['', '--session work', '--session=work', '--remote box --handoff', 'session attach work']
        other = ['server stop', 'pane list', 'session list', 'status', 'update', '--version', '--session work pane list']

        def check(argv):
            for commands, env, bridged in ((screen, {}, True), (other, {}, False), (screen, {'HERDR_ENV': '1'}, False),
                                           (screen, {'WHISPTASTIC_NO_RELAY': '1'}, False)):
                code, seen = self.run_shell(argv, [f'herdr {c}' for c in commands], env)
                self.assertEqual(code, 0)
                self.assertEqual([(s['argv'], s['bridged']) for s in seen], [(c.split(), bridged) for c in commands],
                                 env)
        self.each_shell(check)

    def test_inside_herdr_the_agent_is_named_for_herdr(self):
        # Behind the relay Herdr sees the launcher and Python in its pane, HERDR_AGENT tells it which agent runs.

        def check(argv):
            _, seen = self.run_shell(argv, ['claude', 'codex', 'aider'], {'HERDR_ENV': '1'})
            self.assertEqual([(s['name'], s['env']['HERDR_AGENT']) for s in seen],
                             [('claude', 'claude'), ('codex', 'codex'), ('aider', None)])  # Herdr knows no Aider
            _, seen = self.run_shell(argv, ['claude'], {'HERDR_ENV': '1', 'HERDR_AGENT': 'mine'})
            self.assertEqual([s['env']['HERDR_AGENT'] for s in seen], ['mine'])
        self.each_shell(check)


class LauncherRecursionTests(unittest.TestCase):
    """The approved plan: launchers skip Whisptastic's program folder (bin, shims) when they look for the real
    program, so a forwarder there under the harness' name never starts the launcher again."""

    def test_forwarders_in_the_program_folder_are_skipped(self):
        base = Path(tempfile.mkdtemp(prefix='home'))
        self.addCleanup(shutil.rmtree, base)
        here = Path(__file__).resolve().parent
        share = link_share(base, shims=True)
        for f in ('whisptastic-agent', 'codex-voice', 'agent-voice'):
            (share / 'bin' / f).symlink_to(here / 'bin' / f)
        fakes = base / 'fakes'
        fakes.mkdir()
        seen, forwarded = base / 'seen.jsonl', base / 'forwarded'
        launchers = {'claude': 'whisptastic-agent claude', 'codex': 'codex-voice', 'aider': 'agent-voice aider'}
        for name, launcher in launchers.items():
            (fakes / name).write_text(FAKE_HARNESS)
            (fakes / name).chmod(0o755)
            for d in ('bin', 'shims'):
                forwarder = share / d / name
                forwarder.write_text(f'#!/usr/bin/bash\necho {name} >> {forwarded}\n'
                                     f'[[ $(wc -l < {forwarded}) -lt 5 ]] || exit 99\n'
                                     f'exec {share}/bin/{launcher} "$@"\n')
                forwarder.chmod(0o755)
        env = private_env(self, base)
        env.update(PATH=f'{share}/shims:{share}/bin:{fakes}:/usr/bin:/bin', WHISPTASTIC_TEST_SEEN=str(seen))
        for name, launcher in launchers.items():
            with self.subTest(launcher=launcher):
                seen.unlink(missing_ok=True)
                forwarded.unlink(missing_ok=True)
                result = subprocess.run([str(share / 'bin' / launcher.split()[0]), *launcher.split()[1:], 'q'],
                                        env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                        timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(forwarded.exists())
                runs = [json.loads(line) for line in seen.read_text().splitlines()]
                self.assertEqual([(r['name'], r['argv']) for r in runs], [(name, ['q'])])


class RelayProtocolTests(unittest.TestCase):
    """voice.py --relay: state lines from the relay on stdin, at most 256 bytes each, 4 KiB buffered."""

    def test_lines_are_parsed_across_reads(self):
        reader = voice.RelayInput()
        self.assertEqual(reader.feed(b'{"state":"deliv'), [])
        self.assertEqual(reader.feed(b'ering"}\n{"state":"late"}\n{"state":"done"'), [('delivering', None), ('late', None)])
        self.assertEqual(reader.feed(b'}\n'), [('done', None)])

    def test_waiting_carries_a_known_reason_only(self):
        reader = voice.RelayInput()
        self.assertEqual(reader.feed(b'{"state":"waiting","reason":"editor"}\n{"state":"waiting","reason":"busy"}\n'
                                     b'{"state":"waiting","reason":"x"}\n{"state":"waiting"}\n'),
                         [('waiting', 'editor'), ('waiting', 'busy'), ('waiting', 'busy'), ('waiting', 'busy')])
        self.assertEqual(reader.feed(b'{"state":"late","reason":"editor","extra":1}\n'), [('late', None)])

    def test_broken_unknown_and_oversized_lines_are_ignored(self):
        reader = voice.RelayInput()
        junk = (b'{"state":"exit"}\n', b'not json\n', b'\xff\xfe\n', b'["done"]\n', b'{"state":["done"]}\n',
                b'{"state":"done","pad":"' + b'x' * 300 + b'"}\n', b'\n', b'{"state":"DONE"}\n')
        for line in junk:
            self.assertEqual(reader.feed(line), [], line)
        self.assertEqual(reader.feed(b'{"state":"failed"}\n'), [('failed', None)])

    def test_overlong_line_is_dropped_even_when_it_arrives_in_pieces(self):
        reader = voice.RelayInput()
        self.assertEqual(reader.feed(b'{"state":"done","x":"' + b'x' * 300), [])
        self.assertEqual(reader.feed(b'"}\n{"state":"late"}\n'), [('late', None)])  # rest of the long line dropped
        self.assertEqual(reader.feed(b'y' * 5000), [])
        self.assertLessEqual(len(reader.buffer), voice.RelayInput.BUFFER)
        self.assertEqual(reader.feed(b'{"state":"done"}\n{"state":"done"}\n'), [('done', None)])

    def test_view_per_state(self):
        delivering = voice.relay_view('delivering', None, 'OpenCode')
        late = voice.relay_view('late', None, 'OpenCode')
        busy = voice.relay_view('waiting', 'busy', 'Aider')
        editor = voice.relay_view('waiting', 'editor', 'Aider')
        refused = voice.relay_view('not_taken', None, 'OpenCode')
        aider = voice.relay_view('not_taken', None, 'Aider')
        failed = voice.relay_view('failed', None, 'Codex')
        self.assertEqual((delivering.style, delivering.sound), ('processing', False))
        self.assertEqual((late.style, late.sound), ('processing', False))
        self.assertIn('OpenCode', late.detail)
        self.assertEqual((busy.style, busy.sound), ('processing', False))
        self.assertIn('Aider', busy.title)
        self.assertNotEqual(busy.detail, editor.detail)
        self.assertEqual((refused.style, refused.sound), ('alert', True))
        self.assertIn('OpenCode', refused.detail)
        self.assertIn('Strg+Leertaste', refused.detail)
        self.assertIn('Strg+Leertaste', aider.detail)
        with patch.object(hotkey, 'configured', return_value=None):  # no extra key: only the fixed one is named
            self.assertIn('Strg+Alt+V', voice.relay_view('not_taken', None, 'Codex').detail)
        self.assertNotEqual(aider.detail, refused.detail.replace('OpenCode', 'Aider'))  # Aider has no dialogs
        self.assertEqual((failed.style, failed.sound), ('alert', True))
        for view in (delivering, late, busy, editor, refused, aider, failed):
            self.assertTrue(view.title and (view is delivering or view.detail))
            self.assertNotIn('{', view.title + view.detail)

    def test_a_notification_takes_its_title_from_the_first_line(self):
        """The clean-interface plan: the title says what happened, the body the way out."""
        with patch.object(relay.subprocess, 'run') as run:
            relay._notify('what happened\nthe way out')
            relay._notify('only one line')
        self.assertEqual([call.args[0][-2:] for call in run.call_args_list],
                         [['what happened', 'the way out'], ['Whisptastic', 'only one line']])


@needs_screen
class RelayWindowTests(unittest.TestCase):
    """voice.py --relay with real widgets: the text goes out at once, the window stays and shows the handover."""

    def setUp(self):
        with patch('voice.load_settings', return_value={}):
            self.w = voice.VoiceWindow(SimpleNamespace(host='OpenCode', language='de', relay=True))
        self.addCleanup(self.w.window.destroy)
        self.in_r, self.in_w = os.pipe()
        self.out_r, self.out_w = os.pipe()
        for fd in (self.in_r, self.out_r, self.out_w):
            self.addCleanup(os.close, fd)
        self.addCleanup(lambda: self.in_w is not None and os.close(self.in_w))
        os.set_blocking(self.in_r, False)
        os.set_blocking(self.out_r, False)  # a reply that was never written fails the test instead of hanging it
        self.w.in_fd, self.w.out_fd = self.in_r, self.out_w
        self.w.audio = SimpleNamespace(segments=1, size=64000, close=Mock())
        self.w.player = Mock()
        lock = Path(tempfile.mkdtemp()) / 'whisptastic.lock'
        self.addCleanup(shutil.rmtree, lock.parent)
        self.lock_path = lock
        self.w.lock = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(self.w.lock, fcntl.LOCK_EX)
        self.layer = patch.object(voice, 'LayerShell')
        self.shell = self.layer.start()
        self.addCleanup(self.layer.stop)
        self.w.layered = True
        self.w.state, self.w.payload, self.w.held = 'transcribe', 'Hallo Welt', set()

    def send(self, *lines):
        os.write(self.in_w, b''.join(json.dumps(line).encode() + b'\n' for line in lines))

    def classes(self):
        return set(self.w.stateful[0].get_css_classes())

    def test_text_goes_out_at_once_and_the_window_lets_go_of_keyboard_and_lock(self):
        self.assertTrue(self.w.tick())
        self.assertEqual(os.read(self.out_r, 4096), b'{"version": 1, "text": "Hallo Welt"}\n')
        self.assertEqual(self.w.state, 'handed')
        self.shell.set_keyboard_mode.assert_called_with(self.w.window, self.shell.KeyboardMode.NONE)
        self.assertIsNone(self.w.lock)
        other = os.open(self.lock_path, os.O_RDWR)
        self.addCleanup(os.close, other)
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)  # another terminal can dictate now
        self.assertIsNone(self.w.audio)
        self.assertEqual(self.w.kicker.get_text(), 'WIRD EINGEFÜGT …')
        self.assertEqual(self.w.detail.get_text(), '')
        self.assertEqual(self.w.elapsed.get_text(), '00:02')  # the recorded length stays
        self.assertFalse(self.w.controls.get_visible())  # keys reach the terminal now, no key hints
        self.assertFalse(self.w.mic_chip.get_visible())
        self.assertTrue(self.w.close_button.get_visible())

    def test_the_slow_state_line_never_leaves_its_ellipsis_alone(self):
        """First-use review of the cleaned windows: the slow state fits one line for every agent."""
        self.addCleanup(i18n.set_language, 'de')
        detail = self.w.detail

        def height(text):
            detail.set_text(text)
            return detail.measure(voice.Gtk.Orientation.VERTICAL, 238)[0]  # the line asks for 34 characters

        for lang in ('de', 'en'):
            i18n.set_language(lang)
            for agent in voice.HOSTS:
                with self.subTest(lang=lang, agent=agent):
                    self.w.args.host = agent
                    self.w.show_relay(voice.RelayState.LATE, None)
                    self.assertEqual(height(detail.get_text()), height(agent))

    def test_states_from_the_relay(self):
        self.w.tick()
        self.send({'state': 'late'})
        self.assertTrue(self.w.tick())
        self.assertEqual(self.w.detail.get_text(), 'OpenCode hat noch keinen Text …')
        self.assertIn('processing', self.classes())
        self.w.player.play.assert_not_called()
        self.send({'state': 'not_taken'})
        self.w.tick()
        self.assertIn('alert', self.classes())
        self.assertEqual(self.w.kicker.get_text(), 'TEXT NICHT ÜBERNOMMEN')
        self.w.player.play.assert_called_once_with('serious')
        self.send({'state': 'not_taken'})
        self.w.tick()
        self.w.player.play.assert_called_once()  # not twice for the same error
        self.send({'state': 'delivering'}, {'state': 'failed'})  # offered again, failed again: a new error
        self.w.tick()
        self.assertEqual(self.w.player.play.call_count, 2)
        self.send({'state': 'done'})
        self.assertFalse(self.w.tick())
        self.assertEqual((self.w.state, self.w.exit_code), ('closed', 0))

    def preview_text(self):
        buffer = self.w.preview_text.get_buffer()
        return buffer.get_text(*buffer.get_bounds(), False)

    def relay_dies(self):
        """A crash or kill -9: the pipe ends and no line says why."""
        os.close(self.in_w)
        self.in_w = None

    def test_a_relay_that_dies_during_the_handover_leaves_the_text_to_copy(self):
        """Asked for: a relay gone without a word never costs the finished text."""
        self.w.tick()
        self.send({'state': 'waiting', 'reason': 'editor'})
        self.w.tick()
        self.assertEqual(self.w.kicker.get_text(), 'WARTET AUF OPENCODE')
        self.assertIn('Editor', self.w.detail.get_text())
        self.relay_dies()
        self.assertTrue(self.w.tick())
        self.assertEqual((self.w.state, self.preview_text()), ('preview', 'Hallo Welt'))
        self.assertEqual(self.w.detail.get_text(), 'OpenCode ist beendet · nicht eingefügt')

    def test_service_pipe_closes_while_text_waits(self):
        """Fault: losing the dictation service blamed the agent even though it was still running."""
        self.w.tick()
        self.send({'state': 'waiting', 'reason': 'editor'})
        self.w.tick()
        with patch.dict(os.environ, WHISPTASTIC_SERVICE_PARENT='1'):
            self.relay_dies()
            self.assertTrue(self.w.tick())
        self.assertEqual(self.w.detail.get_text(), 'Diktierdienst getrennt')
        self.assertEqual(self.preview_text(), 'Hallo Welt')
        with patch.object(self.w, 'copy') as copy:
            self.w.box.get_last_child().emit('clicked')
            copy.assert_called_once_with('Hallo Welt')

    def test_service_reports_an_actual_agent_exit(self):
        """A service crash and an explicit agent exit need different messages."""
        self.w.tick()
        with patch.dict(os.environ, WHISPTASTIC_SERVICE_PARENT='1'):
            self.send({'state': 'agent_gone'})
            self.relay_dies()
            self.assertTrue(self.w.tick())
        self.assertEqual(self.w.detail.get_text(), 'OpenCode ist beendet · nicht eingefügt')

    def test_a_text_the_dead_relay_cannot_take_is_offered_to_copy(self):
        """Asked for: the write to a dead relay fails, the finished text stays to copy, long ones behind a second press."""
        read, self.w.out_fd = os.pipe()
        self.addCleanup(os.close, self.w.out_fd)
        os.close(read)
        self.w.audio.size = 31 * voice.RATE * 2
        self.assertTrue(self.w.tick())
        self.assertEqual((self.w.state, self.preview_text()), ('preview', 'Hallo Welt'))
        self.assertEqual(self.w.detail.get_text(), 'OpenCode ist beendet · nicht eingefügt')
        self.w.request_close()
        self.assertEqual(self.w.state, 'preview')

    def test_a_relay_that_dies_as_the_text_is_ready_leaves_it_to_copy(self):
        """Asked for: a relay gone without a word never costs the finished text."""
        self.relay_dies()
        self.assertTrue(self.w.tick())
        self.assertEqual((self.w.state, self.preview_text()), ('preview', 'Hallo Welt'))

    def test_without_layer_shell_a_relay_that_dies_before_the_write_leaves_the_text_to_copy(self):
        """Asked for: the write to a dead relay fails, the finished text stays to copy."""
        self.w.layered = False
        read, self.w.out_fd = os.pipe()
        self.addCleanup(os.close, self.w.out_fd)
        self.w.audio.size = 31 * voice.RATE * 2

        def relay_dies_now():
            self.relay_dies()
            os.close(read)

        self.before_the_write(relay_dies_now)
        self.assertTrue(self.w.tick())
        self.assertEqual((self.w.state, self.preview_text()), ('preview', 'Hallo Welt'))
        self.assertEqual(self.w.detail.get_text(), 'OpenCode ist beendet · nicht eingefügt')
        self.w.player.play.assert_called_once()
        self.w.request_close()  # one press right away
        self.assertEqual((self.w.state, self.w.kicker.get_text()), ('preview', '00:31 VERWERFEN?'))

    def test_a_relay_that_dies_leaves_a_recording_to_copy(self):
        """Asked for: a bare end of file counts like an ended agent while there is audio."""
        self.w.state, self.w.payload = voice.WindowState.PAUSE, None
        self.relay_dies()
        self.assertTrue(self.w.tick())
        self.assertTrue(self.w.tick())
        self.assertEqual((self.w.state, self.w.args.host), ('pause', None))
        self.assertEqual(self.w.detail.get_text(), 'OpenCode ist beendet · Enter kopiert')

    def test_a_relay_that_dies_before_the_first_sound_leaves_a_hands_free_recording_on(self):
        """Fault: the window closed under someone who had started to speak, unlike after an ended agent."""
        self.w.state, self.w.payload, self.w.record_key = voice.WindowState.RECORD, None, None
        self.w.audio = SimpleNamespace(segments=1, size=0, close=Mock())
        self.relay_dies()
        self.assertTrue(self.w.parent_alive())
        self.assertEqual((self.w.state, self.w.args.host), ('record', None))

    def run_for_a_harness(self, after_the_text=lambda: None):
        """run() of a window Pi or OMP started, which finishes its text at once; returns what it prints."""
        self.w.args = SimpleNamespace(host='Pi', language='de', relay=False)
        self.w.open_check, self.w.start_gesture = False, None

        def loop():
            self.assertFalse(self.w.tick())
            after_the_text()

        stdout = io.StringIO()
        with patch('sys.stdout', stdout), patch.object(self.w.loop, 'run', loop), \
                patch.object(self.w.window, 'present'), patch.object(self.w, 'show_now'), \
                patch.object(self.w, 'microphone'), patch('voice.runtime_dir', return_value=self.lock_path.parent), \
                patch('voice.open_dictation', return_value=(os.open(os.devnull, os.O_RDONLY), self.w.audio)), \
                patch('voice.add_unix_signal'), \
                patch('voice.GLib.timeout_add'):
            self.assertEqual(self.w.run(), 0)
        return stdout.getvalue()

    def test_a_late_terminal_esc_does_not_cost_the_finished_text(self):
        """Fault: an Esc the harness saw as the window closed made it print nothing and still exit with 0."""
        printed = self.run_for_a_harness(lambda: os.write(self.in_w, b'esc\n'))
        self.assertEqual(printed, '{"version": 1, "text": "Hallo Welt"}\n')

    def test_a_recording_device_that_fails_to_close_does_not_cost_the_text_for_the_harness(self):
        """Fault: closing the audio on the way out raised before the text was printed."""
        self.w.audio.close.side_effect = OSError('bad file descriptor')
        self.assertEqual(self.run_for_a_harness(), '{"version": 1, "text": "Hallo Welt"}\n')

    def test_a_harness_that_is_gone_behind_a_late_esc_gets_no_text(self):
        """Fault: only the Esc was read, the end of the pipe behind it was not, and the text was printed."""
        def cancel():
            os.write(self.in_w, b'esc\n')
            self.relay_dies()

        self.assertEqual(self.run_for_a_harness(cancel), '')

    def test_two_presses_of_esc_in_the_pi_terminal_read_at_once_both_count(self):
        """Fault: a quick double Esc arrived in one read and only asked."""
        self.w.args = SimpleNamespace(host='Pi', language='de', relay=False)
        self.w.state, self.w.payload = voice.WindowState.PAUSE, None
        self.w.audio = SimpleNamespace(segments=1, size=31 * voice.RATE * 2, close=Mock())
        os.write(self.in_w, b'esc\nesc\n')
        self.assertFalse(self.w.tick())
        self.assertEqual(self.w.state, 'closed')

    def test_a_preview_shown_again_still_says_that_the_agent_ended(self):
        """Asked for in review: covering and showing the text kept nothing of why it was not inserted."""
        self.relay_dies()
        self.assertTrue(self.w.tick())
        self.w.hide_text()
        self.w.show_text()
        self.assertEqual(self.w.detail.get_text(), 'OpenCode ist beendet · nicht eingefügt')

    def test_a_handover_from_the_pill_keeps_the_width_of_the_window(self):
        """Fault: the hidden view has no width, which removed its smallest width for a later preview."""
        self.w.toggle_view('pill')
        widths = [view.get_size_request()[0] for view in self.w.stateful]
        self.w.tick()
        self.assertEqual([view.get_size_request()[0] for view in self.w.stateful], widths)

    def before_the_write(self, action):
        """Runs `action` after the window last looked at the relay, as it writes the text."""
        write = self.w.write_reply

        def first(reply):
            self.w.write_reply = write
            action()
            write(reply)

        self.w.write_reply = first

    def test_a_relay_that_dies_closes_a_window_with_nothing_said(self):
        self.w.state, self.w.payload = voice.WindowState.PAUSE, None
        self.w.audio = SimpleNamespace(segments=0, size=0, close=Mock())
        self.relay_dies()
        self.assertFalse(self.w.tick())
        self.assertEqual(self.w.state, 'closed')

    def test_error_closes_after_its_time_and_with_the_sound_setting(self):
        self.w.tick()
        with patch('voice.load_settings', return_value={'error_sound': 'off'}):
            self.send({'state': 'not_taken'})
            self.w.tick()
        self.w.player.play.assert_called_once_with('off')  # Player stays silent for off
        self.w.deadline = time.monotonic() - 1
        self.assertFalse(self.w.tick())

    def test_pill_shows_errors_in_the_studio(self):
        self.w.toggle_view('pill')
        self.w.tick()
        self.assertEqual(self.w.view, 'pill')  # a quick handover stays small
        self.send({'state': 'not_taken'})
        self.w.tick()
        self.assertEqual(self.w.view, 'studio')

    def test_lines_before_the_handover_are_ignored(self):
        self.w.state, self.w.payload = 'pause', None
        self.send({'state': 'done'}, {'state': 'failed'})
        self.assertTrue(self.w.tick())
        self.assertEqual(self.w.state, 'pause')

    def hidden_after_the_read(self):
        """Without layer shell: the text written and read by the relay, the window off the screen and waiting."""
        self.w.layered = False  # a normal window cannot give the keyboard back
        self.w.window.set_visible(True)
        self.assertTrue(self.w.tick())
        self.assertEqual(os.read(self.out_r, 4096),
                         b'{"version": 1, "text": "Hallo Welt", "closes": true, "hides": true}\n')
        self.assertTrue(self.w.tick())
        self.assertFalse(self.w.window.get_visible())

    def test_without_layer_shell_the_window_leaves_the_screen_and_ends_once_the_agent_has_the_text(self):
        """Asked for: the text stays until the agent's editor took it. Nothing on screen changes for that."""
        self.hidden_after_the_read()
        self.send({'state': 'delivering'}, {'state': 'late'})
        self.assertTrue(self.w.tick())
        self.assertFalse(self.w.window.get_visible())
        self.send({'state': 'done'})
        self.assertFalse(self.w.tick())
        self.assertEqual((self.w.state, self.w.exit_code), ('closed', 0))
        self.assertFalse(self.w.result_due())  # not a second time on exit
        self.w.player.play.assert_not_called()

    def test_without_layer_shell_an_agent_that_ends_before_it_took_the_text_brings_the_window_back(self):
        """Asked for: the text stays to copy when the agent ends after the relay read it and before the editor took it."""
        self.hidden_after_the_read()
        self.send({'state': 'agent_gone'})
        self.assertTrue(self.w.tick())
        self.assertTrue(self.w.window.get_visible())
        self.assertEqual((self.w.state, self.preview_text()), ('preview', 'Hallo Welt'))
        self.assertEqual(self.w.detail.get_text(), 'OpenCode ist beendet · nicht eingefügt')

    def test_keep_text_restores_the_floating_preview_keyboard(self):
        self.w.tick()
        self.send({'state': 'keep_text'})
        self.assertTrue(self.w.tick())
        self.assertEqual((self.w.state, self.preview_text()), ('preview', 'Hallo Welt'))
        self.shell.set_keyboard_mode.assert_called_with(self.w.window, self.shell.KeyboardMode.ON_DEMAND)
        self.assertFalse(self.w.args.relay)
        self.assertNotIn('beendet', self.w.detail.get_text())

    def test_under_sway_the_floating_window_asks_for_the_keyboard_alone(self):
        """sway takes it back from an ON_DEMAND layer at once, and a Right Ctrl recording ended as "Too short"."""
        mode = self.shell.KeyboardMode
        self.w.args.spare = True  # without the window that measures the height between the panels
        for name, wanted in (('sway', mode.EXCLUSIVE), ('kwin_wayland', mode.ON_DEMAND)):
            with self.subTest(name=name), patch.object(voice, 'compositor', return_value=name):
                self.w.setup_layer()
                self.shell.set_keyboard_mode.assert_called_with(self.w.window, wanted)

    def test_the_compositor_is_known_by_its_socket(self):
        path = self.lock_path.with_name('wayland-test')
        with socket.socket(socket.AF_UNIX) as server, patch.dict(os.environ, {'WAYLAND_DISPLAY': str(path)}):
            self.assertEqual(voice.compositor(), '')
            server.bind(str(path))
            server.listen()
            self.assertEqual(voice.compositor(), Path('/proc/self/comm').read_text().strip())

    def test_without_layer_shell_a_new_dictation_preserves_the_previous_text(self):
        self.hidden_after_the_read()
        self.send({'state': 'keep_text'})
        self.assertTrue(self.w.tick())
        self.assertTrue(self.w.window.get_visible())
        self.assertEqual((self.w.state, self.preview_text()), ('preview', 'Hallo Welt'))
        self.assertNotIn('beendet', self.w.detail.get_text())
        self.assertFalse(self.w.args.relay)

    def test_without_layer_shell_a_relay_that_dies_before_the_agent_took_the_text_brings_the_window_back(self):
        """Asked for: the same with a relay that is killed and says nothing."""
        self.hidden_after_the_read()
        self.relay_dies()
        self.assertTrue(self.w.tick())
        self.assertTrue(self.w.window.get_visible())
        self.assertEqual((self.w.state, self.preview_text()), ('preview', 'Hallo Welt'))

    def test_without_layer_shell_done_read_before_the_window_saw_its_reply_taken_ends_it(self):
        """A quick editor: the relay reports done before the window's next look at the pipe."""
        self.w.layered = False
        self.w.tick()
        os.read(self.out_r, 4096)
        self.send({'state': 'done'})
        self.assertFalse(self.w.tick())
        self.assertEqual((self.w.state, self.w.exit_code), ('closed', 0))

    def test_without_layer_shell_an_untaken_text_survives_the_reoffer_period(self):
        import bridge
        self.hidden_after_the_read()
        now = time.monotonic()
        with patch('voice.time.monotonic', return_value=now):
            self.send({'state': 'not_taken'})
            self.assertTrue(self.w.tick())
        self.assertFalse(self.w.window.get_visible())
        self.w.player.play.assert_not_called()
        with patch('voice.time.monotonic', return_value=now + bridge.KEEP_SECONDS + 1):
            self.assertTrue(self.w.tick())
            self.send({'state': 'agent_gone'})
            self.assertTrue(self.w.tick())
        self.assertEqual((self.w.state, self.preview_text()), ('preview', 'Hallo Welt'))

    def test_without_layer_shell_a_failed_handover_ends_the_hidden_window(self):
        """Nothing is left to hand over: no later agent end would reach a window that stayed."""
        self.hidden_after_the_read()
        self.send({'state': 'failed'})
        self.assertFalse(self.w.tick())
        self.assertEqual(self.w.state, 'closed')

    def test_a_failure_after_the_text_went_out_never_says_nothing_inserted(self):
        self.shell.set_keyboard_mode.side_effect = RuntimeError('compositor')
        self.assertTrue(self.w.tick())
        self.assertEqual(self.w.state, 'handed')
        self.assertEqual(self.w.kicker.get_text(), 'WIRD EINGEFÜGT …')
        self.w.player.play.assert_not_called()
        self.send({'state': 'done'})
        self.assertFalse(self.w.tick())
        self.assertEqual(self.w.exit_code, 0)

    def test_handed_text_is_not_printed_again_on_exit(self):
        self.w.tick()
        self.send({'state': 'done'})
        self.w.tick()
        self.assertFalse(self.w.result_due())

    def test_window_errors_play_the_sound_in_every_mode(self):
        self.w.args.relay = False
        self.w.fail(backend.VoiceError('kaputt'))
        self.w.player.play.assert_called_once_with('serious')

    def test_relay_only_for_terminal_agents(self):
        for argv in (['voice.py', '--relay'], ['voice.py', '--host', 'OMP', '--relay']):
            with patch('sys.argv', argv), patch.object(voice, 'harden_process'), \
                    patch.object(voice, 'AGENT_HOSTS', ('Pi',)):
                self.assertEqual(voice.main(), 2, argv)

    def test_an_ended_agent_leaves_a_recording_to_copy(self):
        """Card answer: the window keeps the paused recording and says that finishing copies it."""
        self.w.state = voice.WindowState.PAUSE
        self.w.payload = None
        self.send({'state': 'agent_gone'})
        os.close(self.in_w)  # the relay is gone
        self.in_w = None
        self.assertTrue(self.w.tick())
        self.assertTrue(self.w.tick())
        self.assertIsNone(self.w.args.host)
        self.assertEqual(self.w.detail.get_text(), 'OpenCode ist beendet · Enter kopiert')

    def test_an_ended_agent_has_the_finished_dictation_copied(self):
        """Card answer: when the agent ended mid-dictation, finishing copies the text to the clipboard."""
        self.w.payload = None
        self.w.audio.transcript = Mock(return_value='Die blaue Lampe.')
        self.send({'state': 'agent_gone'})
        with patch.object(self.w.window, 'is_active', return_value=True), patch.object(self.w, 'update_progress'):
            self.assertTrue(self.w.tick())
        self.assertTrue(self.w.copied_all)
        self.assertEqual(self.w.detail.get_text(), voice.t('detail.copied_all', seconds=voice.COPIED_SECONDS))

    def test_an_ended_agent_closes_a_window_with_nothing_said(self):
        self.w.state, self.w.payload = voice.WindowState.PAUSE, None
        self.w.audio = SimpleNamespace(segments=0, size=0, close=Mock())
        self.send({'state': 'agent_gone'})
        self.assertFalse(self.w.tick())
        self.assertEqual(self.w.state, 'closed')

    def test_a_text_the_ended_agent_never_took_is_offered_to_copy(self):
        self.assertTrue(self.w.tick())  # hands the text to the relay
        self.send({'state': 'agent_gone'})
        self.assertTrue(self.w.tick())
        self.assertEqual(self.w.state, 'preview')
        buffer = self.w.preview_text.get_buffer()
        self.assertEqual(buffer.get_text(*buffer.get_bounds(), False), 'Hallo Welt')
        self.assertEqual(self.w.detail.get_text(), 'OpenCode ist beendet · nicht eingefügt')

    def test_without_layer_shell_an_agent_that_ends_after_the_text_is_done_costs_nothing(self):
        """Fault: the ended agent was read after the window was destroyed, and printing to the closed pipe crashed."""
        self.w.layered, self.w.open_check, self.w.start_gesture = False, False, None
        read, self.w.out_fd = os.pipe()
        self.addCleanup(os.close, self.w.out_fd)
        os.set_blocking(read, False)
        replies = []

        def loop():
            self.w.tick()
            replies.append(os.read(read, 4096))
            self.w.tick()
            self.send({'state': 'done'})
            os.close(read)  # the relay ends before the window has
            self.w.tick()

        with os.fdopen(os.dup(self.w.out_fd), 'w') as stdout, patch('sys.stdout', stdout), \
                patch.object(self.w.loop, 'run', loop), patch.object(self.w.window, 'present'), \
                patch.object(self.w, 'show_now'), patch.object(self.w, 'microphone'), \
                patch('voice.runtime_dir', return_value=self.lock_path.parent), \
                patch('voice.open_dictation', return_value=(os.open(os.devnull, os.O_RDONLY), self.w.audio)), \
                patch('voice.add_unix_signal'), \
                patch('voice.GLib.timeout_add'):
            self.assertEqual(self.w.run(), 0)
        self.assertEqual(replies, [b'{"version": 1, "text": "Hallo Welt", "closes": true, "hides": true}\n'])

    def test_without_layer_shell_a_text_the_relay_no_longer_reads_stays_in_the_window(self):
        self.w.layered = False
        read, self.w.out_fd = os.pipe()
        self.addCleanup(os.close, self.w.out_fd)
        def agent_ends_now():
            self.send({'state': 'agent_gone'})
            os.close(read)

        self.before_the_write(agent_ends_now)
        self.assertTrue(self.w.tick())
        self.assertTrue(self.w.tick())
        self.assertEqual(self.w.state, 'preview')
        buffer = self.w.preview_text.get_buffer()
        self.assertEqual(buffer.get_text(*buffer.get_bounds(), False), 'Hallo Welt')

    def test_without_layer_shell_an_agent_that_ends_before_the_relay_read_the_text_leaves_it_to_copy(self):
        """Fault: the relay checks its agent before the reply, and the window had closed right after writing it."""
        self.w.layered = False
        relay, agent, ended = self.relay_end()
        self.w.tick()  # the reply is in the pipe
        os.write(ended, b'x')
        got = []
        thread = threading.Thread(target=lambda: got.append(relay.read_text(agent)))
        thread.start()
        while thread.is_alive():
            self.w.tick()
            thread.join(0.01)
        self.w.tick()
        self.assertEqual(got, [None])
        self.assertEqual(self.w.state, 'preview')
        buffer = self.w.preview_text.get_buffer()
        self.assertEqual(buffer.get_text(*buffer.get_bounds(), False), 'Hallo Welt')

    def test_without_layer_shell_backspace_cannot_reset_a_window_whose_text_is_out(self):
        """Fault: a reset window counted as handed over, so the next dictation in it was never written."""
        self.w.layered, self.w.runtime = False, self.lock_path.parent
        self.w.audio.size = 31 * backend.RATE * 2  # long enough that a discard is asked about
        self.w.tick()  # the reply is in the pipe, the relay has not read it yet
        before = self.w.detail.get_text()
        self.w.shown_at = 0.0  # on screen long enough to take keys
        with patch.object(self.w.window, 'is_active', return_value=True), \
                patch('voice.Audio', return_value=SimpleNamespace(segments=0, size=0, close=Mock())) as audio:
            self.w.press(None, voice.Gdk.KEY_BackSpace, 22, 0)
        self.assertEqual(self.w.detail.get_text(), before)  # no discard question that could not be kept
        audio.assert_not_called()  # no fresh recorder to dictate into
        self.assertEqual(os.read(self.out_r, 4096),
                         b'{"version": 1, "text": "Hallo Welt", "closes": true, "hides": true}\n')
        self.assertTrue(self.w.tick())
        self.assertEqual((self.w.state, self.w.window.get_visible()), ('handed', False))

    def test_without_layer_shell_backspace_still_asks_about_a_long_text_that_came_back(self):
        """Fault: with a key held, the agent ended and one Backspace discarded the unread text without asking."""
        self.w.layered, self.w.runtime = False, self.lock_path.parent
        self.w.audio.size = 31 * backend.RATE * 2
        self.w.tick()  # the reply is in the pipe, unread
        self.w.shown_at = 0.0  # on screen long enough to take keys
        with patch.object(self.w.window, 'is_active', return_value=True), \
                patch('voice.Audio', return_value=SimpleNamespace(segments=0, size=0, close=Mock())):
            self.w.press(None, voice.Gdk.KEY_Shift_L, 50, 0)  # held: the preview waits for its release
            self.send({'state': 'agent_gone'})
            self.w.tick()
            self.w.press(None, voice.Gdk.KEY_BackSpace, 22, 0)
            self.assertEqual(self.w.kicker.get_text(), '00:31 VERWERFEN?')
            self.w.release(None, voice.Gdk.KEY_BackSpace, 22, 0)
            self.w.release(None, voice.Gdk.KEY_Shift_L, 50, 0)
            self.w.tick()
        self.assertEqual(self.w.state, 'preview')
        buffer = self.w.preview_text.get_buffer()
        self.assertEqual(buffer.get_text(*buffer.get_bounds(), False), 'Hallo Welt')

    def relay_end(self):
        """(dictation, agent, ended): the relay's real reader on this window's pipes, and a stand-in for the agent's
        pidfd, which turns readable once something is written to `ended`."""
        import bridge
        read, self.w.out_fd = os.pipe()
        self.addCleanup(os.close, self.w.out_fd)
        relay = bridge.Dictation()
        relay.child = SimpleNamespace(stdin=os.fdopen(os.dup(self.in_w), 'wb'), stdout=os.fdopen(read, 'rb'),
                                      poll=lambda: None)
        self.addCleanup(relay.child.stdin.close)
        self.addCleanup(relay.child.stdout.close)
        relay.fd = relay.child.stdin.fileno()
        agent, ended = os.pipe()
        self.addCleanup(os.close, agent)
        self.addCleanup(os.close, ended)
        return relay, agent, ended

    def agent_ends_mid_reply(self, layered):
        """Fault: a text larger than the pipe blocked the write, so the window never heard that its agent was gone."""
        text = 'x' * 70000  # below backend.MAX_TEXT, above the 64 KiB a Linux pipe holds
        self.w.layered, self.w.payload = layered, text
        relay, agent, ended = self.relay_end()
        got = []

        def agent_ends():
            select.select([relay.child.stdout], [], [], 5)  # the window is writing
            os.write(ended, b'x')
            got.append(relay.read_text(agent))

        thread = threading.Thread(target=agent_ends)
        thread.start()
        while thread.is_alive():
            self.w.tick()
            thread.join(0.01)
        self.w.tick()
        self.assertEqual(got, [None])
        self.assertTrue(relay.released)  # a window the relay could not tell is ended with the dictation
        self.assertEqual(self.w.state, 'preview')
        buffer = self.w.preview_text.get_buffer()
        self.assertEqual(buffer.get_text(*buffer.get_bounds(), False), text)

    def test_without_layer_shell_an_agent_that_ends_while_a_long_text_is_written_leaves_it(self):
        self.agent_ends_mid_reply(layered=False)

    def test_an_agent_that_ends_while_a_long_text_is_handed_over_leaves_it_to_copy(self):
        self.agent_ends_mid_reply(layered=True)

    def test_without_layer_shell_the_next_dictation_need_not_wait_for_the_relay_to_read(self):
        """Fault: the lock stayed until a tick after the read, so a dictation started right then found it taken."""
        self.w.layered = False
        self.w.tick()  # the reply is in the pipe, unread
        other = os.open(self.lock_path, os.O_RDWR)
        self.addCleanup(os.close, other)
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def backspace_as_soon_as_a_long_write_gave_up(self, layered):
        """Fault: the text was offered only one tick after the write gave up, and Backspace in between discarded it."""
        text = 'x' * 70000  # above the 64 KiB a Linux pipe holds
        self.w.layered, self.w.payload, self.w.runtime = layered, text, self.lock_path.parent
        relay, agent, ended = self.relay_end()

        def agent_ends():
            select.select([relay.child.stdout], [], [], 5)  # the window is writing
            os.write(ended, b'x')
            relay.read_text(agent)

        thread = threading.Thread(target=agent_ends)
        thread.start()
        self.w.tick()  # returns once the window has heard that the agent is gone
        thread.join(5)
        self.w.shown_at = 0.0  # on screen long enough to take keys
        with patch.object(self.w.window, 'is_active', return_value=True), \
                patch('voice.Audio', return_value=SimpleNamespace(segments=0, size=0, close=Mock())):
            self.w.press(None, voice.Gdk.KEY_BackSpace, 22, 0)
        self.assertEqual(self.w.state, 'preview')
        buffer = self.w.preview_text.get_buffer()
        self.assertEqual(buffer.get_text(*buffer.get_bounds(), False), text)

    def test_without_layer_shell_backspace_right_after_a_given_up_write_keeps_the_text(self):
        self.backspace_as_soon_as_a_long_write_gave_up(layered=False)

    def test_backspace_right_after_a_given_up_handover_keeps_the_text(self):
        self.backspace_as_soon_as_a_long_write_gave_up(layered=True)

    def test_without_layer_shell_a_relay_that_closes_the_pipe_unread_leaves_the_text(self):
        """Fault: the unread bytes stay counted after the reader is gone, so the window waited for ever."""
        self.w.layered = False
        relay, _agent, _ended = self.relay_end()
        self.w.tick()
        relay.child.stdout.close()
        self.w.tick()
        self.w.tick()
        self.assertEqual(self.w.state, 'preview')
        buffer = self.w.preview_text.get_buffer()
        self.assertEqual(buffer.get_text(*buffer.get_bounds(), False), 'Hallo Welt')

    def test_without_layer_shell_a_relay_that_reads_and_closes_between_the_two_looks_has_the_text(self):
        """Fault: counted first and asked second, a relay that had just read and closed looked like one that never read."""
        self.w.layered = False
        relay, agent, _ended = self.relay_end()
        ioctl, got = fcntl.ioctl, []

        def relay_reads_after_the_count(*args):
            count = ioctl(*args)
            if not got:
                got.append(relay.read_text(agent))  # reads the line and closes its end
            return count

        with patch('voice.fcntl.ioctl', relay_reads_after_the_count):
            self.w.tick()
        self.w.tick()
        self.assertEqual(got, [b'Hallo Welt'])
        self.assertEqual((self.w.state, self.w.window.get_visible()), ('handed', False))

    def test_without_layer_shell_closing_still_asks_until_the_relay_has_a_long_text(self):
        """Closing asks about a long text until it is out, and out means read by the relay."""
        self.w.layered = False
        self.w.audio.size = 31 * backend.RATE * 2
        self.w.tick()  # written, not read
        self.w.request_close()
        self.assertEqual(self.w.state, 'transcribe')
        os.read(self.out_r, 4096)
        self.w.tick()
        self.assertEqual(self.w.state, 'handed')  # out: the window is off the screen, nothing left to ask about

    def test_without_layer_shell_a_notice_is_not_sent_into_the_closing_window(self):
        """Fault: the relay told the window that it was about to close, so no desktop notification appeared."""
        import bridge
        self.w.layered = False
        dictation, agent, _ended = self.relay_end()
        module = relay_program
        start_daemon(self, private_runtime(self))
        with patch.object(module, 'notify') as notify:
            relay = module.Relay('OpenCode', ['/bin/true'], bridge.AGENTS['opencode'].key)
            relay.blocked = Mock(return_value=bridge.WaitReason.BUSY)
            self.w.tick()
            relay.results.put((dictation.read_text(agent), None, dictation))
            relay.handle_results()  # before the window's next look at the pipe
        notify.assert_called_once_with(module.t('relay.agent_busy',
                                                keys=module.keytest.dictation_keys(brackets=True)))

    def test_an_agent_that_ends_during_a_discard_question_is_said_after_it(self):
        """Fault: the notice replaced the question's instruction and went away with the question."""
        for press, way in ((self.w.request_close, 'Nochmal Esc oder × drücken'),
                           (self.w.request_reset, 'Nochmal ⌫ drücken')):
            with self.subTest(press=press.__name__):
                self.w.args = SimpleNamespace(host='OpenCode', language='de', relay=True)
                self.w.ended_agent = None
                self.w.state, self.w.payload = voice.WindowState.PAUSE, None
                self.w.audio = SimpleNamespace(segments=1, size=31 * voice.RATE * 2, close=Mock())
                self.w.present_state('Pause', '')
                press()
                self.assertEqual(self.w.detail.get_text(), way)
                self.send({'state': 'agent_gone'})
                self.assertTrue(self.w.tick())
                self.assertEqual(self.w.detail.get_text(), way)
                with patch('voice.time.monotonic', return_value=time.monotonic() + voice.RESET_CONFIRM_WINDOW + 1):
                    self.assertTrue(self.w.tick())
                self.assertEqual(self.w.detail.get_text(), 'OpenCode ist beendet · Enter kopiert')

    def test_what_follows_done_does_not_change_how_the_window_closed(self):
        """Fault: done and agent_gone in one read turned exit code 0 into 1."""
        for then in ('agent_gone', 'end of the pipe'):
            with self.subTest(then=then):
                self.doCleanups()
                self.setUp()
                self.w.tick()
                if then == 'agent_gone':
                    self.send({'state': 'done'}, {'state': 'agent_gone'})
                else:
                    self.send({'state': 'done'})
                    os.close(self.in_w)
                    self.in_w = None
                self.assertFalse(self.w.tick())
                self.assertEqual((self.w.state, self.w.exit_code), ('closed', 0))

    def test_the_ended_agent_stays_said_when_sound_arrives(self):
        """Fault: the first sound of a recording, or sound after silence, put the empty hint over the notice."""
        self.w.state, self.w.payload = voice.WindowState.PAUSE, None
        self.w.audio = Mock(segments=1, size=64000, size_since_start=0, early_on=False, started=time.monotonic())
        self.w.audio.frames.return_value = None
        gone = 'OpenCode ist beendet · Enter kopiert'
        for patcher in (patch.object(self.w, 'microphone'), patch('voice.load_settings', return_value={}),
                        patch('voice.dictation_words', return_value=None)):
            patcher.start()
            self.addCleanup(patcher.stop)

        def sound_arrives():
            self.w.audio.size_since_start = 3200
            self.assertTrue(self.w.tick())
            self.assertEqual(self.w.detail.get_text(), gone)
            self.w.audio.size_since_start = 0

        self.w.start_recording(None, voice.Gdk.KEY_space)
        self.send({'state': 'agent_gone'})
        self.assertTrue(self.w.tick())
        sound_arrives()
        for db in [voice.MUTED_DB - 1] * voice.MUTED_TICKS + [voice.MUTED_DB + 1]:
            self.w.check_muted(db)
        self.assertEqual(self.w.detail.get_text(), gone)
        self.w.pause()
        self.w.start_recording(None, voice.Gdk.KEY_space)
        sound_arrives()

    def test_the_ended_agent_stays_said_while_the_text_is_recognized(self):
        """Fault: the progress percentage, or the line saying the work is local, replaced the notice."""
        gone = 'OpenCode ist beendet · Enter kopiert'
        for ends in ('before the recognition', 'during the recognition'):
            with self.subTest(ends=ends):
                self.doCleanups()
                self.setUp()
                self.w.state, self.w.payload = voice.WindowState.PAUSE, None
                self.w.audio = Mock(segments=1, size=64000, early_on=False)
                self.w.audio.progress.return_value = 50
                self.w.audio.transcript.return_value = None
                if ends == 'before the recognition':
                    self.send({'state': 'agent_gone'})
                    self.assertTrue(self.w.tick())
                with patch.object(self.w, 'after_processing_frame'), patch('voice.load_settings', return_value={}), \
                        patch('voice.dictation_words', return_value=None):
                    self.w.transcribe()
                self.w.preparing = False
                if ends == 'during the recognition':
                    self.send({'state': 'agent_gone'})
                self.assertTrue(self.w.tick())
                self.assertEqual(self.w.detail.get_text(), gone)
                self.assertEqual(self.w.progress.get_fraction(), 0.5)

    def test_a_long_text_offered_after_the_agent_ended_is_not_discarded_by_one_press(self):
        """Asked for: the preview after an ended agent asks like the standalone one."""
        self.w.audio.size = 31 * voice.RATE * 2
        self.assertTrue(self.w.tick())
        self.send({'state': 'agent_gone'})
        self.assertTrue(self.w.tick())
        self.w.request_close()
        self.assertEqual((self.w.state, self.w.kicker.get_text()), ('preview', '00:31 VERWERFEN?'))
        self.w.request_close()
        self.assertEqual(self.w.state, 'closed')

    def test_an_esc_from_the_pi_terminal_asks_before_a_long_recording_goes(self):
        """Audit finding 7: from 30 s of audio a second Esc within 2.5 s discards, in the terminal as in the window."""
        self.w.args = SimpleNamespace(host='Pi', language='de', relay=False)
        self.w.state, self.w.payload = voice.WindowState.PAUSE, None
        self.w.audio = SimpleNamespace(segments=1, size=31 * voice.RATE * 2, close=Mock())
        os.write(self.in_w, b'esc\n')
        self.assertTrue(self.w.tick())
        self.assertEqual(self.w.state, 'pause')
        os.write(self.in_w, b'esc\n')
        self.assertFalse(self.w.tick())
        self.assertEqual(self.w.state, 'closed')


class SoundTests(unittest.TestCase):
    """Error sound: a fixed choice of three bundled files, played by pw-play without shell or user data."""

    def setUp(self):
        import sound
        self.sound = sound

    def test_choice_falls_back_to_the_default(self):
        self.assertEqual(self.sound.choice({}), 'serious')
        for value in ('bell', 'error', 'serious', 'off'):
            self.assertEqual(self.sound.choice({'error_sound': value}), value)
        for value in ('loud', '', None, 3, ['bell'], '../dialog-error', 'Bell'):
            self.assertEqual(self.sound.choice({'error_sound': value}), 'serious', value)

    def test_paths_only_point_at_the_three_bundled_files(self):
        folder = Path(self.sound.__file__).with_name('sounds')
        self.assertEqual({name: self.sound.path(name) for name in self.sound.CHOICES}, {
            'off': None, 'bell': folder / 'bell-window-system.oga', 'error': folder / 'dialog-error.oga',
            'serious': folder / 'dialog-error-serious.oga'})
        for name in ('../x', '/etc/passwd', 'dialog-error.oga', '', None):
            self.assertIsNone(self.sound.path(name))
        for name in ('bell', 'error', 'serious'):
            data = self.sound.path(name).read_bytes()
            self.assertTrue(data.startswith(b'OggS'))  # shipped unchanged, Ogg Vorbis
            self.assertIn('CC-BY-SA-4.0', self.sound.path(name).with_suffix('.oga.license').read_text())
        self.assertTrue((folder.parent / 'LICENSES/CC-BY-SA-4.0.txt').is_file())

    def test_play_runs_pw_play_without_shell_and_with_a_minimal_environment(self):
        player = self.sound.Player()
        child = MagicMock(pid=4242)
        env = {'XDG_RUNTIME_DIR': '/run/user/1', 'PIPEWIRE_RUNTIME_DIR': '/run/pw', 'HOME': '/h', 'LD_PRELOAD': 'x'}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(self.sound.subprocess, 'Popen', return_value=child) as popen, \
                patch.object(self.sound.GLib, 'child_watch_add') as watch, \
                patch.object(self.sound.os, 'access', return_value=True):
            self.assertTrue(player.play('error'))
            self.assertFalse(player.play('serious'))  # one sound at a time
            watch.call_args[0][2](4242, 0)  # pw-play ended and was reaped
            self.assertTrue(player.play('bell'))
            self.assertFalse(self.sound.Player().play('off'))
        argv, kwargs = popen.call_args_list[0][0][0], popen.call_args_list[0][1]
        self.assertEqual(argv, ['/usr/bin/pw-play', str(self.sound.path('error'))])
        self.assertEqual(kwargs['env'], {'XDG_RUNTIME_DIR': '/run/user/1', 'PIPEWIRE_RUNTIME_DIR': '/run/pw'})
        self.assertEqual(kwargs['cwd'], '/')
        self.assertTrue(kwargs['start_new_session'])
        self.assertNotIn('shell', kwargs)
        for stream in ('stdin', 'stdout', 'stderr'):
            self.assertEqual(kwargs[stream], subprocess.DEVNULL)
        self.assertEqual(popen.call_count, 2)

    def test_missing_player_or_file_stays_silent(self):
        player = self.sound.Player()
        with patch.object(self.sound.subprocess, 'Popen') as popen:
            with patch.object(self.sound.os, 'access', return_value=False):
                self.assertFalse(player.play('error'))
            with patch.object(self.sound, 'FOLDER', Path('/nonexistent')), \
                    patch.object(self.sound.os, 'access', return_value=True):
                self.assertFalse(player.play('error'))
            popen.assert_not_called()
        with patch.object(self.sound.os, 'access', return_value=True), \
                patch.object(self.sound.subprocess, 'Popen', side_effect=OSError):
            self.assertFalse(player.play('error'))


@needs_screen
class CloseConfirmTests(unittest.TestCase):
    """Esc and the close button ask once before they throw away a long recording, like Backspace does."""

    def setUp(self):
        KeyStateTests.setUp(self)
        self.w.runtime = Path('/run/test')
        self.clock = patch('voice.time.monotonic', return_value=1000.0)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)

    def down(self, key):
        self.w.press(None, key, key, 0)

    def up(self, key):
        self.w.release(None, key, key, 0)

    def at(self, seconds):
        self.now.return_value = 1000.0 + seconds

    def long_take(self, seconds=45):
        self.w.audio.size = 32000 * seconds

    def test_escape_asks_before_closing_a_long_recording(self):
        self.long_take()
        self.down(voice.Gdk.KEY_Escape)
        self.assertEqual(self.w.state, 'pause')
        self.w.loop.quit.assert_not_called()
        self.w.kicker.set_text.assert_called_with('00:45 VERWERFEN?')
        self.w.detail.set_text.assert_called_with('Nochmal Esc oder × drücken')
        self.at(0.5)
        self.down(voice.Gdk.KEY_Escape)  # held Esc (key repeat) never discards
        self.assertEqual(self.w.state, 'pause')
        self.w.loop.quit.assert_not_called()
        self.up(voice.Gdk.KEY_Escape)
        self.at(1)
        self.down(voice.Gdk.KEY_Escape)
        self.assertEqual((self.w.state, self.w.exit_code), ('closed', 1))
        self.w.loop.quit.assert_called_once()

    def test_the_close_button_asks_the_same_way_and_always_swallows_the_event(self):
        self.long_take()
        self.assertTrue(self.w.close_request())
        self.assertEqual(self.w.state, 'pause')
        self.at(1)
        self.assertTrue(self.w.close_request())
        self.assertEqual(self.w.state, 'closed')

    def test_escape_and_the_close_button_confirm_each_other(self):
        self.long_take()
        self.down(voice.Gdk.KEY_Escape)
        self.at(1)
        self.w.close_request()
        self.assertEqual(self.w.state, 'closed')

    def test_short_recordings_close_at_once(self):
        self.long_take(29)
        self.down(voice.Gdk.KEY_Escape)
        self.assertEqual(self.w.state, 'closed')

    def test_the_limit_is_the_one_backspace_uses(self):
        self.long_take(30)
        self.down(voice.Gdk.KEY_Escape)
        self.assertEqual(self.w.state, 'pause')

    def test_the_question_runs_out(self):
        self.long_take()
        self.down(voice.Gdk.KEY_Escape)
        self.up(voice.Gdk.KEY_Escape)
        self.at(voice.RESET_CONFIRM_WINDOW + 0.1)
        self.down(voice.Gdk.KEY_Escape)
        self.up(voice.Gdk.KEY_Escape)
        self.assertEqual(self.w.state, 'pause')  # too late: asked again instead of closing
        self.at(voice.RESET_CONFIRM_WINDOW + 0.5)
        self.down(voice.Gdk.KEY_Escape)
        self.assertEqual(self.w.state, 'closed')

    def test_a_question_for_backspace_is_not_an_answer_for_escape(self):
        self.long_take()
        with patch('voice.Audio'):
            self.down(voice.Gdk.KEY_BackSpace)
        self.at(0.5)
        self.down(voice.Gdk.KEY_Escape)
        self.assertEqual(self.w.state, 'pause')

    def test_a_key_held_across_a_focus_change_does_not_answer_the_question(self):
        """Asked for: holding Esc never discards a long recording. Closing Settings, or another window for a moment,
        gives the window the key's repeat as a new press. Backspace is held the same way."""
        self.long_take()
        for name, key in (('Esc', voice.Gdk.KEY_Escape), ('Backspace', voice.Gdk.KEY_BackSpace)):
            with self.subTest(name), patch('voice.Audio') as fresh:
                self.down(key)
                self.assertIsNotNone(self.w.asked)
                self.w.window.is_active.return_value = False
                self.w.focus_changed()
                self.assertIsNone(self.w.asked)
                self.w.window.is_active.return_value = True
                self.w.focus_changed()
                self.at(0.6)
                self.down(key)
                self.up(key)
                self.assertEqual(self.w.state, 'pause')
                fresh.assert_not_called()

    def test_a_recording_in_progress_and_a_running_transcription_are_protected_too(self):
        self.long_take()
        for state in ('record', 'transcribe'):
            with self.subTest(state=state):
                self.w.state = state
                self.w.close_guard.disarm()
                self.w.close_request()
                self.assertEqual(self.w.state, state)

    def test_the_question_stays_visible_while_the_transcription_reports_progress(self):
        self.long_take()
        self.w.state = 'transcribe'
        self.w.last_progress = None
        self.w.audio.progress.return_value = 40
        self.w.close_request()
        self.w.detail.set_text.reset_mock()
        voice.VoiceWindow.update_progress(self.w)
        self.w.detail.set_text.assert_not_called()
        self.at(voice.RESET_CONFIRM_WINDOW + 0.1)
        self.w.audio.progress.return_value = 41
        voice.VoiceWindow.update_progress(self.w)
        self.assertIn('41', self.w.detail.set_text.call_args[0][0])

    def test_nothing_to_lose_nothing_to_ask(self):
        self.long_take()
        for state in ('error', 'handed', 'closed'):
            with self.subTest(state=state):
                self.w.state = state
                self.w.close_request()
                self.assertEqual(self.w.state, 'closed')
        self.w.state = 'pause'
        self.w.audio = None  # a failed start: no recording at all
        self.w.close_request()
        self.assertEqual(self.w.state, 'closed')

    def test_signals_end_the_window_without_asking(self):
        self.long_take()
        self.assertTrue(self.w.terminate())  # SIGHUP / SIGINT / SIGTERM: nobody is there to answer
        self.assertEqual(self.w.state, 'closed')

    def test_both_languages_have_the_question(self):
        for code in ('de', 'en'):
            i18n.set_language(code)
            try:
                text = i18n.t('warn.close', length='00:45')
            finally:
                i18n.set_language('de')
            self.assertIn('00:45', text)
            self.assertIn('Esc', text)


class RelayNoticeTests(unittest.TestCase):
    """--key-test knows only its own shell: it says so when that shell runs without a dictation relay."""

    def setUp(self):
        import keytest
        self.keytest = keytest

    def test_silent_inside_a_relay_session(self):
        self.assertEqual(self.keytest.relay_notice({'WHISPTASTIC_RELAY': 'relay-0123456789abcdef'}), [])

    def test_names_the_launchers_when_the_variable_is_missing_or_empty(self):
        for env in ({}, {'WHISPTASTIC_RELAY': ''}):
            with self.subTest(env=env):
                text = ' '.join(self.keytest.relay_notice(env))
                self.assertIn('whisptastic-agent claude', text)  # one example, the guide lists the launchers

    def test_main_prints_it_after_the_advice_for_every_outcome(self):
        for outcome in ('ok', 'nothing', 'plain'):
            with self.subTest(outcome=outcome):
                for extra_env, present in (({}, True), ({'WHISPTASTIC_RELAY': 'relay-0123456789abcdef'}, False)):
                    out = io.StringIO()
                    with patch.dict(os.environ, extra_env, clear=False), \
                            patch.object(self.keytest.os, 'isatty', return_value=True), \
                            patch.object(self.keytest, 'detect', return_value=('kitty', [])), \
                            patch.object(self.keytest, 'run_test', return_value=(outcome, b'')), \
                            patch.object(self.keytest, 'run_right_ctrl_test', return_value='nothing'), \
                            patch.object(self.keytest.hotkey, 'desktop_owner', return_value=None), \
                            patch('sys.stdout', out):
                        if not extra_env:
                            os.environ.pop('WHISPTASTIC_RELAY', None)
                        self.keytest.main()
                    (self.assertIn if present else self.assertNotIn)('whisptastic-agent', out.getvalue())


class LastDictationTests(unittest.TestCase):
    """The relay keeps the last text in memory only; the window can ask for it again."""

    window = staticmethod(RelayHandoverTests.fake_window)

    def setUp(self):
        import bridge
        self.bridge = bridge
        self.relay = relay
        self.runtime = private_runtime(self)
        self.daemon = start_daemon(self, self.runtime)
        self.r = self.relay.Relay('OpenCode', ['/bin/true'], bridge.AGENTS['opencode'].key)
        self.r.deliver = Mock()
        self.notify = patch.object(self.relay, 'notify').start()
        self.addCleanup(patch.stopall)

    def result(self, text, window=None):
        self.r.results.put((text, None, window or self.window()))
        self.r.handle_results()

    def test_the_reply_line_for_again_has_its_own_shape(self):
        parse = self.bridge.Dictation.parse
        self.assertIs(parse(b'{"version": 1, "again": true}'), self.bridge.Dictation.AGAIN)
        for bad in (b'{"version": 1, "again": false}', b'{"version": 1, "again": "true"}', b'{"version": 1, "again": 1}',
                    b'{"version": 1, "again": true, "text": "x"}', b'{"version": 2, "again": true}', b'{"again": true}'):
            with self.subTest(bad=bad), self.assertRaises(backend.VoiceError):
                parse(bad)

    def test_a_dictation_is_remembered_in_memory(self):
        self.assertIsNone(self.r.last_text)
        self.result(b'Hallo Welt')
        self.assertEqual(self.r.last_text, b'Hallo Welt')
        self.result(b'Zweiter Text')
        self.assertEqual(self.r.last_text, b'Zweiter Text')

    def test_nothing_is_remembered_for_a_cancelled_or_failed_dictation(self):
        self.result(b'Hallo')
        self.result(None)
        self.r.results.put((None, True, self.window()))
        self.r.handle_results()
        self.assertEqual(self.r.last_text, b'Hallo')  # the earlier one stays offered

    def test_again_hands_the_remembered_text_over_like_a_new_one(self):
        self.result(b'Hallo Welt')
        self.r.deliver.reset_mock()
        self.result(self.relay.Dictation.AGAIN)
        self.r.deliver.assert_called_once()
        self.assertEqual(self.daemon.boxes[self.r.relay_id].text, 'Hallo Welt')
        self.assertEqual(self.r.last_text, b'Hallo Welt')  # and can be asked for once more

    def test_again_without_a_remembered_text_says_failed(self):
        window = self.window()
        self.result(self.relay.Dictation.AGAIN, window)
        self.r.deliver.assert_not_called()
        window.send.assert_called_with('failed', None)

    def test_the_window_is_told_only_when_there_is_something_to_offer(self):
        class Quiet(self.bridge.Dictation):
            def start(self, host, relay=True, right_ctrl=None):
                self.started = True

            def read_text(self, parent):
                return None
        with patch.object(os, 'pidfd_open', return_value=os.open('/dev/null', os.O_RDONLY)):
            first = Quiet()
            first.send = Mock()
            self.r.pid = os.getpid()
            self.r.wake_w = os.open('/dev/null', os.O_WRONLY)
            self.addCleanup(os.close, self.r.wake_w)
            self.r.dictate(first)
            first.send.assert_not_called()
            self.r.last_text = b'Hallo'
            second = Quiet()
            second.send = Mock()
            self.r.dictate(second)
            second.send.assert_called_once_with('again')

    def test_the_text_is_forgotten_when_the_relay_ends(self):
        self.r.last_text = b'Hallo'
        self.r.drop_pending()
        self.assertIsNone(self.r.last_text)

    def test_the_remembered_text_never_reaches_a_file_notification_or_state_line(self):
        window = self.window()
        self.result(b'Geheimer Satz', window)
        self.r.box.drop()  # the agent took it: only the relay's copy in memory is left
        self.assertEqual([p for p in self.runtime.rglob('*') if p.is_file() and p.stat().st_size], [])
        self.notify.assert_not_called()
        for call in window.send.call_args_list:
            self.assertNotIn('Geheimer', str(call))


@needs_screen
class AgainWindowTests(unittest.TestCase):
    """The studio offers the last dictation again (R) when the relay says there is one."""

    send = RelayWindowTests.send

    def setUp(self):
        RelayWindowTests.setUp(self)
        os.set_blocking(self.out_r, False)  # a request that never came is a failing test, not a hanging one
        self.w.audio = SimpleNamespace(segments=0, size=0, close=Mock())
        self.w.state, self.w.payload = 'pause', None
        self.w.shown_at = 0.0
        self.w.activated_at = 0.0
        self.w.active_once = True
        self.w.window = Mock(wraps=self.w.window, is_active=Mock(return_value=True))
        self.w.input_ready = Mock(return_value=True)
        self.w.present_state(voice.t('state.ready'), '')

    def press(self, key=voice.Gdk.KEY_r, mods=0):
        return self.w.press(None, key, 27, mods)

    def test_hidden_until_the_relay_offers_it(self):
        self.assertFalse(self.w.again_button.get_visible())
        self.assertTrue(self.w.tick())
        self.assertFalse(self.w.again_button.get_visible())
        self.send({'state': 'again'})
        self.assertTrue(self.w.tick())
        self.w.present_state(voice.t('state.ready'), '')
        self.assertTrue(self.w.again_button.get_visible())

    def test_r_hands_the_request_over_and_the_window_shows_the_handover(self):
        self.send({'state': 'again'})
        self.w.tick()
        self.assertTrue(self.press())
        self.assertEqual(os.read(self.out_r, 4096), b'{"version": 1, "again": true}\n')
        self.assertEqual(self.w.state, 'handed')
        self.assertIsNone(self.w.lock)
        self.shell.set_keyboard_mode.assert_called_with(self.w.window, self.shell.KeyboardMode.NONE)
        self.assertEqual(self.w.kicker.get_text(), 'WIRD EINGEFÜGT …')
        self.assertFalse(self.w.again_button.get_visible())
        self.send({'state': 'done'})
        self.assertFalse(self.w.tick())
        self.assertEqual(self.w.exit_code, 0)
        self.assertFalse(self.w.result_due())  # nothing is printed on exit: the relay has the text

    def test_the_button_does_the_same(self):
        self.send({'state': 'again'})
        self.w.tick()
        self.w.again_button.emit('clicked')
        self.assertEqual(os.read(self.out_r, 4096), b'{"version": 1, "again": true}\n')

    def test_r_does_nothing_without_an_offer(self):
        self.press()
        with self.assertRaises(BlockingIOError):
            os.read(self.out_r, 10)
        self.assertEqual(self.w.state, 'pause')

    def test_not_while_there_is_a_recording_and_not_with_a_modifier(self):
        self.send({'state': 'again'})
        self.w.tick()
        self.press(mods=voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.audio.segments = 1
        self.w.present_state(voice.t('state.paused'), '')
        self.assertFalse(self.w.again_button.get_visible())
        self.press()
        self.w.audio.segments = 0
        self.w.state = 'record'
        self.press()
        with self.assertRaises(BlockingIOError):
            os.read(self.out_r, 10)

    def test_without_the_floating_layer_there_is_no_offer(self):
        self.w.layered = False  # a normal window cannot give the keyboard back, the text could not be handed over
        self.send({'state': 'again'})
        self.w.tick()
        self.w.present_state(voice.t('state.ready'), '')
        self.assertFalse(self.w.again_button.get_visible())

    def test_the_offer_is_ignored_outside_relay_mode(self):
        self.w.args = SimpleNamespace(host='Pi', language='de')
        self.w.again_offered = True
        self.w.present_state(voice.t('state.ready'), '')
        self.assertFalse(self.w.again_button.get_visible())


@needs_screen
class CloseConfirmHardeningTests(unittest.TestCase):
    """Regression tests for held Esc, last-minute limit warning, mini view, signal wiring and relay core dumps."""

    down, up, at, long_take = CloseConfirmTests.down, CloseConfirmTests.up, CloseConfirmTests.at, CloseConfirmTests.long_take

    def setUp(self):
        CloseConfirmTests.setUp(self)
        self.w.toggle_view = MagicMock(side_effect=lambda view=None: setattr(
            self.w, 'view', view or ('pill' if self.w.view == 'studio' else 'studio')))

    def test_limit_warning_does_not_overwrite_close_question(self):
        self.long_take(voice.HOLD_SECONDS - 45)
        self.w.state = 'record'
        self.w.capture_live = True
        self.w.audio.started = 1000.0
        self.w.audio.size_since_start = 1024
        self.w.audio.frames.return_value = None
        self.w.parent_alive = MagicMock(return_value=True)
        self.w.keep_placed = MagicMock()
        self.w.elapsed = MagicMock()
        self.down(voice.Gdk.KEY_Escape)
        self.assertIn('14:15', self.w.kicker.set_text.call_args[0][0])
        self.w.detail.set_text.reset_mock()
        self.at(0.05)
        voice.VoiceWindow.tick(self.w)
        self.w.detail.set_text.assert_not_called()
        self.at(voice.RESET_CONFIRM_WINDOW + 0.1)
        voice.VoiceWindow.tick(self.w)
        self.assertIn('00:45', self.w.detail.set_text.call_args[0][0])

    def test_second_close_question_in_mini_view_still_switches_to_studio(self):
        self.long_take()
        self.w.view = 'pill'
        self.down(voice.Gdk.KEY_Escape)
        self.assertEqual(self.w.view, 'studio')
        self.up(voice.Gdk.KEY_Escape)
        self.at(voice.RESET_CONFIRM_WINDOW + 0.1)
        self.w.view = 'pill'
        self.down(voice.Gdk.KEY_Escape)
        self.assertEqual(self.w.view, 'studio')

    def test_a_second_window_never_takes_the_keyboard_from_the_recording(self):
        """Asked for: two tabs. A window that opens while another one records would pause it by taking the focus."""
        record_in_window(self)
        self.w.open_check, self.w.lock = False, None
        with (patch('voice.GLib.timeout_add'), patch('voice.add_unix_signal'),
              patch('voice.runtime_dir', return_value=Path('/run/test')),
              patch('voice.lock_runtime', side_effect=backend.AlreadyOpen('belegt')),
              patch('subprocess.Popen') as popen, contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(voice.VoiceWindow.run(self.w), 1)
        self.w.window.present.assert_not_called()
        self.assertEqual(popen.call_args.args[0][-1], 'belegt')  # said in a notification instead

    def test_run_wires_unix_signals_to_terminate(self):
        record_in_window(self)
        self.w.layered = True
        self.w.clip = None
        self.w.release_lock()
        self.w.exit_code = 1
        self.w.present_state = MagicMock()
        self.w.microphone = MagicMock()
        quick_devices(self)
        self.w.result_due = MagicMock(return_value=False)
        self.w.window.destroy = MagicMock()
        self.w.window.present = MagicMock()
        registered = {}

        def capture_signal(_prio, sig, handler):
            registered[sig] = handler
            return 1

        audio = self.w.audio
        with (patch('voice.GLib.timeout_add'),
              patch('voice.add_unix_signal', side_effect=capture_signal),
              patch('voice.runtime_dir', return_value=Path('/run/test')),
              patch('voice.lock_runtime', return_value=99),
              patch('voice.Audio', return_value=audio),
              patch('voice.os.close')):
            voice.VoiceWindow.run(self.w)

        self.w.lock = None  # 99 was only a number, there is nothing to close
        for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            self.assertIn(sig, registered)
            self.assertEqual(registered[sig], self.w.terminate)
            self.w.audio = audio
            self.w.state = 'pause'
            self.long_take()
            self.assertTrue(registered[sig]())
            self.assertEqual(self.w.state, 'closed')

    def test_start_does_not_use_the_deprecated_signal_function(self):
        """docs/troubleshooting.md: Whisptastic already calls `GLibUnix.signal_add`. Only touching the old function
        prints a warning at every start."""
        if not hasattr(voice.GLibUnix, 'signal_add'):
            self.skipTest('this PyGObject has no GLibUnix.signal_add')
        # -W: Python hides these warnings in imported modules and shows them only in the started script
        result = subprocess.run([sys.executable, '-W', 'always::DeprecationWarning', '-B', '-c', 'import voice'],
                                cwd=Path(__file__).parent, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('GLib.unix_signal_add is deprecated', result.stderr)

    def test_relay_disables_core_dumps_after_spawn(self):
        """Core dumps go off only after the agent started, which keeps its own setting."""
        import bridge
        r = relay.Relay('OpenCode', ['/bin/true'], bridge.AGENTS['opencode'].key)
        order = []

        def fake_spawn(*_args):
            order.append('spawn')
            return 12345, 7

        def fake_disable():
            order.append('disable_core_dumps')

        with (patch('relay.termios.tcgetattr', return_value=[]),
              patch('relay.os.pipe2', return_value=(10, 11)),
              patch('relay.signal.set_wakeup_fd'),
              patch('relay.signal.signal'),
              patch('relay.window_size', return_value=None),
              patch('relay.spawn', side_effect=fake_spawn),
              patch('relay.disable_core_dumps', side_effect=fake_disable),
              patch('relay.os.set_blocking'),
              patch.object(r, 'raw'),
              patch.object(r, 'loop'),
              patch.object(r, 'restore'),
              patch.object(r, 'drop_pending'),
              patch.object(r, 'close_window')):
            r.run()
        self.assertEqual(order, ['spawn', 'disable_core_dumps'])

    def test_disable_core_dumps_sets_rlimit_and_prctl(self):
        code = (
            'import ctypes, resource, backend; '
            'backend.disable_core_dumps(); '
            'dumpable = ctypes.CDLL(None, use_errno=True).prctl(3, 0, 0, 0, 0); '
            'print(resource.getrlimit(resource.RLIMIT_CORE), dumpable)'
        )
        out = subprocess.run([sys.executable, '-B', '-c', code], cwd=Path(__file__).parent,
                             capture_output=True, text=True, check=True)
        import resource
        expected = '(0, 0) 0' if resource.getrlimit(resource.RLIMIT_CORE)[1] == 0 else '(1, 1) 0'
        self.assertEqual(out.stdout.strip(), expected)


class RelayDrainTests(unittest.TestCase):
    """Relay.drain(): what the agent printed before it exited, on a terminal that takes it slowly."""

    def test_writes_slower_than_the_time_limit_lose_nothing(self):
        import bridge
        r = relay.Relay('Claude Code', ['/bin/true'], bridge.AGENTS['claude'].key)
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        tty.setraw(slave)
        output = b''.join(b'%07d ' % n for n in range(1500)) + b'\x1b[?25h<<end>>'  # several reads of the master
        def agent():  # exits once the terminal holds all it printed
            view = memoryview(output)
            while view:
                view = view[os.write(slave, view):]
            os.close(slave)
        writer = threading.Thread(target=agent, daemon=True)
        writer.start()
        self.assertTrue(select.select([master], [], [], 5)[0])
        os.set_blocking(master, False)
        r.master, r.status = master, 0
        written = bytearray()

        def slow_terminal(data):
            if data:
                time.sleep(relay.DRAIN_SECONDS + 0.1)
                written.extend(data)
        with patch.object(r, 'write_out', slow_terminal):
            r.drain()
        self.assertEqual(bytes(written), output)


class RelaySuspendTests(unittest.TestCase):
    """Relay.suspend(), Ctrl+Z: the shell gets the terminal back after the agent's last output."""

    def test_a_program_that_keeps_printing_does_not_hold_the_terminal(self):
        import bridge
        r = relay.Relay('Claude Code', ['/bin/true'], bridge.AGENTS['claude'].key)
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        tty.setraw(slave)
        os.set_blocking(master, False)
        os.set_blocking(slave, False)
        r.master, r.pid = master, 999999999
        # the agent's last redraw and its way out of the alternate screen, more than one read of the master
        last = b''.join(b'%07d ' % n for n in range(1400)) + b'\x1b[?1049l\x1b[?25h'
        self.assertEqual(os.write(slave, last), len(last))
        written = bytearray()

        def terminal(data):  # the program left running has printed more by the time the terminal took this
            written.extend(data)
            if len(written) > 1 << 20:
                self.fail('suspend() still reads after 1 MiB')
            with contextlib.suppress(BlockingIOError):
                while os.write(slave, b'downloading ... 42%\r' * 200):
                    pass
        with patch.object(r, 'write_out', terminal), patch.object(r, 'raw'), patch.object(r, 'restore'), \
                patch.object(r, 'send'), patch.object(relay.os, 'killpg') as stop, \
                patch.object(relay.termios, 'tcgetattr'), patch.object(relay, 'window_size', return_value=None):
            r.suspend()
        self.assertEqual(bytes(written[:len(last)]), last)
        stop.assert_called_once_with(os.getpgrp(), signal.SIGTSTP)

    def test_right_ctrl_z_leaves_no_combination_behind(self):
        """Right Ctrl is let go in the shell, unseen, so the next press after fg may arrive as a repeat."""
        import bridge
        r = relay.Relay('Claude Code', ['/bin/true'], bridge.AGENTS['claude'].key)
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        r.master, r.pid = master, 999999999
        r.keys.gestures += [relay.PRESS, relay.KEY]
        r.gestures()
        with patch.object(r, 'write_out'), patch.object(r, 'raw'), patch.object(r, 'restore'), \
                patch.object(r, 'send'), patch.object(relay.os, 'killpg'), \
                patch.object(relay.termios, 'tcgetattr'), patch.object(relay, 'window_size', return_value=None):
            r.suspend()
        r.keys.gestures.append(relay.REPEAT)
        r.gestures()
        self.assertIsNotNone(r.rctrl_at)

    def test_a_terminal_that_closes_just_after_fg_is_a_hang_up(self):
        """Closed between the check that it is there and the next use of it."""
        import bridge
        import termios
        r = relay.Relay('Claude Code', ['/bin/true'], bridge.AGENTS['claude'].key)
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        r.master, r.pid = master, 999999999
        gone = termios.error(errno.EIO, 'Input/output error')
        with patch.object(r, 'write_out'), patch.object(r, 'send'), patch.object(r, 'hang_up') as hang_up, \
                patch.object(relay.os, 'killpg'), patch.object(relay, 'terminal_gone', return_value=False), \
                patch.object(relay.termios, 'tcgetattr', side_effect=gone):
            r.suspend()
        hang_up.assert_called_once_with()


class RelayLifecycleBaselineTests(unittest.TestCase):
    """Baseline contract for Relay dictation/waiting/delivery/alert lifecycle and Enter blocking."""

    fake_window = staticmethod(RelayHandoverTests.fake_window)
    pending = RelayHandoverTests.pending

    def setUp(self):
        RelayHandoverTests.setUp(self)
        self.r = self.relay.Relay('Claude Code', ['/bin/true'], self.bridge.AGENTS['claude'].key)
        self.window = self.r.window = RelayHandoverTests.fake_window()

    def test_enter_blocking_across_dictating_waiting_delivering_and_done(self):
        self.assertFalse(self.r.keys.block_enter)
        # Start dictating: Enter blocked, second press ignored
        with patch.object(self.relay.threading, 'Thread') as thread:
            self.r.pressed()
            self.assertIsNotNone(self.r.dictation)
            self.assertTrue(self.r.keys.block_enter)
            self.r.pressed()
            thread.assert_called_once()

        # Result arrives while blocked by editor -> waiting: Enter unblocked
        fake_win = RelayHandoverTests.fake_window()
        self.r.results.put((b'Hallo', None, fake_win))
        with patch.object(self.r, 'blocked', return_value='editor'):
            self.r.handle_results()
        self.assertIsNone(self.r.dictation)
        self.assertIsNotNone(self.r.waiting)
        self.assertFalse(self.r.keys.block_enter)

        # Editor closes -> delivering: Enter blocked again
        with patch.object(self.r, 'blocked', return_value=None):
            self.r.check_delivery()
        self.assertIsNone(self.r.waiting)
        self.assertIsNotNone(self.r.delivery)
        self.assertTrue(self.r.keys.block_enter)

        # Delivery finishes -> idle: Enter unblocked
        self.r.box.drop()
        self.r.check_delivery()
        self.assertIsNone(self.r.delivery)
        self.assertFalse(self.r.keys.block_enter)

    def test_phase_tracks_full_slow_delivery_progression(self):
        self.assertIsNone(self.r.delivery)
        self.assertIsNone(self.r.waiting)
        self.assertFalse(self.r.alert)
        self.pending()
        self.r.deliver()
        self.assertIsNotNone(self.r.delivery)
        self.assertIsNone(self.r.reported)
        start = self.r.delivery[1]
        with patch.object(self.relay.time, 'monotonic', return_value=start + self.relay.LATE_SECONDS + 0.1):
            self.r.check_delivery()
        self.assertEqual(self.r.reported, self.relay.RelayState.LATE)
        with patch.object(self.relay.time, 'monotonic', return_value=start + self.relay.FAIL_SECONDS + 0.1):
            self.r.check_delivery()
        self.assertEqual(self.r.reported, self.relay.RelayState.NOT_TAKEN)
        self.assertTrue(self.r.keys.block_enter)
        with patch.object(self.relay.time, 'monotonic', return_value=start + self.relay.TAKE_SECONDS + 0.1):
            self.r.check_delivery()
        self.assertTrue(self.r.alert)
        self.assertFalse(self.r.keys.block_enter)


class ConfirmGuardBaselineTests(unittest.TestCase):
    """Baseline contract for double-press Esc/close and Backspace/reset confirmation guards."""

    setUp, at = CloseConfirmTests.setUp, CloseConfirmTests.at

    def test_close_confirmation_disarms_on_state_transitions(self):
        self.w.audio.size = 32000 * 45
        self.w.audio.segments = 1
        for action in (
            lambda: self.w.start_recording(None),
            lambda: self.w.pause(),
            lambda: self.w.transcribe(),
        ):
            self.w.state = 'pause'
            self.w.close_guard.disarm()
            self.w.request_close()
            self.assertTrue(self.w.close_pending())
            with patch('voice.dictation_words', return_value=None), \
                    patch('voice.load_settings', return_value={}), \
                    patch('voice.engine_options', return_value={}):
                action()
            self.assertFalse(self.w.close_pending())

    def test_confirm_guard_state_machine_and_early_monotonic_clock(self):
        guard = voice.ConfirmGuard(window=2.5)
        self.assertFalse(guard.is_armed(0.5))
        # Even right after boot (monotonic < window), first press must arm instead of confirming.
        self.assertFalse(guard.step(0.5, required=True))
        self.assertTrue(guard.is_armed(0.5))
        self.assertTrue(guard.is_armed(3.0))
        self.assertFalse(guard.is_armed(3.1))
        # Second press within window confirms and returns to IDLE.
        self.assertTrue(guard.step(2.0, required=True))
        self.assertFalse(guard.is_armed(2.0))
        # Disarm clears ARMED back to IDLE.
        self.assertFalse(guard.step(10.0, required=True))
        guard.disarm()
        self.assertFalse(guard.is_armed(10.5))


@needs_screen
class WindowLifecycleBaselineTests(unittest.TestCase):
    """Baseline contract for VoiceWindow session state transitions."""

    def setUp(self):
        KeyStateTests.setUp(self)
        self.w.runtime = Path('/run/test')

    def test_recover_and_fail_and_reset_transitions(self):
        self.w.audio.segments = 1
        self.w.start_recording(None)
        self.assertEqual(self.w.state, 'record')
        self.w.recover(voice.VoiceError('mic lost'))
        self.assertEqual(self.w.state, 'pause')
        self.w.fail(voice.VoiceError('fatal'))
        self.assertEqual(self.w.state, 'error')
        self.w.runtime = Path('/run/test')
        fresh = (os.open(os.devnull, os.O_RDONLY), Mock(size=0, segments=0))
        with patch('voice.open_dictation', return_value=fresh):
            self.w.reset()
        self.assertEqual(self.w.state, 'pause')

    def test_reset_is_ignored_in_terminal_or_handed_states(self):
        for state in ('preview', 'closed', 'handed'):
            self.w.state = state
            with patch('voice.Audio') as audio_cls:
                self.w.reset()
                audio_cls.assert_not_called()
            self.assertEqual(self.w.state, state)


class KeyTestStateBaselineTests(unittest.TestCase):
    """Baseline contract for keytest.ProtocolWatch states and keytest outcomes."""

    def test_state_enums_avoid_python311_strenum_and_format_as_plain_strings(self):
        import bridge
        import keytest
        root = Path(__file__).parent
        for name in ('bridge.py', 'relay.py', 'voice.py', 'keytest.py'):
            source = (root / name).read_text(encoding='utf-8')
            self.assertNotIn('StrEnum', source, name)
        for member in (
            bridge.RelayState.DELIVERING,
            bridge.WaitReason.EDITOR,
            voice.WindowState.RECORD,
            voice.DotMode.LIVE,
            keytest.WatchState.ASKED,
            keytest.ProtocolVerdict.SUPPORTED,
            keytest.KeyTestOutcome.OK,
        ):
            self.assertIsInstance(member, str)
            self.assertEqual(str(member), member.value)
            self.assertEqual(f'{member}', member.value)


def tearDownModule():
    shutil.rmtree(voice.SETTINGS.parent, ignore_errors=True)  # the private settings folder of this test run


@needs_screen
class MockWindowTestCase(unittest.TestCase):
    """A VoiceWindow without GTK widgets: audio, timers and the clock are stand-ins the tests drive."""

    RCTRL = voice.Gdk.KEY_Control_R
    RCTRL_CODE = 105
    LCTRL = voice.Gdk.KEY_Control_L
    LCTRL_CODE = 37

    def setUp(self):
        KeyStateTests.setUp(self)
        self.now = 10.0
        self.next_timer_id = 1
        self.timers = {}
        self.w.args = SimpleNamespace(host='Pi', language='de', relay=False)
        self.w.space_mode = 'pause'
        self.w.state = voice.WindowState.PAUSE
        self.w.window.is_active.return_value = True
        self.w.window.get_visible.return_value = True
        self.w.audio.size_since_start = 0
        self.w.audio.started = 0.0
        self.w.audio.stop.return_value = True
        self.w.audio.frames.return_value = None
        self.w.audio.transcript.return_value = None
        self.w.detail.get_text.return_value = ''
        self.w.dot_mode = voice.DotMode.IDLE
        self.w.handed = False
        self.w.exit_code = 1
        self.w.right_ctrl_enabled = True

        self._patches = [
            patch('voice.time.monotonic', side_effect=lambda: self.now),
            patch('voice.GLib.timeout_add', side_effect=self._add_timer),
            patch('voice.GLib.source_remove', side_effect=self._remove_timer),
            patch('voice.load_settings', return_value={}),
            patch('voice.dictation_words', return_value=()),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def _add_timer(self, delay_ms, callback, *args):
        tid = self.next_timer_id
        self.next_timer_id += 1
        self.timers[tid] = (delay_ms, callback, args)
        return tid

    def _remove_timer(self, tid):
        self.timers.pop(tid, None)
        return True

    def fire_timers(self):
        for tid in list(self.timers):
            item = self.timers.pop(tid, None)
            if item is not None:
                _delay, cb, args = item
                cb(*args)


@needs_screen
class KeptAudioTestCase(MockWindowTestCase):
    """Real Audio with its real nameless file; only the recorder and recognizer processes are stand-ins."""

    SPEECH = array.array('h', (int(8000 * math.sin(n / 6)) for n in range(backend.RATE))).tobytes()  # 1 s, audible

    def setUp(self):
        super().setUp()
        self.w.audio = backend.Audio(backend.runtime_dir())
        self.addCleanup(self.w.audio.close)
        self.recorder, self.engine_codes, self.heard = None, [], []
        for target, stand_in in (('backend.spawn', self._spawn), ('backend.kill', Mock()),
                                 ('backend.model_ready', Mock(return_value=True)),
                                 ('backend.gpu_device', Mock(return_value=None)),
                                 ('voice.dictation_words', Mock(return_value=None)),
                                 # The pressure probe waits for 50 ms that never pass on this clock.
                                 ('backend.processors_busy', Mock(return_value=False)),
                                 ('backend.time.monotonic', Mock(side_effect=lambda: self.now))):
            patcher = patch(target, stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _spawn(self, args, stdin=None, stdout=None, stderr=None):
        proc = Mock()
        if 'voice-capture' in args:
            os.write(stdout.fileno(), self.SPEECH)
            proc.poll.return_value = None
            proc.wait.return_value = 0
            self.recorder = proc
        else:
            proc.poll.return_value = self.engine_codes.pop(0) if self.engine_codes else 0
            stdin = stdin if isinstance(stdin, int) else stdin.fileno()
            self.heard.append(len(os.read(stdin, 50 * len(self.SPEECH))) - 44)
            stdout.write(b'Hello there.\n')
            proc.stderr.fileno.return_value = os.open('/dev/null', os.O_RDONLY)
            self.addCleanup(os.close, proc.stderr.fileno.return_value)
        return proc

    def key(self, keyval):
        self.w.press(None, keyval, keyval, 0)
        self.w.release(None, keyval, keyval, 0)

    def assert_kept_and_transcribed(self, seconds=1):
        self.assertEqual(self.w.state, 'pause')
        self.assertEqual(self.w.total_seconds(), seconds)
        self.now += 60
        self.assertTrue(self.w.tick())  # no time limit drops it
        self.key(voice.Gdk.KEY_Return)
        self.w.tick()
        self.assertEqual(self.heard[-1], len(self.SPEECH) * seconds)
        self.assertEqual(self.w.payload, 'Hello there.')

@needs_screen
class KeptRecordingTests(KeptAudioTestCase):
    """Recorded audio is never discarded: after a fault the window offers to transcribe what is there."""

    def test_losing_the_microphone_in_the_first_take_keeps_it(self):
        self.key(voice.Gdk.KEY_space)
        self.recorder.poll.return_value = 1  # unplugged, PipeWire restarted
        self.w.tick()
        self.assert_kept_and_transcribed()

    def test_finishing_just_after_the_microphone_was_lost_keeps_the_take(self):
        self.key(voice.Gdk.KEY_space)
        self.now += voice.ACTIVATION_GRACE
        self.recorder.poll.return_value = 1
        self.key(voice.Gdk.KEY_Return)
        self.assert_kept_and_transcribed()

    def test_a_recorder_stall_keeps_the_recording_with_its_gap(self):
        self.key(voice.Gdk.KEY_space)
        self.w.tick()
        self.now += 2.2  # 1.2 s of samples are missing at the end
        self.w.audio.grew_at = self.now
        self.key(voice.Gdk.KEY_Return)
        self.assert_kept_and_transcribed()

    def test_two_recognizer_failures_keep_the_recording_for_another_try(self):
        self.key(voice.Gdk.KEY_space)
        self.now += 1
        self.engine_codes = [-9, -9]  # the graphics try and the processor try
        self.key(voice.Gdk.KEY_Return)
        self.w.tick()
        self.w.tick()
        self.assertIsNone(self.w.payload)
        self.assert_kept_and_transcribed()

    def test_a_recorder_that_will_not_end_keeps_the_recording(self):
        """A failure never costs recorded audio, also when the recorder survives its kill."""
        self.key(voice.Gdk.KEY_space)
        self.now += 1
        self.recorder.wait.side_effect = subprocess.TimeoutExpired('pw-record', 1)
        with patch('backend.kill', Mock(side_effect=backend.VoiceError(backend.t('error.stuck')))):
            self.key(voice.Gdk.KEY_Return)
        self.assert_kept_and_transcribed()

    def test_a_recognizer_that_will_not_end_keeps_the_recording(self):
        self.key(voice.Gdk.KEY_space)
        self.now += 1
        self.engine_codes = [None]  # hangs, as with a stuck graphics driver
        self.key(voice.Gdk.KEY_Return)
        self.now += backend.TRANSCRIBE_SECONDS
        with patch('backend.kill', Mock(side_effect=backend.VoiceError(backend.t('error.stuck')))):
            self.w.tick()
        self.assert_kept_and_transcribed()


    def hold_in_the_terminal_of_an_agent(self):
        """A dictation in a relay window that records because Right Ctrl is held in the agent's terminal."""
        self.w.args = SimpleNamespace(host='OpenCode', language='de', relay=True)
        self.w.relay_input, self.w.again_button = voice.RelayInput(), Mock()
        self.w.lock, self.w.show_preview = None, Mock()  # without its agent the window shows the text itself
        self.w.in_fd, write = os.pipe()
        self.addCleanup(os.close, self.w.in_fd)
        os.set_blocking(self.w.in_fd, False)
        self.addCleanup(os.close, write)
        del self.w.parent_alive  # the real one reads the pipe
        self.w.start_recording(voice.TERMINAL_HOLD, voice.Gdk.KEY_Control_R)
        self.now += 1
        return write

    def test_a_recorder_that_ends_together_with_the_agent_keeps_the_recording(self):
        """A failure never costs recorded audio. Both messages the relay has for the end of a terminal hold."""
        for message in ('rctrl_pause', 'agent_gone'):
            with self.subTest(message=message):
                self.doCleanups()
                self.setUp()
                write = self.hold_in_the_terminal_of_an_agent()
                self.recorder.poll.return_value = 1
                os.write(write, json.dumps({'state': message}).encode() + b'\n')
                self.assertTrue(self.w.tick())  # False ends the window's timer: nothing would act on it any more
                if message == 'agent_gone':
                    self.w.detail.set_text.assert_called_with(voice.t('detail.agent_gone', agent='OpenCode'))
                self.assert_kept_and_transcribed()

    def test_a_fault_of_any_kind_keeps_the_recording(self):
        """Asked for: every exception type but silence keeps the audio, not only the expected ones."""
        self.key(voice.Gdk.KEY_space)
        self.now += 1
        with patch.object(self.w.audio, 'check_capture', side_effect=RuntimeError('display went away')):
            self.assertTrue(self.w.tick())
        self.assert_kept_and_transcribed()

    def test_an_agent_that_ends_with_a_stuck_recorder_and_no_room_for_the_copy_keeps_the_recording(self):
        """A failure never costs recorded audio: the recorder survives its kill, and the file it may
        still write into cannot be left for a new one."""
        write = self.hold_in_the_terminal_of_an_agent()
        self.recorder.wait.side_effect = subprocess.TimeoutExpired('pw-record', 1)
        no_room = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        with patch('backend.kill', Mock(side_effect=backend.VoiceError(backend.t('error.stuck')))), \
                patch('backend.anonymous_file', Mock(side_effect=no_room)):
            os.write(write, b'{"state": "agent_gone"}\n')
            self.assertTrue(self.w.tick())
        self.w.detail.set_text.assert_called_with(voice.t('detail.agent_gone', agent='OpenCode'))
        self.assert_kept_and_transcribed()

    def test_an_agent_that_ends_before_the_first_sample_closes_the_window(self):
        """A window with nothing to keep closes, also when the recorder is still starting: left open and empty, it keeps
        the next dictation from opening."""
        self.SPEECH = b''
        write = self.hold_in_the_terminal_of_an_agent()
        os.write(write, b'{"state": "agent_gone"}\n')
        self.assertFalse(self.w.tick())
        self.assertEqual(self.w.state, 'closed')

    def test_an_agent_that_ends_with_a_recorder_that_heard_nothing_leaves_the_reason_shown(self):
        """Without any audio the error view follows, and it must not offer to copy what does not exist."""
        self.SPEECH = b''
        write = self.hold_in_the_terminal_of_an_agent()
        self.recorder.poll.return_value = 1
        os.write(write, b'{"state": "agent_gone"}\n')
        self.assertTrue(self.w.tick())
        self.assertEqual(self.w.state, 'error')
        self.assertEqual(self.w.present_state.call_args.args[1], voice.t('error.recorder_ended'))
        self.assertNotIn(call(voice.t('detail.agent_gone', agent='OpenCode')), self.w.detail.set_text.call_args_list)


@needs_screen
class FinishedTextTests(KeptAudioTestCase):
    """A held key or a full memory folder never costs the dictation."""

    def full_folder(self, full):
        real = os.fstatvfs
        return patch('backend.os.fstatvfs', lambda fd: SimpleNamespace(f_blocks=100, f_bavail=0, f_frsize=4096)
                     if full() else real(fd))

    def test_a_key_held_long_after_recognition_keeps_the_text_waiting(self):
        self.key(voice.Gdk.KEY_space)
        self.now += 1
        self.key(voice.Gdk.KEY_Return)
        self.w.press(None, voice.Gdk.KEY_a, 38, 0)
        for _ in range(3):
            self.now += 13
            self.assertTrue(self.w.tick())
        self.assertEqual((self.w.state, self.w.payload), ('transcribe', 'Hello there.'))
        self.w.release(None, voice.Gdk.KEY_a, 38, 0)
        self.assertFalse(self.w.tick())
        self.assertEqual((self.w.state, self.w.exit_code), ('closed', 0))

    def test_a_full_memory_folder_while_recording_is_named_and_keeps_the_recording(self):
        full = [False]
        with self.full_folder(lambda: full[0]):
            self.key(voice.Gdk.KEY_space)
            full[0] = True
            self.w.tick()
            self.assertEqual(self.w.present_state.call_args.args[1], 'Speicher voll. Platz schaffen, dann erneut.')
            full[0] = False
            self.assert_kept_and_transcribed()

    def test_a_full_memory_folder_during_recognition_is_not_called_silence(self):
        full = [False]
        self.key(voice.Gdk.KEY_space)
        self.now += 1
        with self.full_folder(lambda: full[0]):
            quiet = self._spawn
            def no_room(args, stdin=None, stdout=None, stderr=None):
                proc = quiet(args, stdin=stdin, stdout=stdout, stderr=stderr)
                stdout.truncate(0)  # the engine could not write its result
                full[0] = True
                return proc
            with patch('backend.spawn', no_room):
                self.key(voice.Gdk.KEY_Return)
                self.w.tick()
            self.assertEqual(self.w.present_state.call_args.args[1], 'Speicher voll. Platz schaffen, dann erneut.')
            full[0] = False
            self.assert_kept_and_transcribed()


class LongRecordingTests(unittest.TestCase):
    """The fault: in one pass the default model leaves whole sentences out of long recordings and needs gigabytes.
    Long recordings are cut at pauses. A real Audio; the recognizer process is a stand-in that reports what it
    was given."""

    VOICE = array.array('h', (int(8000 * math.sin(n / 6)) for n in range(backend.RATE))).tobytes()  # 1 s, audible
    PAUSE = bytes(backend.RATE)  # 0.5 s of silence
    WHISPER = 'ggml-small.bin'
    # dBFS of 3 s of computer-voice speech, 100 ms each, read with its loudest at -52 over room noise at -78
    QUIET_SPEECH = (-78, -58, -64, -70, -60, -57, -75, -71, -59, -54, -57, -64, -66, -60, -78,
                    -78, -78, -74, -59, -55, -65, -71, -57, -54, -58, -62, -72, -57, -57, -63)

    def at_levels(self, levels):
        """Sound with these levels, 100 ms each."""
        window = backend.RATE // 10
        return b''.join(array.array('h', [a, -a] * (window // 2)).tobytes()
                        for a in (round(32768 * 10 ** (level / 20)) for level in levels))

    def setUp(self):
        self.audio = backend.Audio(backend.runtime_dir())
        self.addCleanup(self.audio.close)
        self.given, self.hinted = [], []
        for target, stand_in in (('backend.spawn', self._spawn), ('backend.kill', Mock()),
                                 ('backend.model_ready', Mock(return_value=True)),
                                 ('backend.gpu_device', Mock(return_value=None))):
            patcher = patch(target, stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _spawn(self, args, stdin=None, stdout=None, stderr=None):
        with os.fdopen(os.dup(stdin), 'rb') as given:
            self.given.append(given.read())
        self.hinted.append(any(b'--prompt' in arg.data for arg in args if isinstance(arg, backend.NamelessFile)))
        stdout.write(f' Sentence {len(self.given)}.\n'.encode())
        proc = Mock()
        proc.poll.return_value = 0
        proc.stderr.fileno.return_value = os.open('/dev/null', os.O_RDONLY)
        self.addCleanup(os.close, proc.stderr.fileno.return_value)
        return proc

    def transcribe(self, samples, model=None, words=None):
        self.audio.wav.write(samples)
        self.audio.segments = 1
        self.audio.transcribe('en', model and dict(backend.DEFAULT_ENGINE, model=model), words)
        for _ in range(100):
            text = self.audio.transcript()
            if text is not None:
                return text
        self.fail('no text')

    def test_a_long_recording_is_recognized_in_pieces_cut_at_its_pauses(self):
        samples = (self.VOICE * 7 + self.PAUSE) * 16  # 2 minutes, a pause every 7.5 s
        text = self.transcribe(samples)
        pieces = [data[44:] for data in self.given]
        self.assertEqual(b''.join(pieces), samples)  # nothing lost, nothing twice
        self.assertEqual(text, ' '.join(f'Sentence {n}.' for n in range(1, len(pieces) + 1)))
        end = 0
        for data, piece in zip(self.given, pieces):
            self.assertEqual(data[:4], b'RIFF')
            self.assertEqual(int.from_bytes(data[40:44], 'little'), len(piece))
            self.assertLessEqual(len(piece), 32 * backend.RATE * 2)
            end += len(piece)
            if end < len(samples):
                self.assertEqual(samples[end - 3200:end + 3200], bytes(6400))  # the cut lies inside a pause

    def test_noise_check_accepts_an_incomplete_last_sample(self):
        """an odd byte count must not divide by zero."""
        self.audio.wav.write(b'\x00')
        self.assertTrue(backend.only_noise(self.audio.wav.fileno(), 0, 1))

    def test_a_short_dictation_is_still_one_piece(self):
        samples = self.VOICE * 31
        self.assertEqual(self.transcribe(samples), 'Sentence 1.')
        self.assertEqual([data[44:] for data in self.given], [samples])

    def test_whisper_is_not_given_a_stretch_of_silence_or_steady_noise(self):
        """Whisper invents words for such a stretch ("Thank you.")."""
        window = backend.RATE // 10
        hiss = self.at_levels([-65] * 700)
        swell = array.array('h', (x + int((n // backend.RATE % 2) * 58 * math.sin(2 * math.pi * 5 * n / backend.RATE))
                                  for n, x in enumerate(array.array('h', hiss))))  # a slow rumble comes and goes
        for name, stretch in (('digital silence', bytes(700 * window * 2)), ('hiss', hiss),
                              ('hiss with rumble', swell.tobytes())):
            with self.subTest(name):
                self.given.clear()
                self.audio.close()
                self.audio = backend.Audio(backend.runtime_dir())
                samples = self.VOICE * 25 + stretch + self.VOICE * 25
                self.transcribe(samples, self.WHISPER)
                heard = b''.join(data[44:] for data in self.given)
                self.assertLess(len(heard), len(samples) - 30 * backend.RATE * 2)
                self.assertTrue(heard.startswith(self.VOICE * 25))  # every spoken second still arrives, in order
                self.assertTrue(heard.endswith(self.VOICE * 25))

    def test_whisper_is_given_quiet_speech_beside_a_louder_moment(self):
        """A dictation must arrive whole: quiet speech is not silence because another moment was louder."""
        samples = self.VOICE + self.at_levels(self.QUIET_SPEECH * 30)
        self.transcribe(samples, self.WHISPER)
        self.assertEqual(b''.join(data[44:] for data in self.given), samples)

    def test_whisper_gets_no_dictionary_hint_with_a_quiet_piece(self):
        """docs/setup.md: audio with almost no sound gets no hint, so Whisper cannot write the word list out."""
        quiet = self.at_levels(self.QUIET_SPEECH * 14)  # 42 s
        self.transcribe(self.VOICE * 40 + quiet, self.WHISPER, dictionary.Dictionary('Codex\n'))
        self.assertIn(self.given[-1][44:], quiet)  # the last piece holds the quiet speech alone
        self.assertEqual((self.hinted[0], self.hinted[-1]), (True, False))

    def test_whisper_is_not_given_the_silence_after_quiet_speech(self):
        """No word that was not spoken, also when no moment of the recording is loud."""
        speech = self.at_levels(self.QUIET_SPEECH * 10)  # 30 s
        samples = speech + self.at_levels([-65] * 900)
        self.transcribe(samples, self.WHISPER)
        self.assertTrue(self.audio.quiet_skipped)
        heard = b''.join(data[44:] for data in self.given)
        self.assertTrue(heard.startswith(speech))
        self.assertLess(len(heard), len(samples) - 30 * backend.RATE * 2)

    def test_the_default_model_is_given_every_piece(self):
        """Parakeet writes nothing for noise, so a stretch of quiet noise does not make it skip any of this."""
        samples = self.VOICE * 25 + self.at_levels([-65] * 700) + self.VOICE * 25
        self.transcribe(samples)
        self.assertEqual(b''.join(data[44:] for data in self.given), samples)

    def test_parakeet_skips_only_pure_digital_silence(self):
        """silent pieces must not start Parakeet, while quiet noise still reaches it."""
        silence = bytes(70 * backend.RATE * 2)
        samples = self.VOICE * 25 + silence + self.VOICE * 25
        self.transcribe(samples)
        heard = b''.join(data[44:] for data in self.given)
        self.assertTrue(heard.startswith(self.VOICE * 25))
        self.assertTrue(heard.endswith(self.VOICE * 25))
        self.assertLess(len(heard), len(samples) - 30 * backend.RATE * 2)
        self.assertFalse(self.audio.quiet_skipped)

    def test_whisper_keeps_quiet_audio_but_skips_silence_when_all_non_silent_pieces_are_noise(self):
        """Pure digital silence stays skipped even when all other pieces would be filtered as noise."""
        quiet = self.at_levels([-65] * 200)
        self.transcribe(quiet + bytes(100 * backend.RATE * 2), self.WHISPER)
        self.assertEqual(len(self.given), 1)
        self.assertTrue(self.given[0][44:].startswith(quiet))
        self.assertFalse(self.audio.quiet_skipped)

    def test_speech_before_a_microphone_left_open_is_handed_over_as_a_piece(self):
        samples = self.VOICE * 20 + bytes(100 * backend.RATE * 2)
        self.assertEqual(self.transcribe(samples, self.WHISPER), 'Sentence 1.')
        [heard] = [data[44:] for data in self.given]
        self.assertLessEqual(len(heard), 32 * backend.RATE * 2)
        self.assertTrue(heard.startswith(self.VOICE * 20))

    def assert_no_room_keeps_the_recording_whole(self, stand_in):
        samples = self.VOICE * 70
        self.audio.wav.write(samples)
        self.audio.segments = 1
        with patch('backend.anonymous_file', stand_in), self.assertRaises((backend.VoiceError, OSError)) as raised:
            self.audio.transcribe('en')
        self.assertEqual(self.given, [])  # no cut-off piece reaches the recognizer
        self.assertEqual(self.audio.wav.tell(), 44 + len(samples))  # the next take goes behind the recording
        return raised.exception

    def test_a_piece_that_does_not_fit_the_memory_folder_is_not_handed_over_in_part(self):
        real = backend.anonymous_file
        made = []

        def nearly_full(path):
            file = real(path)
            made.append(file)
            if len(made) == 1:  # the transcript's file; the next one holds the piece
                return file
            return SimpleNamespace(write=lambda data: file.write(data[:4096]), fileno=file.fileno, close=file.close)

        raised = self.assert_no_room_keeps_the_recording_whole(nearly_full)
        self.assertEqual(str(raised), backend.t('error.no_space'))

    def test_a_memory_folder_without_room_for_a_new_file_leaves_the_recording_whole(self):
        def full(path):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

        self.assertEqual(self.assert_no_room_keeps_the_recording_whole(full).errno, errno.ENOSPC)


class QuietTailTests(unittest.TestCase):
    """The quiet-tail fix preserves speech before long steady Parakeet noise."""

    at_levels = LongRecordingTests.at_levels

    def setUp(self):
        levels = LongRecordingTests.QUIET_SPEECH
        self.speech = self.at_levels(levels)
        self.hiss = self.at_levels([-65] * 80)
        self.audio = backend.Audio(backend.runtime_dir())
        self.addCleanup(self.audio.close)
        self.audio.wav.write(self.speech + self.hiss)
        self.start, self.end = 0, len(self.speech + self.hiss)
        self.expected = len(self.speech) + 9 * backend.WINDOW_BYTES

    def test_long_steady_tail_keeps_one_second_after_quiet_speech(self):
        self.assertEqual(backend.trim_trailing_noise(self.audio.wav.fileno(), self.start, self.end), self.expected)

    def test_all_noise_and_short_tail_are_unchanged(self):
        fd = self.audio.wav.fileno()
        self.assertEqual(backend.trim_trailing_noise(fd, len(self.speech), self.end), self.end)
        short_end = len(self.speech) + 40 * backend.WINDOW_BYTES
        self.assertEqual(backend.trim_trailing_noise(fd, 0, short_end), short_end)

    def test_unsteady_or_loud_tail_is_unchanged(self):
        for level in (-45, -55):
            with self.subTest(level=level), tempfile.TemporaryFile() as f:
                tail = self.at_levels([-65] * 39 + [level])
                f.write(backend.wave_header(len(self.speech + tail)) + self.speech + tail)
                end = len(self.speech + tail)
                self.assertEqual(backend.trim_trailing_noise(f.fileno(), 0, end), end)

    def test_steady_loud_tail_is_not_trimmed(self):
        loud = self.at_levels([-45] * 80)
        with tempfile.TemporaryFile() as f:
            data = self.speech + loud
            f.write(backend.wave_header(len(data)) + data)
            self.assertEqual(backend.trim_trailing_noise(f.fileno(), 0, len(data)), len(data))

    def trimmed_windows(self, levels):
        """How many 100 ms windows of sound with these levels are left after the trim."""
        data = self.at_levels(levels)
        with tempfile.TemporaryFile() as f:
            f.write(backend.wave_header(len(data)) + data)
            f.flush()
            return backend.trim_trailing_noise(f.fileno(), 0, len(data)) / backend.WINDOW_BYTES

    def test_a_dip_below_the_noise_floor_ends_the_tail(self):
        """The approved trim keeps one second after the last window that is not steady noise, quieter ones included."""
        self.assertEqual(self.trimmed_windows([-54] * 5 + [-65] * 20 + [-75] + [-65] * 60), 5 + 20 + 1 + 10)

    def test_trim_needs_four_seconds_to_remove(self):
        """The approved trim removes 4 s or more, never less."""
        speech = [-54] * 5
        self.assertEqual(self.trimmed_windows(speech + [-65] * 50), 15)
        self.assertEqual(self.trimmed_windows(speech + [-65] * 49), 54)

    def test_speech_hardly_above_the_noise_under_it_is_not_cut(self):
        """Quiet words must survive: 5 dB above the hiss is left whole, 7 dB above it is trimmed."""
        self.assertEqual(self.trimmed_windows([-65] * 5 + [-60] * 10 + [-65] * 80), 95)
        self.assertEqual(self.trimmed_windows([-65] * 5 + [-58] * 10 + [-65] * 80), 25)

    def test_noise_that_starts_after_the_speech_is_trimmed_at_the_level_of_the_speech(self):
        """Quiet speech followed by hiss as loud as itself still loses the hiss; one dropout does not show that."""
        self.assertEqual(self.trimmed_windows([-90, -90, -60, -60, -60, -60, -60, -60, -60, -90] + [-60] * 80), 20)
        self.assertEqual(self.trimmed_windows([-60] * 15 + [-90] + [-60] * 80), 96)

    def test_only_parakeet_open_piece_receives_the_trimmed_audio(self):
        self.audio.pieces, self.audio.piece = [(0, self.end)], 0
        for model, expected in (('ggml-parakeet-tdt-0.6b-v3-q4_k.bin', self.expected),
                                ('ggml-small.bin', self.end)):
            with self.subTest(model=model):
                self.audio.attempt = ('en', {'model': model})
                with os.fdopen(self.audio.open_piece(), 'rb') as piece:
                    data = piece.read()
                self.assertEqual(len(data), 44 + expected)
                self.assertEqual(data[44:44 + len(self.speech)], self.speech)
                self.assertEqual(self.audio.pieces, [(0, self.end)])

    def test_warm_dispatch_receives_trimmed_audio(self):
        options = {'model': 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin', 'threads': 4, 'gpu': True}
        self.audio.early = self.audio.attempt = ('en', options)
        self.audio.pieces, self.audio.piece = [(0, self.end)], 0
        with tempfile.TemporaryFile() as destination, tempfile.TemporaryFile() as output:
            proc = Mock()
            proc.stdin = os.fdopen(os.dup(destination.fileno()), 'wb', buffering=0)
            self.audio.warm_proc, self.audio.warm_out = proc, output
            with patch.object(self.audio, 'warm_ready', return_value=True):
                self.assertTrue(self.audio.use_warm())
            destination.seek(0)
            data = destination.read()
            self.assertEqual(len(data), 44 + self.expected)
            self.assertEqual(data[44:44 + len(self.speech)], self.speech)
            self.assertEqual(self.audio.pieces, [(0, self.end)])
            self.audio.proc = self.audio.out = None

    def test_early_dispatch_keeps_original_piece_key(self):
        for model, gpu, expected in (('ggml-parakeet-tdt-0.6b-v3-q4_k.bin', False, self.expected),
                                     ('ggml-small.bin', True, self.end)):
            with self.subTest(model=model):
                options = {'model': model, 'threads': 4, 'gpu': gpu}
                self.audio.drop_early()
                self.audio.start_early('en', options)
                self.audio.early_piece = (0, self.end)
                received = []
                proc = Mock()
                proc.poll.return_value = 0

                def spawn(_command, stdin, stdout):
                    received.append(os.read(stdin, self.end + 44))
                    stdout.write(b'Quiet speech.\n')
                    return proc

                with patch('backend.still_ending', return_value=False), patch('backend.spawn', side_effect=spawn), \
                     patch('backend.transcriber_command', return_value=[]), patch('backend.kill'), \
                     patch('backend.MEMINFO', Path('/no/such/file')), \
                     patch('backend.gpu_device', return_value=('/dev/dri/renderD128', '/sys/devices')):
                    self.audio.run_early()
                    self.audio.collect_early()
                self.assertEqual(len(received[0]), 44 + expected)
                self.assertEqual(received[0][44:44 + len(self.speech)], self.speech)
                self.assertEqual(self.audio.early_texts, {(0, self.end): b'Quiet speech.\n'})
                self.assertEqual(self.audio.early_at, self.end)


class EarlyPiecesTests(unittest.TestCase):
    """The ask: finished pieces of a long recording are recognized while the recorder runs, one engine at a time, so
    only the last piece is left at the stop. After any failure, mismatch or doubt the whole recording is recognized
    then. A real Audio; the recognizer process is a stand-in that names the piece it was given."""

    VOICE, PAUSE, WHISPER = LongRecordingTests.VOICE, LongRecordingTests.PAUSE, LongRecordingTests.WHISPER
    TALK = (VOICE * 7 + PAUSE) * 16  # 2 minutes, a pause every 7.5 s: 5 pieces
    OPTIONS = {'model': 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin', 'threads': 4, 'gpu': False}

    at_levels = LongRecordingTests.at_levels

    def setUp(self):
        self.codes, self.outputs, self.given, self.used_gpu, self.running, self.killed = [], [], [], [], [], []
        for target, stand_in in (('backend.spawn', self._spawn), ('backend.kill', self._kill),
                                 ('backend.model_ready', Mock(return_value=True)),
                                 ('backend.MEMINFO', Path('/no/such/file')),  # as if memory were never short
                                 ('backend.gpu_device', Mock(return_value=('/dev/dri/renderD128', '/sys/devices'))),
                                 ('backend.Audio.start_warm', Mock())):  # WarmEngineTests
            patcher = patch(target, stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.audio = self.new_audio()

    def new_audio(self):
        audio = backend.Audio(backend.runtime_dir())
        self.addCleanup(audio.close)
        audio.segments = 1
        return audio

    def _spawn(self, args, stdin=None, stdout=None, stderr=None):
        self.assertEqual(self.running, [])  # never two recognizers at once
        fd = stdin if isinstance(stdin, int) else stdin.fileno()
        self.assertEqual(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE, os.O_RDONLY)
        with os.fdopen(os.dup(fd), 'rb') as given:
            self.given.append(given.read()[44:])
        self.used_gpu.append('-ng' not in args)
        heard = f' {len(self.given[-1])} bytes from {self.given[-1][:9].hex()}.\n'.encode()
        stdout.write(self.outputs.pop(0) if self.outputs else heard)
        proc = Mock()
        proc.poll.return_value = self.codes.pop(0) if self.codes else 0
        proc.stderr.fileno.return_value = os.open('/dev/null', os.O_RDONLY)
        self.addCleanup(os.close, proc.stderr.fileno.return_value)
        self.running.append(proc)
        return proc

    def _kill(self, proc):
        if proc.poll() is None:
            self.killed.append(proc)
        self.running.remove(proc)

    def record(self, samples, audio=None):
        """The recorder appends 1 s at a time, with a few window ticks in each."""
        audio = audio or self.audio
        for at in range(0, len(samples), len(self.VOICE)):
            audio.wav.write(samples[at:at + len(self.VOICE)])
            for _ in range(4):
                audio.step_early()

    def finish(self, audio=None, language='en', options=None, words=None):
        """The text, and the pieces recognized after the stop."""
        audio, before = audio or self.audio, len(self.given)
        audio.transcribe(language, options or self.OPTIONS, words)
        for _ in range(100):
            if (text := audio.transcript()) is not None:
                return text, self.given[before:]
        self.fail('no text')

    def after_the_stop(self, samples, **values):
        audio = self.new_audio()
        audio.wav.write(samples)
        return self.finish(audio, **values)

    def test_only_the_last_piece_is_left_at_the_stop_and_the_text_is_the_same(self):
        text, pieces = self.after_the_stop(self.TALK)
        self.assertEqual(len(pieces), 5)
        self.given.clear()
        self.audio.start_early('en', self.OPTIONS)
        self.record(self.TALK[:len(self.VOICE) * 50])
        self.audio.start_early('en', self.OPTIONS)  # paused in the middle of a piece, then a second take
        self.record(self.TALK[len(self.VOICE) * 50:])
        self.assertEqual(self.given, pieces[:4])
        self.assertEqual(self.finish(), (text, pieces[4:]))

    def test_noise_is_treated_as_after_the_stop(self):
        samples = self.VOICE * 25 + self.at_levels([-65] * 700) + self.VOICE * 25
        text, pieces = self.after_the_stop(samples)
        self.given.clear()
        self.audio.start_early('en', self.OPTIONS)
        self.record(samples)
        early = len(self.given)
        self.assertGreaterEqual(early, 2)
        self.assertEqual(self.given, pieces[:early])
        self.assertEqual(self.finish(), (text, pieces[early:]))

    def test_early_texts_do_not_count_once_a_setting_changed(self):
        words = dictionary.Dictionary('Codex\n')
        for changed in ({'language': 'de'}, {'options': {**self.OPTIONS, 'model': 'ggml-base.bin'}},
                        {'options': {**self.OPTIONS, 'threads': 2}},
                        {'options': {**self.OPTIONS, 'gpu': not self.OPTIONS['gpu']}}, {'words': words}):
            with self.subTest(changed):
                self.given.clear()
                audio = self.new_audio()
                audio.start_early('en', self.OPTIONS)
                self.record(self.TALK, audio)
                self.assertEqual(len(self.given), 4)
                _text, pieces = self.finish(audio, **changed)
                self.assertEqual(b''.join(pieces), self.TALK)

    def test_a_new_take_with_another_setting_starts_over(self):
        self.audio.start_early('en', self.OPTIONS)
        self.record(self.TALK)
        self.given.clear()
        self.audio.start_early('de', self.OPTIONS)
        self.record(self.TALK[:len(self.VOICE) * 10])
        self.assertTrue(self.TALK.startswith(self.given[0]))
        self.assertEqual(len(self.finish(language='de')[1]), 1)

    # parakeet-cli prints words as it decodes, a newline after them only on success, and exits 0 either way
    UNFINISHED = (b'', b' Half a sen')

    def test_an_unfinished_early_piece_is_recognized_again(self):
        """A successful process without a finished line has not recognized its section."""
        for heard in self.UNFINISHED:
            with self.subTest(heard):
                self.given.clear()
                self.outputs = [heard]
                audio = self.new_audio()
                audio.start_early('en', self.OPTIONS)
                self.record(self.TALK, audio)
                self.assertFalse(audio.early_on)
                text, pieces = self.finish(audio)
                self.assertNotIn('Half', text)
                self.assertEqual(b''.join(pieces), self.TALK)

    def test_an_unfinished_final_piece_keeps_the_recording(self):
        """No finished line must not silently omit or shorten a section after the stop either."""
        for heard in self.UNFINISHED:
            with self.subTest(heard):
                self.outputs = [heard]
                audio = self.new_audio()
                audio.wav.write(self.TALK)
                audio.transcribe('en', self.OPTIONS)
                with self.assertRaises(backend.VoiceError):
                    for _ in range(10):
                        if audio.transcript() is not None:
                            break
                self.assertFalse(audio.wav.closed)
                self.assertEqual(audio.size, len(self.TALK))
                audio.close()

    def test_an_unfinished_gpu_run_is_repeated_on_the_processor(self):
        """A failed graphics run that reports success gets the same processor retry as one that reports failure."""
        for heard in self.UNFINISHED:
            with self.subTest(heard):
                self.given.clear()
                self.used_gpu.clear()
                self.outputs = [heard]
                audio = self.new_audio()
                audio.wav.write(self.TALK)
                text, pieces = self.finish(audio, options={**self.OPTIONS, 'gpu': True})
                self.assertEqual(self.used_gpu[:2], [True, False])
                self.assertNotIn('Half', text)
                self.assertEqual(b''.join(pieces[1:]), self.TALK)

    def test_a_failed_early_piece_drops_all_early_texts(self):
        text, pieces = self.after_the_stop(self.TALK)
        self.given.clear()
        self.audio.start_early('en', self.OPTIONS)
        self.codes = [0, -11]
        self.record(self.TALK)
        self.assertEqual(self.given, pieces[:2])
        self.assertEqual(self.finish(), (text, pieces))

    def test_after_a_failed_piece_the_next_take_starts_over(self):
        text, pieces = self.after_the_stop(self.TALK)
        self.given.clear()
        self.audio.start_early('en', self.OPTIONS)
        self.codes = [0, -11]
        self.record(self.TALK[:len(self.VOICE) * 70])
        self.audio.start_early('en', self.OPTIONS)
        self.record(self.TALK[len(self.VOICE) * 70:])
        self.assertEqual(self.given, pieces[:2] + pieces[:4])
        self.assertEqual(self.finish(), (text, pieces[4:]))

    def test_after_a_gpu_failure_the_cpu_does_what_it_does_without_early_texts(self):
        gpu_options = {**self.OPTIONS, 'gpu': True}
        text, pieces = self.after_the_stop(self.TALK)
        for when, codes, early, redone in (('early', [1, 1], 1, pieces), ('last piece', [0, 0, 0, 0, 1], 4, pieces[4:])):
            with self.subTest(when):
                self.given.clear()
                self.used_gpu.clear()
                self.codes = list(codes)
                audio = self.new_audio()
                audio.start_early('en', gpu_options)
                self.record(self.TALK, audio)
                self.assertEqual(len(self.given), early)
                got_text, after = self.finish(audio, options=gpu_options)
                self.assertEqual((got_text, after[1:]), (text, redone))
                self.assertEqual(self.used_gpu, [True] * (early + 1) + [False] * len(redone))

    def test_a_muted_end_keeps_the_early_texts(self):
        speech = self.TALK[:len(self.after_the_stop(self.TALK)[1][0]) * 2]
        for name, muted in (('short', 10), ('longer than a piece', 45)):
            with self.subTest(name):
                samples = speech + bytes(muted * len(self.VOICE))
                text, pieces = self.after_the_stop(samples)
                audio = self.new_audio()
                audio.start_early('en', self.OPTIONS)
                self.record(samples, audio)
                self.assertEqual(self.finish(audio), (text, []))

    def test_a_hanging_recognizer_is_ended_and_drops_all_early_texts(self):
        text, pieces = self.after_the_stop(self.TALK)
        self.given.clear()
        self.audio.start_early('en', self.OPTIONS)
        self.codes = [0, None]
        self.record(self.TALK[:len(self.VOICE) * 70])
        with patch('backend.TRANSCRIBE_SECONDS', 0):
            self.audio.step_early()
        self.assertEqual(len(self.killed), 1)
        self.record(self.TALK[len(self.VOICE) * 70:])
        self.assertEqual(self.given, pieces[:2])
        self.assertEqual(self.finish(), (text, pieces))

    def test_doubt_or_error_drops_all_early_texts(self):
        text, pieces = self.after_the_stop(self.TALK)
        with self.subTest('missing model mid-recording'):
            self.given.clear()
            audio = self.new_audio()
            audio.start_early('en', self.OPTIONS)
            self.record(self.TALK[:len(self.VOICE) * 35], audio)
            with patch('backend.model_ready', return_value=False):
                self.record(self.TALK[len(self.VOICE) * 35:], audio)
            self.assertEqual(self.finish(audio), (text, pieces))
        with self.subTest('border mismatch'):
            self.given.clear()
            audio = self.new_audio()
            audio.start_early('en', self.OPTIONS)
            self.record(self.TALK, audio)
            audio.early_texts = {(0, 100): b'stale'}
            self.assertEqual(self.finish(audio), (text, pieces))
        with self.subTest('invalid early utf8'):
            self.given.clear()
            self.outputs = [b'ok\n', b'\xff\xfe\n']
            audio = self.new_audio()
            audio.start_early('en', self.OPTIONS)
            self.record(self.TALK, audio)
            self.assertEqual(self.finish(audio), (text, pieces))


class EarlyWhisperPiecesTests(EarlyPiecesTests):
    """The ask: with a Whisper model on the graphics card finished pieces are recognized while recording too, and the
    text stays that of a recognition after the stop: Whisper gets no noise and a dictionary hint only for clear speech.
    It runs only on the card, as it can be slower than speech on the processor, and not while memory is short. After
    a failed or hanging piece no other starts before the stop."""

    OPTIONS = {'model': LongRecordingTests.WHISPER, 'threads': 4, 'gpu': True}

    test_a_failed_early_piece_drops_all_early_texts = None
    test_a_hanging_recognizer_is_ended_and_drops_all_early_texts = None
    test_an_unfinished_early_piece_is_recognized_again = None
    test_an_unfinished_final_piece_keeps_the_recording = None
    test_an_unfinished_gpu_run_is_repeated_on_the_processor = None

    test_after_a_failed_piece_the_next_take_starts_over = None

    def test_an_empty_whisper_piece_keeps_early_work(self):
        """Whisper writes an empty text file when a piece holds no speech; early work keeps going."""
        self.outputs = [b'']
        text, pieces = self.after_the_stop(self.TALK)
        self.given.clear()
        self.outputs = [b'']
        self.audio.start_early('en', self.OPTIONS)
        self.record(self.TALK)
        self.assertTrue(self.audio.early_on)
        self.assertFalse(self.audio.early_failed)
        self.assertEqual(self.given, pieces[:4])
        self.assertEqual(self.finish(), (text, pieces[4:]))

    def test_after_a_failed_or_hanging_piece_no_other_starts_before_the_stop(self):
        """Whatever ends the early work then, also over a pause and with another setting. Parakeet has its own rules."""
        text, _pieces = self.after_the_stop(self.TALK)
        meminfo = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'meminfo'
        meminfo.write_text('MemAvailable: 900000 kB\n')

        def short_memory(audio):
            with patch('backend.MEMINFO', meminfo):
                audio.step_early()

        parakeet = {**self.OPTIONS, 'model': EarlyPiecesTests.OPTIONS['model']}
        for trouble, code, output in (('failed', -11, None), ('hanging', None, None), ('invalid text', 0, b'\xff\xfe')):
            for then, action, options, more in (('pause', None, self.OPTIONS, 0),
                                                ('short memory', short_memory, self.OPTIONS, 0),
                                                ('lost microphone', backend.Audio.keep, self.OPTIONS, 0),
                                                ('other threads', None, {**self.OPTIONS, 'threads': 2}, 0),
                                                ('Parakeet', None, parakeet, 4)):
                with self.subTest(trouble, then=then):
                    self.given.clear()
                    audio = self.new_audio()
                    audio.start_early('en', self.OPTIONS)
                    self.codes, self.outputs = [0, code], [b' early\n', output] if output else []
                    self.record(self.TALK[:len(self.VOICE) * 70], audio)
                    if trouble == 'hanging':
                        audio.early_started -= 120
                        audio.step_early()
                    if action:
                        action(audio)
                    audio.start_early('en', options)
                    self.record(self.TALK[len(self.VOICE) * 70:], audio)
                    self.assertEqual(len(self.given), 2 + more)
                    self.assertEqual(self.finish(audio, options=options)[0], text)

    def test_after_a_failed_or_hanging_piece_the_rest_is_recognized_after_the_stop(self):
        text, pieces = self.after_the_stop(self.TALK)
        for name, code, card in (('failed', -11, True), ('hanging', None, False)):
            with self.subTest(name):
                self.given.clear()
                self.used_gpu.clear()
                audio = self.new_audio()
                audio.start_early('en', self.OPTIONS)
                self.codes = [0, code]
                self.record(self.TALK, audio)
                audio.early_started -= 120
                self.assertEqual(self.finish(audio), (text, pieces[1:]))
                self.assertEqual(self.used_gpu, [True] * 2 + [card] * 4)

    def test_a_hanging_early_piece_is_ended_at_the_limit_and_stays_on_the_processor(self):
        """A hung Whisper GPU piece is killed at 120 s instead of staying alive, and later memory dips, device
        losses or setting changes do not send Whisper back onto the hanging card at the stop."""
        text, pieces = self.after_the_stop(self.TALK)
        meminfo = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'meminfo'
        meminfo.write_text('MemAvailable: 900000 kB\n')

        def short_memory(audio):
            with patch('backend.MEMINFO', meminfo):
                audio.step_early()

        parakeet = {**self.OPTIONS, 'model': EarlyPiecesTests.OPTIONS['model']}
        for then, action, options, rest, card in (
                ('keep recording', None, self.OPTIONS, pieces[1:], False),
                ('short memory', short_memory, self.OPTIONS, pieces[1:], False),
                ('lost microphone', backend.Audio.keep, self.OPTIONS, pieces, False),
                ('other threads', None, {**self.OPTIONS, 'threads': 2}, pieces, False),
                ('Parakeet', None, parakeet, pieces, True)):
            with self.subTest(then=then):
                self.given.clear()
                self.used_gpu.clear()
                self.running.clear()
                audio = self.new_audio()
                audio.start_early('en', self.OPTIONS)
                self.codes = [0, None]
                self.record(self.TALK[:len(self.VOICE) * 70], audio)
                self.assertIsNotNone(audio.early_proc)
                audio.early_started -= 120
                audio.step_early()
                self.assertIsNone(audio.early_proc)
                self.assertEqual(self.running, [])
                if action:
                    action(audio)
                self.record(self.TALK[len(self.VOICE) * 70:], audio)
                self.assertEqual(self.running, [])
                before = len(self.used_gpu)
                self.assertEqual(self.finish(audio, options=options), (text, rest))
                self.assertEqual(self.used_gpu[before:], [card] * len(rest))

    def test_a_slow_piece_does_not_end_the_early_work(self):
        """Steady noise takes a healthy card ten times as long as speech."""
        text, pieces = self.after_the_stop(self.TALK)
        self.given.clear()
        self.used_gpu.clear()
        self.codes = [0, None]
        self.audio.start_early('en', self.OPTIONS)
        self.record(self.TALK[:len(self.VOICE) * 70])
        self.audio.early_started -= 110
        self.audio.step_early()
        self.audio.early_proc.poll.return_value = 0
        self.record(self.TALK[len(self.VOICE) * 70:])
        self.assertEqual(self.given, pieces[:4])
        self.assertEqual(self.finish(), (text, pieces[4:]))
        self.assertEqual(self.used_gpu, [True] * 5)

    def test_noise_is_treated_as_after_the_stop(self):
        hiss = self.at_levels([-65] * 700)
        for name, samples, early in (('beside speech', self.VOICE * 25 + hiss + self.VOICE * 25, 2), ('alone', hiss, 0)):
            with self.subTest(name):
                self.given.clear()
                text, pieces = self.after_the_stop(samples)
                self.given.clear()
                audio = self.new_audio()
                audio.start_early('en', self.OPTIONS)
                self.record(samples, audio)
                self.assertEqual(self.given, pieces[:early])
                self.assertEqual(self.finish(audio), (text, pieces[early:]))
                self.assertEqual(audio.quiet_skipped, name == 'beside speech')

    def test_each_piece_gets_the_command_it_would_get_after_the_stop(self):
        soft = self.at_levels(LongRecordingTests.QUIET_SPEECH * 12)
        samples, words = self.VOICE * 32 + soft + self.VOICE * 32, dictionary.Dictionary('Codex\n')
        given = []
        command = backend.whisper_command

        def noted(language, threads, model, gpu, prompt):
            given.append((language, threads, model, gpu, prompt))
            return command(language, threads, model, gpu, prompt)

        self.enterContext(patch('backend.whisper_command', noted))
        text, pieces = self.after_the_stop(samples, words=words)
        after, given[:] = given[:], []
        self.assertEqual({bool(call[4]) for call in after}, {True, False})
        self.audio.start_early('en', self.OPTIONS, words)
        self.record(samples)
        self.assertEqual(given, after[:-1])
        self.assertEqual(self.finish(words=words), (text, pieces[-1:]))
        self.assertEqual(given, after)

    def test_without_a_usable_card_it_is_recognized_only_after_the_stop(self):
        text, pieces = self.after_the_stop(self.TALK)
        for name, options, card, later in (('processor chosen', {**self.OPTIONS, 'gpu': False}, True, True),
                                           ('no card', self.OPTIONS, False, False),
                                           ('card gone while recording', self.OPTIONS, True, False)):
            with self.subTest(name):
                self.given.clear()
                audio = self.new_audio()
                with patch('backend.gpu_device', return_value=('/dev/dri/renderD128', '/sys/devices') if card else None):
                    audio.start_early('en', options)
                with patch('backend.gpu_device', return_value=('/dev/dri/renderD128', '/sys/devices') if later else None):
                    self.record(self.TALK, audio)
                    self.assertEqual(self.given, [])
                    self.assertEqual(self.finish(audio, options=options), (text, pieces))

    def test_early_whisper_probes_the_card_once_and_never_falls_back_to_cpu(self):
        """A card disappearing between the guard and command build must not start Whisper on the processor."""
        probe = Mock(side_effect=[('/dev/dri/renderD128', '/sys/devices'), None])
        self.given.clear()
        self.used_gpu.clear()
        audio = self.new_audio()
        audio.start_early('en', self.OPTIONS)
        with patch('backend.gpu_device', probe):
            self.record(self.TALK[:len(self.VOICE) * 35], audio)
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(len(self.given), 1)
        self.assertEqual(self.used_gpu, [True])

    def test_a_launch_error_stops_early_whisper_for_this_recording(self):
        """A launch failure in step_early() persists early_failed across a resumed take."""
        text, pieces = self.after_the_stop(self.TALK)
        self.given.clear()
        audio = self.new_audio()
        audio.start_early('en', self.OPTIONS)
        with patch('backend.model_ready', return_value=False):
            self.record(self.TALK[:len(self.VOICE) * 35], audio)
        self.assertTrue(audio.early_failed)
        audio.start_early('en', self.OPTIONS)
        self.record(self.TALK[len(self.VOICE) * 35:], audio)
        self.assertEqual(self.given, [])
        self.assertEqual(self.finish(audio), (text, pieces))

    def test_short_memory_leaves_the_rest_for_after_the_stop_and_keeps_the_texts(self):
        text, pieces = self.after_the_stop(self.TALK)
        meminfo = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'meminfo'
        self.enterContext(patch('backend.MEMINFO', meminfo))
        for name, first, second, started, kept in (('before the first piece', 1.9, 1.9, 0, 0),
                                                   ('between two pieces', 2.1, 1.9, 1, 1),
                                                   ('during a piece, but enough to finish', 2.1, 1.1, 4, 4),
                                                   ('during a piece', 2.1, 0.9, 2, 1)):
            with self.subTest(name):
                self.given.clear()
                self.killed.clear()
                during = name.startswith('during')
                self.codes = [0, None] if during else []
                meminfo.write_text(f'MemAvailable: {int(first * 2 ** 20)} kB\n')
                audio = self.new_audio()
                audio.start_early('en', self.OPTIONS)
                at = len(self.VOICE) * (70 if during else 35)
                self.record(self.TALK[:at], audio)
                meminfo.write_text(f'MemAvailable: {int(second * 2 ** 20)} kB\n')
                audio.step_early()
                self.assertEqual(len(self.killed), name == 'during a piece')
                if started == 4:
                    audio.early_proc.poll.return_value = 0
                    audio.step_early()
                    meminfo.write_text(f'MemAvailable: {int(first * 2 ** 20)} kB\n')
                elif name == 'during a piece':
                    meminfo.write_text(f'MemAvailable: {int(first * 2 ** 20)} kB\n')
                self.record(self.TALK[at:], audio)
                self.assertEqual(self.given, pieces[:started])
                self.assertEqual(self.finish(audio), (text, pieces[kept:]))


@needs_screen
class EarlyPiecesWindowTests(KeptRecordingTests):
    """The window recognizes finished pieces while recording; discard, close or device loss ends the early
    recognizer and drops all early texts."""

    test_a_recorder_that_ends_together_with_the_agent_keeps_the_recording = None
    test_an_agent_that_ends_with_a_recorder_that_heard_nothing_leaves_the_reason_shown = None
    test_a_fault_of_any_kind_keeps_the_recording = None
    test_an_agent_that_ends_before_the_first_sample_closes_the_window = None
    test_an_agent_that_ends_with_a_stuck_recorder_and_no_room_for_the_copy_keeps_the_recording = None
    test_losing_the_microphone_in_the_first_take_keeps_it = None
    test_finishing_just_after_the_microphone_was_lost_keeps_the_take = None
    test_a_recorder_stall_keeps_the_recording_with_its_gap = None
    test_two_recognizer_failures_keep_the_recording_for_another_try = None
    test_a_recorder_that_will_not_end_keeps_the_recording = None
    test_a_recognizer_that_will_not_end_keeps_the_recording = None

    def setUp(self):
        super().setUp()
        self.w.runtime = backend.runtime_dir()
        self.w.lock = os.open(os.devnull, os.O_RDONLY)  # stands for the runtime lock the window holds
        self.addCleanup(lambda: self.w.release_lock())
        self.addCleanup(lambda: self.w.close_audio())
        self.engine_codes = [0, None]  # first piece finishes early, second is still at work
        self.key(voice.Gdk.KEY_space)
        self.w.audio.wav.write(self.SPEECH * 69)
        for _ in range(6):
            self.w.tick()
        self.assertEqual(self.w.state, 'record')
        self.assertEqual(len(self.heard), 2)
        self.assertEqual(len(self.w.audio.early_texts), 1)
        self.engine = self.w.audio.early_proc

    def test_a_discard_ends_the_recognizer(self):
        for _ in range(2):  # from 30 s on Backspace asks first
            self.assertNotIn(call(self.engine), backend.kill.mock_calls)
            self.key(voice.Gdk.KEY_BackSpace)
        self.assertIn(call(self.engine), backend.kill.mock_calls)
        self.assertEqual((self.w.state, self.w.total_seconds()), ('pause', 0))

    def test_the_end_of_the_window_ends_the_recognizer(self):
        self.w.finish()
        self.w.close_audio()
        self.assertIn(call(self.engine), backend.kill.mock_calls)

    def stop_while_the_engine_works(self):
        self.now += voice.ACTIVATION_GRACE  # well past a double click
        self.key(voice.Gdk.KEY_Return)
        for _ in range(3):
            self.w.tick()
        self.assertEqual((self.w.state, len(self.heard)), ('transcribe', 2))
        self.assertNotIn(call(self.engine), backend.kill.mock_calls)

    def test_the_text_waits_for_a_piece_still_being_recognized_at_the_stop(self):
        self.stop_while_the_engine_works()
        self.assertEqual(self.w.audio.progress(), 33)
        self.engine.poll.return_value = 0
        for _ in range(3):
            self.w.tick()
        self.assertEqual(self.w.payload, 'Hello there. Hello there. Hello there.')
        self.assertEqual((len(self.heard), sum(self.heard)), (3, len(self.SPEECH) * 70))

    def test_a_discard_or_the_end_of_the_window_ends_the_recognizer_after_the_stop(self):
        for end in ('discard', 'close'):
            with self.subTest(end):
                if end == 'close':
                    self.doCleanups()
                    self.setUp()
                self.stop_while_the_engine_works()
                if end == 'discard':
                    for _ in range(2):
                        self.key(voice.Gdk.KEY_BackSpace)
                    self.assertEqual((self.w.state, self.w.total_seconds()), ('pause', 0))
                else:
                    self.w.finish()
                    self.w.close_audio()
                self.assertIn(call(self.engine), backend.kill.mock_calls)
                self.assertEqual(len(self.heard), 2)

    def test_losing_the_microphone_ends_the_recognizer_and_keeps_the_recording(self):
        self.recorder.poll.return_value = 1
        self.w.tick()
        self.assertIn(call(self.engine), backend.kill.mock_calls)
        self.assertEqual(self.w.audio.early_texts, {})
        for _ in range(3):
            self.w.tick()
        self.assertEqual((self.w.state, self.w.total_seconds(), len(self.heard)), ('pause', 70, 2))
        self.key(voice.Gdk.KEY_Return)
        for _ in range(5):
            self.w.tick()
        self.assertEqual(self.w.payload, 'Hello there. Hello there. Hello there.')
        self.assertEqual(sum(self.heard[2:]), len(self.SPEECH) * 70)


class EarlyWhisperWindowTests(EarlyPiecesWindowTests):
    """The same end states with a Whisper model on the graphics card, whose engine reaches the window in between."""

    def setUp(self):
        whisper = EarlyWhisperPiecesTests.OPTIONS
        for target, stand_in in (('voice.engine_options', Mock(return_value=whisper)),
                                 ('backend.MEMINFO', Path('/no/such/file'))):
            patcher = patch(target, stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)
        card = patch.object(backend.Audio, 'start_early', self.with_a_card(backend.Audio.start_early))
        card.start()
        self.addCleanup(card.stop)
        super().setUp()
        self.assertEqual(self.w.audio.early[1], whisper)

    def with_a_card(self, start_early):
        def start(audio, *args):
            backend.gpu_device.return_value = ('/dev/dri/renderD128', '/sys/devices')  # KeptRecordingTests has none
            start_early(audio, *args)
        return start


class WarmEngineTests(unittest.TestCase):
    """The ask: with Parakeet on the GPU an engine starts with the recording and gets the first piece after the stop.
    Its warm-up never reaches the text, and whatever goes wrong with it, a new engine hears the same audio. A real
    Audio with real processes; the engine is a shell script that says how many bytes it was given."""

    SPEECH = KeptRecordingTests.SPEECH * 10
    OPTIONS = {'model': 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin', 'threads': 4, 'gpu': True}
    READY = "printf '\\nProcessing file: -\\n' >&2; "
    HEARS = 'heard=$(wc -c); echo Warm-up.; echo "Early engine, $heard bytes."'

    def setUp(self):
        self.script, self.started = self.READY + self.HEARS, []
        self.new_scripts = []  # what the next new engines do instead
        spawn = backend.spawn
        self.most_at_once = 0

        def counted(*args, **kwargs):
            self.started.append(spawn(*args, **kwargs))
            self.most_at_once = max(self.most_at_once, len(self.running()))
            return self.started[-1]

        def command(threads, model, gpu, warm_up=False):
            script = f'echo "New {"GPU" if gpu else "CPU"} engine, $(wc -c) bytes."'
            script = self.script if warm_up else self.new_scripts.pop(0) if self.new_scripts else script
            return ['/usr/bin/sh', '-c', script]

        for target, stand_in in (('backend.spawn', counted), ('backend.parakeet_command', command),
                                 ('backend.model_ready', Mock(return_value=True)),
                                 ('backend.MEMINFO', Path('/no/such/file')),  # as if memory were never short
                                 ('backend.gpu_device', Mock(return_value=('/dev/dri/renderD128', '/sys/devices')))):
            patcher = patch(target, stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)

    def running(self):
        return [proc for proc in self.started if proc.poll() is None]

    def wait_for_ending(self):
        for fd, _ in backend.ENDING:
            self.assertTrue(select.select([fd], [], [], 60)[0], 'the previous engine did not end')

    def record(self, samples=SPEECH, options=OPTIONS, ready=True, wait_ending=True):
        if wait_ending:
            self.wait_for_ending()
        audio = backend.Audio(backend.runtime_dir())
        self.addCleanup(audio.close)
        audio.segments = 1
        audio.start_early('de', options)
        audio.step_early()
        if ready:  # it starts only once those of the part before have ended
            wait_until(self, lambda: audio.step_early() or audio.warm_proc, 'the engine never started')
            wait_until(self, audio.warm_ready, 'the engine never got ready')
        audio.wav.write(samples)
        return audio

    def text(self, audio, language='de', options=OPTIONS):
        audio.transcribe(language, options)
        return wait_for_text(self, audio)

    def test_the_waiting_engine_gets_the_recording_without_blocking_the_window(self):
        """The longest single piece, while the engine reads nothing yet: a pipe holds only 64 KB by default."""
        audio = self.record(KeptRecordingTests.SPEECH * 32)
        os.killpg(audio.warm_proc.pid, signal.SIGSTOP)
        audio.transcribe('de', self.OPTIONS)
        os.killpg(audio.proc.pid, signal.SIGCONT)
        self.assertEqual(wait_for_text(self, audio), 'Early engine, 1024044 bytes.')
        self.assertEqual(len(self.started), 1)

    def test_any_failure_of_the_waiting_engine_gives_the_recording_to_a_new_one(self):
        for name, ready, script in (
                ('not ready', False, 'exec sleep 60'),
                ('ended before the stop', True, self.READY + 'exit 1'),
                ('failed on the recording', True, self.READY + self.HEARS + '; exit 1'),
                ('skipped the recording', True, self.READY + 'wc -c >/dev/null; echo Warm-up.'),
                ('one line too many', True, self.READY + self.HEARS + '; echo'),
                ('invalid end', True, self.READY + 'wc -c >/dev/null; printf "Warm-up.\\nHalf a"')):
            with self.subTest(name):
                self.started.clear()
                self.script = script
                self.assertEqual(self.text(self.record(ready=ready)), 'New GPU engine, 320044 bytes.')
                self.assertEqual((len(self.started), self.running()), (2, []))

    def test_a_waiting_engine_that_hangs_on_the_recording_is_replaced(self):
        self.script = self.READY + 'exec sleep 60'
        audio = self.record()
        audio.transcribe('de', self.OPTIONS)
        self.assertIsNone(audio.transcript())
        audio.started -= 60
        self.assertEqual(wait_for_text(self, audio), 'New CPU engine, 320044 bytes.')

    def test_a_changed_setting_ends_the_waiting_engine(self):
        for name, language, options, text in (('language', 'en', {}, 'New GPU engine, 320044 bytes.'),
                                              ('device', 'de', {'gpu': False}, 'New CPU engine, 320044 bytes.')):
            with self.subTest(name):
                audio = self.record()
                self.assertEqual(self.text(audio, language, {**self.OPTIONS, **options}), text)
                self.assertEqual(self.running(), [])

    def test_no_engine_waits_for_whisper_or_on_the_processor(self):
        for options in ({'gpu': False}, {'model': 'ggml-small.bin'}):
            self.record(options={**self.OPTIONS, **options}, ready=False)
        self.assertEqual(self.started, [])

    def test_a_deferred_warm_engine_starts_on_the_next_step(self):
        self.wait_for_ending()
        audio = backend.Audio(backend.runtime_dir())
        self.addCleanup(audio.close)
        audio.segments = 1
        audio.start_early('de', self.OPTIONS)
        with patch('backend.still_ending', return_value=True):
            audio.step_early()
        self.assertEqual(self.started, [])
        self.assertTrue(audio.warm_wanted)
        audio.step_early()
        self.assertEqual(len(self.running()), 1)
        wait_until(self, audio.warm_ready, 'the engine never got ready')
        audio.wav.write(self.SPEECH)
        self.assertIn('Early engine, 320044 bytes.', self.text(audio))

    def test_discard_and_error_end_the_waiting_engine(self):
        for end in ('close', 'keep'):  # what the window calls
            with self.subTest(end):
                audio = self.record()
                self.assertEqual(len(self.running()), 1)
                getattr(audio, end)()
                self.assertEqual(self.running(), [])

    def test_a_long_pause_ends_the_waiting_engine_and_the_next_take_starts_one(self):
        audio = self.record()
        with patch('backend.recorder_command', return_value=['/usr/bin/cat']):
            audio.start('mic_a')
            audio.stop()
        now = time.monotonic()
        for later, waiting in ((55, 1), (65, 0), (70, 0)):
            with patch('backend.time.monotonic', return_value=now + later):
                audio.step_early()
            self.assertEqual(len(self.running()), waiting, later)
        self.wait_for_ending()
        audio.start_early('de', self.OPTIONS)
        audio.step_early()
        self.assertEqual(len(self.running()), 1)

    def test_no_engine_waits_after_a_key_let_go_too_early(self):
        with patch('backend.recorder_command', return_value=['/usr/bin/cat']):
            for ticks in (0, 1):
                with self.subTest(ticks=ticks):
                    self.wait_for_ending()
                    self.started.clear()
                    audio = backend.Audio(backend.runtime_dir())
                    self.addCleanup(audio.close)
                    audio.start('mic_a')
                    audio.start_early('de', self.OPTIONS)
                    for _ in range(ticks):
                        audio.step_early()
                    self.assertFalse(audio.stop())
                    audio.step_early()
                    self.assertEqual((len(self.started), self.running()), (1 + ticks, []))

    def test_no_engine_waits_while_memory_is_short(self):
        meminfo = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'meminfo'
        self.enterContext(patch('backend.MEMINFO', meminfo))
        for before, later, waiting in ((1.9, 8, 0), (2.1, 1.1, 1), (2.1, 0.9, 0)):
            with self.subTest(before=before, later=later):
                self.started.clear()
                meminfo.write_text(f'MemFree: 1 kB\nMemAvailable:   {int(before * 2 ** 20)} kB\n')
                audio = self.record(ready=False)
                self.assertEqual(len(self.started), before > 2)
                meminfo.write_text(f'MemFree: 1 kB\nMemAvailable:   {int(later * 2 ** 20)} kB\n')
                audio.step_early()
                self.assertEqual(len(self.running()), waiting)
                self.assertIn('320044 bytes.', self.text(audio))

    def test_beside_an_engine_that_cannot_be_ended_only_the_needed_one_starts_and_on_the_processor(self):
        release, stuck = os.pipe()
        self.addCleanup(os.close, stuck)
        # The child announces readiness, like bubblewrap's sandbox process, so kill() always sees one child.
        self.script = f'exec 3<&0; ({self.READY}exec wc -c <&3 >/dev/null) & wait'
        audio = self.record()
        # Only the killed engine gets the silent pipe. Python 3.15's subprocess.wait closes its own pidfd.
        with patch('backend.os', wraps=os) as engine_os:
            engine_os.pidfd_open.return_value = release
            audio.close()
        self.addCleanup(backend.still_ending)
        self.addCleanup(os.write, stuck, b'.')
        self.assertTrue(backend.still_ending())
        self.started.clear()
        audio = self.record(KeptRecordingTests.SPEECH * 33, ready=False, wait_ending=False)
        for _ in range(3):
            audio.step_early()
        self.assertEqual(self.started, [])
        with patch('backend.STOP_SECONDS', 0):
            self.assertRegex(self.text(audio), r'^New CPU engine, \d+ bytes\. New CPU engine, \d+ bytes\.$')

    def test_beside_early_pieces_there_are_never_more_than_two_engines(self):
        audio = self.record(KeptRecordingTests.SPEECH * 70)

        def two_pieces():
            audio.step_early()
            return len(audio.early_texts) == 2

        wait_until(self, two_pieces, 'no early texts')
        self.assertEqual(self.most_at_once, 2)
        text = self.text(audio)
        self.assertRegex(text, r'^New GPU engine, \d+ bytes\. New GPU engine, \d+ bytes\. Early engine, \d+ bytes\.$')
        self.assertEqual(sum(int(n) - 44 for n in re.findall(r'\d+', text)), 70 * len(KeptRecordingTests.SPEECH))
        self.assertEqual((len(self.started), self.most_at_once), (3, 2))


@needs_screen
class JoinedPieceTests(unittest.TestCase):
    """The ask: a piece still being recognized at the stop is finished, not thrown away and done again. Whatever goes
    wrong with that engine, or if it takes too long, its piece is recognized the usual way. A real Audio with real
    processes; the engines are shell scripts that say how many bytes they were given."""

    SECOND, OPTIONS = KeptRecordingTests.SPEECH, WarmEngineTests.OPTIONS
    READY, HEARS = WarmEngineTests.READY, WarmEngineTests.HEARS
    PROCESSOR = {**OPTIONS, 'gpu': False}

    running = WarmEngineTests.running

    def setUp(self):
        WarmEngineTests.setUp(self)
        self.go = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'go'
        self.joined = f'heard=$(wc -c); while [ ! -e {self.go} ]; do sleep 0.01; done; echo "Joined engine, $heard bytes."'

    def at_work(self, options=OPTIONS, script=None, audio=None, samples=SECOND * 70, done=1):
        """The first of three pieces is done, the second is still being recognized; with done=0 the first one is."""
        self.new_scripts = ['echo "First engine, $(wc -c) bytes."'] * done + [script or self.joined]
        self.started.clear()
        self.most_at_once = 0
        audio = audio or backend.Audio(backend.runtime_dir())
        self.addCleanup(audio.close)
        audio.segments = 1
        audio.start_early('de', options)
        if audio.warm_wanted:  # it starts only once those of the part before have ended
            wait_until(self, lambda: audio.step_early() or audio.warm_proc, 'the engine never started')
            wait_until(self, audio.warm_ready, 'the engine never got ready')
        audio.wav.write(samples)
        self.sizes = [end - start + 44 for start, end in backend.split_at_pauses(audio.wav.fileno(), audio.size)]
        self.assertEqual(len(self.sizes), 3)

        def started():
            audio.step_early()
            return len(audio.early_texts) == done and audio.early_proc is not None

        wait_until(self, started, 'the piece never started')
        self.engine = audio.early_proc
        return audio

    def text(self, *pieces):
        return ' '.join(f'{engine}, {self.sizes[piece]} bytes.' for engine, piece in pieces)

    def test_the_piece_at_work_at_the_stop_is_finished_and_not_repeated(self):
        for options, last, engines, at_once in ((self.OPTIONS, 'Early engine', 3, 2),
                                                (self.PROCESSOR, 'New CPU engine', 3, 1)):
            with self.subTest(last):
                self.go.unlink(missing_ok=True)
                audio = self.at_work(options)
                audio.transcribe('de', options)
                for _ in range(3):
                    self.assertEqual((audio.progress(), audio.transcript()), (33, None))
                self.assertIsNone(self.engine.poll())
                self.go.touch()
                self.assertEqual(wait_for_text(self, audio),
                                 self.text(('First engine', 0), ('Joined engine', 1), (last, 2)))
                self.assertEqual((len(self.started), self.most_at_once, self.running()), (engines, at_once, []))

    def test_the_first_piece_at_work_is_finished_too_and_the_waiting_engine_hears_the_next(self):
        audio = self.at_work(done=0)
        self.go.touch()
        audio.transcribe('de', self.OPTIONS)
        self.assertEqual(wait_for_text(self, audio),
                         self.text(('Joined engine', 0), ('Early engine', 1), ('New GPU engine', 2)))
        self.assertEqual((len(self.started), self.most_at_once), (3, 2))

    def test_only_silence_after_the_piece_at_work(self):
        audio = self.at_work(samples=self.SECOND * 45 + bytes(len(self.SECOND) * 20))
        self.go.touch()
        audio.transcribe('de', self.OPTIONS)
        self.assertEqual(wait_for_text(self, audio), self.text(('First engine', 0), ('Joined engine', 1)))
        self.assertEqual((len(self.started), self.running()), (3, []))

    def test_any_failure_after_the_stop_gives_the_piece_to_another_engine(self):
        wait = f'while [ ! -e {self.go} ]; do sleep 0.01; done; '
        for name, script in (('failed', wait + 'echo Half a; exit 1'), ('killed', wait + 'kill -9 $$'),
                             ('invalid text', wait + "printf 'Half \\377'"),
                             ('endless text', wait + f'head -c {backend.MAX_TEXT + 1} /dev/zero')):
            for options, others in ((self.OPTIONS, ('Early engine', 'New GPU engine')),
                                    (self.PROCESSOR, ('New CPU engine', 'New CPU engine'))):
                with self.subTest(name, gpu=options['gpu']):
                    self.go.unlink(missing_ok=True)
                    audio = self.at_work(options, script)
                    audio.transcribe('de', options)
                    self.assertIsNone(audio.transcript())
                    self.assertIs(audio.proc, self.engine)
                    self.go.touch()
                    self.assertEqual(wait_for_text(self, audio),
                                     self.text(('First engine', 0), (others[0], 1), (others[1], 2)))
                    self.assertEqual(self.running(), [])

    def test_a_hanging_engine_is_replaced_after_a_limit_or_the_time_of_an_earlier_piece(self):
        """A processor may just be slow, so it gets longer. A card Whisptastic cannot use counts as the processor."""
        gpu, cpu = ('Early engine', 'New GPU engine'), ('New CPU engine', 'New CPU engine')
        for options, card, earlier, waits, over, others in (
                (self.OPTIONS, True, 0, 14, 15, gpu), (self.OPTIONS, True, 40, 39, 40, gpu),
                (self.PROCESSOR, True, 0, 59, 60, cpu), (self.PROCESSOR, True, 90, 89, 90, cpu),
                (self.OPTIONS, False, 0, 59, 60, gpu)):
            with self.subTest(gpu=options['gpu'], card=card, earlier=earlier):
                audio = self.at_work(options)
                os.killpg(self.engine.pid, signal.SIGSTOP)
                audio.early_seconds = earlier or audio.early_seconds
                with patch('backend.gpu_device', return_value='card' if card else None):
                    audio.transcribe('de', options)
                stop = audio.started
                audio.started = stop - waits
                self.assertIsNone(audio.transcript())
                self.assertIs(audio.proc, self.engine)
                audio.started = stop - over
                self.assertEqual(wait_for_text(self, audio),
                                 self.text(('First engine', 0), (others[0], 1), (others[1], 2)))
                self.assertEqual((self.most_at_once, self.running()), (1 + options['gpu'], []))

    def test_when_every_engine_fails_the_error_is_shown(self):
        """Not another try without end: one on the graphics card, then one on the processor."""
        self.script = self.READY + 'exit 1'
        audio = self.at_work(script='exec sleep 60')
        self.new_scripts = ['exit 1'] * 20
        audio.transcribe('de', self.OPTIONS)
        self.assertIs(audio.proc, self.engine)
        os.killpg(self.engine.pid, signal.SIGKILL)
        with self.assertRaises(backend.VoiceError):
            wait_for_text(self, audio)
        self.assertLessEqual(len(self.started), 5)

    def test_short_memory_ends_the_waiting_engine_but_not_the_one_at_work(self):
        audio = self.at_work()
        waiting = audio.warm_proc
        audio.transcribe('de', self.OPTIONS)
        self.assertIsNone(audio.transcript())
        self.assertIsNone(waiting.poll())
        with tempfile.NamedTemporaryFile('w') as meminfo:
            meminfo.write('MemAvailable: 900000 kB\n')
            meminfo.flush()
            with patch('backend.MEMINFO', Path(meminfo.name)):
                self.assertIsNone(audio.transcript())
                self.assertEqual(self.running(), [self.engine])
                self.go.touch()
                self.assertEqual(wait_for_text(self, audio),
                                 self.text(('First engine', 0), ('Joined engine', 1), ('New GPU engine', 2)))

    def test_whisper_on_the_card_is_finished_too_within_a_limit_from_the_start_of_its_piece(self):
        """The limit is the same however fast earlier pieces were: noise takes a healthy card far longer than speech. A
        card that hangs even then gets no other piece: the processor does the rest, at once if the piece was over the
        limit before the stop."""
        whisper = {**self.OPTIONS, 'model': 'ggml-small.bin'}
        command = backend.parakeet_command
        self.enterContext(patch('backend.whisper_command', lambda language, *args: command(*args[:3])))
        for earlier, before, waits, hangs in ((0, 20, 95, False), (0, 20, 100, True), (3, 20, 95, False),
                                              (3, 20, 100, True), (3, 120, 0, True), (200, 20, 100, True)):
            with self.subTest(earlier=earlier, before=before, waits=waits):
                self.go.unlink(missing_ok=True)
                done = int(earlier > 0)
                audio = self.at_work(whisper, done=done)
                self.assertIsNone(audio.warm_proc)
                audio.early_seconds = earlier
                audio.early_started -= before
                audio.transcribe('de', whisper)
                audio.started -= waits
                self.assertIsNone(audio.transcript())
                self.assertEqual(audio.proc is self.engine, not hangs)
                self.go.touch()
                rest = 'New CPU engine' if hangs else 'New GPU engine'
                engines = ['First engine'] * done + [rest if hangs else 'Joined engine'] + [rest] * (2 - done)
                self.assertEqual(wait_for_text(self, audio), self.text(*zip(engines, range(3))))
                self.assertEqual((self.most_at_once, self.running()), (1, []))

    def test_a_joined_whisper_hang_or_failure_persists_across_keep_and_retry(self):
        """After a joined Whisper hang or failure and VoiceWindow.recover()->keep(), resuming never starts early
        Whisper again and retrying a hung card stays on the processor."""
        whisper = {**self.OPTIONS, 'model': 'ggml-small.bin'}
        command = backend.parakeet_command
        self.enterContext(patch('backend.whisper_command', lambda language, *args: command(*args[:3])))
        wait = f'while [ ! -e {self.go} ]; do sleep 0.01; done; '
        for case, script, hangs in (('hang', None, True),
                                    ('failure', wait + 'exit 1', False),
                                    ('invalid text', wait + "printf 'Half \\377'", False)):
            with self.subTest(case):
                self.go.unlink(missing_ok=True)
                audio = self.at_work(whisper, script, done=1)
                audio.early_started -= 20
                audio.transcribe('de', whisper)
                if hangs:
                    audio.started -= 100
                else:
                    self.go.touch()
                    wait_until(self, lambda: self.engine.poll() is not None, 'joined engine never exited')
                self.assertIsNone(audio.transcript())
                self.assertTrue(audio.early_failed)
                self.assertEqual(audio.early_hung, hangs)
                self.assertTrue(audio.keep())
                audio.start_early('de', whisper)
                for _ in range(4):
                    audio.step_early()
                self.assertIsNone(audio.early_proc)
                self.go.touch()
                audio.transcribe('de', whisper)
                engine = 'New CPU engine' if hangs else 'New GPU engine'
                self.assertEqual(wait_for_text(self, audio), self.text(*zip([engine] * 3, range(3))))
                self.assertEqual((self.most_at_once, self.running()), (1, []))

    def test_an_engine_that_cannot_be_ended_does_not_cost_the_text(self):
        audio = self.at_work()
        audio.transcribe('de', self.OPTIONS)
        audio.started -= 15
        kill = backend.kill

        def stuck(proc):
            kill(proc)
            if proc is self.engine:
                raise backend.VoiceError('stuck')

        with patch('backend.kill', stuck):
            self.assertEqual(wait_for_text(self, audio),
                             self.text(('First engine', 0), ('Early engine', 1), ('New GPU engine', 2)))

    def test_the_time_an_earlier_piece_took_is_kept_only_for_this_recording(self):
        audio = self.at_work(script='true')
        self.assertGreater(audio.early_seconds, 0)
        audio.drop_early()
        self.assertEqual(audio.early_seconds, 0)

    def test_discard_and_error_during_the_wait_end_every_engine(self):
        for end in ('close', 'keep'):  # what the window calls
            with self.subTest(end):
                audio = self.at_work()
                audio.transcribe('de', self.OPTIONS)
                self.assertIsNone(audio.transcript())
                self.assertEqual(len(self.running()), 2)
                getattr(audio, end)()
                self.assertEqual((len(self.started), self.running()), (3, []))

    def test_after_a_changed_setting_the_engine_at_work_is_ended(self):
        words = dictionary.Dictionary('Codex\n')
        for language, options, words in (('en', self.OPTIONS, None), ('de', {**self.OPTIONS, 'threads': 2}, None),
                                         ('de', self.PROCESSOR, None), ('de', self.OPTIONS, words),
                                         ('de', {**self.OPTIONS, 'model': 'ggml-parakeet-tdt-0.6b-v3-q8_0.bin'}, None)):
            for done in (0, 1):
                with self.subTest(language=language, options=options, words=words, done=done):
                    audio = self.at_work(done=done)
                    audio.transcribe(language, options, words)
                    self.assertIsNotNone(self.engine.poll())
                    new = f'New {"GPU" if options["gpu"] else "CPU"} engine'
                    self.assertEqual(wait_for_text(self, audio), self.text((new, 0), (new, 1), (new, 2)))

    def test_only_the_next_piece_of_the_recording_is_waited_for(self):
        audio = self.at_work()
        start, end = audio.early_piece
        audio.early_piece = start, end - 2
        audio.transcribe('de', self.OPTIONS)
        self.assertIsNotNone(self.engine.poll())
        self.assertEqual(wait_for_text(self, audio),
                         self.text(('First engine', 0), ('Early engine', 1), ('New GPU engine', 2)))

    def test_a_second_try_after_an_error_can_wait_for_a_piece_too(self):
        """The first try ended in the middle of the waiting engine's answer. Its progress does not count for the second."""
        self.script = self.READY + ('wc -c >/dev/null; '
                                     'echo "whisper_print_progress_callback: progress =  90%" >&2; exec sleep 60')
        audio = backend.Audio(backend.runtime_dir())
        self.addCleanup(audio.close)
        audio.segments = 1
        audio.start_early('de', self.OPTIONS)
        audio.step_early()
        wait_until(self, audio.warm_ready, 'the engine never got ready')
        audio.wav.write(self.SECOND)
        audio.transcribe('de', self.OPTIONS)
        self.assertTrue(audio.warm_run)
        wait_until(self, lambda: audio.progress() == 90, 'no progress')
        self.assertTrue(audio.keep())
        audio.wav.truncate(44)
        audio.wav.seek(44)
        self.script = self.READY + self.HEARS
        self.at_work(audio=audio)
        audio.transcribe('de', self.OPTIONS)
        self.assertEqual(audio.progress(), 33)
        self.go.touch()
        self.assertEqual(wait_for_text(self, audio),
                         self.text(('First engine', 0), ('Joined engine', 1), ('Early engine', 2)))


@needs_screen
class RightCtrlDictationTests(MockWindowTestCase):
    def test_249ms_tap_starts_hands_free_and_next_press_finishes_once(self):
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.w.audio.start.assert_not_called()  # no microphone before 250 ms or release
        self.assertEqual(len(self.timers), 1)
        self.now += 0.249
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.assertEqual(self.timers, {})
        self.w.audio.start.assert_called_once()
        self.assertEqual(self.w.state, voice.WindowState.RECORD)
        self.assertTrue(self.w.right_ctrl.tapped_recording)
        self.assertIsNone(self.w.record_key)

        self.w.audio.segments = 1
        self.now += voice.ACTIVATION_GRACE
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.w.audio.stop.assert_not_called()
        self.w.audio.transcribe.assert_not_called()
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.audio.stop.assert_called_once()
        self.w.audio.transcribe.assert_called_once_with('de', voice.engine_options({}), ())
        self.assertEqual(self.w.state, voice.WindowState.TRANSCRIBE)
        self.w.audio.start.assert_called_once()

    def test_hands_free_ctrl_c_keeps_recording_until_a_later_unmodified_tap(self):
        # The requested shortcut must neither stop recording nor transfer a partial draft.
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.now += 0.090
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.audio.segments = 1
        self.now += voice.ACTIVATION_GRACE
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.w.press(None, voice.Gdk.KEY_c, 54, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.release(None, voice.Gdk.KEY_c, 54, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.assertEqual(self.w.state, voice.WindowState.RECORD)
        self.w.audio.stop.assert_not_called()
        self.w.audio.transcribe.assert_not_called()
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.audio.stop.assert_called_once()
        self.w.audio.transcribe.assert_called_once_with('de', voice.engine_options({}), ())

    def test_250ms_hold_starts_recording_live_dot_waits_for_pcm_and_release_transcribes(self):
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.w.audio.start.assert_not_called()
        self.now += 0.250
        self.fire_timers()
        self.w.audio.start.assert_called_once()
        self.assertEqual(self.w.state, voice.WindowState.RECORD)
        self.assertEqual(self.w.record_key, self.RCTRL_CODE)
        self.assertFalse(self.w.capture_live)
        self.assertEqual(self.w.dot_mode, voice.DotMode.IDLE)  # present_state is mocked; capture_live stays False

        # First real PCM audio turns capture_live on.
        self.w.audio.started = self.now
        self.w.audio.size_since_start = 1600
        self.assertTrue(self.w.tick())
        self.assertTrue(self.w.capture_live)
        self.assertEqual(self.w.dot_mode, voice.DotMode.LIVE)

        self.w.audio.segments = 1
        self.now += 0.400
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.audio.stop.assert_called_once()
        self.w.audio.transcribe.assert_called_once_with('de', voice.engine_options({}), ())
        self.assertEqual(self.w.state, voice.WindowState.TRANSCRIBE)

        # Bound session receives the draft once, never auto-sends.
        self.w.audio.transcript.return_value = 'Lokaler Entwurf'
        self.assertFalse(self.w.tick())
        self.assertEqual((self.w.exit_code, self.w.payload), (0, 'Lokaler Entwurf'))

    def test_short_or_empty_hold_audio_does_not_transcribe(self):
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.now += 0.250
        self.fire_timers()
        self.w.audio.start.assert_called_once()
        self.w.audio.stop.return_value = False
        self.w.audio.segments = 0
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.audio.stop.assert_called_once()
        self.w.audio.transcribe.assert_not_called()
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)

    def test_left_ctrl_repeat_shortcuts_menu_and_disabled_start_nothing(self):
        # Left Ctrl never starts.
        self.w.press(None, self.LCTRL, self.LCTRL_CODE, 0)
        self.w.release(None, self.LCTRL, self.LCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.assertEqual(self.timers, {})
        self.w.audio.start.assert_not_called()

        # Right Ctrl + C before 250 ms cancels gesture and never opens mic.
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.w.press(None, voice.Gdk.KEY_c, 54, voice.Gdk.ModifierType.CONTROL_MASK)
        self.assertEqual(self.timers, {})
        self.w.release(None, voice.Gdk.KEY_c, 54, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.audio.start.assert_not_called()

        # Right Ctrl + V after hold began stops mic without auto-transcribing; valid audio stays paused.
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.now += 0.250
        self.fire_timers()
        self.w.audio.segments = 1
        self.w.press(None, voice.Gdk.KEY_v, 55, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.audio.stop.assert_called_once()
        self.w.audio.transcribe.assert_not_called()
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)
        self.w.release(None, voice.Gdk.KEY_v, 55, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.audio.transcribe.assert_not_called()

        # Older paused segments are not started or finished by Right Ctrl.
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.assertEqual(self.timers, {})
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.audio.transcribe.assert_not_called()

        # Autorepeat starts nothing extra.
        self.w.audio.segments = 0
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        first_timer = next(iter(self.timers))
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.assertEqual(list(self.timers), [first_timer])
        self.w.right_ctrl.reset_all()
        self.w.held.clear()

        # Disabled setting, open menu, and start grace all block Right Ctrl.
        self.w.right_ctrl_enabled = False
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.assertEqual(self.timers, {})
        self.w.held.clear()

        self.w.right_ctrl_enabled = True
        self.w.mic_popover = Mock()
        self.w.mic_popover.get_visible.return_value = True
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.assertEqual(self.timers, {})
        self.w.mic_popover.get_visible.return_value = False

        self.w.activated_at = self.now - 0.1
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.assertEqual(self.timers, {})

    def test_focus_loss_stops_hold_and_tap_without_transcribing_or_restarting(self):
        # Focus loss during hold stops mic, keeps audio paused, never transcribes.
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.now += 0.250
        self.fire_timers()
        self.w.audio.segments = 1
        self.w.window.is_active.return_value = False
        self.w.focus_changed()
        self.w.audio.stop.assert_called_once()
        self.w.audio.transcribe.assert_not_called()
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)
        # Returning focus does not restart recording.
        self.w.window.is_active.return_value = True
        self.w.focus_changed()
        self.w.audio.start.assert_called_once()

        # Focus loss during hands-free tap also stops mic without transcribing.
        self.w.audio.segments = 0
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.now += 0.100
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.assertEqual(self.w.state, voice.WindowState.RECORD)
        self.w.window.is_active.return_value = False
        self.w.focus_changed()
        self.assertEqual(self.w.audio.stop.call_count, 2)
        self.w.audio.transcribe.assert_not_called()
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)
        self.assertFalse(self.w.right_ctrl.tapped_recording)

    def test_stale_timer_and_stale_release_never_affect_later_recording(self):
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        stale_token = self.w.right_ctrl.token
        self.w.window.is_active.return_value = False
        self.w.focus_changed()
        self.w.window.is_active.return_value = True
        self.w.focus_changed()
        # Stale timer callback from cancelled press must be ignored.
        self.assertFalse(self.w._right_ctrl_hold_timeout(stale_token))
        self.w.audio.start.assert_not_called()

        # Start a new tap recording, then send an orphaned/mismatched release: must not stop it.
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.now += 0.100
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.assertEqual(self.w.state, voice.WindowState.RECORD)
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.assertEqual(self.w.state, voice.WindowState.RECORD)
        self.w.audio.stop.assert_not_called()

    def test_esc_discard_guard_at_30s_and_15_minute_limit_preserved(self):
        # Hold recording >= 30 s: first Esc cancels Right Ctrl gesture and arms 30 s guard instead of closing.
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.now += 0.250
        self.fire_timers()
        self.w.audio.size = int(31 * voice.RATE * 2)
        self.w.press(None, voice.Gdk.KEY_Escape, 9, 0)
        self.assertEqual(self.w.state, voice.WindowState.RECORD)
        self.assertTrue(self.w.close_pending())
        # Releasing Right Ctrl now must not transcribe.
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.audio.transcribe.assert_not_called()

        # 15-minute limit during tap recording pauses cleanly; next Right Ctrl press does not start or transcribe.
        self.w.audio.size = 0
        self.w.audio.segments = 0
        self.w.close_guard.disarm()
        self.w.state = voice.WindowState.PAUSE
        self.w.right_ctrl.reset_all()
        self.w.held.clear()
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.now += 0.100
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.assertTrue(self.w.right_ctrl.tapped_recording)
        self.w.audio.segments = 1
        self.w.audio.size = int(voice.HOLD_SECONDS * voice.RATE * 2)
        self.assertTrue(self.w.tick())
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)
        self.assertTrue(self.w.right_ctrl.limit_stopped)
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.audio.transcribe.assert_not_called()
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)


@needs_screen
class CleanWindowTests(unittest.TestCase):
    """The clean-interface plan on the real widgets: keys that work now, warnings that stay."""

    def setUp(self):
        self.addCleanup(i18n.set_language, i18n.language())
        i18n.set_language('en')
        with patch('voice.load_settings', return_value={}):
            self.w = voice.VoiceWindow(SimpleNamespace(host='Pi', language='en'))
        self.addCleanup(self.w.window.destroy)
        self.w.audio = Mock()
        self.w.audio.segments = 0

    def footer(self, state, mode='pause', segments=0, runtime=True, seconds=45):
        self.w.state, self.w.space_mode, self.w.audio.segments = state, mode, segments
        self.w.audio.size = seconds * voice.RATE * 2 * segments
        self.w.runtime = Path('/run/test') if runtime else None
        self.w.update_footer()
        if not self.w.controls.get_visible():
            return {}
        return {name: text.get_text() for name, (group, text) in self.w.hints.items() if group.get_visible()}

    def test_footer_offers_only_the_keys_that_work_now(self):
        state = voice.WindowState
        full = {'enter': 'Done', 'esc': 'Discard'}
        for case, want in (
                ((state.PAUSE, 'pause'), {'space': 'Record'}),
                ((state.PAUSE, 'hold'), {'space': 'Hold to talk'}),
                ((state.RECORD, 'pause'), {'space': 'Pause', **full}),
                ((state.RECORD, 'tap'), {'space': 'Done', 'esc': 'Discard'}),
                ((state.PAUSE, 'pause', 1), {'space': 'Continue', **full}),
                ((state.PAUSE, 'pause', 1, True, 15 * 60), full),  # stopped at the limit: Space cannot go on
                ((state.TRANSCRIBE, 'pause', 1), {'esc': 'Discard'}),
                ((state.ERROR, 'pause'), {'restart': 'Start over', 'esc': 'Close'}),
                ((state.ERROR, 'pause', 0, False), {'esc': 'Close'}),
                ((state.HANDED, 'pause'), {}),
                ((state.PREVIEW, 'pause'), {})):
            with self.subTest(case=case):
                self.assertEqual(self.footer(*case), want)

    def test_a_switch_the_footer_cannot_show_names_the_mode(self):
        self.footer(voice.WindowState.PAUSE, 'pause')  # ready: Space records in either mode
        with patch('voice.save_settings'):
            self.w.set_space_mode('tap')
        self.assertTrue(self.w.mode_note.get_visible())
        self.assertEqual(self.w.mode_note.get_first_child().get_first_child().get_text(), 'Space')
        self.assertFalse(self.w.hints['space'][0].get_visible())

    def test_the_discard_question_takes_the_state_line_and_gives_it_back(self):
        """Warnings about losing audio stay visible, short, with the way out."""
        self.w.present_state('Paused', 'Kept', seconds=45)
        self.w.ask(i18n.t('warn.reset', length='00:45'))
        self.assertEqual((self.w.kicker.get_text(), self.w.detail.get_text()), ('DISCARD 00:45?', 'Press ⌫ again'))
        self.assertTrue(self.w.kicker.has_css_class('voice-ask'))
        self.w.withdraw_question()
        self.assertEqual((self.w.kicker.get_text(), self.w.detail.get_text()), ('PAUSED', 'Kept'))
        self.assertFalse(self.w.kicker.has_css_class('voice-ask'))


@needs_screen
class RightCtrlUiTests(unittest.TestCase):
    def setUp(self):
        i18n.set_language('de')
        with patch('voice.load_settings', return_value={}):
            self.w = voice.VoiceWindow(SimpleNamespace(host=None, language='de', relay=False))
        self.w.audio = Mock()
        self.w.audio.segments = 0
        self.w.audio.size = 0
        self.w.audio.stop.return_value = True
        self.w.audio.progress.return_value = None
        self.w.audio.transcript.return_value = None
        self.w.microphone = Mock(return_value='test-mic')
        quick_devices(self)
        self.w.shown_at = 0.0
        self.w.activated_at = 0.0
        self.addCleanup(self.w.window.destroy)

    def test_standard_mini_hints_and_de_en_toggle_in_settings(self):
        import settings_window
        de_tip = self.w.record_button.get_tooltip_text()
        self.assertEqual(self.w.studio_record.get_tooltip_text(), de_tip)

        self.w.set_language('en')
        self.assertNotEqual(self.w.record_button.get_tooltip_text(), de_tip)
        self.w.set_language('de')

        example = backend.Hardware('Example CPU', 4, 8, 8, ['Example GPU'], 'Example GPU', True)
        with patch('voice.audio_inventory', return_value=backend.AudioInventory()), \
                patch('settings_window.detect_hardware', return_value=example), \
                patch('voice.load_settings', return_value={}):
            s = settings_window.SettingsWindow(self.w)
        self.addCleanup(lambda: s.close(show_main=False))
        self.assertTrue(s.right_ctrl.get_active())
        with patch('voice.save_settings') as save:
            s.right_ctrl.set_active(False)
        save.assert_called_with(right_ctrl_dictation=False)
        self.assertFalse(self.w.right_ctrl_enabled)

        # Info popover carries title and explanation.
        card_texts = []
        child = s.right_ctrl_card.get_first_child()
        while child is not None:
            if hasattr(child, 'get_text'):
                card_texts.append(child.get_text())
            child = child.get_next_sibling()
        self.assertIn(i18n.t('row.right_ctrl'), card_texts)

        # Invalid hand-edited settings fall back to default True.
        self.assertTrue(voice.right_ctrl_dictation({}))
        self.assertTrue(voice.right_ctrl_dictation({'right_ctrl_dictation': 'nope'}))
        self.assertFalse(voice.right_ctrl_dictation({'right_ctrl_dictation': False}))

    def recording_timers(self):
        """Only the 200 ms timers run. The others get a real source that is never due, because the window may hand the
        number to the real GLib.source_remove: a made-up 1 is GDK's Wayland source, and without it no later window gets
        a frame."""
        real_timeout, context = GLib.timeout_add, GLib.MainContext.default()

        def remove(source):
            if context.find_source_by_id(source) is not None:
                GLib.source_remove(source)

        def add(ms, callback, *args):
            if ms == 200:
                return real_timeout(ms, callback, *args)
            source = real_timeout(3_600_000, lambda: False)
            self.addCleanup(remove, source)
            return source
        return patch('voice.GLib.timeout_add', side_effect=add)

    def wait_for_transcription(self, window):
        window.window.present()
        expired = []
        deadline = GLib.timeout_add_seconds(5, lambda: expired.append(True) or False)
        while window.preparing and not expired:
            GLib.MainContext.default().iteration(True)
        if not expired:
            GLib.source_remove(deadline)
        elif window.preparing:
            require_frames(self, window.window, 2, 'Voice window')
        self.assertFalse(window.preparing, 'The processing frame did not start transcription')

    def test_existing_clicks_and_standalone_copy_preview_work(self):
        self.w.studio_record.emit('clicked')
        self.assertEqual(self.w.state, voice.WindowState.RECORD)
        self.w.audio.segments = 1
        self.w.recording_since -= voice.ACTIVATION_GRACE  # well past a double click
        self.w.record_button.emit('clicked')
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)

        # Standalone Right Ctrl tap -> next press -> local transcribe -> copy preview (no auto-send).
        self.w.audio.segments = 0
        self.w.window.is_active = Mock(return_value=True)
        # Hidden window must ignore Right Ctrl.
        self.w.window.get_visible = Mock(return_value=False)
        self.w.press(None, voice.Gdk.KEY_Control_R, 105, 0)
        self.w.release(None, voice.Gdk.KEY_Control_R, 105, voice.Gdk.ModifierType.CONTROL_MASK)
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)
        self.w.window.get_visible = Mock(return_value=True)
        now = [10.0]
        with patch('voice.time.monotonic', side_effect=lambda: now[0]), \
                self.recording_timers(), \
                patch('voice.GLib.source_remove', return_value=True), \
                patch('voice.load_settings', return_value={}), \
                patch('voice.dictation_words', return_value=()):
            self.w.press(None, voice.Gdk.KEY_Control_R, 105, 0)
            now[0] += 0.120
            self.w.release(None, voice.Gdk.KEY_Control_R, 105, voice.Gdk.ModifierType.CONTROL_MASK)
            self.assertEqual(self.w.state, voice.WindowState.RECORD)
            self.w.audio.segments = 1
            now[0] += voice.ACTIVATION_GRACE
            self.w.press(None, voice.Gdk.KEY_Control_R, 105, 0)
            self.w.release(None, voice.Gdk.KEY_Control_R, 105, voice.Gdk.ModifierType.CONTROL_MASK)
        self.assertEqual(self.w.state, voice.WindowState.TRANSCRIBE)
        self.wait_for_transcription(self.w)
        self.w.audio.transcript.return_value = 'Eigenständiger Entwurf'
        self.assertTrue(self.w.tick())
        self.assertEqual(self.w.state, voice.WindowState.PREVIEW)

    def test_terminal_start_tap_and_hold_on_real_window(self):
        for gesture in ('tap', 'hold'):
            read_fd, write_fd = os.pipe()
            self.addCleanup(os.close, read_fd)
            self.addCleanup(os.close, write_fd)
            with patch('voice.load_settings', return_value={}):
                win = voice.VoiceWindow(SimpleNamespace(
                    host='Claude Code', language='de', relay=True, start_right_ctrl=gesture))
            self.addCleanup(win.window.destroy)
            win.in_fd = read_fd
            win.relay_input = voice.RelayInput()
            win.audio = Mock()
            win.audio.segments = 0
            win.audio.size = 0
            win.audio.stop.return_value = True
            win.audio.progress.return_value = None
            win.audio.transcript.return_value = None
            win.microphone = Mock(return_value='test-mic')
            devices = backend.AudioInventory([backend.Microphone('test-mic', 'Test', 'usb', 1)])
            win.window.is_active = Mock(return_value=True)
            win.window.get_visible = Mock(return_value=True)
            with self.recording_timers(), \
                    patch('voice.load_settings', return_value={}), \
                    patch('voice.audio_inventory', return_value=devices), \
                    patch('voice.MIC_WAIT', 5), \
                    patch('voice.dictation_words', return_value=()):
                win.show_now()
                self.assertEqual(win.state, voice.WindowState.RECORD, gesture)
                win.audio.start.assert_called_once()
                self.assertTrue(win.done_button.get_sensitive(), gesture)
                win.audio.segments = 1
                if gesture == 'tap':
                    self.assertTrue(win.right_ctrl.tapped_recording)
                    win.activated_at = 0.0
                    win.shown_at = 0.0
                    win.recording_since -= voice.ACTIVATION_GRACE
                    win.press(None, voice.Gdk.KEY_Control_R, 105, 0)
                    win.release(None, voice.Gdk.KEY_Control_R, 105, voice.Gdk.ModifierType.CONTROL_MASK)
                else:
                    self.assertEqual(win.record_key, voice.TERMINAL_HOLD)
                    os.write(write_fd, b'{"state":"rctrl_release"}\n')
                    self.assertTrue(win.read_relay())
                self.assertEqual(win.state, voice.WindowState.TRANSCRIBE, gesture)
                self.wait_for_transcription(win)
                win.audio.transcribe.assert_called_once()


# Keys as Konsole 26.12 and WezTerm 20261213 sent them on a German layout (KWin 6.8.4, keys pressed through its
# virtual keyboard), each once with the agent's flags alone, as the agent reads them without the relay, and once with
# the agent's flags plus relay.WIDE, as the relay reads them while it listens for Right Ctrl.
# (terminal, agent's flags, key, read with WIDE, read with the agent's flags alone)
KEY_CAPTURES = (
    ('konsole', 0, 'a', b'\x1b[97;1;97u\x1b[97;1:3;97u', b'a'),
    ('konsole', 0, 'ä', b'\x1b[228;1;228u\x1b[228;1:3;228u', b'\xc3\xa4'),
    ('konsole', 0, 'shift+tab', b'\x1b[57441;2u\x1b[9;2u\x1b[9;2:3u\x1b[57441;1:3u', b'\x1b[Z'),
    ('konsole', 0, 'backspace', b'\x1b[127u\x1b[127;1:3u', b'\x7f'),
    ('konsole', 0, 'esc', b'\x1b[27u\x1b[27;1:3u', b'\x1b'),
    ('konsole', 0, 'ctrl+c', b'\x1b[57442;5u\x1b[99;5u\x1b[99;5:3u\x1b[57442;1:3u', b'\x03'),
    ('konsole', 0, 'ctrl+d', b'\x1b[57442;5u\x1b[100;5u\x1b[100;5:3u\x1b[57442;1:3u', b'\x04'),
    ('konsole', 0, 'ctrl+g', b'\x1b[57442;5u\x1b[103;5u\x1b[103;5:3u\x1b[57442;1:3u', b'\x07'),
    ('konsole', 0, 'ctrl+r', b'\x1b[57442;5u\x1b[114;5u\x1b[114;5:3u\x1b[57442;1:3u', b'\x12'),
    ('konsole', 0, 'ctrl+x', b'\x1b[57442;5u\x1b[120;5u\x1b[120;5:3u\x1b[57442;1:3u', b'\x18'),
    ('konsole', 0, 'ctrl+y', b'\x1b[57442;5u\x1b[121;5u\x1b[121;5:3u\x1b[57442;1:3u', b'\x19'),
    ('konsole', 0, 'alt+enter', b'\x1b[57443;3u\x1b[13;3;13u\x1b[13;3:3;13u\x1b[57443;1:3u', b'\x1b\r'),
    ('konsole', 0, 'alt+b', b'\x1b[57443;3u\x1b[98;3;98u\x1b[98;3:3;98u\x1b[57443;1:3u', b'\x1bb'),
    ('konsole', 0, 'ctrl+left', b'\x1b[57442;5u\x1b[1;5D\x1b[1;5:3D\x1b[57442;1:3u', b'\x1b[1;5D'),
    ('konsole', 0, 'f1', b'\x1bOP\x1b[1;1:3P', b'\x1bOP'),
    ('konsole', 0, 'ctrl+space', b'\x1b[57442;5u\x1b[32;5u\x1b[32;5:3u\x1b[57442;1:3u', b'\x00'),
    ('konsole', 0, 'ctrl+ä', b'\x1b[57442;5u\x1b[228;5;228u\x1b[228;5:3;228u\x1b[57442;1:3u', b'\xc3\xa4'),
    ('konsole', 1, 'a', b'\x1b[97;1;97u\x1b[97;1:3;97u', b'a'),
    ('konsole', 1, 'ä', b'\x1b[228;1;228u\x1b[228;1:3;228u', b'\xc3\xa4'),
    ('konsole', 1, 'shift+ä', b'\x1b[57441;2u\x1b[196;2;196u\x1b[196;2:3;196u\x1b[57441;1:3u', b'\xc3\x84'),
    ('konsole', 1, 'ß', b'\x1b[223;1;223u\x1b[223;1:3;223u', b'\xc3\x9f'),
    ('konsole', 1, 'altgr+q', b'\x1b[64;1;64u\x1b[64;1:3;64u', b'@'),
    ('konsole', 1, 'dead ^ then e', b'\xc3\xaa', b'\xc3\xaa'),
    ('konsole', 1, 'space', b'\x1b[32;1;32u\x1b[32;1:3;32u', b' '),
    ('konsole', 1, 'enter', b'\x1b[13;1;13u\x1b[13;1:3;13u', b'\r'),
    ('konsole', 1, 'tab', b'\x1b[9;1;9u\x1b[9;1:3;9u', b'\t'),
    ('konsole', 1, 'backspace', b'\x1b[127u\x1b[127;1:3u', b'\x7f'),
    ('konsole', 1, 'ctrl+c', b'\x1b[57442;5u\x1b[99;5u\x1b[99;5:3u\x1b[57442;1:3u', b'\x1b[99;5u'),
    ('konsole', 1, 'ctrl+g', b'\x1b[57442;5u\x1b[103;5u\x1b[103;5:3u\x1b[57442;1:3u', b'\x1b[103;5u'),
    ('konsole', 1, 'ctrl+shift+c', b'\x1b[57442;5u\x1b[57441;6u\x1b[99;6u\x1b[99;6:3u\x1b[57441;5:3u\x1b[57442;1:3u',
     b'\x1b[99;6u'),
    ('konsole', 1, 'alt+enter', b'\x1b[57443;3u\x1b[13;3;13u\x1b[13;3:3;13u\x1b[57443;1:3u', b'\x1b[13;3u'),
    ('konsole', 1, 'shift+enter', b'\x1b[57441;2u\x1b[13;2;13u\x1b[13;2:3;13u\x1b[57441;1:3u', b'\x1b[13;2u'),
    ('konsole', 1, 'alt+ä', b'\x1b[57443;3u\x1b[228;3;228u\x1b[228;3:3;228u\x1b[57443;1:3u', b'\x1b[228;3u'),
    ('konsole', 1, 'left', b'\x1b[D\x1b[1;1:3D', b'\x1b[D'),
    ('konsole', 1, 'home', b'\x1b[H\x1b[1;1:3H', b'\x1b[H'),
    ('konsole', 1, 'delete', b'\x1b[3~\x1b[3;1:3~', b'\x1b[3~'),
    ('konsole', 1, 'f5', b'\x1b[15~\x1b[15;1:3~', b'\x1b[15~'),
    ('konsole', 1, 'keypad 1', b'\x1b[F\x1b[1;1:3F', b'\x1b[F'),
    ('konsole', 1, 'shift alone', b'\x1b[57441;2u\x1b[57441;1:3u', b''),
    ('konsole', 1, 'left ctrl alone', b'\x1b[57442;5u\x1b[57442;1:3u', b''),
    ('konsole', 5, 'ä', b'\x1b[228::39;1;228u\x1b[228::39;1:3;228u', b'\xc3\xa4'),
    ('konsole', 5, 'shift+ä', b'\x1b[57441;2u\x1b[196::39;2;196u\x1b[196::39;2:3;196u\x1b[57441;1:3u', b'\xc3\x84'),
    ('konsole', 5, 'ctrl+c', b'\x1b[57442;5u\x1b[99;5u\x1b[99;5:3u\x1b[57442;1:3u', b'\x1b[99;5u'),
    ('konsole', 5, 'ctrl+d', b'\x1b[57442;5u\x1b[100;5u\x1b[100;5:3u\x1b[57442;1:3u', b'\x1b[100;5u'),
    ('konsole', 5, 'ctrl+r', b'\x1b[57442;5u\x1b[114;5u\x1b[114;5:3u\x1b[57442;1:3u', b'\x1b[114;5u'),
    ('konsole', 5, 'ctrl+x', b'\x1b[57442;5u\x1b[120;5u\x1b[120;5:3u\x1b[57442;1:3u', b'\x1b[120;5u'),
    ('konsole', 5, 'ctrl+y', b'\x1b[57442;5u\x1b[121::122;5u\x1b[121::122;5:3u\x1b[57442;1:3u', b'\x1b[121::122;5u'),
    ('konsole', 7, 'a', b'\x1b[97;1;97u\x1b[97;1:3;97u', b'a\x1b[97;1:3u'),
    ('konsole', 7, 'ä', b'\x1b[228::39;1;228u\x1b[228::39;1:3;228u', b'\xc3\xa4\x1b[228::39;1:3u'),
    ('konsole', 7, 'shift+tab', b'\x1b[57441;2u\x1b[9;2u\x1b[9;2:3u\x1b[57441;1:3u', b'\x1b[9;2u\x1b[9;2:3u'),
    ('konsole', 7, 'shift+enter', b'\x1b[57441;2u\x1b[13;2;13u\x1b[13;2:3;13u\x1b[57441;1:3u',
     b'\x1b[13;2u\x1b[13;2:3u'),
    ('konsole', 7, 'ctrl+c', b'\x1b[57442;5u\x1b[99;5u\x1b[99;5:3u\x1b[57442;1:3u', b'\x1b[99;5u\x1b[99;5:3u'),
    ('konsole', 7, 'left', b'\x1b[D\x1b[1;1:3D', b'\x1b[D\x1b[1;1:3D'),
    ('konsole', 7, 'shift alone', b'\x1b[57441;2u\x1b[57441;1:3u', b''),
    ('wezterm', 0, 'a', b'a\x1b[97;1:3u', b'a'),
    ('wezterm', 0, 'ctrl+c', b'\x1b[57442;1u\x03\x1b[99;5:3u\x1b[57442;5:3u', b'\x03'),
    ('wezterm', 1, 'a', b'a\x1b[97;1:3u', b'a'),
    ('wezterm', 1, 'ä', b'\x1b[228;1;228u\x1b[228;1:3u', b'\xc3\xa4'),
    ('wezterm', 1, 'enter', b'\x1b[13;1;13u\x1b[13;1:3u', b'\r'),
    ('wezterm', 1, 'ctrl+c', b'\x1b[57442;1u\x1b[99;5;99u\x1b[99;5:3u\x1b[57442;5:3u', b'\x1b[99;5u'),
    ('wezterm', 1, 'shift alone', b'\x1b[57441;1u\x1b[57441;2:3u', b''),
    ('wezterm', 1, 'left ctrl alone', b'\x1b[57442;1u\x1b[57442;5:3u', b''),
)
# Right Ctrl+C from the same captures: the press and release of Right Ctrl around the key.
RIGHT_CTRL_C = (
    ('konsole', 0, b'\x1b[57448;5u\x1b[99;5u\x1b[99;5:3u\x1b[57448;1:3u', b'\x03'),
    ('konsole', 1, b'\x1b[57448;5u\x1b[99;5u\x1b[99;5:3u\x1b[57448;1:3u', b'\x1b[99;5u'),
    ('konsole', 5, b'\x1b[57448;5u\x1b[99;5u\x1b[99;5:3u\x1b[57448;1:3u', b'\x1b[99;5u'),
    ('konsole', 7, b'\x1b[57448;5u\x1b[99;5u\x1b[99;5:3u\x1b[57448;1:3u', b'\x1b[99;5u\x1b[99;5:3u'),
    ('wezterm', 0, b'\x1b[57448;1u\x03\x1b[99;5:3u\x1b[57448;5:3u', b'\x03'),
    ('wezterm', 1, b'\x1b[57448;1u\x1b[99;5;99u\x1b[99;5:3u\x1b[57448;5:3u', b'\x1b[99;5u'),
)
# Right Ctrl alone, press and release, as these terminals send it with WIDE on (the same encoding as around Right Ctrl+C).
RIGHT_CTRL_ALONE = {'konsole': (b'\x1b[57448;5u', b'\x1b[57448;1:3u'), 'wezterm': (b'\x1b[57448;1u', b'\x1b[57448;5:3u')}
# Right Ctrl from kitty 0.47.1 on KDE Plasma when the dictation window took the focus before the key was let go: that
# release never reaches the terminal, and the next press arrives as a repeat.
KITTY_PRESS, KITTY_REPEAT, KITTY_RELEASE = b'\x1b[57448;5u', b'\x1b[57448;5:2u', b'\x1b[57448;1:3u'
HELD_REPEATS = 21  # odd: a relay that takes every other repeat for a press ends with one pending
# What a Herdr 0.9.5 pane gets when the bridge around Herdr renamed Right Ctrl to F25 (read in a pane of Herdr).
RIGHT_CTRL_FROM_HERDR = (b'\x1b[57388;5u', b'\x1b[57388;5:3u')
HERDR_TAP = b''.join(RIGHT_CTRL_FROM_HERDR)  # what the bridge gives Herdr once Right Ctrl was let go
# Claude Code 2.1.341 at start (read behind a pseudo terminal): colour and version questions, the protocol question
# with DA1, then it replaces the top entry with its own flags 5.
CLAUDE_START = (b'\x1b[?2004h\x1b[?1004h\x1b]11;?\x07\x1b[c\x1b[>0q\x1b[?u\x1b]7501;?\x07\x1b[c\x1b[<u\x1b[>5u'
                b'\x1b[>4;2m')
KONSOLE_ANSWERS = b'\x1b[?62;1;4c\x1b[?0u\x1b[?62;1;4c'  # Konsole 26.12 to both DA1 questions and to the protocol's


def wide_keys(agent_flags):
    """The relay's key filter while it listens for Right Ctrl: the agent pushed its flags, then WIDE went on."""
    flags = relay.AgentFlags()
    if agent_flags:
        flags.output(b'\x1b[>%du' % agent_flags)
    flags.widen()
    keys = relay.KeyFilter()
    keys.flags = flags
    return keys


class KittyTerminal:
    """The keyboard flags of a terminal with the kitty keyboard protocol, as the protocol describes them
    (https://sw.kovidgoyal.net/kitty/keyboard-protocol/): a stack per screen whose top entry counts, push, pop, set
    (1 replace, 2 add, 3 remove), a pop that empties the stack resets all flags, the full reset forgets everything."""

    def __init__(self):
        self.stacks = {False: [0], True: [0]}
        self.alt = False
        self.unfinished = b''  # a request cut off at the end of a write: the next write completes it

    @property
    def stack(self):
        return self.stacks[self.alt]

    def write(self, data):
        data = self.unfinished + data
        cut = re.search(rb'\x1b(?:\[[<>=?]?[0-9;]*)?\Z', data)
        self.unfinished = data[cut.start():] if cut else b''
        for match in re.finditer(rb'\x1b\[([<>=])([0-9;]*)u|\x1b\[\?(1049|1047|47)([hl])|\x1bc',
                                 data[:cut.start()] if cut else data):
            if match.group(0) == b'\x1bc':
                self.stacks, self.alt = {False: [0], True: [0]}, False
                continue
            if match.group(3):
                self.alt = match.group(4) == b'h'
                continue
            fields = [int(f) if f else None for f in match.group(2).split(b';')]
            stack = self.stack
            if match.group(1) == b'>':
                stack.append(fields[0] or 0)
            elif match.group(1) == b'<':
                for _ in range(fields[0] or 1):
                    if len(stack) > 1:
                        stack.pop()
                    else:
                        stack[0] = 0
            else:
                value, mode = fields[0] or 0, (fields[1] if len(fields) > 1 and fields[1] else 1)
                stack[-1] = {1: value, 2: stack[-1] | value, 3: stack[-1] & ~value}[mode]


class TerminalKeyTranslationTests(unittest.TestCase):
    """Right Ctrl alone starts a dictation in the terminal, which needs keys the agent never asked for. Every other key
    must reach the agent as the same terminal sends it without the relay, so typing stays the same."""

    def test_every_captured_key_reaches_the_agent_as_without_the_relay(self):
        for terminal, agent, name, wide, direct in KEY_CAPTURES:
            keys = wide_keys(agent)
            out, presses = keys.feed(wide)
            self.assertEqual((out + keys.flush(), presses), (direct, 0), (terminal, agent, name))

    def test_a_key_split_over_reads_arrives_whole(self):
        for terminal, agent, name, wide, direct in KEY_CAPTURES:
            keys = wide_keys(agent)
            out = b''.join(keys.feed(wide[n:n + 1])[0] for n in range(len(wide)))
            self.assertEqual(out + keys.flush(), direct, (terminal, agent, name))

    def test_right_ctrl_alone_is_for_the_relay_and_never_reaches_the_agent(self):
        for terminal, (press, release) in RIGHT_CTRL_ALONE.items():
            for agent in (0, 1, 5, 7):
                keys = wide_keys(agent)
                self.assertEqual(keys.feed(press + release), (b'', 0), (terminal, agent))
                self.assertEqual(keys.gestures, [relay.PRESS, relay.LET_GO], (terminal, agent))

    def test_right_ctrl_with_another_key_reaches_the_agent_as_a_shortcut(self):
        for terminal, agent, wide, direct in RIGHT_CTRL_C:
            keys = wide_keys(agent)
            self.assertEqual(keys.feed(wide), (direct, 0), (terminal, agent))
            self.assertEqual(keys.gestures, [relay.PRESS, relay.KEY, relay.LET_GO], (terminal, agent))

    def test_a_paste_passes_untouched(self):
        paste = b'\x1b[200~L\xc3\xb6sung:\r\x1b[57448;5u\x1b[97;1;97u\x1b\x16\x1b[201~'
        keys = wide_keys(5)
        self.assertEqual(keys.feed(paste), (paste, 0))
        self.assertEqual(keys.gestures, [relay.KEY])

    def test_focus_loss_reaches_the_agent_and_ends_a_right_ctrl_press(self):
        keys = wide_keys(5)
        press, release = RIGHT_CTRL_ALONE['konsole']
        self.assertEqual(keys.feed(press + b'\x1b[O' + release), (b'\x1b[O', 0))
        self.assertEqual(keys.gestures, [relay.PRESS, relay.BLUR, relay.LET_GO])

    def test_mouse_reports_and_answers_during_a_tap_leave_it_a_tap(self):
        keys = wide_keys(5)
        press, release = RIGHT_CTRL_ALONE['konsole']
        other = b'\x1b[<0;10;5M\x1b[?62;1;4c'  # a mouse click, Konsole's DA1 answer
        self.assertEqual(keys.feed(press + other + release), (other, 0))
        self.assertEqual(keys.gestures, [relay.PRESS, relay.LET_GO])

    def test_the_agent_hears_its_own_flags_and_never_the_relays_question(self):
        flags = relay.AgentFlags()
        self.assertEqual(flags.output(CLAUDE_START), CLAUDE_START)  # before WIDE: the agent's output as it is
        keys = relay.KeyFilter()
        keys.flags = flags
        self.assertEqual(keys.feed(KONSOLE_ANSWERS)[0], KONSOLE_ANSWERS)
        self.assertEqual(flags.widen(), b'\x1b[=31;1u\x1b[?u')
        self.assertEqual(flags.output(b'\x1b[?u'), b'\x1b[?u')  # the agent asks again later
        # the terminal answers in order: first the relay's question, then the agent's
        self.assertEqual(keys.feed(b'\x1b[?31u\x1b[?31u')[0], b'\x1b[?5u')
        self.assertEqual(keys.checked, [31])


class AgentFlagsTests(unittest.TestCase):
    """While the relay adds WIDE, the terminal's top entry holds the agent's flags plus WIDE and every other entry the
    agent's own: a pop, a screen switch or the end of the agent never leaves WIDE behind, and after narrowing the
    terminal holds exactly what the agent left (a shell after the agent gets plain keys)."""

    # Agents' requests in pieces as they come out: Claude Code 2.1.341 at start; a program that pushes flags 7 before it
    # asks, again on the alternate screen, and pops both on the way out; Antigravity CLI's start; and the other kinds of
    # request the protocol has (set modes, a pop past the bottom, the full reset), split inside a request.
    SESSIONS = {
        'claude code': (CLAUDE_START, b'\x1b[<u'),
        'flags 7 on two screens': (b'\x1b[>7u', b'\x1b[?u\x1b[c', b'\x1b[?1049h\x1b[>7u', b'\x1b[<u\x1b[?1049l',
                                   b'\x1b[<u'),
        'antigravity': (b'\x1b[>4m\x1b[?1049h\x1b[?25l\x1b[?2004h\x1b[>4;2m\x1b[>5u\x1b[?u', b'\x1b[?1049l'),
        'set modes and pops': (b'\x1b[>1u', b'\x1b[=4;2u', b'x\x1b[=1;3u', b'\x1b[>', b'5u', b'\x1b[<0u', b'\x1b[<9u',
                               b'\x1b[=3u'),
        'full reset': (b'\x1b[>5u\x1b[?1049h\x1b[>7u', b'\x1bc', b'\x1b[>1u'),
    }

    def check(self, name, alone, via, wide):
        top = alone.stack[-1] | (relay.WIDE if wide else 0)
        self.assertEqual(via.stack, alone.stack[:-1] + [top], name)
        self.assertEqual(via.stacks[not via.alt], alone.stacks[not alone.alt], name)
        self.assertEqual(via.alt, alone.alt, name)

    def test_the_terminal_holds_wide_only_in_its_top_entry_and_the_agents_flags_after(self):
        for name, chunks in self.SESSIONS.items():
            for widen_at in range(len(chunks) + 1):
                flags, alone, via = relay.AgentFlags(), KittyTerminal(), KittyTerminal()
                for n in range(len(chunks) + 1):
                    if n >= widen_at and not flags.wide:  # the relay wants WIDE from here on and tries after output
                        via.write(flags.widen())
                        self.check(name, alone, via, flags.wide)
                    if n < len(chunks):
                        alone.write(chunks[n])
                        via.write(flags.output(chunks[n]))
                        if not flags.held:
                            self.check(name, alone, via, flags.wide)
                self.assertTrue(flags.wide, (name, widen_at))
                via.write(flags.narrow_terminal())
                self.assertEqual((via.stacks, via.alt), (alone.stacks, alone.alt), (name, widen_at))

    def test_an_unfinished_request_goes_out_after_the_wait_as_it_was(self):
        flags = relay.AgentFlags()
        flags.output(b'\x1b[>5u')
        flags.widen()
        self.assertEqual(flags.output(b'abc\x1b['), b'abc')
        self.assertIsNotNone(flags.deadline())
        self.assertEqual(flags.flush(), b'\x1b[')  # not a request after all (no rest within ESCAPE_WAIT)
        self.assertEqual(flags.output(b'2J'), b'2J')

    def test_narrowing_puts_an_unfinished_request_after_its_own(self):
        flags = relay.AgentFlags()
        flags.output(b'\x1b[>5u')
        flags.widen()
        flags.output(b'\x1b[<')
        self.assertEqual(flags.narrow_terminal(), b'\x1b[=5;1u\x1b[<')
        self.assertEqual(flags.output(b'u'), b'u')
        self.assertEqual(flags.flags, 0)  # read along: the pop counts


class RelayRightCtrlTests(unittest.TestCase):
    """The relay in the terminal: a tap of Right Ctrl alone opens Whisptastic recording hands-free, a hold of 250 ms
    records until it is let go, Right Ctrl with another key stays a shortcut, focus loss or Esc pause without
    transcribing, and a terminal without the protocol or the switched-off setting keeps the keys of before."""

    def setUp(self):
        import bridge
        self.relay = relay
        self.runtime = private_runtime(self)
        self.now = 100.0
        # the relay asks the X server and reacts to zellij: neither may come from the session that runs the tests
        session = patch.dict(os.environ)
        session.start()
        self.addCleanup(session.stop)
        os.environ.pop('DISPLAY', None)
        os.environ.pop('ZELLIJ', None)
        for p in (patch.object(self.relay, 'notify'),
                  patch.object(self.relay.time, 'monotonic', side_effect=lambda: self.now)):
            p.start()
            self.addCleanup(p.stop)
        thread = patch.object(self.relay.threading, 'Thread')
        self.thread = thread.start()
        self.addCleanup(thread.stop)
        self.r = self.make()

    def make(self):
        import bridge
        r = self.relay.Relay('Claude Code', ['/bin/true'], bridge.AGENTS['claude'].key)
        self.terminal = bytearray()
        r.write_out = self.terminal.extend
        read, self.agent_w = os.pipe()
        r.master = read
        os.set_blocking(read, False)
        self.addCleanup(os.close, read)
        self.addCleanup(os.close, self.agent_w)
        return r

    def agent(self, data):
        os.write(self.agent_w, data)
        self.r.from_agent()

    def start(self, answers=KONSOLE_ANSWERS, checked=b'\x1b[?31u'):
        """Claude Code starts in Konsole and the relay asks for WIDE on top of its flags 5."""
        self.agent(CLAUDE_START)
        self.r.user_input(answers)
        if checked:
            self.r.user_input(checked)
        self.r.to_agent.clear()

    def key(self, data, ms=0):
        """data from the terminal ms after the last read (b'': only time passes)."""
        self.now += ms / 1000
        if data:
            self.r.user_input(data)
        self.r.check_hold()
        self.r.check_escapes()

    def opened(self):
        """right_ctrl of each dictation started ('tap', 'hold', or None for the dictation key)."""
        return [c.kwargs['args'][1] for c in self.thread.call_args_list]

    def close_dictation(self):
        self.r.results.put((None, False, self.r.dictation))
        self.r.handle_results()

    def kitty_hold_released_in_the_window(self, report):
        """A hold whose release the dictation window got. kitty sends CSI O for the lost focus, or nothing at all (as
        in two runs under sway)."""
        self.key(KITTY_PRESS, 1300)
        self.key(b'', 250)
        if report:
            self.key(b'\x1b[O', 650)
        self.close_dictation()
        if report:
            self.key(b'\x1b[I', 50)

    def test_in_kitty_a_hold_opens_right_after_a_hold_released_in_the_window(self):
        """Asked for: in kitty every Right Ctrl hold opens the dictation window."""
        for report in (True, False):
            self.r = self.make()
            self.thread.reset_mock()
            self.start()
            self.kitty_hold_released_in_the_window(report)
            self.key(KITTY_REPEAT, 1300)
            self.key(b'', 249)
            self.assertEqual(self.opened(), ['hold'], report)
            self.key(b'', 1)
            self.assertEqual(self.opened(), ['hold', 'hold'], report)
            self.close_dictation()
            self.key(KITTY_REPEAT, 1300)  # the third in a row, its release unseen again
            self.key(b'', 250)
            self.assertEqual(self.opened(), ['hold', 'hold', 'hold'], report)

    def test_a_tap_stays_a_tap_with_a_short_repeat_delay(self):
        """Asked for: the key does what the finger did. A keyboard set to repeat after 180 ms repeats within a tap."""
        self.start()
        self.key(KITTY_PRESS)
        self.key(KITTY_REPEAT, 180)
        self.key(KITTY_RELEASE, 30)
        self.key(b'', 50)
        self.assertEqual(self.opened(), ['tap'])

    def test_right_ctrl_c_stays_a_shortcut_when_right_ctrl_repeats_once(self):
        """Asked for: one modifier repeat after Right Ctrl+C requests no hands-free dictation."""
        self.start()
        self.key(KITTY_PRESS)
        self.key(b'\x1b[99;5u\x1b[99;5:3u', 80)
        self.key(KITTY_REPEAT, 100)
        self.key(KITTY_RELEASE, 20)
        self.key(b'', 60)
        self.assertEqual(self.opened(), [])
        self.key(KITTY_PRESS, 500)  # the release ends the combination
        self.key(KITTY_RELEASE, 80)
        self.key(b'', 50)
        self.assertEqual(self.opened(), ['tap'])

    def test_one_repeat_after_a_chord_that_began_with_another_modifier_opens_nothing(self):
        """Asked for: one modifier repeat after a shortcut with Right Ctrl requests no dictation, also when Shift, Alt
        or Super went down before Right Ctrl and was let go before it."""
        for name, code, bit in (('shift', 57441, 1), ('alt', 57443, 2), ('super', 57444, 8)):
            for after in (100, 300):  # the key then goes up as a tap, or stays long enough for a hold
                self.r = self.make()
                self.thread.reset_mock()
                self.start()
                self.key(b'\x1b[%d;%du\x1b[57448;%du' % (code, 1 + bit, 5 + bit))
                self.key(b'\x1b[99;%du\x1b[99;%d:3u\x1b[%d;5:3u' % (5 + bit, 5 + bit, code), 80)
                self.key(KITTY_REPEAT, 100)
                self.key(b'', after)
                self.key(KITTY_RELEASE, 20)
                self.key(b'', 60)
                self.assertEqual(self.opened(), [], (name, after))
                self.key(KITTY_PRESS, 500)  # the release ends the combination
                self.key(KITTY_RELEASE, 80)
                self.key(b'', 50)
                self.assertEqual(self.opened(), ['tap'], (name, after))

    def test_a_tap_counts_after_the_terminal_stopped_reporting_right_ctrl(self):
        """A release can go unseen while Right Ctrl is not reported, so the next press may be a repeat."""
        self.start()
        self.key(KITTY_PRESS)
        self.key(b'\x1b[99;5u', 80)
        for setting in (False, True):
            self.r.watcher.right_ctrl = setting
            self.r.follow_right_ctrl()
        self.r.user_input(b'\x1b[?31u')
        self.key(KITTY_REPEAT, 500)
        self.key(KITTY_RELEASE, 80)
        self.key(b'', 50)
        self.assertEqual(self.opened(), ['tap'])

    def test_a_repeat_after_a_combination_that_lost_the_focus_is_a_new_tap(self):
        """The release can go to the window that took the focus, so the next press may arrive as a repeat."""
        self.start()
        self.key(KITTY_PRESS)
        self.key(b'\x1b[99;5u\x1b[99;5:3u', 80)
        self.key(b'\x1b[O', 50)
        self.key(b'\x1b[I', 1000)
        self.key(KITTY_REPEAT, 500)
        self.key(KITTY_RELEASE, 80)
        self.key(b'', 50)
        self.assertEqual(self.opened(), ['tap'])

    def test_in_kitty_a_tap_opens_right_after_a_hold_released_in_the_window(self):
        """Asked for: in kitty every Right Ctrl tap opens the dictation window."""
        for report in (True, False):
            self.r = self.make()
            self.thread.reset_mock()
            self.start()
            self.kitty_hold_released_in_the_window(report)
            self.key(KITTY_REPEAT, 600)
            self.key(KITTY_RELEASE, 80)
            self.key(b'', 50)
            self.assertEqual(self.opened(), ['hold', 'tap'], report)

    def test_in_kitty_the_first_hold_or_tap_opens_when_another_agent_missed_the_release(self):
        """Asked for: in kitty the first Right Ctrl hold or tap of a newly started agent opens the dictation window, even
        when an earlier agent in the same kitty window never got a release. The new relay sees only the repeat."""
        for keys, kind in ((((b'', 250),), 'hold'), (((KITTY_RELEASE, 80), (b'', 50)), 'tap')):
            for used in (False, True):  # used: this agent, in another split, had a complete tap of its own before
                self.r = self.make()
                self.thread.reset_mock()
                self.start()
                if used:
                    self.key(KITTY_PRESS)
                    self.key(KITTY_RELEASE, 80)
                    self.key(b'', 50)
                    self.close_dictation()
                self.key(KITTY_REPEAT, 1300)
                for data, ms in keys:
                    self.key(data, ms)
                self.assertEqual(self.opened(), ['tap', kind] if used else [kind], (kind, used))

    def test_an_agent_started_while_a_repeating_key_is_held_does_not_open(self):
        """Asked for: in a terminal that repeats modifier keys, a held Right Ctrl opens nothing anew, also in an agent
        that starts, or gets the focus, while the key is down."""
        self.start()
        for _ in range(HELD_REPEATS):
            self.key(KITTY_REPEAT, 33)
        self.key(b'', 300)
        self.key(KITTY_RELEASE, 33)
        self.key(b'', 50)
        self.assertEqual(self.opened(), [])
        self.key(KITTY_PRESS, 500)
        self.key(b'', 250)
        self.assertEqual(self.opened(), ['hold'])

    def test_a_key_still_held_when_the_window_closes_does_not_reopen_it(self):
        """Asked for: in a terminal that repeats modifier keys, a held Right Ctrl opens the window only once."""
        for batched in (False, True):
            self.r = self.make()
            self.thread.reset_mock()
            self.start()
            self.key(KITTY_PRESS)
            self.key(b'', 250)
            self.key(KITTY_REPEAT, 350)  # the dictation still runs
            self.close_dictation()
            if batched:
                self.key(KITTY_REPEAT * HELD_REPEATS, 100)
            else:
                for _ in range(HELD_REPEATS):
                    self.key(KITTY_REPEAT, 33)
            self.key(b'', 300)
            self.key(KITTY_RELEASE, 33)
            self.key(b'', 50)
            self.assertEqual(self.opened(), ['hold'], batched)

    def test_a_hold_that_repeats_while_the_window_records_ends_with_its_release(self):
        """Asked for: terminals that repeat modifier keys keep working, so their repeats leave the running hold alone."""
        self.start()
        self.key(KITTY_PRESS)
        self.key(b'', 250)
        window = self.r.dictation
        for _ in range(5):
            self.key(KITTY_REPEAT, 33)
        self.key(KITTY_RELEASE, 33)
        self.key(b'', 50)
        self.assertEqual(window.early, [('rctrl_release', None)])
        self.assertEqual(self.opened(), ['hold'])

    def test_a_terminal_answer_during_a_hold_is_no_key(self):
        """Colours, version and graphics answers (OSC, DCS, APC) reach the agent and leave the hold running."""
        self.start()
        self.key(KITTY_PRESS)
        self.key(b'', 250)
        window = self.r.dictation
        for answer in (b'\x1b]11;rgb:0000/0000/0000\x07', b'\x1b]4;1;rgb:cdcd/0000/0000\x1b\\',
                       b'\x1bP>|kitty(0.39.1)\x1b\\', b'\x1b_Gi=31;OK\x1b\\'):
            for cut in range(1, len(answer) + 1):
                self.r.to_agent.clear()
                self.key(answer[:cut])
                self.key(answer[cut:])
                self.assertEqual((bytes(self.r.to_agent), window.early), (answer, []), (answer, cut))
        self.key(b'x')  # text in legacy bytes is still a key
        self.assertEqual(window.early, [('rctrl_pause', None)])

    def test_the_f25_from_herdr_is_right_ctrl(self):
        self.start()
        press, release = RIGHT_CTRL_FROM_HERDR
        self.key(press)
        self.key(release, ms=80)
        self.key(b'', 50)
        self.assertEqual(self.opened(), ['tap'])
        self.assertEqual(bytes(self.r.to_agent), b'')  # the agent asked for flags 5: no bare modifier for it
        self.r = self.make()
        self.thread.reset_mock()
        self.start()
        self.key(press + b'\x1b[57388;5:2u')  # the bridge waited for the hold already
        self.assertEqual(self.opened(), ['hold'])
        window = self.r.dictation
        self.key(b'\x1b[57388;6u', ms=100)  # another key around Herdr
        self.assertEqual(window.early, [('rctrl_pause', None)])

    def test_a_hold_through_herdr_outlives_the_window_taking_the_focus(self):
        """1.17.0 ended every hold in Herdr at once with "Too short": Herdr reports the keys still down as let go when
        its terminal loses the focus. Recorded with Herdr 0.9.5, in one read and in two."""
        press, release = RIGHT_CTRL_FROM_HERDR
        for reads in ((release + b'\x1b[13;1:3u\x1b[O',), (release, b'\x1b[13;1:3u\x1b[O')):
            self.r = self.make()
            self.start()
            self.key(press + b'\x1b[57388;5:2u')
            window = self.r.dictation
            for n, read in enumerate(reads):
                self.key(read, ms=2 if n else 1300)
            self.key(b'', ms=200)
            self.assertEqual(window.early, [], reads)

    def test_a_hold_through_herdr_ends_with_the_release_while_the_terminal_keeps_the_focus(self):
        press, release = RIGHT_CTRL_FROM_HERDR
        for after in (b'', b'a', press):  # nothing more, or the next key already
            self.r = self.make()
            self.start()
            self.key(press + b'\x1b[57388;5:2u')
            window = self.r.dictation
            self.key(release, ms=1300)
            self.assertEqual((window.early, self.r.rctrl_due()), ([], self.now + self.relay.BLUR_WAIT))
            self.key(after, ms=10 if after else 50)
            self.assertEqual(window.early, [('rctrl_release', None)], after)

    def test_a_lost_focus_is_no_tap_in_ghostty(self):
        """Losing the focus before a hold begins opens nothing, as in Konsole. Ghostty 1.4.0 reports the keys still down
        as let go right before the lost focus, which looks like a tap until that report arrives."""
        press, release, lost = b'\x1b[57448;5u', b'\x1b[57448;5:3u\x1b[57442;1:3u', b'\x1b[O'
        for reads in ((release + lost,), (release, lost)):
            self.r = self.make()
            self.thread.reset_mock()
            self.start()
            self.key(press)
            for n, read in enumerate(reads):
                self.key(read, ms=2 if n else 100)
            self.key(b'', ms=300)
            self.assertEqual(self.opened(), [], reads)
        self.key(press)
        self.key(release, ms=100)
        self.key(b'', ms=50)
        self.assertEqual(self.opened(), ['tap'])

    def test_a_hold_in_ghostty_outlives_the_window_taking_the_focus(self):
        """Holding Right Ctrl in Ghostty records until the key is let go. Ghostty 1.4.0 reports the keys still down as
        let go right before it reports the focus lost to the dictation window."""
        press, release, lost = b'\x1b[57448;5u', b'\x1b[57448;5:3u\x1b[57442;1:3u', b'\x1b[O'
        for reads in ((release + lost,), (release, lost)):
            self.r = self.make()
            self.agent(CLAUDE_START.replace(b'\x1b[?1004h', b''))  # an agent that wants no focus reports itself
            self.r.user_input(KONSOLE_ANSWERS)
            self.r.user_input(b'\x1b[?31u')
            self.r.follow_service()
            self.assertIn(self.relay.FOCUS_ON, bytes(self.terminal))  # without them Ghostty says nothing about it
            self.r.to_agent.clear()
            self.key(press)
            self.key(b'', ms=250)
            self.assertEqual(self.opened()[-1], 'hold')
            window = self.r.dictation
            for n, read in enumerate(reads):
                self.key(read, ms=2 if n else 22)
            self.key(b'', ms=200)
            self.assertEqual(window.early, [], reads)
            self.assertNotIn(lost, bytes(self.r.to_agent))

    def test_a_hold_in_an_older_kitty_outlives_the_window_taking_the_focus(self):
        """kitty 0.32.2, as in Ubuntu 24.04, reports the focus lost to the dictation window first and the key still down
        as let go, twice, right after it. Recorded under GNOME 46."""
        lost, release = b'\x1b[O', b'\x1b[57448;1:3u'
        for reads in ((lost + release * 2,), (lost, release * 2), (lost + release, release)):
            self.r = self.make()
            self.start()
            self.key(KITTY_PRESS)
            self.key(b'', ms=250)
            window = self.r.dictation
            for n, read in enumerate(reads):
                self.key(read, ms=2 if n else 22)
            self.key(b'', ms=200)
            self.assertEqual(window.early, [], reads)
            self.key(b'\x1b[I' + release, ms=1000)  # a release it reports with the focus back counts
            self.key(b'', ms=100)
            self.assertEqual(window.early, [('rctrl_release', None)], reads)

    def test_the_f25_herdr_gives_a_program_without_the_protocol_never_reaches_it(self):
        self.agent(b'\x1b[?2004h')  # Aider asks for no protocol
        self.key(b'a\x1b[46;5~b\x1b[46;6~c')
        self.assertEqual(bytes(self.r.to_agent), b'abc')

    def test_widen_only_after_the_terminal_answered_the_agents_question(self):
        self.agent(CLAUDE_START)
        self.assertEqual(bytes(self.terminal), CLAUDE_START)
        self.r.user_input(KONSOLE_ANSWERS)
        self.assertEqual(bytes(self.terminal), CLAUDE_START + b'\x1b[=31;1u\x1b[?u')
        self.assertEqual(bytes(self.r.to_agent), KONSOLE_ANSWERS)

    def test_a_tap_opens_whisptastic_recording_hands_free(self):
        for terminal, (press, release) in RIGHT_CTRL_ALONE.items():
            self.thread.reset_mock()
            self.r = self.make()
            self.start()
            self.key(press)
            self.key(release, 120)
            self.key(b'', 50)
            self.assertEqual(self.opened(), ['tap'], terminal)
            self.assertEqual(bytes(self.r.to_agent), b'', terminal)

    def test_a_hold_records_until_right_ctrl_is_let_go(self):
        press, release = RIGHT_CTRL_ALONE['konsole']
        self.start()
        self.key(press)
        self.key(b'', 249)
        self.assertEqual(self.opened(), [])
        self.key(b'', 1)
        self.assertEqual(self.opened(), ['hold'])
        window = self.r.dictation
        self.key(release, 600)
        self.key(release, 10)  # a second release (repeated by the terminal) ends nothing more
        self.assertEqual(window.early, [('rctrl_release', None)])  # the window gets it as soon as it started

    def test_right_ctrl_with_another_key_opens_nothing(self):
        press, release = RIGHT_CTRL_ALONE['konsole']
        self.start()
        self.key(press + b'\x1b[99;5u\x1b[99;5:3u' + release)
        self.key(b'', 300)
        self.assertEqual(self.opened(), [])
        self.assertEqual(bytes(self.r.to_agent), b'\x1b[99;5u')

    def test_shift_then_right_ctrl_opens_nothing(self):
        for terminal, seq in (
                ('konsole', b'\x1b[57441;2u\x1b[57448;6u\x1b[57448;2:3u\x1b[57441;1:3u'),
                ('wezterm', b'\x1b[57441;1u\x1b[57448;2u\x1b[57448;6:3u\x1b[57441;2:3u')):
            self.thread.reset_mock()
            self.r = self.make()
            self.start()
            self.key(seq)
            self.key(b'', 300)
            self.assertEqual(self.opened(), [], terminal)

    def test_another_key_during_a_hold_pauses_without_transcribing(self):
        press, release = RIGHT_CTRL_ALONE['konsole']
        self.start()
        self.key(press)
        self.key(b'', 250)
        window = self.r.dictation
        self.key(b'\x1b[97;1;97u\x1b[97;1:3;97u', 300)
        self.key(release, 100)
        self.assertEqual(window.early, [('rctrl_pause', None)])
        self.assertEqual(bytes(self.r.to_agent), b'a')

    def test_the_left_ctrl_windows_makes_up_does_not_end_a_hold(self):
        """Windows Terminal 1.25, as recorded: the first hold after a start of WSL2 opened the window paused. Outside
        WSL2, and with a letter after it, Left Ctrl is another key as before."""
        made_up = (b'\x1b[57442;5:3u', b'\x1b[57442;5u')
        for wsl, letter, told in ((True, b'', []), (True, b'\x1b[99;5u', [('rctrl_pause', None)]),
                                  (False, b'', [('rctrl_pause', None)])):
            with self.subTest(wsl=wsl, letter=letter), patch.object(self.relay, 'is_wsl', return_value=wsl):
                self.r = self.make()
                self.start()
                self.key(b'\x1b[57448;5u')
                self.key(b'', 250)
                window = self.r.dictation
                self.key(made_up[0], 3030)
                self.key(made_up[1], 200)
                self.key(letter + b'\x1b[O', 210)
                self.assertEqual(window.early, told)

    def test_while_the_window_opens_the_terminal_passes_taps_and_esc_to_it(self):
        press, release = RIGHT_CTRL_ALONE['konsole']
        self.start()
        self.key(press)
        self.key(release, 80)
        self.key(b'', 50)
        window = self.r.dictation
        self.key(b'\x1b[27u\x1b[27;1:3u', 500)  # Konsole's Esc: pause
        self.key(press, 500)
        self.key(release, 90)  # a tap: as in the window, start or finish hands-free
        self.key(b'', 50)
        self.assertEqual(self.opened(), ['tap'])
        self.assertEqual(window.early, [('rctrl_pause', None), ('rctrl_tap', None)])
        self.assertEqual(bytes(self.r.to_agent), b'\x1b[27u')  # Esc also reaches the agent, in the form of its flag 1

    def test_focus_loss_ends_a_press_without_opening(self):
        press, release = RIGHT_CTRL_ALONE['konsole']
        self.start()
        self.key(press)
        self.key(b'\x1b[O', 100)
        self.key(release, 400)
        self.key(b'', 50)
        self.assertEqual(self.opened(), [])

    def test_the_dictation_key_still_opens_whisptastic_as_before(self):
        self.start()
        self.key(b'\x1b[57442;5u\x1b[57443;7u\x1b[118;7u\x1b[118;7:3u\x1b[57443;5:3u\x1b[57442;1:3u')  # Konsole's Ctrl+Alt+V
        self.assertEqual(self.opened(), [None])

    def test_switching_the_setting_off_gives_the_terminal_the_agents_flags_at_once(self):
        self.start()
        voice.SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        voice.SETTINGS.write_text('{"right_ctrl_dictation": false}')
        self.addCleanup(voice.SETTINGS.unlink, missing_ok=True)
        self.terminal.clear()
        self.key(b'\x1b[97;1;97u\x1b[97;1:3;97u')  # the next key the relay reads
        self.assertEqual(bytes(self.terminal), b'\x1b[=5;1u')
        voice.SETTINGS.write_text('{"right_ctrl_dictation": true, "ui_language": "de"}')
        self.key(b'b')  # the agent's form, as Konsole sends it with flags 5
        self.assertEqual(bytes(self.terminal), b'\x1b[=5;1u\x1b[=31;1u\x1b[?u')
        self.assertEqual(bytes(self.r.to_agent), b'ab')

    def test_a_terminal_without_the_protocol_gets_no_flags_from_the_relay(self):
        self.agent(CLAUDE_START)
        self.r.user_input(b'\x1b[?65;1;9c\x1b[?65;1;9c')  # VTE answers both DA1 questions, not the protocol's
        self.key(b'\x1b\x16')  # Ctrl+Alt+V
        self.assertEqual(bytes(self.terminal), CLAUDE_START)
        self.assertEqual(self.opened(), [None])

    def test_a_terminal_that_did_not_take_wide_goes_back_to_the_agents_flags(self):
        self.start(checked=b'\x1b[?5u')
        self.assertEqual(bytes(self.terminal), CLAUDE_START + b'\x1b[=31;1u\x1b[?u\x1b[=5;1u')
        self.key(b'\x1b[57448;5u')
        self.key(b'\x1b[57448;1:3u', 100)
        self.assertEqual(self.opened(), [])

    def test_flushed_held_legacy_key_cancels_right_ctrl_before_hold(self):
        # WezTerm under agent flags 0 sends Ctrl+X (0x18, held for Konsole SUPER_PREFIX) and raw Esc (0x1b, held for
        # ESCAPE_WAIT) as legacy bytes; flushing either after the wait must cancel a Right Ctrl press before hold.
        press, release = RIGHT_CTRL_ALONE['wezterm']
        voice.SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        voice.SETTINGS.write_text('{"dictation_key":"super+space"}')
        self.addCleanup(voice.SETTINGS.unlink, missing_ok=True)
        for held in (b'\x18', b'\x1b'):
            self.thread.reset_mock()
            self.r = self.make()
            self.start()
            self.key(press)
            self.key(held, 20)
            self.assertEqual(self.r.keys.held, held)
            self.now += self.relay.ESCAPE_WAIT + 0.01
            self.r.to_agent += self.r.keys.flush()
            self.r.gestures()
            self.key(b'', 250)
            self.key(release, 20)
            self.assertEqual(self.opened(), [], held)
            self.assertEqual(bytes(self.r.to_agent), held, held)

    def test_esc_in_non_kitty_terminal_does_not_send_rctrl_pause(self):
        self.agent(CLAUDE_START)
        self.r.user_input(b'\x1b[?65;1;9c\x1b[?65;1;9c')  # VTE: no Kitty protocol, flags.wide stays False
        self.key(b'\x1b\x16')  # Ctrl+Alt+V opens dictation
        self.assertEqual(self.opened(), [None])
        window = self.r.dictation
        self.key(b'\x1b', 50)
        self.now += self.relay.ESCAPE_WAIT + 0.01
        self.r.to_agent += self.r.keys.flush()
        self.r.check_escapes()
        self.assertEqual(window.early, [])


class HerdrBridgeTests(unittest.TestCase):
    """Asked for: Right Ctrl opens Whisptastic in WezTerm with Herdr. Herdr 0.9.5 drops the key, so the relay around
    Herdr renames it to F25, which Herdr passes on, and leaves every other byte as the terminal sent it."""

    def test_right_ctrl_reaches_herdr_as_f25_and_everything_else_unchanged(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        here = Path(__file__).resolve().parent
        log, marked = base / 'input', base / 'marked'
        program = base / 'herdr.py'
        program.write_text(f'''import os, tty
tty.setraw(0)
open({str(marked)!r}, 'w').write(os.environ.get('WHISPTASTIC_RELAY', 'unmarked'))
os.write(1, b'ready')
seen = b''
while not seen.endswith(b'q'):
    seen += os.read(0, 4096)
open({str(log)!r}, 'wb').write(seen)
raise SystemExit(7)
''')
        env = private_env(self, base)
        term = PtyTerminal(self, ['/usr/bin/python3', '-EsB', str(here / 'relay.py'), '--herdr', '--',
                                  '/usr/bin/python3', str(program)], env)
        self.assertTrue(term.read(b'ready'))
        press, release = RIGHT_CTRL_ALONE['wezterm']
        others = 'aü\x1b[97;5u\x1b[57442;5u\x1b[5~\x1b[118;7u'.encode()
        term.type(press, release, others, pause=0.2)
        term.type(b'\x1b', pause=0.2)  # a lone Esc is not kept waiting for a rest that never comes
        term.type(b'q')
        self.assertEqual(term.proc.wait(timeout=10), 7)
        self.assertEqual(log.read_bytes(), HERDR_TAP + others + b'\x1bq')
        # A Herdr server started from here passes its environment to every pane: marked as a relay session, plain
        # claude in a pane would start without its own relay.
        self.assertEqual(marked.read_text(), 'unmarked')

    def setUp(self):
        self.relay = relay
        self.now = 100.0

    def bridge(self):
        """HerdrKeys at a stopped clock."""
        clock = patch.object(self.relay.time, 'monotonic', side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        return self.relay.HerdrKeys()

    def test_a_right_ctrl_cut_off_by_the_end_of_a_read_still_becomes_f25(self):
        press, release = RIGHT_CTRL_ALONE['wezterm']
        for cut in range(1, len(press)):
            keys = self.relay.HerdrKeys()
            out = keys.feed(b'a' + press[:cut]) + keys.feed(press[cut:] + release + b'b')
            self.assertEqual(out, b'a' + HERDR_TAP + b'b', cut)

    def test_a_hold_reaches_herdr_after_its_time_and_ends_with_the_release(self):
        keys = self.bridge()
        press, release = RIGHT_CTRL_ALONE['konsole']
        self.assertEqual(keys.feed(press), b'')
        self.now = keys.deadline() - 0.001
        self.assertEqual(keys.flush(), b'')
        self.now = keys.deadline()
        self.assertEqual(self.now, 100.0 + hotkey.RIGHT_CTRL_HOLD_MS / 1000)
        self.assertEqual(keys.flush(), b'\x1b[57388;5u\x1b[57388;5:2u')
        self.assertIsNone(keys.deadline())
        self.assertEqual(keys.feed(release), b'\x1b[57388;5:3u')

    def test_in_kitty_herdr_gets_the_hold_or_tap_after_a_hold_released_in_the_window(self):
        """Asked for: in kitty every Right Ctrl hold or tap opens the dictation window, also with Herdr inside kitty,
        where the bridge around Herdr reads the keys."""
        keys = self.bridge()
        hold = self.relay.HERDR_PRESS + self.relay.HERDR_REPEAT
        keys.feed(KITTY_PRESS)
        self.now += 0.25
        self.assertEqual(keys.flush(), hold)
        keys.feed(b'\x1b[O')
        keys.feed(b'\x1b[I')
        self.assertEqual(keys.feed(KITTY_REPEAT), b'')
        self.now += 0.25
        self.assertEqual(keys.flush(), hold)
        keys.feed(b'\x1b[O')
        keys.feed(b'\x1b[I')
        self.assertEqual(keys.feed(KITTY_REPEAT), b'')
        self.now += 0.08
        self.assertEqual(keys.feed(KITTY_RELEASE), self.relay.HERDR_PRESS + self.relay.HERDR_RELEASE)

    def test_in_kitty_a_new_herdr_gets_the_first_hold_or_tap_after_a_missed_release(self):
        """Asked for: the first Right Ctrl hold or tap opens the dictation window even when an earlier program in the same
        kitty window never got a release; here Herdr is what was started anew."""
        keys = self.bridge()
        self.assertEqual(keys.feed(KITTY_REPEAT), b'')
        self.now += 0.25
        self.assertEqual(keys.flush(), self.relay.HERDR_PRESS + self.relay.HERDR_REPEAT)
        keys = self.relay.HerdrKeys()
        self.assertEqual(keys.feed(KITTY_REPEAT), b'')
        self.now += 0.08
        self.assertEqual(keys.feed(KITTY_RELEASE), self.relay.HERDR_PRESS + self.relay.HERDR_RELEASE)

    def test_one_repeat_after_right_ctrl_c_sends_herdr_no_f25(self):
        """Asked for: one modifier repeat after Right Ctrl+C requests no hands-free dictation, also through Herdr."""
        keys = self.bridge()
        sent = keys.feed(KITTY_PRESS)
        sent += keys.feed(b'\x1b[99;5u\x1b[99;5:3u')
        self.now += 0.1
        sent += keys.feed(KITTY_REPEAT)
        self.now += 0.02
        sent += keys.feed(KITTY_RELEASE)
        self.now += 1
        self.assertEqual(sent + keys.flush(), b'\x1b[99;5u\x1b[99;5:3u')

    def test_one_repeat_after_a_chord_that_began_with_another_modifier_sends_herdr_no_f25(self):
        """Asked for: one modifier repeat after a shortcut with Right Ctrl requests no dictation, also through Herdr."""
        for name, code, bit in (('shift', 57441, 1), ('alt', 57443, 2), ('super', 57444, 8)):
            for after in (0.1, 0.3):  # the key then goes up as a tap, or stays long enough for a hold
                keys = self.bridge()
                sent = keys.feed(b'\x1b[%d;%du\x1b[57448;%du' % (code, 1 + bit, 5 + bit))
                sent += keys.feed(b'\x1b[99;%du\x1b[99;%d:3u\x1b[%d;5:3u' % (5 + bit, 5 + bit, code))
                self.now += 0.1
                sent += keys.feed(KITTY_REPEAT)
                self.now += after
                sent += keys.flush() + keys.feed(KITTY_RELEASE)
                self.assertNotIn(b'\x1b[57388', sent, (name, after))
                keys.feed(KITTY_PRESS)  # the release ends the combination
                self.assertEqual(keys.feed(KITTY_RELEASE), HERDR_TAP, (name, after))

    def test_a_tap_counts_after_the_bridge_was_stopped_through_herdr(self):
        """A release can go unseen while the bridge is stopped, so the next press may arrive as a repeat."""
        clock = patch.object(self.relay.time, 'monotonic', side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        bridge = self.relay.KeyBridge(['/bin/true'])
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        bridge.master, bridge.pid = master, 999999999
        bridge.keys.feed(KITTY_PRESS)
        bridge.keys.feed(b'\x1b[122;5u')  # Right Ctrl+Z
        with patch.object(bridge, 'write_out'), patch.object(bridge, 'raw'), patch.object(bridge, 'restore'), \
                patch.object(bridge, 'send'), patch.object(self.relay.os, 'killpg'), \
                patch.object(self.relay.termios, 'tcgetattr'), patch.object(self.relay, 'window_size', return_value=None):
            bridge.suspend()
        sent = bridge.keys.feed(KITTY_REPEAT)
        self.now += 0.08
        self.assertEqual(sent + bridge.keys.feed(KITTY_RELEASE), HERDR_TAP)

    def test_one_repeat_after_right_ctrl_c_in_a_hold_sends_herdr_no_tap(self):
        """Asked for: a combination stays cancelled until Right Ctrl is let go, also once the hold has gone out."""
        for chord in ((b'\x1b[99;5u\x1b[99;5:3u',), (b'\x03',), (b'\x1b[99;', b'5u')):  # kitty, legacy, split read
            keys = self.bridge()
            keys.focus.agent_output(b'\x1b[?1004h')  # Herdr asks for focus reports
            keys.feed(KITTY_PRESS)
            self.now += 0.3
            keys.flush()  # the hold goes out
            for data in chord:
                keys.feed(data)
            self.now += 0.05
            sent = keys.feed(KITTY_REPEAT)
            self.now += 0.02
            sent += keys.feed(KITTY_RELEASE)
            self.now += 1
            self.assertEqual(sent + keys.flush(), b'', chord)

    def test_typing_after_a_hold_released_in_the_window_keeps_the_next_tap_through_herdr(self):
        """Kitty reports the press after a release seen by the window as a repeat; it still counts, also
        where no focus report says that the window took over."""
        for reports, typed in ((False, b'a'), (False, b'\x1b[99;5u\x1b[99;5:3u'),  # a letter, Left Ctrl+C
                               (True, b'a'), (True, b'\r'), (True, b'\t'), (True, b'\x7f'), (True, b'\x08'),
                               (True, b'\x1b[A'),  # asked for, but none arrives; without Ctrl it was no held key
                               (True, b'\x1b]11;rgb:0000/0000/0000\x07')):  # a terminal's answer, no key
            keys = self.bridge()
            if reports:
                keys.focus.agent_output(b'\x1b[?1004h')
            keys.feed(KITTY_PRESS)
            self.now += 0.3
            keys.flush()  # the hold goes out; its release goes to the window
            self.now += 2
            keys.feed(typed)
            self.now += 1
            sent = keys.feed(KITTY_REPEAT)
            self.now += 0.08
            sent += keys.feed(KITTY_RELEASE)
            self.assertEqual(sent, self.relay.HERDR_PRESS + self.relay.HERDR_RELEASE, (reports, typed))

    def test_a_repeat_after_a_combination_that_lost_the_focus_is_a_new_tap_through_herdr(self):
        """The release can go to the window that took the focus, so the next press may arrive as a repeat."""
        keys = self.bridge()
        keys.focus.agent_output(b'\x1b[?1004h')  # Herdr asks for focus reports
        keys.feed(KITTY_PRESS)
        keys.feed(b'\x1b[99;5u\x1b[99;5:3u')
        keys.feed(b'\x1b[O')
        self.now += 1
        keys.feed(b'\x1b[I')
        sent = keys.feed(KITTY_REPEAT)
        self.now += 0.08
        sent += keys.feed(KITTY_RELEASE)
        self.assertEqual(sent, self.relay.HERDR_PRESS + self.relay.HERDR_RELEASE)

    def test_a_ctrl_key_after_the_focus_left_a_hold_keeps_the_next_tap_through_herdr(self):
        """Once the focus left during a hold, a later Ctrl shortcut says nothing about Right Ctrl."""
        keys = self.bridge()
        keys.focus.agent_output(b'\x1b[?1004h')  # Herdr asks for focus reports
        keys.feed(KITTY_PRESS)
        self.now += 0.3
        keys.flush()  # the hold goes out
        keys.feed(b'\x1b[O')
        self.now += 2
        keys.feed(b'\x1b[I')
        keys.feed(b'\x1b[99;5u\x1b[99;5:3u')  # Left Ctrl+C
        self.now += 1
        sent = keys.feed(KITTY_REPEAT)
        self.now += 0.08
        sent += keys.feed(KITTY_RELEASE)
        self.assertEqual(sent, self.relay.HERDR_PRESS + self.relay.HERDR_RELEASE)

    def test_a_held_key_that_repeats_keeps_its_one_hold_through_herdr(self):
        """Asked for: in a terminal that repeats modifier keys, a held Right Ctrl stays one hold, released once."""
        keys = self.bridge()
        keys.feed(KITTY_PRESS)
        self.now += 0.25
        self.assertEqual(keys.flush(), self.relay.HERDR_PRESS + self.relay.HERDR_REPEAT)
        for _ in range(HELD_REPEATS):
            self.now += 0.033
            self.assertEqual(keys.feed(KITTY_REPEAT) + keys.flush(), b'')
        self.assertEqual(keys.feed(KITTY_RELEASE), self.relay.HERDR_RELEASE)

    def test_right_ctrl_with_another_key_sends_herdr_only_the_other_key(self):
        """1.17.0 sent F25 at every press. A pane without the kitty protocol, like a shell, got it before Ctrl+C."""
        for terminal, agent_flags, data, _ in RIGHT_CTRL_C:
            keys = self.bridge()
            sent = keys.feed(data)
            self.now += 1
            self.assertEqual(sent + keys.flush(), re.sub(rb'\x1b\[57448[0-9:;]*u', b'', data), (terminal, agent_flags))
        keys = self.bridge()
        self.assertEqual(keys.feed(b'\x1b[57448;6u\x1b[57448;2:3u'), b'')  # with Shift

    def test_another_key_during_a_hold_ends_it_without_a_dictation(self):
        keys = self.bridge()
        press, release = RIGHT_CTRL_ALONE['konsole']
        keys.feed(press)
        self.now += 1
        keys.flush()
        self.assertEqual(keys.feed(b'\x1b[99;5u'), b'\x1b[57388;6u\x1b[99;5u')
        self.assertEqual(keys.feed(release), b'')

    def test_split_kitty_colour_answers_do_not_pause_a_herdr_hold(self):
        recording = TerminalRecordingTests.FIXTURES / 'herdr-bridge.rec'
        stream = b''.join(ast.literal_eval(line.split(' ', 2)[2]) for line in recording.read_text().splitlines()
                          if ' term ' in line)
        # Two live holds saw these same palette bytes in different reads, cut inside colours 148 and 203.
        keys = self.bridge()
        for start, size, tail in ((26, 6884, b'\x1b]4;148;rgb'), (1578, 5304, b'\x1b]4;203;rgb:ffff/5f5f/5')):
            with self.subTest(tail=tail):
                burst = stream[start:start + size]
                self.assertTrue(burst[:4095].endswith(tail))
                self.assertEqual(keys.feed(KITTY_PRESS), b'')
                self.now = keys.deadline()
                self.assertEqual(keys.flush(), relay.HERDR_PRESS + relay.HERDR_REPEAT)
                sent = keys.feed(burst[:4095]) + keys.feed(burst[4095:])
                self.assertNotIn(relay.HERDR_OTHER, sent)
                self.assertEqual(sent, burst)
                self.assertEqual(keys.feed(KITTY_RELEASE), relay.HERDR_RELEASE)

    def test_each_reply_cut_preserves_a_tap_and_a_following_real_key(self):
        keys = self.bridge()
        for reply in (b'\x1b]11;rgb:0000/0000/0000\x07', b'\x1b]4;148;rgb:afaf/d7d7/0000\x1b\\',
                      b'\x1b[?62;1;4c', b'\x1b[12;34R', b'\x1bP>|WezTerm 20240203\x1b\\', b'\x1b_Gi=31;OK\x1b\\'):
            for cut in range(1, len(reply)):
                with self.subTest(reply=reply, cut=cut):
                    sent = keys.feed(KITTY_PRESS + reply[:cut]) + keys.feed(reply[cut:] + KITTY_RELEASE)
                    self.assertEqual(sent, reply + HERDR_TAP)
                    keys.feed(KITTY_PRESS)
                    self.now = keys.deadline()
                    self.assertEqual(keys.flush(), relay.HERDR_PRESS + relay.HERDR_REPEAT)
                    self.assertEqual(keys.feed(reply[:cut]) + keys.feed(reply[cut:]), reply)
                    self.assertEqual(keys.feed(b'\x03' + KITTY_RELEASE), relay.HERDR_OTHER + b'\x03')

    def test_mouse_answers_and_released_keys_leave_a_tap_a_tap(self):
        keys = self.bridge()
        press, release = RIGHT_CTRL_ALONE['konsole']
        other = b'\x1b[97;1:3u\x1b[<0;10;5M\x1b[?62;1;4c'
        self.assertEqual(keys.feed(press + other + release), other + HERDR_TAP)


class PtyTerminal:
    """The user's terminal around a program under test: what the program writes, and keys typed into it."""

    def __init__(self, test, argv, env):
        self.fd, slave = os.openpty()
        self.proc = subprocess.Popen(argv, env=env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        os.close(slave)
        self.seen = b''
        self.mark = 0  # read() looks for its marker after the last one found
        test.addCleanup(self.close)

    def read(self, until=None, seconds=3.0):
        """Output until `until` appears after the last marker found, or for `seconds`."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if until is not None and until in self.seen[self.mark:]:
                self.mark = self.seen.index(until, self.mark) + len(until)
                return True
            if select.select([self.fd], [], [], 0.05)[0]:
                try:
                    data = os.read(self.fd, 4096)
                except OSError:
                    data = b''
                if not data:
                    break
                self.seen += data
        return until is None

    def type(self, *keys, pause=0.05):
        for key in keys:
            os.write(self.fd, key)
            self.read(seconds=pause)

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        os.close(self.fd)


class RelayRightCtrlEndToEndTests(unittest.TestCase):
    """The real relay on a pseudo terminal that answers like Konsole 26.12, with Claude Code's start sequence: Right Ctrl
    alone opens Whisptastic (a stand-in that logs how it was started) recording at once, keys reach the agent in its own
    form, and on exit the terminal holds the agent's flags again. A terminal without the protocol, or the setting
    switched off, gets no flags from the relay and keeps Ctrl+Alt+V."""

    def session(self, settings=None):
        here = Path(__file__).resolve().parent
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        self.base = base
        (base / '.local/bin').mkdir(parents=True)
        if settings is not None:
            (base / '.config/whisptastic').mkdir(parents=True)
            (base / '.config/whisptastic/settings.json').write_text(json.dumps(settings))
        fake = base / '.local/bin/whisptastic'
        fake.write_text(f'''#!/bin/sh
printf '%s\\n' "$*" >> {str(base / 'argv.log')!r}
case "$*" in *--start-right-ctrl=hold*)
    while IFS= read -r line; do
        printf '%s\\n' "$line" >> {str(base / 'lines.log')!r}
        case "$line" in *rctrl_release*) break;; esac
    done;;
esac
cat >/dev/null &
printf '{{"version":1,"text":"Hallo Strg"}}'
''')
        fake.chmod(0o755)
        agent = base / 'agent.py'
        agent.write_text(f'''import os, sys, tty
sys.path.insert(0, {str(here)!r})
import bridge
tty.setraw(0)
os.write(1, {CLAUDE_START!r})
seen = b''
while not seen.endswith((b'\\x03', b'\\x1b[99;5u')):  # Ctrl+C ends it
    b = os.read(0, 1)
    if not b:
        break
    seen += b
    if b == b'\\x07':
        seen += b'[' + (bridge.take_pending() or b'NONE') + b']'
        open({str(base / 'taken')!r}, 'w').close()
os.write(1, b'\\x1b[<u')
open({str(base / 'agent.log')!r}, 'wb').write(seen)
''')
        return PtyTerminal(self, ['/usr/bin/python3', '-EsB', str(here / 'relay.py'), 'Codex', '--', '/usr/bin/python3',
                                  str(agent)], private_env(self, base))

    def finish(self, term):
        term.type(b'\x1b[57442;5u\x1b[99;5u\x1b[99;5:3u\x1b[57442;1:3u')  # Konsole's Ctrl+C with WIDE on
        term.read(seconds=1.5)
        self.assertEqual(term.proc.wait(timeout=10), 0)

    def wait_for(self, term, name, seconds=10.0):
        """Until the stand-ins have written the file, with the terminal's output read all along."""
        end = time.monotonic() + seconds
        while not (self.base / name).exists() and term.proc.poll() is None and time.monotonic() < end:
            term.read(seconds=0.02)
        self.assertTrue((self.base / name).exists(), term.seen)

    def test_a_tap_opens_whisptastic_recording_and_the_terminal_gets_the_agents_flags_back(self):
        term = self.session()
        self.assertTrue(term.read(b'\x1b[c\x1b[<u\x1b[>5u'))
        term.type(KONSOLE_ANSWERS)
        self.assertTrue(term.read(b'\x1b[=31;1u\x1b[?u'))  # WIDE on top of Claude Code's flags 5, asked back
        term.type(b'\x1b[?31u', b'\x1b[228::39;1;228u\x1b[228::39;1:3;228u',
                  b'\x1b[57442;5u\x1b[121::122;5u\x1b[121::122;5:3u\x1b[57442;1:3u')  # ä, Ctrl+Y
        term.type(b'\x1b[57448;5u', pause=0.1)
        term.type(b'\x1b[57448;1:3u')
        self.wait_for(term, 'taken')
        self.finish(term)
        self.assertEqual((self.base / 'argv.log').read_text(), '--host Codex --relay --start-right-ctrl=tap\n')
        # the terminal's answers to the agent's questions, never the one to the relay's
        self.assertEqual((self.base / 'agent.log').read_bytes(),
                         KONSOLE_ANSWERS + b'\xc3\xa4\x1b[121::122;5u\x07[Hallo Strg]\x1b[99;5u')
        alone, via = KittyTerminal(), KittyTerminal()
        alone.write(CLAUDE_START + b'\x1b[<u')
        via.write(term.seen)
        self.assertEqual(via.stacks, alone.stacks)  # the shell after it gets plain keys

    def test_a_hold_records_until_the_release_in_the_terminal(self):
        term = self.session()
        self.assertTrue(term.read(b'\x1b[c\x1b[<u\x1b[>5u'))
        term.type(KONSOLE_ANSWERS)
        self.assertTrue(term.read(b'\x1b[=31;1u\x1b[?u'))
        term.type(b'\x1b[?31u')
        term.type(b'\x1b[57448;5u')
        self.wait_for(term, 'argv.log')  # the window has started: held long enough to count as a hold
        term.type(b'\x1b[57448;1:3u')
        self.wait_for(term, 'taken')
        self.finish(term)
        self.assertEqual((self.base / 'argv.log').read_text(), '--host Codex --relay --start-right-ctrl=hold\n')
        self.assertEqual((self.base / 'lines.log').read_text(), '{"state": "rctrl_release"}\n')
        self.assertEqual((self.base / 'agent.log').read_bytes(), KONSOLE_ANSWERS + b'\x07[Hallo Strg]\x1b[99;5u')

    def test_without_the_protocol_or_with_the_setting_off_the_relay_changes_no_flags(self):
        # VTE answers DA1 only and sends keys the old way; Konsole sends them with Claude Code's flags 5
        for answers, settings, ctrl_alt_v, ctrl_c in (
                (b'\x1b[?65;1;9c\x1b[?65;1;9c', None, b'\x1b\x16', b'\x03'),
                (KONSOLE_ANSWERS, {'right_ctrl_dictation': False}, b'\x1b[118;7u', b'\x1b[99;5u')):
            with self.subTest(settings=settings):
                term = self.session(settings)
                self.assertTrue(term.read(b'\x1b[c\x1b[<u\x1b[>5u'))
                term.type(answers, pause=0.3)
                term.type(ctrl_alt_v)
                self.wait_for(term, 'taken')
                term.type(ctrl_c)
                term.read(seconds=1.5)
                self.assertEqual(term.proc.wait(timeout=10), 0)
                self.assertEqual(term.seen, CLAUDE_START + b'\x1b[<u')
                self.assertEqual((self.base / 'argv.log').read_text(), '--host Codex --relay\n')
                self.assertEqual((self.base / 'agent.log').read_bytes(), answers + b'\x07[Hallo Strg]' + ctrl_c)


class DictationEarlyLineTests(unittest.TestCase):
    """The relay may see the end of a Right Ctrl hold while the window still starts: the line waits and reaches the
    window first thing, so the hold never records on after it was let go."""

    def test_concurrent_send_and_close_keep_order_and_never_crash(self):
        import bridge
        import threading
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        (base / '.local/bin').mkdir(parents=True)
        fake = base / '.local/bin/whisptastic'
        fake.write_text(f'#!/bin/sh\ncat > {str(base / "lines.log")!r}\n')
        fake.chmod(0o755)
        window = bridge.Dictation()
        self.assertTrue(window.send(bridge.RelayState.RCTRL_PAUSE))
        real_write = bridge.os.write
        errors = []
        racer_entered = threading.Event()
        racer_done = threading.Event()
        second = None

        def racing_write(fd, data):
            nonlocal second
            if second is None and b'rctrl_pause' in data:
                # Main thread sends a second line and closes while start() is still flushing early lines.
                def racer():
                    racer_entered.set()
                    try:
                        window.send(bridge.RelayState.RCTRL_RELEASE)
                        window.drop_input()
                    except Exception as exc:  # noqa: BLE001
                        errors.append(exc)
                    finally:
                        racer_done.set()
                second = threading.Thread(target=racer)
                second.start()
                racer_entered.wait(timeout=2)
                self.assertFalse(racer_done.wait(timeout=0.05))  # racer must wait for start() to finish early flush
            return real_write(fd, data)

        with patch.dict(os.environ, {'HOME': str(base)}), patch.object(bridge.os, 'write', side_effect=racing_write):
            window.start('Claude Code', right_ctrl='hold')
        second.join(timeout=5)
        window.child.wait(timeout=10)
        window.child.stdout.close()
        self.assertEqual(errors, [])
        self.assertEqual((base / 'lines.log').read_text().splitlines(),
                         ['{"state": "rctrl_pause"}', '{"state": "rctrl_release"}'])


@needs_screen
class TerminalRightCtrlWindowTests(MockWindowTestCase):
    """The window that Right Ctrl in the terminal opened: it records as soon as it shows, a hold ends with the release
    (from the relay or as its own key), and Esc, another key or focus loss pause it without transcribing."""

    def setUp(self):
        super().setUp()
        record_in_window(self)
        self.w.args = SimpleNamespace(host='Claude Code', language='de', relay=True)
        self.w.relay_input = voice.RelayInput()
        read, self.relay_w = os.pipe()
        self.w.in_fd = read
        self.addCleanup(os.close, read)
        self.addCleanup(os.close, self.relay_w)

    def relay(self, state):
        """A line from the relay, read as the window reads its stdin."""
        os.write(self.relay_w, json.dumps({'state': state}).encode() + b'\n')
        self.assertTrue(self.w.read_relay())

    def opened(self, gesture):
        self.w.start_gesture = gesture
        self.w.show_now()

    def test_a_tap_records_at_once_and_the_next_tap_in_the_terminal_transcribes(self):
        self.opened('tap')
        self.w.audio.start.assert_called_once()
        self.assertEqual(self.w.state, voice.WindowState.RECORD)
        self.w.audio.segments = 1
        self.now += voice.ACTIVATION_GRACE
        self.relay('rctrl_tap')
        self.w.audio.transcribe.assert_called_once_with('de', voice.engine_options({}), ())
        self.assertEqual(self.w.state, voice.WindowState.TRANSCRIBE)

    def test_a_double_click_leaves_one_recording(self):
        """Asked for: double clicks never break a dictation. The second click comes before or right after the window."""
        for shown in (False, True):
            self.w.state, self.w.audio.segments = voice.WindowState.PAUSE, 0
            self.w.right_ctrl.reset_all()
            self.w.audio.start.reset_mock()
            self.w.start_gesture, self.w.shown_at = 'tap', None
            if shown:
                self.w.show_now()
                self.now += 0.2
            self.relay('rctrl_tap')
            if not shown:
                self.w.show_now()
            self.w.audio.start.assert_called_once()
            self.w.audio.stop.assert_not_called()
            self.assertEqual(self.w.state, voice.WindowState.RECORD, shown)

    def test_a_double_click_in_the_open_window_leaves_one_recording(self):
        """Asked for: double clicks. In a window that is open and ready, whatever starts the recording hands-free."""
        def key(value, code):
            self.w.press(None, value, code, 0)
            self.now += 0.05
            self.w.release(None, value, code, 0)

        starts = {'Right Ctrl': lambda: key(self.RCTRL, self.RCTRL_CODE),
                  'Right Ctrl in the terminal': lambda: self.relay('rctrl_tap'),
                  'Enter': lambda: key(voice.Gdk.KEY_Return, 36),
                  'Space': lambda: key(voice.Gdk.KEY_space, 65),
                  'button': self.w.click_record}
        self.w.show_now()
        for name, press in starts.items():
            with self.subTest(name):
                self.w.state, self.w.audio.segments = voice.WindowState.PAUSE, 0
                self.w.right_ctrl.reset_all()
                self.w.audio.reset_mock()
                self.now += 10
                press()
                self.now += 0.15
                press()
                self.w.audio.start.assert_called_once()
                self.w.audio.stop.assert_not_called()
                self.now += 1.0
                press()  # a press of its own still stops it
                self.w.audio.stop.assert_called_once()

    def test_a_tap_in_the_terminal_never_records_while_the_window_is_hidden(self):
        """The microphone only runs while the dictation window shows it; Settings opens in its place."""
        self.w.show_now()
        self.w.shown_at -= voice.ACTIVATION_GRACE
        self.w.window.get_visible.return_value = False
        self.relay('rctrl_tap')
        self.w.audio.start.assert_not_called()
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)
        self.w.window.get_visible.return_value = True  # Settings closed
        self.relay('rctrl_tap')
        self.w.audio.start.assert_called_once()

    def test_a_tap_records_at_once_and_the_next_tap_in_the_window_transcribes(self):
        self.opened('tap')
        self.w.audio.segments = 1
        self.now += voice.ACTIVATION_GRACE
        self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.w.audio.transcribe.assert_called_once_with('de', voice.engine_options({}), ())

    def test_a_hold_transcribes_once_on_the_release_the_relay_saw(self):
        self.opened('hold')
        self.w.audio.start.assert_called_once()
        self.w.audio.segments = 1
        self.relay('rctrl_release')
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)  # it came here too
        self.relay('rctrl_release')
        self.w.audio.stop.assert_called_once()
        self.w.audio.transcribe.assert_called_once_with('de', voice.engine_options({}), ())

    def test_a_hold_transcribes_once_on_the_release_in_the_window(self):
        self.opened('hold')
        self.w.audio.segments = 1
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.relay('rctrl_release')
        self.w.audio.transcribe.assert_called_once_with('de', voice.engine_options({}), ())

    @patch('voice.WSL', False)  # WSL2 keeps asking for a while: Wsl2SupportTests
    def test_a_hold_let_go_unseen_while_the_window_took_the_keyboard_counts_as_let_go(self):
        self.opened('hold')
        self.w.audio.segments = 1
        keyboard = self.w.window.get_display.return_value.get_default_seat.return_value.get_keyboard.return_value
        keyboard.get_modifier_state.return_value = voice.Gdk.ModifierType.CONTROL_MASK
        self.fire_timers()
        self.w.audio.transcribe.assert_not_called()  # still held
        self.w.focus_changed()  # the window got the keyboard (again)
        keyboard.get_modifier_state.return_value = voice.Gdk.ModifierType(0)
        self.fire_timers()
        self.w.audio.transcribe.assert_called_once_with('de', voice.engine_options({}), ())

    def test_let_go_or_esc_before_the_window_showed_records_nothing(self):
        for gesture, line in (('hold', 'rctrl_release'), ('tap', 'rctrl_pause')):
            self.w.start_gesture = gesture
            self.relay(line)
            self.w.show_now()
            self.w.audio.start.assert_not_called()
            self.assertEqual(self.w.state, voice.WindowState.PAUSE, (gesture, line))

    def test_queued_release_in_stdin_stops_start_before_mic_opens(self):
        self.w.start_gesture = 'hold'
        os.write(self.relay_w, json.dumps({'state': 'rctrl_release'}).encode() + b'\n')
        self.w.show_now()
        self.w.audio.start.assert_not_called()
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)

    def test_esc_in_window_during_long_terminal_hold_pauses_and_keeps_30s_guard(self):
        self.opened('hold')
        self.w.audio.segments = 1
        self.w.audio.size = int(31 * voice.RATE * 2)
        self.w.press(None, voice.Gdk.KEY_Escape, 9, 0)
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)
        self.assertTrue(self.w.close_pending())
        self.w.release(None, self.RCTRL, self.RCTRL_CODE, voice.Gdk.ModifierType.CONTROL_MASK)
        self.relay('rctrl_release')
        self.w.audio.transcribe.assert_not_called()

    def test_esc_another_key_or_focus_loss_pause_without_transcribing(self):
        def esc():
            self.relay('rctrl_pause')

        def other_key():
            self.w.press(None, voice.Gdk.KEY_c, 54, voice.Gdk.ModifierType.CONTROL_MASK)

        def focus_loss():
            self.w.window.is_active.return_value = False
            self.w.focus_changed()
        for gesture, stop in (('hold', esc), ('tap', esc), ('hold', other_key), ('hold', focus_loss),
                              ('tap', focus_loss)):
            self.w.audio.reset_mock()
            self.w.held.clear()
            self.w.window.is_active.return_value = True
            self.w.state = voice.WindowState.PAUSE
            self.w.audio.segments = 0
            self.opened(gesture)
            self.w.audio.segments = 1
            stop()
            self.w.audio.stop.assert_called_once()
            self.w.audio.transcribe.assert_not_called()
            self.assertEqual(self.w.state, voice.WindowState.PAUSE, (gesture, stop.__name__))

    def test_the_left_ctrl_windows_makes_up_does_not_end_a_hold(self):
        """As recorded in WSLg after a start of WSL2. The hold still ends with Right Ctrl, and outside WSL2 Left Ctrl
        pauses as before."""
        control = voice.Gdk.ModifierType.CONTROL_MASK
        for wsl in (True, False):
            with self.subTest(wsl=wsl), patch.object(voice, 'WSL', wsl):
                self.w.audio.reset_mock()
                self.w.held.clear()
                self.w.state, self.w.audio.segments = voice.WindowState.PAUSE, 0
                self.opened('hold')
                self.w.audio.segments = 1
                self.now += voice.ACTIVATION_GRACE + 0.1
                self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
                self.w.press(None, voice.Gdk.KEY_Control_L, 37, control)
                self.assertEqual(self.w.state, voice.WindowState.RECORD if wsl else voice.WindowState.PAUSE)
                self.w.release(None, self.RCTRL, self.RCTRL_CODE, control)
                self.assertEqual(self.w.audio.transcribe.called, wsl)

    def test_terminal_keys_after_the_handover_change_nothing(self):
        self.opened('tap')
        self.w.handed = True
        self.w.audio.segments = 1
        self.relay('rctrl_tap')
        self.relay('rctrl_pause')
        self.w.audio.stop.assert_not_called()

    def test_rctrl_pause_does_not_pause_space_recording(self):
        self.w.space_mode = 'tap'
        self.w.show_now()
        self.w.start_recording(None, voice.Gdk.KEY_space)
        self.w.audio.segments = 1
        self.relay('rctrl_pause')
        self.assertEqual(self.w.state, voice.WindowState.RECORD)
        self.w.audio.stop.assert_not_called()

    def test_with_right_ctrl_switched_off_the_window_waits_as_before(self):
        self.w.right_ctrl_enabled = False
        self.opened('tap')
        self.relay('rctrl_tap')
        self.w.audio.start.assert_not_called()

    def test_the_start_gesture_needs_the_relay(self):
        for argv in (['whisptastic', '--start-right-ctrl=tap'],
                     ['whisptastic', '--host', 'Claude Code', '--start-right-ctrl=hold']):
            with patch('sys.argv', argv), patch.object(voice, 'harden_process'):
                self.assertEqual(voice.main(), 2, argv)
        with patch('sys.argv', ['whisptastic', '--relay', '--host', 'Claude Code', '--start-right-ctrl=long']), \
                patch.object(voice, 'harden_process'), patch('sys.stderr', io.StringIO()), \
                self.assertRaises(SystemExit):
            voice.main()

    def test_non_layered_startup_with_agent_gone_does_not_enter_loop(self):
        """Non-layered show_now() runs before loop.run(), so an early agent_gone must skip loop.run()."""
        self.w.layered = False
        self.w.open_check = False
        self.w.start_gesture = 'hold'
        self.w.close_audio = Mock()
        self.w.keep_copy = Mock()
        self.w.result_due = Mock(return_value=False)
        self.w.terminate = Mock()
        os.write(self.relay_w, json.dumps({'state': 'agent_gone'}).encode() + b'\n')
        devnull = os.open(os.devnull, os.O_RDONLY)
        self.addCleanup(os.close, devnull)
        with patch('voice.runtime_dir', return_value=Path('/run/test')), \
                patch('voice.lock_runtime', return_value=devnull), \
                patch('voice.Audio', return_value=self.w.audio), \
                patch('voice.add_unix_signal'), \
                patch('voice.os.close') as close_fd:
            rc = voice.VoiceWindow.run(self.w)
        self.assertEqual(rc, 1)
        self.assertEqual(self.w.state, voice.WindowState.CLOSED)
        self.w.loop.run.assert_not_called()
        self.w.window.destroy.assert_called_once()
        close_fd.assert_called_once_with(devnull)

    def test_empty_pause_with_held_space_or_enter_closes_when_agent_ends(self):
        """An empty PAUSE window with Space or Enter held down cannot start or transcribe on release."""
        for key, code in ((voice.Gdk.KEY_space, 65), (voice.Gdk.KEY_Return, 36)):
            with self.subTest(key=key):
                self.doCleanups()
                self.setUp()
                self.w.again_button = Mock()
                self.w.show_now()
                self.w.start_recording(None, key)
                self.now += voice.ACTIVATION_GRACE
                self.w.press(None, key, code, 0)
                self.assertEqual(self.w.state, voice.WindowState.PAUSE)
                self.assertIsNotNone(self.w.pending_action)
                self.relay('agent_gone')
                self.assertEqual(self.w.state, voice.WindowState.CLOSED)

    def test_recorder_error_with_held_space_closes_on_agent_gone(self):
        """A recorder error with 0 audio closes on agent_gone even while Space is still held."""
        self.w.show_now()
        self.w.start_recording(None, voice.Gdk.KEY_space)
        self.now += voice.ACTIVATION_GRACE
        self.w.audio.stop.side_effect = voice.VoiceError('error.recorder_ended')
        self.w.audio.keep.return_value = False
        self.w.close_audio = lambda: setattr(self.w, 'audio', None)
        self.w.release_lock = Mock()
        self.w.press(None, voice.Gdk.KEY_space, 65, 0)
        self.assertEqual(self.w.state, voice.WindowState.ERROR)
        self.relay('agent_gone')
        self.assertEqual(self.w.state, voice.WindowState.CLOSED)
        self.assertNotIn(call(voice.t('detail.agent_gone', agent='Claude Code')),
                         self.w.detail.set_text.call_args_list)

    def test_empty_recording_stopped_after_agent_gone_closes_window(self):
        """Stopping an empty recording after the agent already ended closes the window instead of pausing."""
        for stop in ('space', 'enter', 'hold'):
            with self.subTest(stop=stop):
                self.doCleanups()
                self.setUp()
                self.w.again_button = Mock()
                self.w.show_now()
                if stop == 'hold':
                    self.now += voice.ACTIVATION_GRACE
                    self.w.press(None, self.RCTRL, self.RCTRL_CODE, 0)
                    self.now += voice.RIGHT_CTRL_HOLD_SECONDS + 0.05
                    self.w.right_ctrl.hold_started = True
                    self.w.start_recording(self.RCTRL_CODE, self.RCTRL)
                    self.relay('agent_gone')
                    self.assertEqual(self.w.state, voice.WindowState.RECORD)
                    self.w.release(None, self.RCTRL, self.RCTRL_CODE, 0)
                else:
                    key = voice.Gdk.KEY_space if stop == 'space' else voice.Gdk.KEY_Return
                    code = 65 if stop == 'space' else 36
                    self.w.start_recording(None, key)
                    self.relay('agent_gone')
                    self.assertEqual(self.w.state, voice.WindowState.RECORD)
                    self.now += voice.ACTIVATION_GRACE
                    self.w.press(None, key, code, 0)
                self.assertEqual(self.w.state, voice.WindowState.CLOSED)

    def test_reset_after_agent_gone_keeps_window_open_when_next_take_is_empty(self):
        """A user who discarded a take after agent_gone is actively using the window, so an empty pause stays open."""
        self.w.again_button = Mock()
        self.w.runtime = Path('/run/test')
        self.w.release_lock()
        self.w.show_now()
        self.w.start_recording(None, voice.Gdk.KEY_space)
        self.w.audio.size = int(voice.RATE * 2)
        self.w.audio.segments = 1
        self.now += voice.ACTIVATION_GRACE
        self.w.press(None, voice.Gdk.KEY_space, 65, 0)
        self.w.release(None, voice.Gdk.KEY_space, 65, 0)
        self.relay('agent_gone')
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)
        fresh_audio = Mock(size=0, segments=0, size_since_start=0)
        fresh_audio.stop.return_value = False
        devnull = os.open(os.devnull, os.O_RDONLY)
        with patch('voice.Audio', return_value=fresh_audio), \
                patch('voice.lock_runtime', return_value=devnull), \
                patch('voice.os.close'):
            self.w.reset()
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)
        self.w.start_recording(None, voice.Gdk.KEY_space)
        self.now += voice.ACTIVATION_GRACE
        self.w.press(None, voice.Gdk.KEY_space, 65, 0)
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)

    def test_reset_during_recording_after_agent_gone_keeps_window_open_when_next_take_is_empty(self):
        """Discarding a recording that was running when agent_gone arrived clears ended_during_record in reset()."""
        self.w.again_button = Mock()
        self.w.runtime = Path('/run/test')
        self.w.release_lock()
        self.w.show_now()
        self.w.start_recording(None, voice.Gdk.KEY_space)
        self.relay('agent_gone')
        self.assertEqual(self.w.state, voice.WindowState.RECORD)
        fresh_audio = Mock(size=0, segments=0, size_since_start=0)
        fresh_audio.stop.return_value = False
        devnull = os.open(os.devnull, os.O_RDONLY)
        with patch('voice.Audio', return_value=fresh_audio), \
                patch('voice.lock_runtime', return_value=devnull), \
                patch('voice.os.close'):
            self.w.reset()
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)
        self.w.start_recording(None, voice.Gdk.KEY_space)
        self.now += voice.ACTIVATION_GRACE
        self.w.press(None, voice.Gdk.KEY_space, 65, 0)
        self.assertEqual(self.w.state, voice.WindowState.PAUSE)


class RightCtrlKeyTestTests(unittest.TestCase):
    """whisptastic --key-test also checks Right Ctrl alone: whether the key and its release reach programs in this
    terminal, and an honest word on the multiplexer that keeps them."""

    def test_right_ctrl_and_its_release_in_each_terminals_form(self):
        import keytest
        for terminal, (press, release) in [*RIGHT_CTRL_ALONE.items(), ('herdr', RIGHT_CTRL_FROM_HERDR)]:
            self.assertEqual(keytest.right_ctrl_events(press + release), ['press', 'release'], terminal)

    def test_other_keys_quit_or_count_as_another_key(self):
        import keytest
        for data, want in ((b'\x1b[57442;5u\x1b[57442;1:3u', []),  # Konsole's left Ctrl alone: nothing to report
                           (b'\x1b[57448;6u\x1b[57448;2:3u', ['other', 'release']),  # Shift+Right Ctrl: not solo
                           (b'\x1b[97;5u', ['other']),  # Ctrl+A as Konsole sent it during the test
                           (b'a', ['other']),  # a terminal that sends text the old way
                           (b'\x1b[57448;5u\x1b[99;5u', ['press', 'quit']),  # Right Ctrl+C ends the test
                           (b'\x1b[57448;1u\x03\x1b[99;5:3u', ['press', 'quit']),  # WezTerm Right Ctrl+C
                           (b'q\x1b[113;1:3u', ['quit']),  # WezTerm q with release
                           (b'q', ['quit']), (b'\x1b[27u', ['quit'])):
            self.assertEqual(keytest.right_ctrl_events(data), want, data)

    def test_advice_for_every_outcome_and_multiplexer_in_both_languages(self):
        import keytest
        muxes = [name for name, _ in keytest.MULTIPLEXERS]
        for lang in i18n.LANGUAGES:
            i18n.set_language(lang)
            try:
                fixed = keytest.label('ctrl+alt+v')
                for outcome in keytest.RightCtrlOutcome:
                    lines = keytest.right_ctrl_advice(outcome, muxes)
                    self.assertTrue(lines and all(line.strip() for line in lines), (lang, outcome))
                    told = outcome in ('nothing', 'no_release')
                    want = 1 + len(muxes) if told else 2 if outcome == 'no_focus' else 1  # tmux has an option for it
                    self.assertEqual(len(lines), want, (lang, outcome))
                    if outcome in ('nothing', 'no_release', 'no_protocol', 'no_service', 'service_nothing', 'no_focus'):
                        self.assertIn(fixed, lines[0], (lang, outcome))
                herdr, *others = keytest.right_ctrl_advice('nothing', muxes)[1:]
                self.assertIn('Herdr', herdr)
                install = f'sudo {Path(keytest.__file__).resolve().parent}/right-ctrl-service install'
                self.assertIn(install, herdr)
                self.assertIn(install, keytest.right_ctrl_advice('no_service', [])[0])
                for mux, line in zip(muxes[1:], others):
                    self.assertIn(keytest.t(f'keytest.name.{mux}'), line)
            finally:
                i18n.set_language('de')

    def test_interactive_right_ctrl_part_on_a_pseudo_terminal(self):
        """The real test program after the dictation key: Right Ctrl and its release arrive (Konsole, WezTerm), only the
        press, nothing (also inside Herdr), no protocol, the setting off, and Right Ctrl+C to quit."""
        here = Path(__file__).resolve().parent
        script = f"""import sys
sys.path.insert(0, {str(here)!r})
import keyservice, keytest, hotkey
hotkey.desktop_owner = lambda name: None
keyservice.SOCKET = '/nonexistent'
keytest.KEY_WAIT = 1.5
keytest.RELEASE_WAIT = 0.5
sys.exit(keytest.main())
"""
        konsole, wezterm = RIGHT_CTRL_ALONE['konsole'], RIGHT_CTRL_ALONE['wezterm']
        protocol, da1_only = b'\x1b[?0u\x1b[?62;1;4c', b'\x1b[?65;1;9c'
        for name, settings, env, answer, keys, want in (
                ('konsole', {}, {}, protocol, konsole[0] + konsole[1], b'Right Ctrl works here.'),
                ('wezterm', {}, {}, protocol, wezterm[0] + wezterm[1], b'Right Ctrl works here.'),
                ('press only', {}, {}, protocol, konsole[0], b'Right Ctrl does not work here.'),
                ('nothing in herdr', {}, {'HERDR_ENV': '1'}, protocol, b'', b'whisptastic-agent herdr'),
                ('no protocol', {}, {}, da1_only, b'', b'/right-ctrl-service install'),
                ('no protocol over ssh', {}, {'SSH_CONNECTION': 'x'}, da1_only, b'', b'Right Ctrl does not work here.'),
                ('switched off', {'right_ctrl_dictation': False}, {}, None, b'', b'Right Ctrl is switched off in Settings.'),
                ('right ctrl+c', {}, {}, protocol, konsole[0] + b'\x1b[99;5u', b'Test ended.')):
            with self.subTest(name):
                base = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, base)
                (base / '.config/whisptastic').mkdir(parents=True)
                (base / '.config/whisptastic/settings.json').write_text(json.dumps({'ui_language': 'en', **settings}))
                term = PtyTerminal(self, ['/usr/bin/python3', '-EsB', '-c', script],
                                   {'HOME': str(base), 'PATH': '/usr/bin', 'TERM': 'xterm-256color',
                                    'NO_COLOR': '1', 'KONSOLE_VERSION': '261200', **env})
                self.assertTrue(term.read(b'\x1b[?u\x1b[c'))
                term.type(protocol)
                self.assertTrue(term.read(b'Space'))
                term.type(b'\x1b[32;5u')  # the dictation key arrives: on to Right Ctrl
                if answer is not None:
                    self.assertTrue(term.read(b'\x1b[?u\x1b[c'))
                    term.type(answer)
                    if answer == protocol:
                        self.assertTrue(term.read(b'\x1b[>11uTap [Right Ctrl] once'))
                    if keys:
                        term.type(keys)
                term.read(seconds=3.0)
                self.assertEqual(term.proc.wait(timeout=10), 0)  # the dictation key's result
                self.assertIn(want.replace(b'Right Ctrl', b'[Right Ctrl]'), term.seen)
                self.assertEqual(term.seen.count(b'\x1b[<u'), term.seen.count(b'\x1b[>'))  # off again when on


RIGHT_CTRL_KEY, C_KEY, LEFT_CTRL_KEY = 97, 46, 29  # Linux key codes
VTE_ANSWERS = b'\x1b[?65;1;9c\x1b[?65;1;9c'  # GNOME Terminal 3.60 to both DA1 questions, nothing to the protocol's


class TerminalRecordingTests(unittest.TestCase):
    """Asked for: behaviour stays the same in every terminal, and a broken adapter fails only its own recording. Each
    file of tests/fixtures/terminals is what one terminal sent in a real run, with its times, and what came of it; the
    replay runs it through the whole relay. Lines: seconds, then
    start ENV (the relay starts), app BYTES (its program writes), term BYTES (the terminal sends), svc EVENT CLIENTS
    (the Right Ctrl service's keyboard), x here|elsewhere (does the X server see a focused window), open tap|hold|open,
    window STATE, closed (what the relay did to the dictation window). '- got BYTES' is all the program got."""

    FIXTURES = Path(__file__).resolve().parent / 'tests/fixtures/terminals'
    # what each adapter is there for; foot.rec follows the protocol and needs only the default
    OWN = {'KittyAdapter': {'kitty', 'herdr-bridge'},  # 49645c6, d271d01, 389c26a; Herdr inside kitty gets the repeats too
           'GhosttyAdapter': {'ghostty'},  # 10c3478, 3d0d2de
           'HerdrAdapter': {'herdr'},  # a2ba1f9
           'ZellijAdapter': {'zellij'},  # 10c3478
           'XtermAdapter': {'xterm'},  # 10c3478
           'TmuxAdapter': {'tmux-off'}}
    # ScreenAdapter has none: screen 5.0.4 never answers the focus question, so its bytes are the same without the
    # adapter. RelayServiceTests covers it with a terminal that does answer.

    def setUp(self):
        self.stand_in = ServiceStandIn(self)
        self.service = self.stand_in.run(self)
        RelayRightCtrlTests.setUp(self)
        self.x_elsewhere = False
        for name, value in (('xwayland_focus_elsewhere', lambda: self.x_elsewhere),
                            # tmux's own option is asked of the tmux of the recording, which is gone
                            ('tmux_reports_focus', lambda: self.tmux_option)):
            p = patch.object(self.relay, name, value)
            p.start()
            self.addCleanup(p.stop)

    make_pty, agent, opened, close_dictation = (RelayRightCtrlTests.make, RelayRightCtrlTests.agent, RelayRightCtrlTests.opened,
                                              RelayRightCtrlTests.close_dictation)
    key_events = ((RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0))

    def make(self):
        return self.make_pty()

    def start(self, env, bridge):
        for name in ('TERM', 'TERM_PROGRAM', 'KITTY_WINDOW_ID', 'WAYLAND_DISPLAY', 'DISPLAY', 'XTERM_VERSION', 'ZELLIJ',
                     'TMUX', 'STY', 'HERDR_ENV'):
            os.environ.pop(name, None)
        os.environ.update(env)
        r = self.make()
        if bridge:
            r.__class__, r.keys, r.host = self.relay.KeyBridge, self.relay.HerdrKeys(), 'Herdr'
        self.addCleanup(r.service.close)
        return r

    def tick(self):
        """One round of Relay.loop without the reads."""
        r = self.r
        r.follow_service()
        self.stand_in.settle()
        if r.service.sock is not None:
            r.from_service()
        r.gestures()
        r.check_hold()
        r.check_escapes()

    def advance(self, to):
        """Time passes: whatever the relay waits for comes due on the way."""
        while True:
            r = self.r
            due = min((d for d in (r.keys.deadline(), r.rctrl_due()) if d is not None and d <= to), default=None)
            if due is None:
                break
            self.now = max(self.now, due)
            if r.keys.deadline() is not None and self.now >= r.keys.deadline():
                r.to_agent += r.keys.flush()
            self.tick()
        self.now = to

    def replay(self, name):
        """(what the run did, what the relay did now): two lists to compare."""
        bridge = name == 'herdr-bridge'
        lines = (self.FIXTURES / f'{name}.rec').read_text().splitlines()
        lines = [line for line in lines if not line.startswith('#')]
        self.tmux_option = name == 'tmux-on'
        self.x_elsewhere = False
        self.thread.reset_mock()
        base, self.r, expected, did, got, sent = self.now + 100, None, [], [], None, bytearray()
        opened, told = 0, 0

        def observe():
            nonlocal opened, told
            for mode in self.opened()[opened:]:
                did.append(f'open {mode or "open"}')
                opened += 1
            if self.r.dictation is not None:
                for state, _ in self.r.dictation.early[told:]:
                    did.append(f'window {state}')
                    told += 1
            sent.extend(self.r.to_agent)
            self.r.to_agent.clear()

        for line in lines:
            if line.startswith('- got '):
                got = ast.literal_eval(line[6:])
                continue
            seconds, kind, value = (line.split(' ', 2) + [''])[:3]
            if kind == 'start':
                if self.r is not None:
                    self.r.service.close()
                    self.stand_in.settle()
                self.r = self.start(dict(pair.split('=', 1) for pair in value.split(' ')), bridge)
                continue
            self.advance(base + float(seconds))
            observe()
            if kind == 'app':
                self.agent(ast.literal_eval(value))
                self.r.follow_right_ctrl()
            elif kind == 'term':
                self.r.user_input(ast.literal_eval(value))
            elif kind == 'x':
                self.x_elsewhere = value == 'elsewhere'
            elif kind == 'svc':
                self.tick()
                what, clients = value.split(' ')
                expected.append(f'svc {what} {clients}')
                did.append(f'svc {what} {len(self.service.clients)}')
                if what != 'count':
                    self.stand_in.key(*self.key_events[{'tap': slice(None), 'press': slice(1),
                                                        'release': slice(1, None)}[what]])
                    self.stand_in.settle()
            elif kind == 'closed':
                if self.r.dictation is not None:
                    self.close_dictation()
                    told = 0
                expected.append('closed')
                did.append('closed')
                continue
            else:
                expected.append(f'{kind} {value}')
                continue
            self.tick()
            observe()
        self.advance(self.now + 1)
        observe()
        self.r.service.close()  # the next recording's service counts only its own relay
        self.stand_in.settle()
        if got is not None:
            if bridge:
                # The recorded bridge inserted Shift+F25 before the read cut inside colour 242. The fixed
                # bridge must reproduce every other byte, including the entire palette and the next hold.
                pause = b'\x1b[57388;6u'
                self.assertEqual(got.count(pause), 1)
                self.assertIn(pause + b'\x1b]4;96;rgb:', got)
                got = got.replace(pause, b'', 1)
            expected.append(got)
            did.append(bytes(sent))
        # the two are written down in the order of the run; a window that started a moment later in the run than in
        # the replay is the same behaviour
        def split(entries):
            return ([e for e in entries if isinstance(e, str) and e.startswith(('open', 'window'))],
                    [e for e in entries if isinstance(e, str) and e.startswith('svc')],
                    [e for e in entries if isinstance(e, bytes)])
        if bridge:  # around Herdr no window opens: only what Herdr gets counts
            return expected[-1:], did[-1:]
        return split(expected), split(did)

    def test_every_recording_replays_as_it_ran(self):
        names = sorted(path.stem for path in self.FIXTURES.glob('*.rec'))
        self.assertEqual(names, ['foot', 'ghostty', 'herdr', 'herdr-bridge', 'kitty', 'screen', 'tmux-off', 'tmux-on',
                                 'xterm', 'zellij'])
        for name in names:
            with self.subTest(name):
                self.assertEqual(*reversed(self.replay(name)))

    def test_a_broken_adapter_fails_only_its_own_recordings(self):
        names = sorted(path.stem for path in self.FIXTURES.glob('*.rec'))
        for adapter, own in self.OWN.items():
            with self.subTest(adapter), patch.object(self.relay, adapter, self.relay.Adapter):
                failed = set()
                for name in names:
                    was, now = self.replay(name)
                    if was != now:
                        failed.add(name)
                self.assertEqual(failed, own)


class ServiceStandIn:
    """The real Right Ctrl service on a socket of its own, with one keyboard that is a pipe: no test ever opens the
    user's keyboard."""

    def __init__(self, test):
        import keyservice
        self.module = keyservice
        self.base = Path(tempfile.mkdtemp())
        test.addCleanup(shutil.rmtree, self.base)
        self.devices, descriptions = self.base / 'input', self.base / 'class'
        self.devices.mkdir()
        # the key bitmaps of a keyboard and a mouse, as the kernel writes them
        for name, keys in (('event0', '402000000 3803078f800d001 feffffdfffefffff fffffffffffffffe'),
                           ('event1', '1f0000 0 0 0 0')):
            (descriptions / name / 'device/capabilities').mkdir(parents=True)
            (descriptions / name / 'device/capabilities/key').write_text(keys + '\n')
            os.mkfifo(self.devices / name)
        self.keyboard = os.open(self.devices / 'event0', os.O_RDWR | os.O_NONBLOCK)
        test.addCleanup(os.close, self.keyboard)
        self.service = None
        self.uid = os.getuid()
        self.path = str(self.base / 'socket')
        self.values = {'SOCKET': self.path, 'DEVICES': self.devices, 'DESCRIPTIONS': descriptions,
                       'keys_down': lambda fd: [], 'active_uid': lambda: self.uid, 'remote': lambda: False}
        for name, value in self.values.items():
            p = patch.object(keyservice, name, value)
            p.start()
            test.addCleanup(p.stop)

    def run(self, test):
        """In this process: step() by hand."""
        self.service = self.module.Service(self.path)
        self.service.listen()
        test.addCleanup(self.service.listener.close)
        test.addCleanup(lambda: [self.service.drop(client) for client in list(self.service.clients)])
        test.addCleanup(lambda: [self.service.close(name) for name in list(self.service.keyboards)])
        return self.service

    def script(self, then):
        """Python source that makes the same replacements in another process, then does `then`."""
        here = str(Path(__file__).resolve().parent)
        return (f'import os, sys\nfrom pathlib import Path\nsys.path.insert(0, {here!r})\nimport keyservice\n'
                f'keyservice.SOCKET = {self.path!r}\nkeyservice.DEVICES = Path({str(self.devices)!r})\n'
                f'keyservice.DESCRIPTIONS = Path({str(self.base / "class")!r})\nkeyservice.keys_down = lambda fd: []\n'
                f'keyservice.active_uid = os.getuid\nkeyservice.remote = lambda: False\n{then}\n')

    def start(self, test):
        """In a process of its own, for a relay on a pseudo terminal."""
        proc = subprocess.Popen(['/usr/bin/python3', '-EsB', '-c',
                                 self.script('keyservice.Service(keyservice.SOCKET).serve()')])
        test.addCleanup(proc.wait)
        test.addCleanup(proc.kill)
        end = time.monotonic() + 10
        while not os.path.exists(self.path) and time.monotonic() < end:
            time.sleep(0.02)

    def settle(self):
        """step() in this process as long as there is something to do: without that it would wait for more."""
        service = self.service
        while select.select([service.listener, *service.clients, *service.keyboards.values()], [], [], 0)[0]:
            service.step()

    def key(self, *events):
        """(code, value) on the keyboard: 1 pressed, 0 let go, 2 repeated."""
        if self.service is not None and not self.service.keyboards:
            return  # unlike a keyboard, a pipe would keep them for the next one who opens it
        os.write(self.keyboard, b''.join(self.module.EVENT.pack(0, 0, 1, code, value) + self.module.EVENT.pack(0, 0, 0, 0, 0)
                                         for code, value in events))


class RightCtrlServiceTests(unittest.TestCase):
    """The service itself: Right Ctrl alone and "another key" leave it, nothing else, and only to the user at the
    screen."""

    def setUp(self):
        self.stand_in = ServiceStandIn(self)
        self.module = self.stand_in.module
        self.service = self.stand_in.run(self)

    def connect(self):
        client = self.module.Client()
        self.addCleanup(client.close)
        client.connect()
        self.stand_in.settle()
        return client

    def said(self, client, *events):
        self.stand_in.key(*events)
        self.stand_in.settle()
        return client.read()

    def test_a_user_who_left_the_screen_cannot_keep_every_place(self):
        """The fault: after a user switch the earlier user's relays held all places, and the user at the screen got no
        Right Ctrl."""
        with patch.object(self.module, 'MAX_CLIENTS', 2):
            self.connect()
            self.connect()
            for client in list(self.service.clients):
                self.service.clients[client] = os.getuid() + 1  # as if another user had opened it
            mine = self.connect()
            self.assertEqual(mine.read(), b'')
            self.assertEqual(self.said(mine, (RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0)), b'PR')

    def test_a_tap_and_a_combination(self):
        client = self.connect()
        self.assertEqual(self.said(client, (RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0)), b'PR')
        self.assertEqual(self.said(client, (RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 2), (C_KEY, 1), (C_KEY, 0), (C_KEY, 1),
                                   (C_KEY, 0), (RIGHT_CTRL_KEY, 0)), b'PKR')

    def test_other_keys_are_never_mentioned(self):
        client = self.connect()
        everything = [(code, value) for code in range(1, 249) if code != RIGHT_CTRL_KEY for value in (1, 2, 0)]
        self.stand_in.key(*everything)
        self.stand_in.settle()
        self.assertEqual(client.read(), b'')
        self.assertEqual(self.said(client, (RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0)), b'PR')

    def test_right_ctrl_pressed_after_another_key_is_no_press_alone(self):
        client = self.connect()
        self.assertEqual(self.said(client, (LEFT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0),
                                   (LEFT_CTRL_KEY, 0)), b'')

    def test_keys_held_on_two_keyboards_count_together(self):
        keys = self.module.RightCtrl()
        self.assertEqual(keys.key('a', C_KEY, 1) + keys.key('b', RIGHT_CTRL_KEY, 1) + keys.key('b', RIGHT_CTRL_KEY, 0), b'')
        keys.key('a', C_KEY, 0)
        self.assertEqual(keys.key('b', RIGHT_CTRL_KEY, 1) + keys.key('a', RIGHT_CTRL_KEY, 1), b'P')
        self.assertEqual(keys.key('b', RIGHT_CTRL_KEY, 0), b'')
        self.assertEqual(keys.key('a', RIGHT_CTRL_KEY, 0), b'R')

    def virtual_keyboard(self, name):
        """One made through /dev/uinput, as /sys describes it. Returns what presses its keys."""
        base = self.stand_in.base
        device = base / 'devices/virtual/input/input7' / name
        (device / 'device/capabilities').mkdir(parents=True)
        shutil.copy(base / 'class/event0/device/capabilities/key', device / 'device/capabilities/key')
        (base / 'class' / name).symlink_to(device)
        os.mkfifo(self.stand_in.devices / name)
        fd = os.open(self.stand_in.devices / name, os.O_RDWR | os.O_NONBLOCK)
        self.addCleanup(os.close, fd)

        def press(*events):
            os.write(fd, b''.join(self.module.EVENT.pack(0, 0, 1, code, value) for code, value in events))
            self.stand_in.settle()
        return press

    def test_a_virtual_right_ctrl_says_nothing_about_the_real_keyboard(self):
        """The fault: a program tapped Right Ctrl on a virtual keyboard, and no PRESS meant that a key was down."""
        press = self.virtual_keyboard('event2')
        client = self.connect()
        tap = (RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0)
        press(*tap)
        idle = client.read()
        self.assertEqual(self.said(client, (C_KEY, 1)), b'')
        press(*tap)
        self.assertEqual((idle, client.read()), (b'PR', b'PR'))
        press((RIGHT_CTRL_KEY, 1))
        self.assertEqual(self.said(client, (C_KEY, 0), (C_KEY, 1)), b'P')  # no K for a key of the real one

    def test_a_key_remapper_still_gets_presses_and_combinations(self):
        press = self.virtual_keyboard('event2')
        client = self.connect()
        press((RIGHT_CTRL_KEY, 1), (C_KEY, 1), (C_KEY, 0), (RIGHT_CTRL_KEY, 0))
        self.assertEqual(client.read(), b'PKR')
        press((LEFT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0), (LEFT_CTRL_KEY, 0))
        self.assertEqual(client.read(), b'')
        press((RIGHT_CTRL_KEY, 1))
        self.service.close('event2')
        self.assertEqual(client.read(), b'PKR')
        self.assertEqual(self.service.virtual, {})

    def test_a_keyboard_unplugged_while_right_ctrl_is_held_starts_nothing(self):
        client = self.connect()
        self.assertEqual(self.said(client, (RIGHT_CTRL_KEY, 1)), b'P')
        self.service.close('event0')
        self.assertEqual(client.read(), b'KR')

    def test_events_the_kernel_dropped_make_it_a_combination(self):
        client = self.connect()
        self.assertEqual(self.said(client, (RIGHT_CTRL_KEY, 1)), b'P')
        os.write(self.stand_in.keyboard, self.module.EVENT.pack(0, 0, 0, 3, 0))  # SYN_DROPPED
        self.stand_in.settle()
        self.assertEqual(client.read(), b'KR')

    def test_the_keyboard_is_open_only_while_somebody_listens_and_the_mouse_never(self):
        self.assertEqual(self.service.keyboards, {})
        client = self.connect()
        self.assertEqual(list(self.service.keyboards), ['event0'])
        client.close()
        with patch.object(self.module, 'CLOSE_AFTER', 0.0):
            self.service.step()
        self.assertEqual(self.service.keyboards, {})

    def test_only_the_user_at_the_screen_is_served(self):
        for uid in (os.getuid() + 1, None):
            self.stand_in.uid = uid
            client = self.connect()
            self.assertIsNone(client.read())
            self.assertEqual(self.service.keyboards, {})  # nothing opened for somebody else

    def test_switching_to_another_user_cuts_the_first_one_off(self):
        client = self.connect()
        self.assertEqual(client.read(), b'')
        self.stand_in.uid += 1
        self.assertIsNone(self.said(client, (RIGHT_CTRL_KEY, 1)))

    def test_switching_to_another_user_drops_the_previous_user_on_rescan(self):
        """After a user switch, the earlier user disconnects on rescan, before any Right Ctrl press."""
        for next_uid in (os.getuid() + 1, None):
            with self.subTest(next_uid=next_uid):
                self.stand_in.uid = os.getuid()
                client = self.connect()
                self.assertEqual(client.read(), b'')
                self.stand_in.uid = next_uid
                self.service.rescan_at = 0.0
                with patch.object(self.module, 'CLOSE_AFTER', 0.0):
                    self.service.step()
                    self.assertEqual(self.service.clients, {})
                    self.assertIsNone(client.read())
                    self.service.step()
                self.assertEqual(self.service.keyboards, {})

    def test_a_new_active_user_drops_absent_users_even_below_the_client_limit(self):
        old = self.connect()
        self.assertEqual(old.read(), b'')
        for sock in list(self.service.clients):
            self.service.clients[sock] = os.getuid() + 1
        mine = self.connect()
        self.assertEqual(mine.read(), b'')
        self.assertIsNone(old.read())
        self.assertEqual(list(self.service.clients.values()), [os.getuid()])

    def test_a_busy_socket_retries_soon_without_backing_off(self):
        """A full accept queue (BlockingIOError/EAGAIN) must not put the relay into 2..60 s backoff."""
        client = self.module.Client()
        now = 100.0
        with patch.object(self.module.time, 'monotonic', side_effect=lambda: now), \
                patch.object(self.module.socket.socket, 'connect', side_effect=BlockingIOError(errno.EAGAIN, 'busy')):
            waits = []
            for _ in range(4):
                client.connect()
                self.assertIsNone(client.sock)
                waits.append(round(client.retry_at - now, 4))
                now = client.retry_at
        self.assertEqual(waits, [0.05] * 4)
        self.assertEqual(client.wait, self.module.RETRY_AFTER)

    def test_a_burst_from_another_user_does_not_block_the_active_user(self):
        """Many rejected connects queued ahead of the active user are drained in one step without filling the queue."""
        flood = []
        try:
            for _ in range(20):
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_NONBLOCK)
                flood.append(sock)
                sock.connect(self.stand_in.path)
            mine = self.module.Client()
            self.addCleanup(mine.close)
            mine.connect()
            self.assertIsNotNone(mine.sock)
            # First 20 connections belong to another user; the 21st is the active user.
            uids = iter([os.getuid() + 1] * len(flood) + [os.getuid()])
            real_getsockopt = socket.socket.getsockopt

            def fake_peercred(sock_self, level, optname, buflen=0):
                if level == socket.SOL_SOCKET and optname == socket.SO_PEERCRED:
                    return self.module.struct.pack('3i', 1, next(uids), 0)
                return real_getsockopt(sock_self, level, optname, buflen)

            with patch.object(socket.socket, 'getsockopt', fake_peercred):
                self.service.step()
            self.assertEqual(mine.read(), b'')
            self.assertEqual(self.said(mine, (RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0)), b'PR')
        finally:
            for sock in flood:
                sock.close()

    def test_the_relay_waits_longer_after_every_refusal_until_its_terminal_gets_the_focus_again(self):
        client = self.module.Client()
        self.service.listener.close()
        now = 100.0
        with patch.object(self.module.time, 'monotonic', side_effect=lambda: now):
            waits = []
            for _ in range(7):
                client.connect()
                self.assertIsNone(client.sock)
                waits.append(client.retry_at - now)
                now = client.retry_at
        self.assertEqual(waits, [2, 4, 8, 16, 32, 60, 60])
        client.close()
        self.assertEqual((client.retry_at, client.wait), (0.0, 2.0))

    def test_right_ctrl_is_back_soon_after_a_long_switch_to_another_user(self):
        """The fault: every refusal while another user was at the screen doubled the wait, up to 60 s after the return."""
        client = self.module.Client()
        self.addCleanup(client.close)
        now = 100.0
        with patch.object(self.module.time, 'monotonic', side_effect=lambda: now):
            self.stand_in.uid = os.getuid() + 1
            for _ in range(8):
                client.connect()
                self.stand_in.settle()
                self.assertIsNone(client.read())
                self.assertEqual(client.retry_at - now, self.module.RETRY_AFTER)
                now = client.retry_at
            self.stand_in.uid = os.getuid()
            client.connect()
            self.stand_in.settle()
            self.assertEqual(client.read(), b'')

    def test_a_service_of_another_version_is_refused(self):
        with patch.object(self.module, 'HELLO', b'2'):
            client = self.module.Client()
            client.connect()
            self.stand_in.settle()
        self.assertIsNone(client.read())


class RelayServiceTests(unittest.TestCase):
    """The relay in a terminal that never reports Right Ctrl, like GNOME Terminal: the service says when it is pressed,
    the terminal says whether it has the focus."""
    agent, key, opened = RelayRightCtrlTests.agent, RelayRightCtrlTests.key, RelayRightCtrlTests.opened

    def setUp(self):
        self.stand_in = ServiceStandIn(self)
        self.service = self.stand_in.run(self)
        RelayRightCtrlTests.setUp(self)

    def make(self):
        r = RelayRightCtrlTests.make(self)
        self.addCleanup(r.service.close)
        return r

    def loop(self):
        """What Relay.loop does in one round."""
        self.r.follow_service()
        self.stand_in.settle()
        if self.r.service.sock is not None:
            self.r.from_service()
        self.r.gestures()
        self.r.check_hold()

    def start(self, answers=VTE_ANSWERS, focus=b'\x1b[I'):
        self.agent(CLAUDE_START)
        self.r.user_input(answers)
        self.loop()
        if focus:
            self.r.user_input(focus)
        self.loop()
        self.r.to_agent.clear()

    def press(self, *events, ms=0):
        self.now += ms / 1000
        if events:
            self.stand_in.key(*events)
            self.stand_in.settle()
        self.loop()

    def test_a_tap_and_a_hold(self):
        self.start()
        self.press((RIGHT_CTRL_KEY, 1))
        self.press((RIGHT_CTRL_KEY, 0), ms=100)
        self.assertEqual(self.opened(), ['tap'])
        self.r = self.make()
        self.thread.reset_mock()
        self.start()
        self.press((RIGHT_CTRL_KEY, 1))
        self.press(ms=249)
        self.assertEqual(self.opened(), [])
        self.press(ms=1)
        self.assertEqual(self.opened(), ['hold'])
        window = self.r.dictation
        self.r.user_input(b'\x1b[O')  # the window takes the focus
        self.loop()
        self.press((RIGHT_CTRL_KEY, 0), ms=500)
        self.assertEqual(window.early, [('rctrl_release', None)])
        self.assertEqual(bytes(self.r.to_agent), b'\x1b[O')  # Claude Code asked for focus reports itself
        self.loop()
        self.assertIsNone(self.r.service.sock)  # let go and out of focus: nobody listens any more

    def test_right_ctrl_with_another_key_starts_nothing(self):
        self.start()
        self.press((RIGHT_CTRL_KEY, 1), (C_KEY, 1), (C_KEY, 0))
        self.r.user_input(b'\x03')
        self.press(ms=400)
        self.press((RIGHT_CTRL_KEY, 0))
        self.assertEqual(self.opened(), [])
        self.assertEqual(bytes(self.r.to_agent), b'\x03')

    def test_a_terminal_without_the_focus_does_not_listen(self):
        self.start()
        self.assertIsNotNone(self.r.service.sock)
        self.r.user_input(b'\x1b[O')
        self.loop()
        self.assertIsNone(self.r.service.sock)
        self.press((RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0))
        self.assertEqual(self.opened(), [])
        self.r.user_input(b'\x1b[I')
        self.loop()
        self.press((RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0))
        self.assertEqual(self.opened(), ['tap'])

    def x_server(self, focus, extension=True):
        """libX11 on a display whose input focus is focus: under XWayland, unless it lacks that extension."""
        def get_focus(_display, window, _revert):
            window.value = focus[0]

        def open_display(_name):
            return 1

        def query(*_args):
            return int(extension)

        def close(_display):
            return 0
        library = SimpleNamespace(XOpenDisplay=open_display, XQueryExtension=query, XGetInputFocus=get_focus,
                                        XCloseDisplay=close)
        env = patch.dict(os.environ, {'DISPLAY': ':0'})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('SSH_CONNECTION', None)
        cdll = patch.object(self.relay.ctypes, 'CDLL', return_value=library)
        cdll.start()
        self.addCleanup(cdll.stop)

    def tap_after(self, *reads):
        """Right Ctrl tapped after these focus reports, each 1 ms after the one before: what opened."""
        self.r = self.make()
        self.thread.reset_mock()
        self.start()
        for data in reads:
            self.now += 0.001
            self.r.user_input(data)
        self.loop()
        self.press((RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0))
        return self.opened()

    def test_xterm_under_sway_never_hears_right_ctrl_pressed_in_another_window(self):
        """xterm 411 with the pointer over it, sway and XWayland: leaving for a Wayland window and coming back both
        send focus lost, focus gained. Only the X server knows which it was."""
        focus = [1]  # PointerRoot: a Wayland window has the keyboard
        self.x_server(focus)
        for reads in ((b'\x1b[O\x1b[I',), (b'\x1b[O', b'\x1b[I')):
            self.assertEqual(self.tap_after(*reads), [], reads)
            self.assertIsNone(self.r.service.sock, reads)
            focus[0] = 0x40000c  # xterm's own window
            self.assertEqual(self.tap_after(*reads), ['tap'], reads)
            focus[0] = 1

    def test_a_quick_focus_change_on_a_real_x_server_is_believed(self):
        """Without XWayland, PointerRoot is a way to focus, and the terminal under the pointer does have it."""
        self.x_server([1], extension=False)
        self.assertEqual(self.tap_after(b'\x1b[O\x1b[I'), ['tap'])

    def test_zellij_never_hears_right_ctrl_pressed_elsewhere(self):
        """zellij 0.46.1 sends focus lost, focus gained to a pane that loses the focus: its reports open nothing."""
        with patch.dict(os.environ, {'ZELLIJ': '0'}):
            for reads in ((b'\x1b[O\x1b[I',), (b'\x1b[O', b'\x1b[I'), (b'\x1b[I',)):
                self.assertEqual(self.tap_after(*reads), [], reads)
                self.assertIsNone(self.r.service.sock, reads)

    def test_a_terminal_that_reports_right_ctrl_itself_never_uses_the_service(self):
        self.start(answers=KONSOLE_ANSWERS)
        self.r.user_input(b'\x1b[?31u')
        self.now += 10
        self.loop()
        self.assertIsNone(self.r.service.sock)
        press, release = RIGHT_CTRL_ALONE['konsole']
        self.key(press + release)
        self.key(b'', 50)
        self.press((RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0))
        self.assertEqual(self.opened(), ['tap'])  # once

    def test_an_agent_that_never_asks_for_the_protocol(self):
        """Aider: focus reports are only for the relay, the agent sees none of them, and they are off again after it."""
        self.agent(b'\x1b[?2004h')
        self.loop()
        self.assertEqual(bytes(self.terminal), b'\x1b[?2004h')  # it may still ask
        self.now += 3
        self.loop()
        self.assertEqual(bytes(self.terminal), b'\x1b[?2004h\x1b[?1004h\x1b[?1004$p')
        self.r.user_input(b'\x1b[I\x1b[?1004;1$y')
        self.loop()
        self.press((RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0))
        self.assertEqual(self.opened(), ['tap'])
        self.r.user_input(b'\x1b[O')
        self.assertEqual(bytes(self.r.to_agent), b'')
        self.r.leave_service()
        self.assertTrue(self.terminal.endswith(b'\x1b[?1004l'))

    def test_a_typed_key_shows_the_focus_where_the_terminal_reports_only_changes(self):
        for state, known in ((b'1', True), (b'0', False)):  # 0: the terminal does not know focus reports
            self.r = self.make()
            self.start(focus=b'\x1b[?1004;%b$y' % state)
            self.assertIsNone(self.r.service.sock)
            self.r.user_input(b'h')
            self.loop()
            self.assertEqual(self.r.service.sock is not None, known, state)

    def test_tmux_is_believed_only_with_its_focus_option_on(self):
        for option, known in ((b'on\n', True), (b'off\n', False)):
            self.relay.tmux_reports_focus.cache_clear()
            self.addCleanup(self.relay.tmux_reports_focus.cache_clear)
            self.r = self.make()
            answer = SimpleNamespace(stdout=option)
            with patch.dict(os.environ, {'TMUX': '/tmp/tmux,1,0'}), \
                    patch.object(self.relay.subprocess, 'run', return_value=answer):
                self.start(focus=b'\x1b[?1004;1$y')
                self.r.user_input(b'h')
                self.loop()
            self.assertEqual(self.r.service.sock is not None, known, option)

    def test_screen_is_never_believed_from_a_typed_key(self):
        """Asked for: behaviour stays the same. Of screen nobody knows whether it would report a lost focus."""
        with patch.dict(os.environ, {'STY': '73.pts-1.host'}):
            self.start(focus=b'\x1b[?1004;1$y')
            self.r.user_input(b'h')
            self.loop()
        self.assertIsNone(self.r.service.sock)

    def test_the_service_going_away_during_a_hold_pauses_the_recording(self):
        self.start()
        self.press((RIGHT_CTRL_KEY, 1))
        self.press(ms=300)
        window = self.r.dictation
        for client in list(self.service.clients):
            self.service.drop(client)
        self.loop()
        self.assertEqual(window.early, [('rctrl_pause', None)])

    def test_without_the_service_or_with_the_setting_off_the_terminal_gets_nothing_new(self):
        os.unlink(self.stand_in.path)
        self.start()
        self.now += 10
        self.loop()
        self.assertEqual(bytes(self.terminal), CLAUDE_START)
        self.assertIsNone(self.r.service_due())

    def test_service_due_wakes_for_an_earlier_busy_retry_before_service_at(self):
        self.start()
        self.r.service.close()
        self.r.service_at = self.now + 3.0
        self.r.service.retry_at = self.now + 0.05
        self.assertEqual(self.r.service_due(), self.now + 0.05)

    def test_the_setting_switched_off_ends_it_at_once(self):
        self.start()
        self.assertIsNotNone(self.r.service.sock)
        self.r.watcher.right_ctrl = False
        self.loop()
        self.assertIsNone(self.r.service.sock)

    def test_around_herdr_the_service_becomes_f25(self):
        r = self.r = self.relay.KeyBridge(['/bin/true'])
        self.addCleanup(r.service.close)
        self.terminal = bytearray()
        r.write_out = self.terminal.extend
        r.keys.focus.agent_output(b'\x1b[?1004h')  # Herdr asks for all of this itself
        r.protocol.agent_output(b'\x1b[?u\x1b[c')
        r.user_input(b'\x1b[I')
        self.now += 10
        self.loop()
        self.assertIsNone(r.service.sock)  # the terminal has not answered: it may report the key itself
        r.user_input(b'\x1b[?65;1;9c')
        self.loop()
        r.to_agent.clear()
        self.press((RIGHT_CTRL_KEY, 1), (C_KEY, 1), (C_KEY, 0), (RIGHT_CTRL_KEY, 0))
        self.assertEqual(bytes(r.to_agent), b'')
        self.press((RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0))
        self.assertEqual(bytes(r.to_agent), HERDR_TAP)


class RightCtrlServiceEndToEndTests(unittest.TestCase):
    """The real relay and the real service in processes of their own, on a pseudo terminal that answers like GNOME
    Terminal: a tap on the keyboard ends as text in the agent."""

    def test_a_tap_in_a_terminal_without_the_protocol(self):
        stand_in = ServiceStandIn(self)
        stand_in.start(self)
        with patch.object(subprocess, 'Popen', side_effect=self.with_service(stand_in)):
            session = RelayRightCtrlEndToEndTests.session(self)
        self.assertTrue(session.read(b'\x1b[c\x1b[<u\x1b[>5u'))
        session.type(VTE_ANSWERS)
        self.assertTrue(session.read(b'\x1b[?1004$p'))  # Claude Code asked for the focus reports already
        session.type(b'\x1b[?1004;1$y', b'\x1b[I', pause=0.3)
        stand_in.key((RIGHT_CTRL_KEY, 1))
        session.read(seconds=0.1)
        stand_in.key((RIGHT_CTRL_KEY, 0))
        RelayRightCtrlEndToEndTests.wait_for(self, session, 'taken')
        session.type(b'\x03')
        session.read(seconds=1.5)
        self.assertEqual(session.proc.wait(timeout=10), 0)
        self.assertEqual((self.base / 'argv.log').read_text(), '--host Codex --relay --start-right-ctrl=tap\n')
        self.assertEqual((self.base / 'agent.log').read_bytes(), VTE_ANSWERS + b'\x1b[I\x07[Hallo Strg]\x03')

    def with_service(self, stand_in, popen=subprocess.Popen):
        def start(argv, **kwargs):
            relay = argv.index(str(Path(__file__).resolve().parent / 'relay.py'))
            script = stand_in.script('import relay\nsys.exit(relay.main(sys.argv))')
            return popen([*argv[:relay], '-c', script, *argv[relay + 1:]], **kwargs)
        return start

    def test_the_key_test_with_the_service(self):
        for name, answer, keys, want in (
                ('ok', b'\x1b[?1004;1$y\x1b[I', True, b'Right Ctrl works here, through the extra service.'),
                ('reports changes only', b'\x1b[?1004;1$y', True, b'Right Ctrl works here, through the extra service.'),
                ('nothing', b'\x1b[?1004;1$y\x1b[I', False, b'Right Ctrl service did not report the key.'),
                ('no focus', b'\x1b[?1004;0$y', True, b'cannot tell whether it is in front')):
            with self.subTest(name):
                stand_in = ServiceStandIn(self)
                stand_in.start(self)
                base = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, base)
                (base / '.config/whisptastic').mkdir(parents=True)
                (base / '.config/whisptastic/settings.json').write_text(json.dumps(
                    {'ui_language': 'en', 'dictation_key': ''}))
                script = stand_in.script('import keytest, hotkey\nhotkey.desktop_owner = lambda name: None\n'
                                         'keytest.KEY_WAIT = 1.5\nsys.exit(keytest.main())')
                term = PtyTerminal(self, ['/usr/bin/python3', '-EsB', '-c', script],
                                   {'HOME': str(base), 'PATH': '/usr/bin', 'TERM': 'xterm-256color', 'NO_COLOR': '1'})
                for reply, then in ((b'\x1b[?65;1;9c', b'Press [Ctrl+Alt+V]'), (b'\x1b\x16', b'\x1b[?u\x1b[c'),
                                    (b'\x1b[?65;1;9c', b'\x1b[?1004$p')):
                    term.type(reply)
                    self.assertTrue(term.read(then))
                term.type(answer, pause=0.3)
                if keys:
                    stand_in.key((RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0))
                term.read(seconds=3.0)
                term.proc.wait(timeout=10)
                self.assertIn(want.replace(b'Right Ctrl', b'[Right Ctrl]'), term.seen)
                self.assertEqual(term.seen.count(b'\x1b[?1004h'), term.seen.count(b'\x1b[?1004l'))

    def test_the_installers_key_check_with_the_service(self):
        """A press right after the question counts: the terminal said it has no protocol, so nothing waits for one."""
        stand_in = ServiceStandIn(self)
        stand_in.start(self)
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        (base / '.local/bin').mkdir(parents=True)
        window = base / '.local/bin/whisptastic'
        window.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" > {str(base / "argv.log")!r}\n'
                          'echo "whisptastic-open-check: shown"\n')
        window.chmod(0o755)
        script = stand_in.script(f'import opencheck\nopencheck.KEY_SECONDS = 2\n'
                                 f'sys.exit(opencheck.main(["", "key", {str(base / "open.log")!r}, "Press", "rightctrl"]))')
        term = PtyTerminal(self, ['/usr/bin/python3', '-EsB', '-c', script], private_env(self, base))
        self.assertTrue(term.read(b'\x1b[?u\x1b[c'))
        term.type(VTE_ANSWERS)
        self.assertTrue(term.read(b'\x1b[?1004$p', seconds=1.5))  # relay.SERVICE_AFTER is 3 s
        term.type(b'\x1b[?1004;1$y', b'\x1b[I', pause=0.3)
        stand_in.key((RIGHT_CTRL_KEY, 1), (RIGHT_CTRL_KEY, 0))
        term.read(seconds=3.0)
        self.assertEqual(term.proc.wait(timeout=10), 0)
        self.assertIn('--start-right-ctrl=tap --open-check', (base / 'argv.log').read_text())


class RightCtrlServiceScriptTests(unittest.TestCase):
    """right-ctrl-service, with stand-ins for the system commands and a folder in place of /."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base)
        self.root, self.bin = self.base / 'root', self.base / 'bin'
        (self.root / 'run/systemd/system').mkdir(parents=True)
        self.bin.mkdir()
        self.command('id', 'echo "${FAKE_UID:-0}"')
        self.command('getent', 'exit 0')
        self.command('restorecon', 'exit 0')
        self.command('systemctl', f'''echo "$*" >> {str(self.base / 'systemctl.log')!r}
[ "$1" != restart ] || python3 -c '
import os, socket, sys
os.makedirs(os.path.dirname(sys.argv[1]), exist_ok=True)
socket.socket(socket.AF_UNIX).bind(sys.argv[1])' {str(self.root / 'run/whisptastic-keys/socket')!r}''')
        self.source = Path(__file__).resolve().parent
        self.program = self.root / 'usr/local/lib/whisptastic/keyservice.py'
        self.unit = self.root / 'etc/systemd/system/whisptastic-keys.service'

    def command(self, name, script):
        (self.bin / name).write_text(f'#!/bin/sh\n{script}\n')
        (self.bin / name).chmod(0o755)

    def script(self, *args, **env):
        return subprocess.run([str(self.source / 'right-ctrl-service'), *args], capture_output=True, text=True, timeout=30,
                              env={'PATH': f'{self.bin}:/usr/bin', 'DESTDIR': str(self.root), **env})

    def test_without_administrator_rights_it_only_names_the_command(self):
        for what in ('install', 'remove'):
            result = self.script(what, FAKE_UID='1000')
            self.assertEqual(result.returncode, 1)
            self.assertIn(f'sudo {self.source}/right-ctrl-service {what}', result.stderr)
        self.assertFalse((self.root / 'usr').exists() or (self.base / 'systemctl.log').exists())

    def test_a_system_without_the_input_group_is_told_what_works_instead(self):
        """Source: the maintainer's installer message check; the message says what to do next."""
        self.command('getent', 'exit 2')
        result = self.script('install')
        self.assertEqual(result.returncode, 1)
        self.assertIn('The service is optional: without it, dictate with Ctrl+Alt+V.', result.stderr)
        self.assertFalse((self.root / 'usr').exists())

    def test_install_update_and_remove(self):
        self.assertIn('not installed', self.script('status').stdout)
        result = self.script('install')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(self.program.read_bytes(), (self.source / 'keyservice.py').read_bytes())
        self.assertEqual(self.unit.read_bytes(), (self.source / 'whisptastic-keys.service').read_bytes())
        self.assertEqual([stat.S_IMODE(p.stat().st_mode) for p in (self.program, self.unit)], [0o644, 0o644])
        self.program.write_text('older')
        self.assertIn('another version', self.script('status').stdout)
        os.unlink(self.root / 'run/whisptastic-keys/socket')
        self.assertEqual(self.script('install').returncode, 0)
        self.assertEqual(self.program.read_bytes(), (self.source / 'keyservice.py').read_bytes())
        self.assertEqual(self.script('remove').returncode, 0)
        self.assertFalse(self.program.parent.exists() or self.unit.exists())
        self.assertEqual((self.base / 'systemctl.log').read_text().splitlines(), [
            *['daemon-reload', 'enable --quiet whisptastic-keys.service', 'restart whisptastic-keys.service',
              'is-active --quiet whisptastic-keys.service'] * 2,
            'disable --now --quiet whisptastic-keys.service', 'daemon-reload'])

    def test_remove_finishes_when_the_program_folder_is_already_gone(self):
        """Audit finding 14: only the unit file is left (an install stopped between its two copies)."""
        self.assertEqual(self.script('install').returncode, 0)
        shutil.rmtree(self.program.parent)
        result = self.script('remove')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertFalse(self.unit.exists())

    def test_a_system_without_systemd_is_left_alone(self):
        shutil.rmtree(self.root / 'run')
        result = self.script('install')
        self.assertEqual(result.returncode, 1)
        self.assertIn('needs systemd', result.stderr)
        self.assertFalse(self.program.exists())

    def test_unit_edit_in_user_folder_asks_for_sudo_and_installs_the_edited_unit(self):
        user_app = self.base / 'user-app'
        user_app.mkdir()
        for name in ('right-ctrl-service', 'keyservice.py', 'whisptastic-keys.service'):
            shutil.copy2(self.source / name, user_app / name)
        (user_app / 'right-ctrl-service').chmod(0o755)
        run_user = lambda *args, **env: subprocess.run(
            [str(user_app / 'right-ctrl-service'), *args],
            capture_output=True, text=True, timeout=30,
            env={'PATH': f'{self.bin}:/usr/bin', 'DESTDIR': str(self.root), **env},
        )
        self.assertEqual(run_user('install').returncode, 0)

        with open(user_app / 'whisptastic-keys.service', 'a', encoding='utf-8') as f:
            f.write('# edited in user folder\n')
        status = run_user('status')
        self.assertEqual(status.returncode, 1)
        self.assertIn(f'sudo {user_app}/right-ctrl-service install', status.stdout)

        os.unlink(self.root / 'run/whisptastic-keys/socket')
        self.assertEqual(run_user('install').returncode, 0)
        self.assertEqual(self.unit.read_bytes(), (user_app / 'whisptastic-keys.service').read_bytes())


class WhisptasticAgentUsageTests(unittest.TestCase):
    def test_without_a_known_agent_it_prints_usage_and_starts_nothing(self):
        launcher = Path(__file__).resolve().parent / 'bin/whisptastic-agent'
        for args in ([], ['unknown']):
            result = subprocess.run([str(launcher), *args], stdin=subprocess.DEVNULL, capture_output=True,
                                    text=True, timeout=20)
            self.assertEqual(result.returncode, 2)
            self.assertIn('Usage: whisptastic-agent claude', result.stderr)


@needs_screen
class Wsl2SupportTests(unittest.TestCase):
    """WSL2 detection, AF_VSOCK/x32/io_uring/keyring seccomp sandbox filter, OMP_WAIT_POLICY, and hold polling."""

    def test_is_wsl_detects_kernel_release_and_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            rel = Path(tmp) / 'osrelease'
            rel.write_text('6.18.58.1-microsoft-standard-WSL2\n', encoding='utf-8')
            with patch.object(backend, 'KERNEL_RELEASE', rel), patch.dict(os.environ, {}, clear=True):
                self.assertTrue(backend.is_wsl())
            rel.write_text('6.14.0-300.fc44.x86_64\n', encoding='utf-8')
            with patch.object(backend, 'KERNEL_RELEASE', rel), patch.dict(os.environ, {}, clear=True):
                self.assertFalse(backend.is_wsl())
            with patch.object(backend, 'KERNEL_RELEASE', rel), \
                    patch.dict(os.environ, {'WSL_DISTRO_NAME': 'Ubuntu'}, clear=True):
                self.assertTrue(backend.is_wsl())

    def test_sandbox_seccomp_blocks_af_vsock_and_the_keyring(self):
        require_bubblewrap(self)
        probe = (
            'import ctypes, errno, os, platform, socket\n'
            'libc = ctypes.CDLL("libc.so.6", use_errno=True)\n'
            'for label, domain, kind in (("VSOCK", socket.AF_VSOCK, socket.SOCK_STREAM),\n'
            '                            ("ALG", socket.AF_ALG, socket.SOCK_SEQPACKET)):\n'
            '    try:\n'
            '        s = socket.socket(domain, kind)\n'
            '        s.close()\n'
            '        print(f"{label}:OK")\n'
            '    except OSError as e:\n'
            '        print(f"{label}:{e.errno}")\n'
            'if platform.machine() == "x86_64":\n'
            '    ctypes.set_errno(0)\n'
            '    r = libc.syscall(41 | 0x40000000, 40, 1, 0)\n'
            '    if r >= 0:\n'
            '        os.close(r)\n'
            '        print("X32:OK")\n'
            '    else:\n'
            '        print(f"X32:{ctypes.get_errno()}")\n'
            'buf = ctypes.create_string_buffer(120)\n'
            'ctypes.set_errno(0)\n'
            'r = libc.syscall(425, 1, buf)\n'
            'if r >= 0:\n'
            '    os.close(r)\n'
            '    print("IOURING:OK")\n'
            'else:\n'
            '    print(f"IOURING:{ctypes.get_errno()}")\n'
            'for name, number in zip(("ADD_KEY", "REQUEST_KEY", "KEYCTL"),\n'
            '                        (248, 249, 250) if platform.machine() == "x86_64" else (217, 218, 219)):\n'
            '    ctypes.set_errno(0)\n'
            '    libc.syscall(number, 0, 0, 0, 0, 0)\n'
            '    print(f"{name}:{ctypes.get_errno()}")\n'
            'u = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n'
            'u.close()\n'
            'print("UNIX:OK")\n'
        )
        tail = [*backend.readonly('/usr', '/usr'), '--symlink', 'usr/lib64', '/lib64', '--symlink', 'usr/lib', '/lib',
                '--', '/usr/bin/python3', '-I', '-c', probe]
        p_plain = backend.spawn(backend.box() + tail, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out_plain, err_plain = p_plain.communicate(timeout=15)
        self.assertEqual(p_plain.returncode, 0, err_plain)
        plain_text = out_plain.decode()
        self.assertNotIn(f'VSOCK:{errno.EPERM}', plain_text)
        self.assertNotIn(f'ALG:{errno.EPERM}', plain_text)
        self.assertNotIn(f'X32:{errno.EPERM}', plain_text)
        self.assertNotIn(f'IOURING:{errno.EPERM}', plain_text)
        self.assertIn('UNIX:OK', plain_text)
        for name in ('ADD_KEY', 'REQUEST_KEY', 'KEYCTL'):
            self.assertNotIn(f'{name}:{errno.EPERM}', plain_text.splitlines())

        # Also where WSL2 is not recognized, as with a kernel of the user's own and the relay's short environment.
        for wsl in (True, False):
            with self.subTest(wsl=wsl), patch('backend.is_wsl', return_value=wsl):
                p_wsl = backend.spawn(backend.box() + backend.seccomp_args() + tail,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                out_wsl, err_wsl = p_wsl.communicate(timeout=15)
                eng_args, _ = backend.engine_base(())
                rec_args = backend.recorder_command(Path('/tmp'), 'wslg_microphone')
                self.assertEqual(p_wsl.returncode, 0, err_wsl)
                wsl_text = out_wsl.decode()
                self.assertIn(f'VSOCK:{errno.EPERM}', wsl_text)
                self.assertIn(f'ALG:{errno.EPERM}', wsl_text)
                if os.uname().machine == 'x86_64':
                    self.assertIn(f'X32:{errno.EPERM}', wsl_text)
                self.assertIn(f'IOURING:{errno.EPERM}', wsl_text)
                for name in ('ADD_KEY', 'REQUEST_KEY', 'KEYCTL'):
                    self.assertIn(f'{name}:{errno.EPERM}', wsl_text.splitlines())
                self.assertIn('UNIX:OK', wsl_text)
                self.assertIn('--seccomp', eng_args)
                self.assertIn('--seccomp', rec_args)
        self.assertEqual(len(backend.sandbox_seccomp_filter('x86_64')), 112)
        self.assertEqual(len(backend.sandbox_seccomp_filter('aarch64')), 104)
        with self.assertRaises(backend.VoiceError):
            backend.sandbox_seccomp_filter('riscv64')
        with patch('backend.platform.machine', return_value='riscv64'):
            with patch('backend.is_wsl', return_value=False):
                self.assertEqual(backend.seccomp_args(), [])
            with patch('backend.is_wsl', return_value=True), self.assertRaises(backend.VoiceError):
                backend.seccomp_args()

    def test_wsl2_engine_sets_omp_wait_policy_passive(self):
        with patch('backend.is_wsl', return_value=True), patch('backend.processors_busy', return_value=False):
            args, _ = backend.engine_base(())
        self.assertIn('OMP_WAIT_POLICY', args)
        idx = args.index('OMP_WAIT_POLICY')
        self.assertEqual(args[idx + 1], 'passive')

    def test_wsl2_terminal_hold_polls_until_ctrl_or_deadline(self):
        win = voice.VoiceWindow.__new__(voice.VoiceWindow)
        win.right_ctrl = voice.RightCtrlGesture()
        win.record_key = voice.TERMINAL_HOLD
        win.terminal_hold_confirmed = False
        win.terminal_hold_deadline = None
        win.terminal_hold_timer = 1
        ended = []
        win.end_terminal_hold = lambda transcribe: ended.append(transcribe)

        mods = [0]
        keyboard = SimpleNamespace(get_modifier_state=lambda: mods[0])
        seat = SimpleNamespace(get_keyboard=lambda: keyboard)
        display = SimpleNamespace(get_default_seat=lambda: seat)
        win.window = SimpleNamespace(is_active=lambda: True, get_display=lambda: display)

        now = [100.0]
        with patch('voice.WSL', True), patch('voice.time.monotonic', side_effect=lambda: now[0]):
            # Before grace deadline with CONTROL_MASK unset: keep polling, do not end hold.
            self.assertTrue(win.check_terminal_hold())
            self.assertEqual(ended, [])
            # When CONTROL_MASK arrives: confirm hold and stop polling without ending.
            mods[0] = voice.Gdk.ModifierType.CONTROL_MASK
            self.assertFalse(win.check_terminal_hold())
            self.assertTrue(win.terminal_hold_confirmed)
            self.assertEqual(ended, [])

            # Reset and let the grace deadline expire with CONTROL_MASK still 0: ends hold and transcribes.
            win.terminal_hold_confirmed = False
            win.terminal_hold_deadline = None
            mods[0] = 0
            self.assertTrue(win.check_terminal_hold())
            now[0] = 100.0 + voice.WSL_HOLD_GRACE_SECONDS + 0.1
            self.assertFalse(win.check_terminal_hold())
            self.assertEqual(ended, [True])


if __name__ == '__main__':
    unittest.main()
