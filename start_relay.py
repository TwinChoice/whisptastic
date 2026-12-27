#!/usr/bin/python3 -EsB
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
# Python never caches the main script: started from here, relay.py loads the bytecode the installer compiled.
import sys

import relay

sys.argv[0] = relay.__file__
sys.exit(relay.main(sys.argv))
