#!/usr/bin/bash
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
# pack.sh VERSION OUTDIR: the three files of a release, made from the committed HEAD: the archive (with VERSION and
# COMMIT written for this release, without tests, tools, trials, .github, .claude and the pictures of the documents),
# its checksum file and get-whisptastic.sh naming both.
# VERSION must be the VERSION file of HEAD without its -dev suffix.
set -euo pipefail

version=${1:?usage: pack.sh VERSION OUTDIR}
out=$(mkdir -p -- "${2:?usage: pack.sh VERSION OUTDIR}" && cd -- "$2" && pwd -P)
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { printf 'not a release version: %s\n' "$version" >&2; exit 1; }
current=$(git show HEAD:VERSION)
[[ ${current%-dev} == "$version" ]] || {
  printf 'HEAD says VERSION %s, so it cannot be released as %s\n' "$current" "$version" >&2; exit 1; }
commit=$(git rev-parse --short=7 HEAD)
archive="whisptastic-$version.tar.gz"

# The release's own VERSION replaces the committed one through a tree of its own; --mtime keeps the archive the
# same for the same commit (git 2.41 and newer).
index=$(mktemp -u)
trap 'rm -f -- "$index"' EXIT
export GIT_INDEX_FILE=$index
git read-tree HEAD
git update-index --cacheinfo "100644,$(printf '%s\n' "$version" | git hash-object -w --stdin),VERSION"
git update-index --add --cacheinfo "100644,$(printf '%s\n' "$commit" | git hash-object -w --stdin),COMMIT"
tree=$(git write-tree)
git archive --format=tar --prefix="whisptastic-$version/" --mtime="$(git log -1 --format=%cI)" \
  "$tree" -- . ':(exclude)test_*.py' ':(exclude)tests' ':(exclude)tools' ':(exclude)trials' \
  ':(exclude).github' \
  ':(exclude).claude' ':(exclude)docs/assets' ':(exclude)docs/screenshots' \
  | gzip -n -9 > "$out/$archive"

size=$(stat -c %s -- "$out/$archive")
sha256=$(sha256sum -- "$out/$archive" | cut -d' ' -f1)
printf '%s  %s\n' "$sha256" "$archive" > "$out/$archive.sha256"
git show HEAD:tools/release/get-whisptastic.sh \
  | sed -e "s/@VERSION@/$version/" -e "s/@SIZE@/$size/" -e "s/@SHA256@/$sha256/" > "$out/get-whisptastic.sh"
printf '%s: %s bytes, sha256 %s, commit %s\n' "$archive" "$size" "$sha256" "$commit"
