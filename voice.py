# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""Whisptastic: Wayland dictation. A bound harness receives a draft via a private pipe."""
import argparse
import cairo
import errno
import fcntl
import math
from collections import deque, namedtuple
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import stat
import struct
import sys
import termios
import threading
import time

from bridge import (AGENTS, KEEP_SECONDS, RELAY_REASONS, RELAY_STATES, TERMINAL_KEYS, RelayState, Spare, TextEnum,
                    WaitReason)
from i18n import t
import dictionary
import ipc
import opencheck
from hotkey import RIGHT_CTRL_HOLD_MS, right_ctrl_dictation
import i18n
import keytest
import sound
from backend import (AlreadyOpen, Audio, AudioInventory, HOLD_SECONDS, NO_SIGNAL_SECONDS, NoMicrophone, RATE,
                     SilentRecording, VoiceError, audio_inventory, engine_options, harden_process, is_wsl, lock_runtime,
                     microphone_choices, resolve_microphone, runtime_dir)

MAC = sys.platform == 'darwin'
WSL = not MAC and is_wsl()
os.environ['GDK_BACKEND'] = 'macos' if MAC else 'wayland'
if MAC:
    import macos
    # GTK's GPU renderer showed the window only after about 24 s on a hosted Mac, cairo after 0.8 s.
    os.environ['GSK_RENDERER'] = 'cairo'
elif WSL:
    # WSLg's default renderer falls back to software GL and contends with speech recognition; cairo is lighter.
    os.environ.setdefault('GSK_RENDERER', 'cairo')
os.environ['GTK_IM_MODULE'] = 'simple'
# The launcher preloads gtk4-layer-shell (it must be loaded before libwayland). Only then the floating
# layer is used; the variable is dropped at once so no child process ever inherits it.
LAYER_LIBS = tuple(f'{folder}/libgtk4-layer-shell.so.0' for folder in ('/usr/lib64', '/usr/lib/x86_64-linux-gnu', '/usr/lib'))
LAYER_PRELOADED = any(entry in LAYER_LIBS for entry in os.environ.pop('LD_PRELOAD', '').split(':'))
import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Pango', '1.0')
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import Gdk, GdkPixbuf, GLib, GLibUnix, GObject, Gtk, Pango

add_unix_signal = GLibUnix.signal_add if hasattr(GLibUnix, 'signal_add') else GLib.unix_signal_add

LayerShell = None
if LAYER_PRELOADED:
    try:
        gi.require_version('Gtk4LayerShell', '1.0')
        from gi.repository import Gtk4LayerShell as LayerShell
    except (ValueError, ImportError):
        LayerShell = None


def compositor():
    """The program behind this Wayland display, by its socket: the service hands windows no desktop variables."""
    try:
        with socket.socket(socket.AF_UNIX) as display:
            display.settimeout(1)
            display.connect(str(runtime_dir() / os.environ.get('WAYLAND_DISPLAY', 'wayland-0')))
            pid = struct.unpack('3i', display.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
        return Path(f'/proc/{pid}/comm').read_text().strip()
    except (OSError, VoiceError):
        return ''


def layer_keyboard():
    """The floating layer's keyboard mode while it takes keys. sway (measured with 1.12) takes the keyboard back from an
    ON_DEMAND layer as soon as it shows, which pauses a Right Ctrl recording at once; only EXCLUSIVE keeps it there."""
    mode = LayerShell.KeyboardMode
    return mode.EXCLUSIVE if compositor() == 'sway' else mode.ON_DEMAND


# Wayland app id = desktop file name, so KDE shows the Whisptastic icon and groups windows correctly.
APP_ID = 'whisptastic'
APP_NAME = 'Whisptastic'
GLib.set_prgname(APP_ID)
GLib.set_application_name(APP_NAME)
Gtk.Window.set_default_icon_name(APP_ID)
MARK = Path(__file__).with_name('whisptastic-mark.svg')
MARK_SIZE = (40, 22)  # the mark's viewBox is 232.3 x 129.5

COPIED_SECONDS = 45  # s the standalone preview stays open after the whole text was copied; the copy outlives the window
SPARE_SECONDS = 600  # s a spare window waits before it gives its ~26 MiB back: longer than most agent answers
PREVIEW_SECONDS = 300  # s without a copy until the standalone preview covers its text, for an unattended screen
ENTER = (Gdk.KEY_Return, Gdk.KEY_KP_Enter)
MODIFIERS = (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK |
             Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.SHIFT_MASK)
RESET = (Gdk.KEY_BackSpace,)
ACTIVATION_GRACE = 0.4  # s after the window first gets focus in which keys are ignored
RIGHT_CTRL_HOLD_SECONDS = RIGHT_CTRL_HOLD_MS / 1000.0
TERMINAL_HOLD_CHECK_MS = 50  # after the window got the keyboard: the compositor's modifier state is in by then
WSL_HOLD_GRACE_SECONDS = 1.0  # WSLg/RDP may lag in delivering wl_keyboard.modifiers after focus; poll until seen
TERMINAL_HOLD = -1  # record_key of a hold that began in the terminal: no key code of this window, the release comes
                    # from the relay (rctrl_release) or as Control_R once the window has the keyboard
RESET_CONFIRM_SECONDS = 30  # from this much audio on, Backspace must be pressed twice
RESET_CONFIRM_WINDOW = 2.5  # s to press Backspace the second time
LIMIT_WARNING = 60  # s before the total limit a warning appears
# tap: Space starts, Space stops and transcribes. pause: Space toggles recording, only Enter
# transcribes. hold: push-to-talk.
MODES = {'pause': 'mode.pause', 'tap': 'mode.tap', 'hold': 'mode.hold'}  # i18n keys
DEFAULT_MODE = 'pause'
SPACE_HINT = {'tap': 'hint.tap', 'pause': 'hint.pause', 'hold': 'hint.hold'}  # i18n keys
MODE_NOTE_SECONDS = 2  # s the footer names the Space mode when switching it changes no footer word
# px of the standard view: the widest state in both languages, so the window keeps its width from state to state
STUDIO_WIDTH = 484
VIEWS = ('studio', 'pill')  # shown as Standard / Mini; settings.json "start_view" picks one, P toggles
PLACEMENTS = ('top', 'center', 'bottom', 'last')  # settings.json "placement"; last = where it was dragged to
DEFAULT_PLACEMENT = 'last'  # the behaviour before the setting existed
DRAG_THRESHOLD = 4  # px; less is a click with a shaky hand and moves nothing
LAYER_BOTTOM = 28  # px between the floating layer and the bottom screen edge
LAYER_EDGE = 8  # px the layer keeps from the left and right screen edges
START_LIMIT = 3  # s after its key a start that waits for the devices is given up ...
START_FRESH = 1  # ... but never when they answer within this time: then the window came late, not PipeWire
MIC_WAIT = 0.1  # s the window waits for the devices (usually 0.02 s) before it goes on without them
PLACE_RETRY_MS = 16  # first placement retries about once per frame ...
PLACE_TRIES = 30  # ... for at most ~0.5 s, then the layer shows anyway
DEFAULT_POSITION = 0.5  # horizontal centre of the layer as a share of the monitor width
# Opacity until placed. Not 0: KWin reports the monitor (wl_surface.enter) only once a surface shows something,
# and without a monitor Whisptastic cannot place itself; with several screens it then stayed bottom left.
# 1 % is not visible; placing took 0.4-0.5 s from start in the live test. If no monitor is known after PLACE_TRIES,
# the layer shows where it is, and the next enter-monitor event places it.
HIDDEN_OPACITY = 0.01
WAVE_BARS = 128  # 25 ms per point: the last ~3 s of speech
NOISE_WINDOW = 120  # 3 s of 25 ms frames; quietest 10 % = room noise, loudest 10 % = full height
WAVE_SPEECH_SPREAD = 8.0  # dB between the two: speech swings further, room noise and hum stay within this
WAVE_SPEECH_DEPTH = 12.0  # dB below the loudest 10 % that always show while someone speaks
WAVE_GATE = 4.0  # dB above the tracked noise that still shows as flat
MUTED_DB = -72.0  # a muted mic delivers about -84 dBFS; a real room is near -50
MUTED_TICKS = 80  # 2 s of 25 ms frames
WAVE_MIN_SPAN = 14.0  # dB from flat to full height at least, so noise never fills the meter
WAVE_CURVE = 0.7  # < 1 lifts quiet syllables so soft speech moves the wave visibly
# 5-token palette (rgb 0..1) mirroring voice.css (--ink, --accent, --signal), zero gradients.
PALETTE = {
    'dark': {
        'ink': (0.933, 0.945, 0.965),
        'accent': (0.176, 0.643, 0.973),
        'signal': (0.898, 0.282, 0.365),
    },
    'light': {
        'ink': (0.078, 0.094, 0.125),
        'accent': (0.039, 0.400, 0.761),
        'signal': (0.784, 0.157, 0.243),
    },
}


class WindowState(TextEnum):
    PAUSE = 'pause'
    RECORD = 'record'
    TRANSCRIBE = 'transcribe'
    HANDED = 'handed'
    PREVIEW = 'preview'
    ERROR = 'error'
    CLOSED = 'closed'


class DotMode(TextEnum):
    IDLE = 'idle'
    PAUSED = 'paused'
    CONNECTING = 'connecting'
    LIVE = 'live'
    PROCESSING = 'processing'
    DONE = 'done'
    FAILED = 'failed'
    ALERT = 'alert'


CLOSE_CONFIRM_STATES = frozenset({WindowState.RECORD, WindowState.PAUSE, WindowState.TRANSCRIBE})
RESET_BLOCKED_STATES = frozenset({WindowState.PREVIEW, WindowState.CLOSED, WindowState.HANDED})
RECORD_OR_PAUSE = frozenset({WindowState.RECORD, WindowState.PAUSE})
KEY_IGNORED_STATES = frozenset({WindowState.TRANSCRIBE, WindowState.ERROR, WindowState.CLOSED})

DOT_COLOUR = {
    DotMode.IDLE: 'ink', DotMode.PAUSED: 'ink', DotMode.CONNECTING: 'signal', DotMode.LIVE: 'signal',
    DotMode.PROCESSING: 'accent', DotMode.DONE: 'accent', DotMode.FAILED: 'signal', DotMode.ALERT: 'signal',
}
DOT_PULSE = 1.6  # s per ring of the live indicator
SETTINGS = i18n.SETTINGS
ALERT_SECONDS = 30  # a handover error stays this long after the text went to the relay, unless closed with ×


# Settings that must be text. A hand-edited list or number there falls back to the default instead of
# breaking the start (a list cannot even be looked up in a dict).
TEXT_SETTINGS = ('space_mode', 'placement', 'start_view', 'microphone', 'microphone_title', 'model', 'ui_language',
                 'error_sound')


def load_settings():
    data = i18n.read_settings(SETTINGS)
    return {key: value for key, value in data.items() if key not in TEXT_SETTINGS or isinstance(value, str)}


def spoken_symbols(settings):
    """Spoken symbols on or off. Only true/false count, as for gpu: another type, written by hand, keeps the default."""
    value = settings.get('spoken_symbols')
    return value if isinstance(value, bool) else True


# macOS grants the microphone to the app a process was started from, so there the window records itself.
RECORDS_IN_WINDOW = MAC


def open_dictation(runtime, host):
    """(lock, audio) of the computer's one dictation; AlreadyOpen while another one runs. The dictation daemon holds
    it, records and recognizes; this window only shows it. See RECORDS_IN_WINDOW for the exception."""
    if RECORDS_IN_WINDOW:
        lock = lock_runtime(runtime)
        try:
            return lock, Audio(runtime)
        except BaseException:
            os.close(lock)
            raise
    return None, ipc.RemoteAudio(host)


def dictation_words():
    """The dictionary for a take: the user's file plus the built-in spoken symbols unless switched off."""
    return dictionary.load(symbols=spoken_symbols(load_settings()))


def save_settings(**changes):
    path = SETTINGS
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.is_symlink() and path.is_file():
            path = path.resolve()  # settings.json kept elsewhere, such as in a dotfiles folder: the link stays
        saved = i18n.parse_settings(path)
        broken = saved is None and os.path.lexists(path)
        data = {**(saved or {}), **changes}
        backup = (lambda: os.rename(path, unused_backup(path))) if broken else None
        i18n.write_private(path, json.dumps(data, indent=2).encode('utf-8'), before_replace=backup)
    except OSError:
        pass  # a preference must never break dictation


def unused_backup(path):
    """settings.json.broken, then .broken-2 and so on: a second typing mistake never replaces the first backup."""
    backup, n = path.with_name(f'{path.name}.broken'), 2
    while os.path.lexists(backup):
        backup, n = path.with_name(f'{path.name}.broken-{n}'), n + 1
    return backup


def label(text='', style='', wrap=False):
    widget = Gtk.Label(label=text, xalign=0, wrap=wrap)
    if style:
        widget.add_css_class(style)
    return widget


class KeyText(Gtk.TextView):
    """Wrapping text with actual key widgets, so inline keys use the same style as the window hints."""

    def __init__(self, text='', style=''):
        super().__init__(editable=False, cursor_visible=False, focusable=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.set_pixels_above_lines(4)
        self.set_pixels_below_lines(4)
        self.add_css_class('voice-key-text')
        if style:
            self.add_css_class(style)
        self.value = ''
        self.set_text(text)

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            minimum, natural, *_ = Gtk.TextView.do_measure(self, orientation, for_size)
            return minimum, natural, -1, -1
        # TextView validates anchored widgets only during allocation, too late for the first size request.
        buf = self.get_buffer()
        text = buf.get_slice(*buf.get_bounds(), True)
        height = offset = 0
        for paragraph in text.split('\n'):
            height += self._paragraph_height(paragraph, offset, for_size)
            offset += len(paragraph) + 1
        return height, height, -1, -1

    def _paragraph_height(self, text, offset, for_size):
        layout = self.create_pango_layout(text)
        layout.set_wrap(Pango.WrapMode.WORD_CHAR)
        if for_size >= 0:
            layout.set_width(max(1, for_size - 1) * Pango.SCALE)  # TextView reserves one cursor pixel.
        attrs = Pango.AttrList()
        for index, char in enumerate(text):
            if char != '\ufffc':
                continue
            anchor = self.get_buffer().get_iter_at_offset(offset + index).get_child_anchor()
            if not anchor:
                continue
            child = anchor.get_widgets()[0]
            rect = Pango.Rectangle()
            width = child.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
            rect.width = width * Pango.SCALE
            rect.height = child.measure(Gtk.Orientation.VERTICAL, width)[1] * Pango.SCALE
            rect.y = -rect.height
            shape = Pango.attr_shape_new(rect, rect)
            shape.start_index = len(text[:index].encode())
            shape.end_index = shape.start_index + len(char.encode())
            attrs.insert(shape)
        layout.set_attributes(attrs)
        height = (layout.get_size()[1] + Pango.SCALE // 2) // Pango.SCALE
        return height + self.get_pixels_above_lines() + self.get_pixels_below_lines()

    def set_text(self, text):
        self.value = text
        self.update_property([Gtk.AccessibleProperty.LABEL], [text])
        buffer = self.get_buffer()
        buffer.set_text('')
        pos = 0
        for match in re.finditer(rf'{keytest.KEY_NAMES.pattern}|(?<!\S)[×⌫](?!\S)', text):
            end = buffer.get_end_iter()
            buffer.insert(end, text[pos:match.start()])
            anchor = buffer.create_child_anchor(buffer.get_end_iter())
            # A text-view anchor sits above the surrounding baseline; shift the visible key without enlarging its line.
            key = label(match.group(), 'voice-key')
            key.set_valign(Gtk.Align.START)
            key.set_margin_top(5)
            spacer = label(match.group(), 'voice-key')
            spacer.set_opacity(0)
            spacer.set_accessible_role(Gtk.AccessibleRole.PRESENTATION)
            overlay = Gtk.Overlay(child=spacer, overflow=Gtk.Overflow.VISIBLE)
            overlay.add_overlay(key)
            self.add_child_at_anchor(overlay, anchor)
            pos = match.end()
        buffer.insert(buffer.get_end_iter(), text[pos:])
        self.queue_resize()

    def get_text(self):
        return self.value

    def set_max_width_chars(self, count):
        self.set_size_request(count * 7, -1)

    def set_xalign(self, value):
        self.set_justification(Gtk.Justification.RIGHT if value >= 1 else Gtk.Justification.LEFT)


def key_words(text):
    box = Gtk.Box(spacing=3, valign=Gtk.Align.CENTER)
    pos = 0
    for match in keytest.KEY_NAMES.finditer(text):
        if text[pos:match.start()].strip():
            box.append(label(text[pos:match.start()].strip()))
        box.append(label(match.group(), 'voice-key'))
        pos = match.end()
    if text[pos:].strip():
        box.append(label(text[pos:].strip()))
    return box


def has_color_scheme():
    """True on GTK 4.20+, where @media (prefers-color-scheme) follows the desktop portal."""
    return (Gtk.get_major_version(), Gtk.get_minor_version()) >= (4, 20)


def theme():
    """'dark' or 'light' from the portal colour scheme (GTK 4.20+) or the GTK dark-theme setting."""
    settings = Gtk.Settings.get_default()
    if settings is None:
        return 'light'
    if has_color_scheme():
        return 'dark' if settings.props.gtk_interface_color_scheme == Gtk.InterfaceColorScheme.DARK else 'light'
    return 'dark' if settings.props.gtk_application_prefer_dark_theme else 'light'


def follow_theme(window, callback):
    """Run callback when the active light/dark theme changes, disconnected when window is destroyed."""
    settings = Gtk.Settings.get_default()
    if settings is None:
        return
    signal = 'notify::gtk-interface-color-scheme' if has_color_scheme() else 'notify::gtk-application-prefer-dark-theme'
    handler = settings.connect(signal, lambda *_: callback())
    window.connect('destroy', lambda *_: settings.handler_is_connected(handler) and settings.disconnect(handler))


STYLE = []  # the one CSS provider; kept alive for the property binding


def resolve_css(css, mode):
    """Resolve @media (prefers-color-scheme: light) and CSS variables for GTK below 4.20.
    GTK 4.16-4.19 ignores @media (keeping dark rules even when theme() is light) and GTK below 4.16 drops var()."""
    light = r'@media \(prefers-color-scheme: light\) \{((?:[^{}]|\{[^{}]*\})*)\}'
    css = re.sub(light, r'\1' if mode == 'light' else '', css)
    declaration = r'^[ \t]*(--[a-z0-9-]+):[ \t]*([^;]+);[ \t]*\r?\n?'
    tokens = dict(re.findall(declaration, css, re.M))  # the light block comes later and wins
    return re.sub(r'var\((--[a-z0-9-]+)\)', lambda m: tokens[m[1]], re.sub(declaration, '', css, flags=re.M))


def install_style(display):
    """Load voice.css once. A CssProvider resolves @media (prefers-color-scheme) from its own property,
    which does not follow the desktop by itself: bind it to the portal-backed GTK setting on GTK 4.20+,
    and load the resolved light or dark stylesheet on older GTK."""
    if STYLE:
        return
    provider = Gtk.CssProvider()
    settings = Gtk.Settings.get_default()
    path = Path(__file__).with_name('voice.css')
    if has_color_scheme():
        if settings is not None:
            settings.bind_property('gtk-interface-color-scheme', provider, 'prefers-color-scheme',
                                   GObject.BindingFlags.SYNC_CREATE)
        provider.load_from_path(str(path))
    else:
        raw_css = path.read_text()
        provider.load_from_string(resolve_css(raw_css, theme()))
        if settings is not None:
            settings.connect('notify::gtk-application-prefer-dark-theme',
                             lambda *_: provider.load_from_string(resolve_css(raw_css, theme())))
    # Own symbolic icons live in icons/ (only there, so no other file of the app can shadow a theme icon).
    Gtk.IconTheme.get_for_display(display).add_search_path(str(Path(__file__).with_name('icons')))
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    STYLE.append(provider)


def frame(window):
    """Client-side decoration without a title bar: .voice-surface draws the rounded card itself."""
    window.set_titlebar(Gtk.Box(css_classes=['voice-no-titlebar']))


CONTROLS = (Gtk.Button, Gtk.DropDown, Gtk.Switch, Gtk.SpinButton, Gtk.MenuButton, Gtk.TextView)


def point_at_controls(widget):
    """Clickable controls show the pointing hand; only the free surface shows the grab hand."""
    if isinstance(widget, CONTROLS):
        widget.set_cursor_from_name('text' if isinstance(widget, Gtk.TextView) else 'pointer')
        return
    child = widget.get_first_child()
    while child is not None:
        point_at_controls(child)
        child = child.get_next_sibling()


def icon_button(icon, tooltip, on_click, *styles):
    button = Gtk.Button(icon_name=icon, focusable=False, valign=Gtk.Align.CENTER,
                        css_classes=['voice-icon', *styles])
    button.set_tooltip_text(tooltip)
    button.update_property([Gtk.AccessibleProperty.LABEL], [tooltip.split(' (')[0]])
    button.connect('clicked', lambda *_: on_click())
    return button


def close_button(on_close):
    return icon_button('window-close-symbolic', t('tip.close'), on_close, 'voice-close')


def brand():
    """Mark + lower-case wordmark, as in the brand board."""
    box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
    if MARK.is_file():
        cache = {}

        def draw(area, cr, width, height):
            # Rendered at device pixels, so the mark stays sharp on scaled (HiDPI) screens.
            scale = area.get_scale_factor()
            if cache.get('scale') != scale:
                try:
                    cache['pixbuf'] = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                        str(MARK), width * scale, height * scale, True)
                except GLib.Error:
                    cache['pixbuf'] = None
                cache['scale'] = scale
            pixbuf = cache['pixbuf']
            if pixbuf is None:
                return
            cr.scale(1 / scale, 1 / scale)
            cr.translate((width * scale - pixbuf.get_width()) / 2, (height * scale - pixbuf.get_height()) / 2)
            Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0, 0)
            cr.paint()

        mark = Gtk.DrawingArea(content_width=MARK_SIZE[0], content_height=MARK_SIZE[1], valign=Gtk.Align.CENTER)
        mark.set_draw_func(draw)
        mark.set_accessible_role(Gtk.AccessibleRole.PRESENTATION)
        box.append(mark)
    box.append(label('whisptastic', 'voice-wordmark'))
    return box


def key_hint(key, action):
    group = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
    group.append(label(key, 'voice-key'))
    text = label(action, 'voice-hint')
    group.append(text)
    return group, text


def share(value, default):
    """A saved 0..1 share from settings.json, or the default for anything else."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
        return float(value)
    return default


def clamp_margin(value, span, size, edge=LAYER_EDGE):
    """Margin along one axis that keeps the layer fully inside `span`."""
    if span - size - 2 * edge <= 0:
        return max(0, (span - size) // 2)
    return int(round(max(edge, min(span - size - edge, value))))


def layer_margin(center, span, width, edge=LAYER_EDGE):
    """Left margin that puts the layer's centre at `center` (share of the monitor width), fully on screen."""
    return clamp_margin(center * span - width / 2, span, width, edge)



def placed_margin(placement, position, lift, area, size):
    """(left, bottom) margins for a placement: top/bottom centre with LAYER_BOTTOM to the screen edge,
    last = the stored centre share and lift (bottom margin as share of the free height)."""
    width, height = area
    if placement == 'top':
        return layer_margin(0.5, width, size[0]), clamp_margin(height - size[1] - LAYER_BOTTOM, height, size[1])
    if placement == 'center':
        return layer_margin(0.5, width, size[0]), clamp_margin((height - size[1]) / 2, height, size[1])
    if placement == 'bottom':
        return layer_margin(0.5, width, size[0]), clamp_margin(LAYER_BOTTOM, height, size[1])
    bottom = LAYER_BOTTOM if lift is None else lift * height
    return layer_margin(position, width, size[0]), clamp_margin(bottom, height, size[1])

def failure_reason(exc, fallback):
    if isinstance(exc, VoiceError):
        return str(exc)
    return t('error.no_space' if getattr(exc, 'errno', None) == errno.ENOSPC else fallback)


def clock(seconds):
    seconds = int(max(0, seconds))
    return f'{seconds // 60:02d}:{seconds % 60:02d}'


class FramePacer:
    """Plays 25 ms level frames out at their real rate. Audio arrives in bursts (about 43 ms unbuffered,
    128 ms through stdio) and is polled by a timer; releasing it evenly with a buffer of the largest recent poll
    plus one frame turns that into a steady 40 frames per second, with no more delay than bursts and polling force."""
    FRAME = 0.025
    PREBUFFER = 6  # most frames buffered: 150 ms, one 128 ms block plus margin
    MIN_PREBUFFER = 3  # 75 ms: one late timer tick must not run the buffer dry
    BURSTS = 20  # the largest of the last 20 polls (frames per add) sets the buffer
    MAX_QUEUE = 16  # more than 400 ms behind: drop the oldest frames and catch up
    SILENCE_AFTER = 0.3  # s without any audio: fall to silence instead of freezing

    def __init__(self):
        self.queue = deque()
        self.primed = False
        self.clock = 0.0
        self.last_in = 0.0
        self.bursts = deque(maxlen=self.BURSTS)

    def add(self, frames, now):
        if frames:
            self.queue.extend(frames)
            self.last_in = now
            self.bursts.append(len(frames))

    def prebuffer(self):
        return max(self.MIN_PREBUFFER, min(self.PREBUFFER, max(self.bursts, default=0) + 1))

    def take(self, now):
        if not self.primed:
            if self.queue and now - self.last_in > self.SILENCE_AFTER:
                self.queue.clear()  # input stopped mid-buffer: drop the rest, the meter must fall, not freeze
            if len(self.queue) >= self.prebuffer():
                self.primed, self.clock = True, now
            # bursts is empty until the recorder delivers: its start-up delay is not silence
            elif self.bursts and not self.queue and now - self.last_in > self.SILENCE_AFTER and now - self.clock >= self.FRAME:
                self.clock = now
                return [(-100.0, -100.0)]
            return []
        due = int((now - self.clock) / self.FRAME + 1e-6)  # 1e-6: 0.025 / 0.025 must not floor to 0
        if due <= 0:
            return []
        self.clock += due * self.FRAME
        while len(self.queue) > self.MAX_QUEUE:
            self.queue.popleft()
        out = [self.queue.popleft() for _ in range(min(due, len(self.queue)))]
        if len(out) < due:
            self.primed = False  # underrun: buffer again instead of stuttering
            self.clock = now
        return out


class LevelMeter:
    """Rolling microphone level: room noise is tracked and hidden, the recent speech peak fills the bar."""

    def __init__(self):
        self.levels = deque([0.0] * WAVE_BARS, maxlen=WAVE_BARS)
        self.areas = []
        self.reset()

    def reset(self):
        self.levels.extend([0.0] * WAVE_BARS)
        self.history = deque(maxlen=NOISE_WINDOW)

    def push(self, db):
        """Add one 25 ms voice level (RMS dBFS behind the 100 Hz high-pass) and return the displayed height 0..1."""
        if db >= MUTED_DB:  # a muted or starting stream says nothing about the room
            self.history.append(db)
        value = 0.0
        if self.history:
            ordered = sorted(self.history)
            count = len(ordered)
            # From the fifth frame on never the single quietest one: the first of a stream can be faint. Before that
            # it may be the only room sound ahead of the first word.
            quiet = ordered[count // 10 if count < 5 else max(1, count // 10)]
            loud = ordered[count * 9 // 10]
            low = quiet + WAVE_GATE
            if loud - quiet >= WAVE_SPEECH_SPREAD:
                low = min(low, loud - WAVE_SPEECH_DEPTH)  # without a pause the quietest frames are speech, not room
            peak = max(loud, low + WAVE_MIN_SPAN)
            value = max(0.0, min(1.0, (db - low) / (peak - low))) ** WAVE_CURVE
        previous = self.levels[-1]
        value = value if value >= previous else previous * 0.35 + value * 0.65  # quick, soft fall
        self.levels.append(value)
        return value

    def draw(self, _area, cr, width, height):
        """Newest levels sit on the right."""
        middle = height / 2
        palette = PALETTE[theme()]
        ink = palette['ink']
        accent = palette['accent']

        # Subtle centre hairline: visible baseline while silent (flat solid rgba, no gradient).
        cr.set_source_rgba(*ink, 0.14)
        cr.rectangle(0, middle - 0.5, width, 1)
        cr.fill()

        envelope = list(self.levels)
        pitch = 6.0 if width >= 240 else 5.0
        bar_w = 3.0 if width >= 240 else 2.5
        count = max(12, int((width + (pitch - bar_w)) // pitch))
        span = len(envelope)
        max_half = max(2.0, height / 2 - 2.0)
        offset_x = (width - (count * pitch - (pitch - bar_w))) / 2
        radius = bar_w / 2

        for i in range(count):
            start = int(i * span / count)
            end = max(start + 1, int((i + 1) * span / count))
            level = max(envelope[start:end])
            if level <= 0.01:
                continue
            half_h = max(radius, level * max_half)
            x = offset_x + i * pitch
            y = middle - half_h
            h = half_h * 2
            # Calm flat accent fill; slightly softer on the oldest trailing bars so new speech leads.
            age = (i + 1) / count
            alpha = 0.38 + 0.62 * min(1.0, age / 0.35)
            cr.set_source_rgba(*accent, alpha)
            cr.new_sub_path()
            cr.arc(x + radius, y + radius, radius, math.pi, 2 * math.pi)
            cr.arc(x + radius, y + h - radius, radius, 0, math.pi)
            cr.close_path()
            cr.fill()

    def widget(self, height=64):
        area = Gtk.DrawingArea(content_height=height, hexpand=True, css_classes=['voice-wave'])
        area.set_draw_func(self.draw)
        area.update_property([Gtk.AccessibleProperty.LABEL], [t('a11y.level')])
        self.areas.append(area)
        return area

    def queue_draw(self):
        for area in self.areas:
            area.queue_draw()


class ConfirmGuard:
    """Requires a second trigger within `window` seconds when `required` is True."""

    def __init__(self, window=RESET_CONFIRM_WINDOW):
        self.window = window
        self._armed_at = None

    def is_armed(self, now):
        return self._armed_at is not None and now - self._armed_at <= self.window

    def disarm(self):
        self._armed_at = None

    def step(self, now, required):
        """Return True when the action may proceed, False when the first press just armed the guard."""
        if required and not self.is_armed(now):
            self._armed_at = now
            return False
        self._armed_at = None
        return True


class DeviceStatus:
    """The one place for what the microphone menu, the dictation window and the settings know about the devices: the
    last answer PipeWire confirmed, and whether the window's message line says that there is no microphone.
    No answer (answered=False) confirms nothing, so it never stands for "no microphones"."""

    def __init__(self):
        self.inventory = AudioInventory(answered=False)
        self.hint = False  # the message line says "no microphone found"; written by VoiceWindow.say()
        self.watchers = []  # called after each confirmed answer, whichever window asked
        self.asked = self.confirmed = 0

    def number(self):
        """Take it when the question goes out: answers are ordered by their questions, not by their arrival."""
        self.asked += 1
        return self.asked

    def confirm(self, number, inventory):
        if not inventory.answered or number < self.confirmed:
            return
        self.confirmed, self.inventory = number, inventory
        for watch in tuple(self.watchers):
            watch()


class RightCtrlGesture:
    """Window-local Right Ctrl dictation state: tap (<250 ms) toggles hands-free; hold (>=250 ms) transcribes on release."""

    def __init__(self):
        self.keycode = None
        self.token = 0
        self.pressed_at = 0.0
        self.hold_started = False
        self.stopping_toggle = False
        self.timer_id = None
        self.tapped_recording = False
        self.limit_stopped = False
        self.starting = None  # start_recording()'s keys while that start, by whatever key, waits for the devices

    @property
    def active(self):
        return self.keycode is not None

    def start_waits(self, keycode):
        return self.starting is not None and self.starting[0] == keycode

    def matches(self, token):
        return self.keycode is not None and self.token == token

    def cancel_timer(self):
        if self.timer_id is not None:
            timer_id, self.timer_id = self.timer_id, None
            GLib.source_remove(timer_id)

    def begin_hold(self, keycode, now):
        self.clear_press()
        self.keycode = keycode
        self.pressed_at = now
        return self.token

    def begin_stop(self, keycode):
        self.clear_press()
        self.keycode = keycode
        self.stopping_toggle = True

    def clear_press(self):
        """Whatever calls a press off calls off a start that still waits for the devices, too."""
        self.starting = None
        self.cancel_timer()
        self.token += 1
        self.keycode = None
        self.pressed_at = 0.0
        self.hold_started = False
        self.stopping_toggle = False

    def reset_all(self):
        self.clear_press()
        self.tapped_recording = False
        self.limit_stopped = False


def process_started():
    """time.monotonic() of this process's start, now if the system does not tell."""
    try:
        with open('/proc/self/stat', encoding='utf-8', errors='replace') as stat_file:
            ticks = int(stat_file.read().rpartition(')')[2].split()[19])  # the name before it may hold spaces
        age = time.clock_gettime(time.CLOCK_BOOTTIME) - ticks / os.sysconf('SC_CLK_TCK')
    except (OSError, ValueError, IndexError):
        age = 0
    return time.monotonic() - age


class VoiceWindow:
    again_offered = False  # the relay holds a last dictation that this window may ask for (key R)
    asked = None  # (state line, detail, detail is the microphone hint) under a pending "discard?" question
    appkit = None  # macos.AppKit, only on a Mac
    right_ctrl_enabled = True
    start_gesture = None  # --start-right-ctrl until the window has shown and started recording
    asked_at = None  # time.monotonic() of the key that a spare window heard of; else the process starts with its key
    start_until = float('inf')  # time.monotonic() from which a start that still waits is given up
    recording_since = float('-inf')  # time.monotonic() of the last start, also of one that waits
    mic_query = None  # thread that asked for the devices last, None before the first time
    before_waiting = None  # the state line's text while it says that a start waits for the microphone
    open_check = False  # --open-check: the installer's window, which closes after its first frame
    ended_agent = None  # the name of the agent that ended while this window stays (agent_ended)
    service_disconnected = False
    terminal_hold_confirmed = False
    terminal_hold_deadline = None
    terminal_hold_timer = None
    ended_during_record = False  # close on pause() only if the agent ended before this recording stopped
    recorded = 0.0  # length of the recording once its recorder is gone (handover, preview)
    handed = False  # --relay: the reply went to the relay, the window takes nothing more
    mode_note_until = None  # until then the footer names the Space mode

    def __init__(self, args):
        self.args = args
        self.loop = GLib.MainLoop()
        self.window = Gtk.Window(title=APP_NAME, resizable=False, css_classes=['voice-window'])
        frame(self.window)
        install_style(self.window.get_display())
        self.window.connect('close-request', self.close_request)
        self.window.connect('notify::is-active', self.focus_changed)
        self.active_once = False
        self.activated_at = 0.0
        self.close_guard = ConfirmGuard()
        self.reset_guard = ConfirmGuard()
        self.right_ctrl = RightCtrlGesture()
        self.devices = DeviceStatus()  # for names and lists; a recording asks again
        self.devices.watchers.append(self.devices_changed)
        self.held = set()
        self.pending_action = None
        self.record_key = None
        self.audio = None
        self.runtime = None
        self.quiet_ticks = 0
        self.recording_hint = ''
        self.microphone_note = None
        self.capture_live = False
        self.lock = None
        self.clip = None
        self.copied_all = False  # the clipboard holds the whole text, not only a selected part
        self.appkit = macos.window_hooks() if MAC else None
        self.payload = None
        self.last_progress = None
        self.last_pulse = 0.0
        self.exit_code = 1
        self.state = WindowState.PAUSE
        self.in_fd, self.out_fd = 0, 1  # the private pipes of a bound harness (--host)
        self.relay_input = RelayInput()
        self.recorded = 0.0  # length of the recording once its recorder is gone (handover, preview)
        self.sounded = None  # the error state the sound already played for
        self.player = sound.Player()
        self.deadline = None  # ready can wait with the microphone off
        self.dot_mode = DotMode.IDLE
        self.dots = []
        self.warned = set()  # warnings that already pulled the pill back to the studio
        self.view = 'studio'
        self.layered = False
        self.margin = None  # (left, bottom) margins of the floating layer, None until placed
        self.span = None  # width of the monitor the layer sits on
        self.placed_size = None
        self.free_height = None  # height between the panels, measured once by a probe layer
        self.committed = None  # margin of the last committed frame, the base for drag offsets
        self.place_tries = 0
        self.shown_at = None  # input is ignored until the window is really visible
        self.layout_hooked = False
        self.frame_hook = None
        self.drag_start = None
        self.drag_offset = None
        settings = load_settings()
        self.open_check = getattr(args, 'open_check', False)
        self.right_ctrl_enabled = right_ctrl_dictation(settings)
        # --start-right-ctrl: Right Ctrl in the terminal opened the window, it records as soon as it is shown
        self.start_gesture = getattr(args, 'start_right_ctrl', None) if self.right_ctrl_enabled else None
        if self.open_check:
            self.start_gesture = None  # the installer's check must never start a recording
        self.position = share(settings.get('position'), DEFAULT_POSITION)
        self.lift = share(settings.get('lift'), None)  # bottom margin as share of the free height
        self.placement = settings.get('placement', DEFAULT_PLACEMENT)
        if self.placement not in PLACEMENTS:
            self.placement = DEFAULT_PLACEMENT

        self.shell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=['voice-surface'])
        self.views = Gtk.Stack(hhomogeneous=False, vhomogeneous=False, interpolate_size=False)
        self.shell.append(self.views)
        self.views.add_named(self.build_studio(), 'studio')
        self.views.add_named(self.build_pill(), 'pill')
        self.setup_layer()
        if self.layered:
            self.window.set_child(self.shell)
            drag = Gtk.GestureDrag()
            drag.connect('drag-begin', self.drag_begin)
            drag.connect('drag-update', self.drag_update)
            drag.connect('drag-end', self.drag_end)
            self.shell.add_controller(drag)
            press = Gtk.GestureClick()  # the hand closes on press, before any movement
            press.connect('pressed', self.grab_pressed)
            press.connect('released', self.grab_released)
            press.connect('stopped', self.grab_released)
            self.shell.add_controller(press)
            self.shell.set_cursor_from_name('grab')
            point_at_controls(self.shell)  # the hand only where dragging works
        else:
            self.window.set_child(Gtk.WindowHandle(child=self.shell))

        self.space_mode = settings.get('space_mode', DEFAULT_MODE)
        if self.space_mode not in MODES:
            self.space_mode = DEFAULT_MODE
        self.retranslate()
        self.present_state(t('state.ready'), '')
        if settings.get('start_view') == 'pill':
            self.toggle_view('pill')
        follow_theme(self.window, self.theme_changed)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed', self.press)
        keys.connect('key-released', self.release)
        self.window.add_controller(keys)

    def live_dot(self):
        """Live indicator; colour and ease-out pulse follow self.dot_mode."""
        area = Gtk.DrawingArea(content_width=20, content_height=20, valign=Gtk.Align.CENTER)
        area.set_draw_func(self.draw_dot)
        area.set_accessible_role(Gtk.AccessibleRole.PRESENTATION)
        self.dots.append(area)
        return area

    def draw_dot(self, _area, cr, width, height):
        colour_key = DOT_COLOUR[self.dot_mode]
        r, g, b = PALETTE[theme()][colour_key]
        cx, cy = width / 2, height / 2
        if self.dot_mode == 'live':
            phase = (time.monotonic() % DOT_PULSE) / DOT_PULSE
            eased = 1.0 - (1.0 - phase) ** 2
            cr.set_source_rgba(r, g, b, 0.55 * (1.0 - eased))
            cr.set_line_width(1.5)
            cr.arc(cx, cy, 4.5 + eased * 4.5, 0, 2 * math.pi)
            cr.stroke()
        alpha = 0.36 if colour_key == 'ink' else 0.55 if self.dot_mode == 'connecting' else 1.0
        cr.set_source_rgba(r, g, b, alpha)
        cr.arc(cx, cy, 4.5, 0, 2 * math.pi)
        cr.fill()

    def set_dot(self, mode):
        self.dot_mode = mode
        for dot in self.dots:
            dot.queue_draw()

    def build_studio(self):
        studio = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        studio.set_size_request(STUDIO_WIDTH, -1)
        header = Gtk.Box(spacing=8, css_classes=['voice-header'])
        header.append(brand())
        header.append(Gtk.Box(hexpand=True))
        chip = Gtk.Box(spacing=8)
        chip.append(Gtk.Image(icon_name='audio-input-microphone-symbolic'))
        self.mic_label = label('', '')
        self.mic_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.mic_label.set_max_width_chars(14)  # a long name must not widen the window
        chip.append(self.mic_label)
        chip.append(Gtk.Image(icon_name='pan-down-symbolic', css_classes=['voice-chip-arrow']))
        self.mic_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=['voice-mic-list'])
        self.mic_list.connect('row-activated', self.mic_picked)
        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, css_classes=['voice-mic-menu'])
        self.mic_menu_title = label(t('menu.microphone'), 'voice-menu-title')
        menu.append(self.mic_menu_title)
        self.mic_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, overlay_scrolling=False,
                                             propagate_natural_height=True, max_content_height=288,  # six rows
                                             propagate_natural_width=True,  # else long names are cut at the minimum
                                             child=self.mic_list)
        menu.append(self.mic_scroll)
        self.mic_menu_more = Gtk.Button(label=t('menu.mic_settings'), css_classes=['voice-menu-more'])
        self.mic_menu_more.connect('clicked', self.mic_settings_clicked)
        menu.append(self.mic_menu_more)
        self.mic_popover = Gtk.Popover(child=menu, has_arrow=False, css_classes=['voice-mic-popover'])
        self.mic_popover.connect('show', self._on_mic_menu_show)
        self.mic_pointer = Gtk.EventControllerMotion()
        self.mic_pointer.connect('notify::contains-pointer', self.renew_mic_menu)
        self.mic_popover.add_controller(self.mic_pointer)
        self.mic_chip = Gtk.MenuButton(child=chip, popover=self.mic_popover, focusable=False,
                                       valign=Gtk.Align.CENTER, css_classes=['voice-chip'])
        header.append(self.mic_chip)
        # The relay's last dictation, once more (key R): only while --relay on the floating layer offers it and nothing
        # is recorded yet, see refresh_again(). Lives in the header: the footer has no room without a wider window.
        self.again_button = icon_button('document-revert-symbolic', t('tip.again'), self.use_again)
        self.again_button.set_visible(False)
        header.append(self.again_button)
        # Picture-in-picture, the usual mini-player symbol (Spotube, Cider). A bare chevron next to the
        # microphone menu read as a second drop-down.
        self.compact_button = icon_button('whisptastic-mini-symbolic', t('tip.compact'), self.toggle_view)
        header.append(self.compact_button)
        self.settings_button = icon_button('emblem-system-symbolic', t('tip.settings'), self.open_settings)
        header.append(self.settings_button)
        self.close_button = close_button(self.close_request)
        header.append(self.close_button)
        studio.append(header)

        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=['voice-body'])
        for edge, size in (('top', 16), ('bottom', 16), ('start', 20), ('end', 20)):
            getattr(self.box, f'set_margin_{edge}')(size)
        self.stateful = [studio]  # widgets that carry the recording/processing/... state class
        top = Gtk.Box(spacing=8)
        top.append(self.live_dot())
        self.kicker = label(style='voice-kicker')
        self.kicker.set_valign(Gtk.Align.CENTER)
        self.kicker.set_hexpand(True)
        top.append(self.kicker)
        self.box.append(top)

        timer_row = Gtk.Box(spacing=16)
        self.elapsed = label('00:00', 'voice-timer')
        self.elapsed.set_valign(Gtk.Align.BASELINE_FILL)
        timer_row.append(self.elapsed)
        # Right of the timer: only the way out or the reason; what is going on stands in the line above.
        self.detail = KeyText(style='voice-detail')
        self.detail.set_xalign(1)
        self.detail.set_max_width_chars(34)
        self.detail.set_hexpand(True)
        self.detail.set_halign(Gtk.Align.END)
        self.detail.set_valign(Gtk.Align.CENTER)
        timer_row.append(self.detail)
        self.box.append(timer_row)

        self.meter = LevelMeter()
        self.pacer = FramePacer()
        self.wave = self.meter.widget(64)
        self.progress = Gtk.ProgressBar(hexpand=True, pulse_step=0.14, valign=Gtk.Align.CENTER)
        self.progress.update_property([Gtk.AccessibleProperty.LABEL], [t('a11y.progress')])
        self.wave_stack = Gtk.Stack(margin_top=4)
        self.wave_stack.add_named(self.wave, 'wave')
        self.wave_stack.add_named(self.progress, 'progress')
        self.box.append(self.wave_stack)
        studio.append(self.box)

        self.controls = Gtk.Box(spacing=16, css_classes=['voice-footer'])
        hints = Gtk.Box(spacing=16, valign=Gtk.Align.CENTER)
        hints.set_size_request(-1, 40)  # as high as the round buttons: the footer stays when they go
        self.hints = {name: key_hint(key, '') for name, key in
                      (('space', 'Space'), ('enter', 'Enter'), ('restart', '⌫'), ('esc', 'Esc'))}
        self.mode_note = Gtk.Box(valign=Gtk.Align.CENTER, visible=False)
        hints.append(self.mode_note)
        for group, _text in self.hints.values():
            hints.append(group)
        self.controls.append(hints)
        self.controls.append(Gtk.Box(hexpand=True))
        # Same two round actions as the pill: record/pause and the accent check mark for "Fertig".
        actions = self.actions = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        self.studio_record = icon_button('media-record-symbolic', t('tip.record'),
                                         self.click_record, 'voice-round')
        actions.append(self.studio_record)
        self.done_button = icon_button('object-select-symbolic', t('tip.done'), self.click_done,
                                       'voice-round', 'voice-go')
        actions.append(self.done_button)
        self.controls.append(actions)
        studio.append(self.controls)
        return studio

    def build_pill(self):
        pill = Gtk.Box(spacing=8, css_classes=['voice-pill'])
        self.stateful.append(pill)
        pill.append(self.live_dot())
        self.pill_timer = label('00:00', 'voice-pill-timer')
        self.pill_timer.set_valign(Gtk.Align.CENTER)
        self.elapsed.bind_property('label', self.pill_timer, 'label', 0)
        pill.append(self.pill_timer)
        self.pill_wave = self.meter.widget(32)
        self.pill_wave.set_size_request(108, -1)
        self.pill_wave.set_valign(Gtk.Align.CENTER)
        pill.append(self.pill_wave)
        self.record_button = icon_button('media-playback-pause-symbolic', t('tip.record'),
                                         self.click_record, 'voice-round')
        pill.append(self.record_button)
        self.pill_done = icon_button('object-select-symbolic', t('tip.done'), self.click_done,
                                     'voice-round', 'voice-go')
        pill.append(self.pill_done)
        self.studio_button = icon_button('whisptastic-expand-symbolic', t('tip.studio'), self.toggle_view,
                                         'voice-flat')
        pill.append(self.studio_button)
        return pill

    def setup_layer(self):
        """Float above the chat on the overlay layer, anchored bottom-left and placed by margins, so it
        can sit anywhere. Without gtk4-layer-shell Whisptastic falls back to a normal window."""
        if LayerShell is None or not LayerShell.is_supported():
            return
        w, edge = self.window, LayerShell.Edge
        LayerShell.init_for_window(w)
        LayerShell.set_namespace(w, APP_ID)
        LayerShell.set_layer(w, LayerShell.Layer.OVERLAY)
        LayerShell.set_anchor(w, edge.BOTTOM, True)
        LayerShell.set_anchor(w, edge.LEFT, True)
        LayerShell.set_margin(w, edge.BOTTOM, LAYER_BOTTOM)
        LayerShell.set_exclusive_zone(w, 0)  # never pushes other windows away
        LayerShell.set_keyboard_mode(w, layer_keyboard())
        self.layered = True
        # Invisible until placed, so it never flashes at the left edge before moving to its spot.
        self.window.set_opacity(HIDDEN_OPACITY)
        self.window.connect('map', self.mapped)
        if not getattr(self.args, 'spare', False):  # a spare puts nothing on the screen before the key
            self.measure_free_height()

    def measure_free_height(self):
        """Height between the panels (the compositor knows it, GTK does not): a 1 px, input-less,
        invisible layer stretched from top to bottom reports it, then disappears."""
        probe = Gtk.Window(decorated=False, css_classes=['voice-probe'])
        LayerShell.init_for_window(probe)
        LayerShell.set_namespace(probe, f'{APP_ID}-probe')
        LayerShell.set_layer(probe, LayerShell.Layer.BACKGROUND)
        for side in (LayerShell.Edge.TOP, LayerShell.Edge.BOTTOM, LayerShell.Edge.LEFT):
            LayerShell.set_anchor(probe, side, True)
        LayerShell.set_exclusive_zone(probe, 0)
        LayerShell.set_keyboard_mode(probe, LayerShell.KeyboardMode.NONE)
        probe.set_child(Gtk.Box(width_request=1, height_request=1))
        probe.set_opacity(0)
        probe.set_can_target(False)

        def measured(*_):
            surface = probe.get_surface()
            if surface is None:
                return False  # destroyed by the 2 s guard: stop polling
            height = surface.get_height()
            if height > 1:
                self.free_height = height
                probe.destroy()
                self.place()
                return False
            return self.state != 'closed'

        probe.connect('map', lambda *_: GLib.timeout_add(PLACE_RETRY_MS, measured))
        probe.present()
        GLib.timeout_add(2000, lambda: probe.destroy() or False)  # never left behind

    def mapped(self, *_):
        # Re-place in the same frame the size changes (studio/pill, preview), not one tick later.
        if not self.layout_hooked:
            surface = self.window.get_surface()
            surface.connect('layout', lambda *_: self.keep_placed())
            # The monitor becomes known only now (see HIDDEN_OPACITY), or changes: place for that monitor.
            surface.connect('enter-monitor', lambda *_: self.drag_offset is None and self.place())
            self.layout_hooked = True
        self.shown_at = None  # shown again (e.g. after the settings): keys need the grace period again
        self.place_tries = 0
        GLib.timeout_add(PLACE_RETRY_MS, self.place_first)

    def place_first(self):
        """Place, then show. Never stays invisible: after PLACE_TRIES it shows wherever it is."""
        if self.state == 'closed':
            return False
        self.place_tries += 1
        if not self.place() and self.place_tries < PLACE_TRIES:
            return True  # size or monitor not known yet: try again shortly
        self.show_now()
        return False

    def show_now(self):
        self.window.set_opacity(1)
        if self.shown_at is None:
            self.shown_at = time.monotonic()
        if self.open_check:
            self.report_first_frame()
        self.start_from_terminal()
        if self.mic_query is None and not self.open_check:  # that start was called off before the window showed
            self.ask_microphone()

    def report_first_frame(self):
        """--open-check: once a frame has really been painted, say so on stdout and close."""
        clock = self.window.get_frame_clock()

        def painted(clock):
            clock.disconnect(handler)
            print(opencheck.SHOWN, flush=True)
            self.finish(0)

        handler = clock.connect('after-paint', painted)
        self.window.queue_draw()

    def open_check_timeout(self):
        print(f'The window was not painted within {opencheck.PAINT_SECONDS} seconds.', file=sys.stderr, flush=True)
        self.finish()
        return False

    def start_from_terminal(self):
        """--start-right-ctrl: a tap records hands-free (the next tap transcribes), a hold records until Right Ctrl is let
        go. Once, when the window is first shown; a release (or Esc) that came first leaves it paused, a second tap (a
        double click) does not."""
        if self.start_gesture is not None and getattr(self.args, 'relay', False) and self.in_fd is not None:
            if not self.read_relay():
                self.finish()
                return
        gesture, self.start_gesture = self.start_gesture, None
        if (gesture is None or not self.right_ctrl_enabled or self.state != WindowState.PAUSE or self.audio is None
                or self.audio.segments or self.pending_action is not None):
            return
        try:
            self.start_recording(TERMINAL_HOLD if gesture == 'hold' else None, Gdk.KEY_Control_R,
                                 process_started() if self.asked_at is None else self.asked_at)
        except Exception as exc:  # noqa: BLE001 - any failure must stop audio, never leave the mic on
            self.recover(exc)
            return
        if gesture == 'hold':
            self.clear_terminal_hold_check()
            if self.window.is_active():
                self.schedule_terminal_hold_check()  # it had the keyboard before it showed

    def terminal_hold(self):
        """A hold that began in the terminal records or still waits for the devices."""
        return self.record_key == TERMINAL_HOLD or self.right_ctrl.start_waits(TERMINAL_HOLD)

    def clear_terminal_hold_check(self):
        self.terminal_hold_confirmed = False
        self.terminal_hold_deadline = None
        if self.terminal_hold_timer is not None:
            GLib.source_remove(self.terminal_hold_timer)
            self.terminal_hold_timer = None

    def schedule_terminal_hold_check(self):
        if not WSL:
            GLib.timeout_add(TERMINAL_HOLD_CHECK_MS, self.check_terminal_hold)
            return
        if self.terminal_hold_confirmed or self.terminal_hold_timer is not None:
            return
        self.terminal_hold_deadline = time.monotonic() + WSL_HOLD_GRACE_SECONDS
        self.terminal_hold_timer = GLib.timeout_add(TERMINAL_HOLD_CHECK_MS, self.check_terminal_hold)

    def end_terminal_hold(self, transcribe):
        """The hold that began in the terminal ended: transcribe once (let go) or only pause (another key, Esc, focus)."""
        self.clear_terminal_hold_check()
        try:
            if self.right_ctrl.start_waits(TERMINAL_HOLD):
                self.right_ctrl.starting = None
            if self.state != WindowState.RECORD or self.record_key != TERMINAL_HOLD:
                return
            self.pause()
            if transcribe and self.state == WindowState.PAUSE and self.audio is not None and self.audio.segments:
                self.transcribe()
        except Exception as exc:  # noqa: BLE001 - any failure must stop audio, never leave the mic on
            self.recover(exc)

    def terminal_key(self, state):
        """Right Ctrl and Esc the relay saw in the terminal while this window had no keyboard."""
        try:
            if state == RelayState.RCTRL_RELEASE:
                if self.start_gesture == 'hold':
                    self.start_gesture = None  # let go before the window could record: it stays paused
                self.end_terminal_hold(transcribe=True)
            elif state == RelayState.RCTRL_PAUSE:
                self.start_gesture = None
                is_rctrl = (self.record_key == TERMINAL_HOLD or self.right_ctrl.tapped_recording
                            or self.right_ctrl.active)
                self.right_ctrl.reset_all()
                if is_rctrl and self.state == WindowState.RECORD:
                    self.pause()
            elif (state == RelayState.RCTRL_TAP and self.right_ctrl_enabled and self.pending_action is None
                  and self.input_ready() and not self.double_click()):  # before that, a double click opened the window
                if self.right_ctrl.starting is not None:
                    self.right_ctrl.starting = None  # tapped again before the microphone was on
                elif self.right_ctrl.tapped_recording and self.state == WindowState.RECORD:
                    self.pause()
                    if self.state == WindowState.PAUSE and self.audio.segments:
                        self.transcribe()
                elif (self.window.get_visible()  # hidden while the settings are open
                      and self.state == WindowState.PAUSE and self.audio is not None and self.audio.segments == 0):
                    self.start_recording(None, Gdk.KEY_Control_R)
        except Exception as exc:  # noqa: BLE001 - any failure must stop audio, never leave the mic on
            self.recover(exc)

    def check_terminal_hold(self):
        """The window got the keyboard during a terminal hold: if Ctrl is no longer down, the release happened in
        between and reached nobody. It counts as let go. On WSL2, WSLg/RDP may deliver wl_keyboard.modifiers late,
        so poll until Ctrl is seen, a Control_R press confirms the hold, or the grace window expires."""
        if not self.terminal_hold() or not self.window.is_active():
            self.terminal_hold_timer = None
            return False
        if WSL and self.terminal_hold_confirmed:
            self.terminal_hold_timer = None
            return False
        seat = self.window.get_display().get_default_seat()
        keyboard = seat.get_keyboard() if seat is not None else None
        if keyboard is not None:
            if keyboard.get_modifier_state() & Gdk.ModifierType.CONTROL_MASK:
                if WSL:
                    self.terminal_hold_confirmed = True
                self.terminal_hold_timer = None
                return False
            if WSL:
                if self.terminal_hold_deadline is None:
                    self.terminal_hold_deadline = time.monotonic() + WSL_HOLD_GRACE_SECONDS
                if time.monotonic() < self.terminal_hold_deadline:
                    return True
            self.terminal_hold_timer = None
            self.end_terminal_hold(transcribe=True)
            return False
        self.terminal_hold_timer = None
        return False

    def double_click(self):
        """A stop right after a hands-free start is the second half of a double click and leaves the recording running,
        also while that start still waits for the devices. Never true for a hold: its release always ends it."""
        return ((self.right_ctrl.start_waits(None) or self.state == WindowState.RECORD and self.record_key is None)
                and time.monotonic() - self.recording_since < ACTIVATION_GRACE)

    def input_ready(self):
        """Input counts only once the window is visible and the activation grace has passed."""
        return self.shown_at is not None and time.monotonic() - self.shown_at >= ACTIVATION_GRACE

    def area(self):
        """(width, height) the layer may use: monitor width, height between the panels."""
        surface = self.window.get_surface()
        monitor = self.window.get_display().get_monitor_at_surface(surface) if surface else None
        if monitor is None:
            return None
        geometry = monitor.get_geometry()
        return geometry.width, min(self.free_height or geometry.height, geometry.height)

    def place(self):
        """Apply the stored position for the current size. False if not measurable yet."""
        if not self.layered:
            return True
        area = self.area()
        size = self.layer_size()
        if area is None or size[0] <= 1:
            return False
        self.span = area
        self.placed_size = size
        # Top and centre need the free height (panels excluded); until it is measured, bottom is the safe spot.
        placement = 'bottom' if self.placement in ('top', 'center') and not self.free_height else self.placement
        self.set_margin(placed_margin(placement, self.position, self.lift, area, size))
        return True

    def layer_size(self):
        """Size of the layer surface, shadow included (that is what the margins position)."""
        surface = self.window.get_surface()
        return (surface.get_width(), surface.get_height()) if surface is not None else (0, 0)

    def keep_placed(self):
        """After a size change (studio/pill, preview) keep the spot where the user put it."""
        if (self.layered and self.margin is not None and self.drag_offset is None
                and self.layer_size() != self.placed_size):
            self.place()

    def set_margin(self, margin):
        if margin != self.margin:
            self.margin = margin
            LayerShell.set_margin(self.window, LayerShell.Edge.LEFT, margin[0])
            LayerShell.set_margin(self.window, LayerShell.Edge.BOTTOM, margin[1])

    def set_grab_cursor(self, name):
        """The surface moves along with the pointer, so GTK sees no motion and would keep the old
        cursor; set it on the surface directly as well."""
        self.shell.set_cursor_from_name(name)
        surface = self.window.get_surface()
        if surface is not None:
            surface.set_cursor(Gdk.Cursor.new_from_name(name, None))

    def grab_pressed(self, *_):
        self.set_grab_cursor('grabbing')

    def grab_released(self, *_):
        if self.drag_offset is None:
            self.set_grab_cursor('grab')

    def drag_begin(self, _gesture, _x, _y):
        self.drag_offset = (0.0, 0.0)
        self.committed = self.margin
        self.drag_start = self.margin
        clock = self.window.get_frame_clock()
        if clock is not None and self.frame_hook is None:
            self.frame_hook = (clock, clock.connect('after-paint', self.frame_painted))
        self.set_grab_cursor('grabbing')

    def frame_painted(self, _clock):
        self.committed = self.margin  # this frame committed the margin; later events see the new spot

    def drag_update(self, _gesture, dx, dy):
        """dx/dy are measured inside the surface, which moves along with the pointer: offset = pointer
        travel minus surface travel. So the surface belongs at (its committed position + offset)."""
        if self.committed is None or self.span is None:
            return
        self.drag_offset = (dx, dy)
        width, height = self.layer_size()
        self.set_margin((clamp_margin(self.committed[0] + dx, self.span[0], width),
                         clamp_margin(self.committed[1] - dy, self.span[1], height)))

    def drag_end(self, *_):
        self.drag_offset = None
        if self.frame_hook is not None:
            clock, handler = self.frame_hook
            clock.disconnect(handler)
            self.frame_hook = None
        self.set_grab_cursor('grab')
        if (self.margin is None or not self.span or self.drag_start is None
                or max(abs(a - b) for a, b in zip(self.margin, self.drag_start)) <= DRAG_THRESHOLD):
            if self.drag_start is not None and self.margin != self.drag_start:
                self.set_margin(self.drag_start)  # a click with a shaky hand: back to where it was
            return  # a plain click moves nothing and writes nothing
        width, _height = self.layer_size()
        self.position = round((self.margin[0] + width / 2) / self.span[0], 4)
        self.lift = round(self.margin[1] / self.span[1], 4)
        # Dragging away from a fixed spot means "keep it where I put it": Oben/Unten become Letzte Position.
        self.placement = 'last'
        save_settings(position=self.position, lift=self.lift, placement=self.placement)

    def toggle_view(self, view=None):
        view = view or VIEWS[1 - VIEWS.index(self.view)]
        if view == self.view or (view == 'pill' and self.state == 'preview'):
            return
        self.view = view
        self.views.set_visible_child_name(view)
        for widget in (self.window, self.shell):
            widget.remove_css_class('pill') if view == 'studio' else widget.add_css_class('pill')
        # keep_placed() runs on the surface's next layout and moves the centre back.

    def theme_changed(self, *_):
        for widget in (self.wave, self.pill_wave, *self.dots):
            widget.queue_draw()

    # ---- state ----------------------------------------------------------------------------------

    def present_state(self, title, detail, style=None, seconds=0, hint=False):
        for widget in self.stateful:
            for name in ('recording', 'processing', 'finished', 'failed', 'alert'):
                widget.remove_css_class(name)
            if style:
                widget.add_css_class(style)
        # A first press whose question this line replaces must not count: the next one has to ask again.
        self.close_guard.disarm()
        self.reset_guard.disarm()
        self.asked = None
        self.before_waiting = None
        self.kicker.remove_css_class('voice-ask')
        self.kicker.set_text(title.upper())
        self.elapsed.set_text(clock(seconds))
        if not detail and self.ended_agent and self.state in RECORD_OR_PAUSE:
            detail = t('detail.agent_gone', agent=self.ended_agent)
        self.say(detail, hint)
        self.wave_stack.set_visible_child_name('progress' if style == 'processing' else 'wave')
        if style != 'processing':
            self.progress.set_fraction(0)  # ends the pulse, which GTK goes on drawing for a hidden bar
        self.wave_stack.set_visible(style not in ('failed', 'alert'))  # nothing moves there, the reason counts
        has_audio = self.audio is not None and self.audio.segments > 0
        for wave in (self.wave, self.pill_wave):
            wave.set_opacity({'recording': 1.0, 'failed': 0.2, 'alert': 0.2}.get(style, 0.45))
        self.set_dot({'recording': DotMode.LIVE if self.capture_live else DotMode.CONNECTING,
                      'processing': DotMode.PROCESSING, 'finished': DotMode.DONE,
                      'failed': DotMode.FAILED, 'alert': DotMode.ALERT}.get(
                          style, DotMode.PAUSED if has_audio else DotMode.IDLE))
        self.settings_button.set_sensitive(self.state == WindowState.PAUSE)
        self.mic_chip.set_sensitive(self.state == WindowState.PAUSE)  # the device is fixed while a segment records
        for widget in (self.mic_chip, self.settings_button):
            widget.set_visible(self.state not in (WindowState.TRANSCRIBE, WindowState.HANDED, WindowState.PREVIEW))
        self.compact_button.set_visible(self.state not in (WindowState.HANDED, WindowState.PREVIEW))
        can_finish = self.state == WindowState.RECORD or (self.state == WindowState.PAUSE and has_audio)
        for button in (self.done_button, self.pill_done):
            button.set_sensitive(can_finish)
        for button in (self.record_button, self.studio_record):
            button.set_sensitive(self.state in RECORD_OR_PAUSE and self.audio is not None)
            button.set_icon_name('media-playback-pause-symbolic' if self.state == WindowState.RECORD
                                 else 'media-record-symbolic')
            # The red dot means "start recording", as in every recorder; pausing stays neutral.
            (button.remove_css_class if self.state == WindowState.RECORD else button.add_css_class)('voice-rec')
        if style == 'failed' and self.view == 'pill':
            self.toggle_view('studio')  # details only fit the studio
        # Visible in the taskbar of the fallback window too, so background recording is never unnoticed.
        self.window.set_title(t('app.recording_title') if style == 'recording' else APP_NAME)
        self.update_footer()
        self.refresh_again()

    def footer_hints(self):
        """{hint name: action} of the keys that do something right now."""
        if self.state == WindowState.ERROR:
            restart = {'restart': t('hint.restart')} if self.runtime is not None else {}
            return {**restart, 'esc': t('hint.close')}
        if self.state == WindowState.TRANSCRIBE:
            return {'esc': t('key.discard')}
        if self.state == WindowState.RECORD:
            if self.space_mode == 'tap':  # Space finishes: Enter would only repeat it
                return {'space': t('hint.done'), 'esc': t('key.discard')}
            return {'space': t('hint.stop'), 'enter': t('hint.done'), 'esc': t('key.discard')}
        if self.state != WindowState.PAUSE:
            return {}  # the text is out or shown: no key of the recorder works any more
        if self.audio is not None and self.audio.segments:
            keys = {'enter': t('hint.done'), 'esc': t('key.discard')}
            if self.total_seconds() < HOLD_SECONDS - 0.5:  # at the limit tick() pauses again at once
                keys = {'space': t('hint.continue'), **keys}
            return keys
        return {'space': t(SPACE_HINT[self.space_mode])}

    def update_footer(self):
        hints = self.footer_hints()
        if self.state != WindowState.PAUSE:
            self.mode_note_until = None
        noting = self.mode_note_until is not None
        for name, (group, text) in self.hints.items():
            text.set_text(hints.get(name, ''))
            group.set_visible(name in hints and not (noting and name == 'space'))
        self.mode_note.set_visible(noting)
        self.actions.set_visible(self.state in RECORD_OR_PAUSE)
        self.controls.set_visible(bool(hints))

    def retranslate(self):
        """Apply the interface language to every fixed text (state texts follow with the next state)."""
        self.mic_menu_title.set_text(t('menu.microphone'))
        self.mic_menu_more.set_label(t('menu.mic_settings'))
        self.again_button.set_tooltip_text(t('tip.again'))
        self.again_button.update_property([Gtk.AccessibleProperty.LABEL], [t('tip.again').split(' (')[0]])
        self.progress.update_property([Gtk.AccessibleProperty.LABEL], [t('a11y.progress')])
        for wave in (self.wave, self.pill_wave):
            wave.update_property([Gtk.AccessibleProperty.LABEL], [t('a11y.level')])
        for button, key in ((self.compact_button, 'tip.compact'), (self.settings_button, 'tip.settings'),
                            (self.done_button, 'tip.done'), (self.pill_done, 'tip.done'),
                            (self.studio_record, 'tip.record'), (self.record_button, 'tip.record'),
                            (self.studio_button, 'tip.studio'), (self.close_button, 'tip.close')):
            button.set_tooltip_text(t(key))
            button.update_property([Gtk.AccessibleProperty.LABEL], [t(key).split(' (')[0]])

    def set_right_ctrl_enabled(self, enabled):
        self.right_ctrl_enabled = bool(enabled)
        if not self.right_ctrl_enabled:
            self._cancel_right_ctrl_press(pause_hold=False)
            self.right_ctrl.tapped_recording = False
            self.right_ctrl.limit_stopped = False

    def set_language(self, code):
        """Settings changed the interface language: switch now, without restarting."""
        i18n.set_language(code)
        self.retranslate()
        if self.state == 'pause':
            if self.audio is not None and self.audio.segments:
                self.present_state(t('state.paused'), '', seconds=self.total_seconds())
            else:
                self.present_state(t('state.ready'), '')

    def say(self, text, hint=False):
        """The only writer of the message line. hint: it says that there is no microphone, which one that comes back
        takes away again."""
        self.detail.set_text(text)
        self.devices.hint = hint

    def warn(self, text, kind, hint=False):
        """Unusual situations need words: show them, and leave the pill once per kind and recording
        (confirmations always leave the pill so the question is visible)."""
        if text and kind in ('close', 'reset'):
            self.ask(text)
        elif self.asked is not None:  # the question keeps its instruction; this shows once it is withdrawn
            self.asked = (self.asked[0], text, hint)
        else:
            self.say(text, hint)
        if text and self.view == 'pill' and (kind in ('close', 'reset') or kind not in self.warned):
            if kind not in ('close', 'reset'):
                self.warned.add(kind)
            self.toggle_view('studio')

    def ask(self, text):
        """A "discard?" text: the question takes the state line, the keys that answer it stand beside the timer."""
        question, _, way = text.partition('? ')
        if self.asked is None:
            self.asked = (self.kicker.get_text(), self.detail.get_text(), self.devices.hint)
        self.kicker.set_text(f'{question}?'.upper())
        self.kicker.add_css_class('voice-ask')
        self.say(way)

    def withdraw_question(self):
        """The second press did not come in time: the state line says the state again."""
        (title, detail, hint), self.asked = self.asked, None
        self.kicker.remove_css_class('voice-ask')
        self.kicker.set_text(title)
        self.say(detail, hint)

    def set_space_mode(self, mode):
        """M or the settings window chose what Space does."""
        before = self.footer_hints()
        self.space_mode = mode
        save_settings(space_mode=mode)
        self.mode_note_until = None
        if self.footer_hints() == before:  # nothing else on screen would show the switch
            while child := self.mode_note.get_first_child():
                self.mode_note.remove(child)
            self.mode_note.append(key_words(t(MODES[mode])))
            self.mode_note_until = time.monotonic() + MODE_NOTE_SECONDS
        self.update_footer()

    def next_mode(self):
        order = list(MODES)
        self.set_space_mode(order[(order.index(self.space_mode) + 1) % len(order)])

    def click_record(self):
        """Pill button: same as Space in the pause mode (start, pause, continue)."""
        if self.pending_action is not None or self.audio is None or not self.input_ready() or self.double_click():
            return
        waiting = self.right_ctrl.starting is not None
        self.right_ctrl.clear_press()
        self.right_ctrl.tapped_recording = False
        try:
            if self.state == 'record':
                self.pause()
            elif self.state == 'pause' and not waiting:
                self.start_recording(None, Gdk.KEY_space)
        except Exception as exc:  # noqa: BLE001 - any failure must stop audio, never leave the mic on
            self.recover(exc)

    def click_done(self):
        """Fertig button: same as Enter (stop if needed, then transcribe)."""
        if self.pending_action is not None or self.audio is None or not self.input_ready():
            return
        self.right_ctrl.clear_press()
        self.right_ctrl.tapped_recording = False
        try:
            if self.state == 'record':
                self.pause()
            if self.state == 'pause' and self.audio.segments:
                self.transcribe()
        except Exception as exc:  # noqa: BLE001 - any failure must stop audio, never leave the mic on
            self.recover(exc)

    def check_muted(self, db):
        """Warn (once per recording) when the microphone delivers near-digital silence."""
        self.quiet_ticks = self.quiet_ticks + 1 if db < MUTED_DB else 0
        if self.quiet_ticks == MUTED_TICKS and not self.close_pending():
            self.warn(t('warn.muted'), 'muted')
        elif self.quiet_ticks == 0 and self.detail.get_text() == t('warn.muted'):
            self.say(self.recording_hint)

    def close_audio(self):
        if self.audio is not None:
            audio, self.audio = self.audio, None
            audio.close()

    def finish(self, code=1):
        self.right_ctrl.reset_all()
        self.exit_code = code
        self.deadline = None  # else the pending tick finds it due and finishes again, which ends the wait in keep_copy()
        self.state = WindowState.CLOSED
        self.loop.quit()

    def request_close(self):
        """Esc and the close button: like Backspace, a long recording, a running transcription or a text not yet copied
        as a whole is not thrown away by one stray press. From RESET_CONFIRM_SECONDS of audio on, the second press within
        RESET_CONFIRM_WINDOW closes."""
        self.right_ctrl.starting = None
        self.show_waiting()
        preview = self.state == WindowState.PREVIEW  # the recorder is gone there, show_preview() noted the length
        length = self.recorded if preview else self.take_seconds()
        unsaved = not self.copied_all if preview else self.state in CLOSE_CONFIRM_STATES
        if not self.close_guard.step(time.monotonic(), unsaved and length >= RESET_CONFIRM_SECONDS):
            self.reset_guard.disarm()  # its question gives way to this one
            self.warn(t('warn.close', length=clock(length)), 'close')
            return
        self.finish()

    def close_pending(self):
        """A "discard?" question still waits for its answer: progress texts must not paint over it."""
        now = time.monotonic()
        return self.close_guard.is_armed(now) or self.reset_guard.is_armed(now)

    def close_request(self, *_):
        self.request_close()
        return True

    def terminate(self, *_):
        """SIGHUP, SIGINT, SIGTERM: the session ends, nobody is there to answer a question."""
        self.clear_clipboard()  # ends keep_copy(), too
        self.finish()
        return True

    def _cancel_right_ctrl_press(self, pause_hold=False):
        try:
            was_hold = (self.right_ctrl.active and self.right_ctrl.hold_started
                        and not self.right_ctrl.stopping_toggle)
            self.right_ctrl.clear_press()
            if pause_hold and was_hold and self.state == WindowState.RECORD:
                self.pause()
        except Exception as exc:  # noqa: BLE001 - any failure must stop audio, never leave the mic on
            self.recover(exc)

    def _right_ctrl_hold_timeout(self, token):
        gesture = self.right_ctrl
        if not gesture.matches(token) or gesture.hold_started or gesture.stopping_toggle:
            return False
        gesture.timer_id = None
        if (not self.right_ctrl_enabled or gesture.keycode not in self.held
                or not self.window.is_active() or not self.window.get_visible()
                or self.menu_open() or self.pending_action is not None
                or self.state != WindowState.PAUSE or self.audio is None or self.audio.segments != 0):
            gesture.clear_press()
            return False
        gesture.hold_started = True
        try:
            self.start_recording(gesture.keycode, Gdk.KEY_Control_R)
        except Exception as exc:  # noqa: BLE001 - any failure must stop audio, never leave the mic on
            gesture.clear_press()
            self.recover(exc)
        return False

    def focus_changed(self, *_):
        if self.window.is_active():
            if not self.active_once:
                self.activated_at = time.monotonic()
            self.active_once = True
            if self.terminal_hold():
                self.schedule_terminal_hold_check()
            return
        # Push-to-talk and Right Ctrl dictation stop on focus loss without auto-transcribing,
        # so the microphone never stays open unseen. Space tap/pause modes keep recording on purpose.
        self.clear_terminal_hold_check()
        was_rctrl_tap = self.right_ctrl.tapped_recording
        self.right_ctrl.reset_all()
        try:
            if self.state == 'record' and (self.record_key is not None or self.space_mode == 'hold' or was_rctrl_tap):
                self.pause()
        except Exception as exc:  # noqa: BLE001 - any failure must stop audio, never leave the mic on
            self.recover(exc)
        # Transcription keeps running in the background. Forget held keys and half-finished key
        # actions instead of waiting for releases that will never arrive here.
        self.held.clear()
        self.pending_action = None
        # A forgotten key that is still down repeats as a new press once the window has the keyboard again: it must
        # not answer a "discard?" asked before.
        self.close_guard.disarm()
        self.reset_guard.disarm()
        if self.asked is not None:
            self.withdraw_question()  # at once: "press again" no longer holds

    def fail(self, exc):
        self.right_ctrl.reset_all()
        if self.state == WindowState.TRANSCRIBE and self.payload is not None and not self.handed:
            self.keep_text()  # the text exists, only its way out failed
            return
        self.state = WindowState.ERROR
        try:
            self.close_audio()
        except Exception:  # noqa: BLE001 - raised through tick, it would end the window's timer
            self.finish()
            return
        self.release_lock()
        self.deadline = time.monotonic() + 30
        self.play_error()
        self.present_state(t('status.nothing_inserted'), failure_reason(exc, 'error.generic'), 'failed',
                           seconds=self.total_seconds())

    def take_seconds(self):
        """The take's length, which decides whether discarding asks. A finished text on its way out without the floating
        layer has no recorder any more: its length was noted before."""
        if self.state == WindowState.TRANSCRIBE and self.audio is None and self.payload is not None:
            return self.recorded
        return self.total_seconds()

    def keep_text(self):
        """The finished text could not reach the agent: offer it to copy, as after an agent that ended."""
        if self.args.host:
            self.ended_agent, self.args.host, self.args.relay = self.args.host, None, False
            self.again_offered = False
        self.play_error()
        self.show_preview(self.payload)

    def play_error(self):
        self.player.play(sound.choice(load_settings()))

    def total_seconds(self):
        return self.audio.size / (RATE * 2) if self.audio is not None else 0.0

    def recover(self, exc):
        """A failure never costs recorded audio: it stays in the paused window and Enter transcribes it, again if the
        recognizer failed. Only without any audio the error view follows, and once the text exists, fail() decides."""
        if (self.audio is None or self.payload is not None or self.state not in CLOSE_CONFIRM_STATES
                or isinstance(exc, SilentRecording)):
            self.fail(exc)
            return
        try:
            kept = self.audio.keep()
        except Exception as again:  # noqa: BLE001
            self.fail(again)
            return
        if not kept:
            self.fail(exc)
            return
        self.record_key = None
        self.pending_action = None
        self.deadline = None
        self.right_ctrl.reset_all()
        self.state = WindowState.PAUSE
        self.play_error()
        self.present_state(t('status.recording_kept'), failure_reason(exc, 'error.recording'), 'failed',
                           seconds=self.total_seconds(), hint=isinstance(exc, NoMicrophone))

    def request_reset(self):
        """Backspace: discard at once for short takes, ask for a second press once there is real work."""
        if self.handed:  # without layer shell the state is still TRANSCRIBE here, and nothing writes a second reply
            return
        length = self.take_seconds()
        if not self.reset_guard.step(time.monotonic(), length >= RESET_CONFIRM_SECONDS):
            self.close_guard.disarm()  # its question gives way to this one
            self.warn(t('warn.reset', length=clock(length)), 'reset')
            return
        self.reset()

    def reset(self):
        """Discard all audio (and a running transcription) and return to a fresh, idle window."""
        if self.state in RESET_BLOCKED_STATES or self.runtime is None:
            return
        self.pending_action = None
        self.record_key = None
        self.ended_during_record = False
        self.right_ctrl.reset_all()
        self.close_guard.disarm()
        self.payload = None
        self.last_progress = None
        self.meter.reset()
        self.meter.queue_draw()
        try:
            if isinstance(self.audio, ipc.RemoteAudio):
                self.audio.renew()  # the dictation stays this window's: nothing can take it in between
            else:
                self.close_audio()
                if self.lock is None:
                    self.lock, self.audio = open_dictation(self.runtime, self.args.host)
                else:
                    self.audio = Audio(self.runtime)
        except Exception as exc:  # noqa: BLE001 - any failure must stop audio, never leave the mic on
            self.fail(exc)
            return
        self.state = WindowState.PAUSE
        self.deadline = None
        self.present_state(t('state.ready'), '')

    def menu_open(self):
        popover = getattr(self, 'mic_popover', None)
        return popover is not None and popover.get_visible()

    def press(self, _keys, key, code, mods):
        if self.menu_open():
            if self.right_ctrl.active:
                self._cancel_right_ctrl_press(pause_hold=True)
            # The window controller runs in the capture phase, before the menu. Keys belong to the open
            # menu: Esc only closes it, Space/Enter must never start or finish a recording behind it.
            if key == Gdk.KEY_Escape:
                self.held.add(code)
                self.mic_popover.popdown()
                return True
            return False
        if key == Gdk.KEY_Escape:
            if code in self.held:
                return True  # held Esc never confirms its own discard question
            self.start_gesture = None
            if self.right_ctrl.active:
                self._cancel_right_ctrl_press(pause_hold=False)
            if self.terminal_hold():
                self.end_terminal_hold(transcribe=False)  # stop mic and clear hold so release never transcribes
            self.held.add(code)
            self.request_close()
            return True
        if self.state == 'preview':
            if key in ENTER and self.window.get_focus() is getattr(self, 'show_button', None):
                return False
            return code in self.held or key in ENTER  # selection and Ctrl+C stay available
        if key == Gdk.KEY_Control_R and self.terminal_hold():
            self.terminal_hold_confirmed = True
        if WSL and key == Gdk.KEY_Control_L and self.terminal_hold():
            return True  # nobody pressed it, see relay.WindowsAdapter; a real one changes nothing before its letter
        if code in self.held:
            return True  # autorepeat never starts/stops another segment
        if time.monotonic() - self.activated_at < ACTIVATION_GRACE or not self.input_ready():
            return True  # keys still typed into the terminal while the window appeared
        waiting = self.right_ctrl.starting is not None
        if self.right_ctrl.active and code != self.right_ctrl.keycode:
            # Another key pressed with Right Ctrl (e.g. Ctrl+C/V) ends the gesture without auto-transcribing.
            self._cancel_right_ctrl_press(pause_hold=True)
        if self.terminal_hold() and key != Gdk.KEY_Control_R:
            self.end_terminal_hold(transcribe=False)  # the same for a hold that began in the terminal
        if waiting and (key in RESET or not self.double_click() and not self.terminal_hold()):
            self.right_ctrl.starting = None  # nobody finds the microphone on after pressing another key
            self.show_waiting()
        self.held.add(code)
        if not self.window.is_active() or mods & MODIFIERS:
            return True
        if key in RESET:
            self.request_reset()
            return True
        if key == Gdk.KEY_p and self.state != 'closed':
            self.toggle_view()
            return True
        if key == Gdk.KEY_r and self.again_ready():
            self.use_again()
            return True
        if self.state in KEY_IGNORED_STATES or self.audio is None:
            return True
        if waiting and key in (Gdk.KEY_Control_R, Gdk.KEY_space, *ENTER):
            return True  # a second press only calls the start off
        try:
            if self.pending_action is not None:
                if key in ENTER and self.pending_action[1] == 'none' and self.state == 'pause' and self.audio.segments:
                    self.pending_action = (code, 'transcribe', key)  # Enter pressed before Space, which paused, was let go
                return True
            if key == Gdk.KEY_Control_R:
                if (not self.right_ctrl_enabled or not self.window.get_visible()
                        or self.right_ctrl.active or len(self.held) != 1):
                    return True
                if self.right_ctrl.limit_stopped:
                    self.right_ctrl.limit_stopped = False
                    self.right_ctrl.begin_stop(code)
                elif self.right_ctrl.tapped_recording and self.state == WindowState.RECORD:
                    if not self.double_click():
                        self.right_ctrl.begin_stop(code)
                elif self.state == WindowState.PAUSE and self.audio.segments == 0:
                    token = self.right_ctrl.begin_hold(code, time.monotonic())
                    self.right_ctrl.timer_id = GLib.timeout_add(
                        RIGHT_CTRL_HOLD_MS, self._right_ctrl_hold_timeout, token)
                return True
            if key == Gdk.KEY_m and self.state == 'pause':
                self.next_mode()
            elif key == Gdk.KEY_s and self.state == 'pause':
                self.open_settings()
            elif key == Gdk.KEY_space and self.space_mode == 'hold' and self.state == 'pause':
                self.start_recording(code)
            elif key == Gdk.KEY_space and self.space_mode == 'hold' and self.state == 'record':
                self.pause()  # started by the pill button: Space stops it
            elif key in ENTER or (key == Gdk.KEY_space and self.space_mode in ('tap', 'pause')):
                if self.double_click():
                    return True
                # Start or stop on key-down; transcribe on the matching key-up.
                was_recording = self.state == 'record'
                if was_recording:
                    action = 'none' if key == Gdk.KEY_space and self.space_mode == 'pause' else 'transcribe'
                elif key in ENTER and self.audio.segments:
                    action = 'transcribe'
                elif self.state == 'pause' and self.record_key is None:
                    # Start on key-down (Space and Enter): the recorder needs ~0.2 s, waiting for the
                    # release would cut the first syllable. The release is swallowed via the pending action.
                    self.start_recording(None, key)
                    action = 'none'
                else:
                    return True
                self.pending_action = (code, action, key)
                if was_recording:
                    self.pause()
        except Exception as exc:  # noqa: BLE001 - any failure must stop audio, never leave the mic on
            self.recover(exc)
        return True

    def release(self, _keys, key, code, _mods):
        if key == Gdk.KEY_Control_R and self.start_gesture == 'hold':
            self.start_gesture = None  # let go before the window could record: it stays paused
        if key == Gdk.KEY_Control_R and self.terminal_hold():
            # pressed in the terminal, let go here: the press never reached this window
            self.held.discard(code)
            self.end_terminal_hold(transcribe=True)
            return
        down = code in self.held
        self.held.discard(code)
        if self.right_ctrl.start_waits(code):
            self.right_ctrl.starting = None
        if not self.window.is_active() or not down:
            return
        try:
            if self.right_ctrl.active and code == self.right_ctrl.keycode:
                ended_hold = self.right_ctrl.hold_started
                stopping_toggle = self.right_ctrl.stopping_toggle
                pressed_at = self.right_ctrl.pressed_at
                self.right_ctrl.clear_press()
                if stopping_toggle:
                    if self.right_ctrl.tapped_recording and self.state == WindowState.RECORD:
                        self.right_ctrl.tapped_recording = False
                        self.pause()
                        if self.state == WindowState.PAUSE and self.audio is not None and self.audio.segments:
                            self.transcribe()
                    return
                if ended_hold:
                    if self.state == WindowState.RECORD and self.record_key == code:
                        self.pause()
                        if self.state == WindowState.PAUSE and self.audio is not None and self.audio.segments:
                            self.transcribe()
                else:
                    elapsed = time.monotonic() - pressed_at
                    if (elapsed < RIGHT_CTRL_HOLD_SECONDS and self.right_ctrl_enabled
                            and self.window.get_visible() and not self.menu_open()
                            and self.pending_action is None and self.state == WindowState.PAUSE
                            and self.audio is not None and self.audio.segments == 0):
                        self.start_recording(None, Gdk.KEY_Control_R)
            elif code == self.record_key and self.state == 'record':
                self.pause()
            elif self.pending_action is not None and code == self.pending_action[0]:
                _, action, _key = self.pending_action
                self.pending_action = None
                if self.state == 'pause' and action == 'transcribe' and self.audio.segments:
                    self.transcribe()
        except Exception as exc:  # noqa: BLE001 - any failure must stop audio, never leave the mic on
            self.recover(exc)

    def microphone(self, inventory):
        """Node to record from, resolved fresh each time so connecting or removing a device just works."""
        mic, note = resolve_microphone(load_settings().get('microphone', 'auto'), inventory)
        self.mic_label.set_text(mic.title)
        self.mic_chip.set_tooltip_text('\n'.join([t('tip.microphone', title=mic.title), *([note] if note else [])]))
        self.microphone_note = f'{note}: {mic.title}' if note else None
        return mic.name

    def show_microphone(self, picked=False):
        """Name the microphone from the last answer of PipeWire. No start waits any more."""
        self.right_ctrl.starting = None
        try:
            self.microphone(self.devices.inventory)
        except NoMicrophone as exc:
            if not self.devices.inventory.answered:
                return
            if picked:
                self.warn(str(exc), 'microphone', hint=True)
            elif self.asked is None:  # else the keys that answer the "discard?" question stand there
                self.say(str(exc), hint=True)

    def ask_microphone(self):
        """Ask for the devices, to record from them if a start waits, else only to show which microphone "auto" picks.
        In a thread, because pw-dump may take 3 s to give up; an answer within MIC_WAIT is taken here."""
        answer = []
        number = self.devices.number()

        def ask():
            answer.append((audio_inventory(), time.monotonic()))
            GLib.idle_add(late)

        def late():
            if self.mic_query is query:  # neither outdated nor taken already
                try:
                    if self.right_ctrl.starting is not None and not self.parent_alive():  # reads a release or Esc, too
                        self.finish()
                    if not self.window.get_visible():
                        self.right_ctrl.starting = None
                    inventory, answered_at = answer[0]
                    if answered_at > self.start_until and inventory.microphones:
                        self.right_ctrl.starting = None  # too late to record, but there is a microphone: no error
                    self.devices_known(number, inventory)
                    self.renew_mic_menu()
                except Exception as exc:  # noqa: BLE001 - any failure must stop audio, never leave the mic on
                    self.recover(exc)
            return False

        query = self.mic_query = threading.Thread(target=ask, daemon=True)
        query.start()
        query.join(MIC_WAIT)
        if answer:
            self.mic_query = threading.current_thread()  # taken
            self.devices_known(number, answer[0][0])

    def devices_known(self, number, inventory):
        start, self.right_ctrl.starting = self.right_ctrl.starting, None
        if self.state != WindowState.CLOSED:
            self.devices.confirm(number, inventory)
        if self.state != WindowState.PAUSE:
            return
        if start is not None:
            self.record(inventory, *start)
        else:
            self.show_microphone()

    def devices_changed(self):
        """A confirmed answer. With a microphone there, "none was found" goes, on screen or behind a "discard?"
        question; every other message stays."""
        if not self.devices.inventory.microphones:
            return
        text = t('detail.agent_gone', agent=self.ended_agent) if self.ended_agent else ''
        if self.asked is not None and self.asked[2]:
            self.asked = (self.asked[0], text, False)
        elif self.devices.hint:
            self.say(text)
        if self.state == WindowState.PAUSE:  # a running segment keeps the device it names
            self.microphone(self.devices.inventory)

    def show_waiting(self):
        """The state line says that a start waits for the microphone, and after that what it said before."""
        waiting = self.right_ctrl.starting is not None
        if self.state != WindowState.PAUSE or self.asked is not None or waiting == (self.before_waiting is not None):
            return
        text, self.before_waiting = self.before_waiting, self.kicker.get_text() if waiting else None
        self.kicker.set_text(t('state.waiting_microphone').upper() if waiting else text)

    def _on_mic_menu_show(self, *_):
        self._cancel_right_ctrl_press(pause_hold=True)
        self.fill_mic_menu()

    def fill_mic_menu(self):
        """Fresh device list each time the menu opens, or the last one while PipeWire is slow."""
        self.ask_microphone()
        self.show_mic_menu(opening=True)

    def renew_mic_menu(self, *_):
        """A late answer changes the open menu only while the pointer is elsewhere: no row moves under a click."""
        if (self.menu_open() and not self.mic_pointer.contains_pointer()
                and self.mic_inventory is not self.devices.inventory):
            self.show_mic_menu()

    def show_mic_menu(self, opening=False):
        """The saved choice carries a check mark. The keyboard starts there, then its focus stays on its device."""
        focus = self.window.get_focus()
        in_list = focus is not None and focus.get_parent() is self.mic_list
        # without a height it is the popover's own first focus, from before the saved choice got it
        focused = self.mic_choices[focus.get_index()] if in_list and focus.get_height() and not opening else None
        settings = load_settings()
        self.mic_inventory = self.devices.inventory  # reused when a row is picked
        choices, titles = microphone_choices(settings, self.mic_inventory)
        current = settings.get('microphone', 'auto')
        target = None  # the focus is on the button below the list
        if opening or in_list:
            target = focused if focused in choices else current
        self.mic_list.remove_all()
        self.mic_choices = choices
        for choice, title in zip(choices, titles):
            line = Gtk.Box(spacing=8)
            mark = Gtk.Image(icon_name='object-select-symbolic', css_classes=['voice-check'])
            mark.set_opacity(1.0 if choice == current else 0.0)  # keeps every title on the same edge
            line.append(mark)
            text = label(title)
            text.set_ellipsize(Pango.EllipsizeMode.END)
            text.set_max_width_chars(40)
            line.append(text)
            row = Gtk.ListBoxRow(child=line)
            self.mic_list.append(row)
            if choice == target:
                if not opening:
                    row.grab_focus()  # at once, so a key pressed before the next frame still reaches this device
                row.add_tick_callback(self._focus_when_laid_out)
        # AUTOMATIC leaves the bar's width out of the natural width, so a long list would cut its longest name
        long_list = self.mic_list.measure(Gtk.Orientation.VERTICAL, -1)[1] > self.mic_scroll.get_max_content_height()
        self.mic_scroll.set_policy(Gtk.PolicyType.NEVER,
                                   Gtk.PolicyType.ALWAYS if long_list else Gtk.PolicyType.AUTOMATIC)

    def _focus_when_laid_out(self, row, _clock):
        """Once the row has a size, bring it into view and focus it, so the keyboard starts at the saved choice."""
        if not row.get_height():
            return GLib.SOURCE_CONTINUE
        _, bounds = row.compute_bounds(self.mic_list)
        adjustment = self.mic_scroll.get_vadjustment()
        # set_value, because it ends the scroll still running from the popover's own first focus; clamp_page does not
        adjustment.set_value(bounds.get_y() + (bounds.get_height() - adjustment.get_page_size()) / 2)
        # Off for this one focus: the viewport would scroll again, from where the rows are still drawn.
        # On again for the arrow keys, which rely on it.
        viewport = self.mic_list.get_parent()
        viewport.set_scroll_to_focus(False)
        row.grab_focus()
        viewport.set_scroll_to_focus(True)
        return GLib.SOURCE_REMOVE

    def mic_picked(self, _list, row):
        """Switch the microphone from the main window. Only between recordings: a running segment keeps
        the device it started with."""
        self.mic_popover.popdown()
        if self.state != 'pause':
            self.warn(t('detail.mic_locked'), 'microphone')
            return
        choice = self.mic_choices[row.get_index()]
        mic = self.mic_inventory.find(choice)
        save_settings(microphone=choice, **({'microphone_title': mic.title} if mic else {}))
        self.show_microphone(picked=True)

    def mic_settings_clicked(self, *_):
        self.mic_popover.popdown()
        self.open_settings()

    def open_settings(self):
        if self.state != 'pause' or self.pending_action is not None or self.runtime is None:
            return
        self.right_ctrl.clear_press()
        from settings_window import SettingsWindow
        SettingsWindow(self).present()
        if self.appkit:
            self.appkit.float_windows()  # or the floating main window would cover the settings
        if self.layered:
            # The settings are a normal window; the overlay layer would cover it, so it steps aside.
            self.window.set_visible(False)

    def start_recording(self, keycode, start_key=None, asked_at=None):
        """Record at once, or while PipeWire is slow as soon as the devices are known, unless called off before.
        keycode: the key that has to stay down, None for a hands-free start. asked_at: time.monotonic() of the key, if it
        was pressed before now."""
        now = time.monotonic()
        self.start_until = max((now if asked_at is None else asked_at) + START_LIMIT, now + START_FRESH)
        self.right_ctrl.starting = keycode, start_key
        self.ask_microphone()
        self.recording_since = time.monotonic()

    def record(self, inventory, keycode, start_key):
        self.audio.start(self.microphone(inventory))
        self.record_key = keycode
        self.right_ctrl.tapped_recording = keycode is None and start_key == Gdk.KEY_Control_R
        self.close_guard.disarm()
        self.state = WindowState.RECORD
        self.quiet_ticks = 0
        self.pacer = FramePacer()
        # The footer shows the keys; the message area only speaks up when something is unusual.
        # recording from another mic must be obvious; else an ended agent stays said
        self.recording_hint = self.microphone_note or (
            t('detail.agent_gone', agent=self.ended_agent) if self.ended_agent else '')
        self.capture_live = False
        self.warned.clear()
        self.present_state(t('state.recording'), '', 'recording', seconds=self.total_seconds())
        self.warn(self.recording_hint, 'microphone')
        self.audio.start_early(self.args.language, engine_options(load_settings()), dictation_words())

    def pause(self):
        recorded = self.audio.stop()
        self.record_key = None
        self.right_ctrl.tapped_recording = False
        self.close_guard.disarm()
        self.state = WindowState.PAUSE
        close_empty = self.ended_during_record
        self.ended_during_record = False
        if close_empty and not self.total_seconds():
            self.finish()
            return
        self.deadline = None  # recorded audio is never discarded by a timeout; Esc or Backspace does that
        self.present_state(t('state.paused'), '', seconds=self.total_seconds())
        if not recorded:
            self.warn(t('warn.short'), 'short')

    def transcribe(self):
        audio = self.audio
        language, options, words = self.args.language, engine_options(load_settings()), dictation_words()
        self.close_guard.disarm()
        self.state = WindowState.TRANSCRIBE
        self.preparing = True
        self.quiet_skipped = False
        detail = t('detail.agent_gone', agent=self.ended_agent) if self.ended_agent else t('detail.local')
        self.present_state(t('status.transcribing'), detail, 'processing', seconds=self.total_seconds())
        self.progress.set_fraction(0)
        self.progress.pulse()

        def start():
            if self.state != WindowState.TRANSCRIBE or self.audio is not audio:
                return False
            try:
                audio.transcribe(language, options, words)
                self.quiet_skipped = getattr(audio, 'quiet_skipped', False) is True
                if self.quiet_skipped:
                    self.warn(t('warn.quiet_piece'), 'quiet_piece')
                    if self.args.host or self.ended_agent:  # the copy's own line replaces the warning
                        from relay import notify
                        notify(t('notify.quiet_piece'))
            except Exception as exc:  # noqa: BLE001 - keep the recording on any failure
                self.recover(exc)
            finally:
                self.preparing = False
            return False

        self.after_processing_frame(start)

    def after_processing_frame(self, callback):
        started = False
        tick_id = None

        def start(from_timeout=False):
            nonlocal started
            if started:
                return False
            started = True
            if from_timeout:
                if tick_id is not None:
                    self.window.remove_tick_callback(tick_id)
            else:
                GLib.source_remove(timeout_id)
            callback()
            return False

        def frame(*_):
            nonlocal tick_id
            tick_id = None
            GLib.idle_add(start)
            return False

        tick_id = self.window.add_tick_callback(frame)
        timeout_id = GLib.timeout_add(200, lambda: start(True))

    def update_progress(self):
        value = self.audio.progress()
        now = time.monotonic()
        if value is None:
            if now - self.last_pulse >= (0.5 if WSL else 0.17):
                self.progress.pulse()
                self.last_pulse = now
        elif value != self.last_progress:
            self.last_progress = value
            self.progress.set_fraction(value / 100)
            # the bar shows the progress too; a warning or an ended agent is said only here
            if not (self.close_pending() or getattr(self, 'quiet_skipped', False) or self.ended_agent):
                self.say(t('detail.percent', value=value))

    def parent_alive(self):
        if not self.args.host:
            return True
        if getattr(self.args, 'relay', False):
            return self.read_relay()
        # "esc" is an Esc the harness saw in its terminal: it asks like Esc here. EOF or anything else revokes the
        # private pipe, including on harness SIGKILL.
        was_closed = self.state == WindowState.CLOSED  # then a late Esc must not stop run() from printing the text
        for _ in range(4):  # an end of file may wait behind an Esc; a flooding harness never blocks the window
            if not select.select([self.in_fd], [], [], 0)[0]:
                break
            try:
                data = os.read(self.in_fd, RelayInput.BUFFER)
            except OSError:
                return False
            if not data or data.replace(b'esc\n', b''):
                return False
            for _ in range(data.count(b'esc\n')):
                if self.state != WindowState.CLOSED:
                    self.request_close()
        return was_closed or self.state != WindowState.CLOSED

    def read_relay(self):
        """--relay: EOF means the relay is gone (also on SIGKILL), see relay_lost(). Before handover, AGAIN and terminal
        key lines (TERMINAL_KEYS) count; handover states count once the text is out."""
        for _ in range(4):  # a flooding relay never blocks the window
            if not select.select([self.in_fd], [], [], 0)[0]:
                return True
            try:
                data = os.read(self.in_fd, RelayInput.BUFFER)
            except BlockingIOError:
                return True
            except OSError:
                return self.relay_lost()
            if not data:
                return self.relay_lost()
            for state, reason in self.relay_input.feed(data):
                if state == RelayState.AGAIN:
                    self.again_offered = True  # the relay holds the last dictation: key R may ask for it
                    self.refresh_again()
                elif state == RelayState.AGENT_GONE:
                    self.agent_ended()
                    return True  # the pipe's end follows and no longer counts
                elif state == RelayState.KEEP_TEXT and self.handed and self.payload is not None:
                    self.args.host, self.args.relay, self.handed = None, False, False
                    if self.layered:
                        LayerShell.set_keyboard_mode(self.window, layer_keyboard())
                        self.close_button.set_tooltip_text(t('tip.close'))
                    self.show_preview(self.payload)
                    self.present_window()
                    return True
                elif state in TERMINAL_KEYS:
                    if not self.handed:
                        self.terminal_key(state)
                elif self.handed and (self.state == 'handed' or not self.layered):  # DONE may come before the next tick
                    self.show_relay(state, reason)
                if self.state == WindowState.CLOSED:
                    return True  # a later line or the pipe's end must not change how the window closed
        return True

    def relay_lost(self):
        """A service-owned pipe can end while the agent is still running. Only AGENT_GONE confirms its exit."""
        if self.state != WindowState.CLOSED:
            self.service_disconnected = os.environ.get('WHISPTASTIC_SERVICE_PARENT') == '1'
            self.agent_ended()
        return self.state != WindowState.CLOSED

    def agent_ended(self):
        """The relay's agent is gone. What was said stays in this window, which now works without an agent: finishing
        copies the text to the clipboard. A window with nothing to keep closes. One hidden since the relay read its text
        comes back."""
        host = self.args.host
        self.args.host, self.args.relay = None, False
        self.again_offered, self.start_gesture = False, None
        if not self.layered and self.state != WindowState.HANDED:
            self.handed = False  # a relay whose agent is gone drops the reply: the text is still this window's
        if self.handed:
            if self.state != WindowState.HANDED or self.payload is None:  # None: only the last text was asked for
                self.finish()
                return
            self.ended_agent, self.handed = None if self.service_disconnected else host, False
            if self.layered:
                LayerShell.set_keyboard_mode(self.window, layer_keyboard())
            self.close_button.set_tooltip_text(t('tip.close'))
            self.show_preview(self.payload)
            if not self.layered:
                self.present_window()
            return
        if self.state in (WindowState.PAUSE, WindowState.ERROR) and not self.total_seconds():
            self.finish()
            return
        self.ended_agent = host
        self.ended_during_record = self.state == WindowState.RECORD
        self.refresh_again()
        if self.state == WindowState.RECORD and self.record_key == TERMINAL_HOLD:
            try:
                self.pause()  # the release of a hold that began in the terminal reaches nobody any more
            except Exception as exc:  # noqa: BLE001 - raised through tick, it would end the window's timer
                self.recover(exc)
                if self.state != WindowState.PAUSE:
                    return  # the error view keeps its own reason: there is nothing to copy
            if not self.total_seconds():
                self.finish()  # the hold ended before the first sample: an empty window would only keep the lock
                return
        self.recording_hint = t('detail.agent_gone', agent=host)  # the first sound restores the hint
        self.warn(self.recording_hint, 'agent_gone')

    def again_ready(self):
        """The last dictation of the relay can be asked for: offered by the relay, floating layer (the handover needs
        it), nothing recorded in this window yet."""
        return bool(self.again_offered and getattr(self.args, 'relay', False) and self.layered
                    and self.state == 'pause' and self.pending_action is None and not self.handed
                    and self.audio is not None and self.audio.segments == 0)

    def refresh_again(self):
        self.again_button.set_visible(self.again_ready())

    def use_again(self):
        """Key R or the button: the relay hands its last dictation to the agent again, exactly like a new one."""
        if not self.again_ready():
            return
        try:
            self.hand_over(again=True)
        except Exception as exc:  # noqa: BLE001 - a lost pipe or a failing hand-over ends in the error view
            self.fail(exc)

    def release_lock(self):
        if self.lock is not None:
            lock, self.lock = self.lock, None
            os.close(lock)

    def release_recorder(self):
        """The text exists: give up the microphone and the lock, so another window can dictate while this one is open."""
        try:
            self.close_audio()
        except Exception:  # noqa: BLE001
            pass  # the text exists already; the recording file is nameless and goes with this process
        self.release_lock()

    def write_reply(self, reply):
        """False if the relay said meanwhile that its agent is gone. A long text does not fit into the pipe, and such a
        relay reads no more of it: waiting inside a blocking write, the window would never hear that."""
        line = memoryview(json.dumps(reply, ensure_ascii=False).encode('utf-8') + b'\n')
        while line:
            if select.select([], [self.out_fd], [], 0.05)[1]:
                line = line[os.write(self.out_fd, line[:select.PIPE_BUF]):]  # up to PIPE_BUF never blocks now
            elif not self.parent_alive():
                raise BrokenPipeError
            elif not self.args.relay:
                return False
        self.handed = True
        return True

    def send_and_hide(self):
        """--relay without the floating layer: the text goes out while the window still exists, and the window leaves the
        screen only once the relay has read it. A relay that stopped reading, or found its agent gone first, leaves it
        here. Called on every tick until then. Hidden, it waits for the relay's DONE and comes back if the agent ends
        first."""
        try:
            if not self.handed:
                self.recorded = self.total_seconds()  # closing asks by it until the text is out
                self.release_recorder()  # before the write: the next dictation may start as soon as the relay reads
                # closes: the relay must not count on this window to show what happens to the text. hides: it keeps the
                # window until the agent has the text. A relay from before an update knows only closes and ends it.
                if not self.write_reply({'version': 1, 'text': self.payload, 'closes': True, 'hides': True}):
                    self.show_finished()  # now: until the next tick, Backspace would still discard the text
                    return
            reader = select.poll()
            reader.register(self.out_fd, 0)  # POLLERR, reported unasked: the reader closed
            # Asked before the count: a relay reads the reply and closes at once, and only after the reader is gone
            # can the count no longer change.
            gone = reader.poll(0)
            if not any(fcntl.ioctl(self.out_fd, termios.FIONREAD, bytes(4))):  # the bytes still unread in the pipe
                self.state = WindowState.HANDED
                self.window.set_visible(False)  # also gives the keyboard back to the terminal
                if self.appkit:  # hiding a window does not give a Mac's keyboard back
                    self.appkit.hide()
            elif gone:
                raise BrokenPipeError
        except OSError:  # its agent ended, or the relay itself
            if not self.parent_alive():
                self.finish()
            elif self.state != WindowState.CLOSED:
                self.keep_text()

    def hand_over(self, again=False):
        """--relay with the floating layer: the text goes to the relay now and the window stays until the relay reports
        the end of the handover. The keyboard goes back to the terminal (closing a dialog, Ctrl+Alt+V), the microphone
        is closed and the lock is free for the next dictation. again: no text, only the request for the relay's last one."""
        if not self.write_reply({'version': 1, 'again': True} if again else {'version': 1, 'text': self.payload}):
            if self.payload is not None:
                self.show_finished()  # as in send_and_hide()
            return
        # The text is out: from here on a failure only costs looks, never a wrong "nothing inserted".
        try:
            self.recorded = self.total_seconds()
            self.state = WindowState.HANDED
            self.deadline = None
            self.release_recorder()
            LayerShell.set_keyboard_mode(self.window, LayerShell.KeyboardMode.NONE)
            for view in self.stateful:  # the width stays when the key hints go: no jump while the handover runs
                if view.get_width():  # a hidden view has none and keeps its smallest width
                    view.set_size_request(view.get_width(), -1)
            for widget in (self.controls, self.mic_chip, self.settings_button, self.record_button, self.pill_done):
                widget.set_visible(False)
            self.close_button.set_tooltip_text(t('tip.close').split(' (')[0])  # Esc goes to the terminal now
            # KWin (measured with 6.8.3) keeps an active layer focused when it gives up the keyboard. Shown anew
            # without keyboard interactivity it never gets the focus, and the window before it gets it back, like
            # after the settings (mapped() places it again where it was).
            self.window.set_visible(False)
            self.window.set_visible(True)
        except Exception:  # noqa: BLE001
            self.state = WindowState.HANDED
            self.deadline = None
        self.show_relay(RelayState.DELIVERING, None)

    def show_relay(self, state, reason):
        if state == RelayState.DONE:
            self.finish(0)
            return
        if not self.layered:  # hidden: the relay notifies the desktop of what there is to say
            if state == RelayState.FAILED:
                self.finish(0)
                return
            self.deadline = None  # the relay may outlive the reoffer period without the agent taking the text
            return
        view = relay_view(state, reason, self.args.host)
        self.present_state(view.title, view.detail, view.style, seconds=self.recorded)
        if (view.style == 'alert' or state == RelayState.WAITING) and self.view == 'pill':
            self.toggle_view('studio')  # the explanation only fits the studio
        self.deadline = time.monotonic() + ALERT_SECONDS if view.style == 'alert' else None
        if view.sound and self.sounded != state:
            self.play_error()
        self.sounded = state if view.sound else None

    def result_due(self):
        """The text still has to go out when the window closes (no --relay handover happened)."""
        return self.exit_code == 0 and self.payload is not None and not self.handed

    def tick(self):
        if not self.parent_alive():
            self.finish()
            return False
        self.keep_placed()
        if self.asked is not None and not self.close_pending():
            self.withdraw_question()
        if self.mode_note_until is not None and time.monotonic() >= self.mode_note_until:
            self.mode_note_until = None
            self.update_footer()
        self.show_waiting()
        try:
            if self.state in RECORD_OR_PAUSE and getattr(self.audio, 'early_on', False):
                self.audio.step_early()
            if self.state == 'record':
                total = self.total_seconds()
                if total >= HOLD_SECONDS - 0.5:
                    # Limit reached: stop the microphone but keep everything for transcription.
                    was_rctrl_tap = self.right_ctrl.tapped_recording
                    self.right_ctrl.clear_press()
                    self.pause()
                    if was_rctrl_tap:
                        self.right_ctrl.limit_stopped = True
                    self.present_state(t('status.limit'), t('detail.limit', minutes=HOLD_SECONDS // 60),
                                       seconds=self.total_seconds())
                    return True
                self.audio.check_capture()
                elapsed = time.monotonic() - self.audio.started
                if elapsed >= NO_SIGNAL_SECONDS and not self.audio.size_since_start:
                    raise VoiceError(t('error.no_signal'))
                self.elapsed.set_text(clock(total))
                if total >= HOLD_SECONDS - LIMIT_WARNING and self.capture_live and not self.close_pending():
                    self.warn(t('warn.limit', left=clock(HOLD_SECONDS - total)), 'limit')
                if not self.capture_live and self.audio.size_since_start:
                    self.capture_live = True  # first PCM arrived: speech is captured from now on
                    if not self.close_pending():
                        self.say(self.recording_hint)
                    self.set_dot('live')
                if self.dot_mode == 'live':
                    for dot in self.dots:
                        dot.queue_draw()  # the pulse moves with this timer, not with every screen frame
                frames = self.audio.frames()
                if frames is not None:
                    now = time.monotonic()
                    self.pacer.add(frames, now)
                    for peak, voice_db in self.pacer.take(now):
                        self.meter.push(voice_db)  # not the peak: hum, rumble and a DC offset would count as room noise
                        self.check_muted(peak)
                    self.meter.queue_draw()
            elif self.state == 'transcribe':
                if getattr(self, 'preparing', False):
                    return True
                if self.payload is None:
                    self.update_progress()
                    self.payload = self.audio.transcript()
                if self.payload is not None:
                    if not self.parent_alive():
                        self.finish()
                    elif self.window.is_active() and self.held:
                        # Do not return keyboard focus while Enter could repeat into the harness.
                        self.progress.set_fraction(1)
                        if not self.close_pending():
                            self.say(t('detail.release'))
                    elif self.args.host and getattr(self.args, 'relay', False):
                        if self.layered:
                            self.hand_over()
                        else:
                            self.send_and_hide()
                    elif self.args.host:
                        self.finish(0)
                    else:
                        self.show_finished()
            elif self.state == 'handed' and self.deadline is None:
                now = time.monotonic()
                if now - self.last_pulse >= 0.17:
                    self.progress.pulse()
                    self.last_pulse = now
            elif self.deadline is not None and time.monotonic() >= self.deadline:
                if self.state == 'preview':
                    self.preview_due()
                else:
                    self.finish()
        except Exception as exc:  # noqa: BLE001 - any failure must stop audio, never leave the mic on
            self.recover(exc)
        return self.state != 'closed'

    def show_finished(self):
        """The finished text stays in this window, copied at once if the agent ended before it was done."""
        self.show_preview(self.payload)
        # without the keyboard Wayland refuses the copy: the Copy button stays
        if self.ended_agent and self.window.is_active():
            self.copy(self.payload)

    def show_preview(self, text):
        self.state = WindowState.PREVIEW
        self.deadline = time.monotonic() + PREVIEW_SECONDS
        self.recorded = self.total_seconds() or self.recorded  # request_close() asks by it after release_recorder()
        self.present_state(t('status.ready'), '', 'finished', self.recorded)
        self.toggle_view('studio')
        self.wave_stack.set_visible(False)
        self.say(self.preview_note())
        scroll = Gtk.ScrolledWindow(min_content_height=160, max_content_height=260,
                                    propagate_natural_height=True, css_classes=['voice-preview'])
        scroll.set_size_request(440, -1)
        view = Gtk.TextView(editable=False, cursor_visible=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        view.set_left_margin(12)
        view.set_right_margin(12)
        view.set_top_margin(12)
        view.set_bottom_margin(12)
        view.get_buffer().set_text(text)
        view.connect('copy-clipboard', self.copy_selection, text)
        scroll.set_child(view)
        self.preview_text = view
        note = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True, vexpand=True,
                       halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        note.append(label(t('preview.hidden', minutes=PREVIEW_SECONDS // 60)))
        self.show_button = Gtk.Button(label=t('button.show_text'), halign=Gtk.Align.CENTER)
        self.show_button.connect('clicked', lambda *_: self.show_text())
        note.append(self.show_button)
        cover = Gtk.Box(css_classes=['voice-preview'])
        cover.append(note)
        self.preview = Gtk.Stack(margin_top=4)  # homogeneous by default: covering the text never resizes the window
        self.preview.add_named(scroll, 'text')
        self.preview.add_named(cover, 'cover')
        self.box.append(self.preview)
        button = Gtk.Button(label=t('button.copy'), css_classes=['voice-primary'], margin_top=8)
        button.set_tooltip_text(t('tip.copy', seconds=COPIED_SECONDS))
        button.connect('clicked', lambda *_: self.copy(text))
        self.box.append(button)
        point_at_controls(self.box)
        view.grab_focus()
        self.release_recorder()  # the preview can stay open for hours; it must not block the next dictation

    def preview_note(self):
        """What the preview says beside the timer while nothing was copied."""
        if self.service_disconnected:
            return t('detail.service_stopped')
        if getattr(self, 'quiet_skipped', False):
            return t('warn.quiet_piece')
        return t('detail.agent_gone_text', agent=self.ended_agent) if self.ended_agent else ''

    def preview_due(self):
        """The preview has one timer: when to close after the whole text was copied, otherwise when to cover the text."""
        if self.copied_all:
            self.finish()
        else:
            self.hide_text()

    def drop_selection(self):
        """Without a selection GTK also gives up the primary selection, which a middle click pastes in any program."""
        buffer = self.preview_text.get_buffer()
        buffer.place_cursor(buffer.get_iter_at_mark(buffer.get_insert()))

    def hide_text(self):
        """Nobody may be at the screen: cover the text, but keep it in memory until the window closes."""
        self.drop_question()
        self.drop_selection()
        self.preview.set_visible_child_name('cover')
        self.say(t('detail.text_kept'))
        self.deadline = None
        self.show_button.grab_focus()

    def drop_question(self):
        """The preview writes its own state line next: a pending "discard?" question goes first, or its end would put
        the line from before back."""
        if self.asked is not None:
            self.close_guard.disarm()
            self.withdraw_question()

    def show_text(self):
        self.drop_question()
        self.preview.set_visible_child_name('text')
        if self.deadline is None:  # after copying the whole text the window still closes on time
            self.say(self.preview_note())
            self.deadline = time.monotonic() + PREVIEW_SECONDS
        self.preview_text.grab_focus()

    def copy_selection(self, view, text):
        view.stop_emission_by_name('copy-clipboard')
        buffer = view.get_buffer()
        bounds = buffer.get_selection_bounds()
        self.copy(buffer.get_text(*bounds, False) if bounds else text)

    def copy(self, text):
        self.drop_question()
        if MAC:
            self.copied(text, text, macos.copy_text(text))
            return
        utf8 = text.encode('utf-8')
        # GTK offers a type without a slash but serves it empty, so Klipper, which reads the hint's content, stores the
        # text. Klipper of Plasma 6.2 and newer also skips every copy that offers its own sync marker, whatever is in
        # it. The hint stays for programs that only look at the offered types, such as wl-paste --watch.
        providers = [Gdk.ContentProvider.new_for_bytes(mime, GLib.Bytes.new(data)) for mime, data in (
            ('text/plain;charset=utf-8', utf8), ('text/plain', utf8), ('x-kde-passwordManagerHint', b'secret'),
            ('application/x-kde-syncselection', b'1'))]
        provider = Gdk.ContentProvider.new_union(providers)
        clipboard = self.window.get_clipboard()
        self.copied(text, provider, clipboard.set_content(provider))

    def copied(self, text, clip, done):
        if done:
            self.clip = clip
            self.copied_all = text == self.payload
            self.deadline = time.monotonic() + (COPIED_SECONDS if self.copied_all else PREVIEW_SECONDS)
            self.say(t('detail.copied_all', seconds=COPIED_SECONDS) if self.copied_all else t('detail.copied'))
        else:
            self.say(t('detail.copy_failed'))

    def clear_clipboard(self):
        """Take back our own copy; what another program put there since stays."""
        if self.clip is None:
            return
        clip, self.clip = self.clip, None
        if MAC:
            if macos.pasted_text() == clip:
                macos.copy_text('')
            return
        clipboard = self.window.get_clipboard()
        if clipboard.get_content() == clip:
            clipboard.set_content(None)

    def keep_copy(self):
        """Wayland drops a copy when the program that offers it ends. So stay, without window, microphone and lock,
        until another program puts something into the clipboard."""
        if self.clip is None or MAC:  # a Mac's pasteboard keeps the text by itself
            return
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.connect('changed', lambda *_: self.loop.quit())
        if clipboard.get_content() != self.clip:
            return
        if sys.stderr.isatty():  # otherwise a shell without a prompt looks stuck
            print(keytest.key_blocks(t('copy.kept')), file=sys.stderr, flush=True)
        self.loop.run()

    def wait_for_key(self):
        """--spare: wait unseen for the relay's start line. False if this process must not become the window: the relay is
        gone, no key came for SPARE_SECONDS, or the language changed. The answer goes out before run() takes the lock."""
        fired = set()

        def wake(name, *_):
            fired.add(name)
            self.loop.quit()
            return GLib.SOURCE_REMOVE

        watch = GLib.io_add_watch(self.in_fd, GLib.PRIORITY_DEFAULT,
                                  GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
                                  lambda *_: wake('io'))
        idle = GLib.timeout_add_seconds(SPARE_SECONDS, wake, 'idle')
        try:
            self.loop.run()
        finally:
            if 'io' not in fired:
                GLib.source_remove(watch)
            if 'idle' not in fired:
                GLib.source_remove(idle)
        if not select.select([self.in_fd], [], [], 0)[0]:
            return False
        gestures = {line: gesture for gesture, line in Spare.START.items()}
        line = os.read(self.in_fd, 16)
        if line not in gestures or i18n.language() != i18n.resolve(i18n.configured()):
            return False
        self.asked_at = time.monotonic()
        self.start_gesture = gestures[line] if self.right_ctrl_enabled else None
        os.write(self.out_fd, Spare.ACK)
        if self.layered:
            self.measure_free_height()
        return True

    def present_window(self):
        self.window.present()
        if self.appkit:  # GTK cannot keep a window above the terminal on a Mac
            self.appkit.float_windows()
            self.appkit.activate()

    def run(self):
        GLib.timeout_add(50, self.tick)
        for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            add_unix_signal(GLib.PRIORITY_HIGH, sig, self.terminate)
        try:
            try:
                path = runtime_dir()
                self.runtime = path
                self.lock, self.audio = open_dictation(path, self.args.host)
                self.present_state(t('state.ready'), '')
                if not self.open_check and self.start_gesture is None:  # such a start asks once the window shows
                    self.ask_microphone()
            except AlreadyOpen as exc:
                if self.open_check:
                    print(exc, file=sys.stderr, flush=True)
                    return 2
                # Presenting a second overlay would steal focus from the active recording and pause it.
                print(exc, file=sys.stderr, flush=True)
                notify_and_leave(str(exc))
                return 1
            except (OSError, VoiceError) as exc:
                if self.open_check:
                    print(exc, file=sys.stderr, flush=True)
                    return 2
                self.fail(exc)
            if self.open_check:
                GLib.timeout_add_seconds(opencheck.PAINT_SECONDS, self.open_check_timeout)
            self.present_window()
            if not self.layered:
                self.show_now()
            if self.state != WindowState.CLOSED:
                self.loop.run()
        finally:
            self.release_recorder()  # a failing close must not cost the text printed below
            self.window.destroy()
        self.keep_copy()
        if self.result_due() and self.parent_alive():
            print(json.dumps({'version': 1, 'text': self.payload}, ensure_ascii=False), flush=True)
        return self.exit_code


def notify_and_leave(text):
    """For a process that ends right away: without waiting, because a desktop without a notification service holds
    notify-send up for seconds, and the relay counts this window as open until then."""
    import subprocess
    from relay import notification
    command, options = notification(text)
    try:
        subprocess.Popen(command, **options, start_new_session=True)
    except OSError:
        pass  # notify-send is optional, the message is on stderr too


RelayView = namedtuple('RelayView', 'title detail style sound')


def relay_state(line):
    """(RelayState, WaitReason | None) of one line from the relay, None for anything else."""
    try:
        data = json.loads(line.decode('utf-8'))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get('state'), str) or data['state'] not in RELAY_STATES:
        return None
    state = RelayState(data['state'])
    if state != RelayState.WAITING:
        return state, None
    reason = data.get('reason')
    return state, WaitReason(reason) if isinstance(reason, str) and reason in RELAY_REASONS else WaitReason.BUSY


class RelayInput:
    """State lines the relay writes to stdin with --relay: one JSON object per line. A line longer than LINE bytes is
    dropped whole, even when it arrives in pieces, so the buffer never holds more than one read of BUFFER bytes."""
    LINE = 256
    BUFFER = 4096

    def __init__(self):
        self.buffer = bytearray()
        self.skipping = False  # inside a line that is already too long

    def feed(self, data):
        self.buffer += data
        found = []
        while (end := self.buffer.find(b'\n')) >= 0:
            line = bytes(self.buffer[:end])
            del self.buffer[:end + 1]
            if self.skipping:
                self.skipping = False
            elif len(line) <= self.LINE and (item := relay_state(line)):
                found.append(item)
        if len(self.buffer) > self.LINE:
            self.buffer.clear()
            self.skipping = True
        return found


def relay_view(state, reason, host):
    """What the window shows for a relay state. host is the agent name from --host, never from relay data."""
    if state == RelayState.WAITING:
        return RelayView(t('window.waiting', agent=host), t(f'window.waiting.{reason}', agent=host), 'processing', False)
    if state == RelayState.NOT_TAKEN:
        name = next((name for name, agent in AGENTS.items() if agent.host == host), '')
        key = f'window.not_taken.{name}' if f'window.not_taken.{name}' in i18n.STRINGS else 'window.not_taken.detail'
        detail = t(key, agent=host, minutes=KEEP_SECONDS // 60, keys=keytest.dictation_keys())
        return RelayView(t('window.not_taken'), detail, 'alert', True)
    if state == RelayState.FAILED:
        return RelayView(t('window.failed'), t('window.failed.detail'), 'alert', True)
    detail = t('window.late', agent=host) if state == RelayState.LATE else ''
    return RelayView(t('window.delivering'), detail, 'processing', False)


# harnesses with an adapter that takes the text as a draft: Pi and OMP (harness.mjs) and the terminal agents
AGENT_HOSTS = tuple(agent.host for agent in AGENTS.values())  # behind the terminal relay
HOSTS = tuple(dict.fromkeys(('Pi', 'OMP', *AGENT_HOSTS)))


def main():
    harden_process()
    parser = argparse.ArgumentParser(description=t('app.description'))
    parser.add_argument('--language', default='auto', choices=('de', 'en', 'auto'))
    parser.add_argument('--host', choices=HOSTS, help=argparse.SUPPRESS)
    # the terminal relay (relay.py): text line at once, then state lines on stdin until the handover ends
    parser.add_argument('--relay', action='store_true', help=argparse.SUPPRESS)
    # the relay saw Right Ctrl alone in the terminal: record at once, hands-free (tap) or until it is let go (hold)
    parser.add_argument('--start-right-ctrl', choices=('tap', 'hold'), help=argparse.SUPPRESS)
    # the installer's opening check: show the window, report the first painted frame, close; no microphone
    parser.add_argument('--open-check', action='store_true', help=argparse.SUPPRESS)
    # the relay's next window: build everything, show nothing, wait for the dictation key
    parser.add_argument('--spare', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.relay and args.host not in AGENT_HOSTS or (args.start_right_ctrl or args.spare) and not args.relay:
        return 2
    if args.host and not all(stat.S_ISFIFO(os.fstat(fd).st_mode) or stat.S_ISSOCK(os.fstat(fd).st_mode)
                             for fd in (0, 1)):
        return 2
    if Gdk.Display.get_default() is None:
        print(t('error.no_display'), file=sys.stderr)
        return 2
    try:
        window = VoiceWindow(args)
        return window.run() if not args.spare or window.wait_for_key() else 2
    except (VoiceError, OSError):
        return 2


if __name__ == '__main__':
    sys.exit(main())
