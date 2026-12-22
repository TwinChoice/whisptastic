#!/bin/bash
# A virtual microphone on a hosted Mac: what is played to BlackHole arrives on its input. Never run on a real Mac
# without asking: it installs a system audio driver and changes the default devices.
set -euo pipefail
brew install --quiet blackhole-2ch switchaudio-osx
sudo killall coreaudiod
for _ in $(seq 30); do SwitchAudioSource -a -t input | grep -q BlackHole && break; sleep 1; done
SwitchAudioSource -t input -s "BlackHole 2ch"
SwitchAudioSource -t output -s "BlackHole 2ch"
