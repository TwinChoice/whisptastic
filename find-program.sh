# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
# Find a program on PATH (and optional extra dirs), skipping Whisptastic's own launchers and shims.
find_program() {
  local name=$1 self=$2
  shift 2
  local own_bin own_shims dirs dir candidate resolved
  own_bin=$(readlink -m -- "$HOME/.local/share/whisptastic/bin")
  own_shims=$(readlink -m -- "$HOME/.local/share/whisptastic/shims")
  IFS=: read -r -a dirs <<< "${PATH:-}"
  for dir in "${dirs[@]}" "$@"; do
    candidate="$dir/$name"
    [[ $dir == /* && -x $candidate && ! -d $candidate ]] || continue
    resolved=$(readlink -f -- "$candidate")
    [[ $resolved != "$self" && $resolved != "$own_bin/"* && $resolved != "$own_shims/"* ]] || continue
    printf '%s\n' "$candidate"
    return 0
  done
  printf '%s not found in PATH.\n' "$name" >&2
  return 127
}
