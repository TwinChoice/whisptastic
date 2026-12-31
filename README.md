<div align="center">
  <img alt="whisptastic: local voice dictation for Linux" src="docs/assets/banner.png" width="100%">
</div>

<div align="center">
  <p><strong>Local voice dictation for Linux with Wayland and PipeWire.</strong></p>
  <p>
    Copy text from the standalone window or insert an editable draft into seven terminal coding tools.<br>
    Sandboxed PipeWire recording and NVIDIA Parakeet / Whisper recognition via whisper.cpp on AMD GPU or CPU.
  </p>

  <p>
    <a href="CHANGELOG.md"><img alt="Version 1.18.0" src="https://img.shields.io/badge/version-1.18.0-0096d6?style=flat"></a>
    <a href="docs/setup.md"><img alt="Docs" src="https://img.shields.io/badge/docs-setup%20%26%20usage-2ea44f?style=flat&logo=readthedocs&logoColor=white"></a>
    <a href="https://github.com/TwinChoice/whisptastic/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/TwinChoice/whisptastic/actions/workflows/tests.yml/badge.svg?branch=main"></a>
    <img alt="Platform Linux (Wayland & PipeWire)" src="https://img.shields.io/badge/platform-Linux%20(Wayland)-2563eb?style=flat&logo=linux&logoColor=white">
    <a href="LICENSE"><img alt="License: GPL-3.0" src="https://img.shields.io/badge/license-GPL--3.0-blue?style=flat"></a>
  </p>

  <p>
    <b>English</b> · <a href="README.de.md">German</a>
    &nbsp;&nbsp;|&nbsp;&nbsp;
    <a href="#install">Install</a> ·
    <a href="#views-and-features">Views</a> ·
    <a href="#seven-terminal-coding-tools">Coding tools</a> ·
    <a href="#privacy-and-sandboxing">Privacy</a> ·
    <a href="#troubleshooting">Troubleshooting</a>
  </p>
</div>

<div align="center">
  <img alt="Whisptastic silent demo: tap Right Ctrl in Konsole running a stand-in terminal session, record a test voice on a virtual microphone, tap again to transcribe locally, and leave the draft waiting before Enter" src="docs/assets/demo-en.gif" width="820">
  <br><sub>Tap <kbd>Right Ctrl</kbd>, speak while the terminal stays visible, and tap again to transcribe locally. Where <kbd>Right Ctrl</kbd> does not arrive, <kbd>Ctrl+Space</kbd> opens the window. The editable draft lands in the input field and waits for your own <kbd>Enter</kbd>. (Real recording in Konsole in a sandbox with a stand-in terminal session, scripted key presses and a synthetic test voice on a virtual microphone.)</sub>
</div>

## New in 1.18.0

- **One command** installs and updates Whisptastic. It checks the download, then opens the installed window to prove that it works.
- **<kbd>Right Ctrl</kbd> alone starts dictation from the terminal**, with an optional service also in GNOME Terminal, tmux and others.
- **Less waiting:** with Parakeet, or Whisper on an AMD GPU, long recordings are recognized while you still speak, and the next dictation in a coding tool starts recording about twice as fast.
- **Failed handovers keep your text:** the window shows it, ready to copy.
- **Experimental:** [Windows through WSL2](docs/setup.md#windows-wsl2) and [macOS on Apple silicon](mac/README.md), neither tested on a real PC or Mac yet.

All changes: [CHANGELOG.md](CHANGELOG.md).

## Install

One command, as your normal user (never with `sudo`):

```sh
curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash
```

It fetches the latest release, checks its size and SHA-256 and runs its installer; the same command updates. The last
stage **opens Whisptastic for real**: from the menu entry and through the terminal relay with a simulated Right Ctrl,
without using the microphone or writing text anywhere. If the window does not open, the earlier version is put back.
Then it asks you to press <kbd>Right Ctrl</kbd> once (or <kbd>Ctrl+Space</kbd> / <kbd>Ctrl+Alt+V</kbd> if it does not arrive; <kbd>Enter</kbd> skips), and once whether plain `claude` and `codex` should start with
dictation too.

To verify and read the script before it runs (requires the GitHub CLI `gh` for the provenance check):

```sh
curl -fsSLO https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh &&
gh attestation verify get-whisptastic.sh --repo TwinChoice/whisptastic &&
less get-whisptastic.sh &&
bash get-whisptastic.sh
```

Options of `install.sh` go after `bash -s --`, for example `... | bash -s -- --shell-integration`. Initial setup needs `git`, system Python 3.12 or newer, and internet access to build `whisper.cpp` v1.9.5 and download the default model (~416 MB, verified by size and SHA256).

The installer leaves a copy of itself at `~/.local/share/whisptastic/install.sh`. The commands below that look after an installation use it.

Built-in package commands exist for these distributions:

<p>
  <a href="docs/setup.md#packages"><img alt="Fedora" src="https://img.shields.io/badge/Fedora-51A2DA?style=flat&logo=fedora&logoColor=white"></a>
  <a href="docs/setup.md#packages"><img alt="Debian" src="https://img.shields.io/badge/Debian-A81D33?style=flat&logo=debian&logoColor=white"></a>
  <a href="docs/setup.md#packages"><img alt="Ubuntu" src="https://img.shields.io/badge/Ubuntu-E95420?style=flat&logo=ubuntu&logoColor=white"></a>
  <a href="docs/setup.md#packages"><img alt="Arch Linux" src="https://img.shields.io/badge/Arch%20Linux-1793D1?style=flat&logo=archlinux&logoColor=white"></a>
</p>

If system packages are missing, the installer shows the exact command and runs it only after your yes (see
[docs/setup.md#packages](docs/setup.md#packages)).

- **Windows (WSL2), experimental:** run the same command inside WSL2 on Windows 11, see [docs/setup.md#windows-wsl2](docs/setup.md#windows-wsl2).
- **macOS on Apple silicon, experimental:** has its own installer, see [docs/setup.md#macos](docs/setup.md#macos).
- **From source:** see [docs/setup.md#from-source](docs/setup.md#from-source).
- **Safe to re-run:** `install.sh` checks packages and file ownership before changing anything, never deletes or overwrites foreign files or symlinks, builds `whisper.cpp` inside Whisptastic's own versioned directory (`~/.local/share/whisptastic/engine/`, leaving `~/.local/src/whisper.cpp` untouched), and exits non-zero if the installed window does not open. It never edits your coding-tool or terminal config (except removing pre-1.10.0 Herdr key bindings with a backup), touches your shell startup files only after your yes or with `--shell-integration` (backup first), and installs its own extension files for Pi and OMP.
- **PATH note:** Launchers go into `~/.local/bin/`. If that folder is not on your `PATH`, start `~/.local/bin/whisptastic` (or add `~/.local/bin` to `PATH`).
- **Pi and OMP:** Their extensions are installed only when `~/.pi/agent` or `~/.omp/agent` already exists. After running Pi or OMP for the first time, run the install command again, then type `/reload` in Pi or restart OMP.

### Requirements and tested platforms

| Area | Status |
| --- | --- |
| **Architecture & stack** | Linux `x86_64`, system Python 3.12 or newer (Debian 12 and Ubuntu 22.04 are too old), Wayland session, PipeWire, GTK 4, private tmpfs `$XDG_RUNTIME_DIR`, unprivileged Bubblewrap. |
| **Fedora 44 (KDE Plasma 6, PipeWire 1.6)** | Tested on a real desktop with a real microphone and an AMD GPU (Mesa RADV, Vulkan). |
| **Debian 13, Ubuntu 24.04, Arch Linux** | Tested in containers: installer, unit tests, and CPU recognition. Not yet tested on a real desktop. |
| **Windows (WSL2)** | Experimental, not yet tested on a real Windows PC (only verified in a virtualized Windows 11 + WSL2 trial). Not called supported until tested on a real PC. |
| **macOS (Apple silicon)** | Experimental (M1 or newer; Intel Macs are not supported). Checked only on GitHub's hosted Macs (macOS 26), never on a real Mac. See [macOS](docs/setup.md#macos) and [mac/README.md](mac/README.md). |
| **Other `x86_64` distributions** | Untested. Linux ARM and X11 are not supported. |
| **Desktop overlay** | Floating overlay (`gtk4-layer-shell`) tested on **KDE Plasma 6**. On **GNOME** it opens as a normal window. **Sway** and **Hyprland** are untested. |
| **GPU acceleration** | Optional. Only **AMD** GPUs (Mesa RADV, Vulkan) are used. All other hardware runs on the CPU. |

## What it is

Whisptastic is a **local voice dictation tool for Linux**. It records your voice and turns it into text **on your own machine**, with no cloud transcription and no network access during dictation.

Whisptastic records locally and never sends the draft. Use it on its own as a dictation window with a copy button, or connect it to one of seven terminal coding tools where the text lands as an editable draft in the input field. You review it, edit it, and press <kbd>Enter</kbd> yourself. The target program you paste or insert into may store, log, or send the text once you submit it.

Here, "terminal coding tools" means the input fields of **OpenCode**, **Aider**, **Pi**, **OMP**, **Claude Code**, **Codex**, and **Antigravity CLI** (its hand-over is not yet tested live), rather than a general agent API, voice-controlled command runner, or built-in model client. Because Whisptastic only writes the draft, **OpenCode** and **Aider** can keep the entire workflow local with a local model (for example via Ollama, see [Local models](docs/setup.md#local-models)), and the standalone window works with any local desktop app. More integrations are planned, see [Roadmap](#roadmap).

## Views and features

### Standard window and live waveform

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/studio-en-light.png">
    <img alt="Whisptastic standard recording window with timer, live waveform, active footer keys, and record/done buttons" src="docs/screenshots/studio-en-dark.png" width="480">
  </picture>
  <br><sub>Standard recording view: large monospace timer (up to 15 min), real-time Cairo waveform, microphone picker, and active footer keys</sub>
</div>

- **Mic only when you ask:** Recording starts only on <kbd>Right Ctrl</kbd>, <kbd>Space</kbd>, <kbd>Enter</kbd>, the record button, or the manual level test in Settings, never automatically.
- **Three Space modes:** *Space pauses* (default: pause/resume with <kbd>Space</kbd>, transcribe with <kbd>Enter</kbd>), *Space finishes* (second <kbd>Space</kbd> transcribes), or *Hold Space* (push-to-talk). Switch in Settings or with <kbd>M</kbd>.
- **Guardrails against accidental loss:** Warns after 2 s of near-silence (muted mic or zero gain), keeps what was recorded if the microphone or the recognizer fails, and asks for a double-press before discarding recordings of 30 s or more.
- **German and English:** Both languages work in one sentence, and the UI speaks both (following your system or Settings).

### Compact mini view

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/mini-en-light.png">
    <img alt="Whisptastic compact mini pill bar with live dot, timer, waveform, pause, done, and expand buttons" src="docs/screenshots/mini-en-dark.png" width="380">
  </picture>
  <br><sub>Mini view (toggle with P): compact floating pill bar that keeps the conversation behind it visible</sub>
</div>

- **Floats above the chat:** Uses `gtk4-layer-shell` on supported Wayland compositors (tested on KDE Plasma 6) without a taskbar entry. Elsewhere (such as GNOME) it opens as a normal window.
- **Remembers where you put it:** Drag any free area to reposition. On warnings or errors, Whisptastic expands to the standard view automatically so messages stay readable.
- **Follows light and dark themes:** Adapts live to your desktop color scheme on GTK 4.20+.

### Standalone preview and clipboard copy

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/preview-en-light.png">
    <img alt="Whisptastic standalone preview window showing transcribed text and Copy all button" src="docs/assets/preview-en-dark.png" width="460">
  </picture>
  <br><sub>Standalone mode (whisptastic or app menu): inspect or select parts of the transcript, or copy everything</sub>
</div>

- **Works with any app:** Launch `whisptastic` (or pick **Whisptastic** from the app menu) without a coding tool.
- **The copy outlives the window:** Clicking the copy button puts the whole text on the clipboard, and the window closes 45 seconds later. The copy stays until you copy something else or log out, and any program can read it until then. Plasma's clipboard history skips the copy from Plasma 6.2 on (tested with 6.8.4). Older Plasma and other clipboard managers can keep the text in their history and on disk; how to remove it is in the [security notes](docs/security.md#accepted-residual-risks). If you copied only a part, the window stays open with the whole text.
- **Uncopied text stays:** After 5 minutes without a copy the window hides the text and keeps it, in memory only, until you close the window. **Show text** brings it back.

### Settings, microphone test and dictionary

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <picture>
        <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/settings-en-light.png">
        <img alt="Whisptastic settings window with microphone selector, level test, model picker, hardware row, and dictation key" src="docs/screenshots/settings-en-dark.png" width="430">
      </picture>
      <br><sub>Settings (key S): live traffic-light mic test, verified catalog models, hardware toggle, and custom dictation key</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <picture>
        <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/dictionary-en-light.png">
        <img alt="Whisptastic personal dictionary window with custom word replacements and Whisper hints" src="docs/screenshots/dictionary-en-dark.png" width="430">
      </picture>
      <br><sub>Personal dictionary: teach project terms and replacements across every model</sub>
    </td>
  </tr>
</table>

- **Live microphone level test:** Traffic-light meter (green good, amber quiet, red muted or clipping) stops automatically after 30 s. Nothing is saved.
- **Personal dictionary & spoken symbols:** Add spelling hints for Whisper or `heard -> Word` replacements for all models (`~/.config/whisptastic/dictionary.txt`). Built-in spoken symbols (`slash` → `/`, `backslash` → `\`, `percent sign` → `%`) can be turned off in Settings.
- **Hardware & error sounds:** Toggle AMD Vulkan GPU vs. CPU thread count under *Hardware*, and pick or mute the bundled KDE Ocean error sounds.

## Seven terminal coding tools

Every supported coding tool receives text through its own official draft path. Whisptastic never synthesizes typed characters into your terminal and never presses <kbd>Enter</kbd>.

**Honest handover limits:**

- **Claude Code, Codex, OpenCode, Aider, and Antigravity CLI (PTY relay + external editor):** On a floating Wayland layer (`gtk4-layer-shell`), the window stays open after <kbd>Enter</kbd> until the external-editor adapter confirms that the **draft file was written** (this confirms the file write, not that the target TUI finished rendering it afterwards). If a dialog blocks the editor key or Aider is busy running a command or yes/no prompt, Whisptastic warns (with your chosen error sound) and keeps the text ready for 10 minutes on the next dictation key. Press <kbd>R</kbd> in a fresh window to offer the relay's last dictation again. Without layer-shell (for example on GNOME), the window disappears right after <kbd>Enter</kbd> and desktop notifications report handover errors. If the agent ends before it has taken the text, or a new dictation replaces an untaken text, the window comes back with the text to copy. If Whisptastic cannot save or find the text for handover, it shows the copy preview on either desktop. Check the draft before pasting in case the editor already inserted the text.
- **Pi and OMP (extensions via `setEditorText()`):** The Whisptastic window closes right after <kbd>Enter</kbd>. Once the process exits, the extension checks that the session is still idle and the draft unchanged. If anything changed in between, it **does not insert** and shows a chat notice instead of overwriting your text; using dictation again inserts that text. On success it shows a confirmation notice in the chat (*"Inserted, not sent."*).

<table>
  <tr>
    <td width="50%" align="center">
      <img alt="Claude Code integration: whisptastic-agent claude in Konsole with dictated draft waiting in the input field" src="docs/assets/integrations/claude-code.png" width="100%"><br>
      <b>Claude Code</b><br><sub><code>whisptastic-agent claude</code> · Ctrl+G external editor</sub>
    </td>
    <td width="50%" align="center">
      <img alt="Codex integration: codex-voice with Whisptastic handover overlay and synthetic draft in input field" src="docs/assets/integrations/codex.png" width="100%"><br>
      <b>Codex</b><br><sub><code>codex-voice</code> · Ctrl+G external editor</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img alt="OpenCode integration: opencode-voice with local Ollama model, Whisptastic overlay, and synthetic draft" src="docs/assets/integrations/opencode.png" width="100%"><br>
      <b>OpenCode</b><br><sub><code>opencode-voice</code> · Ctrl+Alt+G external editor</sub>
    </td>
    <td width="50%" align="center">
      <img alt="Aider integration: aider-voice with Whisptastic handover overlay and synthetic draft in input field" src="docs/assets/integrations/aider.png" width="100%"><br>
      <b>Aider</b><br><sub><code>aider-voice</code> · Ctrl+X Ctrl+E external editor</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img alt="Pi integration: /voice extension inserting synthetic draft via setEditorText with Whisptastic mini overlay" src="docs/assets/integrations/pi.png" width="100%"><br>
      <b>Pi</b><br><sub><code>/voice</code> or shortcut · <code>setEditorText()</code></sub>
    </td>
    <td width="50%" align="center">
      <img alt="OMP integration: /voice-local extension inserting synthetic draft via setEditorText with Whisptastic mini overlay" src="docs/assets/integrations/omp.png" width="100%"><br>
      <b>OMP</b><br><sub><code>/voice-local</code> or shortcut · <code>setEditorText()</code></sub>
    </td>
  </tr>
</table>

<p align="center">
  <sub>Real Whisptastic GTK 4 overlays shown over illustrative terminal sessions with synthetic drafts waiting before <kbd>Enter</kbd>. Documented tested versions: Claude Code 2.1.341, codex-cli 0.177.3, OpenCode 2.4.0, aider 0.86.2, Pi 1.8.0, OMP 19.1.1.</sub>
</p>

## Quick start and controls

### Starting and triggering dictation

| Target | Start | Trigger dictation | Draft path |
| --- | --- | --- | --- |
| **Standalone** (any app) | App menu › **Whisptastic** (or `whisptastic`) | Record & click Copy | Preview window → clipboard |
| **OpenCode** (2 or newer) | `opencode-voice` (all args pass through) | <kbd>Ctrl+Space</kbd> (reserve <kbd>Ctrl+Alt+V</kbd>) | Relay → `Ctrl+Alt+G` external editor |
| **Aider** | `aider-voice` | <kbd>Ctrl+Space</kbd> (reserve <kbd>Ctrl+Alt+V</kbd>) | Relay → `Ctrl+X` `Ctrl+E` external editor |
| **Pi** | `pi` (after `/reload`) or `pi-voice` | `/voice`, <kbd>Ctrl+Space</kbd> (reserve <kbd>Ctrl+Alt+V</kbd>) | Extension → `setEditorText()`, or relay → `Ctrl+G` external editor |
| **OMP** | `omp` (after restart) | `/voice-local`, <kbd>Ctrl+Space</kbd> (reserve <kbd>Ctrl+Alt+V</kbd>) | Extension → `setEditorText()` |
| **Claude Code** | `whisptastic-agent claude` | <kbd>Ctrl+Space</kbd> (reserve <kbd>Ctrl+Alt+V</kbd>) | Relay → `Ctrl+G` external editor |
| **Codex** | `codex-voice` | <kbd>Ctrl+Space</kbd> (reserve <kbd>Ctrl+Alt+V</kbd>) | Relay → `Ctrl+G` external editor |
| **Antigravity CLI** | `agy-voice` (handover not yet live-tested) | <kbd>Ctrl+Space</kbd> (reserve <kbd>Ctrl+Alt+V</kbd>) | Relay → `Ctrl+G` external editor |

**Without typing a launcher:** `~/.local/share/whisptastic/install.sh --shell-integration` lets plain `claude`, `codex`, `opencode`, `aider` and `agy` start with dictation in bash, zsh and fish shells opened afterwards, and lets plain `herdr` pass <kbd>Right Ctrl</kbd> on to its panes; `~/.local/share/whisptastic/install.sh --no-shell-integration` takes it out again ([details](docs/setup.md#shell-integration)).

**About dictation shortcuts (verify with `whisptastic --key-test`):**

- **Preset extra key <kbd>Ctrl+Space</kbd>** works out of the box in GNOME Terminal, Konsole, WezTerm, unconfigured `xterm`, `tmux`, and Herdr, and over SSH. If an input method such as Fcitx 5 takes <kbd>Ctrl+Space</kbd> by default, use <kbd>Ctrl+Alt+V</kbd> or pick another key in **Settings › Dictation key**.
- **Reserve shortcut <kbd>Ctrl+Alt+V</kbd>** avoids standard bindings in GNOME, KDE Plasma, Xfce, Cinnamon, tmux, screen, and zellij, and works over SSH. Known limits: `xterm` requires `metaSendsEscape: true`. Over SSH or in `tmux`, pressing <kbd>Esc</kbd> immediately followed by <kbd>Ctrl+V</kbd> can arrive as the same bytes, and custom desktop or terminal bindings can still intercept it.
- **Other keys in Settings:** under **Settings › Dictation key** you can choose another extra key (such as <kbd>Meta+Space</kbd>, where the desktop leaves it free and the terminal reports it) or none (see [docs/setup.md#dictation-key](docs/setup.md#dictation-key)).
- **<kbd>Right Ctrl</kbd> alone** in agents started with a launcher above: tap to record hands-free, hold for 250 ms or longer to record until release. Terminals with the kitty keyboard protocol report the key themselves (tested: Konsole 26.12, WezTerm with `config.enable_kitty_keyboard = true`, kitty 0.47.1, foot 1.27.0, Ghostty 1.4.0, VS Code 1.151.1). VTE terminals (such as GNOME Terminal), xterm, Alacritty, COSMIC Terminal, tmux, and Aider need the optional [Right Ctrl service](docs/setup.md#right-ctrl-service): `sudo ~/.local/share/whisptastic/right-ctrl-service install` (Alacritty and COSMIC Terminal need one key press or focus change before the first <kbd>Right Ctrl</kbd>). Herdr 0.9.5 passes the key on only when Whisptastic starts it (`herdr` with the shell integration, or `whisptastic-agent herdr`). GNU screen and zellij do not support <kbd>Right Ctrl</kbd> (see [docs/setup.md#right-ctrl-in-the-terminal](docs/setup.md#right-ctrl-in-the-terminal)).
- Run `whisptastic --key-test` in the terminal you dictate in to check what actually arrives and which layer intercepts a key.

### Keys inside the Whisptastic window

| Key | Action |
| --- | --- |
| <kbd>Space</kbd> | Record, pause, continue (depends on selected Space mode) |
| <kbd>Right Ctrl</kbd> | In the ready window with no earlier segments, tap to start hands-free and tap again to finish; hold for 250 ms or longer to record until release and transcribe once (also from the terminal, see above) |
| <kbd>Enter</kbd> | Start hands-free, or finish and transcribe |
| <kbd>Backspace</kbd> | Discard recording (press twice within 2.5 s from 30 s of audio) |
| <kbd>M</kbd> | Switch Space mode |
| <kbd>P</kbd> | Toggle standard ↔ mini view |
| <kbd>S</kbd> | Open Settings (while mic is off) |
| <kbd>R</kbd> | Offer the relay's last dictation again (relay tools on floating layer) |
| <kbd>Esc</kbd> | Close without inserting (press twice within 2.5 s from 30 s of audio, also for a finished text not yet copied) |

All keys, views, and settings: [docs/usage.md](docs/usage.md).

## Recognition and models

Measured on a laptop with an 8-core x86_64 APU (4 CPU threads, `nice -n 19`) and integrated Vulkan graphics (Mesa RADV). The test set uses 56 clips from [google/fleurs](https://huggingface.co/datasets/google/fleurs) (CC-BY-4.0): 26 German clips (5.04 min, 9 with technical terms) and 30 English clips (5.00 min, 12 with technical terms). Every clip runs in a fresh Bubblewrap sandbox, matching how Whisptastic transcribes in daily use. Word error rate (WER) is computed on lowercase text with punctuation removed and numbers kept as written.

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/benchmark-en-light.svg">
    <img alt="FLEURS benchmark of CPU real-time factor and combined German and English word error rate for Parakeet TDT and Whisper models" src="docs/assets/benchmark-en-dark.svg" width="100%">
  </picture>
</div>

| Model | Catalog ID | Size | WER DE | WER EN | RTF CPU | RTF GPU | Peak RAM (CPU) | License |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Parakeet TDT 0.6B v3 q4_k** *(default)* | `parakeet-compact` | 396 MiB | 5.5 % | 3.5 % | 0.13x | 0.18x | 533 MiB | CC-BY-4.0 |
| Parakeet TDT 0.6B v3 q8_0 | `parakeet-precise` | 638 MiB | 6.2 % | 3.6 % | 0.22x | 0.19x | 765 MiB | CC-BY-4.0 |
| Parakeet TDT 0.6B v3 f16 | *not in catalog* | 1198 MiB | 6.2 % | 3.6 % | 0.21x | 0.14x | 1326 MiB | CC-BY-4.0 |
| Whisper medium q5_0 | `whisper-medium` | 514 MiB | 5.7 % | 3.5 % | 1.16x | 0.23x | 1119 MiB | MIT |
| Whisper large-v3-turbo q5_0 | `whisper-turbo` | 547 MiB | 5.7 % | 3.5 % | 1.27x | 0.43x | 795 MiB | MIT |
| Whisper large-v3-turbo q8_0 | *not in catalog* | 834 MiB | 5.7 % | 3.6 % | 1.18x | 0.23x | 1081 MiB | MIT |
| Whisper large-v3 q5_0 | *not in catalog* | 1031 MiB | 5.3 % | 3.3 % | 1.97x | 0.33x | 1979 MiB | MIT |
| Whisper small f16 | `whisper-small` | 465 MiB | 12.1 % | 4.5 % | 0.43x | 0.20x | 752 MiB | MIT |
| Whisper base f16 | `whisper-base` | 141 MiB | 20.7 % | 8.3 % | 0.13x | 0.13x | 285 MiB | MIT |
| Distil-Whisper large-v3.5 f16 *(EN only)* | *not in catalog* | 1449 MiB | n/a | 3.9 % | 2.50x | 0.27x | 1653 MiB | MIT |

**Why the catalog stays as it is:** `parakeet-compact` (Parakeet TDT 0.6B v3 q4_k) stays the default. On this laptop it reaches 5.5 % WER in German and 3.5 % in English (3.7 % and 2.1 % on the technical sentences) at 0.13x real time on the CPU and 533 MiB peak RAM. `Whisper large-v3 q5_0` is 0.2 percentage points lower overall, yet scores worse on the technical clips (4.7 % DE, 3.8 % EN), runs 15 times slower on the CPU, and uses almost 2 GiB of RAM. `Distil-Whisper large-v3.5` is English-only and trails Parakeet even on English. Other current model families such as NVIDIA Canary, Qwen3-ASR, Moonshine, or Voxtral cannot run on the `whisper.cpp` backend (`whisper-cli` and `parakeet-cli`) and would require building and sandboxing a separate engine.

**Limits of this benchmark:** FLEURS consists of read-aloud sentences rather than spontaneous dictation. The German FLEURS test split contains only male speakers (English includes both female and male speakers). WER and GPU speed cover all 56 clips, while CPU speed and CPU peak RAM were measured on a fixed 10-clip subset (5 German, 5 English), so peak RAM holds for short dictations. A recording longer than about half a minute is recognized in pieces of at most 32 s, cut at pauses, and Parakeet compact then stays at about 650 MiB, also for 15 minutes. Because the benchmark starts a fresh sandbox per clip without live recording, short clips include roughly 1 s of Vulkan startup overhead, which makes CPU slightly faster than GPU there. In live dictation on Linux, Whisptastic preloads the Parakeet GPU engine while you speak so short dictations finish sooner, and on longer continuous audio the GPU pulls ahead. On macOS (without Metal) and WSL2, recognition runs on the CPU.

To reproduce the run locally or inspect the raw numbers, see [tools/bench/benchmark.py](tools/bench/benchmark.py) and [tools/bench/results.csv](tools/bench/results.csv) (no audio is committed to the repo). Add or switch verified catalog models with `~/.local/share/whisptastic/install.sh --list-models` and `~/.local/share/whisptastic/install.sh --model <id>`. Models come strictly from `models.json` and are moved into place only after exact byte size and SHA256 match. Details: [docs/models.md](docs/models.md).

## Privacy and sandboxing

> [!NOTE]
> **Whisptastic records and transcribes locally on your machine and never sends the draft.** The target program you paste or insert into (a cloud coding tool, local model client, or clipboard manager) may store, log, or transmit the text once you paste or submit it.

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/architecture-en-light.svg">
    <img alt="Whisptastic architecture: GTK 4 overlay, offline Bubblewrap sandboxes for pw-record and whisper.cpp, private JSON pipe, and official draft handover to coding tools or standalone preview" src="docs/assets/architecture-en-dark.svg" width="100%">
  </picture>
</div>

- **No network during dictation:** On Linux, recording (`pw-record`) and recognition (`whisper.cpp`) run in Bubblewrap sandboxes with isolated network namespaces. Network access happens only during setup (`install.sh` fetching `whisper.cpp` from GitHub and verified models from Hugging Face).
- **In-memory audio:** Audio lives in a nameless `0600` file (`O_TMPFILE`) in `$XDG_RUNTIME_DIR` (tmpfs) and is never intentionally written to disk. *Honest limit:* like any process memory or tmpfs, the OS can swap it to disk if swap is enabled.
- **Target-tool and OS boundaries:** **Codex** writes its temporary external-editor file to `<project>/.codex/editor/` (0.177.x) or `~/.codex/editor/` (0.165.x) on disk. **Aider** keeps its own `.aider.input.history` and `.aider.chat.history.md` files. **Clipboard managers** with a history can keep text copied in standalone mode in their history and on disk. Plasma's skips it from Plasma 6.2 on; elsewhere clear that history after a secret dictation. The copy itself stays in the clipboard until you copy something else or log out. **Your dictionary** is a plain text file, so do not put secrets in it or in bug reports.

On macOS the sandbox is weaker, and audio and drafts are written to your private temporary folder on disk, see [mac/README.md](mac/README.md).

Full threat model, sandbox layout, and accepted residual risks: [docs/security.md](docs/security.md).

## Troubleshooting

First step for almost any issue: `~/.local/share/whisptastic/install.sh --check` (reports missing packages and install state without changing files).

| Problem | Cause and fix |
| --- | --- |
| *"No signal · microphone muted?"* or red mic test | Microphone is muted (hardware switch/LED) or input gain is at zero. |
| <kbd>Ctrl+Space</kbd> or <kbd>Ctrl+Alt+V</kbd> does nothing | Tool was started without its `*-voice` launcher (including `--resume`) and without the shell integration, or desktop/terminal/input method (such as Fcitx 5) intercepted the key. Run `whisptastic --key-test`, use <kbd>Ctrl+Alt+V</kbd>, or pick another key in Settings. |
| *"Text not taken"* in window or notification | A dialog was open in the tool. Press <kbd>Esc</kbd> to close it, then trigger dictation again (draft waits up to 10 min). |
| *"Waiting for Aider"* | Aider is answering, running a command, or asking `(Y)es/(N)o`. Answer or let it finish, and the draft inserts at the next prompt. |
| Slow recognition, CPU at 100 % | GPU disabled in Settings, non-AMD GPU, or Vulkan build missing (check `~/.local/share/whisptastic/install.sh --check`). |

More fixes (Bluetooth HFP profiles, OpenCode <kbd>Ctrl+V</kbd> timing, PyGObject upstream warning): [docs/troubleshooting.md](docs/troubleshooting.md).

<details>
<summary>Update and uninstall</summary>

**Update:** run the install command again:

```sh
curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash
```

Then run `/reload` in Pi, restart OMP, and restart any sessions started with a `*-voice` launcher or through the shell integration.

**Uninstall:**

1. Close Whisptastic. If you turned on the shell integration, run `~/.local/share/whisptastic/install.sh --no-shell-integration` first. If you installed the Right Ctrl service, run `sudo ~/.local/share/whisptastic/right-ctrl-service remove`.
2. Remove `~/.local/share/whisptastic/` (also holds Whisptastic's engine build and models), `~/.config/whisptastic/`, and `~/.local/state/whisptastic/`.
3. Remove `~/.local/bin/whisptastic`, `~/.local/bin/whisptastic-agent`, `~/.local/bin/codex-voice`, `~/.local/bin/opencode-voice`, `~/.local/bin/aider-voice`, `~/.local/bin/agy-voice`, `~/.local/bin/pi-voice`, `~/.local/share/applications/whisptastic.desktop`, `~/.local/share/icons/hicolor/scalable/apps/whisptastic.svg`, `~/.pi/agent/extensions/whisptastic.ts`, and `~/.omp/agent/extensions/whisptastic.ts`.
4. Optional: if an older version created `~/.local/src/whisper.cpp/`, remove it only if it contains no other files you want to keep.
5. Run `/reload` in Pi and restart OMP and any `*-voice` sessions.

Full migration and cleanup notes: [docs/setup.md#uninstall](docs/setup.md#uninstall).

</details>

## Docs

| Guide | Covers |
| --- | --- |
| [docs/setup.md](docs/setup.md) | Package lists per distro, `install.sh`, per-tool setup, dictation keys, dictionary, update, uninstall |
| [docs/usage.md](docs/usage.md) | Standard and mini views, keys, Space modes, settings fields, microphones and Bluetooth |
| [docs/models.md](docs/models.md) | Verified model catalog, adding models, measurement method |
| [docs/security.md](docs/security.md) | Bubblewrap sandboxes, data locations, accepted residual risks |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Common issues, diagnostics, and fixes |
| [docs/development.md](docs/development.md) | Unit and integration tests, file map, adding another adapter, tested versions |
| Project files | [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md) · [THIRD_PARTY.md](THIRD_PARTY.md) |

## Roadmap

Planned, not supported yet. Each item is listed as supported only after a real test:

- Additional terminal coding tools: Gemini CLI, Cursor Agent CLI
- Dedicated adapters for local-model tools (Ollama, llama.cpp, and similar). Today this works via OpenCode or Aider with a local model, or via the standalone window
- GPU acceleration beyond AMD (Vulkan on Intel and NVIDIA)
- More Linux distributions verified on real desktops instead of containers alone

Ideas and hardware test reports are welcome as issues.

## Contributing and security

Bug reports, ideas, and desktop/hardware test reports are welcome as issues in plain words. Code contributions are not accepted, see [CONTRIBUTING.md](CONTRIBUTING.md). Please report security vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## License and credits

Whisptastic is free and open-source software licensed under the [GNU General Public License v3.0 or later](LICENSE) (`GPL-3.0-or-later`), © 2026 TwinChoice. You may use, modify, fork, and distribute it freely, including at work and in commercial projects. Anyone who distributes modified versions must publish their source code under the same license. The name *Whisptastic* and its logo belong to the maintainer. Please rename forks so users can tell them apart.

Whisptastic is an independent project, not affiliated with or endorsed by Anthropic, OpenAI, NVIDIA, Google, Apple, Microsoft, KDE, or the makers of OpenCode, Aider, Ollama, Pi, OMP, or Herdr. Their names are only used to describe what Whisptastic works with. `whisper.cpp` and the model weights are not bundled. `install.sh` and `install-macos.sh` download them from the original sources. Their licenses and the attribution for NVIDIA Parakeet (`CC-BY-4.0`) are listed in [THIRD_PARTY.md](THIRD_PARTY.md). The three error sounds in `sounds/` come unchanged from KDE's Ocean sound theme and remain under `CC-BY-SA-4.0` (© 2023 Guilherme Marçal Silva), see [THIRD_PARTY.md](THIRD_PARTY.md).

Developed with the help of Claude Code (Anthropic).

<p align="center">
  <a href="docs/setup.md">Setup</a>
  &nbsp;&middot;&nbsp;
  <a href="docs/usage.md">Usage</a>
  &nbsp;&middot;&nbsp;
  <a href="docs/security.md">Security</a>
  &nbsp;&middot;&nbsp;
  <a href="CHANGELOG.md">Changelog</a>
  &nbsp;&middot;&nbsp;
  <a href="https://github.com/TwinChoice/whisptastic/issues">Issues</a>
</p>
