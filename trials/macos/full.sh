#!/bin/bash
# The whole trial on one hosted Mac. TRIAL_SCOPE=engine stops after build, recognition and protections;
# TRIAL_SCOPE=window repeats only what concerns speed, the window and the keys; TRIAL_SCOPE=start compares the
# window's start time between GTK's renderers.
# Each step records its own failure and the next one still runs. Usage: full.sh OUTDIR
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd) out=${1:?}
mkdir -p "$out" "$HOME/bin"
step() {
  local name=$1 start=$SECONDS
  shift
  if "$@" > "$out/$name.log" 2>&1; then echo "ok     $name ($((SECONDS - start)) s)"; else echo "FAILED $name ($((SECONDS - start)) s)"; fi | tee -a "$out/summary.txt"
}
{ sw_vers; uname -m; sysctl -n machdep.cpu.brand_string hw.ncpu hw.memsize; } > "$out/system.txt" 2>&1
model_download() {
  local dir=$HOME/.local/share/whisptastic/models file url sha
  read -r file url sha <<< "$(python3 -c 'import json,sys; m=next(m for m in json.load(open(sys.argv[1]))["models"] if m.get("default")); print(m["file"], m["url"], m["sha256"])' "$here/../../models.json")"
  mkdir -p "$dir" && curl -fsSL --retry 3 -o "$dir/$file" "$url" && echo "$sha  $dir/$file" | shasum -a 256 -c -
}
timed() {
  local label=$1 start
  shift
  start=$(python3 -c 'import time; print(time.time())')
  echo "$label: $("$@")"
  python3 -c 'import sys,time; print(f"  {time.time()-float(sys.argv[1]):.1f} s")' "$start"
}
recognize() {
  local engine=$HOME/.local/share/whisptastic/engine/current model flag
  model=$(echo "$HOME"/.local/share/whisptastic/models/*.bin)
  "$here/sentence.sh" "$out/sentence.wav"
  for flag in gpu -ng; do
    local cpu=(-ng)
    [[ $flag == gpu ]] && cpu=()
    timed "plain, $flag" "$engine/build/bin/parakeet-cli" -m "$model" -f - ${cpu[@]+"${cpu[@]}"} -t 4 \
      < "$out/sentence.wav" 2> "$out/engine-$flag.log"
    timed "sandboxed, $flag" sandbox-exec -D PROGRAM="$engine/build/bin/parakeet-cli" -D ENGINE="$engine" \
      -D MODEL="$model" -f "$here/engine.sb" "$engine/build/bin/parakeet-cli" -m "$model" -f - \
      ${cpu[@]+"${cpu[@]}"} -t 4 < "$out/sentence.wav" 2> "$out/engine-sandbox-$flag.log"
    grep -iE "metal|gpu|backend|error" "$out/engine-sandbox-$flag.log" | head -8
  done
}
step build "$here/build_engine.sh" "$out"
step model model_download
[[ -n ${TRIAL_SCOPE:-} && ${TRIAL_SCOPE:-} != engine ]] || step recognize recognize
if [[ ${TRIAL_SCOPE:-} != engine ]]; then
  step tools brew install --quiet python pygobject3 py3cairo gtk4 tmux
  PATH="$(brew --prefix)/bin:$PATH"
  export PATH
  step claude npm install -g --silent @anthropic-ai/claude-code@2.1.341
fi
step audio "$here/audio_setup.sh"
step recorder swiftc -O "$here/recorder.swift" -o "$HOME/bin/recorder"
step windows swiftc -O "$here/windows.swift" -o "$HOME/bin/windows"
export TMPDIR=${TMPDIR:-/tmp}
case ${TRIAL_SCOPE:-} in
  window) step speed "$here/speed.sh" "$out" ;;
  start) ;;
  *) step protect python3 -B "$here/protect.py" ;;
esac
if [[ ${TRIAL_SCOPE:-} != engine ]]; then
  if [[ ${TRIAL_SCOPE:-} == start ]]; then
    mkdir -p "$out/default" "$out/cairo"
    step e2e-default python3 -B "$here/e2e.py" "$out/default"
    rm -f "${HOME:?}/window.log" "${HOME:?}/editor.log"
    step e2e-cairo env TRIAL_RENDERER=cairo TRIAL_DICTATIONS=1 python3 -B "$here/e2e.py" "$out/cairo"
  else
    step e2e python3 -B "$here/e2e.py" "$out"
    step keys "$here/keys.sh" "$out"
  fi
fi
rm -f "${out:?}"/*.raw
cat "$out/summary.txt"
