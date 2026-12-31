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

# Whether a process that is not a zombie is still in process group $1. Reads /proc, because kill -0 also succeeds for
# a zombie that nothing has reaped yet.
group_has_live() {
  local file stat rest fields
  for file in /proc/[0-9]*/stat; do
    { read -r stat < "$file"; } 2>/dev/null || continue
    rest=${stat##*\) }
    read -r -a fields <<<"$rest"
    [[ ${fields[2]-} == "$1" && ${fields[0]-} != Z ]] && return 0
  done
  return 1
}

# A pause of a tenth of a second that is a builtin: bash ends a shell whose foreground child died of an interrupt, so a
# sleep here would end the shell on Ctrl+C. Reads a FIFO that nothing writes, with a timeout, on descriptor 9.
pause() { read -r -t 0.1 -u 9 _ || true; }

# Waits for process group $1 to end on its own for about five seconds, then SIGKILLs what is left.
await_group() {
  local polls=0
  while group_has_live "$1"; do
    if (( ++polls > 50 )); then kill -KILL -- "-$1" 2>/dev/null || true; fi
    pause
  done
}

if [[ ${1-} == --inside ]]; then
  # Second half, in the private session: start the private headless screen, run COMMAND, stop the screen.
  shift
  exec 9<>"$SEALED_LOG/tick"
  cd "$SEALED_REPO"
  export GDK_DEBUG=no-portals
  # A signal from outside reaches the command, which ends with it. One that arrives while the screen starts stops the
  # start, and the command then does not run.
  caught=
  trap 'caught=INT' INT
  trap 'caught=TERM' TERM
  trap 'caught=HUP' HUP
  # Also when a signal ends this shell while the command runs: bash ends a shell whose foreground command died of an
  # interrupt, and then only this trap stops the screen.
  trap stop_screen EXIT
  stop_screen() {
    # The screen has a session and group of its own (setsid), and its helpers stay in that group, so the whole group
    # ends and nothing keeps writing into the home folder afterwards.
    [[ -n $screen_pid ]] || return 0
    kill -TERM -- "-$screen_pid" 2>/dev/null || true
    await_group "$screen_pid"
    wait "$screen_pid" 2>/dev/null || true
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
      for ((tick = 0; tick < 100; tick++)); do
        [[ -S $XDG_RUNTIME_DIR/$socket ]] && { ready=1; break; }
        [[ -z $caught ]] || break
        kill -0 "$screen_pid" 2>/dev/null || break
        pause
      done
    fi
    if [[ $ready != 1 ]]; then
      echo "sealed.sh: no private screen started; the window tests skip" >&2
      tail -n 20 "$SEALED_LOG/screen.log" >&2 2>/dev/null || true
      if [[ -n ${SEALED_REQUIRE_SCREEN-} ]]; then
        exit 1
      fi
    fi
  fi
  if [[ $ready == 1 ]]; then export WAYLAND_DISPLAY=wayland-sealed; else unset WAYLAND_DISPLAY; fi
  status=0
  case $caught in
    INT) status=130 ;;
    TERM) status=143 ;;
    HUP) status=129 ;;
    *) "$@" || status=$? ;;
  esac
  exit "$status"
fi

[[ $(id -u) -ne 0 ]] || { echo 'sealed.sh: run the tests as an ordinary user, not as root' >&2; exit 1; }
repo=$(cd "$(dirname "$0")/.." && pwd)
# the runtime folder must be tmpfs, which the app demands (backend.runtime_dir)
root=$(mktemp -d /dev/shm/sealed.XXXXXX)
trap 'rm -rf "$root"' EXIT
mkdir -p "$root/home" "$root/run" "$root/log"
chmod 700 "$root/run"
mkfifo "$root/log/tick"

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
# signals a terminal sends to it, since the tests are not in its process group. The environment is replaced, not
# extended. Not exec: the trap above must still remove the private folder.
forward() { kill -s "$1" -- "-$child" 2>/dev/null || true; }
exec 9<>"$root/log/tick"
trap 'forward INT' INT
trap 'forward TERM' TERM
trap 'forward HUP' HUP
setsid -w /usr/bin/env -i HOME="$root/home" XDG_RUNTIME_DIR="$root/run" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  SEALED_REPO="$repo" SEALED_LOG="$root/log" SEALED_SCREEN="${SEALED_SCREEN-}" \
  SEALED_REQUIRE_SCREEN="${SEALED_REQUIRE_SCREEN-}" \
  /usr/bin/python3 -I -S -c "$reset" dbus-run-session -- bash "$repo/tools/sealed.sh" --inside "$@" <&0 &
child=$!
status=0
wait "$child" || status=$?
while kill -0 "$child" 2>/dev/null; do wait "$child" || status=$?; done
# A signal ends dbus-run-session at once, and a background process of the command can outlive the command. The session
# is waited for until nothing in it is left, then the private folder goes.
await_group "$child"
exit "$status"
