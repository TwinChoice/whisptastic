#!/usr/bin/bash
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
# Fetches one Whisptastic release, checks its size and SHA-256 and runs its install.sh. tools/release/pack.sh
# fills in the three values of the release it is published with.
#
#   curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash
#   ... | bash -s -- --shell-integration      options go to install.sh
#
# Everything sits in functions and the last line is one group, so a download cut off anywhere runs nothing.
set -euo pipefail
umask 077

die() {
  printf 'get-whisptastic: %s\nNothing was changed.\n' "$1" >&2
  exit 1
}

# is_newer A B: version A is ahead of version B. A suffix such as -dev does not count: a release replaces it.
is_newer() {
  local a=${1%%[-+]*} b=${2%%[-+]*}
  [[ $a != "$b" && $(printf '%s\n%s\n' "$a" "$b" | sort -V | tail -n 1) == "$a" ]]
}

fetch_archive() {
  local url=$1 dest=$2 expect=$3 have=0 got rc try=0 transient=0 range_fallback=0
  local -a cmd
  while ((try < 5)); do
    try=$((try + 1))
    rc=0
    cmd=(curl -q -fsSL --proto '=https' --proto-redir '=https'
      --connect-timeout 15 --speed-limit 1024 --speed-time 20
      --retry 3 --retry-delay 2 --retry-connrefused
      --max-filesize $((expect - have)))
    ((range_fallback)) || cmd+=(-C -)
    cmd+=(-o "$dest" "$url")
    "${cmd[@]}" || rc=$?
    got=$(stat -c %s -- "$dest" 2>/dev/null || echo 0)
    if ((rc == 0 || (got == expect && rc != 22))); then
      return 0
    fi
    if ((have > 0 && !range_fallback)) && [[ $rc == @(33|63) ]]; then
      rm -f -- "$dest"
      have=0
      range_fallback=1
      continue
    fi
    if [[ $rc == @(18|28|56|92) ]] && ((got > have && got < expect)); then
      have=$got
      transient=0
      continue
    fi
    if [[ $rc == @(6|7|28|35|52) ]] && ((transient < 2 && try < 5)); then
      transient=$((transient + 1))
      sleep "$transient"
      continue
    fi
    return "$rc"
  done
  return "$rc"
}

main() {
  local version='@VERSION@' size='@SIZE@' sha256='@SHA256@'
  local releases=https://github.com/TwinChoice/whisptastic/releases
  local archive="whisptastic-$version.tar.gz" installed='' cmd part path='' status=0
  local -a parts=()

  [[ $EUID != 0 ]] || die "run this as your own user, not as root: it installs into your home folder."
  # nothing may be found through the folder this was started in
  IFS=: read -r -a parts <<< "${PATH:-}"
  for part in "${parts[@]+"${parts[@]}"}"; do
    [[ $part != /* ]] || path+="${path:+:}$part"
  done
  PATH=${path:-/usr/bin:/bin}
  for cmd in bash curl tar gzip sha256sum; do
    command -v "$cmd" >/dev/null 2>&1 || die "$cmd is missing, install it and run the command again."
  done
  [[ ${HOME:-} == /* ]] || die "HOME is not set to an absolute path. Set it to your home folder and run the command again."

  if [[ -f $HOME/.local/share/whisptastic/VERSION && ! -L $HOME/.local/share/whisptastic/VERSION ]]; then
    read -r installed < "$HOME/.local/share/whisptastic/VERSION" || true
  fi
  if [[ $installed =~ ^[0-9]+\.[0-9]+\.[0-9]+ ]] && is_newer "$installed" "$version"; then
    die "Whisptastic $installed is installed, which is newer than this release $version. Keep it, or use the get-whisptastic.sh of a newer release to update."
  fi

  if [[ -L $HOME/.cache || ( -e $HOME/.cache && ! -d $HOME/.cache ) ]]; then
    die "$HOME/.cache is a symlink or not a directory."
  fi
  if [[ -L $HOME/.cache/whisptastic || ( -e $HOME/.cache/whisptastic && ! -d $HOME/.cache/whisptastic ) ]]; then
    die "$HOME/.cache/whisptastic is a symlink or not a directory."
  fi
  mkdir -p -- "$HOME/.cache/whisptastic"
  work=$(mktemp -d "$HOME/.cache/whisptastic/get.XXXXXX")
  # rmdir only goes through while the folder is empty
  trap 'rm -rf -- "$work"; rmdir -- "$HOME/.cache/whisptastic" 2>/dev/null || true' EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  cd -- "$work"
  printf 'Fetching Whisptastic %s\n' "$version"
  fetch_archive "$releases/download/v$version/$archive" "$work/$archive" "$size" \
    || die "the download of $archive failed. Check your connection to github.com and run the command again."
  [[ $(stat -c %s -- "$work/$archive") == "$size" ]] || die "$archive has the wrong size, so it was not unpacked. Run the command again; if it happens again, report it on GitHub."
  printf '%s  %s\n' "$sha256" "$work/$archive" | sha256sum --check --status || die "$archive has the wrong SHA-256, so it was not unpacked. Run the command again; if it happens again, do not install it and report it on GitHub under Security > Report a vulnerability."
  mkdir -- "$work/source"
  tar -xzf "$work/$archive" --no-same-owner --strip-components=1 -C "$work/source" || die "$archive cannot be unpacked. Check the free space in your home folder and run the command again."
  [[ -f $work/source/install.sh ]] || die "$archive holds no install.sh, so this release cannot be installed. Report it on GitHub."
  cd -- "$work/source"

  export WHISPTASTIC_RERUN="curl -fsSL $releases/latest/download/get-whisptastic.sh | bash -s --"
  # stdin is this script when piped from curl; the installer asks its questions on the terminal
  if { : < /dev/tty; } 2>/dev/null; then
    bash ./install.sh "$@" < /dev/tty || status=$?
  else
    bash ./install.sh "$@" < /dev/null || status=$?
  fi
  exit "$status"
}

{ main "$@"; }
