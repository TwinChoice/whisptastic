# Setup

[README](../README.md) · **Setup** · [Usage](usage.md) · [Models](models.md) · [Security](security.md) · [Troubleshooting](troubleshooting.md) · [Development](development.md)

## Requirements and tested platforms

| Area | Status |
| --- | --- |
| **Architecture & stack** | Linux `x86_64`, system Python 3.12 or newer (Debian 12 and Ubuntu 22.04 are too old), Wayland session, PipeWire, GTK 4, private tmpfs `$XDG_RUNTIME_DIR`, unprivileged Bubblewrap. |
| **Fedora 44 (KDE Plasma 6, PipeWire 1.6)** | Tested on a real desktop with a real microphone and an AMD GPU (Mesa RADV, Vulkan). |
| **Debian 13, Ubuntu 24.04, Arch Linux** | Tested in containers (installer, unit tests, CPU recognition) and by dictating in a full desktop session in a virtual machine with a virtual microphone: Debian 13 and Ubuntu 24.04 with GNOME, Arch Linux with KDE Plasma and Sway. Not yet tested on a physical PC. |
| **Windows (WSL2)** | Experimental, not yet tested on a real Windows PC (only verified in a virtualized Windows 11 + WSL2 trial). Not called supported until tested on a real PC. |
| **macOS (Apple silicon)** | Experimental (M1 or newer; Intel Macs are not supported). Checked only on GitHub's hosted Macs (macOS 26), never on a real Mac. See [macOS](#macos) and [mac/README.md](../mac/README.md). |
| **Other `x86_64` distributions** | Untested. Linux ARM and X11 are not supported. |
| **Desktop overlay** | Floating overlay (`gtk4-layer-shell`) tested on **KDE Plasma 6** and, in a virtual machine, on **Sway 1.12**, where other windows take no keys while it is open. On **GNOME** it opens as a normal window. **Hyprland** is untested. |
| **GPU acceleration** | Optional. Only **AMD** GPUs (Mesa RADV, Vulkan) are used. All other hardware runs on the CPU. |

## Packages

When a package is missing, the installer prints the right command for your distribution. The same lists here:

**Fedora**

```sh
sudo dnf install python3-gobject gobject-introspection gtk4 gtk4-layer-shell bubblewrap pipewire-utils util-linux curl git cmake make gcc-c++ libnotify
sudo dnf install vulkan-headers vulkan-loader-devel glslc spirv-headers-devel mesa-vulkan-drivers  # AMD GPU, optional
```

**Debian, Ubuntu**

```sh
sudo apt update
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 bubblewrap pipewire-bin util-linux curl git cmake make g++ libnotify-bin
sudo apt install libgtk4-layer-shell0 gir1.2-gtk4layershell-1.0  # floating layer, Debian 13 and newer, not in Ubuntu 24.04
sudo apt install libvulkan-dev glslc spirv-headers mesa-vulkan-drivers  # AMD GPU, optional
```

**Arch Linux**

```sh
sudo pacman -S --needed python-gobject python-cairo gtk4 gtk4-layer-shell bubblewrap pipewire pipewire-audio util-linux curl git cmake make gcc libnotify
sudo pacman -S --needed vulkan-headers vulkan-icd-loader shaderc spirv-headers vulkan-radeon  # AMD GPU, optional
```

Only for the integration tests: `espeak-ng` and `ffmpeg`.

Other distributions are untested. `install.sh` checks commands and files rather than package names, so installing the equivalent libraries may work.

**Privacy:** Whisptastic records locally and does not submit the draft. The target program may store or process it. See
[Security and privacy](security.md) for what stays in memory, what touches disk and what the target tools keep.

## Windows (WSL2)

Whisptastic can run inside **WSL2** on Windows 11 using the Linux installer and Bubblewrap sandbox, but **Windows is not yet supported**: it has only been tried in a virtualized Windows 11 + WSL2 environment, never on a real Windows PC.

**Requirements**

- Windows 11 with WSL2 and WSLg up to date (`wsl --update`).
- A WSL2 Linux distribution with Python 3.12 or newer (for example Ubuntu 24.04 or newer) and systemd enabled in `/etc/wsl.conf`.
- **Windows Terminal 1.25 or later** for <kbd>Right Ctrl</kbd>. In older versions (including the built-in 1.18), <kbd>Right Ctrl</kbd> does nothing; use <kbd>Ctrl+Alt+V</kbd> instead.

**Setup**

Run the [one command](#one-command) or `./install.sh` from a source clone inside your WSL2 distribution. The installer detects WSL2, offers to create `~/.config/pipewire/pipewire.conf.d/60-wslg-microphone.conf` (bridging WSLg's `/mnt/wslg/PulseServer` into PipeWire as `wslg_microphone`), restarts PipeWire and WirePlumber after your confirmation, and checks that a microphone arrives in PipeWire.

**Limits**

- **Only agents running inside WSL2** are reached. Windows-native agents outside WSL2 are out of scope.
- **Performance and rendering:** On WSL2, Whisptastic defaults to `GSK_RENDERER=cairo` and `OMP_WAIT_POLICY=passive` to avoid software-GL and spin-wait contention. Recognition runs on the CPU.
- **Sandbox:** In addition to Bubblewrap namespaces, both sandboxes (on Linux and WSL2 alike) load a seccomp filter that rejects the kernel's key calls (`add_key`, `request_key`, `keyctl`), `socket(AF_ALG, ...)`, `socket(AF_VSOCK, ...)`, `io_uring_setup`, x32 syscalls (on x86_64), and non-native ABIs with `EPERM`, blocking login keyring access and Hyper-V vsock access to the Windows host.
- **First cold-start hold:** In the virtualized WSL2 trial, the first <kbd>Right Ctrl</kbd> hold after a cold start used to open the window paused and record nothing. Windows reported a press of <kbd>Left Ctrl</kbd> that nobody made; Whisptastic now ignores it there. Windows may still treat <kbd>Left Ctrl</kbd> as held after that first dictation, so that letters act as shortcuts: tap <kbd>Left Ctrl</kbd> once.

**Not yet tested on a real Windows PC**

- Real, USB and Bluetooth microphones, and Windows microphone permissions.
- True recognition speed on bare metal and GPU acceleration.
- Real keyboards, the German layout and <kbd>AltGr</kbd>.
- Whether Windows also makes up a <kbd>Left Ctrl</kbd> press at the first <kbd>Right Ctrl</kbd> hold after a cold start, as it did in the virtualized trial, and keeps it held afterwards.
- Windows Home, managed/corporate PCs, multi-monitor setups, HiDPI scaling, sleep and closing the lid.

## macOS

Whisptastic has an experimental macOS installer for **Apple silicon Macs (M1 or newer)**, checked only on GitHub's hosted Macs (macOS 26) and never on a real Mac. Intel Macs are not supported (`install-macos.sh` stops before running Homebrew because Homebrew no longer ships prebuilt GTK 4 packages for Intel).

Requires [Homebrew](https://brew.sh) and the Xcode command line tools (`xcode-select --install`). Install from a clone of the repository:

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install-macos.sh
```

`./install-macos.sh --check` reports what is missing without changing anything; `./install-macos.sh --uninstall` removes the installed files, launchers, extensions, engine and models (settings in `~/.config/whisptastic` stay).

On the first recording macOS asks whether your terminal may use the microphone. The dictation key is <kbd>Control</kbd>+<kbd>Option</kbd>+<kbd>V</kbd> (in Terminal, turn on Settings > Profiles > Keyboard > "Use Option as Meta key"). Recognition runs on the CPU without Metal, and the macOS sandbox, temporary storage and clipboard (`sandbox-exec`, private temp folder on disk, plain `pbcopy`) are weaker than on Linux; single-key Right Ctrl and shell integration are not available. Full details: [mac/README.md](../mac/README.md).

## One command

For Linux and WSL2 (on macOS, use [`./install-macos.sh`](#macos)):

```sh
curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash
```

`get-whisptastic.sh` belongs to one release: it names that release's version, size and SHA-256, refuses root and a
newer installed version, unpacks into a private folder under `~/.cache/whisptastic` that it removes afterwards, never
looks at the folder you typed the command in, and runs `install.sh`. A download cut off halfway runs nothing. Options of
`install.sh` pass after `bash -s --`, for example `... | bash -s -- --shell-integration`. To check provenance and read
it first (the provenance check needs the GitHub CLI `gh`):

```sh
curl -fsSLO https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh &&
gh attestation verify get-whisptastic.sh --repo TwinChoice/whisptastic &&
less get-whisptastic.sh &&
bash get-whisptastic.sh
```

`whisptastic --version` shows the installed version and commit.

## From source

Needs `git`. Update in the same folder with `git pull && ./install.sh`; `./install.sh --self-test` runs the unit tests.

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install.sh
```

## install.sh

Prerequisites for the first install: `git`, system Python 3.12 or newer (`/usr/bin/python3`; Debian 12 and Ubuntu 22.04
are too old), C++ build tools, internet access for the first fetch, the `whisper.cpp` **v1.9.5** compile step, and about **416 MB** for the default model (`parakeet-compact`).

The filesystem containing `~/.local/share/whisptastic/models` must support Linux read leases. They keep other programs
from writing to a model while the installer verifies and installs it. If leases are unavailable, use a local filesystem
with leases enabled and run the installer again.

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install.sh
```

That is the whole installation. `./install.sh` also repairs it and is safe to run again; it exits non-zero on conflicts
or if the window does not open. The commands below are for single tasks, so run only the one you need.
Either way of installing leaves a copy of the installer at `~/.local/share/whisptastic/install.sh`. Only `--self-test`
needs the cloned folder:

```sh
./install.sh --self-test                                        # unit tests of this folder, installs nothing
~/.local/share/whisptastic/install.sh --check                   # report only, changes nothing (distinguishes fresh install from incomplete/broken; exit 1 until ready)
~/.local/share/whisptastic/install.sh --list-models             # model catalog and what is installed
~/.local/share/whisptastic/install.sh --model whisper-turbo     # download another catalog model
~/.local/share/whisptastic/install.sh --shell-integration       # optional: plain claude, codex, ... start with dictation (see Shell integration)
~/.local/share/whisptastic/install.sh --no-shell-integration    # takes that out again
```

What it does:

1. Checks required system packages (on a terminal it shows the install command and runs it after your yes) and diagnoses Wayland, PipeWire, bubblewrap user namespaces (with the same sandbox flags Whisptastic uses; on Ubuntu 24.04, if AppArmor blocks them and `/etc/apparmor.d/bwrap-userns-restrict` is not yet in place, it explains that loading `bwrap-userns-restrict` applies to all `/usr/bin/bwrap` callers, offers to install a local copy with `mediate_deleted` added so Flatpak apps can still save files and settings (LP #2072811; the copy will not receive Ubuntu's updates automatically), shows the install/load commands and the undo command `sudo apparmor_parser -R /etc/apparmor.d/bwrap-userns-restrict && sudo rm /etc/apparmor.d/bwrap-userns-restrict`, and runs it only after your yes, without disabling AppArmor protection system-wide; if the file already exists, it leaves it untouched and only offers to reload it, warning if `mediate_deleted` is missing; newer releases such as Ubuntu 26.04 ship the profile in `/etc/apparmor.d/`) and whether
   `~/.local/bin` is on `PATH` (showing the launcher path if not). Optional packages appear as `info`.
2. Checks free space for the models to download and checks all target paths and file ownership conflicts before copying
   anything (a lock on your home folder prevents two concurrent installs from colliding). Symlinks and foreign files
   whose content is not proven to be Whisptastic's own (via `~/.local/share/whisptastic/.install-manifest.sha256` or
   known shipped versions) are never deleted or overwritten.
3. Clones whisper.cpp **v1.9.5** into Whisptastic's own versioned engine directory
   (`~/.local/share/whisptastic/engine/whisper.cpp-v1.9.5-d1be6fde11ac`, retrying transient network drops and aborting
   stalled connections), verifies the commit and clean checkout, builds CPU (`build/`) and optional AMD Vulkan
   (`build-vulkan/`), records binary checksums, and switches `~/.local/share/whisptastic/engine/current` only after the
   build succeeds. `~/.local/src/whisper.cpp` is never modified or deleted.
4. Downloads the default model into an empty folder under `~/.local/share/whisptastic/models/` (with stall timeouts,
   automatic retries and byte-range resume), checks exact size and SHA256 against `models.json` and only then moves it
   read-only into place (reusing an existing SHA256-verified copy from `~/.local/src/whisper.cpp/models/` without
   modifying it if present). A wrong checksum discards the download and stops the script.
   When the engine has to be built, this download already starts in step 3, once the commit is verified, and step 4
   waits for the rest. If a connection drops, the build fails, you press <kbd>Ctrl+C</kbd> or the installer is killed,
   run the installer again to resume. It saves partial downloads in `~/.local/state/whisptastic/partial/` or, on a
   separate model disk, in `models/.partial/`. After a forced stop or a change in permissions, the bytes may still be
   in `models/.download.*`. If setup reports a permissions problem, restore write access to the named folder and
   rerun the installer. A resumed download that fails its checksum starts over once from byte zero.
5. Writes the program to `~/.local/share/whisptastic/releases/<version>/`, compiles the Python modules there, so that no
   start has to, and only then points `~/.local/share/whisptastic/current` at that folder in one step. The familiar paths
   in `~/.local/share/whisptastic/` are links through `current` (`VERSION` stays a plain file). An update never changes a
   release folder in place; the release before the current one is kept, older ones are removed. An earlier install with
   its files directly in the program folder moves to this layout on its next update (differing files of a pre-manifest
   install are backed up into `~/.local/share/whisptastic/.bak.<timestamp>/`). That first move is not one step: if it is
   killed or loses power, run the install command again from a fresh copy. Settings and your dictionary stay in
   `~/.config/whisptastic/`, outside all of this. Python checks each compiled module against its source. After an upgrade of the system Python, run the install command
   again; until then every start compiles them itself.
6. Installs `whisptastic`, `whisptastic-agent`, `codex-voice`, `opencode-voice`, `aider-voice`, `agy-voice`, `pi-voice`, `omp-voice` and `grok-voice` to
   `~/.local/bin/`, plus icon and menu entry, and removes old `herdr-voice` files only if proven to be Whisptastic's
   own.
7. Writes the Pi and OMP extensions if `~/.pi/agent` or `~/.omp/agent` already exists. If you install or start Pi or OMP
   later, run `~/.local/share/whisptastic/install.sh` again, then `/reload` in Pi or restart OMP. With `--shell-integration` it also hooks
   Whisptastic into your shells, see [Shell integration](#shell-integration).
8. Opens the installed window from the menu entry's own command and through the terminal relay with a simulated Right
   Ctrl. It opens no microphone and writes no text. If it does not open, every file this run replaced is put back byte
   for byte, and the run exits 1 with the reason and the log `~/.local/state/whisptastic/open.log`; <kbd>Ctrl+C</kbd> from stage 5
   on does the same until the window has opened; after that the new version stays. A first install keeps its files and says it is not working. Over SSH or without a desktop it says
   that it was not opened. An open Whisptastic window has to be closed first, except a window whose text is finished,
   such as the preview: it stays open and keeps running the old version.
   On a terminal it then asks you to press <kbd>Right Ctrl</kbd>, then <kbd>Ctrl+Space</kbd> (or your configured extra key), then <kbd>Ctrl+Alt+V</kbd> (<kbd>Enter</kbd> skips). If a key does not arrive, the new version stays and the last line names the first key that arrived. On an update without a saved key, one line names <kbd>Ctrl+Space</kbd> and says that **Settings › Dictation key** brings <kbd>Meta+Space</kbd> back. The installer prints one line per passed stage (full output and summary appear on a fault, an open step, or with `--check`), and highlights keys as bold reversed blocks (or `[square brackets]` without colour). Once, it asks whether plain `claude` and `codex` should start with dictation ([Shell integration](#shell-integration)); `--no-shell-integration` answers that question too.

The last lines name version and commit, say what was proven, list removed commands with their replacement, and remind
you that running agents keep the old version until you quit them, open a new terminal or Herdr pane (or type
`exec bash` in an old bash one) and start them again.

Without a coding tool, start `whisptastic` (or `~/.local/bin/whisptastic` if `~/.local/bin` is not on `PATH`) or open
**Whisptastic** from the app menu, dictate, and click **Copy all**.

It never edits your agent or terminal config, and your shell's startup files only when you ask for it with
`--shell-integration`. The only exception: it removes the Herdr key binding that versions before 1.10.0 added, with a
backup next to the config. Optional extras are listed as `info` and never fail the install.

Do not copy models from another machine. Let `install.sh` download and verify them. See [Security](security.md) for the
sandbox and storage details.

## Per agent

<table>
  <tr>
    <td width="50%" align="center">
      <img alt="Claude Code integration: whisptastic-agent claude in Konsole with dictated draft waiting in the input field" src="assets/integrations/claude-code.png" width="100%"><br>
      <b>Claude Code</b><br><sub><code>whisptastic-agent claude</code> · Ctrl+G external editor</sub>
    </td>
    <td width="50%" align="center">
      <img alt="Codex integration: codex-voice with Whisptastic handover overlay and synthetic draft in input field" src="assets/integrations/codex.png" width="100%"><br>
      <b>Codex</b><br><sub><code>codex-voice</code> · Ctrl+G external editor</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img alt="OpenCode integration: opencode-voice with local Ollama model, Whisptastic overlay, and synthetic draft" src="assets/integrations/opencode.png" width="100%"><br>
      <b>OpenCode</b><br><sub><code>opencode-voice</code> · Ctrl+Alt+G external editor</sub>
    </td>
    <td width="50%" align="center">
      <img alt="Aider integration: aider-voice with Whisptastic handover overlay and synthetic draft in input field" src="assets/integrations/aider.png" width="100%"><br>
      <b>Aider</b><br><sub><code>aider-voice</code> · Ctrl+X Ctrl+E external editor</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img alt="Pi integration: /voice extension inserting synthetic draft via setEditorText with Whisptastic mini overlay" src="assets/integrations/pi.png" width="100%"><br>
      <b>Pi</b><br><sub><code>/voice</code> or shortcut · <code>setEditorText()</code></sub>
    </td>
    <td width="50%" align="center">
      <img alt="OMP integration: /voice-local extension inserting synthetic draft via setEditorText with Whisptastic mini overlay" src="assets/integrations/omp.png" width="100%"><br>
      <b>OMP</b><br><sub><code>/voice-local</code> or shortcut · <code>setEditorText()</code></sub>
    </td>
  </tr>
</table>

<p align="center">
  <sub>Real Whisptastic GTK 4 overlays shown over illustrative terminal sessions with synthetic drafts waiting before <kbd>Enter</kbd>. Documented tested versions: Claude Code 2.1.341, codex-cli 0.177.3, OpenCode 2.4.0, aider 0.86.2, Pi 1.8.0, OMP 19.1.1.</sub>
</p>

### Shell integration

Optional. With it, plain `claude`, `codex`, `opencode`, `aider` and `agy` start with dictation, the way
`whisptastic-agent claude`, `codex-voice`, `opencode-voice`, `aider-voice` and `agy-voice` do. Pi and OMP need nothing
of it: their extensions bring dictation already. Plain `grok` stays without dictation, because `grok-voice` starts it in
another screen mode (see [Grok Build](#grok-build)).

```sh
~/.local/share/whisptastic/install.sh --shell-integration     # on, in shells opened from now on
~/.local/share/whisptastic/install.sh --no-shell-integration  # off again
```

`--shell-integration` adds a marked block (from `# >>> whisptastic >>>` to `# <<< whisptastic <<<`) to the end of
`~/.bashrc` and `~/.zshrc` (`$ZDOTDIR/.zshrc` if set) when the file exists or belongs to your login shell, and writes
`~/.config/fish/conf.d/whisptastic.fish` when fish is installed or set up. Before it changes a startup file it saves a
copy next to it (`~/.bashrc.before-whisptastic.<timestamp>`), and nothing outside the block changes. The block loads
`~/.local/share/whisptastic/shell-init.sh` (fish: `shell-init.fish`), which turns the five commands into shell functions
in interactive shells. The programs themselves, in `~/.local/bin` or elsewhere, stay as they are. Later runs of
the installer keep the integration and refresh it, `~/.local/share/whisptastic/install.sh --check` reports it. `--no-shell-integration` takes
the block and the fish file out again. A fish file you changed stays, with a note.

It works in terminals and Herdr panes opened afterwards. In a shell that is already open, run `exec bash`, `exec zsh` or
`exec fish`.

A command goes straight to the program, without dictation, when

- its input or output is not a terminal (`claude -p "..." | less`, scripts, programs that start an agent themselves),
- it contains `--version`, `-v`, `--help`, `-h`, `-p` or `--print` (before a `--`),
- its first argument is `exec`, `update`, `login`, `logout`, `mcp`, `plugin`, `plugins`, `acp`, `server`, `usage`,
  `features`, `models`, `conversations`, `run` or `serve`,
- `WHISPTASTIC_NO_RELAY=1` is set, or the shell already runs inside a dictation session.

`command claude` skips the function once, `export WHISPTASTIC_NO_RELAY=1` for the whole shell. The flags count for every
agent, so `codex -p <profile>` and `aider -v` start without dictation: use `codex-voice -p <profile>` and
`aider-voice -v` for those. A shell function of your own with one of the five names stays and is not wrapped.

Where a launcher cannot run the relay, it prints one line that says why and starts the program without dictation:
`$XDG_RUNTIME_DIR` is not a private (0700) tmpfs folder of yours, or, for `opencode`, `aider` and `agy`, your home
folder path holds characters an editor command would have to quote, such as a space. Letters without accents, digits
and `. _ / + - @ : ,` are fine. `codex-voice` only checks that `$XDG_RUNTIME_DIR` holds an absolute path. For `opencode`,
OpenCode 1.x is also started without dictation with a short notice that version 2 is needed.

Plain `herdr` becomes a function too: a call that shows Herdr in this terminal (no arguments, `--session`, `--remote`,
`--remote-keybindings`, `--handoff`, `session attach`) starts as `whisptastic-agent herdr`, so [<kbd>Right Ctrl</kbd>](#right-ctrl-in-the-terminal) reaches its panes.
Its other commands go straight to Herdr, and so does every call with `WHISPTASTIC_NO_RELAY=1`.

Herdr still recognizes the agent in its pane, and `herdr agent start` works: the function names the agent for Herdr
(`HERDR_AGENT`), which otherwise sees only the relay in front of it. Herdr does not know Aider.

### Claude Code

The launcher was called `claude-voice` before. `install.sh` removes an old `claude-voice` from `~/.local/bin` when it
is Whisptastic's own file (install manifest or known checksum) and keeps a file you changed, with a note. Sessions that
were started with `claude-voice` keep working until you restart them: an old `claude-editor` in
`~/.local/share/whisptastic/` becomes a forwarder to `agent-editor` when it is Whisptastic's own; one you changed stays
as it is, with a note.

Start Claude with `whisptastic-agent claude` instead of `claude`, or plain `claude` with the
[shell integration](#shell-integration). All arguments pass through (`whisptastic-agent claude --resume`).
Then press <kbd>Ctrl+Space</kbd> (reserve <kbd>Ctrl+Alt+V</kbd>; check with `whisptastic --key-test`,
see [Dictation key](#dictation-key)) in the input field. The conversation stays on screen while you dictate, in classic
and fullscreen mode (`"tui"`), including inside tmux, zellij, screen or Herdr.

How it works: `whisptastic-agent claude` starts Claude behind a small terminal relay (`relay.py`). Every key and every byte of
output passes through unchanged, only the dictation keys are taken out. When the text is ready, the relay presses <kbd>Ctrl+G</kbd>, Claude's
own key for its external editor, and Whisptastic's editor (`$VISUAL`) appends the text to your draft. It never types
text and never presses <kbd>Enter</kbd>.

<kbd>Ctrl+G</kbd> keeps its normal meaning: it opens the editor you had in `$VISUAL` or `$EDITOR` before (`nano` if none was
set). <kbd>Ctrl+Z</kbd>, resizing and the exit status work as without the relay.

### Codex

Start Codex with `codex-voice` instead of `codex` (or plain `codex` with the [shell integration](#shell-integration)).
All arguments pass through. Press <kbd>Ctrl+Space</kbd> (reserve <kbd>Ctrl+Alt+V</kbd>) in
the input field.
It works like Claude Code (relay, <kbd>Ctrl+G</kbd> stays Codex' normal editor key). Tested with codex-cli 0.177.3. Codex writes
its draft file in `<project>/.codex/editor/` on disk; 0.165.x uses `$CODEX_HOME/editor/` (default `~/.codex/editor/`). A crash can leave it behind; see [security.md](security.md).

### OpenCode

Start OpenCode with `opencode-voice` instead of `opencode` (or plain `opencode` with the
[shell integration](#shell-integration)). All arguments pass through. Press <kbd>Ctrl+Space</kbd> (reserve
<kbd>Ctrl+Alt+V</kbd>) in the input field. Requires OpenCode 2 or newer (tested with OpenCode 2.4.0); OpenCode 1.x
starts without dictation with a short notice that version 2 is needed (also with the optional shell integration).

For this session only, `opencode-voice` adds one key for OpenCode's external editor, <kbd>Ctrl+Alt+G</kbd>, next to yours
(default <kbd>Ctrl+X</kbd> <kbd>E</kbd>). It passes it in `OPENCODE_CLI_CONFIG_CONTENT`, your config files stay unchanged. The relay presses
<kbd>Ctrl+Alt+G</kbd>, your own key keeps opening the editor you had in `$VISUAL` or `$EDITOR`.

OpenCode runs with a private server (`--standalone`) that ends with the session. Its background service would outlive
the session and keep the session's private folder and relay. To connect to a server yourself, pass `--server URL`.

While a dialog is open (command list, permission question, model choice), OpenCode ignores the editor key. You get a
message, the text waits, and the next dictation key offers it again instead of starting a new recording.

### Aider

Start Aider with `aider-voice` instead of `aider` (or plain `aider` with the [shell integration](#shell-integration)).
All arguments pass through (`aider-voice --model <model>`).
Press <kbd>Ctrl+Space</kbd> (reserve <kbd>Ctrl+Alt+V</kbd>) in the input field. Tested with aider 0.86.2.

The relay presses <kbd>Ctrl+X</kbd> <kbd>Ctrl+E</kbd>, Aider's own key for its external editor. The same key, pressed by you, opens the
editor you had in `$VISUAL` or `$EDITOR`. While Aider answers, runs a command (`/run`, `/test`, a lint) or asks a yes/no
question, the text waits and goes into the draft as soon as Aider shows its prompt again. After 10 minutes it stops
waiting, the next dictation key offers the text again.

Behind the relay, <kbd>Ctrl+Space</kbd> opens Whisptastic instead of typing a plain space in Aider. Aider does not turn on the kitty keyboard protocol, so a key like <kbd>Meta+Space</kbd> reaches it only in Konsole. Check with `whisptastic --key-test`; <kbd>Ctrl+Alt+V</kbd> is the reserve (`xterm` needs `metaSendsEscape: true`).

### Antigravity CLI

Start Antigravity CLI with `agy-voice` instead of `agy` (or plain `agy` with the
[shell integration](#shell-integration)). All arguments pass through. Press <kbd>Ctrl+Space</kbd> (reserve
<kbd>Ctrl+Alt+V</kbd>) in the input field. The relay presses <kbd>Ctrl+G</kbd>, Antigravity's own key for its external editor
(`$VISUAL`), and `draft-editor` appends the dictation to the draft file in the session's private `$TMPDIR`. <kbd>Ctrl+G</kbd>
pressed by you keeps opening your normal editor.

### Grok Build

Start Grok Build with `grok-voice` instead of `grok`. All arguments pass through. Press <kbd>Ctrl+Space</kbd> (reserve
<kbd>Ctrl+Alt+V</kbd>) in the input field. The relay presses <kbd>Ctrl+G</kbd>, Grok's own key for its external editor, and
`draft-editor` appends the dictation to the draft. <kbd>Ctrl+G</kbd> pressed by you keeps opening your normal editor.

Grok has this key only in its minimal mode, so `grok-voice` adds `--minimal`: the conversation runs in the normal
terminal window instead of Grok's full screen. This applies to that session only, a plain `grok` opens as before. With
`--fullscreen`, `grok-voice` says so and starts Grok without dictation. Tested with Grok Build 2.0.31 on Linux.

Grok Build also replaces the Cursor CLI. The older Cursor CLI itself (`cursor-agent`) is not supported yet: it shows its
input field only after signing in, so a dictation into it has not been tested.

OpenCode, Aider, Antigravity CLI, Grok Build, Pi (via `pi-voice`) and OMP (via `omp-voice`) write their draft into `$TMPDIR`. `opencode-voice`,
`aider-voice`, `agy-voice`, `pi-voice`, `omp-voice` and `grok-voice` point it at a private folder in memory (`$XDG_RUNTIME_DIR`, 0700) that is
removed when the session ends. Programs the agent runs use it as well. While one of them keeps running and holds the
folder's lock, the folder stays, and a later start of the same agent removes it.

### Local models

Whisptastic writes only the draft. Which model answers is set in the agent. OpenCode and Aider can also work with a
model on your own machine, for example through [Ollama](https://ollama.com), so the text stays local too. How to set
that up is in the agent's own docs ([OpenCode](https://opencode.ai/docs/models/),
[Aider](https://aider.chat/docs/llms/ollama.html)). Whisptastic does not test local models regularly: they need strong
hardware, and their speed and quality depend on it. Check in the agent which model is active before you send, a cloud
model sends your text out. The agents themselves may still go online, for example to check for updates.

### Pi and OMP

`install.sh` writes `~/.pi/agent/extensions/whisptastic.ts` and `~/.omp/agent/extensions/whisptastic.ts` when
`~/.pi/agent` or `~/.omp/agent` already exists. If you install or start Pi or OMP for the first time afterwards, run
`~/.local/share/whisptastic/install.sh` again. Then type `/reload` in Pi or restart OMP.

- Pi: `/voice` in an idle chat, or one of the dictation keys. When Pi runs without its extension (for example with
  `--no-extensions`), start it with `pi-voice` instead of `pi`: the terminal relay then hands dictations over through
  Pi's own external editor (<kbd>Ctrl+G</kbd>, tested with Pi 1.8.0).
- OMP: `/voice-local` in an idle chat, or one of the dictation keys. Start it with `omp-voice` instead of `omp` to use
  <kbd>Right Ctrl</kbd> alone as well: the terminal relay then hands dictations over through OMP's own external editor
  (<kbd>Ctrl+G</kbd>, tested with OMP 19.1.1).

After you finish dictating, the Whisptastic window closes immediately; the extension then checks that the session and
editor have not changed (if they did, it keeps the text and the next use of dictation inserts it), inserts the draft
without sending it, and shows a confirmation in the chat.

Pi and OMP read the keys when they start: after changing the key in the settings, `/reload` Pi and restart OMP. They see
<kbd>Ctrl+Space</kbd> and <kbd>Ctrl+Alt+V</kbd> everywhere, and <kbd>Meta+Space</kbd> only in terminals with the kitty keyboard protocol (Konsole has it, tested with Pi 1.8.0. WezTerm needs
`config.enable_kitty_keyboard = true` in `wezterm.lua`).

Both commands take an optional language for Whisper models: `/voice de`, `/voice en` or `/voice auto`. Without one,
Whisper detects the language itself, everywhere (the terminal agents, the key and the standalone window). Parakeet always
detects it itself.

### Without an agent

App menu › **Whisptastic**, or `whisptastic` in a terminal. The text shows up in a preview. The copy button puts it on
the clipboard, and the window closes 45 s later. <kbd>Ctrl+C</kbd> copies the selection, or everything when nothing is selected.
After a copied part the window stays open with the whole text. After everything it closes, as with the button.

The copy stays in the clipboard until you copy something else or log out, also when you close the window yourself. For
that Whisptastic keeps running without a window and without the microphone, and ends by itself as soon as something else
is copied. If you started it in a terminal, the command ends only then. <kbd>Ctrl+C</kbd> there or closing the terminal removes the
copy. Plasma before 6.2 and other clipboard managers can still keep the text in their history and on disk; the
[security notes](security.md#accepted-residual-risks) say how to remove it.

After 5 minutes without a copy the window hides the text, in case nobody is at the screen. **Show text** brings it back.
The text is kept in memory only and is gone when you close the window (<kbd>Esc</kbd> or ×) or log out. You can start another
dictation while a preview is open.

## Dictation key

Three keys open Whisptastic:

- <kbd>Ctrl+Space</kbd> (preset extra key, two neighbouring keys; check with `whisptastic --key-test`). It works out of the box in GNOME Terminal, Konsole, WezTerm, unconfigured `xterm`, `tmux`, and Herdr, and over SSH. While an editor you opened from the agent is running, <kbd>Ctrl+Space</kbd> goes to that editor and <kbd>Ctrl+Alt+V</kbd> still opens Whisptastic. Change the extra key under **Settings › Dictation key**: click and press the new key, <kbd>Backspace</kbd> for none, <kbd>Esc</kbd> cancels. You can pick <kbd>Meta+Space</kbd> or another key there; agents started with a `*-voice` launcher use a new key at once.
- <kbd>Ctrl+Alt+V</kbd> (reserve shortcut). It has no default meaning in GNOME, KDE Plasma
  (Klipper uses <kbd>Meta+V</kbd>), Xfce, Cinnamon, the common terminals or tmux, screen and zellij, and it also works over SSH
  (`xterm` needs `metaSendsEscape: true`; over SSH or in `tmux`, <kbd>Esc</kbd> followed at once by <kbd>Ctrl+V</kbd> can arrive as the same bytes).
- <kbd>Right Ctrl</kbd> alone, in terminals with the kitty keyboard protocol and, with the [Right Ctrl
  service](#right-ctrl-service), in the others: a tap records hands-free, a hold records until you let go. See [Right
  Ctrl in the terminal](#right-ctrl-in-the-terminal).

If you pick a key such as <kbd>Meta+Space</kbd> in Settings, it only reaches the agent if the desktop does not take it and the terminal reports it. Settings warn when the
desktop already uses a key (GNOME switches the input source with <kbd>Super+Space</kbd> by default, KDE starts KRunner with
<kbd>Alt+Space</kbd> or can open its search with <kbd>Meta+Space</kbd>). Konsole reports <kbd>Meta+Space</kbd> as `C-x @ s` and Space, terminals with the kitty keyboard protocol as `CSI 32;9u`
once the agent turns the protocol on; the relay understands both.

**Check your terminal:** run `whisptastic --key-test` in the terminal you dictate in and press the key. It checks your configured extra key first and then <kbd>Right Ctrl</kbd> alone with its release, highlights keys in bold reversed blocks (or `[square brackets]` without colour), and if nothing arrives for <kbd>Ctrl+Space</kbd> names an input method such as Fcitx 5 as a possible cause. The `*-voice` launchers also
send one desktop notification per terminal that answers the agent without the kitty keyboard protocol when a key needs it. Inside
multiplexers that answer for themselves (Herdr, zellij) and in Konsole with the protocol switched off in the profile,
that notice cannot see the terminal around them, the key test can.
The key test only sees the shell it runs in: it cannot tell whether another pane was started through a launcher.

| <kbd>Ctrl+Space</kbd> | Terminals and multiplexers |
| --- | --- |
| tested and working | GNOME Terminal, Konsole, WezTerm, unconfigured xterm, tmux, Herdr |
| blocked by default when active | Fcitx 5 (takes <kbd>Ctrl+Space</kbd> to switch input method; use <kbd>Ctrl+Alt+V</kbd> or pick another key in Settings) |

Keys the terminal needs itself are refused in Settings: keys without <kbd>Ctrl</kbd>, <kbd>Alt</kbd> or <kbd>Meta</kbd>, <kbd>Ctrl+C</kbd>, <kbd>Ctrl+D</kbd>, <kbd>Ctrl+Z</kbd>, <kbd>Ctrl+S</kbd>, <kbd>Ctrl+Q</kbd>, <kbd>Ctrl+X</kbd>,
<kbd>Ctrl+G</kbd> and <kbd>Ctrl+I</kbd>, <kbd>Ctrl+J</kbd>, <kbd>Ctrl+M</kbd>, <kbd>Ctrl+H</kbd> (the same bytes as <kbd>Tab</kbd>, <kbd>Enter</kbd> and <kbd>Backspace</kbd>). Also keys that legacy terminals
send as one of these: <kbd>Ctrl+Shift</kbd> with those letters (<kbd>Ctrl+Shift+D</kbd> arrives as <kbd>Ctrl+D</kbd>), <kbd>Ctrl+Alt</kbd> with them (over SSH
the same bytes as <kbd>Esc</kbd> and then the key) and <kbd>Ctrl+Alt+I</kbd>, <kbd>J</kbd>, <kbd>M</kbd>, <kbd>H</kbd> (<kbd>Alt+Tab</kbd>, <kbd>Alt+Enter</kbd>, <kbd>Alt+Backspace</kbd>).

### Right Ctrl in the terminal

In an agent started with a launcher (`whisptastic-agent claude`, `codex-voice`, `opencode-voice`, `agy-voice`,
`pi-voice`, `omp-voice`, `grok-voice`, with the service also `aider-voice`), <kbd>Right Ctrl</kbd> alone starts a dictation, as it does in the Whisptastic
window:

- **Tap** (shorter than 250 ms): Whisptastic opens and records hands-free at once. The next <kbd>Right Ctrl</kbd> tap finishes and
  transcribes, in the window or, while the terminal still has the keyboard, in the terminal. A double tap counts as one tap.
- **Hold** (250 ms or longer): Whisptastic records until you let go, then transcribes once.
- <kbd>Right Ctrl</kbd> together with another key (<kbd>Right Ctrl+C</kbd>, <kbd>Right Ctrl+R</kbd>) stays a shortcut and reaches the agent unchanged.
- <kbd>Esc</kbd>, another key during a hold, or switching away from the window pauses without transcribing, so the microphone
  never stays open unseen. The text arrives as a draft, as with the other keys; nothing is sent by itself.
- Settings › Right Ctrl dictation switches it off in the window and in the terminal. Running agents follow the setting
  at once.

A single modifier key only reaches programs when the terminal reports it, which terminals with the kitty keyboard
protocol do on request. Once the terminal has answered the agent's own protocol question, the relay asks the terminal
for key events, all keys as escape codes and their text (protocol flags 2, 8 and 16) on top of the agent's flags, and
translates every other key back to what the agent asked for. Typing, umlauts, shortcuts, <kbd>Enter</kbd> and paste reach the
agent as before. On exit and on <kbd>Ctrl+Z</kbd> the terminal gets the agent's own flags back.

| <kbd>Right Ctrl</kbd> alone | Terminals and multiplexers |
| --- | --- |
| reports by itself | Konsole 26.12, WezTerm (with `config.enable_kitty_keyboard = true`), kitty 0.47.1 and 0.32.2, foot 1.27.0, Ghostty 1.4.0, VS Code 1.151.1 integrated terminal; Herdr 0.9.5 when Whisptastic starts Herdr (below) |
| needs the [Right Ctrl service](#right-ctrl-service) | GNOME Terminal 3.60, Ptyxis 50.1, GNOME Console 50.0, Xfce Terminal 1.2.0, Tilix 1.9.6, Terminator 2.1.5, Alacritty 0.17.0 (needs one key press or focus change before the first <kbd>Right Ctrl</kbd>), COSMIC Terminal 1.12.0 (needs one key press or focus change before the first <kbd>Right Ctrl</kbd>), xterm 411, tmux 3.8 (`set -g focus-events on` in `~/.tmux.conf`), and Aider in any terminal because it never asks for the protocol |
| does not support it | GNU screen 5.0.1, zellij 0.46.1 (focus reporting is unreliable, so the service stays off), Herdr 0.9.5 started on its own, and the service terminals over SSH — use <kbd>Ctrl+Space</kbd> or <kbd>Ctrl+Alt+V</kbd> there |

**In Herdr**, let Whisptastic start it: `herdr` with the [shell integration](#shell-integration), or `whisptastic-agent
herdr` (arguments pass through). A small relay around Herdr turns <kbd>Right Ctrl</kbd> into F25, which Herdr passes on, and the
dictation relay of the agent in the pane reads it as <kbd>Right Ctrl</kbd>. It sends F25 once <kbd>Right Ctrl</kbd> was tapped or held for 250
ms; <kbd>Right Ctrl</kbd> with another key reaches Herdr as that key only. Every other byte goes through unchanged. A Herdr window
that is already open keeps dropping the key: close it and start `herdr` again, the panes and their programs keep
running. Agents in the panes need their own relay as everywhere, so restart those that were started without it. A
program in a pane without a relay gets F25 for a tap or a hold of <kbd>Right Ctrl</kbd>; a shell shows it as `;5~`.

#### Right Ctrl service

GNOME Terminal and many others never report a modifier key pressed alone, and no setting changes that. For them there is
an optional system service that reads the key from the keyboard itself:

```sh
sudo ~/.local/share/whisptastic/right-ctrl-service install   # also brings it up to date
~/.local/share/whisptastic/right-ctrl-service status
sudo ~/.local/share/whisptastic/right-ctrl-service remove
```

It needs administrator rights, because Linux closes the keyboards to normal programs. `install.sh` never installs it and
only says whether it is there and up to date. Agents started afterwards use it.

- It tells the relay three things: <kbd>Right Ctrl</kbd> was pressed alone, another key followed while it was held (not which), and
  <kbd>Right Ctrl</kbd> was let go. It has no network, no access to your home folder and writes no files; see
  [security.md](security.md#what-stays-where).
- The relay normally connects for a focused terminal and only for the active local user. A hold can keep it connected after focus changes. A status check can also open the keyboards; they close 2 seconds after the last connection ends.
- An agent that hears <kbd>Right Ctrl</kbd> from its terminal (Konsole, WezTerm) goes on like that and never uses the service.
- tmux says which window has the focus only with this line in `~/.tmux.conf`: `set -g focus-events on`. In tmux, and in
  a terminal that reports only changes of the focus, <kbd>Right Ctrl</kbd> works from the first key you typed in the agent.
- It sees the key you press, not what your desktop makes of it: a <kbd>Right Ctrl</kbd> you use as Compose still counts as
  <kbd>Right Ctrl</kbd>, and another key remapped to <kbd>Right Ctrl</kbd> does not.
- Over SSH it is not used: it would read the keyboard of the other computer.

Where neither works, <kbd>Ctrl+Space</kbd> and <kbd>Ctrl+Alt+V</kbd> work as before. `whisptastic --key-test` checks the extra dictation key
first and then <kbd>Right Ctrl</kbd> alone with its release. If the relay is killed with `kill -9`, the terminal keeps sending
every key as an escape code until `reset` or a new window.

## Dictionary

<p align="center">
  <picture>
      <source media="(prefers-color-scheme: light)" srcset="screenshots/dictionary-en-light.png">
      <img alt="Whisptastic personal dictionary window with custom word replacements and Whisper hints" src="screenshots/dictionary-en-dark.png" width="430">
  </picture>
</p>

Settings › Dictionary › Edit, or the file `~/.config/whisptastic/dictionary.txt` in any editor. One entry per line:

```text
# comments start with #
Codex
Codecs -> Codex
open ai -> OpenAI
at sign -> @
```

- A word alone is a spelling hint for Whisper models. Parakeet has no hints, it only uses replacements.
- `heard -> Word` replaces what was heard after recognition, with every model. Whole words only, upper and lower case
  do not matter (the word is written exactly as entered), longer phrases first, and a result is never replaced again.
- Spoken symbols are built in, as in macOS and Dragon dictation: "slash", "forward slash" or "Schrägstrich" write `/`,
  "backslash" or "umgekehrter Schrägstrich" write `\`, "percent sign" or "Prozentzeichen" write `%`. "Percent" alone
  stays a word. Settings › Spoken symbols switches them off; they work with every model, and an own entry for the same words wins.
- The written side may differ only in capitals (`opencode -> OpenCode`) or be symbols only (`at sign -> @`). A slash
  joins the words next to it like a path: "src slash main" becomes `src/main`. Other symbols keep their spaces, and
  so does a slash next to a comma or other punctuation. Text that starts with `/`, `!` or `#` still gets
  `Dictation: ` in front, see [usage](usage.md). A word alone needs a letter or digit.
- At most 500 entries, 100 characters per side, 64 KiB. Lines that do not fit are ignored and shown in the settings.
- The hint is cut to 500 characters, Whisper ignores more. A take with almost no sound gets no hint, so Whisper cannot
  write the word list out instead of what you said.

## Update

Run the install command again, or from source:

```sh
cd whisptastic &&
git pull &&
./install.sh
```

If you cloned the repository before the owner rename, point your remote at the new address first:
`git remote set-url origin https://github.com/TwinChoice/whisptastic.git`.

Then `/reload` in Pi, restart OMP and the agents you started with a `*-voice` launcher or through the shell
integration. A shell integration you turned on stays on and is refreshed, shells opened afterwards use the new version.

**Coming from a version before 1.10.0**: dictation in Claude and Codex moved from <kbd>Ctrl+G</kbd> to the extra dictation key (now <kbd>Ctrl+Space</kbd>) and <kbd>Ctrl+Alt+V</kbd>. Start running
sessions again with `whisptastic-agent claude` or `codex-voice`. `install.sh` removes the Herdr key binding older versions added
(backup next to the config), it is no longer needed. The entry `"ctrl+alt+v": "chat:externalEditor"` in
`~/.claude/keybindings.json` that older instructions suggested can go as well.

**Coming from a version before 1.7.0** (installed under the old name `herdr-voice`): `install.sh` moves
`~/.config/herdr-voice/` to `~/.config/whisptastic/`, removes the old launcher and the old Pi/OMP extensions. Launcher and extensions are only removed if their content shows they
are Whisptastic's. In the old program folder, files are removed or the old editor replaced only when their path and
content match a known pre-1.7 release. Modified and unrecognized files, links and caches are left for you to inspect.
The folder is never cleaned if it is a git checkout.

## Uninstall

Only remove Whisptastic's own files (check `~/.local/share/whisptastic/.install-manifest.sha256` if you want the exact
list installed on your machine):

1. Close Whisptastic. If you turned on the [shell integration](#shell-integration), run
   `~/.local/share/whisptastic/install.sh --no-shell-integration` first (or delete the lines from `# >>> whisptastic >>>` to
   `# <<< whisptastic <<<` in `~/.bashrc` and `~/.zshrc`, and `~/.config/fish/conf.d/whisptastic.fish`). If you
   installed the [Right Ctrl service](#right-ctrl-service), run
   `sudo ~/.local/share/whisptastic/right-ctrl-service remove`.
2. Delete `~/.local/share/whisptastic/` (this holds the program, its own whisper.cpp engine under `engine/`, and its
   models under `models/`), `~/.config/whisptastic/` and `~/.local/state/whisptastic/`.
3. Delete the Whisptastic-owned launchers and entries you installed: `~/.local/bin/whisptastic`,
   `~/.local/bin/whisptastic-agent`, `~/.local/bin/codex-voice`, `~/.local/bin/opencode-voice`, `~/.local/bin/aider-voice`, `~/.local/bin/agy-voice`, `~/.local/bin/pi-voice`, `~/.local/bin/omp-voice`, `~/.local/bin/grok-voice`,
   `~/.local/share/applications/whisptastic.desktop`, `~/.local/share/icons/hicolor/scalable/apps/whisptastic.svg`,
   `~/.pi/agent/extensions/whisptastic.ts`, `~/.omp/agent/extensions/whisptastic.ts`. The copies made before the shell
   integration first changed a file stay as `~/.bashrc.before-whisptastic.*` and `~/.zshrc.before-whisptastic.*`,
   and any pre-1.10.0 Herdr key-binding backup stays as `~/.config/herdr/config.toml.before-whisptastic.*`;
   delete them once you no longer need them.
4. If you previously installed an older version that used `~/.local/src/whisper.cpp/`: check first that no other tool
   or personal files/models live there before removing anything from it.
5. If you added it for an older version: the `ctrl+alt+v` entry in `~/.claude/keybindings.json`.
6. Ubuntu 24.04, only if the installer created `/etc/apparmor.d/bwrap-userns-restrict` (it then showed an `Undo later`
   line): `sudo apparmor_parser -R /etc/apparmor.d/bwrap-userns-restrict && sudo rm /etc/apparmor.d/bwrap-userns-restrict`.
   If it only offered to reload a file that was already there, leave that file: there is nothing to undo.
   Run the same undo before you upgrade to a newer Ubuntu release, even if you keep Whisptastic, because newer releases
   ship their own file at that path. If the installer also installed the package `apparmor-profiles` (it showed that
   command), the package added further profile files to `/etc/apparmor.d/`; `sudo apt purge apparmor-profiles` removes
   them, if nothing else needs the package.
7. WSL2, only if the installer created the PipeWire bridge file:
   `rm ~/.config/pipewire/pipewire.conf.d/60-wslg-microphone.conf && systemctl --user restart pipewire wireplumber`.
8. `/reload` in Pi, restart OMP and the agents you started with a `*-voice` launcher.

On macOS, run `./install-macos.sh --uninstall` from your clone (and remove `~/.config/whisptastic/` if you want to
delete your settings too).

Messages you already sent stay in the agents' normal session history.
