# Whisptastic

**Lokales Diktat fürs Terminal.**

[English](README.md) · **Deutsch**

Whisptastic fügt dein Diktat als bearbeitbaren Entwurf in Claude Code, Codex, OpenCode, Aider, Pi, OMP oder
Antigravity CLI ein – oder zeigt den Text im eigenen Fenster zum Kopieren an. Du prüfst den Text und schickst ihn
selbst ab; Whisptastic drückt nie <kbd>Enter</kbd>.

Unter Linux laufen die Aufnahme mit PipeWire und die lokale Transkription mit NVIDIA Parakeet TDT (Standard, etwa
416 MB) oder Whisper in separaten Bubblewrap-Sandboxen ohne Netzwerkzugriff, auf dem Prozessor oder einer AMD-Vulkan-GPU.
Lange Aufnahmen werden Stück für Stück schon während des Sprechens erkannt.

Auch der Prompt kann lokal bleiben, etwa mit OpenCode oder Aider und einem lokalen Modell ohne externe Dienste.

[Installation](#installation-und-updates) · [CLI-Integration](#cli-integration) · [Lokale Modelle](docs/de/einrichtung.md#lokale-modelle) · [Sicherheitsmodell](docs/de/sicherheit.md) · [macOS](docs/de/einrichtung.md#macos) · [Windows (WSL2)](docs/de/einrichtung.md#windows-wsl2)

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/dictate-recording-de-light.png">
    <img alt="Whisptastic-Fenster während der Aufnahme: Timer, Live-Wellenform, Knöpfe für Pause und Fertig, Mikrofon Virtual microphone A" src="docs/assets/dictate-recording-de-dark.png" width="484">
  </picture>
  <br><sub>Aufnahme einer Teststimme über ein virtuelles PipeWire-Mikrofon in einer Sandbox.</sub>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/dictate-draft-de-light.png">
    <img alt="Whisptastic-Fenster mit dem erkannten Text: Wenn ich eine leere Datei öffne, stürzt der Editor ab. Kannst du das nachstellen? Darunter der Knopf Alles kopieren" src="docs/assets/dictate-draft-de-dark.png" width="484">
  </picture>
  <br><sub>Der erkannte Fehlerbericht im eigenen Fenster von Whisptastic, noch nirgends abgeschickt.</sub>
</p>

## Installation und Updates

Unter Linux brauchst du `x86_64` mit Wayland-Sitzung, PipeWire, GTK 4, Bubblewrap mit unprivilegierten User-Namespaces,
das System-Python ab 3.12, `git` und C++-Build-Werkzeuge. Die Ersteinrichtung baut `whisper.cpp` (v1.9.5) und lädt das
Standardmodell herunter (etwa 416 MB, über Größe und SHA-256 geprüft; abgebrochene Downloads laufen beim nächsten Aufruf
weiter). [Getestete Plattformen](docs/de/einrichtung.md#voraussetzungen-und-getestete-plattformen)

Installiere und aktualisiere als normaler Benutzer, nie mit `sudo`. Fehlen Systempakete, zeigt der Installer den Befehl
für deinen Paketmanager und führt ihn erst nach deinem Ja aus. Die Ausgabe des Installers ist englisch.

```sh
curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash
```

Das lädt das neueste Release, prüft Größe und SHA-256 des Archivs vor dem Entpacken und startet `install.sh`. Derselbe
Befehl aktualisiert, und Optionen von `install.sh` gibst du hinter `bash -s --` an (zum Beispiel
`... | bash -s -- --shell-integration`). Der letzte Installationsschritt öffnet das installierte Fenster. Öffnet es sich
nicht, kommt die vorige Version Byte für Byte zurück. `whisptastic --version` zeigt Version und Commit.

Herkunft prüfen und Skript vorher lesen (die Prüfung braucht die GitHub-CLI `gh`):

```sh
curl -fsSLO https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh &&
gh attestation verify get-whisptastic.sh --repo TwinChoice/whisptastic &&
less get-whisptastic.sh &&
bash get-whisptastic.sh
```

### Aus dem Quellcode

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install.sh
```

Zum Aktualisieren führst du in diesem Ordner `git pull && ./install.sh` aus.

### macOS (experimentell)

Apple Silicon (M1 oder neuer; Intel-Macs werden nicht unterstützt). Bislang nur auf GitHubs gehosteten Macs (macOS 26)
geprüft, noch nie auf einem echten Mac. Installation aus einem Klon mit Homebrew und den Xcode Command Line Tools:

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install-macos.sh
```

Die Erkennung läuft ohne Metal auf dem Prozessor, und Sandbox sowie Zwischenablage sind schwächer geschützt als unter
Linux (`sandbox-exec`, temporäre Dateien auf der Festplatte, einfaches `pbcopy`, <kbd>Control+Option+V</kbd>, keine
einzelne rechte <kbd>Strg</kbd> und keine Shell-Integration). Siehe [docs/de/einrichtung.md#macos](docs/de/einrichtung.md#macos)
und [mac/README.md](mac/README.md) (englisch).

### Windows über WSL2 (experimentell)

Läuft in WSL2 unter Windows 11 mit dem Linux-Installer (`get-whisptastic.sh` oder `./install.sh`). Der Installer erkennt
WSL2, bietet nach deinem Ja die PipeWire-Brücke für das WSLg-Mikrofon an, rechnet auf dem Prozessor und lädt einen
zusätzlichen seccomp-BPF-Filter gegen Hyper-V-`AF_VSOCK`-Zugriffe. Für die rechte <kbd>Strg</kbd> braucht es
**Windows Terminal 1.25 oder neuer**. Bislang nur in einer virtualisierten Windows-11-WSL2-Umgebung geprüft, noch nicht
auf einem echten Windows-PC. Siehe [docs/de/einrichtung.md#windows-wsl2](docs/de/einrichtung.md#windows-wsl2).

[Pakete je Distribution](docs/de/einrichtung.md#pakete) · [Optionen des Installers](docs/de/einrichtung.md#installsh) · [Deinstallieren](docs/de/einrichtung.md#deinstallieren)

## Ohne Coding-Tool

Starte `whisptastic` oder öffne **Whisptastic** aus dem Anwendungsmenü. Halte beim Sprechen die rechte <kbd>Strg</kbd>
gedrückt und lass los, oder tippe sie einmal für Freihand-Aufnahme und noch einmal zum Beenden an. Kopiere den Text dann
aus der Vorschau (**Alles kopieren** oder <kbd>Strg+C</kbd>). <kbd>Space</kbd> und <kbd>Enter</kbd> gehen auch
([alle Tasten](docs/de/bedienung.md#tasten)). Nicht kopierter Text wird nach 5 Minuten verdeckt; eine Kopie bleibt in
der Zwischenablage, bis du etwas anderes kopierst.

## CLI-Integration

Starte dein Tool über seinen Starter: `whisptastic-agent claude`, `codex-voice`, `opencode-voice`, `aider-voice`,
`pi-voice` oder `agy-voice`. Mit der optionalen [Shell-Integration](docs/de/einrichtung.md#shell-integration)
(`~/.local/share/whisptastic/install.sh --shell-integration`) starten auch einfaches `claude`, `codex`, `opencode`,
`aider`, `agy` und `herdr` in interaktiven bash-, zsh- und fish-Shells mit Diktat. Pi und OMP gehen auch ohne Starter,
mit `/voice` und `/voice-local`.

Im Eingabefeld öffnen die rechte <kbd>Strg</kbd> allein (Tippen für Freihand, Halten bis zum Loslassen),
<kbd>Strg+Leertaste</kbd> oder <kbd>Strg+Alt+V</kbd> (unter macOS <kbd>Control+Option+V</kbd>) das Diktatfenster. Der
Text kommt als bearbeitbarer Entwurf über den externen Editor oder die Erweiterung des Tools an. Whisptastic drückt nie
<kbd>Enter</kbd>. Vor einer Aufnahme fügt <kbd>R</kbd> das letzte Diktat erneut ein, falls ein Entwurf verloren ging.

Prüfe deine Tasten mit `whisptastic --key-test`. Unter Linux können Terminals ohne Kitty-Tastaturprotokoll (etwa GNOME
Terminal, Ptyxis, Alacritty, xterm und tmux) sowie Aider den optionalen
[Dienst für die rechte Strg](docs/de/einrichtung.md#dienst-für-die-rechte-strg) nutzen.

[OpenCode](docs/de/einrichtung.md#opencode) · [Aider](docs/de/einrichtung.md#aider) · [Pi und OMP](docs/de/einrichtung.md#pi-und-omp) · [Claude Code](docs/de/einrichtung.md#claude-code) · [Codex](docs/de/einrichtung.md#codex) · [Antigravity CLI](docs/de/einrichtung.md#antigravity-cli) · [Shell-Integration](docs/de/einrichtung.md#shell-integration) · [Getestete Versionen](docs/de/entwicklung.md)

## Netzwerkzugriff und Textübergabe

**Audio:** Unter Linux startet Whisptastic `pw-record` und die lokale Spracherkennung mit `bwrap --unshare-all`. Beide
Prozesse laufen in eigenen Netzwerk-Namespaces (unter WSL2 zusätzlich mit einem seccomp-BPF-Filter, der `AF_VSOCK`,
`io_uring_setup`, x32 und nicht-native ABIs sperrt). Die Aufnahme liegt in namenlosen `0600`-Dateien im Arbeitsspeicher
(`$XDG_RUNTIME_DIR`), den das System trotzdem in den Swap auslagern kann. Netzwerk braucht die Einrichtung, nicht das
Diktat. Unter macOS ist `sandbox-exec` schwächer, und Audio sowie Entwürfe landen in deinem privaten temporären Ordner
auf der Festplatte ([mac/README.md](mac/README.md)).

**Text:** Die Isolation gilt nicht für das Zielprogramm. Es kann den Prompt bereits beim Einfügen speichern oder
übertragen, also noch vor deinem <kbd>Enter</kbd>. Codex schreibt seine Entwurfsdatei auf die Festplatte, nach
`<Projekt>/.codex/editor/` (0.177.x) oder `~/.codex/editor/` (0.165.x), Aider führt Verlaufsdateien, und
Zwischenablage-Manager (wie Plasma vor 6.2) können Kopien behalten; unter macOS setzt einfaches `pbcopy` keine
Geheimnis-Markierung, sodass Zwischenablage-Manager und Universal Clipboard kopierten Text behalten oder weitergeben
können.

[OpenCode oder Aider mit Ollama einrichten](docs/de/einrichtung.md#lokale-modelle). Für einen vollständig lokalen
Betrieb müssen auch alle vom Client genutzten Dienste lokal laufen.

## Mehr

[Bedienung und Ansichten](docs/de/bedienung.md) · [Wörterbuch](docs/de/einrichtung.md#wörterbuch) · [Parakeet und Whisper](docs/de/modelle.md) · [Fehlerhilfe](docs/de/fehlerhilfe.md) · [Sicherheit](SECURITY.md) · [Changelog](CHANGELOG.md) (englisch)

Fehlerberichte, Ideen und Testberichte sind als Issue in eigenen Worten willkommen. Code-Beiträge werden nicht
angenommen, siehe [CONTRIBUTING.md](CONTRIBUTING.md#deutsch).

## Lizenz und Danksagung

Whisptastic ist freie Open-Source-Software unter der [GNU General Public License v3.0 oder neuer](LICENSE)
(`GPL-3.0-or-later`), © 2026 TwinChoice. Du darfst sie frei nutzen, ändern, forken und weitergeben, auch im Job und in
kommerziellen Projekten. Wer geänderte Versionen weitergibt, muss deren Quelltext unter derselben Lizenz
veröffentlichen. Der Name *Whisptastic* und das Logo gehören dem Maintainer. Forks bitte umbenennen, damit Nutzer sie
unterscheiden können.

Whisptastic ist ein unabhängiges Projekt und nicht mit Anthropic, OpenAI, NVIDIA, Google, Apple, Microsoft, KDE oder den
Machern von OpenCode, Aider, Ollama, Pi, OMP oder Herdr verbunden oder von ihnen unterstützt. Ihre Namen dienen nur dazu
zu beschreiben, womit Whisptastic zusammenarbeitet. `whisper.cpp` und die Modellgewichte sind nicht enthalten,
`install.sh` und `install-macos.sh` laden sie aus den Originalquellen. Ihre Lizenzen und die Namensnennung für NVIDIA
Parakeet (`CC-BY-4.0`) stehen in [THIRD_PARTY.md](THIRD_PARTY.md). Die drei Fehlertöne in `sounds/` stammen unverändert
aus KDEs Ocean-Klangthema und stehen weiter unter `CC-BY-SA-4.0` (© 2023 Guilherme Marçal Silva), siehe
[THIRD_PARTY.md](THIRD_PARTY.md).

Entwickelt mit Hilfe von Claude Code (Anthropic).
