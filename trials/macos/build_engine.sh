#!/bin/bash
# whisper.cpp at the commit install.sh pins, built where install.sh keeps its engine, for the CPU. Without Metal:
# a build with it compiles its GPU shaders at every start inside the sandbox, even for CPU recognition.
# Usage: build_engine.sh OUTDIR
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd) out=$1
tag=$(sed -n 's/^WHISPER_TAG=//p' "$here/../../install.sh")
commit=$(sed -n 's/^WHISPER_COMMIT=\([0-9a-f]*\).*/\1/p' "$here/../../install.sh")
dir=$HOME/.local/share/whisptastic/engine/current
git clone --quiet --depth 1 --branch "$tag" https://github.com/ggml-org/whisper.cpp.git "$dir"
[[ $(git -C "$dir" rev-parse HEAD) == "$commit" ]] || { echo "tag $tag is not $commit" >&2; exit 1; }
start=$SECONDS
cmake -S "$dir" -B "$dir/build" -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF -DGGML_METAL=OFF > "$out/cmake.log" 2>&1
cmake --build "$dir/build" --target whisper-cli parakeet-cli -j "$(sysctl -n hw.ncpu)" >> "$out/cmake.log" 2>&1
{
  echo "built $tag $commit on $(uname -m), macOS $(sw_vers -productVersion), $((SECONDS - start)) s"
  file "$dir/build/bin/whisper-cli" "$dir/build/bin/parakeet-cli"
  grep -iE "metal|accelerate|blas" "$out/cmake.log" | head -12
} > "$out/engine.txt"
