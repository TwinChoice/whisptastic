#!/bin/bash
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
# Whisptastic installer for macOS. install.sh is the Linux one and stays the owner of the engine pin, which this script
# reads from it, as it reads the Pi and OMP extensions from installer/extensions/.
#
#   ./install-macos.sh --check      only report what is missing, change nothing
#   ./install-macos.sh              install or update (safe to run again)
#   ./install-macos.sh --uninstall  remove the commands, extensions, program files, engine and models
#
# Runs with /bin/bash 3.2, the only bash a Mac has.
set -euo pipefail
umask 077

fail() { printf '%s\n' "$*" >&2; exit 1; }

[[ $(uname -s) == Darwin ]] || fail 'This installer is for macOS. On Linux run ./install.sh.'
[[ ${HOME:-} == /* ]] || fail 'HOME is not set to an absolute path.'
# The paths below end up in editor commands, which agents split at spaces or run through a shell.
[[ $HOME =~ ^[A-Za-z0-9._/+@:,-]+$ ]] || fail 'Your home folder path would need quoting in a command. Nothing was changed.'
(($(id -u) != 0)) || fail 'Run this as your normal user, not with sudo.'

HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
TARGET="$HOME/.local/share/whisptastic"
BIN="$HOME/.local/bin"
MARK='# Whisptastic launcher for macOS'  # mac_launch.py skips these files when it looks for an agent
PACKAGES=(python3 pygobject3 py3cairo gtk4 adwaita-icon-theme cmake)
COMMANDS=(whisptastic whisptastic-agent codex-voice opencode-voice aider-voice agy-voice pi-voice omp-voice grok-voice)
# Each module comes after the ones it imports, so an update cut off between two files still starts.
FILES=(
  i18n.py macos.py keyservice.py backend.py hotkey.py dictionary.py sound.py ipc.py bridge.py whisptasticd.py keytest.py
  opencheck.py voice.py settings_window.py relay.py start_voice.py start_relay.py mac_launch.py
  voice.css harness.mjs agent-editor codex-editor draft-editor
  mac/engine.sb mac/recorder.sb mac/recorder.swift
  whisptastic.svg whisptastic-mark.svg icons/whisptastic-mini-symbolic.svg icons/whisptastic-expand-symbolic.svg
  LICENSE THIRD_PARTY.md SECURITY.md models.json VERSION CHANGELOG.md
)

MODE=install
for arg in "$@"; do
  case $arg in
    --check) MODE=check ;;
    --uninstall) MODE=uninstall ;;
    *) fail "Unknown option: $arg. Options: --check, --uninstall" ;;
  esac
done

# command_of NAME: the launcher arguments behind a command.
command_of() {
  case $1 in
    whisptastic) printf 'window' ;;
    whisptastic-agent) printf '' ;;  # claude or herdr is its first argument
    codex-voice) printf 'codex' ;;
    *) printf '%s' "${1%-voice}" ;;
  esac
}

ours() { [[ -f $1 && ! -L $1 ]] && head -c 256 "$1" | grep -qF "$MARK"; }

# The Pi and OMP extension texts, the same templates the Linux installer fills.
emit_extension() {
  local text
  text=$(<"$HERE/installer/extensions/$1.ts")
  printf '%s%s%s\n' "${text%%@TARGET@*}" "$TARGET" "${text#*@TARGET@}"
}
EXTENSIONS=("pi:$HOME/.pi/agent" "omp:$HOME/.omp/agent")

if [[ $MODE == uninstall ]]; then
  [[ ! -L $TARGET ]] || fail "$TARGET is a link. Nothing was changed."
  for name in "${COMMANDS[@]}"; do
    ! ours "$BIN/$name" || { rm -f -- "$BIN/$name"; printf 'removed %s\n' "$BIN/$name"; }
  done
  for entry in "${EXTENSIONS[@]}"; do
    file="${entry#*:}/extensions/whisptastic.ts"
    if [[ -f $file ]] && grep -qF "$TARGET/harness.mjs" "$file"; then rm -f -- "$file"; printf 'removed %s\n' "$file"; fi
  done
  rm -rf -- "$TARGET"
  printf 'Whisptastic is removed. Your settings in ~/.config/whisptastic stay.\n'
  exit 0
fi

# Homebrew has no ready-made packages for Intel Macs. It compiles GTK 4, LLVM and Rust there, which was not done after
# 30 minutes on a hosted Mac. In a terminal under Rosetta an Apple chip also answers x86_64, only sysctl tells them apart.
# This stays below the uninstall branch, which has to work on every Mac.
if [[ $(uname -m) == x86_64 && $(sysctl -n hw.optional.arm64 2>/dev/null) != 1 ]]; then
  fail 'Whisptastic needs a Mac with an Apple chip (M1 or newer). Intel Macs are not supported. Nothing was changed.'
fi

missing=()
command -v brew >/dev/null 2>&1 || fail 'Homebrew is needed, see https://brew.sh. Nothing was changed.'
xcode-select -p >/dev/null 2>&1 || fail 'The Xcode command line tools are needed. Run: xcode-select --install'
for package in "${PACKAGES[@]}"; do
  brew list --versions "$package" >/dev/null 2>&1 || missing+=("$package")
done
if [[ $MODE == check ]]; then
  ((${#missing[@]} == 0)) || printf 'missing packages: %s\n' "${missing[*]}"
  for file in "$TARGET/backend.py" "$TARGET/mac/recorder" "$TARGET/engine/current/build/bin/parakeet-cli"; do
    [[ -e $file ]] || printf 'missing: %s\n' "$file"
  done
  exit 0
fi

# Refuse before changing anything.
[[ ! -L $TARGET ]] || fail "$TARGET is a link. Nothing was changed."
for name in "${COMMANDS[@]}"; do
  [[ ! -e $BIN/$name && ! -L $BIN/$name ]] || ours "$BIN/$name" ||
    fail "$BIN/$name is not Whisptastic's. Move it out of the way, then run this again. Nothing was changed."
done

if ((${#missing[@]})); then
  printf 'These Homebrew packages are missing:\n  brew install %s\n' "${missing[*]}"
  read -r -p 'Run it now? [y/N] ' answer || answer=
  [[ $answer == [yY]* ]] || fail 'Nothing was changed.'
  brew install "${missing[@]}"
fi

PYTHON=
prefix=$(brew --prefix)
for candidate in "$prefix"/bin/python3 "$prefix"/bin/python3.[0-9][0-9]; do
  [[ -x $candidate ]] || continue
  if "$candidate" -I -c 'import sys, cairo, gi; gi.require_version("Gtk", "4.0"); sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
    PYTHON=$candidate
    break
  fi
done
[[ -n $PYTHON ]] || fail 'No Homebrew Python 3.12 or newer can load GTK 4. Run: brew reinstall pygobject3 py3cairo gtk4'

mkdir -p "$TARGET/mac" "$TARGET/icons" "$TARGET/engine" "$TARGET/models" "$BIN"

# ---- Engine: whisper.cpp at the pinned commit, without Metal ----
tag=$(sed -n 's/^WHISPER_TAG=//p' "$HERE/install.sh")
commit=$(sed -n 's/^WHISPER_COMMIT=\([0-9a-f]*\).*/\1/p' "$HERE/install.sh")
[[ -n $tag && -n $commit ]] || fail 'install.sh names no engine pin.'
engine="$TARGET/engine/whisper.cpp-$tag-${commit:0:12}"
if [[ ! -x $engine/build/bin/parakeet-cli || ! -x $engine/build/bin/whisper-cli ]]; then
  printf 'Building whisper.cpp %s. This takes a few minutes.\n' "$tag"
  rm -rf -- "$engine.partial" "$engine"
  git clone --quiet --depth 1 --branch "$tag" https://github.com/ggml-org/whisper.cpp.git "$engine.partial"
  [[ $(git -C "$engine.partial" rev-parse HEAD) == "$commit" ]] || fail "Tag $tag is not commit $commit."
  mv -- "$engine.partial" "$engine"
  # Metal would compile its shaders at every start inside the sandbox: 12 to 46 s instead of about 1 s. Static
  # libraries, so the sandbox needs nothing but the engine folder.
  cmake -S "$engine" -B "$engine/build" -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF -DGGML_METAL=OFF \
    -DBUILD_SHARED_LIBS=OFF -DGGML_OPENMP=OFF >"$engine/cmake.log" 2>&1 ||
    fail "cmake failed, see $engine/cmake.log"
  cmake --build "$engine/build" --target whisper-cli parakeet-cli -j "$(sysctl -n hw.ncpu)" >>"$engine/cmake.log" 2>&1 ||
    fail "The build failed, see $engine/cmake.log"
fi
ln -sfn -- "$engine" "$TARGET/engine/current"

# ---- Model: the catalog's default, checked by size and SHA256 before it gets its name ----
read -r file url sha bytes <<<"$("$PYTHON" -I -c '
import json, sys
m = next(m for m in json.load(open(sys.argv[1]))["models"] if m.get("default"))
print(m["file"], m["url"], m["sha256"], m["bytes"])' "$HERE/models.json")"
if [[ ! -f $TARGET/models/$file || $(stat -f %z "$TARGET/models/$file") != "$bytes" ]]; then
  printf 'Downloading the speech model (%s MB).\n' $((bytes / 1000000))
  curl -fL --proto '=https' --retry 3 -o "$TARGET/models/$file.part" "$url"
  printf '%s  %s\n' "$sha" "$TARGET/models/$file.part" | shasum -a 256 -c - >/dev/null ||
    { rm -f -- "$TARGET/models/$file.part"; fail 'The downloaded model does not match its checksum and was removed.'; }
  mv -f -- "$TARGET/models/$file.part" "$TARGET/models/$file"
fi

# ---- Program files and recorder ----
for name in "${FILES[@]}"; do
  [[ -f $HERE/$name ]] || fail "Missing in this folder: $name"
  case $name in
    agent-editor | codex-editor | draft-editor)
      # /usr/bin/python3 on a Mac is missing or too old
      { printf '#!%s -EsB\n' "$PYTHON"; sed 1d "$HERE/$name"; } >"$TARGET/$name.new"
      chmod 755 "$TARGET/$name.new" ;;
    *) cp -- "$HERE/$name" "$TARGET/$name.new" && chmod 644 "$TARGET/$name.new" ;;
  esac
  mv -f -- "$TARGET/$name.new" "$TARGET/$name"
done
rm -f -- "$TARGET/COMMIT"
if [[ -f $HERE/COMMIT ]]; then cp -- "$HERE/COMMIT" "$TARGET/COMMIT"
else git -C "$HERE" rev-parse --short=7 HEAD >"$TARGET/COMMIT" 2>/dev/null || rm -f -- "$TARGET/COMMIT"; fi
printf 'Compiling the recorder.\n'
swiftc -O "$TARGET/mac/recorder.swift" -o "$TARGET/mac/recorder.new"
mv -f -- "$TARGET/mac/recorder.new" "$TARGET/mac/recorder"

# ---- Commands and extensions ----
for name in "${COMMANDS[@]}"; do
  sub=$(command_of "$name")
  {
    printf '#!/bin/bash\n%s\n' "$MARK"
    printf 'exec %s -EsB "$HOME/.local/share/whisptastic/mac_launch.py" %s"$@"\n' "$PYTHON" "${sub:+$sub }"
  } >"$BIN/$name.new"
  chmod 755 "$BIN/$name.new"
  mv -f -- "$BIN/$name.new" "$BIN/$name"
done
for entry in "${EXTENSIONS[@]}"; do
  agent=${entry%%:*} folder=${entry#*:}
  [[ -d $folder ]] || continue
  file="$folder/extensions/whisptastic.ts"
  if [[ -e $file ]] && ! grep -qF "$TARGET/harness.mjs" "$file"; then
    printf 'Kept your own %s. Move it away and run this again to install the extension.\n' "$file"
    continue
  fi
  mkdir -p "$folder/extensions"
  emit_extension "$agent" >"$file"
done

printf '\nWhisptastic is installed. Checking that the window opens ...\n'
if "$BIN/whisptastic" --open-check; then
  printf 'The window opens.\n'
else
  printf 'The window did not report back. Start "whisptastic" from Terminal to see why.\n' >&2
fi
case :$PATH: in *:"$BIN":*) ;; *) printf 'Add %s to your PATH, for zsh: echo '\''export PATH="$HOME/.local/bin:$PATH"'\'' >> ~/.zshrc\n' "$BIN" ;; esac
cat <<'EOF'
On the first recording macOS asks whether your terminal may use the microphone.
Dictation key: Control+Option+V. In Terminal, switch on Settings > Profiles > Keyboard > "Use Option as Meta key".
EOF
