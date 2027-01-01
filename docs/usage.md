# Usage

[README](../README.md) · [Setup](setup.md) · **Usage** · [Models](models.md) · [Security](security.md) · [Troubleshooting](troubleshooting.md) · [Development](development.md)

## Views

Whisptastic floats as an overlay layer above the chat (`gtk4-layer-shell`, tested on KDE Plasma and Sway, other layer-shell desktops
such as Hyprland untested), without a taskbar entry. Elsewhere — on GNOME, under WSL2 (WSLg, defaulting to
`GSK_RENDERER=cairo`) and on macOS — it opens as a normal window with the same interface.

- **Standard**: big timer, live dot, waveform, one state line, footer with only the keys that work right now, record/pause and done buttons.
- **Mini**: one compact bar with timer, waveform, record/pause and done.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="screenshots/mini-en-light.png">
    <img alt="Whisptastic mini view" src="screenshots/mini-en-dark.png" width="460">
  </picture>
</p>

On an error or warning (silent mic, fallback mic, time almost up, confirmation) Whisptastic switches to the standard
view by itself. Light and dark follow the system, also while the window is open (GTK 4.20 or newer).

**Moving it:** grab any free area and drag. The spot is saved and kept between the panels.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="screenshots/studio-en-light.png">
    <img alt="Whisptastic standard recording window with timer, live waveform, active footer keys, and record/done buttons" src="screenshots/studio-en-dark.png" width="480">
  </picture>
</p>

## Keys

| Key | Does |
| --- | --- |
| <kbd>Space</kbd> | depends on the Space mode (below), reacts on key down |
| <kbd>Right Ctrl</kbd> | in the ready window without earlier segments: a short tap (< 250 ms) starts hands-free and the next single tap finishes and transcribes on release; shortcuts such as <kbd>Ctrl+C</kbd> leave it recording; holding from 250 ms on records until release and transcribes once locally (can be turned off in Settings). In the terminal of an agent started with a launcher, <kbd>Right Ctrl</kbd> alone opens the window and records the same way, see [setup.md](setup.md#right-ctrl-in-the-terminal) |
| <kbd>Enter</kbd> | starts hands-free, or finishes and transcribes |
| <kbd>Backspace</kbd> | discards the recording, also during transcription. From 30 s of audio: press twice within 2.5 s |
| <kbd>M</kbd> | next Space mode |
| <kbd>P</kbd> | standard ↔ mini (also the picture-in-picture button, in mini the arrows button) |
| <kbd>S</kbd> | settings (only while the mic is off) |
| <kbd>R</kbd> | insert the last dictation again (terminal agents only, see below) |
| <kbd>Esc</kbd> | close and discard. From 30 s of audio, during transcription too and while a finished text in the preview is not copied as a whole: press twice within 2.5 s (for <kbd>Esc</kbd> typed in a Pi or OMP terminal that reports no key release, leave at least 1 s between the presses). The × button asks the same way |

The mic chip at the top opens a menu with all microphones. Switching works between recordings.

### Space modes

Chosen in Settings (<kbd>S</kbd>) or with <kbd>M</kbd>, saved for next time. The footer of the window names what <kbd>Space</kbd> does now; the **i**
beside the Space setting lists all keys of the window.

- **Space pauses** (default): <kbd>Space</kbd> starts, <kbd>Space</kbd> pauses, <kbd>Space</kbd> continues. Only <kbd>Enter</kbd> transcribes.
- **Space finishes**: <kbd>Space</kbd> starts, the second <kbd>Space</kbd> finishes and transcribes.
- **Hold Space**: talk while holding <kbd>Space</kbd>, release pauses, <kbd>Enter</kbd> transcribes.

## Everyday behaviour

- The live dot pulses once sound really arrives, about 0.2 s after the start. Talk from then on.
- Keys are ignored for 0.4 s after the window opens, so a <kbd>Space</kbd> still being typed into the terminal does not start the mic.
- Switching to another window: recording and transcription go on and the draft still arrives. In **Hold Space** mode
  and during <kbd>Right Ctrl</kbd> dictation (hold and hands-free tap), switching windows pauses without auto-transcribing so the microphone never stays open unseen.
- Max **15 minutes** per dictation. A hint shows 1 minute before. At 15:00 Whisptastic pauses and <kbd>Enter</kbd> transcribes.
  Paused recordings do not expire.
- A recording longer than about half a minute is recognized piece by piece, cut at pauses. In one pass the default model
  would leave out whole sentences of a long recording, and need far more memory. The recognizer can still skip a
  sentence now and then: in a 15 minute test with a computer voice, 1 of 194 sentences was missing. With a
  Whisper model, a longer pause with loud or uneven noise such as typing can also add words nobody said, such as
  “Thank you.” A barely audible short final piece can be skipped. Read a long dictation through before you send it.
  When a very quiet part is skipped, the window says so; if the text goes to an agent, a desktop notification says so too.
- With the Parakeet models, and with Whisper models on the graphics card, finished pieces are recognized while you still
  record, so after a long recording only the last one is left to wait for. A piece still being recognized at the stop is
  finished first; if that fails or takes too long, it is recognized again. Too long is with Parakeet more than 15
  seconds on the graphics card or a minute on the processor, and longer than any earlier piece. With Whisper it is 2
  minutes from the start of the piece; the processor then does the rest. If a piece fails while you record with Parakeet
  or settings change meanwhile, the whole recording is recognized after the stop, without a message; if it falls behind,
  only the rest is.
- On the processor, Whisper models start after the stop, because they can be slower than you speak. On the graphics card
  Whisper Small and Turbo take 850 to 1000 MB of graphics memory while they work, which integrated graphics take from
  the same memory. No piece starts early with less than 2 GB of memory available; below 1 GB a running piece stops and
  the rest of this take waits for the stop, while resuming after a pause can start early pieces again once at least
  2 GB are available. Once a piece fails or takes more than 2 minutes, no other starts early in this recording; pieces
  already finished still count unless the text itself is invalid or settings change.
- With a Parakeet model on the graphics card, a speech engine loads when the recording starts and waits for the stop, so
  short dictations are ready sooner. It holds about 120 MB of memory and 500 to 900 MB of graphics memory, which integrated
  graphics take from the same memory. It ends after a pause of one minute, does not start with less than 2 GB of memory
  available and ends below 1 GB. If it is not ready or fails, a new one starts after the stop; if it does not answer
  within a minute, the processor takes over. Both without a message.
- If the microphone is lost (device unplugged, PipeWire restarted, signal gone), speech recognition fails or anything
  else goes wrong while there is audio, the window pauses and keeps what was recorded. <kbd>Enter</kbd> transcribes it, again after a failure; <kbd>Esc</kbd> or <kbd>Backspace</kbd> discards it.
- After 2 s of almost no signal (below −72 dBFS) Whisptastic says so: “No signal · microphone muted?” (muted, or gain at zero).
- A double tap or double click starts one recording: a stop within 0.4 s of a hands-free start (<kbd>Right Ctrl</kbd>,
  <kbd>Space</kbd>, <kbd>Enter</kbd> or the record button) is ignored. Letting go of a held key always ends the recording.
- If PipeWire does not answer at once, the window says “Waiting for the microphone” and the recording begins with the
  answer. Letting go of a held key, pressing any key or the record button, or switching windows calls the waiting start
  off; within 0.4 s of a hands-free start only <kbd>Esc</kbd> and <kbd>Backspace</kbd> do, other keys and the button do
  not count. Without an answer it ends after about 3 s with “No microphone found”.
- The draft is appended to text that is already in the input field, with one blank line in between.
- If an agent behind a terminal launcher ends or crashes while you are dictating, the window stays. <kbd>Enter</kbd>
  transcribes and copies the text to the clipboard; if the window does not have the focus, press **Copy all**.
  <kbd>Esc</kbd> discards it as usual. If the agent ends after you finished, while the window still waits for it to take the
  text, the window shows the text with **Copy all**. After a signal that asks the agent to end, a text not yet requested
  waits up to 10 s for that before it goes to an agent that keeps running. A window with nothing recorded closes. The same happens when the
  terminal launcher itself is killed or crashes.
- Text that would start with `/`, `!` or `#` gets `Dictation: ` in front, so dictated text never runs as a command.
- In `whisptastic-agent claude`, `codex-voice`, `opencode-voice`, `aider-voice`, `agy-voice`, `pi-voice`, `omp-voice` and `grok-voice` the window stays after <kbd>Enter</kbd> until the editor
  wrote the draft file (final display in the target program depends on the target reading that file back): "Inserting …"
  (usually a fraction of a second), "Waiting for <agent>" while the agent is busy or your own editor is open, a neutral
  note after 2 s and a red **Text not taken** with the way out after 6 s. The keyboard is back in the terminal right away, so
  <kbd>Esc</kbd> no longer reaches the window: close it with × (the text still comes). On a red error, one <kbd>Esc</kbd> closes the agent's
  open dialog (OpenCode's command list, for example) and the window; nothing is inserted, and the dictation key named in
  the error inserts the text. An error closes after 30 s. In Aider, <kbd>Ctrl+Space</kbd> opens Whisptastic instead of typing a plain space; while an editor you opened from the agent is open, <kbd>Ctrl+Space</kbd> goes to that editor and <kbd>Ctrl+Alt+V</kbd> still opens Whisptastic.
- In Pi and OMP the window closes at once after <kbd>Enter</kbd>; the extension then waits for the process to exit, checks that the
  session and input field have not changed (if they did, it keeps the text and the next use of dictation inserts it), inserts the draft without sending it, and confirms
  insertion in the chat. <kbd>Esc</kbd> in the terminal does what <kbd>Esc</kbd> in the window does, so a long recording
  asks for a second press. One exception: an <kbd>Esc</kbd> typed in a Pi or OMP terminal that reports no key release
  counts only after one second without another, so leave at least 1 s between the two presses. <kbd>Ctrl+Z</kbd> in the agent closes the window; a recording still running is discarded, a finished text
  is offered again by the next dictation key.
- **Last dictation again.** The relay of the terminal agents keeps the last dictated text in its memory (see
  [security.md](security.md)). When a dictation went wrong in the agent (draft discarded, wrong prompt), open the
  window with the dictation key and press <kbd>R</kbd> (or the arrow button at the top in standard view) before you record anything: the same
  text goes into the agent's draft again, with all the usual waiting rules. It is gone when the session ends.
  Without the floating layer the window does not offer it.

## Settings

Open with <kbd>S</kbd> or the gear. Changes apply at once and are saved to `~/.config/whisptastic/settings.json` (mode 600).
Invalid values are ignored, the default applies. If the file itself cannot be read, for example after a typing mistake
by hand, the defaults apply; the next change in the app keeps your file beside it as `settings.json.broken` and starts
a new one. Rows show a second line only when there is something to say, and **i** opens short help cards (including **Keys in the window**).

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="screenshots/settings-en-light.png">
    <img alt="Whisptastic settings window" src="screenshots/settings-en-dark.png" width="460">
  </picture>
</p>

| Field | Values | Default |
| --- | --- | --- |
| `microphone` | `"auto"` or a PipeWire node name | `"auto"`, the system default microphone |
| `model` | file name from the catalog, see [models.md](models.md) | `ggml-parakeet-tdt-0.6b-v3-q4_k.bin` |
| `gpu` | `true`, `false` | `true`, falls back to the CPU without a suitable card |
| `threads` | 1 to 64, capped at usable physical cores (leaving one free on 4+ single-thread cores; 2 on 1 core / 2 threads, 3 on 2 cores / 4 threads) | `4`, capped to the same limit, only used without GPU |
| `space_mode` | `"pause"`, `"tap"`, `"hold"` | `"pause"` |
| `dictation_key` | key name (`"ctrl+space"`, `"super+space"`, …) or `""` for none | `"ctrl+space"` (<kbd>Ctrl+Space</kbd>, <kbd>Ctrl+Alt+V</kbd> always works too) |
| `right_ctrl_dictation` | `true`, `false` | `true`, <kbd>Right Ctrl</kbd> alone in the active dictation window and in the terminal of an agent started with a launcher (tap or hold from 250 ms) |
| `spoken_symbols` | `true`, `false` | `true`, turns spoken symbol words such as "slash" into `/` |
| `start_view` | `"studio"` (standard), `"pill"` (mini) | `"studio"` |
| `placement` | `"top"`, `"center"`, `"bottom"`, `"last"` | `"last"`, where you dragged it last |
| `position` | 0 to 1, horizontal centre as share of the screen width | `0.5` |
| `lift` | 0 to 1, bottom margin as share of the free height | 28 px above the panel |
| `ui_language` | `"auto"`, `"en"`, `"de"` | `"auto"`, follows the system |
| `error_sound` | `"off"`, `"bell"`, `"error"`, `"serious"` | `"serious"` (Error, distinct) |

The settings window also has a **mic test**: a level meter in traffic light colours. Green is good, amber too quiet,
red means no signal or clipping (from −0.5 dBFS). It stops after 30 s or when you close the window. Nothing is saved.
It waits at most 3 s for PipeWire to name the microphones, then ends with “No microphone found”.
The **i** next to the model list explains each model. **Error sound** has a play button. It plays only when something
goes wrong: a failed recording or dictation, or a text the agent did not take within a few seconds (source and licence
in [THIRD_PARTY.md](../THIRD_PARTY.md)). The dictionary explains itself with the **i** in its own window.

**Hardware** is closed when the window opens; its line shows the chosen hardware, the graphics card or the
processor. Open it to switch the graphics card on or off or to set the processor threads. The list
scrolls, so the window stays compact.

## Microphones and Bluetooth

- The device list comes fresh from PipeWire on every start, in the settings every 2 s. Only metadata is read
  (`pw-dump`), no sound. While PipeWire does not answer, the menu and the settings show the microphones it named last;
  a recording never relies on them.
- Names are shown like in the system sound settings, with the connection type, for example
  `USB Microphone Analog Stereo · USB`.
- **Automatic** follows the system default (`default.audio.source`). Without one, the device with the highest priority wins.
- If a fixed device is missing, Whisptastic uses the system default and says so next to the timer.
- **Bluetooth headsets** show up once they offer a mic (profile Headset/HFP). If only the music profile (A2DP) runs, the
  settings tell you how to switch. If a WirePlumber rule blocks the headset profile on purpose, Whisptastic says
  "microphone turned off in the system" and uses another mic. Tested with one Bluetooth headset.
