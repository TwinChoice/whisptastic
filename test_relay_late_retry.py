# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""The offline Codex retry must stop when the handover is reported as not taken."""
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

    def test_retry_refreshes_pending_time_and_skips_failed_refresh(self):
        old = 1_000_000_000
        relay.os.utime(self.path, (old, old))
        self.check_at(2.0)
        self.assertGreater(self.path.stat().st_mtime, old)
        self.assertEqual(bytes(self.relay.to_agent), b'\x07')
        with patch.object(relay.os, 'utime', side_effect=OSError('unavailable')):
            self.check_at(4.5)
        self.assertEqual(bytes(self.relay.to_agent), b'\x07')


if __name__ == '__main__':
    unittest.main()
