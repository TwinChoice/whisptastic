# Whisptastic on macOS

[README](../README.md) · [Setup](../docs/setup.md) · [Usage](../docs/usage.md) · [Security](../docs/security.md)

Experimental. Checked on GitHub's hosted Macs (macOS 26) only, never on a real Mac.

It needs a Mac with an Apple chip (M1 or newer). The installer stops on Intel Macs, because Homebrew no longer has
ready-made packages for them and would have to compile GTK 4 and its build tools.

## Install

Needs [Homebrew](https://brew.sh) and the Xcode command line tools. The Linux one-command script (`get-whisptastic.sh`)
runs `install.sh`, so on macOS install from a clone of the repository:

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install-macos.sh
```

Other options:

```sh
./install-macos.sh --check       # what is missing, changes nothing
./install-macos.sh               # install or update
./install-macos.sh --uninstall
```

It asks before installing Homebrew packages, builds `whisper.cpp` at the commit `install.sh` pins and downloads the
default model, checked by size and SHA-256.

On the first recording macOS asks whether your terminal may use the microphone. The dictation key is
<kbd>Control</kbd>+<kbd>Option</kbd>+<kbd>V</kbd>. In Terminal, switch on Settings > Profiles > Keyboard > "Use Option
as Meta key".

## What differs from Linux

| Linux | macOS | What is weaker |
| --- | --- | --- |
| Bubblewrap around the engine | `sandbox-exec`, deny by default | file names and sizes stay readable; Apple marks `sandbox-exec` deprecated |
| Bubblewrap around the recorder | `sandbox-exec`, allow by default | only the network, writing files and reading the home folder are denied |
| recordings and texts in memory | files in your private temporary folder | they touch the disk; undelivered texts and agent drafts stay there until the next dictation or start |
| the clipboard marks a copy as secret | plain `pbcopy` | clipboard managers and Universal Clipboard may keep or pass on a copied text |
| Right Ctrl alone | not available | Terminal reports no single modifier key |
| shell integration | not available | start agents with `whisptastic-agent claude`, `codex-voice`, `opencode-voice` and so on |

Recognition runs on the processor, without Metal. Error cues play macOS's built-in alert sounds (`Tink`, `Basso`,
`Sosumi`) via `/usr/bin/afplay` instead of the bundled KDE `.oga` files.

## Checking a change

`tools/mac/` holds the checks and the workflow that runs them on a hosted Mac. They change the machine they run on and
refuse to start anywhere else. `tools/mac/push.sh` sends a snapshot without history to the private repository that
runs them.
