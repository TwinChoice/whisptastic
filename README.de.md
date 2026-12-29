# Whisptastic

**Lokales Diktat fürs Terminal.**

[English](README.md) · **Deutsch**

Whisptastic fügt dein Diktat als bearbeitbaren Prompt in OpenCode, Aider, Claude Code oder Codex ein. Du prüfst den Text
und schickst ihn selbst ab.

Unter Linux laufen die Aufnahme mit PipeWire und die Transkription mit Parakeet oder Whisper in separaten
Bubblewrap-Sandboxen ohne Netzwerkzugriff.

Auch der Prompt kann lokal bleiben, etwa mit OpenCode oder Aider und einem lokalen Modell ohne externe Dienste.

[Installation](#installation-und-updates) · [CLI-Integration](#cli-integration) · [Lokale Modelle](docs/de/einrichtung.md#lokale-modelle) · [Sicherheitsmodell](docs/de/sicherheit.md)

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

Du brauchst Linux auf x86_64 mit Wayland-Sitzung, PipeWire, GTK 4, Bubblewrap mit unprivilegierten User-Namespaces,
das System-Python ab 3.12 und `git`. Die Ersteinrichtung baut `whisper.cpp` und lädt das Standardmodell herunter (etwa
416 MB, über Größe und SHA-256 geprüft). [Getestete Plattformen](docs/de/einrichtung.md#voraussetzungen-und-getestete-plattformen)

Installiere und aktualisiere als normaler Benutzer, nie mit `sudo`. Fehlen Systempakete, zeigt der Installer den Befehl
für deinen Paketmanager und führt ihn erst nach deinem Ja aus. Die Ausgabe des Installers ist englisch.

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install.sh
```

Zum Aktualisieren führst du in diesem Ordner `git pull && ./install.sh` aus. Der letzte Installationsschritt öffnet das
installierte Fenster. Öffnet es sich nicht, kommt die vorige Version zurück.

### Release-Installer

Diesen Download gibt es erst mit dem Release 1.18.0, er ist noch nicht veröffentlicht. Bis dahin installierst du wie
oben aus dem Quellcode.

```sh
curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash
```

Der Befehl führt das Skript direkt aus. Es prüft Größe und SHA-256 des Release-Archivs, bevor es entpackt, und derselbe
Befehl aktualisiert. Herkunft prüfen und vorher lesen (die Prüfung braucht die GitHub-CLI `gh`):

```sh
curl -fsSLO https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh &&
gh attestation verify get-whisptastic.sh --repo TwinChoice/whisptastic &&
less get-whisptastic.sh &&
bash get-whisptastic.sh
```

[Pakete je Distribution](docs/de/einrichtung.md#pakete) · [Optionen des Installers](docs/de/einrichtung.md#installsh) · [Deinstallieren](docs/de/einrichtung.md#deinstallieren)

## Ohne Coding-Tool

Starte `whisptastic` oder öffne **Whisptastic** aus dem Anwendungsmenü. Halte beim Sprechen die rechte <kbd>Strg</kbd>
gedrückt, lass los und kopiere den Text aus der Vorschau. <kbd>Space</kbd> und <kbd>Enter</kbd> gehen auch
([alle Tasten](docs/de/bedienung.md#tasten)).

## CLI-Integration

Starte dein Tool über seinen Starter: `opencode-voice`, `aider-voice`, `whisptastic-agent claude`, `codex-voice`,
`pi-voice` oder `agy-voice`. Im Eingabefeld öffnet <kbd>Strg+Leertaste</kbd> das Diktatfenster
(<kbd>Strg+Alt+V</kbd> ist die Reservetaste). Pi und OMP gehen auch ohne Starter, mit `/voice` und `/voice-local`.
Der Text kommt als Entwurf über den Editor- oder Erweiterungsweg des Tools an. Whisptastic drückt nie <kbd>Enter</kbd>.

Ob die rechte <kbd>Strg</kbd> allein funktioniert, hängt vom Terminal ab. Prüfe das mit `whisptastic --key-test`.

[OpenCode](docs/de/einrichtung.md#opencode) · [Aider](docs/de/einrichtung.md#aider) · [Pi und OMP](docs/de/einrichtung.md#pi-und-omp) · [Claude Code](docs/de/einrichtung.md#claude-code) · [Codex](docs/de/einrichtung.md#codex) · [Antigravity CLI](docs/de/einrichtung.md#antigravity-cli) · [Shell-Integration](docs/de/einrichtung.md#shell-integration) · [Getestete Versionen](docs/de/entwicklung.md)

Die Übergabe an Antigravity CLI ist noch nicht im laufenden Client verifiziert.

## Netzwerkzugriff und Textübergabe

**Audio:** Whisptastic startet `pw-record` und die lokale Spracherkennung mit `bwrap --unshare-all`. Beide Prozesse
laufen in eigenen Netzwerk-Namespaces. Die Aufnahme liegt im Arbeitsspeicher (`$XDG_RUNTIME_DIR`), den das System
trotzdem in den Swap auslagern kann. Netzwerk braucht die Einrichtung, nicht das Diktat.

**Text:** Die Isolation gilt nicht für das Zielprogramm. Es kann den Prompt bereits beim Einfügen speichern oder
übertragen, also noch vor deinem <kbd>Enter</kbd>. Codex schreibt seine Entwurfsdatei auf die Festplatte, nach
`<Projekt>/.codex/editor/` (0.177.x) oder `~/.codex/editor/` (0.165.x), Aider führt Verlaufsdateien, und
Zwischenablage-Manager können Kopien behalten.

[OpenCode oder Aider mit Ollama einrichten](docs/de/einrichtung.md#lokale-modelle). Für einen vollständig lokalen
Betrieb müssen auch alle vom Client genutzten Dienste lokal laufen.

## Mehr

[Mini-Ansicht](docs/de/bedienung.md#ansichten) · [Wörterbuch](docs/de/einrichtung.md#wörterbuch) · [Parakeet und Whisper](docs/de/modelle.md) · [Fehlerhilfe](docs/de/fehlerhilfe.md) · [Sicherheit](SECURITY.md) · [Changelog](CHANGELOG.md) (englisch)

Fehlerberichte, Ideen und Testberichte sind als Issue in eigenen Worten willkommen. Code-Beiträge werden nicht
angenommen, siehe [CONTRIBUTING.md](CONTRIBUTING.md#deutsch).

## Lizenz und Danksagung

Whisptastic ist freie Open-Source-Software unter der [GNU General Public License v3.0 oder neuer](LICENSE)
(`GPL-3.0-or-later`), © 2026 TwinChoice. Du darfst sie frei nutzen, ändern, forken und weitergeben, auch im Job und in
kommerziellen Projekten. Wer geänderte Versionen weitergibt, muss deren Quelltext unter derselben Lizenz
veröffentlichen. Der Name *Whisptastic* und das Logo gehören dem Maintainer. Forks bitte umbenennen, damit Nutzer sie
unterscheiden können.

Whisptastic ist ein unabhängiges Projekt und nicht mit Anthropic, OpenAI, NVIDIA, Google, KDE oder den Machern von
OpenCode, Aider, Ollama, Pi, OMP, Cursor oder Herdr verbunden oder von ihnen unterstützt. Ihre Namen dienen nur dazu zu
beschreiben, womit Whisptastic zusammenarbeitet. `whisper.cpp` und die Modellgewichte sind nicht enthalten,
`install.sh` lädt sie aus den Originalquellen. Ihre Lizenzen und die Namensnennung für NVIDIA Parakeet (`CC-BY-4.0`)
stehen in [THIRD_PARTY.md](THIRD_PARTY.md). Die drei Fehlertöne in `sounds/` stammen unverändert aus KDEs
Ocean-Klangthema und stehen weiter unter `CC-BY-SA-4.0` (© 2023 Guilherme Marçal Silva), siehe
[THIRD_PARTY.md](THIRD_PARTY.md).

Entwickelt mit Hilfe von Claude Code (Anthropic).
