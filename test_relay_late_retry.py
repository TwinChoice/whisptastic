# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The offline Codex retry must stop when the handover is reported as not taken, a key it queued too many must
not open the user's editor, and the user's own Ctrl+G must."""
import os
import time
import unittest
from contextlib import contextmanager
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch

import bridge
import relay
from test_voice import private_runtime, start_daemon


def load_codex_editor():
    loader = SourceFileLoader('codex_editor', str(Path(__file__).with_name('codex-editor')))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class CodexLateRetryTests(unittest.TestCase):
    def setUp(self):
        self.runtime = private_runtime(self)
        runtime = patch.object(bridge, 'runtime_dir', return_value=self.runtime)
        runtime.start()
        self.addCleanup(runtime.stop)
        self.daemon = start_daemon(self, self.runtime)
        agent = bridge.AGENTS['codex']
        self.relay = relay.Relay(agent.host, ['/bin/true'], agent.key, retry_key=agent.retry_key)
        self.relay.box.put(b'Hallo')
        with patch.object(self.relay, 'report'):
            self.relay.deliver()
        self.begin()
        self.relay.to_agent.clear()

    def begin(self):
        """A delivery that starts now. check_at() counts from here, on the clock the daemon reads as well."""
        self.start = time.monotonic()
        self.relay.delivery = (self.start + bridge.TAKE_SECONDS, self.start)

    def check_at(self, elapsed):
        with patch.object(self.relay, 'report'), \
                patch.object(relay.time, 'monotonic', return_value=self.start + elapsed):
            self.relay.check_delivery()

    @property
    def box(self):
        return self.daemon.boxes[self.relay.relay_id]

    def test_retry_waits_for_an_incomplete_key(self):
        self.relay.keys.held = b'\x1b['
        self.check_at(2.0)
        self.assertEqual(bytes(self.relay.to_agent), b'')
        self.relay.keys.held = b''
        self.check_at(2.1)
        self.assertEqual(bytes(self.relay.to_agent), self.relay.editor_key)

    def test_retry_waits_for_a_trailing_escape(self):
        self.relay.to_agent += b'a\x1b'
        self.check_at(2.0)
        self.assertEqual(bytes(self.relay.to_agent), b'a\x1b')
        self.relay.to_agent.clear()
        self.check_at(2.1)
        self.assertEqual(bytes(self.relay.to_agent), self.relay.editor_key)

    def test_blocked_retry_does_not_fire_at_or_after_not_taken(self):
        with patch.object(self.relay, 'blocked', return_value=bridge.WaitReason.EDITOR):
            self.check_at(2.0)
        self.check_at(6.0)
        self.check_at(7.0)
        self.assertEqual(bytes(self.relay.to_agent), b'')
        self.assertEqual(self.relay.reported, bridge.RelayState.NOT_TAKEN)

    def test_retry_waits_while_claim_and_returned_pending_file_coexist(self):
        with patch.dict(os.environ, {'WHISPTASTIC_RELAY': self.relay.relay_id}):
            self.assertEqual(bridge.take_pending(), b'Hallo')  # the editor is writing it
            self.check_at(2.0)
        self.assertEqual(bytes(self.relay.to_agent), b'')

    def test_retry_does_not_refresh_an_old_pending_file(self):
        self.box.touched -= 100
        old = self.box.touched
        self.check_at(2.0)
        self.check_at(4.5)
        self.assertEqual(self.box.touched, old)
        self.assertEqual(bytes(self.relay.to_agent), b'')

    def test_retry_does_not_take_a_returned_dictation(self):
        with patch.dict(os.environ, {'WHISPTASTIC_RELAY': self.relay.relay_id}):
            self.assertEqual(bridge.take_pending(), b'Hallo')
            bridge.give_back()
            self.check_at(2.0)
            self.check_at(4.5)
            self.assertEqual(bytes(self.relay.to_agent), b'')
            self.assertIsNone(bridge.take_pending())

    def queue_two_keys(self):
        """A stalled Codex: the dictation is pending and the relay has pressed the editor key twice."""
        self.relay.box.put(b'Hallo')
        self.begin()
        self.check_at(2.0)
        self.assertEqual(bytes(self.relay.to_agent), self.relay.editor_key)

    def codex_draft(self):
        home = self.runtime / 'codex'
        (home / 'editor').mkdir(parents=True, mode=0o700)
        draft = home / 'editor' / '.tmpabc123.md'
        draft.touch(mode=0o600)
        environment = patch.dict(os.environ, {'CODEX_HOME': str(home), 'WHISPTASTIC_RELAY': self.relay.relay_id})
        environment.start()
        self.addCleanup(environment.stop)
        return draft

    @contextmanager
    def codex_starts_the_editor(self):
        """Yields (run one editor start, the user's own editor, the draft)."""
        draft = self.codex_draft()
        editor = load_codex_editor()
        with patch.object(editor.sys, 'argv', ['codex-editor', str(draft)]), \
                patch.object(editor.os, 'isatty', return_value=True), \
                patch.object(bridge, 'user_editor') as user_editor:
            yield editor.main, user_editor, draft

    def ago(self, seconds):
        """Codex gets to its next key this long after the last editor run."""
        self.box.retry = time.monotonic() - seconds

    def test_queued_keys_open_no_editor_however_late_codex_gets_to_them(self):
        self.queue_two_keys()
        with self.codex_starts_the_editor() as (start, user_editor, draft):
            self.assertEqual(start(), 0)
            written = draft.read_bytes()
            self.assertIn(b'Hallo', written)
            self.ago(2.5)  # the stall of the break test that opened the user's editor twice
            self.assertEqual((start(), start()), (0, 0))
            user_editor.assert_not_called()
            self.assertEqual(draft.read_bytes(), written)

    def test_the_users_own_key_opens_their_editor_every_time(self):
        self.queue_two_keys()
        with self.codex_starts_the_editor() as (start, user_editor, draft):
            start()
            for calls in (1, 2):  # right after the dictation, and right after closing that editor
                self.relay.user_input(b'\x07')
                start()
                self.assertEqual(user_editor.call_count, calls)
            start()  # a queued key behind them
            self.assertEqual(user_editor.call_count, 2)

    def test_the_users_keys_after_a_failed_delivery_are_not_swallowed(self):
        self.queue_two_keys()
        self.check_at(9.0)  # Codex dropped both keys, the delivery is over
        self.box.touched -= 9.0  # these seconds passed for the daemon too
        with self.codex_starts_the_editor() as (start, user_editor, draft):
            for calls in (1, 2):
                self.relay.user_input(b'\x07')
                start()
                self.assertEqual(user_editor.call_count, calls)

    def test_a_key_the_user_typed_behind_a_dictation_opens_one_editor(self):
        self.queue_two_keys()
        self.relay.user_input(b'\x07')
        with self.codex_starts_the_editor() as (start, user_editor, draft):
            start()
            self.assertIn(b'Hallo', draft.read_bytes())
            start()
            start()
            user_editor.assert_called_once_with([str(draft)])

    def stalled_handover(self):
        """The relay has pressed the editor key once and no retry is due yet."""
        self.relay.box.put(b'Hallo')
        self.begin()

    def assert_one_editor_for_the_users_key(self):
        with self.codex_starts_the_editor() as (start, user_editor, draft):
            start()  # the relay's first key
            self.assertIn(b'Hallo', draft.read_bytes())
            start()  # the user's key
            start()  # the retry
            user_editor.assert_called_once_with([str(draft)])

    def test_a_key_typed_before_the_first_retry_opens_the_editor(self):
        self.stalled_handover()
        self.relay.user_input(b'\x07')
        self.check_at(2.0)
        self.assert_one_editor_for_the_users_key()

    def test_a_key_typed_while_the_text_waits_opens_the_editor(self):
        self.stalled_handover()
        self.relay.delivery = None
        with patch.object(self.relay, 'report'), patch.object(self.relay, 'blocked', return_value=bridge.WaitReason.BUSY):
            self.relay.deliver()
        self.relay.user_input(b'\x07')
        self.check_at(0.0)  # no longer busy: the relay presses its first key
        self.check_at(2.0)
        self.assert_one_editor_for_the_users_key()

    def test_a_key_the_relay_did_not_see_opens_the_editor_after_the_quiet_time(self):
        self.queue_two_keys()
        with self.codex_starts_the_editor() as (start, user_editor, draft):
            start()
            self.ago(bridge.LEFTOVER_SECONDS + 1)
            start()
            user_editor.assert_called_once_with([str(draft)])

    def test_the_users_key_is_recognized_in_every_form_the_terminal_sends(self):
        self.queue_two_keys()
        for data, typed in ((b'\x07', True),
                            (b'\x1b[103;5u', True),  # kitty keyboard protocol
                            (b'\x1b[103;133u', True),  # the same with Num Lock on
                            (b'\x1b[1087::103;5u', True),  # Cyrillic layout
                            (b'\x1b[27;5;103~', True),  # modifyOtherKeys
                            (b'\x1b[103;5:3u', False),  # release
                            (b'g', False),
                            (b'\x1b]11;rgb:0000/0000/0000\x07', False)):  # the terminal's colour answer
            with self.subTest(data=data):
                self.box.retry = 0.0
                self.relay.user_input(data)
                self.assertEqual(self.box.retry == bridge.USER_KEY, typed)

    def test_second_queued_key_stays_quiet_when_the_first_editor_could_not_write(self):
        draft = self.codex_draft()
        editor = load_codex_editor()
        self.queue_two_keys()
        with patch.object(editor.sys, 'argv', ['codex-editor', str(draft)]), \
                patch.object(editor.os, 'isatty', return_value=True), \
                patch.object(bridge, 'user_editor') as user_editor, \
                patch.object(bridge, 'fill_draft', side_effect=OSError):
            self.assertEqual(editor.main(), 1)
            second = editor.main()
            user_editor.assert_not_called()
            self.assertEqual(second, 0)


if __name__ == '__main__':
    unittest.main()
