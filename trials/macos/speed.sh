#!/bin/bash
# Why is recognition slow in the sandbox, and what fixes it: the same sentence on the CPU three ways, twice each.
# (1) the profile as it is, (2) with the user's Metal shader cache allowed, (3) an engine built without Metal.
# Usage: speed.sh OUTDIR
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd) out=${1:?}
engine=$HOME/.local/share/whisptastic/engine/current
model=$(echo "$HOME"/.local/share/whisptastic/models/*.bin)
"$here/sentence.sh" "$out/speed.wav"
cmake -S "$engine" -B "$engine/build-cpu" -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF -DGGML_METAL=OFF > "$out/cmake-cpu.log" 2>&1
cmake --build "$engine/build-cpu" --target parakeet-cli -j "$(sysctl -n hw.ncpu)" >> "$out/cmake-cpu.log" 2>&1
cache=$(getconf DARWIN_USER_CACHE_DIR)
{ cat "$here/engine.sb"; echo '(allow file-read* file-write* (subpath (param "CACHE")))'; } > "$out/engine-cache.sb"
one() {
  local label=$1 build=$2 profile=$3 start
  shift 3
  start=$(python3 -c 'import time; print(time.time())')
  text=$(sandbox-exec -D PROGRAM="$engine/$build/bin/parakeet-cli" -D ENGINE="$engine" -D MODEL="$model" -D CACHE="${cache%/}" \
    -f "$profile" "$engine/$build/bin/parakeet-cli" -m "$model" -f - -t 4 "$@" < "$out/speed.wav" 2> "$out/speed-last.log")
  python3 -c 'import sys,time; print(f"{sys.argv[2]}: {time.time()-float(sys.argv[1]):.1f} s, {sys.argv[3]!r}")' "$start" "$label" "$text"
}
for round in 1 2; do
  one "profile as it is, round $round" build "$here/engine.sb" -ng
  one "Metal cache allowed, CPU, round $round" build "$out/engine-cache.sb" -ng
  one "Metal cache allowed, GPU, round $round" build "$out/engine-cache.sb"
  one "built without Metal, round $round" build-cpu "$here/engine.sb" -ng
done
rm -f "${out:?}/speed.wav"
