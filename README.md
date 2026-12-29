# Whisptastic

**Offline dictation for your terminal.**

**English** · [Deutsch](README.de.md)

Whisptastic inserts your dictation as an editable prompt in OpenCode, Aider, Claude Code or Codex. You review and send it
yourself.

On Linux, PipeWire capture and transcription with Parakeet or Whisper run in separate Bubblewrap sandboxes without
network access.

To keep prompts local too, run OpenCode or Aider with a local model and no external services.

[Installation](#installation-and-updates) · [CLI integration](#cli-integration) · [Local models](docs/setup.md#local-models) · [Security model](docs/security.md)

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/dictate-recording-en-light.png">
    <img alt="Whisptastic window while recording: timer, live waveform, pause and done buttons, microphone Virtual microphone A" src="docs/assets/dictate-recording-en-dark.png" width="484">
  </picture>
  <br><sub>Recording a test voice through a virtual PipeWire microphone in a sandbox.</sub>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/dictate-draft-en-light.png">
    <img alt="Whisptastic window with the recognized text: The editor crashes when I open an empty file. Can you reproduce it? Below it the Copy all button" src="docs/assets/dictate-draft-en-dark.png" width="484">
  </picture>
  <br><sub>The recognized bug report in Whisptastic's own window, not yet sent anywhere.</sub>
</p>

## Installation and updates

You need x86_64 Linux with a Wayland session, PipeWire, GTK 4, Bubblewrap with unprivileged user namespaces, system
Python 3.12 or newer and `git`. The first setup builds `whisper.cpp` and downloads the default model (about 416 MB,
checked by size and SHA-256). [Tested platforms](docs/setup.md#requirements-and-tested-platforms)

Install and update as your normal user, never with `sudo`. If system packages are missing, the installer shows the
package manager command and runs it only after your yes.

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install.sh
```

To update, run `git pull && ./install.sh` in that folder. The last installation step opens the installed window; if it
does not open, the previous version is put back.

### Release installer

This download arrives with the release of version 1.18.0 and is not published yet. Until then, install from source as
above.

```sh
curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash
```

This runs the script directly. It checks the size and SHA-256 of the release archive before unpacking it, and the same
command updates. To check where the script comes from and read it first (the check needs the GitHub CLI `gh`):

```sh
curl -fsSLO https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh &&
gh attestation verify get-whisptastic.sh --repo TwinChoice/whisptastic &&
less get-whisptastic.sh &&
bash get-whisptastic.sh
```

[Packages per distribution](docs/setup.md#packages) · [Installer options](docs/setup.md#installsh) · [Uninstall](docs/setup.md#uninstall)

## Without a coding tool

Run `whisptastic` or open **Whisptastic** from the app menu. Hold <kbd>Right Ctrl</kbd> while you speak, release it, then
copy the text from the preview. <kbd>Space</kbd> and <kbd>Enter</kbd> work too ([all keys](docs/usage.md#keys)).

## CLI integration

Start your tool with its launcher: `opencode-voice`, `aider-voice`, `whisptastic-agent claude`, `codex-voice`,
`pi-voice` or `agy-voice`. In the input field, <kbd>Ctrl+Space</kbd> opens the dictation window
(<kbd>Ctrl+Alt+V</kbd> is the reserve key). Pi and OMP also work without a launcher, with `/voice` and `/voice-local`.
The text arrives as a draft through the tool's own editor or extension path. Whisptastic never presses <kbd>Enter</kbd>.

Whether <kbd>Right Ctrl</kbd> alone works depends on your terminal. Check with `whisptastic --key-test`.

[OpenCode](docs/setup.md#opencode) · [Aider](docs/setup.md#aider) · [Pi and OMP](docs/setup.md#pi-and-omp) · [Claude Code](docs/setup.md#claude-code) · [Codex](docs/setup.md#codex) · [Antigravity CLI](docs/setup.md#antigravity-cli) · [Shell integration](docs/setup.md#shell-integration) · [Tested versions](docs/development.md)

The hand-over to Antigravity CLI has not yet been verified in the running client.

## Network access and where your text goes

**Audio:** Whisptastic starts `pw-record` and local speech recognition with `bwrap --unshare-all`. Both processes run in
their own network namespaces. The recording is held in memory (`$XDG_RUNTIME_DIR`), which the system can still swap to
disk. Network access is needed for setup, not for dictation.

**Text:** This isolation does not cover the target program. It can store or send the prompt as soon as it is inserted,
before you press <kbd>Enter</kbd>. Codex writes its draft file to disk in `<project>/.codex/editor/` (0.177.x) or
`~/.codex/editor/` (0.165.x), Aider keeps history files, and clipboard managers can keep copies.

[Set up OpenCode or Aider with Ollama](docs/setup.md#local-models). For a fully local setup, every service the client
uses has to run locally too.

## More

[Mini view](docs/usage.md#views) · [Dictionary](docs/setup.md#dictionary) · [Parakeet and Whisper](docs/models.md) · [Troubleshooting](docs/troubleshooting.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

Bug reports, ideas and test reports are welcome as issues in plain words. Code contributions are not accepted, see
[CONTRIBUTING.md](CONTRIBUTING.md).

## License and credits

Whisptastic is free and open-source software licensed under the [GNU General Public License v3.0 or later](LICENSE)
(`GPL-3.0-or-later`), © 2026 TwinChoice. You may use, modify, fork and distribute it freely, including at work and in
commercial projects. Anyone who distributes modified versions must publish their source code under the same license. The
name *Whisptastic* and its logo belong to the maintainer. Please rename forks so users can tell them apart.

Whisptastic is an independent project, not affiliated with or endorsed by Anthropic, OpenAI, NVIDIA, Google, KDE, or the
makers of OpenCode, Aider, Ollama, Pi, OMP, Cursor, or Herdr. Their names are only used to describe what Whisptastic
works with. `whisper.cpp` and the model weights are not bundled. `install.sh` downloads them from the original sources.
Their licenses and the attribution for NVIDIA Parakeet (`CC-BY-4.0`) are listed in [THIRD_PARTY.md](THIRD_PARTY.md). The
three error sounds in `sounds/` come unchanged from KDE's Ocean sound theme and remain under `CC-BY-SA-4.0` (© 2023
Guilherme Marçal Silva), see [THIRD_PARTY.md](THIRD_PARTY.md).

Developed with the help of Claude Code (Anthropic).
