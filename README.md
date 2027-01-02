<div align="center">
  <img alt="whisptastic: local voice dictation for Linux" src="docs/assets/banner.png" width="100%">
</div>

<div align="center">
  <h3>Speak to your coding agent. Your voice never leaves your computer.</h3>
  <p>
    <a href="CHANGELOG.md"><img alt="Version 1.19.0" src="https://img.shields.io/badge/version-1.19.0-0096d6?style=flat"></a>
    <a href="docs/setup.md"><img alt="Docs" src="https://img.shields.io/badge/docs-setup%20%26%20usage-2ea44f?style=flat&logo=readthedocs&logoColor=white"></a>
    <a href="https://github.com/TwinChoice/whisptastic/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/TwinChoice/whisptastic/actions/workflows/tests.yml/badge.svg?branch=main"></a>
    <img alt="Platform Linux (Wayland & PipeWire)" src="https://img.shields.io/badge/platform-Linux%20(Wayland)-2563eb?style=flat&logo=linux&logoColor=white">
    <a href="LICENSE"><img alt="License: GPL-3.0" src="https://img.shields.io/badge/license-GPL--3.0-blue?style=flat"></a>
  </p>

  <p><b>English</b> · <a href="README.de.md">Deutsch</a></p>
</div>

<div align="center">
  <img alt="Whisptastic silent demo: tap Right Ctrl in Claude Code running in Konsole, record a test voice on a virtual microphone, tap again to transcribe locally, and leave the draft waiting in Claude Code before Enter" src="docs/assets/demo-en.gif" width="820">
  <br><sub>Real recording of Whisptastic 1.18.0 in Claude Code 2.1.354, made in a sandbox without a sign-in, with scripted key presses and a computer voice.</sub>
</div>

## Install

```sh
curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash
```

Run it as your normal user, never with `sudo`. The same command updates.
You need Linux on `x86_64` with Wayland, PipeWire and Python 3.12 or newer. The first install downloads a speech model of about 416 MB.

[Tested systems](docs/setup.md#requirements-and-tested-platforms) · [Windows (WSL2), experimental](docs/setup.md#windows-wsl2) · [macOS, experimental](docs/setup.md#macos) · [From source](docs/setup.md#from-source) · [Uninstall](docs/setup.md#uninstall)

<details>
<summary>Check and read the script before it runs</summary>

The provenance check needs the GitHub CLI `gh`.

```sh
curl -fsSLO https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh &&
gh attestation verify get-whisptastic.sh --repo TwinChoice/whisptastic &&
less get-whisptastic.sh &&
bash get-whisptastic.sh
```

</details>

Then start your coding tool with dictation:

```sh
whisptastic-agent claude
```

Tap <kbd>Right Ctrl</kbd>, speak, and tap it again. The text waits in the input field until you press <kbd>Enter</kbd>. If the key does nothing in your terminal, use <kbd>Ctrl+Space</kbd>.

## What you get

Works with Claude Code, Codex, OpenCode, Aider, Grok Build, Pi, OMP and Antigravity CLI, or alone in its own window for any other program.

- **You stay in control** - recording starts only when you tell it to, and the text arrives as a draft you can edit. Whisptastic never presses <kbd>Enter</kbd>.
- **It works offline** - Parakeet or Whisper recognizes your speech on the CPU or an AMD graphics card.
- **German and English** - you can mix both in one sentence.
- **A failed handover keeps your text** - the window or a message tells you how to get it back.

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <picture>
        <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/studio-en-light.png">
        <img alt="Whisptastic window while recording, with timer, live waveform and the keys for pause, done and discard" src="docs/screenshots/studio-en-dark.png" width="400">
      </picture>
      <br><sub>Recording</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <picture>
        <source media="(prefers-color-scheme: light)" srcset="docs/assets/preview-en-light.png">
        <img alt="Whisptastic window with the recognized text and the Copy all button" src="docs/assets/preview-en-dark.png" width="400">
      </picture>
      <br><sub>The recognized text, ready to copy</sub>
    </td>
  </tr>
</table>

[Start commands for each tool](docs/setup.md#per-agent) · [Keys, views and settings](docs/usage.md) · [Models and benchmark](docs/models.md)

## New in 1.19.0

- **<kbd>Right Ctrl</kbd> alone now works in OMP** (Oh My Pi) when you start it with `omp-voice`.
- **Dictation in Grok Build:** start it with `grok-voice`.
- **Safer updates:** after this one, a new version takes over only once it is completely installed.

After updating, restart running agent sessions. If you use the [Right Ctrl service](docs/setup.md#right-ctrl-service), run its install command once more.

[All changes](CHANGELOG.md)

## What leaves your computer

On Linux, recording and recognition run in sandboxes without network access. Whisptastic itself goes online only for setup and updates.

The coding tool gets your text and can store or send it, even before you press <kbd>Enter</kbd>. Clipboard managers can keep copied text. On macOS the sandbox is weaker, and recordings and texts are written to disk.

[Security model and known limits](docs/security.md)

## How it works

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/architecture-en-light.svg">
    <img alt="How Whisptastic works: the window starts a dictation, a background service records and recognizes it in two sandboxes without network access, and the text goes as an editable draft to a coding tool or to the preview for copying. You press Enter yourself." src="docs/assets/architecture-en-dark.svg" width="100%">
  </picture>
</div>

## Help

If something does not work, start with `~/.local/share/whisptastic/install.sh --check`. It lists what is missing and changes nothing. For keys, run `whisptastic --key-test`.

[Troubleshooting](docs/troubleshooting.md) · [Report a problem or idea](https://github.com/TwinChoice/whisptastic/issues) · [Report a security problem](SECURITY.md) · [Contributing](CONTRIBUTING.md)

## License

[GPL-3.0-or-later](LICENSE), © 2026 TwinChoice. Please give forks a different name and logo.

Whisptastic is independent and not affiliated with the makers of the tools and models named here. Their licenses and credits are in [THIRD_PARTY.md](THIRD_PARTY.md). Developed with the help of Claude Code (Anthropic).
