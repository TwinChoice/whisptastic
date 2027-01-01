# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
"""Whisptastic texts in English and German.

The interface language comes from settings.json ("ui_language": "auto", "de" or "en"). "auto" follows the
desktop: the harnesses start Whisptastic with LANG=C.UTF-8, so the process environment alone is not enough
and the Plasma and system locale files are read as well. Every visible text goes through t().
"""
import json
import os
import secrets
import stat
import sys
from pathlib import Path

LANGUAGES = ('en', 'de')
CHOICES = ('auto', 'en', 'de')
SETTINGS = Path.home() / '.config/whisptastic/settings.json'

STRINGS = {
    'lang.auto': {'en': 'Automatic', 'de': 'Automatisch'},
    'lang.en': {'en': 'English', 'de': 'English'},
    'lang.de': {'en': 'Deutsch', 'de': 'Deutsch'},
    'app.description': {'en': 'Whisptastic: local dictation for Wayland', 'de': 'Whisptastic: lokales Diktat für Wayland'},
    'app.recording_title': {'en': '● Whisptastic · recording', 'de': '● Whisptastic · Aufnahme'},
    'tip.close': {'en': 'Close (Esc)', 'de': 'Schließen (Esc)'},
    'tip.compact': {'en': 'Mini view (P)', 'de': 'Mini-Ansicht (P)'},
    'view.studio': {'en': 'Standard', 'de': 'Standard'},
    'view.pill': {'en': 'Mini', 'de': 'Mini'},
    'tip.settings': {'en': 'Settings (S)', 'de': 'Einstellungen (S)'},
    'tip.record': {'en': 'Record / pause (Space)', 'de': 'Aufnahme / Pause (Space)'},
    'tip.done': {'en': 'Done (Enter)', 'de': 'Fertig (Enter)'},
    'tip.studio': {'en': 'Standard view (P)', 'de': 'Standard (P)'},
    'tip.microphone': {'en': 'Microphone: {title}', 'de': 'Mikrofon: {title}'},
    'detail.mic_locked': {'en': 'Can be changed after this recording', 'de': 'Nach dieser Aufnahme wechselbar'},
    'menu.microphone': {'en': 'Microphone', 'de': 'Mikrofon'},
    'menu.mic_settings': {'en': 'Level test and settings …', 'de': 'Pegeltest und Einstellungen …'},
    'tip.copy': {'en': 'Other apps can read the copy until you copy something else',
                 'de': 'Andere Programme können die Kopie lesen, bis du etwas anderes kopierst'},
    'a11y.level': {'en': 'Microphone level', 'de': 'Mikrofonpegel'},
    'a11y.progress': {'en': 'Transcription progress', 'de': 'Transkriptions-Fortschritt'},
    'tip.again': {'en': 'Insert the last dictation again (R)', 'de': 'Letztes Diktat erneut einfügen (R)'},
    'key.discard': {'en': 'Discard', 'de': 'Verwerfen'},
    'key.right_ctrl': {'en': 'Right Ctrl', 'de': 'Rechte Strg'},
    # Space key modes: named after what Space does, so they explain themselves
    'mode.pause': {'en': 'Space pauses', 'de': 'Space pausiert'},
    'mode.tap': {'en': 'Space finishes', 'de': 'Space beendet'},
    'mode.hold': {'en': 'Hold Space', 'de': 'Space halten'},
    'hint.pause': {'en': 'Record', 'de': 'Aufnehmen'},
    'hint.tap': {'en': 'Record', 'de': 'Aufnehmen'},
    'hint.hold': {'en': 'Hold to talk', 'de': 'Halten zum Sprechen'},
    'hint.stop': {'en': 'Pause', 'de': 'Pause'},
    'hint.continue': {'en': 'Continue', 'de': 'Weiter'},
    'hint.done': {'en': 'Done', 'de': 'Fertig'},
    'hint.restart': {'en': 'Start over', 'de': 'Neu starten'},
    'hint.close': {'en': 'Close', 'de': 'Schließen'},
    'state.ready': {'en': 'Ready', 'de': 'Bereit'},
    'state.waiting_microphone': {'en': 'Waiting for the microphone', 'de': 'Warte auf das Mikrofon'},
    'state.recording': {'en': 'Recording', 'de': 'Aufnahme'},
    'state.paused': {'en': 'Paused', 'de': 'Pause'},
    'status.nothing_inserted': {'en': 'Nothing inserted', 'de': 'Nichts eingefügt'},
    'status.recording_kept': {'en': 'Recording kept', 'de': 'Aufnahme bleibt'},
    'status.transcribing': {'en': 'Transcribing', 'de': 'Wird transkribiert'},
    'status.limit': {'en': 'Maximum length reached', 'de': 'Maximale Länge erreicht'},
    'status.ready': {'en': 'Transcript ready', 'de': 'Transkript liegt bereit'},
    'detail.local': {'en': 'On this computer', 'de': 'Lokal'},
    'detail.percent': {'en': '{value} %', 'de': '{value} %'},
    'detail.limit': {'en': '{minutes} minutes recorded', 'de': '{minutes} Minuten aufgenommen'},
    'detail.release': {'en': 'Release the keys', 'de': 'Tasten loslassen'},
    'detail.copied': {'en': 'Copied', 'de': 'Kopiert'},
    'detail.copied_all': {'en': 'Copied · closes in {seconds} s', 'de': 'Kopiert · schließt in {seconds} s'},
    'detail.copy_failed': {'en': 'Copy failed', 'de': 'Kopieren fehlgeschlagen'},
    'copy.kept': {'en': 'The copy stays in the clipboard. Ctrl+C here removes it.',
                  'de': 'Die Kopie bleibt in der Zwischenablage. Strg+C hier entfernt sie.'},
    'detail.text_kept': {'en': 'Kept until you close the window', 'de': 'Bleibt, bis du das Fenster schließt'},
    'preview.hidden': {'en': 'Text hidden', 'de': 'Text verdeckt'},
    'button.show_text': {'en': 'Show text', 'de': 'Text zeigen'},
    'button.copy': {'en': 'Copy all', 'de': 'Alles kopieren'},
    'warn.quiet_piece': {'en': 'A very quiet part was skipped · check the text',
                         'de': 'Ein sehr leiser Teil wurde übersprungen · Text prüfen'},
    'notify.quiet_piece': {'en': 'A quiet part was skipped\nCheck the text.',
                           'de': 'Leiser Teil übersprungen\nText prüfen.'},
    'warn.muted': {'en': 'No signal · microphone muted?', 'de': 'Kein Signal · Mikrofon stumm?'},
    'warn.reset': {'en': 'Discard {length}? Press ⌫ again', 'de': '{length} verwerfen? Nochmal ⌫ drücken'},
    'warn.close': {'en': 'Discard {length}? Press Esc or × again',
                   'de': '{length} verwerfen? Nochmal Esc oder × drücken'},
    'warn.short': {'en': 'Too short', 'de': 'Zu kurz'},
    'warn.limit': {'en': '{left} left', 'de': 'Noch {left}'},
    'error.generic': {'en': 'Recording not processed.', 'de': 'Aufnahme nicht verarbeitet.'},
    'error.recording': {'en': 'Recording error.', 'de': 'Aufnahmefehler.'},
    'error.no_signal': {'en': 'No signal. Check the microphone.', 'de': 'Kein Signal. Mikrofon prüfen.'},
    'error.no_display': {'en': 'No Wayland desktop found.', 'de': 'Kein Wayland-Desktop gefunden.'},
    'error.runtime_check': {'en': 'Private memory folder not usable.', 'de': 'Privater Speicherordner nicht nutzbar.'},
    'error.already_open': {'en': 'Whisptastic is already open.', 'de': 'Whisptastic ist schon offen.'},
    'error.already_open_by': {'en': 'Whisptastic is already recording for {agent}.',
                              'de': 'Whisptastic nimmt schon für {agent} auf.'},
    'error.daemon': {'en': 'The dictation service does not answer. Try again.',
                     'de': 'Der Diktierdienst antwortet nicht. Noch einmal versuchen.'},
    'error.daemon_home': {'en': 'The dictation service runs for a different home folder.',
                          'de': 'Der Diktierdienst läuft für einen anderen Home-Ordner.'},
    'error.daemon_version': {'en': 'Whisptastic was updated. Close your open agent sessions and start them again.',
                             'de': 'Whisptastic wurde aktualisiert. Offene Agenten-Sitzungen beenden und neu starten.'},
    'error.no_microphone': {'en': 'No microphone found. Connect one.',
                            'de': 'Kein Mikrofon gefunden. Eines anschließen.'},
    'error.no_model': {'en': 'No speech model. Run ~/.local/share/whisptastic/install.sh.',
                       'de': 'Kein Sprachmodell. ~/.local/share/whisptastic/install.sh ausführen.'},
    'error.stuck': {'en': 'Speech recognition hangs.', 'de': 'Spracherkennung hängt.'},
    'error.too_big': {'en': 'Text too long.', 'de': 'Text zu lang.'},
    'error.utf8': {'en': 'Speech recognition failed.', 'de': 'Spracherkennung fehlgeschlagen.'},
    'error.control': {'en': 'Text blocked: it contains control characters.',
                      'de': 'Text gesperrt: Er enthält Steuerzeichen.'},
    'error.no_speech': {'en': 'No speech recognised.', 'de': 'Keine Sprache erkannt.'},
    'error.no_space': {'en': 'Memory full. Free some, then try again.',
                       'de': 'Speicher voll. Platz schaffen, dann erneut.'},
    'error.bad_microphone': {'en': 'Microphone not usable.', 'de': 'Mikrofon nicht nutzbar.'},
    'error.max_reached': {'en': '{minutes} minutes reached.', 'de': '{minutes} Minuten erreicht.'},
    'error.stalled': {'en': 'Microphone disconnected?', 'de': 'Mikrofon getrennt?'},
    'error.mic_permission': {
        'en': 'macOS blocks the microphone. Allow your terminal under Privacy & Security.',
        'de': 'macOS sperrt das Mikrofon. Terminal unter Datenschutz & Sicherheit erlauben.'},
    'error.recorder_ended': {'en': 'Recording stopped. Check the microphone.',
                             'de': 'Aufnahme gestoppt. Mikrofon prüfen.'},
    'error.sandbox_userns': {
        'en': 'The system blocks the security sandbox. Run ~/.local/share/whisptastic/install.sh.',
        'de': 'Das System blockiert die Sicherheits-Sandbox. ~/.local/share/whisptastic/install.sh ausführen.'},
    'error.safety_stop': {'en': 'Safety stop after {minutes} minutes.',
                          'de': 'Sicherheitsstopp nach {minutes} Minuten.'},
    'error.over_limit': {'en': 'Longer than {minutes} minutes.', 'de': 'Länger als {minutes} Minuten.'},
    'error.incomplete': {'en': 'Part of the recording is missing. Check the microphone.',
                         'de': 'Ein Teil der Aufnahme fehlt. Mikrofon prüfen.'},
    'error.stop_failed': {'en': 'Recording did not stop cleanly.', 'de': 'Aufnahme nicht sauber beendet.'},
    'error.invalid_audio': {'en': 'Recording not usable.', 'de': 'Aufnahme nicht nutzbar.'},
    'error.silent': {'en': 'The recording is silent. Check the microphone.',
                     'de': 'Die Aufnahme ist stumm. Mikrofon prüfen.'},
    'error.timeout': {'en': 'Speech recognition took too long.', 'de': 'Spracherkennung dauerte zu lange.'},
    'error.engine': {'en': 'Speech recognition or its sandbox failed.',
                     'de': 'Spracherkennung oder Sandbox fehlgeschlagen.'},
    'note.fallback': {'en': 'Not connected · using the system default', 'de': 'Nicht verbunden · Systemstandard aktiv'},
    'note.headset_profile': {'en': '{name}: turn on the "Headset" profile in the sound settings',
                             'de': '{name}: Profil „Headset“ in den Sound-Einstellungen wählen'},
    'note.headset_blocked': {'en': '{name}: microphone turned off in the system',
                             'de': '{name}: Mikrofon im System ausgeschaltet'},
    'bus.bluetooth_device': {'en': 'Bluetooth device', 'de': 'Bluetooth-Gerät'},
    'bus.internal': {'en': 'Built-in', 'de': 'Intern'},
    'bus.external': {'en': 'External', 'de': 'Extern'},
    'prefix.dictation': {'en': 'Dictation: ', 'de': 'Diktat: '},
    'settings.title': {'en': 'Settings', 'de': 'Einstellungen'},
    'settings.window': {'en': 'Whisptastic · Settings', 'de': 'Whisptastic · Einstellungen'},
    'group.input': {'en': 'Input', 'de': 'Eingabe'},
    'group.recognition': {'en': 'Recognition', 'de': 'Erkennung'},
    'group.controls': {'en': 'Controls', 'de': 'Bedienung'},
    'group.general': {'en': 'General', 'de': 'Allgemein'},
    'row.microphone': {'en': 'Microphone', 'de': 'Mikrofon'},
    'row.level': {'en': 'Level', 'de': 'Pegel'},
    'row.model': {'en': 'Model', 'de': 'Modell'},
    'row.gpu': {'en': 'Use graphics card', 'de': 'Grafikkarte verwenden'},
    'row.space': {'en': 'Space key', 'de': 'Leertaste'},
    'row.right_ctrl': {'en': 'Right Ctrl dictation', 'de': 'Diktieren mit rechter Strg'},
    'info.right_ctrl.tip': {'en': 'How does Right Ctrl work?', 'de': 'Wie funktioniert die rechte Strg?'},
    'info.right_ctrl.note': {'en': 'Tap to talk hands-free, press again to finish. Or hold, talk, release.',
                             'de': 'Tippen und freihändig sprechen, nochmal drücken beendet. Oder halten, sprechen, '
                                   'loslassen.'},
    'info.right_ctrl.terminal': {'en': 'Terminal', 'de': 'Terminal'},
    'info.right_ctrl.terminal.text': {'en': 'Some need an extra service. To check: whisptastic --key-test',
                                      'de': 'Manche brauchen einen Zusatzdienst. Prüfen: whisptastic --key-test'},
    'info.right_ctrl.guard': {'en': 'Safety', 'de': 'Schutz'},
    'info.right_ctrl.guard.text': {'en': 'Other shortcuts never record. Nothing is sent by itself.',
                                   'de': 'Andere Kürzel nehmen nie auf. Nichts wird von selbst gesendet.'},
    'row.view': {'en': 'View on open', 'de': 'Ansicht beim Öffnen'},
    'row.position': {'en': 'Position', 'de': 'Position'},
    'pos.top': {'en': 'Top centre', 'de': 'Oben Mitte'},
    'pos.center': {'en': 'Screen centre', 'de': 'Bildschirmmitte'},
    'pos.bottom': {'en': 'Bottom centre', 'de': 'Unten Mitte'},
    'pos.last': {'en': 'Last position', 'de': 'Letzte Position'},
    'row.error_sound': {'en': 'Error sound', 'de': 'Fehlerton'},
    'sound.off': {'en': 'Off', 'de': 'Aus'},
    'sound.bell': {'en': 'Bell', 'de': 'Glocke'},
    'sound.error': {'en': 'Error', 'de': 'Fehler'},
    'sound.serious': {'en': 'Error, distinct', 'de': 'Fehler deutlich'},
    'tip.sound_preview': {'en': 'Listen', 'de': 'Anhören'},
    'row.language': {'en': 'Language', 'de': 'Sprache'},
    'row.key': {'en': 'Dictation key', 'de': 'Diktiertaste'},
    'sub.key_recording': {'en': 'Press the key · Backspace for none', 'de': 'Taste drücken · Rücktaste für keine'},
    'key.press': {'en': 'Press a key …', 'de': 'Taste drücken …'},
    'key.none': {'en': 'None', 'de': 'Keine'},
    'key.mod.ctrl': {'en': 'Ctrl', 'de': 'Strg'},
    'key.mod.shift': {'en': 'Shift', 'de': 'Shift'},
    'key.mod.alt': {'en': 'Alt', 'de': 'Alt'},
    'key.mod.super': {'en': 'Meta', 'de': 'Meta'},
    'key.space': {'en': 'Space', 'de': 'Leertaste'},
    'key.invalid': {'en': 'Use a letter, a digit or Space', 'de': 'Buchstabe, Ziffer oder Leertaste nehmen'},
    'key.needs_modifier': {'en': '{name} needs Ctrl, Alt or Meta', 'de': '{name} braucht Strg, Alt oder Meta'},
    'key.is_fixed': {'en': '{name} always works', 'de': '{name} geht immer'},
    'key.reserved': {'en': 'The terminal needs {name}', 'de': 'Das Terminal braucht {name}'},
    'key.warn_kitty': {'en': 'not in every terminal', 'de': 'nicht in jedem Terminal'},
    'key.warn_common': {'en': 'often used by shells and agents', 'de': 'von Shells und Agenten oft genutzt'},
    'key.warn_desktop': {'en': 'Taken by the desktop: {owner}', 'de': 'Vom Desktop belegt: {owner}'},
    'info.key.tip': {'en': 'How does the dictation key work?', 'de': 'Wie funktioniert die Diktiertaste?'},
    'info.key.note': {'en': 'Opens Whisptastic in the terminal of your agent. Ctrl+Alt+V always works too.',
                      'de': 'Öffnet Whisptastic im Terminal deines Agenten. Strg+Alt+V geht immer.'},
    'info.key.agents': {'en': 'Takes effect', 'de': 'Wirkt'},
    'info.key.agents.text': {'en': 'At once. Pi after /reload, OMP after a restart.',
                             'de': 'Sofort. Pi nach /reload, OMP nach einem Neustart.'},
    # the help card with every key of the window
    'info.keys.tip': {'en': 'Keys in the window', 'de': 'Tasten im Fenster'},
    'info.keys.view': {'en': 'Standard or Mini', 'de': 'Standard oder Mini'},
    'info.keys.mode': {'en': 'Change what Space does', 'de': 'Leertaste umstellen'},
    'info.keys.rctrl': {'en': 'Tap or hold to talk', 'de': 'Tippen oder halten'},
    # key test (whisptastic --key-test) and the relay's notice
    'keytest.found': {'en': 'Found: {what}', 'de': 'Erkannt: {what}'},
    'keytest.press': {'en': 'Press {key} (q ends the test)', 'de': '{key} drücken (q beendet den Test)'},
    'keytest.got': {'en': 'Arrived: {what}', 'de': 'Angekommen: {what}'},
    'keytest.a_space': {'en': 'a space', 'de': 'ein Leerzeichen'},
    'keytest.no_tty': {'en': 'Run whisptastic --key-test in the terminal you dictate in.',
                       'de': 'whisptastic --key-test in dem Terminal starten, in dem du diktierst.'},
    'keytest.dumb': {'en': '{key} not checked. Run whisptastic --key-test in a normal terminal.',
                     'de': '{key} nicht geprüft. whisptastic --key-test in einem normalen Terminal starten.'},
    'keytest.ok': {'en': '{key} works here.', 'de': '{key} geht hier.'},
    'keytest.no_relay': {'en': 'Start your agent through Whisptastic, for example: whisptastic-agent claude',
                         'de': 'Starte deinen Agenten über Whisptastic, zum Beispiel: whisptastic-agent claude'},
    'keytest.plain': {'en': '{key} does not work here: it arrives as normal typing.',
                      'de': '{key} geht hier nicht: Sie kommt als normales Tippen an.'},
    'keytest.no_protocol': {'en': '{key} does not work here: this terminal does not report it.',
                            'de': '{key} geht hier nicht: Dieses Terminal meldet sie nicht.'},
    'keytest.nothing': {'en': '{key} did not arrive. The desktop or the terminal takes it.',
                        'de': '{key} kam nicht an. Der Desktop oder das Terminal nimmt sie.'},
    'keytest.nothing_desktops': {'en': 'Many desktops switch the keyboard layout with it.',
                                 'de': 'Viele Desktops wechseln damit das Tastaturlayout.'},
    'keytest.input_method': {'en': 'An input method such as Fcitx 5 may take it.',
                             'de': 'Eine Eingabemethode wie Fcitx 5 kann sie abfangen.'},
    'keytest.aborted': {'en': 'Test ended.', 'de': 'Test beendet.'},
    'keytest.desktop': {'en': 'The desktop uses {key} for "{owner}". Turn that off or pick another key.',
                        'de': 'Der Desktop nutzt {key} für „{owner}“. Dort abschalten oder andere Taste wählen.'},
    'keytest.fallback': {'en': 'Use {fixed}, or pick another key in Settings.',
                         'de': '{fixed} nutzen oder in den Einstellungen eine andere Taste wählen.'},
    'keytest.mux.herdr': {'en': 'Changed your terminal? Reopen Herdr in a new window.',
                          'de': 'Terminal geändert? Herdr in einem neuen Fenster öffnen.'},
    'keytest.mux.tmux': {'en': 'tmux cannot pass on {key}.', 'de': 'tmux kann {key} nicht weitergeben.'},
    'keytest.mux.tmux_other': {'en': 'tmux needs extended-keys on (3.2 or newer).',
                               'de': 'tmux braucht extended-keys (ab 3.2).'},
    'keytest.mux.zellij': {'en': 'Test once without zellij. It needs version 0.41 or newer.',
                           'de': 'Einmal ohne zellij testen. Es braucht Version 0.41 oder neuer.'},
    'keytest.mux.screen': {'en': 'GNU screen cannot pass on {key}.', 'de': 'GNU screen kann {key} nicht weitergeben.'},
    'keytest.term.konsole': {'en': 'Konsole needs version 26.08 or newer.',
                             'de': 'Konsole braucht Version 26.08 oder neuer.'},
    'keytest.term.kitty': {'en': 'Look for the key in kitty.conf.', 'de': 'Die Taste in kitty.conf suchen.'},
    'keytest.term.wezterm': {'en': 'Add to ~/.config/wezterm/wezterm.lua: config.enable_kitty_keyboard = true',
                             'de': 'In ~/.config/wezterm/wezterm.lua ergänzen: config.enable_kitty_keyboard = true'},
    'keytest.term.ghostty': {'en': 'Look for the key in the Ghostty config.',
                             'de': 'Die Taste in der Ghostty-Konfiguration suchen.'},
    'keytest.term.alacritty': {'en': 'Alacritty needs version 0.13 or newer.',
                               'de': 'Alacritty braucht Version 0.13 oder neuer.'},
    'keytest.term.foot': {'en': 'Look for the key in foot.ini.', 'de': 'Die Taste in foot.ini suchen.'},
    'keytest.term.vscode': {'en': 'Turn on terminal.integrated.enableKittyKeyboardProtocol (VS Code 1.109 or newer).',
                            'de': 'terminal.integrated.enableKittyKeyboardProtocol einschalten (ab VS Code 1.109).'},
    'keytest.term.vte': {'en': 'This terminal cannot report {key}.', 'de': 'Dieses Terminal kann {key} nicht melden.'},
    'keytest.term.rio': {'en': 'Rio needs version 0.2.3 or newer.', 'de': 'Rio braucht Version 0.2.3 oder neuer.'},
    'keytest.term.warp': {'en': '{key} is untested in Warp.', 'de': '{key} ist in Warp ungeprüft.'},
    'keytest.term.tabby': {'en': 'Tabby cannot report {key}.', 'de': 'Tabby kann {key} nicht melden.'},
    'keytest.term.terminology': {'en': 'Terminology needs a version after 1.14.',
                                 'de': 'Terminology braucht eine Version nach 1.14.'},
    'keytest.term.xterm': {'en': 'xterm cannot report {key}.', 'de': 'xterm kann {key} nicht melden.'},
    'keytest.term.hidden': {'en': 'Test once in the same terminal without {mux}.',
                            'de': 'Einmal im selben Terminal ohne {mux} testen.'},
    'keytest.term.unknown': {'en': 'Terminal not recognised.', 'de': 'Terminal nicht erkannt.'},
    'keytest.rctrl.press': {'en': 'Tap Right Ctrl once (q ends the test)',
                            'de': 'Rechte Strg einmal antippen (q beendet den Test)'},
    'keytest.rctrl.ok': {'en': 'Right Ctrl works here.', 'de': 'Rechte Strg geht hier.'},
    'keytest.rctrl.no_release': {'en': 'Right Ctrl does not work here. Use {fixed}.',
                                 'de': 'Rechte Strg geht hier nicht. {fixed} nutzen.'},
    'keytest.rctrl.nothing': {'en': 'Right Ctrl did not arrive. Use {fixed}.',
                              'de': 'Rechte Strg kam nicht an. {fixed} nutzen.'},
    'keytest.rctrl.no_protocol': {'en': 'Right Ctrl does not work here. Use {fixed}.',
                                  'de': 'Rechte Strg geht hier nicht. {fixed} nutzen.'},
    'keytest.rctrl.no_service': {'en': 'Right Ctrl needs the extra service here. It reads the keyboard and passes on '
                                       'only this key. Install: {install}\nOr use {fixed}.',
                                 'de': 'Rechte Strg braucht hier den Zusatzdienst. Er liest die Tastatur mit und '
                                       'gibt nur diese Taste weiter. Einrichten: {install}\nOder {fixed} nutzen.'},
    'keytest.rctrl.service_ok': {'en': 'Right Ctrl works here, through the extra service.',
                                 'de': 'Rechte Strg geht hier, über den Zusatzdienst.'},
    'keytest.rctrl.service_nothing': {'en': 'The Right Ctrl service did not report the key. Check: {status}\nUntil '
                                            'then use {fixed}.',
                                      'de': 'Der Dienst für die rechte Strg meldete die Taste nicht. Prüfen: '
                                            '{status}\nBis dahin {fixed} nutzen.'},
    'keytest.rctrl.no_focus': {'en': 'Right Ctrl stays off here: this terminal cannot tell whether it is in front. '
                                     'Use {fixed}.',
                               'de': 'Rechte Strg bleibt hier aus: Dieses Terminal meldet nicht, ob es vorne ist. '
                                     '{fixed} nutzen.'},
    'keytest.rctrl.no_focus.tmux': {'en': 'For tmux, add to ~/.tmux.conf: set -g focus-events on',
                                    'de': 'Für tmux in ~/.tmux.conf ergänzen: set -g focus-events on'},
    'keytest.rctrl.off': {'en': 'Right Ctrl is switched off in Settings.',
                          'de': 'Rechte Strg ist in den Einstellungen aus.'},
    'keytest.rctrl.mux': {'en': 'Test once without {mux}.', 'de': 'Einmal ohne {mux} testen.'},
    'keytest.rctrl.mux.herdr': {'en': 'Start Herdr with whisptastic-agent herdr. If Right Ctrl still does not '
                                      'arrive: {install}\nUntil then use {fixed}.',
                                'de': 'Herdr mit whisptastic-agent herdr starten. Kommt die rechte Strg dann nicht '
                                      'an: {install}\nBis dahin {fixed} nutzen.'},
    'keytest.name.konsole': {'en': 'Konsole', 'de': 'Konsole'},
    'keytest.name.kitty': {'en': 'kitty', 'de': 'kitty'},
    'keytest.name.wezterm': {'en': 'WezTerm', 'de': 'WezTerm'},
    'keytest.name.ghostty': {'en': 'Ghostty', 'de': 'Ghostty'},
    'keytest.name.alacritty': {'en': 'Alacritty', 'de': 'Alacritty'},
    'keytest.name.foot': {'en': 'foot', 'de': 'foot'},
    'keytest.name.vscode': {'en': 'VS Code terminal', 'de': 'VS-Code-Terminal'},
    'keytest.name.vte': {'en': 'VTE terminal', 'de': 'VTE-Terminal'},
    'keytest.name.rio': {'en': 'Rio', 'de': 'Rio'},
    'keytest.name.contour': {'en': 'Contour', 'de': 'Contour'},
    'keytest.name.warp': {'en': 'Warp', 'de': 'Warp'},
    'keytest.name.tabby': {'en': 'Tabby', 'de': 'Tabby'},
    'keytest.name.terminology': {'en': 'Terminology', 'de': 'Terminology'},
    'keytest.name.xterm': {'en': 'xterm', 'de': 'xterm'},
    'keytest.name.unknown': {'en': 'unknown terminal', 'de': 'unbekanntes Terminal'},
    'keytest.name.herdr': {'en': 'Herdr', 'de': 'Herdr'},
    'keytest.name.tmux': {'en': 'tmux', 'de': 'tmux'},
    'keytest.name.zellij': {'en': 'zellij', 'de': 'zellij'},
    'keytest.name.screen': {'en': 'screen', 'de': 'screen'},
    'relay.no_protocol': {'en': '{key} does not work in this terminal\nUse {fixed}. Help: whisptastic --key-test',
                          'de': '{key} geht in diesem Terminal nicht\n{fixed} nutzen. Hilfe: whisptastic --key-test'},
    'info.dict.tip': {'en': 'How does the dictionary work?', 'de': 'Wie funktioniert das Wörterbuch?'},
    'info.dict.note': {'en': 'Heard words are replaced by your spelling, whole words only.',
                       'de': 'Gehörtes wird durch deine Schreibweise ersetzt, nur ganze Wörter.'},
    'info.dict.word.text': {'en': 'A word alone is a spelling hint for Whisper models.',
                            'de': 'Ein Wort allein ist ein Schreibhinweis für Whisper-Modelle.'},
    'row.dictionary': {'en': 'Dictionary', 'de': 'Wörterbuch'},
    'row.symbols': {'en': 'Spoken symbols', 'de': 'Gesprochene Zeichen'},
    'sub.symbols': {'en': '"slash" becomes /', 'de': '„Schrägstrich“ wird /'},
    'info.symbols.tip': {'en': 'Which words become symbols?', 'de': 'Welche Wörter werden zu Zeichen?'},
    'info.symbols.foot': {'en': '"src slash main" becomes src/main', 'de': '„src Schrägstrich main“ wird src/main'},
    'sub.dictionary.0': {'en': 'No entries', 'de': 'Keine Einträge'},
    'sub.dictionary.1': {'en': '1 entry', 'de': '1 Eintrag'},
    'sub.dictionary.n': {'en': '{count} entries', 'de': '{count} Einträge'},
    'dict.edit': {'en': 'Edit …', 'de': 'Bearbeiten …'},
    'dict.title': {'en': 'Dictionary', 'de': 'Wörterbuch'},
    'dict.heard': {'en': 'Heard (optional)', 'de': 'Gehört (optional)'},
    'dict.word': {'en': 'Written as', 'de': 'Geschrieben als'},
    'dict.add': {'en': 'Add', 'de': 'Hinzufügen'},
    'dict.entries': {'en': 'Entries', 'de': 'Einträge'},
    'dict.empty': {'en': 'No entries yet.', 'de': 'Noch keine Einträge.'},
    'dict.hint_only': {'en': 'Whisper only', 'de': 'nur Whisper'},
    'dict.remove': {'en': 'Remove', 'de': 'Entfernen'},
    'dict.open_file': {'en': 'Open file', 'de': 'Datei öffnen'},
    'dict.invalid_lines': {'en': 'Ignored lines: {lines}', 'de': 'Ignorierte Zeilen: {lines}'},
    'dict.invalid_entry': {'en': 'Not added: use letters or digits, up to 100 characters, no "->"',
                           'de': 'Nicht hinzugefügt: Buchstaben oder Ziffern, bis 100 Zeichen, kein „->“'},
    'dict.full': {'en': 'Full: 500 entries', 'de': 'Voll: 500 Einträge'},
    'dict.changed': {'en': 'Reloaded: the file had changed', 'de': 'Neu geladen: Die Datei war geändert'},
    'dict.unwritable': {'en': 'File cannot be written', 'de': 'Datei nicht schreibbar'},
    'dict.unreadable': {'en': 'Not used: not a normal file', 'de': 'Nicht genutzt: keine normale Datei'},
    'dict.too_big': {'en': 'Not used: larger than 64 KiB', 'de': 'Nicht genutzt: größer als 64 KiB'},
    'dict.not_utf8': {'en': 'Not used: not UTF-8', 'de': 'Nicht genutzt: kein UTF-8'},
    'dict.no_editor': {'en': 'No text editor found. File: {path}', 'de': 'Kein Texteditor gefunden. Datei: {path}'},
    'sub.bluetooth': {'en': ' · Bluetooth …', 'de': ' · Bluetooth …'},
    'sub.gpu_unsupported': {'en': '{gpu} · AMD only', 'de': '{gpu} · nur AMD'},
    'sub.gpu_no_build': {'en': '{gpu} · run ~/.local/share/whisptastic/install.sh',
                         'de': '{gpu} · ~/.local/share/whisptastic/install.sh ausführen'},
    'sub.gpu_none': {'en': 'No graphics card found', 'de': 'Keine Grafikkarte gefunden'},
    'row.cpu': {'en': 'Processor', 'de': 'Prozessor'},
    'row.hardware': {'en': 'Hardware', 'de': 'Hardware'},
    'sub.hardware_gpu': {'en': 'Graphics card · {gpu}', 'de': 'Grafikkarte · {gpu}'},
    'sub.hardware_cpu': {'en': 'Processor · {threads} threads', 'de': 'Prozessor · {threads} Threads'},
    'sub.cores': {'en': 'Threads for recognition · {threads} available',
                  'de': 'Threads für die Erkennung · {threads} verfügbar'},
    'hw.cpu_unknown': {'en': 'Unknown processor', 'de': 'Unbekannter Prozessor'},
    'mic.auto': {'en': 'Automatic · {title}', 'de': 'Automatisch · {title}'},
    'mic.auto_plain': {'en': 'Automatic', 'de': 'Automatisch'},
    'mic.saved': {'en': 'Saved device', 'de': 'Gespeichertes Gerät'},
    'mic.disconnected': {'en': '{title} · not connected', 'de': '{title} · nicht verbunden'},
    'test.start': {'en': 'Test', 'de': 'Test'},
    'test.stop': {'en': 'Stop', 'de': 'Stopp'},
    'test.speak': {'en': 'Say a few words …', 'de': 'Sprich ein paar Worte …'},
    'test.muted': {'en': 'No signal · muted?', 'de': 'Kein Signal · stumm?'},
    'test.quiet': {'en': 'Too quiet', 'de': 'Zu leise'},
    'test.clipping': {'en': 'Too loud', 'de': 'Zu laut'},
    'test.good': {'en': 'Good', 'de': 'Gut'},
    'test.failed': {'en': 'Test did not start', 'de': 'Test nicht gestartet'},
    'model.none': {'en': 'No model installed', 'de': 'Kein Modell installiert'},
    'model.none_info': {'en': 'Install one: ~/.local/share/whisptastic/install.sh --model parakeet-compact',
                        'de': 'Installieren: ~/.local/share/whisptastic/install.sh --model parakeet-compact'},
    'model.info_tip': {'en': 'What can this model do?', 'de': 'Was kann dieses Modell?'},
    'model.recommended': {'en': 'recommended', 'de': 'empfohlen'},
    'model.variant.compact': {'en': 'Compact', 'de': 'Kompakt'},
    'model.variant.precise': {'en': 'Precise', 'de': 'Präzise'},
    'model.variant.turbo': {'en': 'Turbo', 'de': 'Turbo'},
    'model.variant.medium': {'en': 'Medium', 'de': 'Mittel'},
    'model.variant.small': {'en': 'Small', 'de': 'Klein'},
    'model.variant.base': {'en': 'Base', 'de': 'Basis'},
    'model.fact.languages': {'en': 'Languages', 'de': 'Sprachen'},
    'model.fact.size': {'en': 'Size', 'de': 'Größe'},
    'model.fact.errors': {'en': 'Word errors', 'de': 'Wortfehler'},
    'model.fact.speed': {'en': 'Speed', 'de': 'Tempo'},
    'model.errors.measured': {'en': '{value} %', 'de': '{value} %'},
    'model.errors.unmeasured': {'en': 'not measured', 'de': 'nicht gemessen'},
    'model.lang.parakeet': {'en': '25 European', 'de': '25 europäische'},
    'model.lang.whisper': {'en': '99', 'de': '99'},
    'model.speed.compact': {'en': '1 s per 20 s of speech (graphics card)', 'de': '1 s je 20 s Sprache (Grafikkarte)'},
    'model.speed.precise': {'en': 'twice as long as Compact', 'de': 'doppelt so lange wie Kompakt'},
    'model.speed.turbo': {'en': 'ten times as long as Compact', 'de': 'zehnmal so lange wie Kompakt'},
    'model.speed.medium': {'en': 'slow without a graphics card', 'de': 'langsam ohne Grafikkarte'},
    'model.speed.small': {'en': 'fast', 'de': 'schnell'},
    'model.speed.base': {'en': 'very fast', 'de': 'sehr schnell'},
    'model.note.compact': {'en': 'Best result in our test.', 'de': 'Bestes Ergebnis im Test.'},
    'model.note.precise': {'en': 'Try it if Compact misspells certain words.',
                           'de': 'Wenn Kompakt bestimmte Wörter falsch schreibt.'},
    'model.note.turbo': {'en': 'For languages Parakeet does not know.', 'de': 'Für Sprachen, die Parakeet nicht kennt.'},
    'model.note.medium': {'en': 'Between Small and Turbo.', 'de': 'Zwischen Klein und Turbo.'},
    'model.note.small': {'en': 'For weak computers.', 'de': 'Für schwache Rechner.'},
    'model.note.base': {'en': 'Fastest, more errors.', 'de': 'Am schnellsten, mehr Fehler.'},
    # Terminal relay and editor adapters (Claude Code, Codex)
    'relay.not_taken': {'en': 'Text not taken\nClose the dialog in the agent, then press {keys}.',
                        'de': 'Text nicht übernommen\nDialog im Agenten schließen, dann {keys} drücken.'},
    'relay.editor_open': {'en': 'Text waits for your editor\nIt comes when the editor closes.',
                          'de': 'Text wartet auf deinen Editor\nEr kommt, wenn der Editor schließt.'},
    'relay.agent_busy': {'en': 'Text waits for the agent\nIt comes when the agent is ready.',
                         'de': 'Text wartet auf den Agenten\nEr kommt, sobald der Agent bereit ist.'},
    'relay.failed': {'en': 'Dictation failed\nNothing inserted. Dictate again.',
                     'de': 'Diktat fehlgeschlagen\nNichts eingefügt. Neu diktieren.'},
    # Dictation window after the text went to the relay (voice.py --relay)
    'window.delivering': {'en': 'Inserting …', 'de': 'Wird eingefügt …'},
    'detail.agent_gone': {'en': '{agent} ended · Enter copies', 'de': '{agent} ist beendet · Enter kopiert'},
    'detail.agent_gone_text': {'en': '{agent} ended · not inserted',
                               'de': '{agent} ist beendet · nicht eingefügt'},
    'detail.service_stopped': {'en': 'Dictation service disconnected', 'de': 'Diktierdienst getrennt'},
    'window.late': {'en': '{agent} is slow to take the text …', 'de': '{agent} hat noch keinen Text …'},
    'window.waiting': {'en': 'Waiting for {agent}', 'de': 'Wartet auf {agent}'},
    'window.waiting.busy': {'en': 'Text still comes if you press ×', 'de': 'Der Text kommt auch, wenn du × drückst'},
    'window.waiting.editor': {'en': 'Text comes when your editor closes, even if you press ×',
                              'de': 'Der Text kommt, wenn dein Editor schließt, auch wenn du × drückst'},
    'window.not_taken': {'en': 'Text not taken', 'de': 'Text nicht übernommen'},
    'window.not_taken.detail': {'en': 'Close the dialog in {agent}, then press {keys}. '
                                      'Text kept for {minutes}\u00a0minutes',
                                'de': 'Dialog in {agent} schließen, dann {keys} drücken. '
                                      'Der Text bleibt {minutes}\u00a0Minuten'},
    'window.not_taken.aider': {'en': 'Press {keys} once Aider is ready. Text kept for {minutes}\u00a0minutes',
                               'de': '{keys} drücken, sobald Aider bereit ist. Der Text bleibt {minutes}\u00a0Minuten'},
    'window.failed': {'en': 'Dictation failed', 'de': 'Diktat fehlgeschlagen'},
    'window.failed.detail': {'en': 'Nothing inserted. Dictate again.', 'de': 'Nichts eingefügt. Neu diktieren.'},
    'editor.failed': {'en': 'Dictation failed. Draft unchanged.', 'de': 'Diktat fehlgeschlagen. Entwurf unverändert.'},
    'editor.no_terminal': {'en': 'No terminal for the editor. Draft unchanged.',
                           'de': 'Kein Terminal für den Editor. Entwurf unverändert.'},
    'editor.no_fallback': {'en': 'No editor found. Set $EDITOR.', 'de': 'Kein Editor gefunden. $EDITOR setzen.'},
}

_current = ['en']


def system_language():
    """'de' or 'en' from the desktop locale; harness processes run with LANG=C, so files count too."""
    candidates = [os.environ.get(name, '') for name in ('LANGUAGE', 'LC_ALL', 'LC_MESSAGES', 'LANG')]
    for path, keys in ((Path.home() / '.config/plasma-localerc', ('LANGUAGE=', 'LANG=')),
                       (Path.home() / '.config/locale.conf', ('LANG=',)),  # systemd, per user (GNOME)
                       (Path('/etc/locale.conf'), ('LANG=',)),  # systemd: Fedora, Arch
                       (Path('/etc/default/locale'), ('LANG=',))):  # Debian, Ubuntu
        raw = read_small(path, MAX_SETTINGS)
        lines = (raw or b'').decode('utf-8', errors='replace').splitlines()[:50]
        for key in keys:  # by key, not by line: Plasma writes the LANG of its formats above the LANGUAGE of its texts
            candidates += [line.split('=', 1)[1].strip().strip('"') for line in lines if line.startswith(key)]
    for value in candidates:
        value = value.split(':')[0].lower()
        if value and not value.startswith(('c.', 'posix')) and value not in ('c',):
            return 'de' if value.startswith('de') else 'en'
    return 'en'


MAX_SETTINGS = 64 * 1024


def read_small(path, limit):
    """Bytes of a regular file up to limit, None for anything else: missing, not a regular file (a pipe would block),
    larger than limit."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            raw = os.read(fd, limit + 1)
        finally:
            os.close(fd)
    except OSError:
        return None
    return raw if len(raw) <= limit else None


def parse_settings(path):
    """settings.json as a dict, None for anything else: what read_small refuses, not JSON, nested too deep."""
    raw = read_small(path, MAX_SETTINGS)
    try:
        data = json.loads(raw.decode('utf-8')) if raw is not None else None
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def read_settings(path):
    """parse_settings with {} instead of None: a preference must never stop dictation or the terminal relay."""
    return parse_settings(path) or {}


# A Mac keyboard names these keys differently, and it has no Wayland.
MAC_WORDS = (('Ctrl+Alt+V', 'Control+Option+V'), ('Strg+Alt+V', 'Control+Option+V'),
             ('Ctrl+Space', 'Control+Space'), ('Strg+Leertaste', 'Control+Leertaste'))
MAC_STRINGS = {
    'key.mod.ctrl': {'en': 'Control', 'de': 'Control'},
    'key.mod.alt': {'en': 'Option', 'de': 'Option'},
    'key.mod.super': {'en': 'Command', 'de': 'Command'},
    'app.description': {'en': 'Whisptastic: local dictation', 'de': 'Whisptastic: lokales Diktat'},
    'error.no_display': {'en': 'No desktop session found.', 'de': 'Keine Desktop-Sitzung gefunden.'},
    'error.no_model': {'en': 'No speech model. Run install-macos.sh again.',
                       'de': 'Kein Sprachmodell. install-macos.sh erneut ausführen.'},
}


def mac_strings(strings):
    """The table with the words of a Mac."""
    changed = {key: dict(value) for key, value in strings.items()}
    for value in changed.values():
        for language, text in value.items():
            for old, new in MAC_WORDS:
                text = text.replace(old, new)
            value[language] = text
    changed.update(MAC_STRINGS)
    return changed


if sys.platform == 'darwin':
    STRINGS = mac_strings(STRINGS)


def configured():
    choice = read_settings(SETTINGS).get('ui_language', 'auto')
    return choice if choice in CHOICES else 'auto'


def resolve(choice):
    return choice if choice in LANGUAGES else system_language()


def set_language(code):
    _current[0] = code


def language():
    return _current[0]


def t(key, /, **values):
    text = STRINGS[key][_current[0]]
    return text.format(**values) if values else text


def write_private(path, data, sync=False, before_replace=None):
    """Write data atomically to a private (0600) file: never through a planted file or link, and never leaving
    a crashed partial behind under a reused PID."""
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.{secrets.token_hex(4)}')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            if sync:
                f.flush()
                os.fsync(f.fileno())
        if before_replace is not None:
            before_replace()
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


set_language(resolve(configured()))
