# Setup

[README](../README.md) · **Setup** · [Usage](usage.md) · [Models](models.md) · [Security](security.md) · [Troubleshooting](troubleshooting.md) · [Development](development.md)

## Packages

`./install.sh --check` prints the right command for your distribution. The same lists here:

**Fedora**

```sh
sudo dnf install python3-gobject gobject-introspection gtk4 gtk4-layer-shell bubblewrap pipewire-utils util-linux curl git cmake make gcc-c++ libnotify
sudo dnf install vulkan-headers vulkan-loader-devel glslc spirv-headers-devel mesa-vulkan-drivers  # AMD GPU, optional
```

**Debian, Ubuntu**

```sh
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

**Platform and desktop:** Whisptastic requires x86-64 Linux with a Wayland session and PipeWire. No general GPU or X11
support is promised (optional GPU acceleration is built only for AMD Mesa RADV Vulkan). On KDE Plasma it floats above
the chat (`gtk4-layer-shell`, tested). Other desktops with layer-shell support, such as Sway or Hyprland, are untested.
Elsewhere, for example on GNOME, it opens as a normal window.

**Privacy:** Whisptastic records locally and does not submit the draft. The target program may store or process it. See
[Security and privacy](security.md) for what stays in memory, what touches disk and what the target tools keep.

## One command

```sh
curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash
```

`get-whisptastic.sh` belongs to one release: it names that release's version, size and SHA-256, refuses root and a
newer installed version, unpacks into a private folder under `~/.cache/whisptastic` that it removes afterwards, never
looks at the folder you typed the command in, and runs `install.sh`. A download cut off halfway runs nothing. To read
it first:

```sh
curl -fsSLO https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh &&
less get-whisptastic.sh &&
bash get-whisptastic.sh
```

`whisptastic --version` shows the installed version and commit.

## install.sh

Prerequisites for the first install: `git`, system Python (`/usr/bin/python3`), C++ build tools, internet access for the
first fetch, the `whisper.cpp` **v1.9.5** compile step, and about **416 MB** for the default model (`parakeet-compact`).

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install.sh
```

That is the whole installation. `./install.sh` also repairs it and is safe to run again; it exits non-zero on conflicts
or if the window does not open. The commands below are for single tasks, so run only the one you need:

```sh
./install.sh --self-test           # unit tests of this folder, installs nothing
./install.sh --check               # report only, changes nothing (distinguishes fresh install from incomplete/broken; exit 1 until ready)
./install.sh --list-models         # model catalog and what is installed
./install.sh --model whisper-turbo # download another catalog model
./install.sh --shell-integration   # optional: plain claude, codex, ... start with dictation (see Shell integration)
./install.sh --no-shell-integration # takes that out again
```

What it does:

1. Checks required system packages (on a terminal it shows the install command and runs it after your yes) and diagnoses Wayland, PipeWire, bubblewrap user namespaces (with the same sandbox flags Whisptastic uses; on Ubuntu 24.04, if AppArmor blocks them and `/etc/apparmor.d/bwrap-userns-restrict` is not yet in place, it explains that loading `bwrap-userns-restrict` applies to all `/usr/bin/bwrap` callers, offers to install a local copy with `mediate_deleted` added so Flatpak apps can still save files and settings (LP #2072811; the copy will not receive Ubuntu's updates automatically), shows the install/load commands and the undo command `sudo apparmor_parser -R /etc/apparmor.d/bwrap-userns-restrict && sudo rm /etc/apparmor.d/bwrap-userns-restrict`, and runs it only after your yes, without disabling AppArmor protection system-wide; if the file already exists, it leaves it untouched and only offers to reload it, warning if `mediate_deleted` is missing; newer releases such as Ubuntu 26.04 ship the profile in `/etc/apparmor.d/`) and whether
   `~/.local/bin` is on `PATH` (showing the launcher path if not). Optional packages appear as `info`.
2. Checks all target paths and file ownership conflicts before copying anything. Symlinks and foreign files whose content
   is not proven to be Whisptastic's own (via `~/.local/share/whisptastic/.install-manifest.sha256` or known shipped
   versions) are never deleted or overwritten.
3. Clones whisper.cpp **v1.9.5** into Whisptastic's own versioned engine directory
   (`~/.local/share/whisptastic/engine/whisper.cpp-v1.9.5-d1be6fde11ac`), verifies the commit and clean checkout, builds
   CPU (`build/`) and optional AMD Vulkan (`build-vulkan/`), records binary checksums, and switches
   `~/.local/share/whisptastic/engine/current` only after the build succeeds. `~/.local/src/whisper.cpp` is never
   modified or deleted.
4. Downloads the default model into an empty folder under `~/.local/share/whisptastic/models/`, checks exact size and
   SHA256 against `models.json` and only then moves it read-only into place (reusing an existing SHA256-verified copy
   from `~/.local/src/whisper.cpp/models/` without modifying it if present). A wrong checksum stops the script.
   When the engine has to be built, this download already starts in step 3, once the commit is verified, and step 4
   waits for the rest. If it fails there, step 4 downloads again. If the build fails, a finished model is kept and an
   unfinished one is removed, so the data already loaded is lost.
5. Copies the program to `~/.local/share/whisptastic/` (backing up differing files of an older pre-manifest install into
   `~/.local/share/whisptastic/.bak.<timestamp>/`).
6. Installs `whisptastic`, `whisptastic-agent`, `codex-voice`, `opencode-voice`, `aider-voice`, `agy-voice` and `pi-voice` to
   `~/.local/bin/`, plus icon and menu entry, and removes old VOX/`herdr-voice` files only if proven to be Whisptastic's
   own.
7. Writes the Pi and OMP extensions if `~/.pi/agent` or `~/.omp/agent` already exists. If you install or start Pi or OMP
   later, run `./install.sh` again, then `/reload` in Pi or restart OMP. With `--shell-integration` it also hooks
   Whisptastic into your shells, see [Shell integration](#shell-integration).
8. Opens the installed window from the menu entry's own command and through the terminal relay with a simulated Right
   Ctrl. It opens no microphone and writes no text. If it does not open, every file this run replaced is put back byte
   for byte, and the run exits 1 with the reason and the log `~/.local/state/whisptastic/open.log`; Ctrl+C from stage 5
   on does the same. A first install keeps its files and says it is not working. Over SSH or without a desktop it says
   that it was not opened. An open Whisptastic window has to be closed first, except a window whose text is finished,
   such as the preview: it stays open and keeps running the old version.
   On a terminal it then asks you to press Right Ctrl (Enter skips). If the key does not arrive, the new version stays
   and the last line names Ctrl+Alt+V. Once, it asks whether plain `claude` and `codex` should start with dictation
   ([Shell integration](#shell-integration)).

The last lines name version and commit, say what was proven, list removed commands with their replacement, and remind
you that running agents keep the old version until you quit them, open a new terminal or Herdr pane (or type
`exec bash` in an old bash one) and start them again.

Without a coding tool, start `whisptastic` (or `~/.local/bin/whisptastic` if `~/.local/bin` is not on `PATH`) or open
**Whisptastic** from the app menu, dictate, and click **Copy**.

It never edits your agent or terminal config, and your shell's startup files only when you ask for it with
`--shell-integration`. The only exception: it removes the Herdr key binding that versions before 1.10.0 added, with a
backup next to the config. Optional extras are listed as `info` and never fail the install.

Do not copy models from another machine. Let `install.sh` download and verify them. See [Security](security.md) for the
sandbox and storage details.

## Per agent

### Shell integration

Optional. With it, plain `claude`, `codex`, `opencode`, `aider` and `agy` start with dictation, the way
`whisptastic-agent claude`, `codex-voice`, `opencode-voice`, `aider-voice` and `agy-voice` do. Pi and OMP need nothing
of it: their extensions bring dictation already.

```sh
./install.sh --shell-integration     # on, in shells opened from now on
./install.sh --no-shell-integration  # off again
```

`--shell-integration` adds a marked block (from `# >>> whisptastic >>>` to `# <<< whisptastic <<<`) to the end of
`~/.bashrc` and `~/.zshrc` (`$ZDOTDIR/.zshrc` if set) when the file exists or belongs to your login shell, and writes
`~/.config/fish/conf.d/whisptastic.fish` when fish is installed or set up. Before it changes a startup file it saves a
copy next to it (`~/.bashrc.before-whisptastic.<timestamp>`), and nothing outside the block changes. The block loads
`~/.local/share/whisptastic/shell-init.sh` (fish: `shell-init.fish`), which turns the five commands into shell functions
in interactive shells. The programs themselves, in `~/.local/bin` or elsewhere, stay as they are. Later runs of
`./install.sh` keep the integration and refresh it, `./install.sh --check` reports it. `--no-shell-integration` takes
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

Plain `herdr` becomes a function too: a call that shows Herdr in this terminal (no arguments, `--session`, `--remote`,
`session attach`) starts as `whisptastic-agent herdr`, so [Right Ctrl](#right-ctrl-in-the-terminal) reaches its panes.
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
Then press the default shortcut **Ctrl+Alt+V** (or **Meta+Space** where supported; check with `whisptastic --key-test`,
see [Dictation key](#dictation-key)) in the input field. The conversation stays on screen while you dictate, in classic
and fullscreen mode (`"tui"`), including inside tmux, zellij, screen or Herdr.

How it works: `whisptastic-agent claude` starts Claude behind a small terminal relay (`relay.py`). Every key and every byte of
output passes through unchanged, only the dictation keys are taken out. When the text is ready, the relay presses Ctrl+G, Claude's
own key for its external editor, and Whisptastic's editor (`$VISUAL`) appends the text to your draft. It never types
text and never presses Enter.

**Ctrl+G** keeps its normal meaning: it opens the editor you had in `$VISUAL` or `$EDITOR` before (`nano` if none was
set). Ctrl+Z, resizing and the exit status work as without the relay.

### Codex

Start Codex with `codex-voice` instead of `codex` (or plain `codex` with the [shell integration](#shell-integration)).
All arguments pass through. Press **Meta+Space** or **Ctrl+Alt+V** in
the input field.
It works like Claude Code (relay, Ctrl+G stays Codex' normal editor key). Tested with codex-cli 0.165.0. Codex writes
its draft file to `~/.codex/editor/` on disk, see [security.md](security.md).

### OpenCode

Start OpenCode with `opencode-voice` instead of `opencode` (or plain `opencode` with the
[shell integration](#shell-integration)). All arguments pass through. Press **Meta+Space** or
**Ctrl+Alt+V** in the input field. Tested with OpenCode 2.4.0.

For this session only, `opencode-voice` adds one key for OpenCode's external editor, **Ctrl+Alt+G**, next to yours
(default Ctrl+X E). It passes it in `OPENCODE_CLI_CONFIG_CONTENT`, your config files stay unchanged. The relay presses
Ctrl+Alt+G, your own key keeps opening the editor you had in `$VISUAL` or `$EDITOR`.

OpenCode runs with a private server (`--standalone`) that ends with the session. Its background service would outlive
the session and keep the session's private folder and relay. To connect to a server yourself, pass `--server URL`.

While a dialog is open (command list, permission question, model choice), OpenCode ignores the editor key. You get a
message, the text waits, and the next dictation key offers it again instead of starting a new recording.

### Aider

Start Aider with `aider-voice` instead of `aider` (or plain `aider` with the [shell integration](#shell-integration)).
All arguments pass through (`aider-voice --model <model>`).
Press **Ctrl+Alt+V** in the input field. Tested with aider 0.86.2.

The relay presses **Ctrl+X Ctrl+E**, Aider's own key for its external editor. The same key, pressed by you, opens the
editor you had in `$VISUAL` or `$EDITOR`. While Aider answers, runs a command (`/run`, `/test`, a lint) or asks a yes/no
question, the text waits and goes into the draft as soon as Aider shows its prompt again. After 10 minutes it stops
waiting, the next dictation key offers the text again.

Aider does not turn on the kitty keyboard protocol. Meta+Space reaches it only in terminals that report the key without
it (Konsole). Check with `whisptastic --key-test`; `Ctrl+Alt+V` is the default shortcut (`xterm` needs
`metaSendsEscape: true`).

### Antigravity CLI

Start Antigravity CLI with `agy-voice` instead of `agy` (or plain `agy` with the
[shell integration](#shell-integration)). All arguments pass through. The handover has not yet been live-tested. Press **Meta+Space** or
**Ctrl+Alt+V** in the input field. The relay presses **Ctrl+G**, Antigravity's own key for its external editor
(`$VISUAL`), and `draft-editor` appends the dictation to the draft file in the session's private `$TMPDIR`. Ctrl+G
pressed by you keeps opening your normal editor.

OpenCode, Aider, Antigravity CLI and Pi (via `pi-voice`) write their draft into `$TMPDIR`. `opencode-voice`,
`aider-voice`, `agy-voice` and `pi-voice` point it at a private folder in memory (`$XDG_RUNTIME_DIR`, 0700) that is
removed when the session ends. Programs the agent runs use it as well.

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
`./install.sh` again. Then type `/reload` in Pi or restart OMP.

- Pi: `/voice` in an idle chat, or one of the dictation keys. When Pi runs without its extension (for example with
  `--no-extensions`), start it with `pi-voice` instead of `pi`: the terminal relay then hands dictations over through
  Pi's own external editor (**Ctrl+G**, tested with Pi 1.8.0).
- OMP: `/voice-local` in an idle chat, or one of the dictation keys.

After you finish dictating, the Whisptastic window closes immediately; the extension then checks that the session and
editor have not changed (if they did, it keeps the text and the next use of dictation inserts it), inserts the draft
without sending it, and shows a confirmation in the chat.

Pi and OMP read the keys when they start: after changing the key in the settings, `/reload` Pi and restart OMP. They see
Meta+Space only in terminals with the kitty keyboard protocol (Konsole has it, tested with Pi 1.6.0. WezTerm needs
`config.enable_kitty_keyboard = true` in `wezterm.lua`).

Both commands take an optional language for Whisper models: `/voice de`, `/voice en` or `/voice auto`. Without one,
Whisper detects the language itself, everywhere (the terminal agents, the key and the standalone window). Parakeet always
detects it itself.

### Without an agent

App menu › **Whisptastic**, or `whisptastic` in a terminal. The text shows up in a preview. The copy button puts it on
the clipboard, and the window closes 45 s later. Ctrl+C copies the selection, or everything when nothing is selected.
After a copied part the window stays open with the whole text. After everything it closes, as with the button.

The copy stays in the clipboard until you copy something else or log out, also when you close the window yourself. For
that Whisptastic keeps running without a window and without the microphone, and ends by itself as soon as something else
is copied. If you started it in a terminal, the command ends only then. Ctrl+C there or closing the terminal removes the
copy. Plasma before 6.2 and other clipboard managers can still keep the text in their history and on disk; the
[security notes](security.md#accepted-residual-risks) say how to remove it.

After 5 minutes without a copy the window hides the text, in case nobody is at the screen. **Show text** brings it back.
The text is kept in memory only and is gone when you close the window (Esc or ×) or log out. You can start another
dictation while a preview is open.

## Dictation key

Three keys open Whisptastic:

- **Ctrl+Alt+V** (default shortcut, check with `whisptastic --key-test`). It has no default meaning in GNOME, KDE Plasma
  (Klipper uses Meta+V), Xfce, Cinnamon, the common terminals or tmux, screen and zellij, and it also works over SSH
  (`xterm` needs `metaSendsEscape: true`).
- **Meta+Space** (the Windows key) as the extra key, one hand is enough. Change it under Settings › Dictation key: click
  and press the new key, Backspace for none, Esc cancels. Agents started with a `*-voice` launcher use a new key at once.
- **Right Ctrl** alone, in terminals with the kitty keyboard protocol and, with the [Right Ctrl
  service](#right-ctrl-service), in the others: a tap records hands-free, a hold records until you let go. See [Right
  Ctrl in the terminal](#right-ctrl-in-the-terminal).

The extra key only reaches the agent if the desktop does not take it and the terminal reports it. Settings warn when the
desktop already uses a key (GNOME switches the input source with Super+Space by default, KDE starts KRunner with
Alt+Space). Konsole reports Meta+Space as `C-x @ s` and Space, terminals with the kitty keyboard protocol as `CSI 32;9u`
once the agent turns the protocol on, the relay understands both. xterm only sends Ctrl+Alt+V with
`metaSendsEscape: true`.

**Check your terminal:** run `whisptastic --key-test` in the terminal you dictate in and press the key. It says whether the
key arrives as its own key, and if not, which layer keeps it and what helps there. The `*-voice` launchers also
send one desktop notification per terminal that answers the agent without the kitty keyboard protocol. Inside
multiplexers that answer for themselves (Herdr, zellij) and in Konsole with the protocol switched off in the profile,
that notice cannot see the terminal around them, the key test can.
The key test only sees the shell it runs in: it cannot tell whether another pane was started through a launcher.

| Meta+Space | Terminals and multiplexers |
| --- | --- |
| tested | Konsole 26.08, WezTerm with `config.enable_kitty_keyboard = true`, Herdr 0.9.5 in both |
| works according to the makers (untested) | kitty 0.20+, foot 1.10.3+, Ghostty, Alacritty 0.13+, Rio, Contour, VS Code 1.109+ with `terminal.integrated.enableKittyKeyboardProtocol`, zellij 0.41+ when the terminal around it reports the key |
| does not work | VTE terminals (GNOME Terminal, Ptyxis, GNOME Console, Tilix, Terminator, Xfce Terminal, MATE Terminal, LXTerminal), xterm, urxvt, st, Tabby, Konsole before 26.08, tmux (Meta becomes Alt), GNU screen |

Desktops that use Meta+Space themselves by default: GNOME (Ubuntu, Fedora), Cinnamon, Budgie, Pantheon and COSMIC switch
the keyboard layout, sway toggles window focus mode. Xfce, MATE and Hyprland leave it free. KDE Plasma can open its
search (KRunner) with it: check under System Settings › Keyboard › Shortcuts. Use the default
shortcut `Ctrl+Alt+V` (check with `whisptastic --key-test`; `xterm` needs `metaSendsEscape: true`).

Keys the terminal needs itself are refused: keys without Ctrl, Alt or Meta, Ctrl+C, Ctrl+D, Ctrl+Z, Ctrl+S, Ctrl+Q, Ctrl+X,
Ctrl+G and Ctrl+I, Ctrl+J, Ctrl+M, Ctrl+H (the same bytes as Tab, Enter and Backspace). Also keys that legacy terminals
send as one of these: Ctrl+Shift with those letters (Ctrl+Shift+D arrives as Ctrl+D), Ctrl+Alt with them (over SSH
the same bytes as Esc and then the key) and Ctrl+Alt+I, J, M, H (Alt+Tab, Alt+Enter, Alt+Backspace).

### Right Ctrl in the terminal

In an agent started with a launcher (`whisptastic-agent claude`, `codex-voice`, `opencode-voice`, `agy-voice`,
`pi-voice`, with the service also `aider-voice`), Right Ctrl alone starts a dictation, as it does in the Whisptastic
window:

- **Tap** (shorter than 250 ms): Whisptastic opens and records hands-free at once. The next Right Ctrl tap finishes and
  transcribes, in the window or, while the terminal still has the keyboard, in the terminal.
- **Hold** (250 ms or longer): Whisptastic records until you let go, then transcribes once.
- Right Ctrl together with another key (Right Ctrl+C, Right Ctrl+R) stays a shortcut and reaches the agent unchanged.
- Esc, another key during a hold, or switching away from the window pauses without transcribing, so the microphone
  never stays open unseen. The text arrives as a draft, as with the other keys; nothing is sent by itself.
- Settings › Right Ctrl dictation switches it off in the window and in the terminal. Running agents follow the setting
  at once.

A single modifier key only reaches programs when the terminal reports it, which terminals with the kitty keyboard
protocol do on request. Once the terminal has answered the agent's own protocol question, the relay asks the terminal
for key events, all keys as escape codes and their text (protocol flags 2, 8 and 16) on top of the agent's flags, and
translates every other key back to what the agent asked for. Typing, umlauts, shortcuts, Enter and paste reach the
agent as before. On exit and on Ctrl+Z the terminal gets the agent's own flags back.

| Right Ctrl alone | Terminals and agents |
| --- | --- |
| tested | Konsole 26.12 and WezTerm with `config.enable_kitty_keyboard = true`, each alone and with Herdr 0.9.5 when Whisptastic starts Herdr (below) |
| tested with the [Right Ctrl service](#right-ctrl-service) | GNOME Terminal 3.60, alone, with Herdr 0.9.5 and with tmux 3.8 |
| needs the service | terminals without the kitty keyboard protocol (GNOME Terminal and other VTE terminals, xterm), tmux in any terminal, and Aider in any terminal, because it never asks for the protocol |
| does not work | Herdr 0.9.5 started on its own (it drops a modifier key pressed alone, so Right Ctrl never reaches its panes); terminals and multiplexers that do not report their focus (GNU screen) or report it wrongly (zellij); the terminals of the second and third row over SSH |

**In Herdr**, let Whisptastic start it: `herdr` with the [shell integration](#shell-integration), or `whisptastic-agent
herdr` (arguments pass through). A small relay around Herdr turns Right Ctrl into F25, which Herdr passes on, and the
dictation relay of the agent in the pane reads it as Right Ctrl. It sends F25 once Right Ctrl was tapped or held for 250
ms; Right Ctrl with another key reaches Herdr as that key only. Every other byte goes through unchanged. A Herdr window
that is already open keeps dropping the key: close it and start `herdr` again, the panes and their programs keep
running. Agents in the panes need their own relay as everywhere, so restart those that were started without it. A
program in a pane without a relay gets F25 for a tap or a hold of Right Ctrl; a shell shows it as `;5~`.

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

- It tells the relay three things: Right Ctrl was pressed alone, another key followed while it was held (not which), and
  Right Ctrl was let go. It has no network, no access to your home folder and writes no files; see
  [security.md](security.md#what-stays-where).
- Only the terminal that has the focus listens, and only for the user at the screen.
- An agent that hears Right Ctrl from its terminal (Konsole, WezTerm) goes on like that and never uses the service.
- tmux says which window has the focus only with this line in `~/.tmux.conf`: `set -g focus-events on`. In tmux, and in
  a terminal that reports only changes of the focus, Right Ctrl works from the first key you typed in the agent.
- It sees the key you press, not what your desktop makes of it: a Right Ctrl you use as Compose still counts as Right
  Ctrl, and another key remapped to Right Ctrl does not.
- Over SSH it is not used: it would read the keyboard of the other computer.

Where neither works, Ctrl+Alt+V and the extra key work as before. `whisptastic --key-test` checks the dictation key
first and then Right Ctrl alone with its release. If the relay is killed with `kill -9`, the terminal keeps sending
every key as an escape code until `reset` or a new window.

## Dictionary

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

**Coming from a version before 1.10.0**: dictation in Claude and Codex moved from Ctrl+G to Meta+Space and Ctrl+Alt+V. Start running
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
   `./install.sh --no-shell-integration` first (or delete the lines from `# >>> whisptastic >>>` to
   `# <<< whisptastic <<<` in `~/.bashrc` and `~/.zshrc`, and `~/.config/fish/conf.d/whisptastic.fish`). If you
   installed the [Right Ctrl service](#right-ctrl-service), run
   `sudo ~/.local/share/whisptastic/right-ctrl-service remove`.
2. Delete `~/.local/share/whisptastic/` (this holds the program, its own whisper.cpp engine under `engine/`, and its
   models under `models/`), `~/.config/whisptastic/` and `~/.local/state/whisptastic/`.
3. Delete the Whisptastic-owned launchers and entries you installed: `~/.local/bin/whisptastic`,
   `~/.local/bin/whisptastic-agent`, `~/.local/bin/codex-voice`, `~/.local/bin/opencode-voice`, `~/.local/bin/aider-voice`, `~/.local/bin/agy-voice`, `~/.local/bin/pi-voice`,
   `~/.local/share/applications/whisptastic.desktop`, `~/.local/share/icons/hicolor/scalable/apps/whisptastic.svg`,
   `~/.pi/agent/extensions/whisptastic.ts`, `~/.omp/agent/extensions/whisptastic.ts`. The copies made before the shell
   integration first changed a file stay as `~/.bashrc.before-whisptastic.*` and `~/.zshrc.before-whisptastic.*`;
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
7. `/reload` in Pi, restart OMP and the agents you started with a `*-voice` launcher.

Messages you already sent stay in the agents' normal session history.
