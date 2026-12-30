# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""macOS trial: the unchanged dictation window (voice.py) on GTK's macOS backend.

Where the hosted Mac has no hands, $HOME/trial-auto drives the window's own buttons: record, wait until the test
sentence was played, done. Markers in $HOME tell the driver what to do next.
"""
import os
from pathlib import Path
import sys
import time
import types

started = time.monotonic()
# GTK's GPU renderer showed the window only after about 24 s on the hosted Mac, cairo after 0.8 s.
os.environ['GSK_RENDERER'] = 'cairo'

import mac

backend = mac.apply()
HOME = Path.home()
source = (mac.REPO / 'voice.py').read_text(encoding='utf-8')
wayland = "os.environ['GDK_BACKEND'] = 'wayland'"
assert wayland in source
voice = types.ModuleType('voice')
voice.__file__ = str(mac.REPO / 'voice.py')
sys.modules['voice'] = voice
exec(compile(source.replace(wayland, "os.environ['GDK_BACKEND'] = 'macos'"), voice.__file__, 'exec'), voice.__dict__)
voice.harden_process = backend.harden_process = lambda: (os.umask(0o077), mac.disable_core_dumps(), os.chdir('/'))


def log(text):
    with open(HOME / 'window.log', 'a', encoding='utf-8') as f:
        f.write(f'{time.monotonic() - started:6.1f} s  {text}\n')


def drive(window):
    step = ['start']
    seen = set()

    def tick():
        for name, true in (('shown', window.shown_at is not None), ('audio ready', window.audio is not None),
                           ('input ready', window.shown_at is not None and window.input_ready())):
            if true and name not in seen:
                seen.add(name)
                log(name)
        if step[0] == 'start' and window.input_ready() and window.audio is not None:
            if window.state == voice.WindowState.PAUSE:
                window.click_record()
            step[0] = 'record'
        elif step[0] == 'record' and window.state == voice.WindowState.RECORD:
            (HOME / 'recording').touch()
            step[0] = 'wait'
        elif step[0] == 'wait' and (HOME / 'played').exists():
            window.click_done()
            step[0] = 'done'
        if (window.state, step[0]) not in seen:
            seen.add((window.state, step[0]))
            log(f'state {window.state}, driver {step[0]}')
        return True

    voice.GLib.timeout_add(500, tick)


run = voice.VoiceWindow.run


def traced(window):
    log(f'window built, display {window.window.get_display().__class__.__name__}, layered {window.layered}')
    if (HOME / 'trial-auto').exists():
        drive(window)
    return run(window)


voice.VoiceWindow.run = traced
try:
    code = voice.main()
except BaseException as exc:
    log(f'window failed: {exc!r}')
    raise
log(f'window ended {code}')
sys.exit(code)
