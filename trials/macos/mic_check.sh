#!/bin/bash
# First question of the trial: can a hosted Mac record from a virtual microphone, without a permission window?
# Once from the job's own shell, once from a command inside Terminal.app. Usage: mic_check.sh OUTDIR
set -uo pipefail
[[ ${GITHUB_ACTIONS:-} == true ]] || { echo 'This trial runs only on a hosted GitHub Mac.' >&2; exit 1; }
here=$(cd "$(dirname "$0")" && pwd) out=$1
mkdir -p "$out"
{ sw_vers; uname -m; python3 --version; } > "$out/system.txt" 2>&1
"$here/audio_setup.sh" > "$out/audio-setup.log" 2>&1
SwitchAudioSource -a >> "$out/audio-setup.log"
swiftc -O "$here/recorder.swift" -o "$out/../recorder"
recorder=$(cd "$out/.." && pwd)/recorder
"$here/sentence.sh" "$out/sentence.wav"
"$here/record_once.sh" "$recorder" "$out/sentence.wav" "$out" from-shell
printf '#!/bin/bash\n"%s/record_once.sh" "%s" "%s/sentence.wav" "%s" from-terminal\n' "$here" "$recorder" "$out" "$out" > "$out/../terminal.command"
chmod +x "$out/../terminal.command"
open -a Terminal "$out/../terminal.command"
for _ in $(seq 60); do [[ -f $out/from-terminal.done ]] && break; sleep 1; done
screencapture -x "$out/terminal-recording.png"
sudo sqlite3 "/Library/Application Support/com.apple.TCC/TCC.db" \
  "select service, client, auth_value from access where service in ('kTCCServiceMicrophone','kTCCServiceAccessibility','kTCCServiceScreenCapture')" > "$out/permissions-system.txt" 2>&1
sqlite3 "$HOME/Library/Application Support/com.apple.TCC/TCC.db" \
  "select service, client, auth_value from access where service in ('kTCCServiceMicrophone','kTCCServiceAccessibility','kTCCServiceAppleEvents')" > "$out/permissions-user.txt" 2>&1
rm -f "${out:?}"/*.raw
head -50 "$out"/*.log "$out"/*.txt
