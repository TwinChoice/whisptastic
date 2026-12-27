#!/usr/bin/bash
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
# sandbox.sh COMMAND [ARG...]: run a command from the repository root on a private virtual screen, session bus and
# sound server, with nothing of the real session in reach. Files it writes to /out stay in the folder named at the end:
# the one in SANDBOX_OUT, else a new temporary one that is yours to delete.
set -euo pipefail
out=${SANDBOX_OUT:-$(mktemp -d)}
cat > "$out/in.sh" <<'IN'
set -euo pipefail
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
# wireplumber ends for good when it is up before PipeWire answers
for _ in $(seq 100); do pw-cli info 0 >/dev/null 2>&1 && break; sleep 0.1; done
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
gpus=()  # the number differs between computers; without one, windows get a single frame
for node in /dev/dri/renderD*; do [ -e "$node" ] && gpus+=(--dev-bind "$node" "$node"); done
status=0
bwrap --unshare-all --die-with-parent --new-session --clearenv \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
  --ro-bind /etc /etc --ro-bind /sys /sys --proc /proc --dev /dev \
  "${gpus[@]}" \
  --tmpfs /tmp --tmpfs /run --tmpfs /home --dir /tmp/home --perms 700 --dir /tmp/run \
  --ro-bind-try "$HOME/$share/engine" "/tmp/home/$share/engine" \
  --ro-bind-try "$HOME/$share/models" "/tmp/home/$share/models" \
  --ro-bind "$PWD" /tmp/work --chdir /tmp/work --bind "$out" /out \
  --setenv HOME /tmp/home --setenv XDG_RUNTIME_DIR /tmp/run --setenv PATH /usr/bin --setenv LANG C.UTF-8 \
  --setenv GDK_DEBUG no-portals --setenv KWIN_SCREENSHOT_NO_PERMISSION_CHECKS 1 \
  dbus-run-session -- bash /out/in.sh "$@" || status=$?
echo "output folder: $out"
exit $status
