# Entwicklung

[README](../../README.de.md) · [Einrichtung](einrichtung.md) · [Bedienung](bedienung.md) · [Modelle](modelle.md) · [Sicherheit](sicherheit.md) · [Fehlerhilfe](fehlerhilfe.md) · **Entwicklung**

## Tests

```sh
/usr/bin/python3 -B -m unittest -v                      # Unit-Tests, ohne Mikro, ohne Modell
VOICE_INTEGRATION=1 /usr/bin/python3 -B -m unittest -v  # plus echte Erkennung mit eSpeak (Whisper, Parakeet CPU und GPU)
scripts/check.sh                                        # lokales Gesamt-Gate: startet tools/run_tests.py in privaten Sandboxes (braucht KWin)
./install.sh --check                                    # Installation prüfen
./install.sh --self-test                                # dieselben Unit-Tests über den Installer
tools/sealed.sh /usr/bin/python3 -B -m unittest -v      # dieselben Unit-Tests aus einer leeren Umgebung, auf einem eigenen Bildschirm
```

`tools/sealed.sh` ist der Weg, auf dem die Tests in der CI und über `install.sh --self-test` starten. Er führt den Befehl
aus einer leeren Umgebung aus. Hinein kommt nur: die Systemprogramme (`PATH=/usr/bin:/bin`), ein
temporäres `HOME`, ein privates `XDG_RUNTIME_DIR` im tmpfs, ein eigener Bildschirm und Session-Bus, die
Standard-Signalbehandlung und eine eigene Terminal-Sitzung. Dein Bildschirm, Multiplexer, Agenten- oder Starter-Markierungen,
ein ignoriertes Strg+C und ein Tastendienst erreichen die Tests nie; Strg+C und das Signal, das einen Lauf beendet, erreichen sie dagegen. Ein Test, der mehr Namen braucht, setzt sie selbst.
Der Bildschirm ist ein `kwin_wayland --virtual`, ersatzweise ein headless weston, wenn KWin fehlt. Mit
`SEALED_SCREEN=off` startet keiner; dann werden die Fenstertests mit diesem Grund übersprungen, statt auf einem anderen Bildschirm zu laufen. In der CI (`run_tests.py --direct`) bricht ein Bildschirm, der nicht startet, den Lauf stattdessen ab.

Die Tests werden nicht mit dem Programm installiert.

`test_install.py` startet immer wieder den echten Installer und braucht mehr als 90 % der Rechenzeit. Bei der Arbeit
am Diktatfenster oder am Einstellungsfenster reicht `/usr/bin/python3 -B -m unittest -v test_voice`. Für Änderungen
am Relay laufen `test_voice`, `test_relay_late_retry` und `test_relay_start`. Nach jeder anderen Änderung am Programm, etwa am Installer,
an `backend.py`, an den Startern oder an der Shell-Integration, und einmal auf dem fertigen Commit läuft die ganze Testsuite.

Manche Tests des Einstellungs- und des Diktatfensters warten auf echte Frames. Sollen sie abseits des eigenen Desktops auf einem
virtuellen KWin laufen (`kwin_wayland --virtual`, mit eigenem Session-Bus und eigenem `XDG_RUNTIME_DIR`), muss die
Sandbox einen Render-Node der Grafikkarte freigeben, bei Mesa-Treibern in Bubblewrap mit
`--dev-bind /dev/dri/renderD128 /dev/dri/renderD128`, und darf `KWIN_COMPOSE=Q` nicht setzen. Fehlt eines davon, kann
KWin 6.8 das Compositing nicht starten, jedes Fenster bekommt nur ein einziges Frame und die Tests schlagen mit
„Runner limitation“ fehl. Der Render-Node zeichnet nur im Hintergrund. Die `card*`-Geräte, die die Monitore steuern,
bleiben verborgen.

GitHub lässt die Unit-Tests nur bei einem Push laufen, der mehr als `docs/`, `CONTRIBUTING.md`, die Issue-Vorlagen und
`.claude/` ändert ([tests.yml](../../.github/workflows/tests.yml)). Bei einem Push auf `main` und bei Release-Tags
laufen sie auf Fedora 44, Debian 13, Ubuntu 24.04 und Arch Linux, bei jedem anderen Branch nur auf Fedora 44. Wer einen
Branch vor dem Merge auf allen vieren prüfen will, startet den Workflow von Hand (`gh workflow run tests.yml --ref
<Branch>`). Jede Distribution verteilt die Tests auf zwei Container-Shards (`--shard 1/2` und `2/2`), mit
`tools/run_tests.py --direct` über alle Prozessorkerne des Runners, jeder Worker gestartet in `tools/sealed.sh` mit einem
eigenen Wayland-Compositor ohne Bildschirm (weston), ohne Mikro, ohne Modelle, ohne Netzwerk aus den Tests, mit bash, zsh und fish für die
Tests der Shell-Integration. Dieses weston hat keine Eingabegeräte, und ohne sie zeichnet GTK kein geöffnetes Menü:
Tests, die das offene Mikrofonmenü brauchen, werden dort übersprungen, der virtuelle KWin oben führt sie aus. Der
erste Shard jeder Distribution prüft außerdem `install.sh`, `right-ctrl-service`, alle
zehn Starter in `bin/`, `shell-init.sh` mit bash und zsh, `shell-init.fish` mit fish, das JavaScript-Harness und den
Modellkatalog; ein Syntaxfehler in einer dieser Dateien lässt den Job fehlschlagen. Auf Fedora läuft `test_voice` ein
zweites Mal mit `--set WSL_DISTRO_NAME=Ubuntu`, damit auch der Code für WSL2 getestet wird; einen Lauf in einem echten
WSL2 ersetzt das nicht.

Abgedeckt: Space-Modi, Start beim Drücken, Verwerfen mit Rückfrage, Startschutz, Fokusverlust, behaltene Aufnahmen nach Ausfällen,
Signalverlust, das 15-Minuten-Limit, die Vorschau ohne Agent (nicht kopierter Text, kopierter Teil, nächstes Diktat),
Rückfall von Grafikkarte auf Prozessor, Dateigrößen-Limits, Pegelanzeige und
Stumm-Erkennung, die Geräteliste (Systemnamen, USB, intern, Bluetooth-Zustände, Ersatzgerät, feindliche Gerätenamen),
Wahl der Grafikkarte, Prüfung der Einstellungen, Platzierung und Ansichten, der Aufbau der Sandboxen, das Terminal-Relay
(Tastenerkennung, Durchreichen, Enter-Schutz, wartender Text), der Diktierdienst und seine Clients, die Entwurfsübergabe an die Terminal-Agenten, die
Shell-Integration (welche Aufrufe hinter dem Relay starten, in bash, zsh und fish, und wie `install.sh` sie einträgt und
entfernt) und der Dienst für die rechte Strg (mit einer Pipe statt einer Tastatur, nie einer echten, und sein Skript in
einem eigenen Ordner).

## Releases und Versionsnummern

Während der Entwicklung endet `VERSION` auf `-dev`. Vor dem Taggen des Releases entfällt dieser Zusatz.
Das Pushen des Tags `v1.18.0` erzeugt das Release
([release.yml](../../.github/workflows/release.yml)): die Unit-Tests auf den vier Distributionen, dann packt
`tools/release/pack.sh` das Archiv (mit `VERSION` 1.18.0 und seinem `COMMIT`), dessen Prüfsummendatei und
`get-whisptastic.sh`; `tools/release/ci-install.sh` installiert dieses gepackte Release auf jeder Distribution und
öffnet das Fenster auf einem Bildschirm ohne Anzeige; erst dann werden die drei Dateien veröffentlicht. Nach einem
Release `VERSION` auf die nächste Nummer mit `-dev` setzen.

## Dateien

| Datei | Zweck |
| --- | --- |
| `voice.py` | Overlay-Fenster (Standard und Mini, Position), Tasten-Zustandsautomat, Pegelanzeige |
| `settings_window.py` | Einstellungsfenster, Mikrotest, Tastenaufnahme, Wörterbuch-Editor |
| `backend.py` | Aufnahme, Sandboxen, Geräteliste, Modellwahl, Grafikkarte |
| `i18n.py` | alle sichtbaren Texte auf Englisch und Deutsch, Sprachwahl |
| `bridge.py` | gemeinsamer Teil der Adapter für den externen Editor: Tabelle der Terminal-Agenten (`AGENTS`), Whisptastic starten, den Text abholen, an den Entwurf anhängen |
| `whisptasticd.py` | der Diktierdienst: ein Diktat des Rechners, sein Rekorder und die Erkennung, die Fenster der Relay-Starter, jeder fertige Text, bis der Editor ihn bestätigt; vom ersten Client gestartet, beendet sich, wenn er unbenutzt ist. Nach einem Update behält er seine alten Programmdateien, bis keine Agenten-Sitzung mehr verbunden ist |
| `ipc.py` | die Clients des Dienstes (Fenster, Relay, Editor-Adapter): JSON-Zeilen über einen Unix-Socket in `$XDG_RUNTIME_DIR`. Unter macOS nimmt das Fenster selbst auf (`voice.RECORDS_IN_WINDOW`) |
| `relay.py` | Terminal-Relay der `*-voice`-Starter: nimmt die Diktiertasten heraus, drückt nach dem Diktat die Editor-Taste des Agenten, wartet, solange er beschäftigt ist; hält ein unsichtbares Fenster für das nächste Diktat bereit; folgt den Kitty-Tastatur-Flags des Agenten, erweitert sie für die rechte Strg allein und übersetzt andere Tasten zurück, oder hört auf den Dienst für die rechte Strg, wo das Terminal die Taste nicht meldet; `--herdr` reicht nur die rechte Strg allein als F25 an Herdr weiter. Was ein Terminal oder Multiplexer anders macht als das Protokoll, steht je in einem eigenen `Adapter` (`Terminal`); die Tastenlogik sieht nur bereinigte Ereignisse für Drücken, Wiederholen, Loslassen und Fokus. `tests/fixtures/terminals` enthält, was jedes Terminal in echten Läufen gesendet hat; `test_voice.TerminalRecordingTests` spielt es ab |
| `keyservice.py`, `whisptastic-keys.service`, `right-ctrl-service` | optionaler Systemdienst, der die rechte Strg für Terminals, die sie nie melden, von den Tastaturen liest: der Dienst und die Seite des Relays an seinem Socket, seine systemd-Unit und das Skript, das ihn installiert, prüft und entfernt |
| `hotkey.py` | Namen der Diktiertasten, ihre Terminal-Kodierungen, abgelehnte Tasten, Desktop-Prüfung |
| `keytest.py` | `whisptastic --key-test`: misst, ob die Zusatztaste und die rechte Strg allein in diesem Terminal bei Programmen ankommen, und der einmalige Hinweis des Relays |
| `dictionary.py` | persönliches Wörterbuch: Dateiformat, Whisper-Hinweis, Ersetzungen |
| `sound.py` | Wiedergabe der Fehlertöne (`pw-play` unter Linux, `afplay` unter macOS) |
| `agent-editor`, `bin/whisptastic-agent` | Adapter und Starter für Claude Code |
| `codex-editor`, `bin/codex-voice` | Adapter und Starter für Codex |
| `draft-editor`, `bin/agent-voice`, `bin/opencode-voice`, `bin/aider-voice`, `bin/agy-voice`, `bin/pi-voice`, `bin/omp-voice`, `bin/grok-voice` | Adapter und Starter für Agenten, die ihren Entwurf in `$TMPDIR` schreiben (OpenCode, Aider, Antigravity CLI, Pi, OMP, Grok Build) |
| `find-program.sh` | gemeinsame Suche nach ausführbaren Programmen für die Starter |
| `shell-init.sh`, `shell-init.fish` | Shell-Integration (`./install.sh --shell-integration`): einfaches `claude`, `codex`, `agy`, `opencode` und `aider` starten in interaktiven bash-, zsh- und fish-Shells über ihren Starter, `herdr` über `whisptastic-agent herdr` |
| `harness.mjs` | Adapter für Pi und OMP (`registerVoice`) |
| `bin/whisptastic` | Starter, lädt `gtk4-layer-shell` vor |
| `start_voice.py`, `start_relay.py` | was die Starter ausführen: Python speichert für das Hauptskript keinen Bytecode, deshalb importieren diese `voice.py` und `relay.py`, die dann den von `install.sh` übersetzten Bytecode laden |
| `macos.py`, `mac_launch.py`, `mac/`, `install-macos.sh` | experimentelles macOS-Backend, Starter, Swift-CoreAudio-Rekorder, `sandbox-exec`-Profile und Installer (Apple Silicon) |
| `models.json` | Modellkatalog |
| `voice.css`, `whisptastic.svg`, `whisptastic-mark.svg`, `icons/` | Aussehen (hell und dunkel), App-Icon, Zeichen, symbolische Icons |
| `install.sh` | Einrichtung und Prüfung für Linux und WSL2: prüft, was zum Start von Python nötig ist, und übergibt dann an `installer/` |
| `installer/` | der übrige Installer in Python: `main.py` (Stufen), `ui.py` (Ausgabe), `manifest.py` (Besitznachweis und Zurücksetzen), `releases.py` (Release-Ordner und `current`), `shell_rc.py`, `engine.py`, `check.py`; `legacy_hashes.json` listet die Dateien der Versionen vor 1.7, `extensions/` die Erweiterungen für Pi und OMP |
| `opencheck.py` | die letzte Stufe des Installers: öffnet das Fenster über den Menüeintrag und über das Relay |
| `scripts/check.sh`, `tools/sandbox.sh`, `tools/run_tests.py`, `tools/sealed.sh` | lokales Test-Gate, Sandboxes mit eigenem virtuellen Bildschirm, Session-Bus und Tonserver sowie der Einstieg aus einer leeren Umgebung, aus dem CI und `install.sh --self-test` starten |
| `tools/mac/` | Prüfungen und Workflow für Tests des macOS-Builds auf einem gehosteten Mac |
| `tools/release/` | das Ein-Befehl-Skript und was ein Release packt und ausprobiert |
| `test_voice.py` | Unit- und Integrationstests |
| `test_relay_late_retry.py` | Prüfungen für Relay-Wiederholungen und wartende Texte |
| `test_relay_start.py` | Retry-Einstellung beim Relay-Start |
| `test_install.py` | Installer-Datensicherheit, Manifest, Engine- und Lebenszyklustests |
| `test_macos.py` | Unit-Tests für macOS-Backend, Starter und Installer |

Im Code heißt die Standard-Ansicht `studio` und Mini `pill`. Das sind auch die Werte in `settings.json`.

## Weiteren Agenten anbinden

Ein dünner Adapter startet `~/.local/bin/whisptastic --host <Name>` mit privaten stdin- und stdout-Pipes.

- stdin bleibt ohne Daten offen. Schließt es sich, bricht Whisptastic ab.
- Bei Erfolg kommt einmal eine Zeile `{"version":1,"text":"…"}` zurück.
- Der Adapter prüft, dass seine Sitzung noch da ist, und fügt den Text **nur als Entwurf** ein.
- Erlaubte Namen stehen in `voice.HOSTS`.

Kann der Agent für seine Eingabe einen externen Editor (`$VISUAL`) öffnen, erledigen `bridge.py` und `relay.py` den
Großteil. Schreibt er den Entwurf unter festem Namensmuster in `$TMPDIR`, reichen eine Zeile in `bridge.AGENTS`
(Name, Editor-Taste, Entwurfsname) und ein Fall in `bin/agent-voice`, siehe OpenCode und Aider. Ein neues Modell in einem schon angebundenen Agenten braucht keinen Adapter.

## Getestete Versionen

Antigravity CLI 1.6.7 wurde angemeldet live getestet: Ein getipptes und ein gehaltenes Diktat mit <kbd>Rechte Strg</kbd> kamen
beide im Eingabefeld an (kitty unter Sway 1.12, in einer virtuellen Maschine).

Agenten: Claude Code 2.1.341 (zuvor 2.1.328), codex-cli 0.177.3 (zuvor 0.165.0), Pi 1.8.0 (zuvor 1.6.0),
OMP 19.1.1 (zuvor 19.0.1), OpenCode 2.4.0 (früherer Test), aider 0.86.2 (früherer Test), Grok Build 2.0.31, Herdr 0.9.5,
whisper.cpp v1.9.5. Desktop: Fedora 44, KDE Plasma 6, PipeWire 1.6. Im Container: Fedora 44, Debian 13, Ubuntu 24.04,
Arch Linux (Installer, Unit-Tests unter Headless-Weston und Vollinstallationsprüfungen). Experimentelle Proben (noch
nicht auf einem echten persönlichen Rechner getestet): GitHubs gehostete Apple-Silicon-Macs (macOS 26) sowie eine
virtualisierte Windows-11-WSL2-WSLg-Umgebung mit Windows Terminal 1.25. Andere Distributionen und Plattformen sind
ungetestet.

## Roadmap

Geplant, noch nicht unterstützt. Jeder Punkt gilt erst nach einem echten Test als unterstützt:

- Weitere Coding-Tools im Terminal: Gemini CLI, die ältere Cursor CLI (`cursor-agent`; ihr Nachfolger Grok Build wird unterstützt)
- Eigene Adapter für Tools mit lokalen Modellen (Ollama, llama.cpp und ähnliche). Heute geht das über OpenCode oder Aider mit lokalem Modell oder über das eigenständige Fenster
- GPU-Beschleunigung über AMD hinaus (Vulkan auf Intel und NVIDIA)
- Weitere Linux-Distributionen auf echten Desktops statt nur im Container geprüft
