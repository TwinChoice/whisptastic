#!/bin/bash
# Which bytes Terminal.app delivers for candidate dictation keys, typed by System Events. Usage: keys.sh OUTDIR
[[ ${GITHUB_ACTIONS:-} == true ]] || { echo 'This trial runs only on a hosted GitHub Mac.' >&2; exit 1; }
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

# The same keys once more with the Terminal.app profile setting "Use Option as Meta key".
osascript -e 'tell application "Terminal" to quit' >> "$out/keys-sent.txt" 2>&1
sleep 2
python3 - <<'PY' >> "$out/keys-sent.txt" 2>&1
import plistlib, subprocess
prefs = plistlib.loads(subprocess.check_output(['defaults', 'export', 'com.apple.Terminal', '-']))
name = prefs.get('Default Window Settings', 'Basic')
profile = prefs.setdefault('Window Settings', {}).setdefault(name, {'name': name, 'type': 'Window Settings'})
profile['useOptionAsMetaKey'] = True
subprocess.run(['defaults', 'import', 'com.apple.Terminal', '-'], input=plistlib.dumps(prefs), check=True)
print(f'Option as Meta switched on in profile {name}')
PY
rm -f "${out:?}"/keys.txt.ready "${out:?}"/keys.txt.done
sed 's|keys.txt"|keys-meta.txt"|' "$out/../keys.command" > "$out/../keys-meta.command"
chmod +x "$out/../keys-meta.command"
open -a Terminal "$out/../keys-meta.command"
for _ in $(seq 40); do [[ -f $out/keys-meta.txt.ready ]] && break; sleep 0.5; done
press "Ctrl+Option+V" 'key code 9 using {control down, option down}'
press "Option+Space" 'key code 49 using {option down}'
press "q" 'keystroke "q"'
for _ in $(seq 60); do [[ -f $out/keys-meta.txt.done ]] && break; sleep 0.5; done
rm -f "${out:?}"/keys*.ready "${out:?}"/keys*.done
