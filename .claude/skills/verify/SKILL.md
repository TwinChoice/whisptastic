---
name: verify
description: How to try a Whisptastic change for real - tests, silent start on a private virtual screen, recording and cues on a private sound server, what counts as proof, and what only the maintainer can check. Use before reporting any change as working.
---

# Verify a Whisptastic change

Never start tests or the window on the desktop you work from: no window, sound, notification, key press, clipboard
or microphone use there. Everything that runs goes into the sandbox below. If it cannot start, do not run the check
and say so.

## Sandbox

Needs `bwrap`, `kwin_wayland`, `dbus-run-session`, `spectacle`, `pipewire` and `wireplumber`; the sound checks also
need `espeak-ng` and `ffmpeg`. Without a GPU render node the sandbox starts, but the window tests that wait for frames
fail with "Runner limitation".
[`tools/sandbox.sh`](../../../tools/sandbox.sh) runs a command in it; start it from the repository root. It refuses
to run when a real screen or sound server is in reach, and names the folder with the files written to `/out`.

[`tools/sealed.sh`](../../../tools/sealed.sh) is the one entry that starts the tests from an empty environment, as CI
and `install.sh --self-test` do: the system programs, a temporary home, a private runtime folder in tmpfs, a headless
screen and session bus of its own, default signal handling and a terminal session of its own. Nothing else of this
session comes in, and a test that needs more names sets them itself. `SEALED_SCREEN=off` starts no screen, and the
window tests then skip with that reason; in CI (`run_tests.py --direct`) a screen that does not start fails the run. Use it for proof that a result does not depend on the session it runs in.

## Tests

```sh
tools/run_tests.py                      # whole suite, in several sandboxes at once
tools/run_tests.py test_voice           # one file, class or test, named as for unittest
tools/run_tests.py --repeat 10 NAME     # a new or changed test ten times
tools/sealed.sh /usr/bin/python3 -B -m unittest -v   # the suite from an empty environment, as CI runs it
tools/sandbox.sh env WSL_DISTRO_NAME=Ubuntu python3 -B -m unittest -v test_voice   # as if inside WSL2
tools/sandbox.sh env VOICE_INTEGRATION=1 python3 -B -m unittest -v test_voice.EngineIntegrationTests \
  test_voice.BackendTests.test_offline_whisper      # the recognition tests
tools/sandbox.sh python3 -B -c 'import backend; backend.load_catalog(strict=True)'   # after changing models.json
tools/sandbox.sh bash -c 'for f in install.sh right-ctrl-service bin/* shell-init.sh tools/*.sh tools/release/*.sh; do
  bash -n "$f" || exit; done; node --check harness.mjs'                         # parse checks
```

`tools/run_tests.py` starts the sandboxes itself (`-j` sets how many) and prints every test's result, the failures in
full and the slowest tests. Save its output once and read that file again instead of running the suite again. Do not
wait with a fixed `sleep` for a run to end: start it in the foreground, or in the background and wait for its process.

The recognition tests use the engine and models installed in `~/.local/share/whisptastic`; an engine kept elsewhere is
not visible. A missing model skips its tests, except `test_offline_whisper`, which fails without `ggml-small.bin`.
Without the installed engine the GPU test skips, and the others fail unless a missing model skips them.

The sandbox has no network or git history, so the tests that need them are skipped, as are zsh, fish and node tests
where those programs are missing.

### Which tests a change needs

`test_install.py` takes more than 90 % of the processor time of the whole suite, because it runs the real installer
more than a hundred times. While you work, run what the change can break. The first row that names the file counts:

| Changed | Run |
| --- | --- |
| `relay.py`, `bridge.py`, `ipc.py`, `whisptasticd.py` | `test_voice`, `test_relay_late_retry` and `test_relay_start`; if the relay starts differently, also `test_install.InstallerOpeningCheckTests` |
| `voice.py`, `settings_window.py`, `dictionary.py`, `sound.py`, `voice.css`, `harness.mjs` | `test_voice`; if the window starts differently, also `test_install.InstallerOpeningCheckTests` |
| `install-macos.sh`, `macos.py`, `mac_launch.py`, `mac/` | `test_macos`; for the parts it cannot reach, `tools/mac/` on a hosted Mac |
| `README.md`, `README.de.md` | `test_install.ReleaseWorkflowTests`, which runs their download commands |
| Only `docs/`, `CONTRIBUTING.md`, `.claude/` or the issue templates | none |
| Anything else, such as `install.sh`, a Python file it runs (`backend.py`, `hotkey.py`, `keytest.py`, `opencheck.py`) or an installed Markdown file (`CHANGELOG.md`, `SECURITY.md`, `THIRD_PARTY.md`) | `test_voice`, `test_install` and `test_macos` |

Run the whole suite once on the final commit, and again only if that commit changes. Someone who checks the same commit
reads its log and repeats only what they doubt.

## Silent start

Does the window open? It reports its first frame and closes, without opening a microphone:

```sh
tools/sandbox.sh bash -c 'LD_PRELOAD=/usr/lib64/libgtk4-layer-shell.so.0 timeout 40 python3 -B voice.py --open-check'
```

Success is the line `whisptastic-open-check: shown` and exit status 0.

A picture of the window (saved as `window.png` in the output folder):

```sh
tools/sandbox.sh bash -c 'LD_PRELOAD=/usr/lib64/libgtk4-layer-shell.so.0 python3 -B voice.py >/out/app.log 2>&1 &
  sleep 4; spectacle -b -n -f -o /out/window.png'
```

The window names `Virtual microphone A`, the one of the private sound server. Any other microphone means stop.

## Sound

`mic_a` (the default) and `mic_b` hear what is played into `feed_a` and `feed_b`:
`pw-play --target=feed_a file.wav`. Nothing is audible.

Recording and recognition through the app's recorder, without the window (saved as `recording.wav`):

```sh
tools/sandbox.sh python3 -B - <<'PY'
import subprocess, time, backend
subprocess.run(['espeak-ng', '-v', 'de', '-w', '/tmp/a.wav', 'Die blaue Lampe steht neben dem Fenster.'], check=True)
audio = backend.Audio(backend.runtime_dir())
audio.start('mic_a'); time.sleep(0.5)
subprocess.run(['pw-play', '--target=feed_a', '/tmp/a.wav'], check=True); time.sleep(0.5)
audio.stop()
audio.wav.seek(44); data = audio.wav.read()
open('/out/recording.wav', 'wb').write(backend.wave_header(len(data)) + data)
audio.transcribe('de', backend.engine_options({}))
while (text := audio.transcript()) is None: time.sleep(0.1)
print('heard:', text); audio.close()
PY
```

The window: level display, device switching and the error cue. This calls what a click calls, saves a picture at each
step and records what the silent output receives, first without and then with the cue:

```sh
tools/sandbox.sh env LD_PRELOAD=/usr/lib64/libgtk4-layer-shell.so.0 timeout 90 python3 -B - <<'PY'
import argparse, array, subprocess, wave, voice
from voice import GLib
subprocess.run(['espeak-ng', '-v', 'de', '-w', '/tmp/a.wav', 'Die blaue Lampe steht neben dem Fenster.'], check=True)
subprocess.run(['espeak-ng', '-v', 'de', '-w', '/tmp/b.wav', 'Der Hund läuft durch den Garten.'], check=True)

def play(mic): subprocess.Popen(['pw-play', f'--target=feed_{mic}', f'/tmp/{mic}.wav'])
def shot(name): subprocess.Popen(['spectacle', '-b', '-n', '-f', '-o', f'/out/{name}.png'])
def level(): return round(max(list(w.meter.levels)[-10:]), 2)
def output(name):
    return subprocess.Popen(['pw-record', '-P', '{ stream.capture.sink=true }', '--target=silent', f'/out/{name}.wav'])
def loudest(name):
    with wave.open(f'/out/{name}.wav') as f:
        return max(map(abs, array.array('h', f.readframes(f.getnframes()))), default=0)

def steps():
    yield 4
    print('microphone:', w.mic_label.get_text()); shot('ready')
    yield 1
    w.click_record(); yield 0.5
    play('a'); yield 1.5
    print('level while speaking:', level()); shot('speaking'); yield 3
    print('level, silence:', level())
    play('a'); yield 4.5
    w.click_record(); yield 1
    w.mic_chip.popup(); yield 1
    shot('menu'); yield 1
    w.mic_picked(w.mic_list, w.mic_list.get_row_at_index(w.mic_choices.index('mic_b'))); yield 1
    print('microphone:', w.mic_label.get_text()); shot('switched'); yield 1
    w.click_record(); yield 0.5
    play('a'); yield 4
    print('level, sound on A while B records:', level())
    play('b'); yield 1.5
    print('level, sound on B:', level()); yield 3
    w.click_done()
    while w.payload is None: yield 0.2
    print('heard:', w.payload); shot('result'); yield 1
    for name, cue in (('no-cue', lambda: None), ('cue', w.play_error)):
        record = output(name); yield 0.5
        cue(); yield 2
        record.terminate(); record.wait()
        print(name, 'peak at the silent output:', loudest(name))
    w.finish(0)

def step(todo):
    try:
        GLib.timeout_add(int(next(todo) * 1000), step, todo)
    except StopIteration:
        pass
    return False

w = voice.VoiceWindow(argparse.Namespace(host=None, language='de', relay=False, start_right_ctrl=None, open_check=False))
w.keep_copy = lambda: None  # do not stay behind for the sandbox clipboard
GLib.idle_add(step, steps())
w.run()
PY
```

Expected: a level above 0 while speaking, 0 in silence and for sound on the other microphone, the text holding the
sentence of A twice and the one of B once, peak 0 without the cue and above 0 with it. The level bar scales itself to
the speaker, so its height says nothing about loudness.

## What counts as proof

- The test run's last lines (`Ran N tests`, `OK`) and exit status, naming anything skipped that touches the change.
- A new test seen failing without the change and passing with it.
- A visible change: pictures before and after from the virtual screen, opened and looked at.
- Behavior without a picture (relay, installer, services): the test or command output that shows it.

Reading the code is not proof.

## Only the maintainer can check

Do not try these; name the ones the change touches as unchecked, with the steps to try.

- Real hardware and Bluetooth: a real microphone or headset, its levels, plugging and unplugging it.
- A real voice: how well it is recognized.
- Listening: how the cues sound.
- The physical keyboard: Right Ctrl and the other dictation keys in the maintainer's terminals.
- The real desktop: the window floating over the chat, focus, clipboard.
