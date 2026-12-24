---
name: verify
description: How to try a Whisptastic change for real - tests, silent start on a private virtual screen, recording and cues on a private sound server, what counts as proof, and what only the maintainer can check. Use before reporting any change as working.
---

# Verify a Whisptastic change

Never start tests or the window on the desktop you work from: no window, sound, notification, key press, clipboard
or microphone use there. Everything that runs goes into the sandbox below. If it cannot start, do not run the check
and say so.

## Sandbox

Needs `bwrap`, `kwin_wayland`, `dbus-run-session`, `spectacle`, `pipewire`, `wireplumber` and a GPU render node
(change `renderD128` if yours has another number); the sound checks also need `espeak-ng` and `ffmpeg`. Save this
outside the repository as `box.sh` and run it from the repository root:

```bash
out=$(mktemp -d)
cat > "$out/in.sh" <<'IN'
kwin_wayland --virtual --socket=wayland-verify --no-lockscreen </dev/null >/out/kwin.log 2>&1 &
for _ in $(seq 100); do [ -S "$XDG_RUNTIME_DIR/wayland-verify" ] && break; sleep 0.1; done
export WAYLAND_DISPLAY=wayland-verify
# refuse to run next to a real screen or sound server; the private sound server starts only after this check
[ "$XDG_RUNTIME_DIR" = /tmp/run ] && [ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ] && [ -z "${DISPLAY-}" ] && [ ! -e /dev/snd ] &&
  [ ! -e "$XDG_RUNTIME_DIR/pipewire-0" ] && [ ! -e "$XDG_RUNTIME_DIR/pulse" ] &&
  [ -z "${PIPEWIRE_REMOTE-}${PIPEWIRE_RUNTIME_DIR-}${PULSE_SERVER-}" ] &&
  [[ $DBUS_SESSION_BUS_ADDRESS == unix:path=/tmp/* ]] || { echo 'sandbox incomplete, not running' >&2; exit 1; }
# PipeWire without hardware: what is played into feed_a or feed_b arrives at mic_a or mic_b, the output is silent
mkdir -p "$HOME/.config/pipewire/pipewire.conf.d" "$HOME/.config/wireplumber/wireplumber.conf.d"
mic() {
  echo "{ name = libpipewire-module-loopback args = { audio.position = [ MONO ]
    capture.props = { node.name = feed_$1 media.class = Audio/Sink priority.session = 100 }
    playback.props = { node.name = mic_$1 node.description = \"Virtual microphone ${1^^}\"
      media.class = Audio/Source priority.session = $2 } } }"
}
cat >"$HOME/.config/pipewire/pipewire.conf.d/verify.conf" <<PW
context.objects = [ { factory = adapter args = { factory.name = support.null-audio-sink node.name = silent
  node.description = "Silent output" media.class = Audio/Sink audio.position = [ FL FR ] priority.session = 2000 } } ]
context.modules = [ $(mic a 2000) $(mic b 1000) ]
PW
cat >"$HOME/.config/wireplumber/wireplumber.conf.d/verify.conf" <<'WP'
wireplumber.profiles = { main = { hardware.audio = disabled hardware.bluetooth = disabled
  hardware.video-capture = disabled support.logind = disabled } }
WP
pipewire </dev/null >/out/pipewire.log 2>&1 &
wireplumber </dev/null >/out/wireplumber.log 2>&1 &
for _ in $(seq 100); do  # ready once mic_a and silent are the defaults
  [ "$(pw-metadata -n default 2>/dev/null | grep -cE "default\.audio\.(source|sink)'.*\"(mic_a|silent)\"")" = 2 ] &&
    ready=1 && break
  sleep 0.1
done
[ "${ready-}" = 1 ] || { echo 'sandbox incomplete, not running: no private sound server' >&2; exit 1; }
"$@"
IN
# nothing of the real session gets in: empty environment, own /home, /run and /tmp, no network, no sound devices.
# From the real home only the installed engine and models are visible, read-only.
share=.local/share/whisptastic
bwrap --unshare-all --die-with-parent --new-session --clearenv \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
  --ro-bind /etc /etc --ro-bind /sys /sys --proc /proc --dev /dev \
  --dev-bind /dev/dri/renderD128 /dev/dri/renderD128 \
  --tmpfs /tmp --tmpfs /run --tmpfs /home --dir /tmp/home --perms 700 --dir /tmp/run \
  --ro-bind-try "$HOME/$share/engine" "/tmp/home/$share/engine" \
  --ro-bind-try "$HOME/$share/models" "/tmp/home/$share/models" \
  --ro-bind "$PWD" /tmp/work --chdir /tmp/work --bind "$out" /out \
  --setenv HOME /tmp/home --setenv XDG_RUNTIME_DIR /tmp/run --setenv PATH /usr/bin --setenv LANG C.UTF-8 \
  --setenv GDK_DEBUG no-portals --setenv KWIN_SCREENSHOT_NO_PERMISSION_CHECKS 1 \
  dbus-run-session -- bash /out/in.sh "$@"
status=$?
echo "output folder: $out"
exit $status
```

## Tests

```sh
bash box.sh python3 -B -m unittest -v               # whole suite, about 10 minutes
bash box.sh python3 -B -m unittest -v test_voice    # one file (or test_install)
bash box.sh env VOICE_INTEGRATION=1 python3 -B -m unittest -v test_voice.EngineIntegrationTests \
  test_voice.BackendTests.test_offline_whisper      # the four recognition tests
bash box.sh python3 -B -c 'import backend; backend.load_catalog(strict=True)'   # after changing models.json
bash box.sh bash -c 'for f in install.sh right-ctrl-service bin/* shell-init.sh tools/release/*.sh; do
  bash -n "$f" || exit; done; node --check harness.mjs'                         # parse checks
```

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
| `voice.py`, `settings_window.py`, `relay.py`, `bridge.py`, `dictionary.py`, `sound.py`, `voice.css`, `harness.mjs` | `test_voice`; if the window or the relay starts differently, also `test_install.InstallerOpeningCheckTests` |
| `README.md`, `README.de.md` | `test_install.ReleaseWorkflowTests`, which runs their download commands |
| Only `docs/`, `CONTRIBUTING.md`, `.claude/` or the issue templates | none |
| Anything else, such as `install.sh`, a Python file it runs (`backend.py`, `hotkey.py`, `keytest.py`, `opencheck.py`) or an installed Markdown file (`CHANGELOG.md`, `SECURITY.md`, `THIRD_PARTY.md`) | both files |

Run the whole suite once on the final commit, and again only if that commit changes. Someone who checks the same commit
reads its log and repeats only what they doubt.

## Silent start

Does the window open? It reports its first frame and closes, without opening a microphone:

```sh
bash box.sh bash -c 'LD_PRELOAD=/usr/lib64/libgtk4-layer-shell.so.0 timeout 40 python3 -B voice.py --open-check'
```

Success is the line `whisptastic-open-check: shown` and exit status 0.

A picture of the window (saved as `window.png` in the output folder):

```sh
bash box.sh bash -c 'LD_PRELOAD=/usr/lib64/libgtk4-layer-shell.so.0 python3 -B voice.py >/out/app.log 2>&1 &
  sleep 4; spectacle -b -n -f -o /out/window.png'
```

The window names `Virtual microphone A`, the one of the private sound server. Any other microphone means stop.

## Sound

`mic_a` (the default) and `mic_b` hear what is played into `feed_a` and `feed_b`:
`pw-play --target=feed_a file.wav`. Nothing is audible.

Recording and recognition through the app's recorder, without the window (saved as `recording.wav`):

```sh
bash box.sh python3 -B - <<'PY'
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
bash box.sh env LD_PRELOAD=/usr/lib64/libgtk4-layer-shell.so.0 timeout 90 python3 -B - <<'PY'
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
