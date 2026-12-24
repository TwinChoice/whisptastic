---
name: verify
description: How to try a Whisptastic change for real - tests, silent start on a private virtual screen, what counts as proof, and what only the maintainer can check. Use before reporting any change as working.
---

# Verify a Whisptastic change

Never start tests or the window on the desktop you work from: no window, sound, notification, key press, clipboard
or microphone use there. Everything that runs goes into the sandbox below. If it cannot start, do not run the check
and say so.

## Sandbox

Needs `bwrap`, `kwin_wayland`, `dbus-run-session`, `spectacle` and a GPU render node (change `renderD128` if yours
has another number). Save this outside the repository as `box.sh` and run it from the repository root:

```bash
out=$(mktemp -d)
cat > "$out/in.sh" <<'IN'
kwin_wayland --virtual --socket=wayland-verify --no-lockscreen >/out/kwin.log 2>&1 &
for _ in $(seq 100); do [ -S "$XDG_RUNTIME_DIR/wayland-verify" ] && break; sleep 0.1; done
export WAYLAND_DISPLAY=wayland-verify
# refuse to run next to a real screen or sound server
[ "$XDG_RUNTIME_DIR" = /tmp/run ] && [ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ] && [ -z "${DISPLAY-}" ] && [ ! -e /dev/snd ] &&
  [ ! -e "$XDG_RUNTIME_DIR/pipewire-0" ] && [ ! -e "$XDG_RUNTIME_DIR/pulse" ] &&
  [[ $DBUS_SESSION_BUS_ADDRESS == unix:path=/tmp/* ]] || { echo 'sandbox incomplete, not running' >&2; exit 1; }
"$@"
IN
# nothing of the real session gets in: empty environment, own /home, /run and /tmp, no network, no sound devices
bwrap --unshare-all --die-with-parent --new-session --clearenv \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
  --ro-bind /etc /etc --ro-bind /sys /sys --proc /proc --dev /dev \
  --dev-bind /dev/dri/renderD128 /dev/dri/renderD128 \
  --tmpfs /tmp --tmpfs /run --tmpfs /home --dir /tmp/home --perms 700 --dir /tmp/run \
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
bash box.sh python3 -B -c 'import backend; backend.load_catalog(strict=True)'   # after changing models.json
```

The sandbox has no network, models or git history, so the tests that need them are skipped, as are zsh and fish
tests where those shells are missing. `bash -n <script>` and `node --check harness.mjs` only parse and need no sandbox.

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

The window says that no microphone was found: that is the sandbox working.

## What counts as proof

- The test run's last lines (`Ran N tests`, `OK`) and exit status, naming anything skipped that touches the change.
- A new test seen failing without the change and passing with it.
- A visible change: pictures before and after from the virtual screen, opened and looked at.
- Behavior without a picture (relay, installer, services): the test or command output that shows it.

Reading the code is not proof.

## Only the maintainer can check

Do not try these; name the ones the change touches as unchecked, with the steps to try.

- A real microphone: recording, level, device switching, Bluetooth headsets, recognition of a real voice.
- Listening: whether the cue sounds play, and sound right.
- The physical keyboard: Right Ctrl and the other dictation keys in the maintainer's terminals.
- The real desktop: the window floating over the chat, focus, clipboard.
