#!/bin/bash
# Run on the development machine: sends one commit holding the source of HEAD, without its history, to the private
# repository whose URL is given, which runs the Mac checks. Usage: push.sh URL BRANCH (such as run/arm-install+checks)
set -euo pipefail
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel) url=${1:?} branch=${2:?}
[[ $branch == run/* ]] || { echo "not a run branch: $branch" >&2; exit 1; }
[[ $url == *whisptastic-macos-trial* ]] || { echo 'only the private Mac repository may get unpublished source' >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git -C "$repo" archive HEAD | tar -x -C "$work"
rm -rf "$work/.github/workflows" "$work/.github/dependabot.yml"  # both would run jobs that cost minutes
mkdir -p "$work/.github/workflows"
cp "$work/tools/mac/workflow.yml" "$work/.github/workflows/mac.yml"
git -C "$work" init -q
git -C "$work" add -A
git -C "$work" commit -qm "test: snapshot of $(git -C "$repo" rev-parse --short HEAD)"
git -C "$work" push --force --quiet "$url" "HEAD:refs/heads/$branch"
