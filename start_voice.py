#!/usr/bin/python3 -EsB
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
# Python never caches the main script: started from here, voice.py loads the bytecode the installer compiled.
import sys

import voice

sys.argv[0] = voice.__file__
sys.exit(voice.main())
