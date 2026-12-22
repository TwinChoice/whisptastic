#!/bin/bash
# Which bytes Terminal.app delivers for candidate dictation keys, typed by System Events. Usage: keys.sh OUTDIR
out=${1:?} here=$(cd "$(dirname "$0")" && pwd)
printf '#!/bin/bash\n"%s" "%s/keys.py" "%s/keys.txt"\n' "$(command -v python3)" "$here" "$out" > "$out/../keys.command"
chmod +x "$out/../keys.command"
open -a Terminal "$out/../keys.command"
for _ in $(seq 40); do [[ -f $out/keys.txt.ready ]] && break; sleep 0.5; done
press() {
  echo "pressing $1" >> "$out/keys-sent.txt"
  osascript -e 'tell application "Terminal" to activate' -e "tell application \"System Events\" to $2" >> "$out/keys-sent.txt" 2>&1
  sleep 1.5
}
press "Ctrl+Option+V" 'key code 9 using {control down, option down}'
press "Right Option alone" 'key code 61'
press "Option+Space" 'key code 49 using {option down}'
press "Ctrl+G" 'key code 5 using {control down}'
press "q" 'keystroke "q"'
for _ in $(seq 60); do [[ -f $out/keys.txt.done ]] && break; sleep 0.5; done
