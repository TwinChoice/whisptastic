#!/usr/bin/bash
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
# sealed.sh COMMAND [ARG...]: run COMMAND from the repository root with an empty environment. Only these come in: the
# system programs (PATH=/usr/bin:/bin), a temporary home, a private runtime folder in tmpfs, a private headless screen
# and session bus, the default signal handling and a terminal session of its own. Nothing else of the outer session
# does: no display, multiplexer, agent or launcher mark, no ignored interrupt, no key service socket. A test that needs
# more names it sets them itself. SEALED_SCREEN=off starts no screen; the tests that need one then skip.
# Used by install.sh --self-test, tests.yml and the local gate, so a result is the same on every computer.
set -euo pipefail

if [[ ${1-} == --inside ]]; then
  # Second half, in the private session: start the private headless screen, run COMMAND, stop the screen.
  shift
  cd "$SEALED_REPO"
  export GDK_DEBUG=no-portals
  screen_pid= ready=
  if [[ ${SEALED_SCREEN-} != off ]]; then
    socket=wayland-sealed
    if command -v kwin_wayland >/dev/null; then
      kwin_wayland --virtual --socket="$socket" --no-lockscreen </dev/null >"$SEALED_LOG/screen.log" 2>&1 &
    elif command -v weston >/dev/null; then
      weston --backend=headless --socket="$socket" --idle-time=0 </dev/null >"$SEALED_LOG/screen.log" 2>&1 &
    fi
    screen_pid=$!
    for _ in $(seq 100); do
      [[ -S $XDG_RUNTIME_DIR/$socket ]] && { ready=1; break; }
      kill -0 "$screen_pid" 2>/dev/null || break
      sleep 0.1
    done
  fi
  if [[ ${ready-} == 1 ]]; then export WAYLAND_DISPLAY=wayland-sealed; else unset WAYLAND_DISPLAY; fi
  status=0
  "$@" || status=$?
  [[ -z $screen_pid ]] || kill "$screen_pid" 2>/dev/null || true
  exit "$status"
fi

[[ $(id -u) -ne 0 ]] || { echo 'sealed.sh: run the tests as an ordinary user, not as root' >&2; exit 1; }
repo=$(cd "$(dirname "$0")/.." && pwd)
# the runtime folder must be tmpfs, which the app demands (backend.runtime_dir)
root=$(mktemp -d /dev/shm/sealed.XXXXXX)
trap 'rm -rf "$root"' EXIT
mkdir -p "$root/home" "$root/run" "$root/log"
chmod 700 "$root/run"

# Default signal handling for the program that runs: a disposition ignored by the outer shell would be inherited, so
# it is reset here before anything else starts. SIGKILL and SIGSTOP cannot be changed.
reset='import os, signal, sys
for number in range(1, signal.NSIG):
    if number in (signal.SIGKILL, signal.SIGSTOP):
        continue
    try:
        signal.signal(number, signal.SIG_DFL)
    except (OSError, RuntimeError, ValueError):
        pass
os.execvp(sys.argv[1], sys.argv[1:])'

# setsid -w: a session and terminal of its own, waited for. The environment is replaced, not extended. Not exec: the
# trap above must still remove the private folder.
status=0
setsid -w /usr/bin/env -i HOME="$root/home" XDG_RUNTIME_DIR="$root/run" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  SEALED_REPO="$repo" SEALED_LOG="$root/log" SEALED_SCREEN="${SEALED_SCREEN-}" \
  /usr/bin/python3 -I -S -c "$reset" dbus-run-session -- bash "$repo/tools/sealed.sh" --inside "$@" || status=$?
exit "$status"
