# Changelog

All notable changes to Whisptastic. Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
versions follow [Semantic Versioning](https://semver.org/): MAJOR.MINOR.PATCH.

- PATCH (1.0.x): bug fixes without new behaviour.
- MINOR (1.x.0): new features, existing settings stay valid.
- MAJOR (x.0.0): breaking changes, for example a new format of settings.json or of the hand-over pipe.

## [Unreleased]

### Fixed

- **`kill` on an agent suspended with <kbd>Ctrl+Z</kbd> always reaches it.** In rare cases the terminal relay lost the
  signal, and the agent was only hung up without a chance to save.

## [1.19.0] - 2027-01-02

### Added

- **<kbd>Right Ctrl</kbd> alone in OMP (Oh My Pi).** Start it with the new `omp-voice` instead of `omp`. Dictations then
  go through the same terminal relay as in the other agents. Plain `omp` keeps its extension and <kbd>Ctrl+Space</kbd>.
- **Dictation in Grok Build.** `grok-voice` starts xAI's terminal agent with dictation. It uses Grok's minimal mode,
  the only one with a key for an external editor. Plain `grok` stays as it is.

### Changed

- **Updates switch over in one step.** Each version is installed into its own folder under
  `~/.local/share/whisptastic/releases/` and becomes active only when it is complete; the earlier one is kept. The paths
  you know keep working, and settings stay in `~/.config/whisptastic/`. The first update from an earlier layout is
  not yet one step: if it is killed or loses power, run the installer again from a fresh copy to finish it.
- **One background service owns dictation.** `whisptasticd` starts with the first dictation and ends when unused. A
  second dictation now names the agent that holds the first. A finished text stays in memory until the agent's draft
  holds it, instead of waiting in a file, and is dropped as soon as its terminal session ends.
- After the update, restart agent sessions that are already running: the old relay and the new editor adapters do not
  pass texts to each other.

### Fixed

- A terminal's own answer (colours, version, graphics) arriving while you hold Right Ctrl no longer pauses the
  recording.
- **<kbd>Right Ctrl</kbd> records under Sway.** Sway took the keyboard back from the window as soon as it opened, and the
  recording ended at once as "Too short". The window now keeps the keyboard there until it closes, so other windows
  take no keys while it is open.
- **Holding <kbd>Right Ctrl</kbd> records in the kitty of Ubuntu 24.04.** kitty 0.32.2 reports the key as let go right after
  it lost the focus to the window, and the recording ended at once as silent.
- **The first <kbd>Right Ctrl</kbd> hold after a start of WSL2 records.** Windows reported a press of <kbd>Left Ctrl</kbd> that nobody
  made, and the window opened paused and recorded nothing. That press is now ignored under WSL2.
- **The installer refreshes apt's package lists before it installs missing packages.** A new Ubuntu in WSL2 comes with
  lists that are months old, so the downloads failed and setup stopped with the same command again.
- Under WSL2 the installer no longer says that PipeWire is missing right after starting it.
- With the Right Ctrl service, <kbd>Right Ctrl</kbd> works again within about 2 seconds after you switch back from
  another user. It could take up to a minute.

### Security

- **The recording and recognition sandboxes can no longer reach the kernel keys of your login session.** A manipulated
  model or engine could have read, changed, or used them through `AF_ALG`. The filter that keeps the sandboxes away from
  Windows on WSL2 is now always loaded on x86_64 and aarch64, also when WSL2 is not recognized.
- **The Right Ctrl service no longer shows when real keys are pressed, disconnects absent users on rescan, and resists
  connection floods from other local users.** A program with a virtual keyboard could measure the times, not which keys;
  an inactive user stayed connected until the next lone Right Ctrl; and a flood could put the relay into long backoff.
  If you installed the service, run `sudo ~/.local/share/whisptastic/right-ctrl-service install` once more after the
  update.
- **A project can no longer change the permissions of a folder outside it.** With `.codex/editor` as a link, dictating in
  Codex set the linked folder to 0700.
- **On macOS, microphone IDs used as fallback labels are stripped of control and direction-override characters.**

## [1.18.0] - 2026-12-31

### Added

- **One command installs and updates Whisptastic.** `curl -fsSL .../get-whisptastic.sh | bash` fetches the latest
  release, checks its size and SHA-256 and runs its installer, without looking at the current folder. Releases are
  built, installed and opened on Fedora, Debian, Ubuntu and Arch before they are published.
- **The installer proves that Whisptastic opens.** Its last stage opens the installed window from the menu entry and
  through the terminal relay with a simulated Right Ctrl, then asks for the real key (<kbd>Enter</kbd> skips). If the window does
  not open, the earlier version is put back byte for byte. If only the key does not arrive, the new version stays and
  the last line names <kbd>Ctrl+Alt+V</kbd>.
- **Missing system packages are installed after a yes**, with the exact command shown first.
- **`whisptastic --version`** shows version and commit; the installer's first and last lines name both.
- The installer asks once whether <kbd>Right Ctrl</kbd> should also work in plain `claude` and `codex`.
- **<kbd>Right Ctrl</kbd> alone in every terminal that reports its focus, such as GNOME Terminal.** Terminals without the kitty
  keyboard protocol never report a lone <kbd>Right Ctrl</kbd>. An optional system service reads it from the keyboard and passes on
  only <kbd>Right Ctrl</kbd> and that another key was pressed: `sudo ~/.local/share/whisptastic/right-ctrl-service install` (also
  `status` and `remove`). It has no network, no access to home folders and writes no files, and serves only the user at
  the screen; only the terminal with the focus listens. With it <kbd>Right Ctrl</kbd> also works in tmux (`set -g focus-events
  on`), in Herdr inside such a terminal, and for Aider. Without it nothing changes. `install.sh` never installs it and
  says whether it is there; `whisptastic --key-test` checks it.
- **Windows through WSL2, experimental.** The one command also installs inside WSL2 on Windows 11. Setup offers to connect
  the Windows microphone after your yes, recognition runs on the processor, and a seccomp filter keeps the sandbox away
  from the Windows host. Checked only in a virtual Windows 11, not yet on a real PC.
- **macOS on Apple silicon, experimental.** `./install-macos.sh` in a source folder installs it; the one command does not
  cover macOS. The sandbox and the clipboard protect less than on Linux. Checked only on GitHub's hosted Macs, never on a
  real one.

### Changed

- OpenCode 1.x starts without dictation and reports that version 2 or newer is needed.
- Upgrades no longer remove the old VOX menu entry and icon or the 1.4.0 symbolic icons.
- **Less waiting after a long recording.** With the Parakeet models, finished pieces are recognized while you still
  speak, so from about half a minute on only the last one is left after the stop. A piece still being recognized at the
  stop is finished instead of started again. The Whisper models do the same on the graphics card, until a piece fails or
  takes more than 2 minutes; on the processor they still start after the stop.
- **Less waiting after a short recording on the graphics card.** With the Parakeet models, the speech engine loads while
  you speak instead of after the stop, unless the computer is short of memory.
- **GitHub repository moved to `TwinChoice/whisptastic`.** Existing source clones should update their remote
  (`git remote set-url origin https://github.com/TwinChoice/whisptastic.git`) before running `git pull`.
- **<kbd>Ctrl+Space</kbd> replaces <kbd>Meta+Space</kbd> as the preset extra dictation key** (<kbd>Ctrl+Alt+V</kbd> stays as the reserve, saved
  keys and `""` stay, and Settings › Dictation key can bring <kbd>Meta+Space</kbd> back). In an editor opened from an agent,
  <kbd>Ctrl+Space</kbd> goes to that editor while <kbd>Ctrl+Alt+V</kbd> still opens Whisptastic; in Aider, <kbd>Ctrl+Space</kbd> opens
  Whisptastic instead of typing a space. The installer checks <kbd>Right Ctrl</kbd>, then the extra key, then <kbd>Ctrl+Alt+V</kbd>, prints
  a one-line notice on updates without a saved key, and highlights keys as bold reversed blocks (or `[square brackets]`
  without colour). In the app, keys inside sentences use the `.voice-key` look, and `whisptastic --key-test` names
  input methods such as Fcitx 5 when <kbd>Ctrl+Space</kbd> does not arrive.
- **Lower CPU use while recording.** The window redraws 20 times a second, when new sound levels reach the meter, not
  with every screen frame. The level bars also move evenly in the small view.
- **CPU dictation can finish sooner when the speech engine detects heavy load at startup.** During a large build,
  for example, the engine can let its threads sleep while they wait for each other. If it detects no heavy load,
  the threads wait as before.
- **Lower CPU use while the finished text is shown.** The window no longer redraws for a hidden progress bar.
- **Cleaner windows with far less text.** One line says what is going on, the footer shows only the keys that work at
  that moment, and Space modes are chosen in Settings or with <kbd>M</kbd>. Settings shows a second line only when there is
  something to say, help cards are short and a new one lists all keys of the window. Warnings about losing audio or
  text and about the microphone stay visible, with the way out.
- **Shorter notifications, key test and installer.** A notification's title says what happened. The installer prints
  one line per passed stage; the full output and summary appear on a fault, an open step or with `--check`.
- **Whisptastic and the agent launchers start with less work.** The installer compiles the Python files once instead of
  every start compiling them again. After an upgrade of the system Python they compile at each start, as before, until
  `install.sh` runs again.
- **The next dictation in an agent starts recording about twice as fast.** After a dictation the terminal relay keeps one
  unseen window ready, with the microphone off, so fewer first words are lost. It uses about 26 MiB for up to
  10 minutes.
- `install.sh` and `./install.sh --check` start far fewer processes and need about half the processor time when little or
  nothing has changed.
- The installer now probes `bwrap` with the exact sandbox flags from `backend.py`, counts a failure as open, and on
  Ubuntu 24.04 offers to install a copy of Ubuntu's `bwrap-userns-restrict` AppArmor profile with `mediate_deleted`
  added (LP #2072811, so Flatpak apps can still save files and settings, with notice and undo command) without
  disabling system-wide protection. When recording fails because `bwrap` cannot set up user namespaces, the window
  names the sandbox and the fix in English and German.
- The installer builds the GPU engine only on a computer with an AMD graphics card, the only kind Whisptastic uses.
- **A first install waits less and survives bad Wi-Fi.** The model downloads while the speech engine builds instead of
  after it. If a connection drops or stalls, the build fails, you press <kbd>Ctrl+C</kbd> or the installer is killed,
  the next run resumes from the saved bytes, even if they are still in the download folder. If the resumed file
  fails its SHA-256 check, setup retries once from byte zero. Setup names any download folder that needs write access
  and leaves unrelated transfers alone. Model downloads, `git clone` and `get-whisptastic.sh` guard against stalled connections
  and retry transient network or HTTP 429/5xx errors (a model download does not retry a connect timeout or a stall before
  the first byte), `install.sh` ignores `~/.curlrc`, falls back to byte 0 if a server refuses byte ranges, checks free
  space for requested models before building (counting saved partials), deduplicates `--model` flags, refuses a
  non-regular `engine/build.log`, and cleans stale engine link temporaries on rerun. `get-whisptastic.sh` also removes
  its temporary folder on `SIGHUP`/`SIGINT`/`SIGTERM` and refuses a symlink at `~/.cache/whisptastic`.
- The unit tests are no longer installed with the program. They run when a release is built, and as
  `./install.sh --self-test` from a source folder.
- The last lines say what was proven, which commands were removed and what replaces them, and that running agents need
  a new terminal.

### Fixed

- **The microphone menu, the dictation window and the settings show the same devices.** An answer from PipeWire that
  arrives late no longer overwrites a newer one, and the settings also take over an answer the window asked for.
- Antigravity CLI 1.6.5 draft names are recognised when handing text to the editor.
- The waveform in the dictation window follows the voice for the whole recording. It no longer goes flat after
  speaking without a pause, or with a microphone that carries hum, rumble or a DC offset, and hum or room noise
  alone no longer shows as a voice.
- **Holding <kbd>Esc</kbd> no longer discards a long recording in a Pi or OMP terminal that reports no key release.**
  A held key counts as one press at most. For <kbd>Esc</kbd> typed in such a terminal, the two presses that discard must
  be at least 1 s apart.
- An <kbd>Esc</kbd> or <kbd>Backspace</kbd> held while the dictation window loses and regains the keyboard, as when the
  settings close, no longer answers the "Discard?" question. The question goes and the next press asks again.
- Closing the settings while no microphone is found no longer replaces the instruction of a waiting "Discard?" question.
  The microphone message follows once the question is gone.
- **A failed handover no longer costs the dictation.** If the relay cannot store or find the text before the
  editor confirms the draft write, the window shows the text to copy.
- **A recording stopped at the 15-minute limit can be transcribed.** If the last block of audio arrived after the
  limit, every attempt to recognize the recording was refused.
- **No missing or cut-off section without an error.** With Parakeet models, a section the engine skipped or broke off
  while reporting success was left out of the text or shortened. It is now recognized again, on the processor if the
  graphics card failed, and if that is not possible, the recording is kept and an error is shown.
- **The installer checks the tools where recording runs them.** A tool such as `bwrap` or `pw-record` found only
  elsewhere on `PATH` passed setup, and recording could then fail. Setup now requires `bwrap`, `pw-record`, `pw-dump`,
  `prlimit`, `setpriv` and `findmnt` in `/usr/bin`.
- **The installer says when Python is too old.** Recognition needs Python 3.12 or newer. On an older system, such as
  Debian 12 or Ubuntu 22.04, the install succeeded and the first recording failed. Now it stops before changing anything.
- **Help that works after the one-command install.** Messages and guides name the installed copy,
  `~/.local/share/whisptastic/install.sh`, instead of a `./install.sh` that is not in your folder.
- **A missing or damaged program file gets advice that works.** The installed `install.sh` stopped with shell errors,
  reported success, or said to run itself again, although it has no second copy to restore the file from. Now it names
  the file and the install command. It also stops when a file it uses itself has changed since it was installed,
  instead of putting a damaged launcher over the good one, or when it has no list of its files left to check them
  against. Any other changed program file is an open item in `--check`. Its own `backend.py` and `i18n.py` run only
  after they match that list, also for `--list-models`. A file of your own that hides a Python module, such as a
  `json.py`, or an edited `backend.py` is named itself, not an intact file beside it.
- **Unreadable files are named as unreadable.** The installer explains how to restore access instead of calling them changed or printing a shell error.
- **A linked install manifest is left alone.** If `~/.local/share/whisptastic/.install-manifest.sha256` was a symlink,
  `./install.sh` replaced it with a regular file without a word. Now it stops before changing anything and names the link.
- **Offline Codex startup.** The relay retries the editor key while Codex is loading, so a pending dictation can be taken once the prompt is ready.
  A repeated key that Codex reads after the dictation was already handled opens no editor, and your own
  <kbd>Ctrl+G</kbd> still opens yours.
- With Parakeet models, a long stretch of steady noise after speech is now shortened before recognition, so quiet words
  before it are lost less often. Speech that never rises clearly above the noise under it is not trimmed, but very faint
  words more than a second after louder speech can still be cut.
- **An agent still starts by its own name where the relay cannot run.** With an unusual runtime folder or home folder
  path, the launcher used to stop with a message. It now says why in one line, names `command NAME` and
  `WHISPTASTIC_NO_RELAY=1`, and starts the program without dictation. A home folder path with `@`, `:` or `,` works
  with dictation. `codex-voice` does the same when `XDG_RUNTIME_DIR` is not an absolute path.
- A program the agent left running keeps its temporary folder; a later start removes it once nothing uses it.
- `claude 2>file` sends error output to the file again behind the relay, and so does redirecting it to another
  terminal.
- An agent started with error output closed (`2>&-`) can write errors again: to the terminal in a terminal session,
  otherwise to `/dev/null`. It used to get the launcher's own script there, so its errors were lost and it could fail.
  `whisptastic` itself no longer turns its exit status into 120 there.
- `kill %1` or `kill -HUP %1` ends an agent suspended with <kbd>Ctrl+Z</kbd>. The relay used to stop again and
  leave the job standing.
- Claude Code gets the dictated text also when the path of `$XDG_RUNTIME_DIR` goes through a symbolic link.
- Closing the terminal or logging out leaves no temporary folder behind. An agent that ignores the hang-up sees its
  terminal end, as it would without the relay, and a dictation it has not taken stays in the window.
- On GTK versions older than 4.20 (including 4.16 to 4.19), the window stylesheet now resolves to the same light or
  dark theme as the drawn waveform, live dot and settings level meter.
- **A killed GPU engine build no longer blocks the next installer run.** Leftover temporary GPU build and stamp files
  inside the engine folder are removed on the next run instead of stopping with a conflict. The engine and the models
  are now written to disk before the installer counts them as complete, so a power cut cannot leave broken ones behind.
- **A dictation window that hangs no longer records on after <kbd>Ctrl+Z</kbd> or the end of the agent.** The terminal relay
  waits until the window is gone, and kills one that does not close within 1.2 s, before it stops or ends itself.
- **A double tap or double click starts one recording.** The second one used to stop what the first had started. Now a
  stop within 0.4 seconds of a hands-free start is ignored; letting go of a held key always ends the recording.
- **A second dictation no longer pauses the first.** Opened in another terminal, it took the keyboard and stayed for
  30 seconds; now a notification says that Whisptastic is already open. A window that shows an error no longer keeps
  other terminals from dictating.
- **Fewer texts get stuck on the way to the agent.** The editor key is not sent right after Esc, a small step of the
  clock or Ctrl+Z and `fg` no longer refuse the text, a text taken at the last moment counts as inserted, and one that
  is gone is reported at once.
- A tap of Right Ctrl stays a tap when the keyboard repeats keys early, and Enter pressed before Space is let go
  transcribes.
- **<kbd>Right Ctrl</kbd> with another key stays a shortcut when the keyboard repeats <kbd>Right Ctrl</kbd> once
  afterwards.** It no longer starts a hands-free dictation. <kbd>Enter</kbd> pressed in the short moment the text waits
  after <kbd>Esc</kbd> no longer sends your draft without it.
- A recording stopped before the microphone delivered sound is called too short instead of incomplete, and speech
  recognition that the system's sandbox rules block now names the fix.
- The draft is separated from earlier text by exactly one blank line, and when the disk is full, no part
  of a dictation stays behind.
- **The dictation window appears at once when PipeWire does not answer**, not only after more than 3 seconds. The name of
  the microphone follows as soon as it is known, and a recording begins then, unless a held key was let go or any key
  pressed meanwhile (within 0.4 s of a hands-free start only <kbd>Esc</kbd> and <kbd>Backspace</kbd> count), or about 3
  seconds have passed.
- **A key that starts a recording no longer freezes the window for up to 3 seconds when PipeWire does not answer**, and a
  second press during that time no longer leaves the microphone on.
- **The microphone menu and the settings no longer freeze the window for 3 seconds or more when PipeWire does not
  answer.** They show the microphones it named last and no longer claim that there are none. A recording and the
  level test ask PipeWire every time; the level test gives up after 3 seconds, so the microphone never comes on late.
- **“No microphone found” goes away once the window finds a microphone again.** It stayed on screen until the next
  recording.
- **Nothing records while the dictation window is hidden.** With Settings open in its place, a tap of Right Ctrl in the
  terminal started the microphone unseen.
- **A typing mistake in `settings.json` no longer costs all settings.** The next change in the app replaced a file it
  could not read; now that file stays beside it as `settings.json.broken`. A linked `settings.json` stays a link.
- A script named `claude` or `herdr` that calls `whisptastic-agent` no longer starts it over and over. It stops with a
  message that names the script.
- **A model download continues after a dropped connection** in the same run, up to four times,
  instead of failing at the first one.
- **The installer no longer hangs on a connection that stands still.** The release, model and speech engine downloads
  give up after 30 seconds almost without data, and a model download then continues where it stopped.
- **Settings and the dictionary leave room on low screens**, such as a laptop with large scaling. They used to fill the
  whole height, with no space for a desktop panel; now their lists are shorter there and scroll.
- **CPU recognition no longer stalls when another program is busy.** The default thread count, the settings spinner and
  the recognizer command now cap threads to usable physical cores (leaving one logical processor free when logical
  threads equal cores from 4 up, while keeping 2 on 1 core / 2 threads and 3 on 2 cores / 4 threads); saved higher
  values are capped in use without rewriting `settings.json`.
- Relay cleanup keeps waiting text when the system cannot check whether its relay is still running.
- **<kbd>Ctrl+Z</kbd> gives the shell back at once beside a program that keeps printing.** A download or log that the
  agent left running could keep the relay reading for as long as it printed, so the shell prompt never came. The relay
  now stops after the agent's own last output and passes the rest on after `fg`.
- **An agent's last output is no longer cut off on a slow terminal**, such as over a slow SSH link. The end of what it
  printed before exiting, often the codes that switch terminal modes back, could be dropped.
- **The dictation window closes promptly after handing text to a terminal agent** even while the relay's start-up or
  Right Ctrl service retry timer is pending, instead of waiting for that timer to expire before checking delivery or
  showing late and not-taken notices.
- On GTK older than 4.16, such as on Ubuntu 24.04, the window draws with its background and colours again.
- **Skipped quiet parts are no longer silent.** The window warns when it skips a very quiet part of a long recording;
  when the text goes to an agent, a desktop notification warns too.
- **Show text responds to <kbd>Enter</kbd>** when its button has the focus on a covered preview.
- **Whisper works on Ubuntu 26.04.** The sandbox no longer depends on the system copy tool's libraries.
- Recording failed on PipeWire versions older than `--sample-count` (such as Ubuntu 24.04 with PipeWire 1.0.5 and
  Debian 13 with PipeWire 1.4.2): `pw-record` now receives `--raw` and `--sample-count` only when `pw-record --help`
  supports them.
- **Open Settings no longer stand still while the device list is read.** Every 2 s the window stuttered with many audio
  devices, and froze for 3 s when PipeWire did not answer.
- The docs no longer call <kbd>Meta+Space</kbd> free on KDE Plasma, where it can open the desktop search.
- On a Fedora without the `gobject-introspection` package the installer stopped at PyGObject; the Fedora package list
  now names it.
- **Holding <kbd>Right Ctrl</kbd> in Herdr records until you let go.** Herdr reports the keys still down as let go when its
  terminal loses the focus, which the Whisptastic window takes: every hold ended at once with "Too short".
- **Holding <kbd>Right Ctrl</kbd> in Ghostty records until you let go.** Like Herdr, Ghostty reports the key as let go when the
  Whisptastic window takes the focus. Leaving Ghostty with the key just pressed no longer counts as a tap either.
- **<kbd>Right Ctrl</kbd> pressed in another window no longer opens Whisptastic from xterm under sway or from zellij.** Both report
  a focus they do not have. With the Right Ctrl service, zellij therefore never listens: use <kbd>Ctrl+Alt+V</kbd> there.
- **<kbd>Right Ctrl</kbd> with another key no longer types `;5~` into a shell in Herdr.** Herdr now gets F25 only for a tap or a
  hold of <kbd>Right Ctrl</kbd> alone.
- **In kitty, the next <kbd>Right Ctrl</kbd> hold or tap after a hold opens Whisptastic again.** When the Whisptastic window took
  the focus before the key was let go, kitty reported the next press as a repeat, which was ignored. This also holds for
  the first press in an agent started afterwards, or running in another tab or split of the same kitty window.
- **A microphone or recognizer failure keeps the recording.** The window stays paused and <kbd>Enter</kbd> processes what was
  recorded.
- **Long recordings keep far more of what was said and need less memory.** They are recognized in pieces cut at
  pauses. The recognizer can still skip a sentence now and then: 1 of 194 in a 15 minute test with a computer voice.
- A held key waits instead of ending the dictation, invisible characters are removed instead of discarding the text,
  and a full memory folder is named as the cause.
- The waiting text of a killed terminal relay is removed by the next dictation key in a relay terminal or the next
  relay start. A recognizer crash leaves no report unless the hard core dump limit is 0.
- **Dictionary words are no longer on a command line.** While Whisper ran, other users of the computer could read them
  in the process list, and with a hard core dump limit of 0 a crash of the recognizer still wrote them to the system
  journal. Such a report no longer contains them.
- An update that is cut off partway still starts and can be installed over.
- Pi and OMP keep a finished text they could not insert; the next use of dictation inserts it.
- **The standalone window no longer throws away a text nobody copied.** It closed after 5 minutes without a notice. Now
  it hides the text and keeps it until you close the window; **Show text** brings it back. Copying only a part no longer
  closes the window after 45 s. An open preview blocks neither the next dictation nor an update.
- **A copied text no longer disappears from the clipboard.** It was cleared after 45 s, together with the window. The
  window still closes 45 s after you copied everything, but the copy now stays until you copy something else or log out.
  Until then other programs can read it, and Whisptastic keeps running without a window for it.
- **A copied text no longer lands in Plasma's clipboard history and its file on disk** (Plasma 6.2 and newer, tested with
  6.8.4). The KDE password hint had no effect, because GTK hands it over empty. Texts copied with earlier versions are
  still in that history; [security.md](docs/security.md) says how to remove them.
- The installer names a full disk, a failed download leaves no folder behind, and one user's terminals cannot keep
  another user from the Right Ctrl service.
- Starting Whisptastic no longer prints the `GLib.unix_signal_add is deprecated` warning.
- **A dictation behind a terminal launcher is no longer lost when the agent ends or crashes.** The window stays, and
  <kbd>Enter</kbd> copies the text to the clipboard. Before, the recording disappeared without a message. With nothing
  recorded yet, the window closes.
  The line saying that the agent ended stays through a "discard?" question, when sound arrives and while the text is recognized, and an agent
  that ends just as the text is finished no longer turns a clean close into an error or, without layer shell,
  crashes the window.
  Without layer shell the text then stays in the window. It comes back to copy if the agent ends before taking it or a
  new dictation replaces it.
  An agent told to end (SIGTERM, SIGHUP) while the relay's editor key is still queued no longer takes the text with it.
  If it is still running after 10 s, it gets the text; what you typed reaches it either way.
- **One press no longer discards a long finished text.** In the preview, from 30 s of audio and until the whole text is
  copied, <kbd>Esc</kbd> and × ask for a second press.
- **A killed or crashed terminal launcher no longer takes the dictation with it.** A recording stays in the window, and a
  finished text that could not be handed over is shown with **Copy all**.
- **An unexpected error no longer drops a recording.** Any failure except silence now keeps what was recorded.
- **A late <kbd>Esc</kbd> in the Pi or OMP terminal no longer drops the finished text** that arrives as the window closes.
- A paused recording no longer expires after 8 hours.
- **<kbd>Esc</kbd> in the Pi or OMP terminal asks before it discards a long recording**, as <kbd>Esc</kbd> in the window does.
- Pi and OMP also keep a text they could not insert when you start a new session or switch to another one.
- Setting the clock back no longer deletes the waiting text of a running terminal agent.
- A read-only folder left in an agent's temporary folder no longer keeps that folder, with its text, after the session,
  or changes the agent's exit status.
- `aider-voice` and `opencode-voice` start inside another agent's session instead of refusing to "call itself".
- A second installer started while one runs now stops with a message.
- The update works after your home folder was renamed.
- `--no-shell-integration` also reaches the startup files of a shell with its own `ZDOTDIR` or `XDG_CONFIG_HOME`.
- `right-ctrl-service remove` finishes when the program folder is already gone.
- The next finished install removes the copies an installer killed with `kill -9` left behind.
- A launcher started from a shell inside another agent keeps your own editor for <kbd>Ctrl+G</kbd>.
- The language of the desktop now wins over the language of its formats: an English desktop with German formats stays
  English.
- **Open file** in Settings also opens a dictionary that is not UTF-8 or too big, so you can repair it.
- Settings keeps saying why a dictionary is not used, says when a deleted entry could not be saved, and shows the
  warning about the desktop shortcut only once.
- The keyboard focus ring stays visible with the pointer on a button, and shows on the selected drop-down row.
- Odd data from PipeWire no longer stops the microphone list.
- `--no-shell-integration` counts as your answer: a later install no longer asks about shell integration.
- <kbd>Ctrl+C</kbd> at the installer's last question says that everything is installed, not that it was partly updated.
- A recorder that will not end no longer counts as a finished recording: what was recorded so far stays in the window.
- The heading and the last button of the microphone menu follow a change of the interface language at once.
- The microphone menu stays open with many devices, and a long list scrolls.

## [1.17.0] - 2026-12-21

### Added

- **Right Ctrl alone starts a dictation from the terminal.** In an agent started with a launcher (`whisptastic-agent
  claude`, `codex-voice`, `opencode-voice`, `agy-voice`, `pi-voice`), a tap of Right Ctrl opens Whisptastic recording
  hands-free and the next tap finishes; holding it for 250 ms or longer records until release and transcribes once.
  Right Ctrl with another key stays a shortcut for the agent, and Esc or leaving the window pauses without
  transcribing. It needs a terminal with the kitty keyboard protocol (tested in Konsole 26.12 and WezTerm) and an agent
  that asks for it; elsewhere Ctrl+Alt+V and the extra key work as before. The relay asks the terminal for all keys as
  escape codes while the agent runs and translates every other key back to what the agent asked for. The settings switch is now called **Right Ctrl dictation** and covers the
  window and the terminal.
- **Right Ctrl reaches agents inside Herdr.** Herdr 0.9.5 drops a modifier key pressed alone. When Whisptastic starts
  Herdr (`herdr` with the shell integration, or `whisptastic-agent herdr`), a small relay around it passes Right Ctrl on
  as F25, which the dictation relay in the pane reads as Right Ctrl, so tap and hold work there too.
- **`whisptastic --key-test` checks Right Ctrl alone.** After the dictation key it asks for a tap of Right Ctrl and says
  whether the key and its release arrive, and which multiplexer keeps it.
- **Plain `claude`, `codex`, `opencode`, `aider` and `agy` can start with dictation.**
  `./install.sh --shell-integration` adds a marked block to `~/.bashrc` and `~/.zshrc` and a fish file in `conf.d`,
  after backing up each startup file. In shells opened afterwards these commands start through their launcher, behind
  the dictation relay, without typing `whisptastic-agent` or a `-voice` launcher. Pipes, scripts, `--version`, `--help`,
  `-p` and management subcommands go straight to the program, and Herdr still recognizes the agent in its pane.
  Plain `herdr` starts through `whisptastic-agent herdr`; commands that only talk to its server go straight to it.
  `./install.sh --no-shell-integration` takes it out again, `./install.sh --check` reports it. Pi and OMP keep their
  extensions.

### Changed

- **Clearer, staged installer output (`install.sh` and `--check`).** Both modes now open with the installed version
  and an overview of what gets installed (plus a `This run:` summary on install), print eight numbered stages (`== 1/8`
  to `== 8/8`), display `$HOME` as `~` in messages, group program and launcher file results, collapse optional models
  and missing agents into concise `info` lines, and end with an eight-stage summary of what is still open. Long build
  and model steps write tool output to `~/.local/share/whisptastic/engine/build.log` with a live progress line in
  colour terminals (plain text with no escape codes in pipes, `NO_COLOR`, or `TERM=dumb`), print the last 20 log lines
  on failure, and print a safe `stop` summary on Ctrl+C before terminating by `SIGINT`.

## [1.16.0] - 2026-12-18

### Added

- **Right Ctrl dictates in the active Whisptastic window.** A short tap starts hands-free recording, and the next single
  press stops it. Holding the key for 250 ms records until release and then transcribes once, locally. It works only
  while a Whisptastic window has focus, is on by default, and can be switched off with **Right Ctrl in window** in the
  settings.

### Fixed

- **Hands-free dictation keeps recording through shortcuts.** A shortcut such as Ctrl+C no longer ends a recording that
  was started with Right Ctrl.
- **Installer protects your own files when you move from the folder before 1.7.** A changed `claude-editor` stays as it
  is, with a note, and only files proven to be Whisptastic's own are replaced or removed.

### Changed

- **The Claude launcher `claude-voice` is now `whisptastic-agent claude`, and its editor adapter `claude-editor` is now
  `agent-editor`.** The old names contained the product name of Anthropic. `install.sh` removes an old `claude-voice`
  from `~/.local/bin` and from the program folder when it is proven to be Whisptastic's own (install manifest or known
  checksum), keeps a changed file with a note, and turns an old `claude-editor` in the program folder into a forwarder
  so running sessions keep their Ctrl+G until they are restarted. The `claude-editor` is only replaced when the install
  manifest, the exact checksum of a released version or the forwarder itself proves it is Whisptastic's own; one you
  changed stays as it is, with a note.

## [1.15.0] - 2026-12-13

### Added

- **Terminal relay support for Antigravity CLI (`agy-voice`) and Pi (`pi-voice`).** Both harnesses are now wired into
  `bridge.AGENTS`, `bin/agent-voice`, `draft-editor`, `install.sh` and the `--key-test` launcher hints, so
  **Meta+Space** and **Ctrl+Alt+V** work behind the relay for `agy` and `pi` as well (using each agent's own `Ctrl+G`
  external-editor contract and a private session `$TMPDIR`).
- `draft-editor` and `bridge.open_in_private_folder` now validate nested draft subdirectories (such as Pi's
  `pi-editor-XXXXXX/prompt.md`) with `O_DIRECTORY | O_NOFOLLOW` and `0700`/owner checks at every directory level.

### Fixed

- **Installer data safety (`install.sh`):** Never deletes or overwrites a file whose content is not proven to be
  Whisptastic's own (verified against `~/.local/share/whisptastic/.install-manifest.sha256` or known shipped hashes and
  templates). Foreign files and symlinks at legacy cleanup paths (`vox.svg`, `herdr-voice.desktop`, old symbolic icons,
  `herdr-voice` launchers/extensions) are kept untouched; symlinks or foreign files at any install target abort in
  preflight before copying anything. Differing files from genuine pre-manifest Whisptastic installs are backed up to
  `~/.local/share/whisptastic/.bak.<timestamp>/` before updating.
- **Protected `whisper.cpp` directory & atomic engine switch:** `install.sh` no longer modifies or recommends deleting
  `~/.local/src/whisper.cpp`. It now builds `whisper.cpp` v1.9.5 into Whisptastic's own versioned directory
  (`~/.local/share/whisptastic/engine/whisper.cpp-v1.9.5-d1be6fde11ac`), verifies commit, clean tree, and built binary
  checksums, and switches `~/.local/share/whisptastic/engine/current` atomically only after the build succeeds. Models
  live under `~/.local/share/whisptastic/models/` (importing SHA256-verified legacy copies from
  `~/.local/src/whisper.cpp/models/` without modifying them); `backend.py` keeps a read-only fallback for pre-migration
  installs.
- **Installer self-test exit status:** Failed unit tests now count as failures separately from optional hints and open
  items, exit non-zero in both normal and `--check` runs, and print failure diagnosis plus the exact retry command.
- **Claude Code 2.1.341 & Codex CLI 0.177.3 compatibility:** `claude-editor` now accepts both `claude-<uid>` and
  `claude-host-<uid>` prompt folders inside Whisptastic's private `TMPDIR`. `codex-editor` now accepts both
  `$CODEX_HOME/editor` and `<cwd>/.codex/editor` (verifying user ownership, rejecting group/world-writable directories,
  tightening `.codex/editor` to `0700`, and requiring `0600` regular draft files).

### Changed

- **License switched to `GPL-3.0-or-later`:** Replaced `LICENSE` with the official GNU General Public License v3.0 text
  (Copyright (C) 2026 LabHali), added `SPDX-License-Identifier: GPL-3.0-or-later` headers to all source files, made
  `THIRD_PARTY.md` fully bilingual with complete system component listings (`util-linux`, `libnotify`, Mesa RADV,
  `pci.ids`, and non-bundled system fonts note; bundled KDE Ocean sounds remain `CC-BY-SA-4.0`), and updated
  `CONTRIBUTING.md`.
- **Installer diagnostics and UX:** Names first-install prerequisites (`git`, system Python, C++ build tools, internet
  access, compile step, ~416 MB default model) before work starts; diagnoses Wayland, PipeWire, bubblewrap user
  namespaces, and `PATH` (showing absolute launcher paths when `~/.local/bin` is not on `PATH`); instructs users to
  rerun `./install.sh` after starting Pi or OMP for the first time; and makes `--check` distinguish a fresh first
  install from an incomplete or broken installation.
- **Documentation (`docs/`):** Aligned English and German docs on hand-over confirmation differences (editor tools
  confirm the draft file was written; Pi and OMP confirm in chat after session/editor verification), default shortcut
  wording (`Ctrl+Alt+V`, check with `whisptastic --key-test`, `xterm` exception), tested platforms and versions,
  privacy wording, and own-data-only uninstall instructions. Added automated installer safety and lifecycle tests in
  `test_install.py`.

## [1.14.2] - 2026-12-10

### Fixed

- `RelayGuardTests::test_user_editor_runs_as_a_child_that_holds_the_lock` now starts its child editor wrapper via
  `subprocess.Popen` instead of `os.fork()` in the multi-threaded test process, removing the Python `DeprecationWarning`
  while keeping the same lock, exit-code and daemon checks.

### Changed

- Updated the subtitle in the README banner and GitHub social preview (`docs/assets/banner.{svg,png}`,
  `docs/assets/social-preview.{svg,png}`) from "Local voice dictation for coding agents" to "Local voice dictation for
  Linux" to match the local-first README.
- Documented the remaining `PyGIDeprecationWarning: GLib.unix_signal_add_full is deprecated` as a known upstream
  PyGObject 3.56.3 import bug in the troubleshooting docs (English and German) with the one-line reproduction
  `python3 -W error::DeprecationWarning -c "from gi.repository import GLib"` instead of suppressing warnings.

## [1.14.1] - 2026-12-10

### Fixed

- Holding **Esc** (key repeat) on a long recording no longer confirms its own discard question. You must release and
  press Esc again to discard.
- The 1-minute recording-limit warning (and muted-mic / release-key notices) no longer overwrite the close confirmation
  question while it is active.
- A second close or discard confirmation in the mini view always switches back to the standard view so the question is
  never hidden.
- The terminal relay now disables core dumps (`RLIMIT_CORE=0`, `PR_SET_DUMPABLE=0`) after spawning the agent, matching
  the dictation window without affecting the agent process.
- Security docs updated to list all seven relay states (`again` included) and the relay's core-dump hardening; usage
  docs clarify that the repeat arrow button is in the standard view.

### Changed

- README (English and German) now introduces Whisptastic as a local Linux voice dictation tool that works standalone or
  with local-model and cloud terminal agents, rather than leading with Claude Code.

## [1.14.0] - 2026-12-10

### Added

- **Last dictation again.** The relay of the terminal agents keeps the last dictated text in its memory only (never
  in a file, a log or a notification, gone when the session ends). The studio view offers it with key **R** or an
  arrow button in the header, as long as nothing is recorded yet: the same text goes into the agent's draft again,
  with the usual waiting rules. Only with the floating layer, because the hand-over needs it.
- `whisptastic --key-test` says when the shell it runs in has no dictation relay (`claude --resume` and other
  agents started without `claude-voice`, `codex-voice`, `opencode-voice` or `aider-voice` ignore the key), and
  names the launchers. It only sees its own shell and says so. The troubleshooting pages name the cause and the fix.

### Changed

- **Esc and the close button (×) no longer discard a long take at once.** From 30 s of audio, also while the text is
  being recognized, the first press asks "Discard 00:45 of audio? Press Esc or × again." and the second press within
  2.5 s closes, like Backspace already did. Shorter takes close at once, and so do errors, the hand-over and signals
  (SIGHUP, SIGINT, SIGTERM). Progress texts no longer paint over the question.
- The window and the relay talk two more lines: the relay tells the window `{"state": "again"}` when it holds a last
  text, the window asks with `{"version": 1, "again": true}`. Old windows and old relays ignore them.

## [1.13.2] - 2026-11-24

### Fixed

- The model catalog tests run again in every test run. Since 1.1.0 they were skipped by mistake together with the
  optional speech engine tests, which still need `VOICE_INTEGRATION=1`.
- A test covers Claude sessions started before 1.7.0 (old `HERDR_VOICE_CLAUDE_TMP` folder name), so the hand-over to
  them stays checked.
- The dictation window tests end, reap and close every window they start; the test run no longer shows
  `ResourceWarning`s.

## [1.13.1] - 2026-11-24

### Fixed

- The right settings column keeps its width in every GTK theme. With Adwaita the microphone and model fields were
  2 and 6 pixels wider than the other rows; their text now fills the column and ends in … when it is too long.
- No GTK warning when the Hardware row opens or closes; screen readers get its open state as GTK expects it.

## [1.13.0] - 2026-11-24

### Added

- A **Hardware** row in the settings holds the graphics card switch and the processor threads. It is closed when the
  window opens and shows the chosen hardware: the graphics card with its name, or the processor with its threads.
  Mouse, Enter or Space open it, an arrow button in the column of the i buttons shows that it opens, and screen
  readers hear the summary and whether it is open.
- The settings list scrolls, so the window is about 690 pixels high instead of about 1,020.

### Changed

- The main button text has higher contrast in the dark theme. In the light theme the accent, recording, success and
  warning colours are darker and stay readable on a white background, and the main button and its key hint get
  darker, not lighter, under the pointer. In the dark theme the hover colour is clearly lighter.
- The keyboard focus ring is clearly visible in both themes.
- The Space mode buttons in the dictation window that are not selected light up under the pointer, like other
  buttons.
- In the settings, every control in the right column has the same width and lines up at both edges; switches and
  number fields sit at the right edge. A drop-down text that just fits keeps a gap to the arrow.
- More even spacing in the settings and the dictation window, no text smaller than 12 pixels, and labels and headings
  at most semibold.
- README banner and social preview without glow; the banner has a neutral border.
- New screenshots in the README and the usage guide, English and German, light and dark.

## [1.12.1] - 2026-11-24

### Changed

- The info card for spoken symbols lists one line per sign with only the words to say, for example "backslash,
  umgekehrter Schrägstrich" for `\`. Spellings and German case forms ("back slash", "umgekehrten Schrägstrich") are
  still recognised.

## [1.12.0] - 2026-11-24

### Added

- Spoken symbols are built in, as in macOS and Dragon dictation: "slash", "forward slash" or "Schrägstrich" write `/`,
  "backslash" or "umgekehrter Schrägstrich" write `\`, "percent sign" or "Prozentzeichen" write `%`, with every
  model and without a dictionary entry. "Percent" alone stays a word. A new switch in the settings turns them off,
  and an own dictionary entry for the same words wins.
- A dictated slash joins the words next to it, as in dictation apps: "src slash main" becomes `src/main` and
  "docs slash setup.md" becomes `docs/setup.md`. Other symbols keep their spaces, a slash
  next to punctuation too (after a full stop or a colon), and a slash the model wrote itself stays as it is. Path dots
  and drive letters join: `../src`, `~/.config`, `C:\Users`.
- Setup guide: a short note on local models in OpenCode and Aider, with links to their own docs. Local models are
  not tested regularly.

### Changed

- Wordmark: "tastic" uses the exact colours of the mark's wave, mirrored: the wave runs from violet to teal, the
  wordmark from teal back to violet. The logo starts and ends in violet and meets in teal. README banner and social
  preview are rendered again.
- Setup and development docs list the hardware class and the tested versions without patch levels and build dates.

### Fixed

- Dictionary: a replacement may write symbols only, for example `slash -> /`. Before, every side needed a letter or
  digit, so a slash could not be added. A word alone still needs one, symbols are no spelling hint for Whisper.
  A dictation that is only such a symbol (`%`) now reaches the terminal agents too, instead of counting as silence.
  Text that starts with `/`, `!` or `#` still gets `Dictation: ` in front, so it never runs as a command.
- Dictionary: a replacement may change capitals only, for example `opencode -> OpenCode`. Parakeet has no spelling
  hints, so this was the only way to fix its capitals.
- A dictionary file that fails while it is read no longer stops the dictation, it is skipped like an unusable one.
  The settings show it as unreadable instead of failing to open.
- A long dictation full of quotes or backslashes no longer gets lost on its way to the terminal agent. JSON doubles
  these characters, which pushed a valid text over the transport limit; the limit now allows for that, also for Pi
  and Oh My Pi. The text limit itself is unchanged.
- A dictation right at the size limit that starts with `/`, `!` or `#` is no longer accepted first and dropped at the
  hand-over: the limit now counts the `Dictation: ` in front.
- Editor hand-over: the dictation window reports "done" only after the editor wrote the draft. If it could not, the
  window reports "not taken" and the next dictation key offers the text again. An editor that ends in between gives
  the text back as well.
- `claude-voice` no longer passes its private umask (077) on to Claude Code: files Claude writes into a project get
  their usual modes again, as with the other launchers.
- A leftover temporary file of a crashed hand-over no longer blocks the next one.

### Security

- Sandboxes: `/dev` is read-only and the GPU cache tmpfs has a size limit, so a hostile engine can no longer fill the
  memory with file contents through many files below the per-file limit.
- The engine reads the recording through a read-only file descriptor, so it cannot change the audio a CPU retry
  transcribes again.
- Settings are saved through a fresh private temporary file (`0600`, never through an existing file or link). After
  a failed write it is removed.
- The terminal relay no longer stops on a key sequence with an absurdly long number in it (more than 4300 digits,
  for example pasted junk), which ended the agent session.
- Security docs: Whisper's sandbox also contains bash and cat, only the dictation window is marked not dumpable, and
  Aider keeps its own history files. The note on memory limits now names exactly what is limited: the sandbox
  filesystems, not a helper's own working memory.

## [1.11.0] - 2026-11-23

### Added

- **OpenCode and Aider**: start them with `opencode-voice` and `aider-voice`, dictate with Meta+Space or Ctrl+Alt+V.
  The text lands in the draft through each agent's own external editor, as with Claude Code and Codex. OpenCode gets
  one extra editor key for the session, Ctrl+Alt+G, next to its Ctrl+X E, so a dictation never types a letter into an
  open dialog. Tested with OpenCode 2.4.0 and aider 0.86.2.
- While an agent's terminal does not take single keys (Aider while it answers), Aider runs a program or asks a yes/no
  question, a finished dictation waits (up to 10 minutes) and goes into the draft as soon as the prompt is back.
- **The dictation window stays until the text has arrived** (claude-voice, codex-voice, opencode-voice, aider-voice).
  After Enter it shows "Inserting …", "Waiting for <agent>" while the text waits, a neutral note after 2 seconds and a
  red "Not taken" with the way out after 6 seconds (measured: every agent took the text within 0.3 seconds). It
  closes by itself once the agent took the text, an error after 30 seconds or with ×. The keyboard goes back to the
  terminal right after Enter. On a red error one Esc closes both the agent's open dialog and the window, and inserts
  nothing; the text stays for 10 minutes and the dictation key (named in the error) inserts it. The microphone and the
  one-window lock are free at once. Desktop notifications remain only for windows you already closed.
- **Error sound**, new in the settings under General: Off, Bell, Error or Error, distinct (default), with a play button
  and an info card. It plays when a recording or dictation fails or a text is not taken, also in Pi, OMP and without an
  agent when the window shows an error. The three sounds come
  unchanged from KDE's Ocean sound theme 6.8.3 (CC BY-SA 4.0, see THIRD_PARTY.md) and are played with `pw-play`.

### Changed

- One table (`bridge.AGENTS`) holds each terminal agent's name, editor key and draft file. The relay takes
  `--agent NAME`; `claude-voice` and `codex-voice` use it as well.
- The relay starts Whisptastic with `--relay`: the window writes the text as one line and then reads the handover state
  as short JSON lines on its stdin (`bridge.Dictation`). The window runs in its own session, so Ctrl+Z in the agent
  closes it instead of stopping it. KWin keeps a layer focused when it gives up the keyboard, so the window maps
  itself again without keyboard focus; the window you came from gets the keys back.
- `opencode-voice` runs OpenCode with a private server (`--standalone`) unless you pass `--server`, so OpenCode's
  background service never keeps the session's private folder.

### Fixed

- The unit tests remove their settings folder in `$XDG_RUNTIME_DIR` again.

## [1.10.1] - 2026-11-23

### Changed
- New logo: the wave now ends in a recording dot inside a ring, with two fine rings that open towards the wave.
  "tastic" in the wordmark runs from violet to teal. Updated app icon, README banner and social preview.
- The app header uses a small-size cut of the mark (one ring, heavier wave) so it stays clear at 22 px.

## [1.10.0] - 2026-11-22

### Changed
- Dictation in Claude Code and Codex now opens with **Meta+Space** or **Ctrl+Alt+V** instead of Ctrl+G. `claude-voice`
  and `codex-voice` start the agent behind a small terminal relay (`relay.py`) that takes only these keys out and
  passes everything else through unchanged. The conversation stays visible while you dictate, in Claude's classic and
  fullscreen mode. Ctrl+Alt+V works in any terminal and in tmux, zellij, screen or Herdr, Meta+Space where the
  terminal reports the Meta key (see the table in docs/setup.md).
- **Ctrl+G** is the agents' normal external editor again. It opens the editor from `$VISUAL` or `$EDITOR` you had
  before (`nano` if none was set). Only the relay's own Ctrl+G after a finished dictation brings the text in.
- Pi and OMP listen to the same two keys.
- `install.sh` removes the Herdr key binding of earlier versions (backup next to the config, a symlinked config stays a
  symlink). It never reloads the running Herdr, it tells you to run `herdr server reload-config`. `--herdr` is no longer
  needed and only prints a note.
- While Whisptastic is open, Enter typed into the agent's terminal is held back, so the draft cannot be sent by
  accident.
- A tool the agent runs that asks for an editor (for example `git commit` without `-m`) now fails at once instead of
  waiting for an editor nobody sees.

### Added
- **Dictation key** in the settings: click and press a key to replace Meta+Space, or Backspace for none. Ctrl+Alt+V
  always stays. Keys the terminal needs itself are refused, and the settings warn when the desktop already uses a key
  or only terminals with the kitty keyboard protocol can send it. Claude and Codex use a new key at once.
- **Dictionary** (`~/.config/whisptastic/dictionary.txt`, editable in the settings): words become a spelling hint for
  Whisper, `heard -> Word` lines replace whole words after recognition with every model.
- **Key test** `whisptastic --key-test`: press the dictation key and Whisptastic tells you whether it arrives as its own
  key in this terminal. If not, it names the layer that keeps it (desktop shortcut, terminal, Herdr, tmux, zellij,
  screen) and the fix for the terminal it found, for example the WezTerm setting `config.enable_kitty_keyboard = true`.
- `claude-voice` and `codex-voice` notice when the terminal has no kitty keyboard protocol while the extra key needs it,
  and tell you once per terminal in a desktop notification that the key would only arrive as ordinary input there.
- Desktop notification (`notify-send`) when the agent did not take the text or the dictation failed. The text is kept
  and the next dictation key offers it again for 10 minutes.
- Keys that legacy terminals send like a key the terminal needs are refused as the extra key: Ctrl+Shift+D (arrives as
  Ctrl+D) and the like, Ctrl+Alt+C, D, Z and the other reserved letters, Ctrl+Alt+I, J, M, H (Alt+Tab, Alt+Enter,
  Alt+Backspace).
- While the editor you opened yourself with Ctrl+G is open, a finished dictation waits until you close it, so the relay
  never presses Ctrl+G into that editor.

### Fixed
- Fullscreen Claude (`"tui": "fullscreen"`) no longer shows an empty screen while you dictate.
- Pi and OMP no longer hang at start when `settings.json` or a locale file is a pipe instead of a regular file.

## [1.9.1] - 2026-11-22

### Added
- Social preview image for the GitHub repository (`docs/assets/social-preview.png`, 1280×640, rendered from
  `social-preview.svg`).

## [1.9.0] - 2026-11-22

### Fixed
- Without an agent, a finished dictation showed an error instead of the text. The preview now opens as intended.
- Backspace while Whisptastic waits for the keys to be released discards the text again, as documented.
- Whisper models no longer assume German when they are started from Claude Code, Codex, the Pi/OMP key or the app
  menu. Without `/voice de` or `/voice en` they detect the language themselves. Parakeet is unchanged.
- Changing the microphone during the level test keeps exactly one recorder running, and Stop really stops it.
- Microphones that need a moment for their first samples (Bluetooth) no longer lose the take, and a slow recorder
  shutdown under load keeps the audio instead of discarding it.
- `claude-voice` finds Claude Code wherever it is installed (native installer, npm, package), not only in
  `~/.local/bin`.
- The Herdr key finds `herdr` on `PATH` like the installer does, so it works when Herdr is not in `~/.local/bin`.
- Two `claude-voice` starting at the same moment can no longer remove each other's draft folder.
- An undelivered text of the Herdr key is deleted when its Claude session ends.
- Updating straight from a version before 1.7.0 leaves the old editor path as a forwarder to the new one, so Claude
  sessions started back then keep dictating.
- A wrong type in `settings.json` (for example a list as Space mode) falls back to the default instead of stopping
  the start.
- The interface language follows the system locale on Debian, Ubuntu and GNOME too (`/etc/default/locale`,
  `~/.config/locale.conf`).
- Home folders with spaces work in the menu entry and the Herdr key. Paths with quotes, `$`, `` ` `` or `\` are
  refused with a clear message.

### Changed
- License terms of [PolyForm Shield 1.0.0](LICENSE) explained in README and CONTRIBUTING: free to use, also at
  work, but not as a competing product.
- `install.sh` checks that the whisper.cpp tag points to the expected commit before building it.
- `install.sh --check` ends with exit status 1 while items are open.
- `install.sh` removes partial model downloads of an interrupted run.
- Docs: where an undelivered text waits, and that tools started inside `claude-voice` share its small temporary
  folder in RAM.
- New: `CONTRIBUTING.md`, issue forms. Ideas and bug reports are welcome as text, code contributions are not accepted.

## [1.8.0] - 2026-11-22

First steps beyond Fedora. Debian 13, Ubuntu 24.04 and Arch Linux are tested in containers (installer, unit tests,
speech recognition on the CPU). Recording, GPU and the interface are not tested there yet.

### Added
- The sandboxes find the system libraries where the distribution keeps them (`/usr/lib64`,
  `/usr/lib/x86_64-linux-gnu` or `/usr/lib`), the launcher finds `gtk4-layer-shell` the same way.
- `install.sh` detects dnf, apt and pacman and prints the matching package names. All checks look at commands and
  files instead of package names.

### Changed
- Ctrl+G is the default dictation key for Claude Code and Codex, it does not depend on terminal settings. Ctrl+Alt+V
  stays optional.
- `install.sh` no longer lists terminal or Claude key bindings as open items, they are optional.
- `install.sh`, launchers and internal error messages are in English.

## [1.7.0] - 2026-11-22

Codex support. Program, settings and launchers are consistently named `whisptastic`.

### Added
- Codex: `codex-voice` starts Codex with Whisptastic as its external editor, dictate with Ctrl+G. Measured with
  codex-cli 0.165.0: Codex keeps the conversation on screen during dictation, the text is appended to the draft,
  nothing is sent. New file `codex-editor`, host name `Codex`.
- `bridge.py`: shared part of the editor adapters (start Whisptastic, open the draft safely, append, drop keys typed
  meanwhile). `claude-editor` uses it as well.
- Tests for the Codex adapter and the shared draft hand-over.

### Changed
- Internal names moved from `herdr-voice` to `whisptastic`: program folder `~/.local/share/whisptastic/`, settings
  `~/.config/whisptastic/`, launcher `~/.local/bin/whisptastic`, extensions `whisptastic.ts`, environment variable
  `WHISPTASTIC_CLAUDE_TMP`. `install.sh` moves old settings, removes old launchers and extensions (only if their content
  is Whisptastic's) and switches the Herdr key binding, with a backup.
- Claude sessions started with `claude-voice` before 1.7.0 keep dictating, also through the Herdr key. Sessions
  started afterwards use the new names.
- One error message for both editor adapters (`editor.failed`).
- `install.sh`: the Herdr line is replaced literally and checked afterwards, paths are compared resolved
  (`pwd -P`), `--check` no longer writes a Python cache.
- `codex-voice` creates Codex' draft folder private (Codex itself follows the umask, measured 0755 under umask 022)
  and stops if it would call itself through a second copy in PATH.
- The "no recognition model" hint points to `./install.sh`.

### Fixed
- GPU name: `pci.ids` writes "Graphics" after the last model for some cards (for example
  "Radeon 740M / 760M / 780M Graphics"). Matching the GPU through the CPU name now works there too.
- A hardware test read the host's `pci.ids` instead of its test file.

## [1.6.2] - 2026-11-22

### Added
- `LICENSE` (PolyForm Shield 1.0.0), `THIRD_PARTY.md` (third-party components, licenses, attribution for NVIDIA
  Parakeet), `SECURITY.md` (private vulnerability reports).
- English documentation next to the German one, with a language switch at the top.
- Screenshots in `docs/screenshots/` (standard, mini, settings, English/German, light/dark matching GitHub's theme).
- Continuous integration on GitHub (`.github/workflows/tests.yml`): Fedora 44 in a container, GTK on a headless
  weston, checks of the shell scripts and the model catalog. Read-only permissions, action pinned by commit hash.

### Fixed
- Two tests silently needed an installed model and failed on a fresh system.

## [1.6.1] - 2026-11-22

### Fixed
- With several monitors Whisptastic opened bottom left instead of at the chosen position. KWin reports the monitor
  only once a surface shows something, and Whisptastic stayed fully transparent until it was placed, waiting for exactly
  that report. It now uses 1 % opacity until placed (not visible) and places itself again on every monitor report.
  Checked live on several monitors: all four positions in standard and mini view, and switching through the settings.
- When the sound stopped while the display buffer was half full, the level display froze and the mute warning never
  came. It now falls to silence after 0.3 s. Minimum buffer 75 ms instead of 50 ms, so a late timer tick does not make
  the display stutter. The smoothing animation ends safely when the settings close.

### Changed
- Level test: 36 narrow segments instead of 10 wide ones, as wide as the fields. The edge glides with every frame
  (a partial segment lights up proportionally) instead of jumping in 25 ms steps. Nothing is drawn without movement.

### Added
- Model documentation: how models are added, all catalog fields, step-by-step guide and measuring method. It states
  that the app checks only the size at start and that `install.sh` checks the SHA256 on download.

## [1.6.0] - 2026-11-22

### Added
- Position **screen centre** (`placement: "center"`), vertically centred between the panels.

### Changed
- The level display reacts about twice as fast. `pw-record` wrote through its stdio buffer only every 128 ms
  (4096 bytes). With coreutils' `libstdbuf` (like `stdbuf -o0`, mounted read-only into the sandbox) sound arrives
  about every 43 ms, measured through the sandbox. Without the library it stays at 128 ms.
- The display buffer follows the measured packet size: 75 ms instead of a fixed 150 ms.
- Level test: the bar rises in about 50 ms (before about 75 ms) and falls in about 200 ms (before about 300 ms).

## [1.5.0] - 2026-11-22

### Added
- Setting **Position** (Controls): top centre, bottom centre or last position. Saved as `placement`. If the value is
  missing or invalid, last position applies (the previous behaviour). Dragging the window away from top or bottom
  switches the setting to last position.

### Changed
- The small view is called "Mini" instead of "Pill".
- Toggle button: picture-in-picture icon without text, back with outward arrows. Icons now live in `icons/`
  (`whisptastic-mini-symbolic.svg`, `whisptastic-expand-symbolic.svg`), the only icon search path. `install.sh` removes
  the two files from 1.4.0.

### Fixed
- A click with a slight wobble (up to 4 px) no longer moves the window or switches top/bottom to last position.
- Top waits for the measured free height (without panels). Until then the window sits at the bottom instead of half
  over the top panel.
- The Position row only shows when Whisptastic places itself (gtk4-layer-shell), otherwise it would have no effect.

## [1.4.0] - 2026-11-22

### Added
- Setting **View on open** (Controls): standard or pill. Saved as `start_view` in settings.json. If the value is
  missing or invalid, Whisptastic opens in the standard view as before.

### Changed
- The button to the pill view was a down arrow right next to the arrow of the microphone menu and read like a second
  drop-down. It is now a labelled "Pill" button with a capsule icon, and a window icon leads back. Own icons
  `whisptastic-pill-symbolic.svg` and `whisptastic-studio-symbolic.svg`.
- The record button shows a red dot like common recording apps. The pause button stays neutral.
- The visible name "Studio" is now "Standard" (the code name `studio` stays).

## [1.3.1] - 2026-11-22

Security and stability fixes.

### Fixed
- Esc with the microphone menu open closed the whole app including the recording, Space/Enter started or finished a
  dictation behind the menu. Keys now belong to the open menu, Esc only closes the menu.
- The menu works with the keyboard, keyboard focus shows a subtle grey ring (never blue) instead of nothing.
- `install.sh` went on with half a catalog when `models.json` was broken. It now runs the same strict check as the app
  (all fields with type, exactly one default model, no duplicates) and stops otherwise.
- A broken catalog entry (for example a word error rate given as text) could keep the app from starting. It is now
  skipped. `"model": []` in settings.json crashed the transcription.
- The app only uses a model whose size matches the catalog exactly.
- Downloads: folder inside the model directory (atomic move), size limit, HTTPS only, also for redirects.
- `--herdr`: if Herdr rejects the changed config, the previous state is restored.
- `--model ""` reports "unknown model".
- Hardware: unreadable sysfs data no longer crashes, "Intel Arc Graphics" instead of "Intel Intel …", with Intel plus
  AMD the AMD card is named. Detection runs every time the settings open, the useless extra call at start is gone.
- Level: the high-pass starts on the signal (no jump with a DC offset), room noise rises only 2 dB/s (continuous speech
  does not empty the bar), timing error in the FramePacer (0.025/0.025 gave 0).
- Microphone menu: one PipeWire query instead of three, a hint instead of a silent refusal during a recording.
- `claude-editor`: a deleted working folder no longer breaks the dictation. On SIGTERM/SIGHUP Claude's screen is
  restored anyway.

### Changed
- Note on 1.1.0: Whisper Turbo and Small show up in the list when installed (before only through settings.json). The
  info card names their weaker measurements.

## [1.3.0] - 2026-11-22

### Added
- Hardware detection every time the settings open: CPU with cores and threads, GPU with its name from the system's
  `pci.ids`. Only `/proc` and `/sys`, no external program, measured 1.3 to 1.5 ms.
- The settings show, for example, "AMD Radeon 780M · Vulkan" instead of a fixed "AMD · Vulkan", and for other cards
  why they are not used (not supported, Vulkan build missing, no card).
- New row "Processor" with model, cores and threads. The thread count can be set when the GPU is off.

## [1.2.0] - 2026-11-22

### Added
- Pick the microphone right in the main window: the microphone chip opens a menu with "Automatic" and all connected
  microphones (check mark on the chosen one), "Level test and settings …" at the bottom. The chip is locked during a
  recording. A running segment keeps its device.

### Changed
- Main window and settings build the microphone list with the same function (`microphone_choices`).

## [1.1.1] - 2026-11-22

### Fixed
- The level test in the settings jumped between full and empty. Measured: the recorder writes audio in 128 ms blocks,
  the display asked every 50 ms and saw nothing new in 22 of 38 polls, which read as silence. Every new 25 ms piece is
  now read and played out evenly (150 ms buffer).
- The level bar follows the real loudness: fixed dB scale (−60 to −9 dBFS) instead of auto-scaling, speech level (RMS)
  after a 100 Hz high-pass, noise gate 6 dB above the room noise, fast attack, soft release, peak mark for 0.8 s. The
  traffic light uses the same values.
- The waveform in the dictation window uses the same gapless data stream.

## [1.1.0] - 2026-11-22

### Added
- Several local models: catalog `models.json` (Parakeet Compact/Precise, Whisper Turbo/Medium/Small/Base) with SHA256.
  Every installed model shows up in the settings automatically.
- `./install.sh --list-models` and `./install.sh --model <id>`.

### Changed
- Info button (i) next to the model: a card with name, recommendation and aligned facts (languages, word errors,
  speed, size) instead of a plain text block. Values not measured yet say so.
- The row subtitle names the model actually chosen instead of a fixed "Parakeet v3".

## [1.0.1] - 2026-11-22

### Fixed
- Settings: hovering turned the text in every drop-down blue. The cause was Breeze's `row.activatable:hover` rule,
  which also hits the value row inside a drop-down. Measured: up to 6,000 blue pixels per field before, 0 after (light
  and dark, all states).

## [1.0.0] - 2026-11-22

First release.

### Added
- Dictation overlay for Pi, OMP and Claude Code, local recognition with whisper.cpp (Parakeet TDT 0.6B v3).
- Recording and recognition in sandboxes without network, audio only as a nameless file in memory.
- Text always lands as an editable draft, never sent automatically.
- Settings: microphone with live test, model, GPU (AMD/Vulkan), threads, Space mode, language (English/German).
- `install.sh` with `--check` and `--herdr`.

[Unreleased]: https://github.com/TwinChoice/whisptastic/compare/v1.19.0...HEAD
[1.19.0]: https://github.com/TwinChoice/whisptastic/compare/v1.18.0...v1.19.0
[1.18.0]: https://github.com/TwinChoice/whisptastic/compare/v1.16.0...v1.18.0
[1.17.0]: https://github.com/TwinChoice/whisptastic/compare/v1.16.0...8130cda8126619045ff2582e93c449380f491a65
[1.16.0]: https://github.com/TwinChoice/whisptastic/compare/v1.13.2...v1.16.0
[1.15.0]: https://github.com/TwinChoice/whisptastic/compare/v1.13.2...v1.16.0
[1.14.2]: https://github.com/TwinChoice/whisptastic/compare/v1.13.2...v1.16.0
[1.14.1]: https://github.com/TwinChoice/whisptastic/compare/v1.13.2...v1.16.0
[1.14.0]: https://github.com/TwinChoice/whisptastic/compare/v1.13.2...v1.16.0
[1.13.2]: https://github.com/TwinChoice/whisptastic/compare/v1.13.1...v1.13.2
[1.13.1]: https://github.com/TwinChoice/whisptastic/compare/v1.13.0...v1.13.1
[1.13.0]: https://github.com/TwinChoice/whisptastic/compare/v1.12.1...v1.13.0
[1.12.1]: https://github.com/TwinChoice/whisptastic/compare/v1.12.0...v1.12.1
[1.12.0]: https://github.com/TwinChoice/whisptastic/compare/v1.11.0...v1.12.0
[1.11.0]: https://github.com/TwinChoice/whisptastic/compare/v1.10.1...v1.11.0
[1.10.1]: https://github.com/TwinChoice/whisptastic/compare/v1.10.0...v1.10.1
[1.10.0]: https://github.com/TwinChoice/whisptastic/compare/v1.9.1...v1.10.0
[1.9.1]: https://github.com/TwinChoice/whisptastic/compare/v1.9.0...v1.9.1
[1.9.0]: https://github.com/TwinChoice/whisptastic/compare/v1.8.0...v1.9.0
[1.8.0]: https://github.com/TwinChoice/whisptastic/compare/v1.7.0...v1.8.0
[1.7.0]: https://github.com/TwinChoice/whisptastic/compare/v1.6.2...v1.7.0
[1.6.2]: https://github.com/TwinChoice/whisptastic/compare/v1.6.1...v1.6.2
[1.6.1]: https://github.com/TwinChoice/whisptastic/compare/v1.6.0...v1.6.1
[1.6.0]: https://github.com/TwinChoice/whisptastic/compare/v1.5.0...v1.6.0
[1.5.0]: https://github.com/TwinChoice/whisptastic/compare/v1.4.0...v1.5.0
[1.4.0]: https://github.com/TwinChoice/whisptastic/compare/v1.3.1...v1.4.0
[1.3.1]: https://github.com/TwinChoice/whisptastic/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/TwinChoice/whisptastic/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/TwinChoice/whisptastic/compare/v1.1.1...v1.2.0
[1.1.1]: https://github.com/TwinChoice/whisptastic/compare/v1.1.0...v1.1.1
[1.1.0]: https://github.com/TwinChoice/whisptastic/compare/v1.0.1...v1.1.0
[1.0.1]: https://github.com/TwinChoice/whisptastic/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/TwinChoice/whisptastic/releases/tag/v1.0.0
