# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The offline Codex retry must stop when the handover is reported as not taken."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
import relay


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


if __name__ == '__main__':
    unittest.main()
