#!/bin/bash
# Run on the development machine: puts the published source plus this trial into DIR, a checkout of the private trial
# repository. Only what the public repository already holds goes in, never local unpublished history.
# Usage: assemble.sh DIR
set -euo pipefail
trial=$(cd "$(dirname "$0")" && pwd) repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel) dest=$1
git -C "$dest" rm -rqf --ignore-unmatch . >/dev/null
git -C "$repo" archive origin/main | tar -x -C "$dest"
rm -rf "$dest/.github/workflows" "$dest/.github/dependabot.yml"  # both would run jobs in the private repository
mkdir -p "$dest/.github/workflows" "$dest/trials/macos"
cp "$trial"/*.{sh,py,swift,sb} "$dest/trials/macos/" 2>/dev/null || true
cp "$trial/workflow.yml" "$dest/.github/workflows/trial.yml"
