# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""macOS trial: the unchanged terminal relay behind the stand-ins of mac.py. Usage as relay.py."""
import runpy
import sys

import mac

mac.apply()
sys.path.remove(str(mac.HERE))  # this file must not stand in for the real relay module
import relay  # noqa: E402

relay.children = mac.children
sys.exit(relay.main(sys.argv))
