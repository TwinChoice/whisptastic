# Security and privacy

[README](../README.md) · [Setup](setup.md) · [Usage](usage.md) · [Models](models.md) · **Security** · [Troubleshooting](troubleshooting.md) · [Development](development.md)

Why local at all: your voice is biometric data and says more about you than the words. Whisptastic records locally and
does not submit the draft. The target program may store or process it. A local model alone does not guarantee that the agent processes the text locally.

Found a vulnerability? See [SECURITY.md](../SECURITY.md).

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="assets/architecture-en-light.svg">
    <img alt="Whisptastic architecture: GTK 4 overlay, the whisptasticd background service with offline Bubblewrap sandboxes for pw-record and whisper.cpp, private socket or pipe, and official draft handover to coding tools or standalone preview" src="assets/architecture-en-dark.svg" width="100%">
  </picture>
</div>

## Sandboxes (bubblewrap)

**Recognition (whisper.cpp)**

- Own network, PID and user namespace, `--new-session`.
- No home folder, no Wayland, no D-Bus, no PipeWire.
- Readable: only the program, its libraries and the model. Whisper also gets its options file and bash, which copies its result out.
- The recording comes in read-only, or as a copy through a pipe: the engine cannot change the audio a CPU retry
  transcribes again.
- With Parakeet on the GPU, an engine starts in the same sandbox when the recording does. It gets only silence to warm
  up until the stop, recognizes one piece and ends. No engine is used for a second dictation.
- With GPU: only the render node (`/dev/dri/renderD*`, never `card*`), the system library folder, the Radeon driver
  and the matching sysfs branch. The render node is bound as a device, not read-only; the libraries, driver data and sysfs (including `/sys/dev/char`) are read-only. Shader cache off. No writable path on disk.

**Recorder (`pw-record`)**

- No network, no devices (`/dev/snd` is missing). The only way out is the local PipeWire socket.
- Readable: `pw-record`, bash, PipeWire's data folder and the system library folder, all read-only.
- When available, coreutils' `libstdbuf` is mounted read-only, so `pw-record` writes unbuffered.

The system library folder is the one of the distribution's loader: `/usr/lib64` (Fedora), `/usr/lib/x86_64-linux-gnu`
(Debian, Ubuntu) or all of `/usr/lib` (Arch). Everything in it is public system software and can only be read.

**Limits**

- File size limit per helper (`prlimit`): recorder 15 min of audio plus 4 MiB, recognition 16 MiB.
- Watchdog: recorder 15:02, recognition 600 s per piece of a long recording.
- If Whisptastic dies, the helpers die with it (`--die-with-parent`).
- `/dev` and every tmpfs inside a sandbox are read-only or size-limited, so a helper cannot fill shared memory through
  them. Its own working memory (anonymous in-memory files included) belongs to its process and ends with it, at the
  latest at the watchdog.
- On x86_64 and aarch64, both sandboxes also load a seccomp-BPF filter that rejects the kernel's key calls (`add_key`, `request_key`, `keyctl`),
  `socket(AF_ALG, ...)`, `socket(AF_VSOCK, ...)`, `io_uring_setup`, x32 syscalls (on x86_64) and non-native ABIs with `EPERM`. A helper cannot reach the keys of
  your login session, nor, on WSL2, Hyper-V's vsock channel to Windows. On other processors there is no filter, and on WSL2 dictation refuses to run there.

**macOS (experimental)**

- macOS has no Bubblewrap or tmpfs runtime folder. `install-macos.sh` compiles a small Swift recorder (`mac/recorder.swift`) and runs it and `whisper.cpp` under `sandbox-exec` (`mac/engine.sb` deny-by-default, `mac/recorder.sb` allow-by-default denying network, file writes and reads in `$HOME`). Recordings, pending texts and agent drafts live in your private temporary folder on disk (`CS_DARWIN_USER_TEMP_DIR`, mode 0700), and standalone copies use plain `pbcopy` without a secret marker. Process memory is protected against attachment with `PT_DENY_ATTACH`. See [mac/README.md](../mac/README.md) for the exact comparison with Linux.

## What stays where

- **Network and isolation.** `install.sh` downloads whisper.cpp from GitHub and models from Hugging Face. Like any
  download, those providers see your IP address. Recording and recognition run without network access; the agent, device queries and sound playback are outside those sandboxes.
- **Audio, diagnostics, transcript** use nameless `0600` files (`O_TMPFILE`) in `$XDG_RUNTIME_DIR`, which is
  in memory (tmpfs). Whisper also briefly writes a named result file in its private sandbox tmpfs. While a long recording runs with a Parakeet model or a Whisper model on the graphics card, copies of its finished pieces and their texts
  are in nameless in-memory files and in the memory of Whisptastic too. Like any memory, it can end up in swap if your system swaps to disk. They are gone when the process ends at the latest. No logs with transcripts. Aider keeps its own input and chat
  history in the project folder (`.aider.input.history`, `.aider.chat.history.md`), dictated text included, as with
  typed text. Aider's `--input-history-file` and `--chat-history-file` set where they go.
- **Dictation daemon.** `whisptasticd.py` owns the computer's one dictation: it records and recognizes, runs the windows
  for the relay launchers and holds each finished text until its receiver confirms it. The first dictation or relay text
  starts it, and it ends ten minutes after nothing uses it any more. It listens on `$XDG_RUNTIME_DIR/whisptastic.sock`,
  in the folder only your user can enter (on Linux it also checks who connected) and writes no text or audio to disk.
  Like the files and devices of your session, the socket is open to any program that runs as you: such a program can
  start a dictation, as it could record the microphone itself. The daemon takes no program or folder from a client.
  An update reaches a running daemon once no agent session is connected to it; until then it keeps its old program files.
  An agent session opened before the update starts the daemon of the active version too, never that of its own.
- For the eight relay launchers (Claude Code, Codex, OpenCode, Aider, Antigravity, Grok Build, `pi-voice` and `omp-voice`): between the end of a dictation and the
  agent's editor call, the finished text waits in the memory of the daemon. The editor takes it only while the relay
  delivers it, at most 8 s after the relay's first editor key (Ctrl+G, in OpenCode Ctrl+Alt+G, in Aider Ctrl+X Ctrl+E),
  excluding time paused. Codex can receive retries within this window. An editor start from a retry that is no longer
  needed leaves the draft as it is, up to 30 s after the editor run before it. The relay notes each Ctrl+G you type, so
  your own key is not taken for a retry. After the delivery window your own editor key opens your normal editor, and only
  the next dictation key offers the text again, for up to 10 minutes; this limits re-offering, not storage. It is dropped
  when the editor confirmed that the draft holds it, and as soon as the relay ends or is killed. It is lost if the daemon
  is killed; the window then keeps the copy.
- **Pi and OMP.** Their extension keeps a text it could not insert in the agent's memory until the next use of dictation.
  Like other process memory it can end up in swap or a hibernation image.
- **Last dictation again.** Besides the daemon, the relay keeps the last finished text in its own process memory so the
  window can offer it once more (key R). When offered again, it goes to the daemon as for a new dictation; it is not logged, included in a notification or sent in a state line to the window. It is dropped when the relay ends. Like
  any process memory it can end up in swap if your system swaps to disk. The window only learns that a text exists, not
  what it says.
- **Key bridge around Herdr.** `whisptastic-agent herdr` (plain `herdr` with the shell integration) runs Herdr on a
  private pseudo terminal. Everything you type into Herdr passes through it. It keeps and writes none of it, starts no
  dictation and changes one thing only: <kbd>Right Ctrl</kbd> becomes F25 on its way into Herdr.
- **Right Ctrl service** (optional, installed only by you with `sudo … right-ctrl-service install`). It reads the
  keyboards under `/dev/input`, so it sees every key, passwords included. That is why it is a program of its own that can
  do nothing else, and why nobody has to join the `input` group, which would open the keyboards to all your programs. The service needs systemd, the `input` group and an active local session on seat0.
  - What leaves it is one byte per event: <kbd>Right Ctrl</kbd> was pressed alone, another key was pressed while it was held (not
    which one, once per press), <kbd>Right Ctrl</kbd> was let go. It says nothing about any other key. Each virtual keyboard
    made by a program counts by itself, so that tapping <kbd>Right Ctrl</kbd> on one does not show when you press real keys.
  - It keeps nothing. A permitted connection can open the keyboards, including a status check. A relay can remain connected during a hold after focus changes. The service closes the keyboards 2 seconds after the last connection ends.
  - systemd runs it as a dedicated user in the `input` group, without network and without the system bus. It sees no home
    folder and no other process, reads no device but input devices, cannot create or send key presses, and can write
    only to the folder of its socket (`/run/whisptastic-keys`), which is gone when it stops.
  - It answers only the user whose session is on the screen, asked again at every event. Any program of that user can ask
    it and learns the same three things.
  - It runs from a copy that only root can change (`/usr/local/lib/whisptastic/keyservice.py`), not from your home folder.
- **Relay.** The `*-voice` launchers run the agent on a private pseudo terminal. The relay sees every key you
  type there, like any terminal or multiplexer does. It keeps nothing you type, writes none of it to disk and only acts on
  the dictation keys (<kbd>Ctrl+Space</kbd> by default or your chosen extra key, <kbd>Ctrl+Alt+V</kbd> as the reserve, and, in terminals that confirm the kitty keyboard
  protocol while <kbd>Right Ctrl</kbd> dictation is on, <kbd>Right Ctrl</kbd> alone). While an editor you opened from the agent is running, the extra key passes through to that editor and <kbd>Ctrl+Alt+V</kbd> still opens Whisptastic. For <kbd>Right Ctrl</kbd> alone the relay temporarily asks the
  terminal for kitty keyboard flags 2, 8 and 16 on top of the agent's own flags, translates every other key back to
  what the agent asked for and restores the agent's flags on exit, <kbd>Ctrl+Z</kbd> or when switched off. While it listens for <kbd>Right Ctrl</kbd>, in these terminals and
  in those served by the Right Ctrl service, it also switches focus reports on (off again on exit). Whenever such a
  report says the focus came back within 0.1 s of leaving, whether the relay or the agent switched the reports on, and
  `DISPLAY` is set outside SSH, the relay asks that X server whether it is XWayland and, if so, which window has the
  keyboard, and nothing else. The only key it creates itself is the agent's editor key, and only after a finished
  dictation.
  While your own editor from that key is open, it tells the dictation daemon, and the relay
  waits with its key until that editor is closed, so the key never lands in nano or vim. For Aider it also waits while
  Aider answers (its terminal is in line mode), runs a program (`/run`, `/test`, a lint) or asks a yes/no question (the
  last line it printed contains `(Y)es/(N)o`), so the key never lands in that program or in the answer. The editor only
  fills a file whose name matches the agent's draft (`<13 digits>.md` for OpenCode, `tmpXXXXXXXX.md` for Aider,
  `antigravity-prompt-<digits>.txt` or `jetski-prompt-<digits>.txt` for Antigravity CLI, `pi-editor-XXXXXX/prompt.md`
  for Pi, `omp-editor-<16 hex digits>.omp.md` or `.md` for OMP, `grok-prompt-<UUID>.md` for Grok Build) in the session's private folder. Any other file it opens in your normal editor, unchanged. A paste start marker only
  counts while the agent has bracketed paste on, so pasted text cannot switch the key filter off. One limit stays: over
  SSH or in tmux, <kbd>Esc</kbd> followed at once by <kbd>Ctrl+V</kbd> can arrive as the same bytes as <kbd>Ctrl+Alt+V</kbd> and open Whisptastic.
- **Key notice** (`~/.local/state/whisptastic/key-notice`, `0600`, folder 0700, not following a symbolic link): one line
  per kind of terminal that already got the notice that it cannot send the extra key, at most 64 lines. It holds
  terminal names like `vte+tmux`, nothing you typed. `whisptastic --key-test` prints only printable characters of what
  arrived, so escape sequences never reach your screen.
- `whisptastic-agent claude`, `opencode-voice`, `aider-voice`, `agy-voice`, `pi-voice`, `omp-voice` and `grok-voice` point `TMPDIR` at a private folder in the same memory, because
  the agent writes its draft file there. Programs the agent runs inherit it. OpenCode needs an extendable `OPENCODE_CLI_CONFIG_CONTENT` for the extra editor shortcut. `opencode-voice` normally starts OpenCode with a
  private server (`--standalone`) that ends with the session, unless a server was already specified. In standalone mode OpenCode's background service does not keep that folder
  or the relay's environment. `$XDG_RUNTIME_DIR` is small (usually 10 % of RAM), so a build with very large
  temporary files can fill it. For such a job, set `TMPDIR=/tmp` in front of that command.
- **Dictionary** (`~/.config/whisptastic/dictionary.txt`, `0600`, written atomically). Only a regular file of at most
  64 KiB is read, without following a symbolic link, and lines with control or invisible format characters are
  ignored. Replacements run before the check that turns a leading `/`, `!` or `#` into plain dictation text, so an
  entry can never make the agent run a command. The Whisper hint goes into the recognition sandbox in a nameless file,
  no shell. No command line holds it, so other users of the same computer do not see it in the process list
  (`/proc/<pid>/cmdline`). Do not put secrets in the dictionary.
- **Desktop check** in the settings: to warn about a taken key, Whisptastic asks KDE (`gdbus`, kglobalaccel) or GNOME
  (`gsettings`) which shortcut uses it. Read only, with a 2 s limit, nothing is changed.
- The dictation window and the relay mark themselves not dumpable and disable core dumps, so other programs cannot read
  their memory or files through `/proc` and a crash does not write process memory to disk. The relay does this after
  starting the agent, so the agent itself is not affected. The sandboxed recorder and recognizer are marked so that the
  system writes no crash report about them either. With a hard core dump limit of 0 that mark cannot be set: the system
  journal can record command lines, environment, open file names and mounts, none of which hold dictionary words or
  spoken text.
- The live level uses the ongoing recording. The separate microphone test starts its own recording.
- **Window state** (whisptastic-agent claude, codex-voice, opencode-voice, aider-voice, agy-voice, pi-voice, omp-voice, grok-voice): the relay tells the window when a last
  dictation is available (`{"state":"again"}`), forwards terminal <kbd>Right Ctrl</kbd> and <kbd>Esc</kbd> events before handover
  (`rctrl_tap`, `rctrl_release`, `rctrl_pause`) and, after the text line, reports how the handover goes, as JSON lines on the
  window's stdin (`{"state":"late"}`). When the agent ends, the relay says so (`{"state":"agent_gone"}`). The window takes only twelve known states and two reasons, at most 256 bytes per
  line and 4 KiB per read; anything else is dropped, terminal key lines are ignored after handover and handover states
  before it. The agent's
  name it shows comes from its own `--host`, never from these lines. The relay writes without blocking: a window that
  does not read counts as closed, then a desktop notification takes over. The window runs in its own session, so
  <kbd>Ctrl+Z</kbd> in the agent cannot stop it with the microphone lock held; it gives up the lock and the microphone as soon
  as the text is out. Before the relay stops (<kbd>Ctrl+Z</kbd>) or ends, it closes the window, waits until it is gone and
  kills one that hangs for 1.2 s. It leaves a window that stays open because the agent ended. A window that hangs while the relay runs on can record on until then,
  and one whose relay is killed at that moment too, but for at most about 15 minutes. A killed or crashed relay counts
  like an ended agent: the window stays if it has a recording or a text, and a hands-free recording goes on with the
  microphone on until you finish or discard it, for at most about 15 minutes.
- **Ready window:** after a dictation the relay starts one window process for the next one (`voice.py --spare`). Until
  the dictation key it shows nothing on the screen, opens no microphone and holds no lock, audio or text. The key press
  sends it one line (`open`, `tap` or `hold`); it answers with one byte before it takes the dictation lock. If a program
  file, the settings or a file in `~/.config/gtk-4.0` (linked subfolders aside) changed since it started, the relay kills
  it without sending the line. If the desktop language changed, it ends by itself without an answer. In both cases, and if no answer comes
  within 0.2 s, it is gone before the relay starts a fresh window. It serves one dictation, and ends with the relay (also
  when that is killed) or after 10 minutes.
- **Error sound:** On Linux, `/usr/bin/pw-play` plays one of three bundled `.oga` files, outside bubblewrap. It gets a fixed path
  built only from the three known choices (never from text in `settings.json`), no shell, `/` as working folder,
  only `XDG_RUNTIME_DIR` and `PIPEWIRE_RUNTIME_DIR` from the environment, and no user data. It is not network-sandboxed.
  On macOS, `/usr/bin/afplay` plays macOS's built-in alert sounds (`Tink.aiff`, `Basso.aiff`, `Sosumi.aiff`) with the
  same fixed table.
- **Hand-over** to the agent goes through a private pipe as JSON `{"version":1,"text":"…"}` (or `{"version":1,"again":true}`
  to repeat the relay's last dictation). Pi and OMP insert it with
  `ctx.ui.setEditorText()`. For the terminal agents the dictation daemon passes it on over its private socket, into their
  external editor file. Sending is always your key.
- During dictation and active hand-over, the relay filters <kbd>Enter</kbd> outside pasted blocks. While waiting for Aider or your own editor, it passes <kbd>Enter</kbd> through. Other keys reach the agent as usual.
  `agent-editor`, `codex-editor` and `draft-editor` also discard keys that arrive during the hand-over itself
  (`tcflush`).
- **Local state:** settings (and a backup if they are damaged), the shell integration answer and startup-file paths, and installer logs remain on disk.
- Device names are shown without control and bidi characters, so a device name cannot reorder or hide text. Look-alike
  names are still possible.
- Herdr's `agent.prompt` and `pane.send_text` write text **and <kbd>Enter</kbd>** without checking the session state. Whisptastic
  does not use them.
- Claude Code's built-in `/voice` uploads audio ([Anthropic docs](https://code.claude.com/docs/en/voice-dictation)).
  Whisptastic does not use it.

## Accepted residual risks

- The dictation window writes its text line to the relay with a blocking write. A text over the pipe buffer (64 KiB)
  while the relay is stopped from outside (SIGSTOP, not <kbd>Ctrl+Z</kbd>, which closes the window first) freezes the window
  until the relay runs again; × reacts again then.
- Through the PipeWire socket the recorder can reach the whole audio system. PipeWire runs in legacy access mode, and
  locking that down would affect every program.
- Programs of the same user are inside the trust boundary. Helper processes are dumpable again after `exec`. Their audio
  file descriptors would be readable for such programs via `/proc/<pid>/fd`.
- **Claude Code, OpenCode, Aider, Antigravity, Grok Build, `pi-voice` and `omp-voice`** use a named draft file. It lives in a private folder (0700) in memory and is
  deleted on close. While a program the agent left running still holds the folder's lock (`flock`), the folder and the
  text in it stay. The launchers remove such folders, and those of a crashed session, on a later start once no process
  holds the lock. OpenCode names the file after the current time, which is predictable, but only you can write to the
  folder.
- **Aider:** a few milliseconds pass between the relay's check that Aider waits at its prompt and the editor key. If
  Aider starts a program or asks a question in exactly that moment, the key reaches it. In a program it does what
  <kbd>Ctrl+X</kbd> <kbd>Ctrl+E</kbd> does there (bash opens your normal editor for the current line), the dictated text is never written
  into another file. Aider's yes/no questions are recognised by their text `(Y)es/(N)o`: a question in another form, of a
  later Aider version, would get the text as its answer. Nothing is sent, <kbd>Enter</kbd> stays yours.
- **Codex** chooses the place of its draft file itself: `$CODEX_HOME/editor/.tmpXXXXXX.md` (codex-cli 0.165.x; defaults to `~/.codex/editor/`) or
  `<project>/.codex/editor/.tmpXXXXXX.md` (codex-cli 0.177.x), project folder tightened to 0700 by `codex-editor` (never one that a link in the project leads to), file 0600,
  **on disk**. The launcher can create the home draft folder or set its permissions to 0700. It holds your current draft and the dictated text only for the moment of the hand-over, or for as long as
  your own editor is open after your own <kbd>Ctrl+G</kbd>. Codex then deletes the file. If Codex crashes, it can stay behind. On
  a copy-on-write or journaling file system deleted data can survive on the disk until it is overwritten. Use full-disk
  encryption if that matters to you. Audio never goes there, only the text.
- GPU access adds the amdgpu kernel driver to the attack surface. Keep kernel and Mesa up to date.
- If the agent ends during dictation, the active window can copy automatically after recognition. Without focus, or for text already waiting, use **Copy all**. Whisptastic itself provides the copied text, so it can disappear when that process ends. The Standalone mode notes below apply to it.
- Standalone mode: selecting text in the preview sets the Wayland primary selection. Plasma's clipboard history stores it
  only when its settings say so, which they do not by default: **Include in history: Text selected with the pointer or
  keyboard** in Plasma 6.8, **Text selection: Always save in history** in versions such as 6.2. When that is on, use the
  copy button without selecting anything.
- Standalone mode: a copy stays in the clipboard until something else is copied or you log out, also after the window has
  closed. Until then every program that can read the clipboard can read it, and the text stays in the memory of
  Whisptastic, which keeps running without a window, microphone or lock for it.
- Standalone mode: Plasma's clipboard history (Klipper) skips a copy from Whisptastic from Plasma 6.2 on, so the text
  reaches neither the history nor its file on disk. This is tested with Plasma 6.8.4; for the other versions it follows
  from their source code. It works through a marker Klipper uses for its own copies, so a later Plasma could change it.
- Standalone mode: Plasma before 6.2 (such as 5.27 in Ubuntu 24.04) and other clipboard managers can keep the copied text
  in their history and on disk, also after you copied something else. The same goes for texts copied with Whisptastic
  1.17.0 or older on any Plasma. The KDE password hint does not help there, because GTK hands it over empty. To remove such
  a text on Plasma, open the clipboard history (<kbd>Meta+V</kbd> or the clipboard icon in the panel), clear the whole history and
  log out: until then the text can remain in `~/.local/share/klipper/`. Entries marked with a star stay when you clear the
  history, so remove those one by one first.
- Standalone mode: a finished text stays in the memory of the preview window until you close it. Whisptastic itself
  never writes it to disk, but like any memory it can end up in swap or in a hibernation image, and after a copy a
  clipboard manager can write it to disk. After 5 minutes without a copy the window covers the text and drops its
  selection, so a middle click pastes nothing. Closing it drops the selection too. The cover protects against a glance
  at an unattended screen, not against someone using the unlocked computer: one click shows the text again.
- The app checks a model's size on every start. The SHA256 is only checked by `install.sh` (hashing 400 MB on every
  dictation would be slow). Someone who can write to `~/.local/share/whisptastic/models/` (or legacy
  `~/.local/src/whisper.cpp/models/`) could swap in a file of the same size. That folder belongs to your user only.
- **Right Ctrl service install (`sudo`).** Running `sudo … right-ctrl-service install` (including when `status` asks for
  an update) copies `keyservice.py` and `whisptastic-keys.service` from your user-writable Whisptastic folder into
  root-owned system folders (`/usr/local/lib/whisptastic/` and `/etc/systemd/system/`) and restarts the unit. A
  harmful program already running as your user (which sits inside the trust boundary and could also misuse `sudo` in
  other ways) could edit those source files beforehand so your `sudo` run installs them into root-owned files. A
  distribution package would avoid copying from a user folder, at much more packaging work; check the files in that
  folder before running `sudo` if you suspect tampering.
