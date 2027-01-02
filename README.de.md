<div align="center">
  <img alt="whisptastic: lokales Diktat für Linux" src="docs/assets/banner-de.png" width="100%">
</div>

<div align="center">
  <h3>Sprich mit deinem Coding-Agenten. Deine Stimme bleibt auf deinem Rechner.</h3>
  <p>
    <a href="CHANGELOG.md"><img alt="Version 1.19.0" src="https://img.shields.io/badge/version-1.19.0-0096d6?style=flat"></a>
    <a href="docs/de/einrichtung.md"><img alt="Doku" src="https://img.shields.io/badge/doku-einrichtung%20%26%20bedienung-2ea44f?style=flat&logo=readthedocs&logoColor=white"></a>
    <a href="https://github.com/TwinChoice/whisptastic/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/TwinChoice/whisptastic/actions/workflows/tests.yml/badge.svg?branch=main"></a>
    <img alt="Plattform Linux (Wayland & PipeWire)" src="https://img.shields.io/badge/platform-Linux%20(Wayland)-2563eb?style=flat&logo=linux&logoColor=white">
    <a href="LICENSE"><img alt="Lizenz: GPL-3.0" src="https://img.shields.io/badge/license-GPL--3.0-blue?style=flat"></a>
  </p>

  <p><a href="README.md">English</a> · <b>Deutsch</b></p>
</div>

<div align="center">
  <img alt="Stumme Whisptastic-Demo: Rechte Strg in Claude Code in Konsole antippen, Teststimme über ein virtuelles Mikrofon aufnehmen, erneut antippen, lokal erkennen und den Entwurf vor Enter im Eingabefeld von Claude Code belassen" src="docs/assets/demo-de.gif" width="820">
  <br><sub>Echte Aufnahme von Whisptastic 1.18.0 in Claude Code 2.1.354, in einer Sandbox ohne Anmeldung, mit geskripteten Tastendrücken und einer Computerstimme.</sub>
</div>

## Installieren

```sh
curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash
```

Als normaler Benutzer ausführen, nie mit `sudo`. Mit demselben Befehl aktualisierst du auch.
Du brauchst Linux auf `x86_64` mit Wayland, PipeWire und Python 3.12 oder neuer. Die erste Installation lädt ein Sprachmodell von etwa 416 MB.

[Getestete Systeme](docs/de/einrichtung.md#voraussetzungen-und-getestete-plattformen) · [Windows (WSL2), experimentell](docs/de/einrichtung.md#windows-wsl2) · [macOS, experimentell](docs/de/einrichtung.md#macos) · [Aus dem Quellcode](docs/de/einrichtung.md#aus-dem-quellcode) · [Deinstallieren](docs/de/einrichtung.md#deinstallieren)

<details>
<summary>Skript vor dem Start prüfen und lesen</summary>

Die Herkunftsprüfung braucht die GitHub-CLI `gh`.

```sh
curl -fsSLO https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh &&
gh attestation verify get-whisptastic.sh --repo TwinChoice/whisptastic &&
less get-whisptastic.sh &&
bash get-whisptastic.sh
```

</details>

Danach startest du dein Coding-Tool mit Diktat:

```sh
whisptastic-agent claude
```

Tippe <kbd>Rechte Strg</kbd> an, sprich und tippe sie noch einmal an. Der Text wartet im Eingabefeld, bis du <kbd>Enter</kbd> drückst. Reagiert die Taste in deinem Terminal nicht, nimm <kbd>Strg+Leertaste</kbd>.

## Was du bekommst

Läuft mit Claude Code, Codex, OpenCode, Aider, Grok Build, Pi, OMP und Antigravity CLI oder allein im eigenen Fenster für jedes andere Programm.

- **Du behältst die Kontrolle** - die Aufnahme startet nur, wenn du es willst, und der Text kommt als Entwurf an, den du bearbeiten kannst. Whisptastic drückt nie <kbd>Enter</kbd>.
- **Es läuft offline** - Parakeet oder Whisper erkennt auf dem Prozessor oder einer AMD-Grafikkarte, was du sagst.
- **Deutsch und Englisch** - du kannst beides in einem Satz mischen.
- **Dein Text bleibt erhalten** - klappt die Übergabe nicht, erfährst du, wie du ihn zurückbekommst.

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <picture>
        <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/studio-de-light.png">
        <img alt="Whisptastic-Fenster während der Aufnahme mit Timer, Live-Wellenform und den Tasten für Pause, Fertig und Verwerfen" src="docs/screenshots/studio-de-dark.png" width="400">
      </picture>
      <br><sub>Aufnahme</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <picture>
        <source media="(prefers-color-scheme: light)" srcset="docs/assets/preview-de-light.png">
        <img alt="Whisptastic-Fenster mit dem erkannten Text und dem Knopf Alles kopieren" src="docs/assets/preview-de-dark.png" width="400">
      </picture>
      <br><sub>Der erkannte Text, bereit zum Kopieren</sub>
    </td>
  </tr>
</table>

[Startbefehle für jedes Tool](docs/de/einrichtung.md#je-agent) · [Tasten, Ansichten und Einstellungen](docs/de/bedienung.md) · [Modelle und Messwerte](docs/de/modelle.md)

## Neu in 1.19.0

- **<kbd>Rechte Strg</kbd> allein geht jetzt auch in OMP** (Oh My Pi), wenn du es mit `omp-voice` startest.
- **Diktieren in Grok Build:** Starte es mit `grok-voice`.
- **Sicherere Updates:** Nach diesem Update übernimmt eine neue Version erst, wenn sie vollständig installiert ist.

Starte nach dem Update laufende Agent-Sitzungen neu. Wenn du den [Dienst für die rechte Strg](docs/de/einrichtung.md#dienst-für-die-rechte-strg) nutzt, führe seinen Installationsbefehl noch einmal aus.

[Alle Änderungen](CHANGELOG.md) (englisch)

## Was deinen Rechner verlässt

Unter Linux laufen Aufnahme und Erkennung in Sandboxen ohne Netzwerkzugriff. Whisptastic selbst geht nur für Einrichtung und Updates online.

Das Coding-Tool bekommt deinen Text und kann ihn speichern oder senden, auch schon vor deinem <kbd>Enter</kbd>. Zwischenablage-Manager können kopierten Text behalten. Unter macOS ist die Sandbox schwächer, und Aufnahmen und Texte landen auf der Festplatte.

[Sicherheitsmodell und bekannte Grenzen](docs/de/sicherheit.md)

## So funktioniert es

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/architecture-de-light.svg">
    <img alt="So funktioniert Whisptastic: Das Fenster startet das Diktat, ein Hintergrunddienst nimmt es in zwei Sandboxen ohne Netzwerkzugang auf und erkennt es, und der Text geht als bearbeitbarer Entwurf an ein Coding-Tool oder zum Kopieren in die Vorschau. Enter drückst du selbst." src="docs/assets/architecture-de-dark.svg" width="100%">
  </picture>
</div>

## Hilfe

Wenn etwas nicht klappt, beginne mit `~/.local/share/whisptastic/install.sh --check`. Der Befehl zeigt, was fehlt, und ändert nichts. Tasten prüfst du mit `whisptastic --key-test`.

[Fehlerhilfe](docs/de/fehlerhilfe.md) · [Problem oder Idee melden](https://github.com/TwinChoice/whisptastic/issues) · [Sicherheitslücke melden](SECURITY.md) · [Mitmachen](CONTRIBUTING.md#deutsch)

## Lizenz

[GPL-3.0-or-later](LICENSE), © 2026 TwinChoice. Bitte gib Forks einen anderen Namen und ein anderes Logo.

Whisptastic ist unabhängig und nicht mit den Herstellern der genannten Tools und Modelle verbunden. Deren Lizenzen und Namensnennungen stehen in [THIRD_PARTY.md](THIRD_PARTY.md). Entwickelt mit Hilfe von Claude Code (Anthropic).
