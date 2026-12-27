# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""Whisptastic settings: microphone choice with a local live test, recognition model, GPU, threads, Space mode,
the extra dictation key and the personal dictionary.

The microphone test uses the same network-less recorder sandbox as dictation. Its audio lives only in
a nameless O_TMPFILE in the private tmpfs and is dropped when the test stops or the window closes.
"""
import math
import threading
import time

from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from i18n import t
import i18n
from backend import (Audio, CATALOG_BY_FILE, hardware, VoiceError, engine_options, installed_models,
                     audio_inventory, microphone_choices, resolve_microphone)
import dictionary
import hotkey
import keytest
import sound
import voice

TEST_SECONDS = 30
DEVICE_POLL_MS = 2000  # re-read the PipeWire device list (metadata only) while settings are open
INFO_WIDTH = 320  # model info card: fixed width, so lines wrap the same for every model


DROPDOWN_WIDTH = 256  # the right column has the same width in every row (4 px grid)
CONTROL_GAP = 8  # between a field and its buttons in the right column
ICON_BUTTON = 32  # play and i buttons: 32 px square (voice.css .voice-icon)
METER_SEGMENTS = 36  # narrow segments: 3 px bar, 2 px gap, so the level moves in fine steps
TEST_BUTTON_WIDTH = 64
SCROLL_HEIGHT = 640  # settings content above this scrolls, so the window stays compact
MIN_SCROLL_HEIGHT = 200
DICT_SCROLL_HEIGHT = 280
DICT_MIN_SCROLL_HEIGHT = 100
# What a dialog needs besides its scrolling part (settings 50 px, dictionary 240 px), plus 70 px for a desktop panel.
SETTINGS_CHROME = 120
DICT_CHROME = 310
METER_SMOOTH = 0.5  # per display frame: glides between the 25 ms level frames instead of stepping


def monitor_height(window):
    """Height in logical pixels of the monitor that shows `window`, or None while that is unknown."""
    surface = window.get_surface()
    monitor = window.get_display().get_monitor_at_surface(surface) if surface else None
    return monitor.get_geometry().height if monitor else None


def scroll_height(monitor, most=SCROLL_HEIGHT, chrome=SETTINGS_CHROME, least=MIN_SCROLL_HEIGHT):
    return max(least, min(most, monitor - chrome)) if monitor else most


def fit_to_monitor(window, parent, scroll, *limits):
    """The parent's monitor sets the first size, so the dialog does not jump; it may still open on another one."""
    def fit(source):
        scroll.set_max_content_height(scroll_height(monitor_height(source), *limits))

    fit(parent)
    window.connect('realize', lambda *_: window.get_surface().connect('enter-monitor', lambda *_: fit(window)))


def ellipsized_factory():
    """DropDown button factory: long names end in … instead of widening the column. The label asks for little
    width of its own (a few characters), so the column width decides in every theme and font, and the label
    fills whatever the column gives it."""
    factory = Gtk.SignalListItemFactory()
    factory.connect('setup', lambda _f, item: item.set_child(
        Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END, width_chars=4, max_width_chars=4)))
    factory.connect('bind', lambda _f, item: item.get_child().set_text(item.get_item().get_string()))
    return factory


def gpu_subtitle(hw):
    """What the system has and whether Whisptastic can use it, in one line."""
    if hw.gpu_ready:
        return t('sub.gpu_on', gpu=hw.gpu_ready)
    if not hw.gpus:
        return t('sub.gpu_none')
    amd = next((name for name in hw.gpus if name.startswith('AMD')), None)
    if amd and not hw.vulkan_build:
        return t('sub.gpu_no_build', gpu=amd)
    return t('sub.gpu_unsupported', gpu=amd or hw.gpus[0])


def number(value, digits=1):
    """Locale-style number: 9.6 in English, 9,6 in German."""
    text = f'{value:,.{digits}f}'
    return text.translate(str.maketrans(',.', '.,')) if i18n.language() == 'de' else text


def model_label(file):
    """Short drop-down text; the full name stands in the row subtitle and the info card. Models of the
    recommended family need no family name ("Compact"), others get it ("Whisper Turbo")."""
    entry = CATALOG_BY_FILE[file]
    default_family = next((e['name'].split()[0] for e in CATALOG_BY_FILE.values() if e.get('default')), '')
    family = entry['name'].split()[0]
    label = t(entry['variant']) if family == default_family else f"{family} {t(entry['variant'])}"
    return f"{label} ({t('model.recommended')})" if entry.get('default') else label


def group(box, title):
    if title:
        box.append(voice.label(title, 'voice-group-title'))
    rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=['voice-group'])
    rows.set_overflow(Gtk.Overflow.HIDDEN)  # a hovered expander row keeps the card's round corners
    box.append(rows)
    return rows


def set_sub(sub, text):
    """A second line only while it says something; without one the title stands centred, with no gap."""
    sub.set_text(text)
    sub.set_visible(bool(text))


def row(rows, title, subtitle, *widgets, key_text=False):
    """System-settings row: title and, if needed, a short subtitle left, controls in the right column. The column has one width
    in every row: the first control fills what its buttons (play, i) leave. A switch or number field keeps its own
    size at the right end, and without an i button an empty slot takes its place, so all switches line up."""
    line = Gtk.Box(spacing=16, css_classes=['voice-row'])
    text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True, valign=Gtk.Align.CENTER)
    heading = voice.KeyText(title, 'voice-row-title') if keytest.KEY_NAMES.search(title) else voice.label(title, 'voice-row-title')
    text.append(heading)
    sub = voice.KeyText(subtitle, 'voice-row-sub') if key_text or keytest.KEY_NAMES.search(subtitle) else voice.label(subtitle, 'voice-row-sub', wrap=True)
    sub.set_max_width_chars(34)
    sub.set_visible(bool(subtitle))
    text.append(sub)
    line.append(text)
    if widgets:
        column = Gtk.Box(spacing=CONTROL_GAP, valign=Gtk.Align.CENTER, hexpand=False)  # set: no expand from main
        column.set_size_request(DROPDOWN_WIDTH, -1)
        main, *buttons = widgets
        compact = isinstance(main, (Gtk.Switch, Gtk.SpinButton))
        main.set_hexpand(True)
        main.set_halign(Gtk.Align.END if compact else Gtk.Align.FILL)
        for widget in widgets:
            widget.set_valign(Gtk.Align.CENTER)
            column.append(widget)
        if compact and not buttons:
            slot = Gtk.Box()
            slot.set_size_request(ICON_BUTTON, -1)
            column.append(slot)
        line.append(column)
    rows.append(line)
    return line, sub


def expander(rows, title):
    """A row that opens and closes the rows below it, as libadwaita's ExpanderRow: title and a summary left, a
    chevron where the i buttons stand. Closed on every open; returns (body, summary) to fill and keep current."""
    head = Gtk.Button(css_classes=['voice-row', 'voice-expander'])
    line = Gtk.Box(spacing=16)
    text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True, valign=Gtk.Align.CENTER)
    text.append(voice.label(title, 'voice-row-title'))
    summary = voice.label('', 'voice-row-sub', wrap=True)
    summary.set_max_width_chars(34)
    text.append(summary)
    line.append(text)
    chevron = Gtk.Image(icon_name='go-next-symbolic', css_classes=['voice-chevron'])
    chevron.set_valign(Gtk.Align.CENTER)
    head.set_cursor_from_name('pointer')
    line.append(chevron)
    head.set_child(line)
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=['voice-expander-body'])
    revealer = Gtk.Revealer(child=body, transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
                            transition_duration=180)
    head.update_property([Gtk.AccessibleProperty.LABEL], [title])
    # Screen readers hear the summary too, kept current whenever it changes.
    summary.connect('notify::label', lambda label, _p: head.update_property(
        [Gtk.AccessibleProperty.DESCRIPTION], [label.get_label()]))
    # EXPANDED is 'boolean or undefined': GTK reads it as an int (-1 undefined), a Python bool warns.
    head.update_state([Gtk.AccessibleState.EXPANDED], [0])

    def toggle(_button):
        opened = not revealer.get_reveal_child()
        revealer.set_reveal_child(opened)
        chevron.set_from_icon_name('go-down-symbolic' if opened else 'go-next-symbolic')
        head.update_state([Gtk.AccessibleState.EXPANDED], [int(opened)])

    head.connect('clicked', toggle)
    rows.append(head)
    rows.append(revealer)
    return body, summary


def info_button(tooltip):
    """i button with the info card popover, as next to the model. Returns (button, card)."""
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, css_classes=['voice-info-card'])
    card.set_size_request(INFO_WIDTH, -1)
    scroll = Gtk.ScrolledWindow(child=card, hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True)
    popover = Gtk.Popover(child=scroll, css_classes=['voice-info'], has_arrow=False)
    glyph = Gtk.Label(label='i', css_classes=['voice-info-glyph'], halign=Gtk.Align.CENTER, hexpand=True, xalign=0.5)
    button = Gtk.MenuButton(child=glyph, popover=popover, css_classes=['voice-icon'])

    def limit_height(button, _param):
        if button.get_active() and (root := button.get_root()) and root.get_height() > 0:
            # Leave room for the popover frame and the Settings header on short screens.
            scroll.set_max_content_height(max(1, root.get_height() - 96))

    button.connect('notify::active', limit_height)
    button.set_tooltip_text(tooltip)
    return button, card


def field_button(text):
    """A button in the right column that looks like the drop-downs there: same text colour, size and alignment."""
    button = Gtk.Button(label=text, css_classes=['voice-field'])
    button.get_child().set_xalign(0)
    return button


def fill_info(card, title, note=None, facts=(), foot=None, key_text=False, keys=False):
    """Info card content: title, one-line advice, the facts as an aligned label/value grid, an optional foot."""
    while (child := card.get_first_child()) is not None:
        card.remove(child)
    for text, style in ((title, 'voice-info-title'), (note, 'voice-info-note')):
        if not text:
            continue
        widget = voice.KeyText(text, style) if keytest.KEY_NAMES.search(text) else voice.label(text, style, wrap=True)
        widget.set_max_width_chars(40)  # a wrapping label asks for its full length otherwise
        card.append(widget)
    if facts:
        grid = Gtk.Grid(column_spacing=16, row_spacing=8, css_classes=['voice-info-facts'])
        for index, (key, value) in enumerate(facts):
            if keys:  # the first column is the key itself, also a single letter or a sign
                name = voice.label(key, 'voice-key')
                name.set_halign(Gtk.Align.START)
            elif keytest.KEY_NAMES.search(key):
                name = voice.KeyText(key, 'voice-info-key')
            else:
                name = voice.label(key, 'voice-info-key')
            text = voice.KeyText(value, 'voice-info-value') if key_text or keytest.KEY_NAMES.search(value) else voice.label(value, 'voice-info-value', wrap=True)
            # a KeyText line sits low in its box: a key beside it lines up at the bottom
            name.set_valign(Gtk.Align.END if keys and isinstance(text, voice.KeyText) else Gtk.Align.START)
            grid.attach(name, 0, index, 1, 1)
            text.set_max_width_chars(28)
            text.set_hexpand(True)
            grid.attach(text, 1, index, 1, 1)
        card.append(grid)
    if foot:
        widget = voice.KeyText(foot, 'voice-info-foot') if keytest.KEY_NAMES.search(foot) else voice.label(foot, 'voice-info-foot', wrap=True)
        widget.set_max_width_chars(40)
        card.append(widget)


class VoiceMeter:
    """Absolute level for the microphone test: what the bar shows is what the microphone delivers.

    Fixed dB scale (no auto gain), voice RMS after a 100 Hz high-pass, a noise gate a few dB above the
    measured room noise, and meter ballistics (fast rise, slow fall) so speech reads as one smooth motion."""
    FLOOR_DB = -60.0  # empty bar
    TOP_DB = -9.0  # full bar: loud speech close to the microphone
    GATE_DB = 6.0  # dB above room noise that still counts as silence
    RISE = 0.7  # per 25 ms frame: reaches a syllable within ~50 ms
    FALL = 0.22  # per 25 ms frame: falls within ~200 ms, quick but no flicker between words
    HOLD_FRAMES = 32  # peak marker stays 0.8 s
    NOISE_RISE = 0.05  # dB per 25 ms frame the room-noise estimate may climb

    def __init__(self):
        self.reset()

    def reset(self):
        self.level = 0.0
        self.peak = 0.0
        self.hold = 0
        self.history = []
        self.noise = self.FLOOR_DB

    def push(self, voice_db):
        """One 25 ms frame (voice RMS dBFS); returns the shown level 0..1."""
        self.history = (self.history + [voice_db])[-120:]  # 3 s
        ordered = sorted(self.history)
        if len(ordered) < 20:
            self.noise = ordered[0]  # first 0.5 s: the quietest frame is the best room-noise guess
        else:
            quiet = ordered[len(ordered) // 10]
            # Falls at once, rises only 2 dB/s: three seconds of speech without a pause must not turn into
            # "room noise" and empty the bar.
            self.noise = quiet if quiet < self.noise else min(quiet, self.noise + self.NOISE_RISE)
        target = 0.0
        if voice_db >= max(self.noise + self.GATE_DB, self.FLOOR_DB):
            target = min(1.0, (voice_db - self.FLOOR_DB) / (self.TOP_DB - self.FLOOR_DB))
        self.level += (target - self.level) * (self.RISE if target > self.level else self.FALL)
        if self.level >= self.peak:
            self.peak, self.hold = self.level, self.HOLD_FRAMES
        elif self.hold:
            self.hold -= 1
        else:
            self.peak = max(self.level, self.peak - 0.03)
        return self.level


CLIP_DB = -0.5  # only real clipping counts; normal plosives (p, t, k) peak a few dB below


QUIET_DB = -45.0  # voice RMS below this at its loudest: too quiet for reliable recognition


def verdict(peak_db, voice_db, noise_db):
    """Traffic light (text, colour) for the last 1.5 s: loudest sample peak (clipping, mute) and loudest
    voice RMS (speech present, loud enough), both compared on the same scale the bar shows."""
    if peak_db < voice.MUTED_DB:
        return t('test.muted'), 'red'
    if voice_db < noise_db + VoiceMeter.GATE_DB:
        return t('test.speak'), 'idle'
    if peak_db >= CLIP_DB:
        return t('test.clipping'), 'red'
    if voice_db < QUIET_DB:
        return t('test.quiet'), 'amber'
    return t('test.good'), 'green'


MODIFIER_KEYS = {getattr(Gdk, f'KEY_{name}') for name in (
    'Control_L', 'Control_R', 'Shift_L', 'Shift_R', 'Alt_L', 'Alt_R', 'Meta_L', 'Meta_R', 'Super_L', 'Super_R',
    'ISO_Level3_Shift', 'Hyper_L', 'Hyper_R', 'Caps_Lock', 'Num_Lock')}
KEY_MODS = (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SHIFT_MASK
            | Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.META_MASK)


def key_name(keys, keyval, code, mods):
    """hotkey name for a key press, e.g. 'super+space', from the key's unshifted symbol, or None."""
    names = set()
    if mods & Gdk.ModifierType.CONTROL_MASK:
        names.add('ctrl')
    if mods & Gdk.ModifierType.SHIFT_MASK:
        names.add('shift')
    if mods & Gdk.ModifierType.ALT_MASK:
        names.add('alt')
    if mods & (Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.META_MASK):
        names.add('super')
    base = keyval
    try:
        group = keys.get_group() if keys.get_current_event() is not None else 0
        found = keys.get_widget().get_display().translate_key(code, 0, group)
        if found and found[0]:
            base = found[1]
    except (AttributeError, TypeError):
        pass
    char = chr(Gdk.keyval_to_unicode(Gdk.keyval_to_lower(base)) or 0)
    key = 'space' if char == ' ' else char if char.isascii() and char.isalnum() else None
    return hotkey.name_of(names, key.lower()) if key else None


def key_label(name):
    """Key name as it is printed on the keyboard, in the interface language; 'none' for no extra key."""
    return keytest.label(name) if name else t('key.none')


class DictionaryWindow:
    """Add and remove dictionary entries. Every change re-reads the file first, so edits made in an editor in
    the meantime stay; comments and invalid lines are kept as they are."""

    def __init__(self, settings):
        self.settings = settings
        self.window = Gtk.Window(title=t('dict.title'), modal=True, transient_for=settings.window,
                                 resizable=False, css_classes=['voice-window'])
        voice.frame(self.window)
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', self.key)
        self.window.add_controller(keys)
        self.window.connect('notify::is-active', lambda *_: self.window.is_active() and self.reload())
        surface = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=['voice-surface'])
        surface.set_size_request(520, -1)
        self.window.set_child(Gtk.WindowHandle(child=surface))
        header = Gtk.Box(spacing=8, css_classes=['voice-header'])
        title = voice.label(t('dict.title'), 'voice-dialog-title')
        title.set_hexpand(True)
        header.append(title)
        self.info, card = info_button(t('info.dict.tip'))
        fill_info(card, t('row.dictionary'), t('info.dict.note'), foot=t('info.dict.word.text'))
        header.append(self.info)
        header.append(voice.close_button(self.close))
        surface.append(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        for edge, size in (('top', 16), ('bottom', 20), ('start', 20), ('end', 20)):
            getattr(box, f'set_margin_{edge}')(size)
        surface.append(box)

        rows = group(box, None)
        self.heard = Gtk.Entry(placeholder_text=t('dict.heard'), max_length=dictionary.MAX_SIDE, hexpand=True)
        self.word = Gtk.Entry(placeholder_text=t('dict.word'), max_length=dictionary.MAX_SIDE, hexpand=True)
        for entry, key in ((self.heard, 'dict.heard'), (self.word, 'dict.word')):
            entry.update_property([Gtk.AccessibleProperty.LABEL], [t(key)])
        self.heard.connect('activate', lambda *_: self.word.grab_focus())
        self.word.connect('activate', lambda *_: self.add())
        arrow = voice.label('→', 'voice-arrow')
        add = Gtk.Button(label=t('dict.add'), css_classes=['voice-primary'])
        add.connect('clicked', lambda *_: self.add())
        line = Gtk.Box(spacing=8, css_classes=['voice-row'])
        for widget in (self.heard, arrow, self.word, add):
            widget.set_valign(Gtk.Align.CENTER)
            line.append(widget)
        rows.append(line)

        box.append(voice.label(t('dict.entries'), 'voice-group-title'))
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=['voice-group'])
        self.scroll = Gtk.ScrolledWindow(child=self.list, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                         propagate_natural_height=True)
        fit_to_monitor(self.window, settings.window, self.scroll,
                       DICT_SCROLL_HEIGHT, DICT_CHROME, DICT_MIN_SCROLL_HEIGHT)
        box.append(self.scroll)
        footer = Gtk.Box(spacing=12, margin_top=16)
        self.status = voice.label('', 'voice-row-sub', wrap=True)
        self.status.set_hexpand(True)
        footer.append(self.status)
        open_file = Gtk.Button(label=t('dict.open_file'))
        open_file.connect('clicked', lambda *_: self.open_file())
        footer.append(open_file)
        box.append(footer)
        self.words = dictionary.Dictionary()
        self.reload()

    def present(self):
        self.window.present()
        voice.point_at_controls(self.window)
        self.heard.grab_focus()

    def key(self, _keys, key, _code, _mods):
        if key == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def reload(self, words=None, status=None):
        summary = words
        if words is None:
            try:
                words = summary = dictionary.Dictionary(dictionary.read())
            except dictionary.DictionaryError as exc:
                words, status = dictionary.Dictionary(), t(exc.args[0])
        self.words = words
        while (child := self.list.get_first_child()) is not None:
            self.list.remove(child)
        if not words.entries:
            empty = Gtk.Box(css_classes=['voice-row'])
            empty.append(voice.label(t('dict.empty'), 'voice-row-sub'))
            self.list.append(empty)
        for index, heard, word in words.entries:
            line = Gtk.Box(spacing=12, css_classes=['voice-row'])
            text = voice.label(f'{heard}  →  {word}' if heard else word, 'voice-row-title')
            text.set_ellipsize(Pango.EllipsizeMode.END)
            text.set_hexpand(True)
            line.append(text)
            if heard is None:
                line.append(voice.label(t('dict.hint_only'), 'voice-row-sub'))
            line.append(voice.icon_button('user-trash-symbolic', t('dict.remove'),
                                          lambda i=index: self.remove(i)))
            self.list.append(line)
        if status is None:
            status = t('dict.invalid_lines', lines=', '.join(map(str, words.invalid[:5]))) if words.invalid else ''
        self.status.set_text(status)
        voice.point_at_controls(self.list)
        self.settings.show_dictionary_summary(summary)  # None reads again, and names why the file is not used

    def add(self):
        try:
            words = dictionary.add(self.heard.get_text(), self.word.get_text())
        except dictionary.DictionaryError as exc:
            self.status.set_text(t(exc.args[0]))
            return
        except OSError:
            self.status.set_text(t('dict.unwritable'))
            return
        self.heard.set_text('')
        self.word.set_text('')
        self.heard.grab_focus()
        self.reload(words)

    def remove(self, index):
        try:
            words = dictionary.remove(index, self.words.lines[index])
        except dictionary.DictionaryError:
            words = None
        except OSError:
            self.status.set_text(t('dict.unwritable'))
            return
        if words is None:
            self.reload(status=t('dict.changed'))  # changed outside meanwhile: show the file as it is now
            return
        self.reload(words)

    def open_file(self):
        try:
            dictionary.ensure()
        except (dictionary.DictionaryError, OSError):
            self.status.set_text(t('dict.unwritable'))
            return
        launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(str(dictionary.PATH)))
        launcher.launch(self.window, None, self.opened)

    def opened(self, launcher, result):
        try:
            launcher.launch_finish(result)
        except GLib.Error:
            self.status.set_text(t('dict.no_editor', path=str(dictionary.PATH)))

    def close(self, *_):
        self.window.destroy()
        return True


class SettingsWindow:
    def __init__(self, main):
        self.main = main
        self.settings = voice.load_settings()
        self.audio = None
        self.test_query = None  # thread that asks for the devices while a level test waits for them
        self.test_started = 0.0
        self.peaks = []
        self.level = 0.0
        self.light = 'idle'
        self.meter = VoiceMeter()
        self.pacer = voice.FramePacer()
        layered = getattr(main, 'layered', False)
        # A layer surface cannot be a dialog parent; then the main layer hides while settings are open.
        self.window = Gtk.Window(title=t('settings.window'), modal=not layered,
                                 transient_for=None if layered else main.window,
                                 resizable=False, css_classes=['voice-window'])
        voice.frame(self.window)
        self.window.connect('close-request', self.close)
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', self.key)
        self.window.add_controller(keys)

        surface = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=['voice-surface'])
        surface.set_size_request(560, -1)
        self.window.set_child(Gtk.WindowHandle(child=surface))
        header = Gtk.Box(spacing=8, css_classes=['voice-header'])
        title = voice.label(t('settings.title'), 'voice-dialog-title')
        title.set_hexpand(True)
        header.append(title)
        header.append(voice.close_button(self.close))
        surface.append(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        for edge, size in (('top', 16), ('bottom', 20), ('start', 20), ('end', 20)):
            getattr(box, f'set_margin_{edge}')(size)
        self.scroll = Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                         propagate_natural_height=True, propagate_natural_width=False,
                                         min_content_width=560, max_content_width=560)
        fit_to_monitor(self.window, main.window, self.scroll)
        surface.append(self.scroll)

        rows = group(box, t('group.input'))
        main.ask_microphone()
        self.inventory = main.inventory  # still the last answer while PipeWire is slow; poll_devices() asks on
        self.mic_choices = []
        self.mic_model = Gtk.StringList()
        self.mic = Gtk.DropDown(model=self.mic_model)
        self.mic.set_factory(ellipsized_factory())
        plain = Gtk.SignalListItemFactory()  # the open list shows full names
        plain.connect('setup', lambda _f, item: item.set_child(Gtk.Label(xalign=0)))
        plain.connect('bind', lambda _f, item: item.get_child().set_text(item.get_item().get_string()))
        self.mic.set_list_factory(plain)
        self.updating_mics = False
        self.fill_microphones()
        self.mic.connect('notify::selected', self.mic_changed)
        _line, self.mic_now = row(rows, t('row.microphone'), '', self.mic)
        self.bars = Gtk.DrawingArea(content_height=14, valign=Gtk.Align.CENTER)
        self.shown_level = 0.0  # what the meter draws; follows self.level every display frame
        self.animating = None  # tick callback id while the drawn level glides; none at rest (no idle frames)
        self.bars.set_draw_func(self.draw_bars)
        self.bars.update_property([Gtk.AccessibleProperty.LABEL], [t('a11y.level')])
        voice.follow_theme(self.window, lambda: self.bars.queue_draw())
        self.test_button = Gtk.ToggleButton(label=t('test.start'), css_classes=['voice-test'])
        self.test_button.set_size_request(TEST_BUTTON_WIDTH, -1)
        self.test_button.connect('toggled', self.test_toggled)
        line, self.verdict = row(rows, t('row.level'), '', self.bars, self.test_button)
        # The row keeps the height it has with a verdict, so starting a test moves nothing below it.
        set_sub(self.verdict, t('test.speak'))
        line.set_size_request(-1, line.measure(Gtk.Orientation.VERTICAL, -1)[1])
        set_sub(self.verdict, '')

        rows = group(box, t('group.recognition'))
        options = engine_options(self.settings)
        self.models = installed_models()
        labels = [model_label(m) for m in self.models]
        if not self.models:
            labels = [t('model.none')]
        self.model = Gtk.DropDown(model=Gtk.StringList.new(labels))
        self.model.set_factory(ellipsized_factory())
        self.model.set_sensitive(bool(self.models))
        if options['model'] in self.models:
            self.model.set_selected(self.models.index(options['model']))
        self.model.connect('notify::selected', self.model_changed)
        self.info, self.info_card = info_button(t('model.info_tip'))
        row(rows, t('row.model'), '', self.model, self.info)
        self.show_model_info()
        hw = hardware(refresh=True)  # re-read on every open: a new card or driver shows up at once
        gpu_ok = hw.gpu_ready is not None
        self.gpu = Gtk.Switch(active=options['gpu'] and gpu_ok, sensitive=gpu_ok)
        self.gpu.update_property([Gtk.AccessibleProperty.LABEL], [t('row.gpu')])
        self.gpu.connect('notify::active', self.gpu_changed)
        self.hw = hw
        hardware_rows, self.hardware_sub = expander(rows, t('row.hardware'))
        row(hardware_rows, t('row.gpu'), gpu_subtitle(hw), self.gpu)
        self.threads = Gtk.SpinButton.new_with_range(1, hw.max_threads, 1)
        self.threads.set_value(min(options['threads'], hw.max_threads))
        self.threads.set_tooltip_text(t('sub.cores', threads=hw.max_threads))
        self.threads.update_property([Gtk.AccessibleProperty.LABEL], [t('sub.cores', threads=hw.max_threads)])
        self.threads.connect('value-changed', self.threads_changed)
        cpu = hw.cpu.split(' w/ ')[0]  # 'AMD Ryzen 7 7840U w/ Radeon 780M': the GPU has its own row
        row(hardware_rows, t('row.cpu'), cpu, self.threads)
        self.threads.set_visible(not self.gpu.get_active())  # thread count only matters without the GPU
        self.show_hardware()

        rows = group(box, t('group.controls'))
        self.mode_keys = list(voice.MODES)
        self.mode = Gtk.DropDown.new_from_strings([t(key) for key in voice.MODES.values()])
        for setter in (self.mode.set_factory, self.mode.set_list_factory):
            factory = Gtk.SignalListItemFactory()
            factory.connect('bind', lambda _factory, item: item.set_child(voice.key_words(item.get_item().get_string())))
            setter(factory)
        self.mode.set_selected(self.mode_keys.index(main.space_mode))
        self.mode.connect('notify::selected', self.mode_changed)
        self.keys_info, card = info_button(t('info.keys.tip'))
        fill_info(card, t('info.keys.tip'), facts=(
            ('Space', f"{t('hint.pause')} / {t('hint.stop')}"), ('Enter', t('hint.done')), ('Esc', t('key.discard')),
            ('⌫', t('hint.restart')), (t('key.right_ctrl'), t('info.keys.rctrl')), ('M', t('info.keys.mode')),
            ('P', t('info.keys.view'))), keys=True)
        row(rows, t('row.space'), '', self.mode, self.keys_info)
        self.right_ctrl = Gtk.Switch(active=voice.right_ctrl_dictation(self.settings))
        self.right_ctrl.update_property([Gtk.AccessibleProperty.LABEL], [t('row.right_ctrl')])
        self.right_ctrl.connect('notify::active', self.right_ctrl_changed)
        self.right_ctrl_info, self.right_ctrl_card = info_button(t('info.right_ctrl.tip'))
        fill_info(self.right_ctrl_card, t('row.right_ctrl'), t('info.right_ctrl.note'),
                  [(t(f'info.right_ctrl.{k}'), t(f'info.right_ctrl.{k}.text')) for k in ('terminal', 'guard')])
        row(rows, t('row.right_ctrl'), '', self.right_ctrl, self.right_ctrl_info)
        self.view = Gtk.DropDown.new_from_strings([t(f'view.{view}') for view in voice.VIEWS])
        start = self.settings.get('start_view')
        self.view.set_selected(voice.VIEWS.index(start if start in voice.VIEWS else voice.VIEWS[0]))
        self.view.connect('notify::selected', self.view_changed)
        row(rows, t('row.view'), '', self.view)
        if layered:  # a normal window (no gtk4-layer-shell) is placed by the desktop, not by Whisptastic
            self.placement = Gtk.DropDown.new_from_strings([t(f'pos.{key}') for key in voice.PLACEMENTS])
            self.placement.set_selected(voice.PLACEMENTS.index(main.placement))
            self.placement.connect('notify::selected', self.placement_changed)
            row(rows, t('row.position'), '', self.placement)

        self.key_button = field_button(key_label(hotkey.configured(self.settings)))
        self.key_button.get_child().add_css_class('voice-key')
        self.key_button.get_child().set_halign(Gtk.Align.START)
        self.key_button.connect('clicked', lambda *_: self.record_key())
        self.recording_key = False
        self.key_info, card = info_button(t('info.key.tip'))
        fill_info(card, t('row.key'), t('info.key.note'),
                  [(t('info.key.agents'), t('info.key.agents.text'))], key_text=True)
        _line, self.key_sub = row(rows, t('row.key'), '', self.key_button, self.key_info, key_text=True)
        self.show_key_notes()
        self.dict_button = field_button(t('dict.edit'))
        self.dict_button.connect('clicked', lambda *_: DictionaryWindow(self).present())
        _line, self.dict_sub = row(rows, t('row.dictionary'), '', self.dict_button)
        self.show_dictionary_summary()
        self.symbols = Gtk.Switch(active=voice.spoken_symbols(self.settings))
        self.symbols.update_property([Gtk.AccessibleProperty.LABEL], [t('row.symbols')])
        self.symbols.connect('notify::active', lambda switch, _param: self.save(spoken_symbols=switch.get_active()))
        self.symbols_info, card = info_button(t('info.symbols.tip'))
        fill_info(card, t('row.symbols'), t('info.symbols.foot'),  # one line per sign, only the names to say
                  [(sign, ', '.join(names)) for sign, names, _variants in dictionary.SYMBOL_NAMES])
        row(rows, t('row.symbols'), t('sub.symbols'), self.symbols, self.symbols_info)

        rows = group(box, t('group.general'))
        self.language = Gtk.DropDown.new_from_strings([t(f'lang.{code}') for code in i18n.CHOICES])
        self.language.set_selected(i18n.CHOICES.index(i18n.configured()))
        self.language.connect('notify::selected', self.language_changed)
        row(rows, t('row.language'), '', self.language)
        self.player = sound.Player()
        self.sound = Gtk.DropDown.new_from_strings([t(f'sound.{key}') for key in sound.CHOICES])
        self.sound.set_selected(sound.CHOICES.index(sound.choice(self.settings)))
        self.sound.connect('notify::selected', self.sound_changed)
        self.sound_preview = voice.icon_button('media-playback-start-symbolic', t('tip.sound_preview'),
                                               lambda: self.player.play(self.sound_choice()))
        row(rows, t('row.error_sound'), '', self.sound, self.sound_preview)
        self.sound_preview.set_sensitive(self.sound_choice() != 'off')
        self.show_current_microphone()
        self.timer = GLib.timeout_add(25, self.tick)  # one meter frame per tick
        self.device_timer = GLib.timeout_add(DEVICE_POLL_MS, self.poll_devices)
        self.device_query = None  # thread of the latest device query

    def present(self):
        self.window.present()
        # GTK focuses the first field on open; nothing should look selected until the user acts.
        GLib.idle_add(lambda: self.window.set_focus(None) or False)

    def save(self, **changes):
        self.settings.update(changes)
        voice.save_settings(**changes)

    def model_changed(self, *_):
        if not self.models:
            return
        self.save(model=self.models[self.model.get_selected()])
        self.show_model_info()

    def show_model_info(self):
        """Info card: name, one-line advice, then the facts as an aligned label/value grid."""
        while (child := self.info_card.get_first_child()) is not None:
            self.info_card.remove(child)
        if not self.models:
            self.info_card.append(voice.label(t('model.none_info'), 'voice-info-note', wrap=True))
            return
        entry = CATALOG_BY_FILE[self.models[self.model.get_selected()]]
        wer = entry.get('wer')
        facts = ((t('model.fact.languages'), t(entry['languages'])),
                 (t('model.fact.errors'), t('model.errors.measured', value=number(wer)) if wer is not None
                  else t('model.errors.unmeasured')),
                 (t('model.fact.speed'), t(entry['speed'])),
                 (t('model.fact.size'), f"{number(entry['bytes'] / 1e6, 0)} MB"))
        fill_info(self.info_card, f"{entry['name']} · {t(entry['variant'])}", t(entry['note']), facts)

    def fill_microphones(self):
        """(Re)build the device list from PipeWire, keeping the saved choice selected."""
        current = self.settings.get('microphone', 'auto')
        choices, titles = microphone_choices(self.settings, self.inventory)
        self.updating_mics = True
        try:
            self.mic_choices = choices
            self.mic_model.splice(0, self.mic_model.get_n_items(), titles)
            self.mic.set_selected(choices.index(current))
        finally:
            self.updating_mics = False

    def show_current_microphone(self):
        try:
            mic, note = resolve_microphone(self.mic_choices[self.mic.get_selected()], self.inventory)
        except VoiceError as exc:
            set_sub(self.mic_now, str(exc) if self.inventory.answered else '')
            return None
        # Bluetooth details only on demand; a small marker shows that there is something to read.
        headsets = '\n'.join(f'Bluetooth: {item}' for item in self.inventory.idle_headsets)
        self.mic_now.set_tooltip_text(headsets or None)
        marker = t('sub.bluetooth').removeprefix(' · ') if headsets else ''
        set_sub(self.mic_now, ' · '.join(filter(None, (note, marker))))  # a fallback microphone must stay visible
        return mic.name

    def poll_devices(self):
        """Ask PipeWire in a thread: pw-dump may take 3 s to give up. One query at a time."""
        if self.device_query is None or not self.device_query.is_alive():
            self.device_query = threading.Thread(
                target=lambda: GLib.idle_add(self.show_devices, audio_inventory()), daemon=True)
            self.device_query.start()
        return True

    def show_devices(self, inventory):
        if not self.device_timer or not inventory.answered:  # closed while the query ran, or nothing new
            return False
        self.main.inventory = inventory
        if inventory.microphones:
            self.main.withdraw_no_microphone()
        changed = (not self.inventory.answered or inventory.microphones != self.inventory.microphones
                   or inventory.default != self.inventory.default
                   or inventory.idle_headsets != self.inventory.idle_headsets)
        if changed:
            self.inventory = inventory
            self.fill_microphones()
            self.show_current_microphone()
        return False

    def mic_changed(self, *_):
        if self.updating_mics:
            return
        choice = self.mic_choices[self.mic.get_selected()]
        mic = self.inventory.find(choice)
        self.save(microphone=choice, **({'microphone_title': mic.title} if mic else {}))
        self.show_current_microphone()
        if self.test_button.get_active():
            self.start_test()  # restart on the new device, the button stays pressed

    def mode_changed(self, *_):
        mode = self.mode_keys[self.mode.get_selected()]
        self.main.set_space_mode(mode)

    def right_ctrl_changed(self, switch, _param):
        active = switch.get_active()
        self.save(right_ctrl_dictation=active)
        self.main.set_right_ctrl_enabled(active)

    def view_changed(self, *_):
        self.save(start_view=voice.VIEWS[self.view.get_selected()])

    def placement_changed(self, *_):
        """Applies when the main window shows again (it is hidden while the settings are open)."""
        placement = voice.PLACEMENTS[self.placement.get_selected()]
        self.main.placement = placement
        self.save(placement=placement)

    def language_changed(self, *_):
        """Switch the interface language at once: main window live, this window is rebuilt in place."""
        choice = i18n.CHOICES[self.language.get_selected()]
        self.save(ui_language=choice)
        self.main.set_language(i18n.resolve(choice))
        GLib.idle_add(self.reopen)

    def reopen(self):
        """Rebuild in the new language without flashing the main layer in between."""
        can_reopen = self.main.state == 'pause' and self.main.pending_action is None
        self.close(show_main=not can_reopen)
        if can_reopen:
            self.main.open_settings()
        return False

    def sound_choice(self):
        return sound.CHOICES[self.sound.get_selected()]

    def sound_changed(self, *_):
        self.save(error_sound=self.sound_choice())
        self.sound_preview.set_sensitive(self.sound_choice() != 'off')

    def gpu_changed(self, switch, _param):
        self.save(gpu=switch.get_active())
        self.threads.set_visible(not switch.get_active())
        self.show_hardware()

    def threads_changed(self, button):
        self.save(threads=int(button.get_value()))
        self.show_hardware()

    def show_hardware(self):
        """The closed hardware row still shows the chosen hardware."""
        if self.gpu.get_active():
            text = t('sub.hardware_gpu', gpu=self.hw.gpu_ready)
        else:
            text = t('sub.hardware_cpu', threads=int(self.threads.get_value()))
        self.hardware_sub.set_text(text)

    def test_toggled(self, button):
        if button.get_active():
            self.start_test()
        else:
            self.stop_test()

    def start_test(self):
        """Like a recording: ask for the devices first, and record nothing if the answer takes too long."""
        self.close_test_audio()  # never leave an earlier recorder running
        self.test_started = time.monotonic()
        answer = []

        def ask():
            answer.append(audio_inventory())
            GLib.idle_add(self.test_devices, query, answer)

        query = self.test_query = threading.Thread(target=ask, daemon=True)
        query.start()
        query.join(voice.MIC_WAIT)
        if answer:
            self.test_devices(query, answer)
        else:
            self.test_button.set_label(t('test.stop'))
            set_sub(self.verdict, t('state.waiting_microphone'))

    def test_devices(self, query, answer):
        if self.test_query is not query or self.main.state == 'closed':  # called off, given up or taken already
            return False
        self.test_query = None
        inventory = answer[0]
        if not inventory.answered or time.monotonic() - self.test_started > voice.START_LIMIT:
            self.stop_test(t('error.no_microphone'))
            return False
        self.show_devices(inventory)
        self.record_test()
        return False

    def record_test(self):
        target = self.show_current_microphone()
        if target is None:
            self.test_button.set_active(False)
            return
        try:
            self.audio = Audio(self.main.runtime)
            self.audio.start(target)
        except (VoiceError, OSError) as exc:
            self.stop_test(str(exc) if isinstance(exc, VoiceError) else t('test.failed'))
            return
        self.test_started = time.monotonic()
        self.peaks.clear()
        self.meter.reset()
        self.pacer = voice.FramePacer()
        self.test_button.set_label(t('test.stop'))
        set_sub(self.verdict, t('test.speak'))

    def close_test_audio(self):
        if self.audio is not None:
            audio, self.audio = self.audio, None
            try:
                audio.close()  # kills the recorder, the nameless audio file disappears with its descriptor
            except VoiceError:
                pass

    def stop_test(self, message=None):
        self.test_query = None
        self.close_test_audio()
        self.test_button.set_label(t('test.start'))
        if self.test_button.get_active():
            self.test_button.set_active(False)
        set_sub(self.verdict, message or '')
        self.level = 0.0
        self.glide()
        self.show_light('idle')

    def show_light(self, colour):
        self.light = colour
        self.bars.queue_draw()

    def draw_bars(self, _area, cr, width, height):
        """Segmented level meter drawn strictly from the 5-token palette (zero gradients)."""
        palette = voice.PALETTE[voice.theme()]
        lit_colour = {
            'green': palette['accent'],
            'amber': palette['ink'],
            'red': palette['signal'],
            'idle': palette['accent'],
        }[self.light]
        lit_scale = 0.72 if self.light == 'amber' else 1.0
        active = self.audio is not None
        filled = self.shown_level * METER_SEGMENTS if active else 0.0
        hold = math.ceil(self.meter.peak * METER_SEGMENTS - 0.15) - 1 if active else -1
        step = (width + 2) / METER_SEGMENTS  # the last segment ends flush with the right edge
        for i in range(METER_SEGMENTS):
            # The segment the level is inside lights in proportion, so the edge glides instead of jumping.
            share = 1.0 if i == hold else min(1.0, max(0.0, filled - i))
            cr.set_source_rgba(*palette['ink'], 0.14)
            x, w, r = i * step, step - 2, 1.0
            self.segment(cr, x, w, height, r)
            if share > 0:
                cr.set_source_rgba(*lit_colour, share * lit_scale)
                self.segment(cr, x, w, height, r)

    @staticmethod
    def segment(cr, x, w, height, r):
        cr.new_sub_path()
        cr.arc(x + w - r, r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, height - r, r, 0, math.pi / 2)
        cr.arc(x + r, height - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()
        cr.fill()

    def glide(self):
        """Start gliding the drawn level towards self.level (no-op while it already glides)."""
        if self.animating is None:
            self.animating = self.bars.add_tick_callback(self.animate_bars)

    def animate_bars(self, _widget, _clock):
        """Each display frame: move the drawn level part of the way to the measured one (60-144 Hz instead
        of the 40 Hz level frames). Stops at rest, so an idle window draws nothing."""
        target = self.level if self.audio is not None else 0.0
        if abs(target - self.shown_level) > 0.002:
            self.shown_level += (target - self.shown_level) * METER_SMOOTH
        else:
            self.shown_level = target
            self.animating = None
        self.bars.queue_draw()
        return GLib.SOURCE_CONTINUE if self.animating is not None else GLib.SOURCE_REMOVE

    def tick(self):
        if self.audio is None:
            if self.test_query is not None and time.monotonic() - self.test_started > voice.START_LIMIT:
                self.stop_test(t('error.no_microphone'))
            return True
        try:
            self.audio.check_capture()
            frames = self.audio.frames()
        except (VoiceError, OSError) as exc:
            self.stop_test(str(exc) if isinstance(exc, VoiceError) else None)
            return True
        now = time.monotonic()
        self.pacer.add(frames or [], now)
        shown = self.pacer.take(now)
        for peak_db, voice_db in shown:
            self.level = self.meter.push(voice_db)
            self.peaks = (self.peaks + [(peak_db, voice_db)])[-60:]  # 1.5 s of 25 ms frames
        if shown:
            self.glide()
            text, colour = verdict(max(p for p, _v in self.peaks), max(v for _p, v in self.peaks),
                                   self.meter.noise)
            if now - self.test_started > 0.6:
                set_sub(self.verdict, text)
                self.show_light(colour)
        if now - self.test_started > TEST_SECONDS:
            self.stop_test()
        return True

    def key(self, keys, key, code, mods):
        if self.recording_key:
            return self.take_key(keys, key, code, mods)
        if key == voice.Gdk.KEY_Escape:
            self.close()
            return True
        return False

    # extra dictation key
    def record_key(self):
        self.recording_key = True
        self.key_button.set_label(t('key.press'))
        self.key_button.get_child().remove_css_class('voice-key')
        set_sub(self.key_sub, t('sub.key_recording'))

    def take_key(self, keys, key, code, mods):
        if key in MODIFIER_KEYS:
            return True  # wait for the key that comes with the modifiers
        if key == Gdk.KEY_Escape and not mods & KEY_MODS:
            self.end_key_recording()
            return True
        if key in (Gdk.KEY_BackSpace, Gdk.KEY_Delete) and not mods & KEY_MODS:
            self.end_key_recording('')  # no extra key, Ctrl+Alt+V alone
            return True
        name = key_name(keys, key, code, mods)
        why = hotkey.problem(name) if name else 'key.invalid'
        if why:
            self.end_key_recording()
            set_sub(self.key_sub, t(why, name=key_label(name) if name else '?'))
            return True
        self.end_key_recording(name)
        return True

    def end_key_recording(self, name=None):
        self.recording_key = False
        if name is not None:
            self.save(dictation_key=name)
        self.key_button.set_label(key_label(hotkey.configured(self.settings)))
        self.key_button.get_child().add_css_class('voice-key')
        self.key_button.get_child().set_halign(Gtk.Align.START)
        self.show_key_notes()

    def show_key_notes(self):
        """Subtitle: only warnings for the extra key. The desktop is asked in a thread."""
        name = hotkey.configured(self.settings)
        notes = []
        if name:
            mods, letter = hotkey.parse(name)
            if hotkey.legacy(mods, letter) is None:
                notes.append(t('key.warn_kitty'))
            if (name != hotkey.DEFAULT or 'dictation_key' in self.settings) and len(mods) == 1 and mods & {'ctrl', 'alt'}:
                notes.append(t('key.warn_common'))
        set_sub(self.key_sub, ' · '.join(notes))
        if name:
            def ask():
                owner = hotkey.desktop_owner(name)
                if owner:
                    GLib.idle_add(self.show_desktop_owner, name, owner)
            threading.Thread(target=ask, daemon=True).start()

    def show_desktop_owner(self, name, owner):
        if name == hotkey.configured(self.settings) and not self.recording_key and self.window.get_visible():
            warning, shown = t('key.warn_desktop', owner=owner), self.key_sub.get_text()
            if warning not in shown:  # an earlier look at the key row may have answered already
                set_sub(self.key_sub, ' · '.join(filter(None, (warning, shown))))
        return False

    def show_dictionary_summary(self, words=None):
        if words is None:
            try:
                words = dictionary.Dictionary(dictionary.read())
            except dictionary.DictionaryError as exc:
                set_sub(self.dict_sub, t(exc.args[0]))
                return
        count = len(words.entries)
        text = t('sub.dictionary.0') if not count else t('sub.dictionary.1') if count == 1 else \
            t('sub.dictionary.n', count=count)
        if words.invalid:
            text += ' · ' + t('dict.invalid_lines', lines=', '.join(map(str, words.invalid[:5])))
        set_sub(self.dict_sub, text)

    def close(self, *_, show_main=True):
        self.stop_test()
        if self.animating is not None:  # the window goes away: no frame callback may outlive it
            self.bars.remove_tick_callback(self.animating)
            self.animating = None
        for attr in ('timer', 'device_timer'):
            if getattr(self, attr):
                GLib.source_remove(getattr(self, attr))
                setattr(self, attr, 0)
        self.window.destroy()
        self.main.show_microphone()
        if show_main and not self.main.window.get_visible() and self.main.state != 'closed':
            self.main.window.set_visible(True)
        return True
