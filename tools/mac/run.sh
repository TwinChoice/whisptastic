#!/bin/bash
# Every macOS check, on a GitHub-hosted Mac only: it installs an audio driver with sudo, types into Terminal and
# overwrites files in the home folder. Each step records its own failure and the next one still runs.
# Usage: run.sh OUTDIR [STEP...]   with steps out of: install checks agents uninstall
set -uo pipefail
[[ ${GITHUB_ACTIONS:-} == true ]] || { echo 'These checks run only on a hosted GitHub Mac.' >&2; exit 1; }
here=$(cd "$(dirname "$0")" && pwd) repo=$(cd "$(dirname "$0")/../.." && pwd) out=${1:?}
shift
wanted=" ${*:-install checks agents uninstall} "
mkdir -p "$out"
export PATH="$HOME/.local/bin:$PATH"
failed=0
step() {
  local name=$1 start=$SECONDS
  shift
  if "$@" > "$out/$name.log" 2>&1; then echo "ok     $name ($((SECONDS - start)) s)"
  else failed=1; echo "FAILED $name ($((SECONDS - start)) s)"; fi >> "$out/summary.txt"
  tail -1 "$out/summary.txt"
}
{ sw_vers; uname -m; sysctl -n machdep.cpu.brand_string hw.physicalcpu hw.memsize; } > "$out/system.txt" 2>&1

audio() {
  # what is played into BlackHole arrives on its input
  brew install --quiet blackhole-2ch switchaudio-osx && sudo killall coreaudiod || return
  for _ in $(seq 30); do SwitchAudioSource -a -t input | grep -q BlackHole && break; sleep 1; done
  SwitchAudioSource -t input -s "BlackHole 2ch" && SwitchAudioSource -t output -s "BlackHole 2ch"
}
installed() {
  "$repo/install-macos.sh" --check && echo y | "$repo/install-macos.sh" || return
  local left
  left=$("$repo/install-macos.sh" --check) || return
  [[ -z $left ]] || { printf 'still reported after the install:\n%s\n' "$left"; return 1; }
  # a second run is an update and must not need an answer
  "$repo/install-macos.sh" < /dev/null
}

agent_tools() {
  brew install --quiet tmux node uv opencode oven-sh/bun/bun &&
    npm install -g --silent @anthropic-ai/claude-code@2.1.341 @openai/codex@0.177.3 \
      @earendil-works/pi-coding-agent@1.8.0 &&
    bun install -g @oh-my-pi/pi-coding-agent@19.1.1 &&
    uv tool install --quiet --python 3.12 aider-chat==0.86.2
}
export PATH="$PATH:$HOME/.bun/bin"

uninstalled() {
  echo y | "$repo/install-macos.sh" && "$repo/install-macos.sh" --uninstall || return
  local left=() name
  for name in whisptastic whisptastic-agent codex-voice opencode-voice aider-voice agy-voice pi-voice omp-voice grok-voice; do
    [[ ! -e $HOME/.local/bin/$name ]] || left+=("$HOME/.local/bin/$name")
  done
  for name in "$HOME/.local/share/whisptastic" "$HOME/.pi/agent/extensions/whisptastic.ts" \
      "$HOME/.omp/agent/extensions/whisptastic.ts"; do
    [[ ! -e $name ]] || left+=("$name")
  done
  ((${#left[@]} == 0)) || { printf 'left behind: %s\n' "${left[@]}"; return 1; }
}

step audio audio
if [[ $wanted == *' install '* ]]; then
  # Pi and OMP get the extension only where they have been used
  mkdir -p "$HOME/.pi/agent" "$HOME/.omp/agent"
  step install installed
fi
if [[ $wanted == *' checks '* ]]; then
  python=$(sed -n 's/^exec \([^ ]*\) .*/\1/p' "$HOME/.local/bin/whisptastic")
  step checks "$python" -B "$here/check.py" "$out"
fi
if [[ $wanted == *' agents '* ]]; then
  step tools agent_tools
  step windows swiftc -O "$here/windows.swift" -o "$HOME/.local/bin/windows"
  step agents python3 -B "$here/e2e.py" "$out"
fi
if [[ $wanted == *' uninstall '* ]]; then
  step uninstall uninstalled
fi
cat "$out/summary.txt"
exit "$failed"
