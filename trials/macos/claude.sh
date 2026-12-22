#!/bin/bash
# macOS trial: what bin/whisptastic-agent claude does, without flock, findmnt and tmpfs.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
umask 077
runtime=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/whisptastic.XXXXXX")" && pwd -P)
work=$(mktemp -d "$runtime/whisptastic-claude.XXXXXXXX")
trap 'rm -rf "$runtime"' EXIT
export XDG_RUNTIME_DIR=$runtime TMPDIR=$work WHISPTASTIC_CLAUDE_TMP=$work CLAUDE_CODE_TMPDIR=$work
export VISUAL="$HOME/bin/editor" EDITOR="$HOME/bin/editor"
umask 022
"$TRIAL_PYTHON" -B "$here/relay.py" --agent claude -- "$(command -v claude)" "$@"
