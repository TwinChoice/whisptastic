# Copyright (C) 2026 LabHali
# SPDX-License-Identifier: GPL-3.0-or-later
"""The quiet-tail fix preserves quiet speech before long steady Parakeet noise."""
import array
import hashlib
import json
import os
import random
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import backend
import test_voice


class QuietTailTests(unittest.TestCase):
    def setUp(self):
        levels = test_voice.LongRecordingTests.QUIET_SPEECH
        self.speech = test_voice.LongRecordingTests.at_levels(self, levels)
        self.hiss = test_voice.LongRecordingTests.at_levels(self, [-65] * 80)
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
                tail = test_voice.LongRecordingTests.at_levels(self, [-65] * 39 + [level])
                f.write(backend.wave_header(len(self.speech + tail)) + self.speech + tail)
                end = len(self.speech + tail)
                self.assertEqual(backend.trim_trailing_noise(f.fileno(), 0, end), end)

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
        options = {'model': 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin', 'threads': 4, 'gpu': False}
        self.audio.early, self.audio.early_piece = ('en', options), (0, self.end)
        received = []
        proc = Mock()
        proc.poll.return_value = 0

        def spawn(_command, stdin, stdout):
            received.append(os.read(stdin, self.end + 44))
            stdout.write(b'Quiet speech.\n')
            return proc

        with patch('backend.still_ending', return_value=False), patch('backend.spawn', side_effect=spawn), \
             patch('backend.transcriber_command', return_value=[]), patch('backend.kill'):
            self.audio.run_early()
            self.audio.collect_early()
        self.assertEqual(len(received[0]), 44 + self.expected)
        self.assertEqual(received[0][44:44 + len(self.speech)], self.speech)
        self.assertEqual(self.audio.early_texts, {(0, self.end): b'Quiet speech.\n'})
        self.assertEqual(self.audio.early_at, self.end)


@unittest.skipUnless(os.environ.get('VOICE_INTEGRATION') == '1', 'optional: real Parakeet model')
class RealParakeetQuietTailTests(unittest.TestCase):
    """The quiet-tail regression: quiet speech survives long trailing hiss."""

    MODEL = 'ggml-parakeet-tdt-0.6b-v3-q4_k.bin'
    LONG = ('The first part is spoken at a normal distance. We start with the install script. '
            'It should check the version before it copies a file. After that, it writes the manifest. '
            'The user sees one line for each step. Please keep the messages short and clear. '
            'Then open the settings window and pick the microphone. That is all for the first part of this task.')
    SHORT = 'Send the report tomorrow morning.'

    def audio(self, text, db):
        wave = subprocess.check_output(['/usr/bin/espeak-ng', '-v', 'en-us', '--stdout', text])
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
        speech = self.audio(self.LONG, -60)
        tail = self.hiss(array.array('h', [0]) * (60 * backend.RATE), -60)
        self.assertEqual(len(self.LONG.split()), 65)
        self.assertEqual(self.recognize(speech + tail), self.LONG)

    def test_quiet_sentence_before_twenty_seven_seconds_of_hiss(self):
        speech = self.audio(self.SHORT, -55)
        tail = array.array('h', [0]) * (27 * backend.RATE)
        self.assertEqual(self.recognize(self.hiss(speech + tail, -70)), self.SHORT)
