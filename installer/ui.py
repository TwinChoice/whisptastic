# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""What the installer prints: the eight stages, their lines, the live progress line and the summary.

Installing says one line per passed stage, so a stage's lines wait: a TODO, conflict or error prints the heading and
all of them, a passing stage prints only its notes. --check prints everything as it comes.
"""
import os
import re
import sys
import threading
import time

from .base import complain, disp, put_out, run, say

# One list defines both stage numbering (== N/total Title) and the closing summary row labels.
STAGES = [
    ('System', 'System packages and environment'),
    ('Conflicts', 'Conflict check'),
    ('Speech engine', 'Speech engine'),
    ('Models', 'Models'),
    ('Program files', 'Program files'),
    ('Launchers, menu', 'Launchers, icon, menu entry'),
    ('Agents', 'Agent integrations'),
    ('Opens', 'Does it open?'),
]


class Stage:
    def __init__(self, short='', title=''):
        self.short, self.title = short, title
        self.todos = self.conflicts = self.failures = 0
        self.first_open = ''
        self.note = ''


class UI:
    spinner = None  # a run that stops before setup() still cleans up

    def setup(self):
        is_tty = sys.stdout.isatty()
        color_err = sys.stderr.isatty() and not os.environ.get('NO_COLOR') and os.environ.get('TERM', 'dumb') != 'dumb'
        # Redrawing a live progress line emits CSI K (ESC), so NO_COLOR and TERM=dumb stay plain text too.
        self.live = run.KEY_COLOR
        utf8 = re.search('utf.*8', run.LOCALE, re.I)
        self.sep = '·' if utf8 else '-'
        self.frames = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏' if utf8 else '-\\|/'
        color = (lambda code: f'\033[{code}m') if run.KEY_COLOR else (lambda code: '')
        self.RST, self.H, self.HN, self.OK = color('0'), color('1'), color('1;36'), color('32')
        self.TODO, self.INFO, self.ERR, self.DIM, self.SPIN = (color('1;33'), color('34'), color('1;31'), color('2'),
                                                              color('36'))
        color = (lambda code: f'\033[{code}m') if color_err else (lambda code: '')
        self.E_RST, self.E_ERR, self.E_STOP, self.E_DIM = color('0'), color('1;31'), color('1;33'), color('2')
        self.columns = 100
        if is_tty:
            columns = os.environ.get('COLUMNS', '')
            if columns.isdigit() and int(columns) >= 40:
                self.columns = int(columns)
            else:
                try:
                    width = os.get_terminal_size(sys.stdout.fileno()).columns
                    if width >= 40:
                        self.columns = width
                except OSError:
                    pass
        self.stages = list(STAGES)
        self.index = 0
        self.records = {}
        self.substep = ''
        self.shown = True
        self.held, self.notes = [], []
        self.direct = False  # notes about a key press belong under its prompt
        self.todos = self.conflicts = self.failures = 0
        self.changed_todos = 0  # those of todos that a repair by the installed copy cannot close

    # One line each

    def _hold(self, lines, line):
        """False when the stage already shows its lines."""
        if self.shown or (lines is self.notes and self.direct):
            return False
        lines.append(line)
        return True

    def reveal(self):
        if self.shown:
            return
        self.shown = True
        self.heading()
        for line in self.held + self.notes:
            say(line)

    def heading(self):
        stage = self.records[self.index]
        say(f'\n{self.HN}== {self.index}/{len(self.stages)}{self.RST} {self.H}{stage.title}{self.RST}')

    def close_stage(self):
        if self.shown:
            return
        self.shown = True
        name = self.records[self.index].short.replace('Launchers, menu', 'Launchers and menu')
        say(f'  {self.OK}ok{self.RST}    {self.index}/{len(self.stages)} {name}')
        for line in self.notes:
            say(line)

    def step(self):
        if self.index:
            self.close_stage()
        self.index += 1
        self.records[self.index] = Stage(*self.stages[self.index - 1])
        self.substep = ''
        self.held, self.notes = [], []
        self.shown = run.CHECK
        if run.CHECK:
            self.heading()

    @property
    def stage(self):
        return self.records[self.index]

    def ok(self, text):
        line = f'  {self.OK}ok{self.RST}    {disp(text)}'
        if not self._hold(self.held, line):
            say(line)

    def info(self, text):
        line = f'  {self.INFO}info{self.RST}  {disp(text)}'
        if not self._hold(self.notes, line):
            say(line)

    def detail(self, text):
        """Nothing to act on: only --check reads it."""
        if run.CHECK:
            self.info(text)

    def changed(self, text):
        """One of the user's own files: said in a passed stage too."""
        if run.CHECK:
            self.ok(text)
        else:
            self.info(text)

    def _open(self, message):
        if self.index and not self.stage.first_open:
            self.stage.first_open = message

    def _count_todo(self, count):
        self.todos += count
        if self.index:
            self.stage.todos += count

    def todo(self, text):
        self.reveal()
        message = disp(text)
        say(f'  {self.TODO}TODO{self.RST}  {message}')
        self._count_todo(1)
        self._open(message)

    def todo_group(self, count, summary_note, lead, items=()):
        self.reveal()
        line, first = f'        {disp(lead)}', True

        def flush(line, first):
            say(f'  {self.TODO}TODO{self.RST}  {line[8:]}' if first else line)

        for item in items:
            if len(line) + 1 + len(item) <= self.columns:
                line += f' {item}'
            else:
                flush(line, first)
                first = False
                line = f'        {item}'
        flush(line, first)
        self._count_todo(count)
        self._open(summary_note)

    def conflict(self, text):
        self.reveal()
        message = disp(text)
        complain(f'  {self.E_ERR}CONFLICT{self.E_RST}  {message}')
        self.conflicts += 1
        self.stage.conflicts += 1
        self._open(message)

    def fail_item(self, text):
        self.reveal()
        message = disp(text)
        complain(f'  {self.E_ERR}FAIL{self.E_RST}  {message}')
        self.failures += 1
        self.stage.failures += 1
        self._open(message)

    def fail(self, text):
        self.stop_progress()
        if self.live and self.substep:
            put_out('\r\033[K')
        self.reveal()
        complain(f'  {self.E_ERR}ERROR{self.E_RST} {disp(text)}')
        raise SystemExit(1)

    # The live progress line of a long step

    def start_progress(self, label, mode, watch_file, expected_bytes, read_from):
        self.spinner = Spinner(self, label, mode, watch_file, expected_bytes, read_from)
        self.spinner.start()

    def stop_progress(self):
        if self.spinner:
            self.spinner.finish()
            self.spinner = None

    def summary(self):
        say(f'\n{self.H}Summary{self.RST}')
        open_stages = 0
        for number in range(1, len(self.stages) + 1):
            stage = self.records[number]
            head = f'  {number} {stage.short:<16} '
            note = f'  {stage.first_open}' if stage.first_open else ''
            if stage.failures:
                say(f'{head}{self.ERR}{stage.failures:2d} failed{self.RST}{note}')
            elif stage.conflicts:
                word = 'conflicts' if stage.conflicts > 1 else 'conflict'
                say(f'{head}{self.ERR}{stage.conflicts:2d} {word}{self.RST}{note}')
            elif stage.todos:
                say(f'{head}{self.TODO}{stage.todos:2d} open{self.RST}' + (f' {note}' if note else ''))
            else:
                word = 'none' if number == 2 else 'ok'
                extra = f'       {stage.note}' if stage.note and number != 2 else ''
                say(f'{head}  {self.OK}{word}{self.RST}{extra}')
                continue
            open_stages += 1
        return open_stages


class Spinner(threading.Thread):
    """Percent of the build log or of a growing file, and the time so far."""

    def __init__(self, ui, label, mode, watch_file, expected_bytes, read_from):
        super().__init__(daemon=True)
        self.ui, self.label, self.mode = ui, label, mode
        self.watch_file, self.expected, self.read_from = watch_file, expected_bytes, read_from
        self.began = time.monotonic()
        self.done = threading.Event()
        self.best, self.hide = -1, False

    def finish(self):
        self.done.set()
        self.join()

    def from_log(self):
        try:
            with open(run.BUILD_LOG, 'rb') as log:
                log.seek(self.read_from)
                new = log.read()
        except OSError:
            return ''
        self.read_from += len(new)
        for line in new.split(b'\n'):
            percent = None
            found = re.search(rb'\[\s*(\d{1,3})%\]', line)
            if found:
                percent = int(found[1])
            else:
                found = re.search(rb'\[\s*(\d+)/(\d+)\]', line)
                if found and 0 < int(found[2]) >= int(found[1]):
                    percent = int(found[1]) * 100 // int(found[2])
            if percent is not None and 0 <= percent <= 100:
                if percent > self.best:
                    self.best, self.hide = percent, False
                elif percent < self.best == 100:
                    self.hide = True
        return f'{self.best}%' if self.best >= 0 and not self.hide else ''

    def from_file(self):
        try:
            size = os.stat(self.watch_file).st_size
        except OSError:
            return ''
        if not size or self.expected <= 0:
            return ''
        percent = min(size * 100 // self.expected, 100)
        if self.expected >= 1000000:
            return f'{percent}% ({size // 1000000}/{(self.expected + 500000) // 1000000} MB)'
        return f'{percent}%'

    def run(self):
        ui, index = self.ui, 0
        while not self.done.is_set():
            percent = self.from_log() if self.mode == 'log' else self.from_file() if self.mode == 'file' else ''
            seconds = int(time.monotonic() - self.began)
            frame = ui.frames[index % len(ui.frames)]
            index += 1
            left = f'  {frame}     {self.label}' + (f'   {percent}' if percent else '')
            pad = ' ' * max(58 - len(left), 2)
            middle = f'   {ui.H}{percent}{ui.RST}' if percent else ''
            put_out(f'\r\033[K  {ui.SPIN}{frame}{ui.RST}     {self.label}{middle}{pad}'
                    f'{ui.DIM}{seconds // 60}:{seconds % 60:02d}{ui.RST}')
            self.done.wait(0.2)


ui = UI()
