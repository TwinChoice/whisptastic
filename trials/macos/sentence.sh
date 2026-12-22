#!/bin/bash
# The one spoken test sentence, made by macOS's own voice. Usage: sentence.sh OUT.wav
set -euo pipefail
say -o "$1" --data-format=LEI16@16000 "Please add a test for the login page."
