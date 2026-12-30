# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""macOS trial: the unchanged Claude Code editor adapter. Notes where Claude puts its draft."""
from pathlib import Path
import runpy
import sys

import mac

mac.apply()
with open(Path.home() / 'editor.log', 'a', encoding='utf-8') as f:
    f.write(f'draft file {sys.argv[1:]}\n')
try:
    runpy.run_path(str(mac.REPO / 'agent-editor'), run_name='__main__')
except SystemExit as end:
    with open(Path.home() / 'editor.log', 'a', encoding='utf-8') as f:
        f.write(f'adapter exit {end.code}\n')
    raise
