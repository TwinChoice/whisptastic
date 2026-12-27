# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from unittest.mock import patch

import relay


class RelayStartTests(unittest.TestCase):
    @patch.object(relay.os, 'isatty', return_value=True)
    @patch.object(relay.Relay, 'run', autospec=True, return_value=0)
    def test_codex_starts_with_editor_key_retry(self, run, isatty):
        self.assertEqual(relay.main(['relay.py', '--agent', 'codex', '--', '/bin/true']), 0)
        self.assertTrue(run.call_args.args[0].retry_key)
