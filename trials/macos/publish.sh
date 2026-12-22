#!/bin/bash
# Commits the result files to a branch of the trial repository. Usage: publish.sh DIR NAME
set -euo pipefail
branch="results/$2-$GITHUB_RUN_NUMBER"
git checkout --quiet --orphan "$branch"
git rm -rqf .
cp -R "$1/." .
git add -A
git -c user.name=trial -c user.email=trial@users.noreply.github.com commit -qm "test: results of $2"
git push --quiet origin "$branch"
