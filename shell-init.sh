# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
# Whisptastic shell integration for bash and zsh. ./install.sh --shell-integration sources this file from ~/.bashrc
# and ~/.zshrc, ./install.sh --no-shell-integration takes that out again. Plain claude, codex, agy, opencode and aider
# then start behind the dictation relay, as whisptastic-agent claude, codex-voice, agy-voice, opencode-voice and
# aider-voice do. Pi and OMP are not wrapped: their extensions bring dictation already. herdr starts as
# whisptastic-agent herdr does, so Right Ctrl reaches the agents in its panes.
# Only interactive shells get the functions: scripts and programs that start a harness themselves never see them.
# `command claude` skips the function once, WHISPTASTIC_NO_RELAY=1 skips it for a whole shell.

case $- in
  *i*) ;;
  *) return 0 ;;
esac
[ -n "${BASH_VERSION-}${ZSH_VERSION-}" ] || return 0

# NAME [ARGS...]: succeeds when this call should start behind the relay. Everything else goes straight to the
# program: output to a pipe or file, input from one, an opt-out, a shell inside a relay session already, a missing
# Whisptastic, or a call that prints and exits (version, help, print mode, subcommands that manage the harness).
__whisptastic_relay_wanted() {
  [ -t 0 ] && [ -t 1 ] || return 1
  [ -z "${WHISPTASTIC_NO_RELAY-}" ] && [ -z "${WHISPTASTIC_RELAY-}" ] || return 1
  # The launchers refuse to start without the user's own runtime folder (su keeps the first user's).
  [ -d "${XDG_RUNTIME_DIR-}" ] && [ -O "${XDG_RUNTIME_DIR-}" ] || return 1
  [ -x "$HOME/.local/share/whisptastic/bin/agent-voice" ] || return 1
  if [ "$1" = herdr ]; then
    shift
    __whisptastic_herdr_screen "$@"
    return
  fi
  shift
  case ${1-} in
    exec | update | login | logout | mcp | plugin | plugins | acp | server | usage | features | models | conversations | run | serve)
      return 1 ;;
  esac
  local arg
  for arg in "$@"; do
    case $arg in
      --) break ;;  # what follows is the harness' prompt, not its options
      --version | -v | --help | -h | -p | --print) return 1 ;;
    esac
  done
  return 0
}

# herdr ARGS...: succeeds when the call shows Herdr in this terminal. Its other commands talk to its server.
__whisptastic_herdr_screen() {
  [ "${HERDR_ENV-}" != 1 ] || return 1  # Herdr refuses to start inside its own pane
  while [ $# -gt 0 ]; do
    case $1 in
      --session | --remote | --remote-keybindings) [ $# -ge 2 ] || return 1; shift 2 ;;
      --session=* | --remote=* | --remote-keybindings=* | --handoff) shift ;;
      session) [ "${2-}" = attach ]; return ;;
      *) return 1 ;;
    esac
  done
}

__whisptastic_relay_start() {  # NAME [ARGS...]
  local name=$1 bin="$HOME/.local/share/whisptastic/bin"
  shift
  case $name in
    claude | herdr) set -- "$bin/whisptastic-agent" "$name" "$@" ;;
    codex) set -- "$bin/codex-voice" "$@" ;;
    *) set -- "$bin/agent-voice" "$name" "$@" ;;
  esac
  # Herdr recognizes an agent by the programs in its pane's foreground job, which behind the relay are the launcher
  # and Python. HERDR_AGENT names the agent for it, on this command only. Herdr does not know Aider.
  if [ "${HERDR_ENV-}" = 1 ] && [ -z "${HERDR_AGENT-}" ] && [ "$name" != aider ]; then
    HERDR_AGENT=$name "$@"
  else
    "$@"
  fi
}

__whisptastic_route() {  # NAME [ARGS...]
  if __whisptastic_relay_wanted "$@"; then
    __whisptastic_relay_start "$@"
  else
    command "$@"
  fi
}

# NAME: no function of that name yet, or one from this file (sourced twice). A function of the user's stays.
__whisptastic_free() {
  case $(typeset -f "$1" 2>/dev/null) in
    '' | *__whisptastic_route*) return 0 ;;
  esac
  return 1
}

# The function keyword keeps an alias of the same name from being expanded into the definition.
__whisptastic_free claude && function claude { __whisptastic_route claude "$@"; }
__whisptastic_free codex && function codex { __whisptastic_route codex "$@"; }
__whisptastic_free agy && function agy { __whisptastic_route agy "$@"; }
__whisptastic_free opencode && function opencode { __whisptastic_route opencode "$@"; }
__whisptastic_free aider && function aider { __whisptastic_route aider "$@"; }
__whisptastic_free herdr && function herdr { __whisptastic_route herdr "$@"; }
unset -f __whisptastic_free
