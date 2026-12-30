#!/bin/bash
# A virtual microphone on a hosted Mac: what is played to BlackHole arrives on its input. It installs a system
# audio driver and changes the default devices.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true ]] || { echo 'This trial runs only on a hosted GitHub Mac.' >&2; exit 1; }
brew install --quiet blackhole-2ch switchaudio-osx
sudo killall coreaudiod
for _ in $(seq 30); do SwitchAudioSource -a -t input | grep -q BlackHole && break; sleep 1; done
SwitchAudioSource -t input -s "BlackHole 2ch"
SwitchAudioSource -t output -s "BlackHole 2ch"
