#!/usr/bin/bash
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
# sealed.sh COMMAND [ARG...]: run COMMAND from the repository root with an empty environment. Only these come in: the
# system programs (PATH=/usr/bin:/bin), a temporary home, a private runtime folder in tmpfs, a private headless screen
# and session bus, the default signal handling and a terminal session of its own. Nothing else of the outer session
# does: no display, multiplexer, agent or launcher mark, no ignored interrupt, no key service socket. A test that needs
# more names it sets them itself. SEALED_SCREEN=off starts no screen; the tests that need one then skip. With
# SEALED_REQUIRE_SCREEN set, a screen that does not start fails the run instead, with the end of its log.
# Used by install.sh --self-test and tests.yml (through tools/run_tests.py --direct), so a result is the same on every
# computer.
set -euo pipefail

if [[ ${1-} == --inside ]]; then
  # Second half, in the private session: start the private headless screen, run COMMAND, stop the screen.
  shift
  cd "$SEALED_REPO"
  export GDK_DEBUG=no-portals
  # A signal from outside reaches the command and the screen too. This shell waits for them and then stops the screen,
  # so nothing writes into the home folder after the outer shell has removed it.
  trap : INT TERM HUP
  stop_screen() {
    # The screen has a session and group of its own (setsid), and its helpers stay in that group, so the whole group
    # ends and nothing keeps writing into the home folder afterwards.
    [[ -n $screen_pid ]] || return 0
    kill -TERM -- "-$screen_pid" 2>/dev/null || true
    while kill -0 -- "-$screen_pid" 2>/dev/null; do wait "$screen_pid" 2>/dev/null || sleep 0.1; done
  }
  screen_pid= ready=
  if [[ ${SEALED_SCREEN-} != off ]]; then
    socket=wayland-sealed
    if command -v kwin_wayland >/dev/null; then
      setsid -w kwin_wayland --virtual --socket="$socket" --no-lockscreen </dev/null >"$SEALED_LOG/screen.log" 2>&1 &
      screen_pid=$!
    elif command -v weston >/dev/null; then
      setsid -w weston --backend=headless --socket="$socket" --idle-time=0 </dev/null >"$SEALED_LOG/screen.log" 2>&1 &
      screen_pid=$!
    fi
    if [[ -n $screen_pid ]]; then
      for _ in $(seq 100); do
        [[ -S $XDG_RUNTIME_DIR/$socket ]] && { ready=1; break; }
        kill -0 "$screen_pid" 2>/dev/null || break
        sleep 0.1
      done
    fi
    if [[ $ready != 1 ]]; then
      echo "sealed.sh: no private screen started; the window tests skip" >&2
      tail -n 20 "$SEALED_LOG/screen.log" >&2 2>/dev/null || true
      if [[ -n ${SEALED_REQUIRE_SCREEN-} ]]; then
        stop_screen
        exit 1
      fi
    fi
  fi
  if [[ $ready == 1 ]]; then export WAYLAND_DISPLAY=wayland-sealed; else unset WAYLAND_DISPLAY; fi
  status=0
  "$@" || status=$?
  stop_screen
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

# setsid -w: a session and terminal of its own, waited for. It runs in the background, so the outer shell forwards the
# signals a terminal sends to it (the tests are not in its process group) and waits until the session has ended; only
# then does the trap above remove the private folder. The environment is replaced, not extended.
forward() { kill -s "$1" -- "-$child" 2>/dev/null || true; }
trap 'forward INT' INT
trap 'forward TERM' TERM
trap 'forward HUP' HUP
# The session leader ignores these signals (the ignore survives exec), so it waits for the session instead of ending
# with it; the command itself gets default handling from the reset below.
(trap '' INT TERM HUP; exec setsid -w /usr/bin/env -i HOME="$root/home" XDG_RUNTIME_DIR="$root/run" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  SEALED_REPO="$repo" SEALED_LOG="$root/log" SEALED_SCREEN="${SEALED_SCREEN-}" \
  SEALED_REQUIRE_SCREEN="${SEALED_REQUIRE_SCREEN-}" \
  /usr/bin/python3 -I -S -c "$reset" dbus-run-session -- bash "$repo/tools/sealed.sh" --inside "$@") <&0 &
child=$!
status=0
wait "$child" || status=$?
while kill -0 "$child" 2>/dev/null; do wait "$child" || status=$?; done
# dbus-run-session ends at once on a signal, so the session can outlive its leader: wait until nothing in it is left
while kill -0 -- "-$child" 2>/dev/null; do sleep 0.1; done
exit "$status"
