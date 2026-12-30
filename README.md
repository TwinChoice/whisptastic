# Whisptastic

**Offline dictation for your terminal.**

**English** · [Deutsch](README.de.md)

Whisptastic inserts your dictation as an editable draft into Claude Code, Codex, OpenCode, Aider, Pi, OMP or
Antigravity CLI, or shows it in its own window to copy anywhere. You review and send it yourself; Whisptastic never
presses <kbd>Enter</kbd>.

On Linux, PipeWire capture and local transcription with NVIDIA Parakeet TDT (default, about 416 MB) or Whisper run in
separate Bubblewrap sandboxes without network access, on the CPU or an AMD Vulkan GPU. Long recordings are recognized
piece by piece while you speak.

To keep prompts local too, run OpenCode or Aider with a local model and no external services.

[Installation](#installation-and-updates) · [CLI integration](#cli-integration) · [Local models](docs/setup.md#local-models) · [Security model](docs/security.md) · [macOS](mac/README.md) · [Windows (WSL2)](docs/setup.md#windows-wsl2)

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

On Linux you need `x86_64`, a Wayland session, PipeWire, GTK 4, Bubblewrap with unprivileged user namespaces, system
Python 3.12 or newer, `git` and C++ build tools. The first setup builds `whisper.cpp` (v1.9.5) and downloads the
default model (about 416 MB, checked by size and SHA-256; interrupted downloads resume on rerun).
[Tested platforms](docs/setup.md#requirements-and-tested-platforms)

Install and update as your normal user, never with `sudo`. If system packages are missing, the installer shows the
package manager command and runs it only after your yes.

```sh
curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash
```

This fetches the latest release, checks the archive's size and SHA-256 before unpacking it, and runs `install.sh`. The
same command updates, and installer options pass after `bash -s --` (for example `... | bash -s -- --shell-integration`).
The last installation step opens the installed window; if it does not open, the previous version is put back byte for
byte. `whisptastic --version` prints the installed version and commit.

To verify provenance and read the script before running it (the check needs the GitHub CLI `gh`):

```sh
curl -fsSLO https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh &&
gh attestation verify get-whisptastic.sh --repo TwinChoice/whisptastic &&
less get-whisptastic.sh &&
bash get-whisptastic.sh
```

### From source

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install.sh
```

To update from source, run `git pull && ./install.sh` in that folder.

### macOS (experimental)

Apple silicon (M1 or newer; Intel Macs are not supported). Checked only on GitHub's hosted Macs (macOS 26), never on a
real Mac. Install from a clone with Homebrew and the Xcode command line tools:

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install-macos.sh
```

Recognition runs on the CPU without Metal, and the macOS sandbox and clipboard protections are weaker than on Linux
(`sandbox-exec`, temporary files on disk, plain `pbcopy`, <kbd>Control+Option+V</kbd>, no single-key Right Ctrl or shell
integration). See [mac/README.md](mac/README.md) and [docs/setup.md#macos](docs/setup.md#macos).

### Windows via WSL2 (experimental)

Runs inside WSL2 on Windows 11 with the Linux installer (`get-whisptastic.sh` or `./install.sh`). Setup detects WSL2,
offers to bridge WSLg audio into PipeWire after your yes, runs recognition on the CPU and adds a seccomp-BPF filter
blocking Hyper-V `AF_VSOCK` access. Use **Windows Terminal 1.25 or later** for <kbd>Right Ctrl</kbd>. Verified only in a
virtualized Windows 11 + WSL2 trial, not yet tested on a real Windows PC. See
[docs/setup.md#windows-wsl2](docs/setup.md#windows-wsl2).

[Packages per distribution](docs/setup.md#packages) · [Installer options](docs/setup.md#installsh) · [Uninstall](docs/setup.md#uninstall)

## Without a coding tool

Run `whisptastic` or open **Whisptastic** from the app menu. Hold <kbd>Right Ctrl</kbd> while you speak and release it,
or tap it once to record hands-free and again to finish, then copy the text from the preview (**Copy all** or
<kbd>Ctrl+C</kbd>). <kbd>Space</kbd> and <kbd>Enter</kbd> work too ([all keys](docs/usage.md#keys)). Uncopied text
hides itself after 5 minutes; a copied text stays in the clipboard until you copy something else.

## CLI integration

Start your tool with its launcher: `whisptastic-agent claude`, `codex-voice`, `opencode-voice`, `aider-voice`,
`pi-voice` or `agy-voice`. With optional [shell integration](docs/setup.md#shell-integration)
(`~/.local/share/whisptastic/install.sh --shell-integration`), plain `claude`, `codex`, `opencode`, `aider`, `agy` and
`herdr` start with dictation in interactive bash, zsh and fish. Pi and OMP also work without a launcher, with `/voice`
and `/voice-local`.

In the input field, <kbd>Right Ctrl</kbd> alone (tap for hands-free, hold to talk), <kbd>Ctrl+Space</kbd> or
<kbd>Ctrl+Alt+V</kbd> (<kbd>Control+Option+V</kbd> on macOS) opens the dictation window. The text arrives as an editable
draft through the tool's own external editor or extension path. Whisptastic never presses <kbd>Enter</kbd>. Before
recording, <kbd>R</kbd> inserts the last dictation again if a draft was lost.

Check your keys with `whisptastic --key-test`. On Linux, terminals without the kitty keyboard protocol (such as GNOME
Terminal, Ptyxis, Alacritty, xterm and tmux) and Aider can use the optional
[Right Ctrl service](docs/setup.md#right-ctrl-service).

[OpenCode](docs/setup.md#opencode) · [Aider](docs/setup.md#aider) · [Pi and OMP](docs/setup.md#pi-and-omp) · [Claude Code](docs/setup.md#claude-code) · [Codex](docs/setup.md#codex) · [Antigravity CLI](docs/setup.md#antigravity-cli) · [Shell integration](docs/setup.md#shell-integration) · [Tested versions](docs/development.md)

## Network access and where your text goes

**Audio:** On Linux, Whisptastic starts `pw-record` and local speech recognition with `bwrap --unshare-all`. Both
processes run in their own network namespaces (on WSL2, with an additional seccomp-BPF filter blocking `AF_VSOCK`,
`io_uring_setup`, x32 and non-native ABIs). Recordings stay in nameless `0600` memory files (`$XDG_RUNTIME_DIR`), which
the system can still swap to disk. Network access is needed for setup, not for dictation. On macOS, `sandbox-exec` is
weaker and audio and drafts touch your private temporary folder on disk ([mac/README.md](mac/README.md)).

**Text:** This isolation does not cover the target program. It can store or send the prompt as soon as it is inserted,
before you press <kbd>Enter</kbd>. Codex writes its draft file to disk in `<project>/.codex/editor/` (0.177.x) or
`~/.codex/editor/` (0.165.x), Aider keeps history files, and clipboard managers (such as Plasma before 6.2) can keep
copies; on macOS, plain `pbcopy` sets no secret marker, so clipboard managers and Universal Clipboard may keep or pass
on a copied text.

[Set up OpenCode or Aider with Ollama](docs/setup.md#local-models). For a fully local setup, every service the client
uses has to run locally too.

## More

[Usage and views](docs/usage.md) · [Dictionary](docs/setup.md#dictionary) · [Parakeet and Whisper](docs/models.md) · [Troubleshooting](docs/troubleshooting.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

Bug reports, ideas and test reports are welcome as issues in plain words. Code contributions are not accepted, see
[CONTRIBUTING.md](CONTRIBUTING.md).

## License and credits

Whisptastic is free and open-source software licensed under the [GNU General Public License v3.0 or later](LICENSE)
(`GPL-3.0-or-later`), © 2026 TwinChoice. You may use, modify, fork and distribute it freely, including at work and in
commercial projects. Anyone who distributes modified versions must publish their source code under the same license. The
name *Whisptastic* and its logo belong to the maintainer. Please rename forks so users can tell them apart.

Whisptastic is an independent project, not affiliated with or endorsed by Anthropic, OpenAI, NVIDIA, Google, Apple,
Microsoft, KDE, or the makers of OpenCode, Aider, Ollama, Pi, OMP, or Herdr. Their names are only used to describe what
Whisptastic works with. `whisper.cpp` and the model weights are not bundled. `install.sh` and `install-macos.sh`
download them from the original sources. Their licenses and the attribution for NVIDIA Parakeet (`CC-BY-4.0`) are listed
in [THIRD_PARTY.md](THIRD_PARTY.md). The three error sounds in `sounds/` come unchanged from KDE's Ocean sound theme and
remain under `CC-BY-SA-4.0` (© 2023 Guilherme Marçal Silva), see [THIRD_PARTY.md](THIRD_PARTY.md).

Developed with the help of Claude Code (Anthropic).
