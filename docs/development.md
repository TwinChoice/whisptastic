# Development

[README](../README.md) · [Setup](setup.md) · [Usage](usage.md) · [Models](models.md) · [Security](security.md) · [Troubleshooting](troubleshooting.md) · **Development**

## Tests

```sh
/usr/bin/python3 -B -m unittest -v                      # unit tests, no mic, no model needed
VOICE_INTEGRATION=1 /usr/bin/python3 -B -m unittest -v  # plus real recognition with eSpeak (Whisper, Parakeet CPU and GPU)
scripts/check.sh                                        # full local gate: runs tools/run_tests.py in private sandboxes (needs KWin)
./install.sh --check                                    # check the installation
./install.sh --self-test                                # the same unit tests, through the installer
tools/sealed.sh /usr/bin/python3 -B -m unittest -v      # the same unit tests from an empty environment, on a screen of their own
```

`tools/sealed.sh` is how the tests start in CI and through `install.sh --self-test`. It runs the command from an empty
environment. Only these come in: the system programs (`PATH=/usr/bin:/bin`), a temporary
`HOME`, a private `XDG_RUNTIME_DIR` in tmpfs, a headless screen and session bus of its own, default signal handling and
a terminal session of its own. Your display, multiplexer, agent or launcher marks, an ignored Ctrl+C and a key service
never reach the tests; Ctrl+C and the signal that ends a run do reach them. A test that needs more names sets them itself. The screen is a `kwin_wayland --virtual`, or a
headless weston when KWin is missing. `SEALED_SCREEN=off` starts none, and the window tests then skip with that reason
instead of running on another display. In CI (`run_tests.py --direct`) a screen that does not start fails the run instead.

The tests are not installed with the program.

`test_install.py` runs the real installer again and again and takes more than 90 % of the processor time. While you work
on the dictation window or the settings window, `/usr/bin/python3 -B -m unittest -v test_voice` is enough. For relay
changes, run `test_voice`, `test_relay_late_retry` and `test_relay_start`. Run the full suite after any other change to the program,
such as the installer, `backend.py`, the launchers or the shell integration, and once on the final commit.

Some settings and voice window tests wait for real frames. To run them away from your desktop on a virtual KWin
(`kwin_wayland --virtual`, on a session bus and `XDG_RUNTIME_DIR` of its own), the sandbox must expose a GPU render node,
for Mesa drivers `--dev-bind /dev/dri/renderD128 /dev/dri/renderD128` in bubblewrap, and must not set `KWIN_COMPOSE=Q`.
Without both, KWin 6.8 cannot start compositing, every window gets a single frame, and the tests fail with "Runner
limitation". The render node draws off screen; the `card*` nodes, which drive the monitors, stay hidden.

GitHub runs the unit tests only on pushes that change more than `docs/`, `CONTRIBUTING.md`, the issue templates and
`.claude/` ([tests.yml](../.github/workflows/tests.yml)). Pushes to `main` and release tags run them on Fedora 44,
Debian 13, Ubuntu 24.04 and Arch Linux, pushes to any other branch on Fedora 44 only. To check a branch on all four
before it is merged, start the workflow by hand (`gh workflow run tests.yml --ref <branch>`). Each distribution is
split across two container shards (`--shard 1/2` and `2/2`) running `tools/run_tests.py --direct` across the runner's
CPU cores, each worker started in `tools/sealed.sh` with its own headless Wayland compositor (weston), no mic, no models, no network from the tests, with
bash, zsh and fish installed for the shell integration tests. This weston has no input devices, and without them GTK
never draws an open menu: tests that need the open microphone menu are skipped there, and the virtual KWin above
runs them. The first shard of each distribution also runs `bash -n`
on `install.sh`, `right-ctrl-service` and all eight launchers in `bin/`, parses `shell-init.sh` with bash and zsh and
`shell-init.fish` with fish, checks the JavaScript harness, and validates the model catalog; a syntax error in any of
them fails the job. On Fedora `test_voice` runs a second time with `WSL_DISTRO_NAME` set, so that the code for WSL2 is
tested too (`tools/run_tests.py --direct --set WSL_DISTRO_NAME=Ubuntu`); this does not replace a run inside a real WSL2.

Covered: Space modes, start on key down, discard with confirmation, start-up guard, focus loss, kept recordings after faults, signal
loss, the 15 minute limit, the standalone preview (uncopied text, a copied part, the next dictation),
GPU to CPU fallback, file size limits, level meter and mute detection, the device list
(system names, USB, internal, Bluetooth states, fallback, hostile device names), GPU choice, settings validation,
placement and views, the sandbox layout, the terminal relay (key detection, pass-through, Enter guard, pending text),
the draft hand-over of the terminal agents, the shell integration (which calls start behind the relay, in bash, zsh and
fish, and how `install.sh` adds and removes it), and the Right Ctrl service (with a pipe in place of a keyboard, never a
real one, and its script in a folder of its own).

## Releases and version numbers

During development, `VERSION` ends in `-dev`. Remove the suffix before tagging the release.
Pushing the tag `v1.18.0` makes the release
([release.yml](../.github/workflows/release.yml)): the unit tests on the four distributions, then
`tools/release/pack.sh` packs the archive (with `VERSION` 1.18.0 and its `COMMIT`), its checksum file and
`get-whisptastic.sh`; `tools/release/ci-install.sh` installs that packed release on each distribution and opens the
window on a headless screen; only then are the three files published. After a release, set `VERSION` to the next
number with `-dev`.

## Files

| File | Purpose |
| --- | --- |
| `voice.py` | overlay window (standard and mini, position), key state machine, level display |
| `settings_window.py` | settings window, mic test, key recorder, dictionary editor |
| `backend.py` | recording, sandboxes, device list, model choice, GPU |
| `i18n.py` | all visible texts in English and German, language choice |
| `whisptasticd.py` | the dictation daemon: one dictation of the computer, its recorder and recognition, the relay launchers' windows, each finished text until the editor confirms it; started by its first client, ends when unused. It keeps its old program files after an update until no agent session is connected |
| `ipc.py` | the daemon's clients (window, relay, editor adapters): JSON lines over a Unix socket in `$XDG_RUNTIME_DIR`. On macOS the window records itself (`voice.RECORDS_IN_WINDOW`) |
| `bridge.py` | shared part of the external-editor adapters: table of terminal agents (`AGENTS`), start Whisptastic, take the text, append to the draft |
| `relay.py` | terminal relay of the `*-voice` launchers: takes the dictation keys out, presses the agent's editor key after a dictation, waits while the agent is busy; keeps one unseen window ready for the next dictation; follows the agent's kitty keyboard flags, widens them for Right Ctrl alone and translates other keys back, or listens to the Right Ctrl service where the terminal does not report the key; `--herdr` only passes Right Ctrl alone on to Herdr as F25. What one terminal or multiplexer does unlike the protocol is one `Adapter` each (`Terminal`); the key logic sees clean press, repeat, release and focus events. `tests/fixtures/terminals` holds what each terminal sent in real runs, which `test_voice.TerminalRecordingTests` replays |
| `keyservice.py`, `whisptastic-keys.service`, `right-ctrl-service` | optional system service that reads Right Ctrl from the keyboards for terminals that never report it: the service and the relay's side of its socket, its systemd unit, and the script that installs, checks and removes it |
| `hotkey.py` | dictation key names, their terminal encodings, which keys are refused, desktop check |
| `keytest.py` | `whisptastic --key-test`: measures whether the extra key and Right Ctrl alone reach programs in this terminal, and the relay's one-time notice |
| `dictionary.py` | personal dictionary: file format, Whisper hint, replacements |
| `sound.py` | error sound playback (`pw-play` on Linux, `afplay` on macOS) |
| `agent-editor`, `bin/whisptastic-agent` | Claude Code adapter and launcher |
| `codex-editor`, `bin/codex-voice` | Codex adapter and launcher |
| `draft-editor`, `bin/agent-voice`, `bin/opencode-voice`, `bin/aider-voice`, `bin/agy-voice`, `bin/pi-voice`, `bin/omp-voice`, `bin/grok-voice` | adapter and launchers for agents that write their draft into `$TMPDIR` (OpenCode, Aider, Antigravity CLI, Pi, OMP, Grok Build) |
| `find-program.sh` | shared executable lookup used by the launchers |
| `shell-init.sh`, `shell-init.fish` | shell integration (`./install.sh --shell-integration`): plain `claude`, `codex`, `agy`, `opencode` and `aider` start through their launcher in interactive bash, zsh and fish, `herdr` through `whisptastic-agent herdr` |
| `harness.mjs` | Pi and OMP adapter (`registerVoice`) |
| `bin/whisptastic` | launcher, preloads `gtk4-layer-shell` |
| `start_voice.py`, `start_relay.py` | what the launchers run: Python caches no main script, so these import `voice.py` and `relay.py`, which then load the bytecode `install.sh` compiled |
| `macos.py`, `mac_launch.py`, `mac/`, `install-macos.sh` | experimental macOS backend, launchers, Swift CoreAudio recorder, `sandbox-exec` profiles and installer (Apple silicon) |
| `models.json` | model catalog |
| `voice.css`, `whisptastic.svg`, `whisptastic-mark.svg`, `icons/` | look (light and dark), app icon, mark, symbolic icons |
| `install.sh` | Linux and WSL2 setup and checks: the Bash part that needs no Python (options, self-test, system packages, Python version, check of the installed installer files) |
| `installer/` | the rest of the installer, in Python: `main.py` (stages), `ui.py` (output), `manifest.py` (ownership and rollback), `releases.py` (release folders and `current`), `shell_rc.py`, `engine.py`, `check.py`; `legacy_hashes.json` lists the files of versions before 1.7, `extensions/` the Pi and OMP extensions |
| `opencheck.py` | the installer's last stage: opens the window from the menu entry and through the relay |
| `scripts/check.sh`, `tools/sandbox.sh`, `tools/run_tests.py`, `tools/sealed.sh` | local test gate, sandboxes with a private virtual screen, session bus and sound server, and the empty-environment entry the tests start in (CI, `install.sh --self-test`) |
| `tools/mac/` | checks and workflow for testing the macOS build on a hosted Mac |
| `tools/release/` | the one-command script and what packs and tries a release |
| `test_voice.py` | unit and integration tests |
| `test_relay_late_retry.py` | relay retry timing |
| `test_relay_start.py` | relay startup retry configuration |
| `test_install.py` | installer data-safety, manifest, engine and lifecycle tests |
| `test_macos.py` | unit tests for the macOS backend, launchers and installer |

The code says `studio` for the standard view and `pill` for mini. Those are also the values in `settings.json`.

## Connecting another agent

A thin adapter starts `~/.local/bin/whisptastic --host <name>` with private stdin and stdout pipes.

- stdin stays open without data. If it closes, Whisptastic aborts.
- On success one line `{"version":1,"text":"…"}` comes back.
- The adapter checks that its session still exists and inserts the text **only as a draft**.
- Allowed names are in `voice.HOSTS`.

If the agent can open an external editor (`$VISUAL`) for its input, `bridge.py` and `relay.py` do most of the
work. If it writes the draft into `$TMPDIR` under a fixed name pattern, a line in `bridge.AGENTS` (name, editor key,
draft name) and a case in `bin/agent-voice` are enough, see OpenCode and Aider. A new model in an agent that is already connected needs no adapter.

## Tested versions

Antigravity CLI 1.6.7 was tested live and signed in: a tapped and a held <kbd>Right Ctrl</kbd> dictation both reached its input
field (kitty on Sway 1.12, in a virtual machine).

Agents: Claude Code 2.1.341 (previously 2.1.328), codex-cli 0.177.3 (previously 0.165.0), Pi 1.8.0 (previously 1.6.0),
OMP 19.1.1 (previously 19.0.1), OpenCode 2.4.0 (previous test), aider 0.86.2 (previous test), Grok Build 2.0.31, Herdr 0.9.5,
whisper.cpp v1.9.5. Desktop: Fedora 44, KDE Plasma 6, PipeWire 1.6. In containers: Fedora 44, Debian 13, Ubuntu 24.04,
Arch Linux (installer, unit tests under headless Weston and full install checks). Experimental trials (not yet tested
on a real personal machine): GitHub's hosted Apple silicon Macs (macOS 26) and a virtualized Windows 11 + WSL2 + WSLg
probe with Windows Terminal 1.25. Other distributions and platforms are untested.

## Roadmap

Planned, not supported yet. Each item is listed as supported only after a real test:

- Additional terminal coding tools: Gemini CLI, the older Cursor CLI (`cursor-agent`; its successor Grok Build is supported)
- Dedicated adapters for local-model tools (Ollama, llama.cpp, and similar). Today this works via OpenCode or Aider with a local model, or via the standalone window
- GPU acceleration beyond AMD (Vulkan on Intel and NVIDIA)
- More Linux distributions verified on real desktops instead of containers alone
