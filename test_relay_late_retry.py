# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The offline Codex retry must stop when the handover is reported as not taken, and a key it queued too many
must not open the user's editor."""
import os
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch

import bridge
import relay


def load_codex_editor():
    loader = SourceFileLoader('codex_editor', str(Path(__file__).with_name('codex-editor')))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class CodexLateRetryTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        runtime = patch.object(bridge, 'runtime_dir', return_value=Path(self.folder.name))
        runtime.start()
        self.addCleanup(runtime.stop)
        self.path = Path(self.folder.name) / 'pending'
        bridge.write_pending(self.path, b'Hallo')
        agent = bridge.AGENTS['codex']
        self.relay = relay.Relay(agent.host, ['/bin/true'], agent.key, retry_key=agent.retry_key)
        with patch.object(self.relay, 'report'), patch.object(relay.time, 'monotonic', return_value=100.0):
            self.relay.deliver(self.path)
        self.relay.to_agent.clear()

    def check_at(self, elapsed):
        with patch.object(self.relay, 'report'), patch.object(relay.time, 'monotonic', return_value=100.0 + elapsed):
            self.relay.check_delivery()

    def test_blocked_retry_does_not_fire_at_or_after_not_taken(self):
        with patch.object(self.relay, 'blocked', return_value=bridge.WaitReason.EDITOR):
            self.check_at(2.0)
        self.check_at(6.0)
        self.check_at(7.0)
        self.assertEqual(bytes(self.relay.to_agent), b'')
        self.assertEqual(self.relay.reported, bridge.RelayState.NOT_TAKEN)

    def test_retry_waits_while_claim_and_returned_pending_file_coexist(self):
        claim = bridge.taking_path(self.path)
        self.path.rename(claim)
        bridge.write_pending(self.path, b'Hallo')
        self.check_at(2.0)
        self.assertEqual(bytes(self.relay.to_agent), b'')

    def test_retry_does_not_refresh_an_old_pending_file(self):
        old = 1_000_000_000
        relay.os.utime(self.path, (old, old))
        self.check_at(2.0)
        self.check_at(4.5)
        self.assertEqual(self.path.stat().st_mtime, old)
        self.assertEqual(bytes(self.relay.to_agent), b'')

    def test_retry_does_not_take_a_returned_dictation(self):
        with patch.dict(os.environ, {'WHISPTASTIC_RELAY': self.relay.relay_id}):
            path = bridge.pending_path(self.relay.relay_id, create=True)
            bridge.write_pending(path, b'Hallo')
            self.relay.delivery = (path, 108.0, 100.0)
            self.assertEqual(bridge.take_pending(), b'Hallo')
            bridge.give_back(b'Hallo')
            self.check_at(2.0)
            self.check_at(4.5)
            self.assertEqual(bytes(self.relay.to_agent), b'')
            self.assertIsNone(bridge.take_pending())

    def queue_two_keys(self):
        """A stalled Codex: the dictation is pending and the relay has pressed the editor key twice."""
        path = bridge.pending_path(self.relay.relay_id, create=True)
        bridge.write_pending(path, b'Hallo')
        self.relay.delivery = (path, 108.0, 100.0)
        self.check_at(2.0)
        self.assertEqual(bytes(self.relay.to_agent), self.relay.editor_key)

    def codex_draft(self):
        home = Path(self.folder.name) / 'codex'
        (home / 'editor').mkdir(parents=True, mode=0o700)
        draft = home / 'editor' / '.tmpabc123.md'
        draft.touch(mode=0o600)
        environment = patch.dict(os.environ, {'CODEX_HOME': str(home), 'WHISPTASTIC_RELAY': self.relay.relay_id})
        environment.start()
        self.addCleanup(environment.stop)
        return draft

    def test_second_queued_key_leaves_the_draft_and_the_users_key_still_opens_the_editor(self):
        draft = self.codex_draft()
        editor = load_codex_editor()
        self.queue_two_keys()
        with patch.object(editor.sys, 'argv', ['codex-editor', str(draft)]), \
                patch.object(editor.os, 'isatty', return_value=True), \
                patch.object(editor, 'user_editor') as user_editor:
            self.assertEqual(editor.main(), 0)
            written = draft.read_bytes()
            self.assertIn(b'Hallo', written)
            second = editor.main()
            user_editor.assert_not_called()
            self.assertEqual(second, 0)
            self.assertEqual(draft.read_bytes(), written)
            # Later than any queued key: this one is the user's own.
            os.utime(bridge.retry_mark(self.relay.relay_id), (1, 1))
            editor.main()
            user_editor.assert_called_once_with([str(draft)])
            # Closing that editor must not make the next key count as a queued one.
            editor.main()
            self.assertEqual(user_editor.call_count, 2)

    def test_second_queued_key_stays_quiet_when_the_first_editor_could_not_write(self):
        draft = self.codex_draft()
        editor = load_codex_editor()
        self.queue_two_keys()
        with patch.object(editor.sys, 'argv', ['codex-editor', str(draft)]), \
                patch.object(editor.os, 'isatty', return_value=True), \
                patch.object(editor, 'user_editor') as user_editor, \
                patch.object(editor, 'fill_draft', side_effect=OSError):
            self.assertEqual(editor.main(), 1)
            second = editor.main()
            user_editor.assert_not_called()
            self.assertEqual(second, 0)


if __name__ == '__main__':
    unittest.main()
