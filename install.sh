#!/usr/bin/bash
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
# Whisptastic installer: sets up or verifies the local dictation tool on this machine.
# Package hints for Fedora (dnf), Debian/Ubuntu (apt) and Arch (pacman), all checks look at files, not packages.
#
#   ./install.sh --check   only report what is missing or different, change nothing
#   ./install.sh           install / repair (idempotent: safe to run again)
#   ./install.sh --self-test            run the unit tests of this source folder, install nothing
#   ./install.sh --list-models          show the model catalog (models.json) and what is installed
#   ./install.sh --model <id> [...]     additionally download these catalog models (SHA256-checked)
#   ./install.sh --shell-integration    also let plain claude, codex, agy, opencode and aider start with dictation
#                                       in new bash, zsh and fish shells (marked block in ~/.bashrc and ~/.zshrc,
#                                       conf.d/whisptastic.fish); kept by later runs until
#   ./install.sh --no-shell-integration takes it out again (rc files backed up before each change)
#
# What it does: checks system packages and file ownership conflicts before modifying anything,
# builds whisper.cpp v1.9.5 in Whisptastic's own versioned engine directory (CPU and, if possible, Vulkan)
# and switches to it only after a successful build, downloads the Parakeet model meanwhile and verifies its size and
# SHA256 before first use, installs program files, launchers, icon, start menu entry and Pi/OMP extensions
# (recording all managed files in a manifest), migrates proven old herdr-voice files, then opens the installed
# window from the menu entry and through the relay. If it does not open, the replaced files go back byte for byte.
# Foreign files and symlinks are never deleted or overwritten. ~/.local/src/whisper.cpp is never modified.
set -euo pipefail
umask 077
# The command that runs this installer again. get-whisptastic.sh sets it: the folder it runs from is removed.
RERUN=${WHISPTASTIC_RERUN:-./install.sh}
early_retry=$RERUN
for arg in "$@"; do
  case $arg in --check|--shell-integration|--no-shell-integration) early_retry+=" $arg" ;; esac
done
[[ ${HOME:-} == /* ]] || {
  printf 'HOME is not set to an absolute path. Set it to your home folder and run %s again.\n' "$early_retry" >&2
  exit 1
}
# Every path below is built from HOME: a trailing slash would end up doubled in the menu entry and compiled files.
while [[ $HOME == ?*/ ]]; do HOME=${HOME%/}; done
case $HOME in
  *[\'\"\`\$\\]* | *$'\n'*)
    printf 'Your home folder path contains quotes, $, ` or \\. The desktop entry cannot hold it safely. Install as a user whose home folder path has none of them.\n' >&2
    exit 1 ;;
esac

HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
TARGET="$HOME/.local/share/whisptastic"
# Compared as folders, since HOME may lie behind a symlink. A symlink at TARGET itself is a conflict, not the copy.
IN_TARGET=0
[[ -L $TARGET || ! $HERE -ef $TARGET ]] || IN_TARGET=1
# The installed copy is run from any folder, so ./install.sh would name nothing there.
[[ -n ${WHISPTASTIC_RERUN:-} ]] || ((!IN_TARGET)) || RERUN='~/.local/share/whisptastic/install.sh'
# A symlink at TARGET is refused and the advice is to remove it, which takes the path through it along. Run from
# another folder, only the path of the folder behind it still names this installer then.
if [[ -z ${WHISPTASTIC_RERUN:-} && -L $TARGET && $HERE -ef $TARGET && ! $PWD -ef $HERE ]]; then
  printf -v RERUN '%q' "$HERE/install.sh"
fi
# For Whisptastic's own Python files. Their bytecode in __pycache__ holds only a hash of the source, so a changed one
# would run although the source matches the file list. With this prefix Python finds no bytecode and compiles the source.
OWN_PYTHON=(/usr/bin/python3 -B -X pycache_prefix=/dev/null)
FILES_COMPARED=0  # until then only the install command finds out what else is in its way
IS_CHECKOUT=0
[[ ! -f $HERE/.git && ! -f $HERE/.git/HEAD ]] || IS_CHECKOUT=1  # .git is a file in a linked worktree
join_comma() {
  local out="" item
  for item in "$@"; do
    [[ -n $out ]] && out+=", "
    out+="$item"
  done
  printf '%s' "$out"
}
# fresh_copy [PATH...]: how to get these program files back. The installed copy has no second copy of them, so it never
# names itself, and the install command stops on a file it does not recognise, so what is still there has to go first.
fresh_copy() {
  local path present= run="Run the install command again: curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash${MODE_PIPE_ARGS}. If you installed from source, run ./install.sh${MODE_ARGS} in that folder instead"
  ((!CHECK)) || run+='. To repair instead of previewing, omit --check; this changes files'
  local -A seen=()
  if ((!IN_TARGET)); then printf 'Get a fresh copy of Whisptastic and run %s again' "$RERUN"; return; fi
  # A checkout in the install folder is its own source, and git has the second copy.
  if ((IS_CHECKOUT)); then
    printf 'Restore the files with git in %s, then run %s again' "${HERE/#"$HOME/"/"~/"}" "$RERUN"; return
  fi
  for path in "$@"; do
    [[ -n $path && -z ${seen[$path]:-} ]] || continue
    seen[$path]=1
    [[ ! -e $path && ! -L $path ]] || present+="${present:+, }${path/#"$HOME/"/"~/"}"
  done
  if [[ -n $present ]]; then printf 'Move %s out of the way, then %s' "$present" "${run,}"
  else printf '%s' "$run"; fi
  ((FILES_COMPARED)) || printf '. If it stops on another file, move that one too and run it again'
}
MANIFEST="$TARGET/.install-manifest.sha256"
OLD_TARGET="$HOME/.local/share/herdr-voice"  # install folder before 1.7.0
ENGINE_ROOT="$TARGET/engine"
WHISPER_TAG=v1.9.5
WHISPER_COMMIT=d1be6fde11ac6e0407606b4e42fe72d34add8037  # tags can be moved, the commit cannot
ENGINE_NAME="whisper.cpp-$WHISPER_TAG-${WHISPER_COMMIT:0:12}"
WHISPER_DIR="$ENGINE_ROOT/$ENGINE_NAME"
ENGINE_CURRENT="$ENGINE_ROOT/current"
MODELS_DIR="$TARGET/models"
LEGACY_WHISPER="$HOME/.local/src/whisper.cpp"  # read-only legacy location, never modified or deleted

KEY_COLOR=0
[[ -t 1 && -z ${NO_COLOR:-} && ${TERM:-} != dumb ]] && KEY_COLOR=1

key_block() {
  if ((KEY_COLOR)); then
    printf '\033[1;7m %s \033[0m%s' "$1" "${2:-}"
  else
    printf '[%s]' "$1"
  fi
}

CHECK=0
SELF_TEST=0
LIST_MODELS=0
WANTED=()     # --model <id>: extra catalog models to download
SHELL_INT=    # on: --shell-integration, off: --no-shell-integration, empty: keep it as it is
expect_model=0
for arg in "$@"; do
  if ((expect_model)); then WANTED+=("$arg"); expect_model=0; continue; fi
  case $arg in
    --check) CHECK=1 ;;
    --herdr) printf 'Note: --herdr is no longer needed, %s works in Herdr without a key binding.\n' "$(key_block 'Ctrl+Alt+V')" ;;
    --list-models) LIST_MODELS=1 ;;
    --self-test) SELF_TEST=1 ;;
    --model) expect_model=1 ;;
    --shell-integration | --no-shell-integration)
      want=on; [[ $arg == --no-* ]] && want=off
      [[ -z $SHELL_INT || $SHELL_INT == "$want" ]] || {
        printf -- '--shell-integration and --no-shell-integration exclude each other, pass only one of them\n' >&2; exit 2; }
      SHELL_INT=$want ;;
    *) printf 'Unknown option: %s (allowed: --check, --list-models, --model <id>, --shell-integration, --no-shell-integration, --self-test)\n' "$arg" >&2; exit 2 ;;
  esac
done
((expect_model)) && { printf -- '--model needs an id, see %s --list-models\n' "$RERUN" >&2; exit 2; }

BASE_RERUN=$RERUN
ACTION_ARGS=
[[ $SHELL_INT != on ]] || ACTION_ARGS+=' --shell-integration'
[[ $SHELL_INT != off ]] || ACTION_ARGS+=' --no-shell-integration'
for id in "${WANTED[@]}"; do
  printf -v quoted_id '%q' "$id"
  ACTION_ARGS+=" --model $quoted_id"
done
MODE_ARGS=
((!CHECK)) || MODE_ARGS+=' --check'
MODE_ARGS+=$ACTION_ARGS
MODE_PIPE_ARGS=
[[ -z $MODE_ARGS ]] || MODE_PIPE_ARGS=" -s --$MODE_ARGS"
APPLY_RERUN=$BASE_RERUN$ACTION_ARGS
CHECK_RERUN="$BASE_RERUN --check$ACTION_ARGS"
RERUN+=$MODE_ARGS

TMP_PATHS=()
PROGRESS_PID=
INTERRUPTED=0
SWITCHED_ANY=0
INSTALL_DONE=0  # installed and opened: only questions are left
PREFETCH_TARGET=  # the model file that start_prefetch may put in place
PREFETCH_FILE=
ACTIVE_DOWNLOAD_ID=
ACTIVE_DOWNLOAD_FILE=
BUILD_LOG="$ENGINE_ROOT/build.log"
BUILD_LOG_INIT=0

stop_progress_printer() {
  if [[ -n ${PROGRESS_PID:-} ]]; then
    kill "$PROGRESS_PID" 2>/dev/null || true
    wait "$PROGRESS_PID" 2>/dev/null || true
    PROGRESS_PID=
  fi
}

# With a second signal pending, bash's own wait can return at once or spin for good, so this asks for the process itself.
# The limit is long because the job may be writing a finished model to disk.
await_end() {  # await_end PID...
  local try
  for try in {1..1200}; do
    kill -0 "$@" 2>/dev/null || return 0
    sleep 0.05 || true
  done
}
wait_prefetch() {
  prefetch_rc=0
  wait "$PREFETCH_PID" || prefetch_rc=$?
  PREFETCH_PID=
}
stop_prefetch() {
  # the model download of start_prefetch, even when stopped before its PID was saved
  local -a p=(${PREFETCH_PID:-} $(jobs -pr))
  ((${#p[@]})) || return 0
  kill "${p[@]}" 2>/dev/null || true
  await_end "${p[@]}"
  [[ -z ${PREFETCH_PID:-} ]] || wait_prefetch
}
cleanup_tmp() {
  trap '' HUP TERM  # a second signal must not cut the cleanup short
  stop_progress_printer
  stop_prefetch
  if [[ -n ${PREFETCH_FILE:-} ]]; then
    # Two signals can mask the job's exit status. Only a transfer between resume and verification
    # hands its file back: either name check may have found someone else's file instead.
    if [[ -d $PREFETCH_STATE/fetching ]]; then
      finish_download "$REQUIRED_MODEL" "$PREFETCH_FILE"
    else
      rmdir -- "${PREFETCH_FILE%/*}" 2>/dev/null || true
    fi
  fi
  if [[ -n ${ACTIVE_DOWNLOAD_ID:-} && -n ${ACTIVE_DOWNLOAD_FILE:-} ]]; then
    finish_download "$ACTIVE_DOWNLOAD_ID" "$ACTIVE_DOWNLOAD_FILE"
    ACTIVE_DOWNLOAD_ID=
    ACTIVE_DOWNLOAD_FILE=
  fi
  local p
  for p in "${TMP_PATHS[@]+"${TMP_PATHS[@]}"}"; do
    [[ -n $p && -e $p ]] && rm -rf -- "$p"
  done
  return 0  # under set -e a false last test in the EXIT trap would turn success into exit 1
}
KEEP_DIR=  # set while an earlier version can still be put back, see keep()
LOCK_FD=   # set once this run holds the install lock
unlock() { [[ -z $LOCK_FD ]] || flock -u "$LOCK_FD"; }
# For what loads from the internet: after a SIGKILL it can live on for hours, and with the lock it would block every rerun.
# Call it inside ( ... ): redirecting a function would send the Ctrl+C message into the build log as well.
release_lock_fd() { [[ -z $LOCK_FD ]] || exec {LOCK_FD}<&-; }
on_exit() {
  [[ -z $KEEP_DIR ]] || restore_previous
  cleanup_tmp
  unlock
}
trap on_exit EXIT
trap 'exit 129' HUP
trap 'exit 143' TERM

if ((SELF_TEST)); then
  [[ -f $HERE/test_voice.py ]] || {
    printf 'No unit tests here: --self-test runs from a source folder, not from an install or a release. Run it from a clone of the repository, or leave out --self-test to install.\n' >&2; exit 1; }
  # without the relay id of a whisptastic-agent session this may run in: no test can reach that session
  if (cd "$HERE" && env -u WHISPTASTIC_RELAY /usr/bin/python3 -B -m unittest); then exit 0; fi
  [[ -n ${WAYLAND_DISPLAY:-} ]] || printf 'WAYLAND_DISPLAY is unset; the GTK tests need a Wayland session (or headless weston).\n' >&2
  exit 1
fi

# Package names differ per distribution, the checks do not: they look for commands and files.
. /etc/os-release 2>/dev/null || true
case " ${ID:-} ${ID_LIKE:-} " in
  *" fedora "*|*" rhel "*)
    PKG="sudo dnf install"
    BASE_PKGS="python3-gobject gobject-introspection gtk4 bubblewrap pipewire-utils util-linux curl git cmake make gcc-c++"
    LAYER_PKGS="gtk4-layer-shell"
    GPU_PKGS="vulkan-headers vulkan-loader-devel glslc spirv-headers-devel mesa-vulkan-drivers" ;;
  *" debian "*|*" ubuntu "*)
    PKG="sudo apt install"
    BASE_PKGS="python3-gi python3-gi-cairo gir1.2-gtk-4.0 bubblewrap pipewire-bin util-linux curl git cmake make g++"
    LAYER_PKGS="libgtk4-layer-shell0 gir1.2-gtk4layershell-1.0 (Debian 13 and newer, not packaged in Ubuntu 24.04)"
    GPU_PKGS="libvulkan-dev glslc spirv-headers mesa-vulkan-drivers" ;;
  *" arch "*)
    PKG="sudo pacman -S --needed"
    BASE_PKGS="python-gobject python-cairo gtk4 bubblewrap pipewire pipewire-audio util-linux curl git cmake make gcc"
    LAYER_PKGS="gtk4-layer-shell"
    GPU_PKGS="vulkan-headers vulkan-icd-loader shaderc spirv-headers vulkan-radeon" ;;
  *)
    PKG="install with your package manager:"
    BASE_PKGS="PyGObject with cairo support, GTK 4, bubblewrap, PipeWire tools (pw-record, pw-dump), util-linux, curl, git, cmake, make, a C++ compiler"
    LAYER_PKGS="gtk4-layer-shell with its GObject introspection data"
    GPU_PKGS="Vulkan headers and loader, glslc, SPIR-V headers, Mesa RADV" ;;
esac

# offer_packages MISSING: shows the exact install command and runs it only after a yes in a terminal.
offer_packages() {
  local answer=
  local -a command=()
  if ((CHECK)) || [[ $PKG != sudo\ * || ! -t 0 || ! -t 1 ]]; then return 1; fi
  printf '\nMissing: %s\nThis installs them, with your password:\n  %s %s\n' "$1" "$PKG" "$BASE_PKGS"
  read -r -p 'Run it now? [y/N] ' answer || return 1
  [[ $answer == [Yy] || $answer == [Yy][Ee][Ss] ]] || return 1
  read -r -a command <<< "$PKG $BASE_PKGS"
  "${command[@]}" || return 1
}

# The model catalog below needs Python already.
if [[ ! -x /usr/bin/python3 ]] && ! offer_packages python3; then
  printf 'Missing: python3. Install Python 3 and these packages, then run %s again:\n  %s %s\n' "$RERUN" "$PKG" "$BASE_PKGS" >&2
  exit 1
fi
# Recognition needs math.sumprod, new in 3.12. Without this check the install succeeds and the first recording fails.
# Turning the shell integration off stays possible on an older system.
[[ $SHELL_INT == off ]] || python_version=$(/usr/bin/python3 -I -B -c 'import sys; print("%d.%d" % sys.version_info[:2]); sys.exit(sys.version_info < (3, 12))') || {
  printf 'Whisptastic needs Python 3.12 or newer, and /usr/bin/python3 is %s. Use a release of your distribution that ships it, such as Ubuntu 24.04 or Debian 13. Nothing was changed.\n' "${python_version:-not working}" >&2
  exit 1
}

# Each module comes after the ones it imports, so an update cut off between two files still starts.
PROGRAM_FILES=(
  i18n.py keyservice.py backend.py hotkey.py dictionary.py sound.py keytest.py bridge.py
  opencheck.py voice.py settings_window.py relay.py start_voice.py start_relay.py
  voice.css harness.mjs agent-editor codex-editor draft-editor
  right-ctrl-service whisptastic-keys.service
  shell-init.sh shell-init.fish whisptastic.svg whisptastic-mark.svg
  icons/whisptastic-mini-symbolic.svg icons/whisptastic-expand-symbolic.svg
  sounds/bell-window-system.oga sounds/bell-window-system.oga.license
  sounds/dialog-error.oga sounds/dialog-error.oga.license
  sounds/dialog-error-serious.oga sounds/dialog-error-serious.oga.license
  LICENSE LICENSES/CC-BY-SA-4.0.txt THIRD_PARTY.md SECURITY.md
  install.sh models.json VERSION CHANGELOG.md
)
PROGRAM_BINS=(whisptastic whisptastic-agent codex-voice agent-voice opencode-voice aider-voice agy-voice pi-voice)
LAUNCHERS=(whisptastic whisptastic-agent codex-voice opencode-voice aider-voice agy-voice pi-voice)

declare -A MODEL_FILE=() MODEL_URL=() MODEL_SHA=() MODEL_BYTES=()
MODEL_IDS=()
REQUIRED_MODEL=
# Turning the shell integration off needs neither the files of this folder nor the model catalog, so an unreadable one
# does not stop that.
if [[ $SHELL_INT != off ]] || ((LIST_MODELS || ${#WANTED[@]})); then
  # The files of this folder that are installed, and read on the way. Listing the models reads only the catalog's.
  files=("${PROGRAM_FILES[@]}" "${PROGRAM_BINS[@]/#/bin/}")
  if ((LIST_MODELS || IN_TARGET)); then files=(i18n.py backend.py models.json); fi
  for f in "${files[@]}"; do
    [[ ! -f $HERE/$f || -r $HERE/$f ]] || {
      printf '%s cannot be read. Nothing was modified. Give yourself read access to it, then run %s again.\n' "$HERE/$f" "$RERUN" >&2
      exit 1
    }
  done

# Model catalog: models.json is the single source (file, id, URL, SHA256 from Hugging Face LFS, size).
# One line per model: id file sha256 bytes default url. Only catalog files are ever installed.
for f in models.json backend.py i18n.py; do
  [[ -f $HERE/$f && -r $HERE/$f ]] || {
    printf '%s is missing or cannot be read, stopping. %s.\n' "$f" "$(fresh_copy "$TARGET/$f")" >&2; exit 1; }
done
# The same validation as the app (backend.load_catalog, strict): one bad entry stops the installer instead
# of installing from half a catalog. Captured first, because a failing process substitution would not stop set -e.
# Importing a module runs it, so the installed copy first compares both modules with its file list. If one differs or
# cannot be compared, only the JSON is read: --check and an install go on to the file check below, which says what to do.
# The first line of the output is the result of that comparison. It is a run of its own, because a Python module it
# loaded before reading the catalog could no longer be hidden by a foreign file there, and that file would go unnamed.
catalog_status=0
own_modules=trusted  # or unlisted, or changed and the names
if ((IN_TARGET && !IS_CHECKOUT)); then
  catalog=$(/usr/bin/python3 -I -B -c '
import hashlib, json, os, re, sys
from pathlib import Path
here, manifest = sys.argv[1:]

def changed_modules():
    """The names that differ from the file list, or None if it does not cover both."""
    names = ("i18n.py", "backend.py")
    # Hashed before the list is read: an update running meanwhile lists a new hash before it replaces the file.
    found = {name: hashlib.sha256((Path(here) / name).read_bytes()).hexdigest() for name in names}
    listed = {name: set() for name in names}
    try:
        if os.path.islink(manifest):
            return None
        lines = Path(manifest).read_bytes().splitlines()
    except OSError:
        return None
    for line in lines:
        entry = re.fullmatch(rb"([0-9a-f]{64})\s\s(/.*)", line)
        for name in names:
            # Any home folder will do: after a rename the list still names the old one.
            if entry and entry[2].endswith(b"/.local/share/whisptastic/" + name.encode()):
                listed[name].add(entry[1].decode())
    changed = [name for name in names
               if listed[name] and (found[name] not in listed[name] or os.path.islink(os.path.join(here, name)))]
    return changed if changed or all(listed.values()) else None

def plain_catalog():
    """The entries without the two modules. Checked as far as bash needs it, which evaluates what it calculates with."""
    entries = json.loads((Path(here) / "models.json").read_text(encoding="utf-8"))["models"]
    fields = (("id", r"[a-z0-9-]{1,40}"), ("file", r"ggml-[A-Za-z0-9._-]{1,80}\.bin"), ("sha256", r"[0-9a-f]{64}"),
              ("bytes", r"[1-9][0-9]{0,15}"), ("url", r"https://[A-Za-z0-9._/-]+"))
    for entry in entries:
        if not all(re.fullmatch(pattern, str(entry[field])) for field, pattern in fields):
            raise ValueError(entry)
    if not any(entry.get("default", False) is True for entry in entries):
        raise ValueError("no default model")
    return entries

changed = changed_modules()
print("unlisted" if changed is None else " ".join(["changed", *changed]) if changed else "trusted", flush=True)
if changed is None or changed:
    try:
        for m in plain_catalog():
            print(m["id"], m["file"], m["sha256"], m["bytes"], int(m.get("default", False) is True), m["url"])
    except Exception:
        sys.exit(8)
' "$HERE" "$MANIFEST") || catalog_status=$?
  own_modules=${catalog%%$'\n'*}
  catalog=${catalog#*$'\n'}
fi
if [[ $own_modules == changed* ]] && ((LIST_MODELS || catalog_status)); then  # the file check below is never reached
  read -r -a changed_modules <<< "${own_modules#changed}"
  printf 'Changed since it was installed, and needed for this run: %s. %s.\n' \
    "$(join_comma "${changed_modules[@]}")" "$(fresh_copy "${changed_modules[@]/#/"$TARGET/"}")" >&2
  exit 1
fi
read_catalog() {  # with "bypass", files in $HERE cannot replace Python's own modules
  local flags=(-I)
  [[ $1 != bypass ]] || flags+=(-S)
  "${OWN_PYTHON[@]}" "${flags[@]}" -c '
import os, sys
here, bypass = sys.argv[1], sys.argv[2] == "bypass"
started_with = set(sys.modules)
sys.path.insert(len(sys.path) if bypass else 0, here)
from pathlib import Path

def deepest_here(exc):
    import traceback
    found = None
    for frame in traceback.extract_tb(exc.__traceback__):
        if os.path.dirname(os.path.abspath(frame.filename)) == os.path.abspath(here):
            found = os.path.basename(frame.filename)
    return found

try:
    import i18n
    if not (isinstance(getattr(i18n, "STRINGS", None), dict) and callable(getattr(i18n, "t", None))):
        sys.exit(5)
except Exception:
    sys.exit(5)
try:
    compile((Path(here) / "backend.py").read_text(encoding="utf-8"), str(Path(here) / "backend.py"), "exec")
except Exception:
    sys.exit(6)
try:
    import backend
    if not hasattr(backend, "load_catalog"):
        sys.exit(6)
    load_catalog = backend.load_catalog
except Exception as exc:
    sys.exit(5 if deepest_here(exc) == "i18n.py" else 3)
try:
    catalog = load_catalog(Path(here) / "models.json", strict=True)
    lines = [(m["id"], m["file"], m["sha256"], m["bytes"], int(m.get("default", False)), m["url"]) for m in catalog]
except ValueError:
    import json
    try:
        entries = json.loads((Path(here) / "models.json").read_text(encoding="utf-8"))["models"]
        if not isinstance(entries, list):
            sys.exit(8)
    except Exception:
        sys.exit(8)
    try:
        if any(isinstance(entry, dict) and any(isinstance(entry.get(k), str) and entry[k] not in backend.STRINGS
               for k in backend.TEXT_FIELDS) for entry in entries):
            sys.exit(4)
    except Exception:
        pass
    sys.exit(7)
except Exception as exc:  # load_catalog itself is cut off or a helper failed unexpectedly
    sys.exit(5 if deepest_here(exc) == "i18n.py" else 3)
if not any(line[4] for line in lines):
    sys.exit(7)
if bypass:
    from importlib.machinery import PathFinder
    hiding = set()
    for name in set(sys.modules) - started_with:
        spec = None if "." in name else PathFinder.find_spec(name, [here])
        if spec and spec.origin and not (getattr(sys.modules[name], "__file__", None) or "").startswith(here + os.sep):
            hiding.add(os.path.relpath(spec.origin, here).split(os.sep)[0])
    if hiding:
        print("\n".join(sorted(hiding)))
        sys.exit(9)
for line in lines:
    print(*line)
' "$HERE" "$1"
}
# The second pass decides whose fault a failure is: without files that hide a Python module, such as a json.py of the
# user, an intact file can no longer fail because of them.
if [[ $own_modules == trusted ]]; then
  catalog=$(read_catalog plain 2>/dev/null) || { catalog_status=0; catalog=$(read_catalog bypass) || catalog_status=$?; }
fi
manifest_helper_state() {  # prints match, changed, or unknown for one file under $HERE
  local name=$1 sha
  if ((IN_TARGET)) && [[ -f $MANIFEST && -r $MANIFEST && ! -L $MANIFEST ]] && command -v sha256sum >/dev/null; then
    if grep -Fq -- "  $TARGET/$name" "$MANIFEST"; then
      sha=$(sha256sum -- "$HERE/$name"); sha=${sha%% *}
      if grep -Fxq -- "$sha  $TARGET/$name" "$MANIFEST"; then printf match; else printf changed; fi
      return
    fi
  fi
  printf unknown
}
# stop_on FILE PROBLEM: only for a file that is at fault, never for one the file list proves intact.
stop_on() {
  if [[ $(manifest_helper_state "$1") == match ]]; then
    printf '%s does not work, although it is unchanged since the installation, stopping. %s.\n' "$1" "$(fresh_copy)" >&2; exit 1
  fi
  printf '%s %s, stopping. %s.\n' "$1" "$2" "$(fresh_copy "$TARGET/$1")" >&2; exit 1
}
if ((catalog_status == 9)); then
  mapfile -t hiding <<< "$catalog"
  hiding=("${hiding[@]/#/${HERE/#"$HOME/"/"~/"}/}")
  printf -v hiding_list '%s, ' "${hiding[@]}"
  printf 'Not part of Whisptastic, but in the way of a Python module it needs, stopping: %s. Move what is named here out of the way, then run %s again.\n' \
    "${hiding_list%, }" "$RERUN" >&2; exit 1
elif ((catalog_status == 5)); then stop_on i18n.py 'is damaged'
elif ((catalog_status == 6)); then stop_on backend.py 'is damaged'
elif ((catalog_status == 8)); then stop_on models.json 'is invalid'
elif ((catalog_status == 3)); then
  b_state=$(manifest_helper_state backend.py)
  i_state=$(manifest_helper_state i18n.py)
  if [[ $b_state == match && $i_state == changed ]]; then stop_on i18n.py 'is damaged'
  elif [[ $i_state == match && $b_state == changed ]]; then stop_on backend.py 'is damaged'
  fi
  printf 'Could not determine whether backend.py or i18n.py is damaged, stopping. %s.\n' "$(fresh_copy)" >&2; exit 1
elif ((catalog_status == 4)); then
  m_state=$(manifest_helper_state models.json)
  i_state=$(manifest_helper_state i18n.py)
  if [[ $i_state == changed && $m_state == match ]]; then stop_on i18n.py 'may be damaged'
  elif [[ $m_state == changed && $i_state == match ]]; then stop_on models.json 'is invalid'
  fi
  printf 'Could not determine whether models.json or i18n.py is invalid, stopping. %s.\n' "$(fresh_copy)" >&2; exit 1
elif ((catalog_status)); then
  m_state=$(manifest_helper_state models.json)
  b_state=$(manifest_helper_state backend.py)
  if [[ $b_state == changed && $m_state == match ]]; then stop_on backend.py 'is damaged'
  elif ((!IN_TARGET)) || [[ $m_state == changed && $b_state == match ]]; then stop_on models.json 'is invalid'
  fi
  printf 'Could not determine whether models.json or backend.py is at fault, stopping. %s.\n' "$(fresh_copy)" >&2; exit 1
fi
while read -r id file sha bytes default url; do
  MODEL_IDS+=("$id"); MODEL_FILE[$id]=$file; MODEL_URL[$id]=$url; MODEL_SHA[$id]=$sha; MODEL_BYTES[$id]=$bytes
  [[ $default == 1 ]] && REQUIRED_MODEL=$id
done <<< "$catalog"
fi
declare -A _seen_wanted=()
_dedup_wanted=()
for id in "${WANTED[@]+"${WANTED[@]}"}"; do
  [[ -n $id && -n ${MODEL_FILE[$id]:-} ]] || { printf 'Unknown model: %s (see %s --list-models)\n' "$id" "$BASE_RERUN" >&2; exit 2; }
  if [[ -z ${_seen_wanted[$id]:-} ]]; then
    _seen_wanted[$id]=1
    _dedup_wanted+=("$id")
  fi
done
WANTED=("${_dedup_wanted[@]+"${_dedup_wanted[@]}"}")
if ((LIST_MODELS)); then
  for id in "${MODEL_IDS[@]}"; do
    state="not installed"
    if [[ -f "$MODELS_DIR/${MODEL_FILE[$id]}" ]]; then state=installed
    elif [[ -f "$LEGACY_WHISPER/models/${MODEL_FILE[$id]}" ]]; then state="installed (legacy)"
    fi
    [[ $id == "$REQUIRED_MODEL" ]] && state="$state, default"
    printf '  %-18s %5d MB  %s\n' "$id" $((MODEL_BYTES[$id] / 1000000)) "$state"
  done
  printf '\nInstall: %s --model <id>\n' "$BASE_RERUN"
  exit 0
fi

IS_TTY_OUT=0
[[ -t 1 ]] && IS_TTY_OUT=1
IS_TTY_ERR=0
[[ -t 2 ]] && IS_TTY_ERR=1
COLOR_OUT=$KEY_COLOR
COLOR_ERR=0
((IS_TTY_ERR)) && [[ -z ${NO_COLOR:-} && ${TERM:-} != dumb ]] && COLOR_ERR=1
# Redrawing a live progress line emits CSI K (ESC), so NO_COLOR and TERM=dumb stay plain text too.
LIVE_PROGRESS=$COLOR_OUT

UTF8_LOCALE=0
case ${LC_ALL:-${LC_CTYPE:-${LANG:-}}} in
  *[Uu][Tt][Ff]*8*) UTF8_LOCALE=1 ;;
esac
if ((UTF8_LOCALE)); then
  SEP='·'
  SPINNER_FRAMES=('⠋' '⠙' '⠹' '⠸' '⠼' '⠴' '⠦' '⠧' '⠇' '⠏')
else
  SEP='-'
  SPINNER_FRAMES=('-' '\' '|' '/')
fi

if ((COLOR_OUT)); then
  C_RST=$'\033[0m'
  C_H=$'\033[1m'
  C_HN=$'\033[1;36m'
  C_OK=$'\033[32m'
  C_TODO=$'\033[1;33m'
  C_INFO=$'\033[34m'
  C_ERR=$'\033[1;31m'
  C_DIM=$'\033[2m'
  C_SPIN=$'\033[36m'
else
  C_RST= C_H= C_HN= C_OK= C_TODO= C_INFO= C_ERR= C_DIM= C_SPIN=
fi
if ((COLOR_ERR)); then
  CE_RST=$'\033[0m'
  CE_ERR=$'\033[1;31m'
  CE_STOP=$'\033[1;33m'
  CE_DIM=$'\033[2m'
else
  CE_RST= CE_ERR= CE_STOP= CE_DIM=
fi

TERM_COLS=100
if ((IS_TTY_OUT)); then
  if [[ ${COLUMNS:-} =~ ^[0-9]+$ ]] && ((COLUMNS >= 40)); then
    TERM_COLS=$COLUMNS
  else
    _tty_sz=$(stty size <&1 2>/dev/null || true)
    if [[ $_tty_sz =~ ^[0-9]+[[:space:]]+([0-9]+)$ ]] && ((BASH_REMATCH[1] >= 40)); then
      TERM_COLS=${BASH_REMATCH[1]}
    fi
  fi
fi

# One list defines both stage numbering (== N/total Title) and the closing summary row labels.
STAGES=(
  "System|System packages and environment"
  "Conflicts|Conflict check"
  "Speech engine|Speech engine"
  "Models|Models"
  "Program files|Program files"
  "Launchers, menu|Launchers, icon, menu entry"
  "Agents|Agent integrations"
  "Opens|Does it open?"
)
STAGE_TOTAL=${#STAGES[@]}
STAGE_INDEX=0
CURRENT_STAGE_TITLE=
CURRENT_SUBSTEP=
INSTALLED_VERSION=
THIS_VERSION=$(head -n 1 -- "$HERE/VERSION" 2>/dev/null | tr -d '[:space:]' || true)
[[ -n $THIS_VERSION ]] || THIS_VERSION=unknown
# A packed release carries its commit in COMMIT, a checkout is asked (its own only, never one around it).
THIS_COMMIT=
if [[ -e $HERE/.git ]] && command -v git >/dev/null 2>&1; then
  if THIS_COMMIT=$(GIT_OPTIONAL_LOCKS=0 git -C "$HERE" log -1 --abbrev=7 --format='%h of %cs' 2>/dev/null) \
     && [[ -n $THIS_COMMIT ]]; then
    [[ -z $(GIT_OPTIONAL_LOCKS=0 git -C "$HERE" status --porcelain 2>/dev/null) ]] || THIS_COMMIT+=", with changed files"
  fi
elif [[ -f $HERE/COMMIT && -r $HERE/COMMIT ]]; then
  THIS_COMMIT=$(head -n 1 -- "$HERE/COMMIT")
fi
THIS_LABEL="$THIS_VERSION${THIS_COMMIT:+ (commit $THIS_COMMIT)}"
if [[ -f "$TARGET/VERSION" && ! -L "$TARGET/VERSION" ]]; then
  _inst_ver=$(head -n 1 -- "$TARGET/VERSION" 2>/dev/null | tr -d '[:space:]' || true)
  [[ $_inst_ver =~ ^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$ ]] && INSTALLED_VERSION=$_inst_ver
fi

STAGE_SHORT=()
STAGE_TODOS=()
STAGE_CONFLICTS=()
STAGE_FAILURES=()
STAGE_FIRST_OPEN=()
STAGE_NOTE=()

disp() {
  local s=$1 home_no_slash=${HOME%/}
  if [[ -n $home_no_slash ]]; then
    # A path quoted as $'...' keeps HOME in full: the shell expands no ~ inside the quotes.
    s=${s//"\$'$home_no_slash/"/$'\1'}
    s=${s//"$home_no_slash/"/"~/"}
    s=${s//$'\1'/"\$'$home_no_slash/"}
    [[ $s == "$home_no_slash" ]] && s="~"
  fi
  printf '%s' "$s"
}

wrap_todo_items() {
  local lead=$1; shift
  local maxw=$TERM_COLS line="        $lead" item first=1
  for item in "$@"; do
    if ((${#line} + 1 + ${#item} <= maxw)); then
      line+=" $item"
    else
      if ((first)); then
        printf '  %sTODO%s  %s\n' "$C_TODO" "$C_RST" "${line#        }"
        first=0
      else
        printf '%s\n' "$line"
      fi
      line="        $item"
    fi
  done
  if ((first)); then
    printf '  %sTODO%s  %s\n' "$C_TODO" "$C_RST" "${line#        }"
  else
    printf '%s\n' "$line"
  fi
}

COLLAPSED_ITEMS=()
collapse_stage_files() {
  local -a top=() dirs=()
  local -A dir_count=() dir_first=()
  local item folder
  for item in "$@"; do
    if [[ $item != */* ]]; then
      top+=("$item")
    else
      folder="${item%%/*}/"
      if [[ -z ${dir_count[$folder]:-} ]]; then
        dirs+=("$folder")
        dir_count[$folder]=1
        dir_first[$folder]=$item
      else
        dir_count[$folder]=$((dir_count[$folder] + 1))
      fi
    fi
  done
  COLLAPSED_ITEMS=("${top[@]+"${top[@]}"}")
  for folder in "${dirs[@]+"${dirs[@]}"}"; do
    if ((dir_count[$folder] == 1)); then
      COLLAPSED_ITEMS+=("${dir_first[$folder]}")
    else
      COLLAPSED_ITEMS+=("${folder} (${dir_count[$folder]} files)")
    fi
  done
}

record_stage_open() {
  local msg=$1
  if ((STAGE_INDEX > 0)) && [[ -z ${STAGE_FIRST_OPEN[STAGE_INDEX]:-} ]]; then
    STAGE_FIRST_OPEN[STAGE_INDEX]=$msg
  fi
}

ok() {
  local msg
  msg=$(disp "$*")
  hold STAGE_HELD "  ${C_OK}ok${C_RST}    $msg" || printf '  %sok%s    %s\n' "$C_OK" "$C_RST" "$msg"
}

# Installing says one line per passed stage, so a stage's lines wait: a TODO, conflict or error prints the
# heading and all of them, a passing stage prints only its notes. --check prints everything as it comes.
STAGE_SHOWN=1
STAGE_HELD=()
STAGE_NOTES=()
STAGE_DIRECT=0
hold() {  # hold ARRAY LINE, false when the stage already shows its lines
  ((!STAGE_SHOWN)) || return 1
  [[ $1 != STAGE_NOTES ]] || ((!STAGE_DIRECT)) || return 1
  local -n held=$1
  held+=("$2")
}

reveal() {
  ((!STAGE_SHOWN)) || return 0
  STAGE_SHOWN=1
  stage_heading
  local line
  for line in "${STAGE_HELD[@]+"${STAGE_HELD[@]}"}" "${STAGE_NOTES[@]+"${STAGE_NOTES[@]}"}"; do
    printf '%s\n' "$line"
  done
}

close_stage() {
  ((!STAGE_SHOWN)) || return 0
  STAGE_SHOWN=1
  local name=${STAGE_SHORT[STAGE_INDEX]/Launchers, menu/Launchers and menu} line
  printf '  %sok%s    %d/%d %s\n' "$C_OK" "$C_RST" "$STAGE_INDEX" "$STAGE_TOTAL" "$name"
  for line in "${STAGE_NOTES[@]+"${STAGE_NOTES[@]}"}"; do printf '%s\n' "$line"; done
}

stage_heading() {
  local total=$STAGE_TOTAL
  ((STAGE_INDEX <= STAGE_TOTAL)) || total=$STAGE_INDEX
  printf '\n%s== %d/%d%s %s%s%s\n' "$C_HN" "$STAGE_INDEX" "$total" "$C_RST" "$C_H" "$CURRENT_STAGE_TITLE" "$C_RST"
}

todo() {
  reveal
  local msg
  msg=$(disp "$*")
  printf '  %sTODO%s  %s\n' "$C_TODO" "$C_RST" "$msg"
  TODOS=$((TODOS + 1))
  if ((STAGE_INDEX > 0)); then
    STAGE_TODOS[STAGE_INDEX]=$(( ${STAGE_TODOS[STAGE_INDEX]:-0} + 1 ))
    record_stage_open "$msg"
  fi
}

todo_group() {
  reveal
  local count=$1 summary_note=$2 lead=$3
  shift 3
  local msg
  msg=$(disp "$lead")
  if (($#)); then
    wrap_todo_items "$msg" "$@"
  else
    printf '  %sTODO%s  %s\n' "$C_TODO" "$C_RST" "$msg"
  fi
  TODOS=$((TODOS + count))
  if ((STAGE_INDEX > 0)); then
    STAGE_TODOS[STAGE_INDEX]=$(( ${STAGE_TODOS[STAGE_INDEX]:-0} + count ))
    record_stage_open "$summary_note"
  fi
}

conflict() {
  reveal
  local msg
  msg=$(disp "$*")
  printf '  %sCONFLICT%s  %s\n' "$CE_ERR" "$CE_RST" "$msg" >&2
  CONFLICTS=$((CONFLICTS + 1))
  if ((STAGE_INDEX > 0)); then
    STAGE_CONFLICTS[STAGE_INDEX]=$(( ${STAGE_CONFLICTS[STAGE_INDEX]:-0} + 1 ))
    record_stage_open "$msg"
  fi
}

fail_item() {
  reveal
  local msg
  msg=$(disp "$*")
  printf '  %sFAIL%s  %s\n' "$CE_ERR" "$CE_RST" "$msg" >&2
  FAILURES=$((FAILURES + 1))
  if ((STAGE_INDEX > 0)); then
    STAGE_FAILURES[STAGE_INDEX]=$(( ${STAGE_FAILURES[STAGE_INDEX]:-0} + 1 ))
    record_stage_open "$msg"
  fi
}

fail() {
  stop_progress_printer
  ((LIVE_PROGRESS)) && [[ -n ${CURRENT_SUBSTEP:-} ]] && printf '\r\033[K'
  reveal
  local msg
  msg=$(disp "$*")
  printf '  %sERROR%s %s\n' "$CE_ERR" "$CE_RST" "$msg" >&2
  exit 1
}

info() {
  local msg
  msg=$(disp "$*")
  hold STAGE_NOTES "  ${C_INFO}info${C_RST}  $msg" || printf '  %sinfo%s  %s\n' "$C_INFO" "$C_RST" "$msg"
}

detail() { ((!CHECK)) || info "$@"; }  # nothing to act on: only --check reads it
changed() { if ((CHECK)); then ok "$@"; else info "$@"; fi; }  # one of the user's own files: said in a passed stage too

step() {
  ((STAGE_INDEX == 0)) || close_stage
  STAGE_INDEX=$((STAGE_INDEX + 1))
  local short title
  if ((STAGE_INDEX <= STAGE_TOTAL)); then
    short=${STAGES[STAGE_INDEX - 1]%%|*}
    title=${STAGES[STAGE_INDEX - 1]#*|}
  else
    title=${1:-"Stage $STAGE_INDEX"}
    short=$title
  fi
  CURRENT_STAGE_TITLE=$title
  CURRENT_SUBSTEP=
  STAGE_SHORT[STAGE_INDEX]=$short
  STAGE_TODOS[STAGE_INDEX]=0
  STAGE_CONFLICTS[STAGE_INDEX]=0
  STAGE_FAILURES[STAGE_INDEX]=0
  STAGE_FIRST_OPEN[STAGE_INDEX]=
  STAGE_NOTE[STAGE_INDEX]=
  STAGE_HELD=()
  STAGE_NOTES=()
  STAGE_SHOWN=$CHECK
  ((!CHECK)) || stage_heading
}

# From stage 5 until the opening check has passed, every file is copied before it changes (keep), so a failed
# check, an error or Ctrl+C puts the earlier version back.
STATE_DIR="$HOME/.local/state/whisptastic"
ANSWER_FILE="$STATE_DIR/shell-integration-answer"
PARTIAL_DIRS=("$STATE_DIR/partial" "$MODELS_DIR/.partial")  # the second one only when the first is on another disk
KEPT_PATHS=()
declare -A KEPT=()
MOVED_FROM=
MOVED_TO=
RESTORED=0

keep() {  # keep PATH, before the first change of it
  local path=$1 n
  [[ -n $KEEP_DIR && -z ${KEPT[$path]:-} ]] || return 0
  n=${#KEPT_PATHS[@]}
  if [[ -e $path || -L $path ]]; then
    cp -a -- "$path" "$KEEP_DIR/$n" || fail "could not keep a copy of $path, so it is not replaced. Check the permissions and free space in your home folder, then run $RERUN again"
  fi
  KEPT[$path]=$((n + 1))
  KEPT_PATHS+=("$path")
}

drop() {  # remove a file the earlier version may need back
  keep "$1"
  rm -f -- "$1"
}

arm_restore() {
  mkdir -p -- "$STATE_DIR"
  KEEP_DIR=$(mktemp -d "$STATE_DIR/previous.XXXXXX")
}

discard_previous() {
  if [[ -n $KEEP_DIR ]]; then
    rm -rf -- "$KEEP_DIR"
    KEEP_DIR=
  fi
  if ((!CHECK)) && [[ -d $STATE_DIR ]]; then
    local old
    for old in "$STATE_DIR"/previous.*; do
      if [[ -d $old && ! -L $old ]]; then rm -rf -- "$old"; fi
    done
  fi
}

restore_previous() {
  [[ -n $KEEP_DIR ]] || return 0
  local i path dir=$KEEP_DIR failed=0
  KEEP_DIR=
  for ((i = ${#KEPT_PATHS[@]} - 1; i >= 0; i--)); do
    path=${KEPT_PATHS[i]}
    if [[ -e $dir/$i || -L $dir/$i ]]; then
      { mkdir -p -- "$(dirname -- "$path")" && rm -f -- "$path" && cp -a -- "$dir/$i" "$path"; } || failed=1
    else
      rm -f -- "$path" || failed=1
    fi
  done
  if [[ -n $MOVED_TO && -d $MOVED_TO && ! -e $MOVED_FROM ]]; then mv -- "$MOVED_TO" "$MOVED_FROM" || failed=1; fi
  refresh_menu_caches
  if ((failed)); then
    local unrestored="$STATE_DIR/unrestored.${dir##*.}"  # a name no later run removes
    mv -- "$dir" "$unrestored" && dir=$unrestored
    printf 'Not every file could be put back. The earlier copies are in %s\nCopy what you need from there, then run %s again.\n' "$dir" "$RERUN" >&2
    return 0
  fi
  RESTORED=1
  rm -rf -- "$dir"
  if [[ -n ${BACKUP_DIR:-} && -d $BACKUP_DIR && ! -L $BACKUP_DIR ]]; then
    rm -rf -- "$BACKUP_DIR"
    BACKUP_DIR=
  fi
}

refresh_menu_caches() {
  gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" >/dev/null 2>&1 || true
  command -v kbuildsycoca6 >/dev/null && kbuildsycoca6 >/dev/null 2>&1 || true
}

on_int() {
  INTERRUPTED=1
  trap '' INT HUP TERM  # a second Ctrl+C would end this run before the download job has saved its bytes
  stop_progress_printer
  stop_prefetch  # before the message, which says whether the model has arrived
  [[ -n $PREFETCH_TARGET && -e $PREFETCH_TARGET ]] && SWITCHED_ANY=1
  local detail="" stage_desc
  [[ -n ${CURRENT_SUBSTEP:-} ]] && detail=" ($CURRENT_SUBSTEP)"
  if ((STAGE_INDEX > 0)); then
    local total=$STAGE_TOTAL
    ((STAGE_INDEX > total)) && total=$STAGE_INDEX
    stage_desc="stage ${STAGE_INDEX}/${total}, ${CURRENT_STAGE_TITLE}${detail}"
  else
    stage_desc="startup"
  fi
  printf '\n\n  %sstop%s  Interrupted in %s.\n' "$CE_STOP" "$CE_RST" "$stage_desc" >&2
  if ((CHECK)); then
    printf '        Check stopped; nothing was modified.\n' >&2
  elif ((INSTALL_DONE)); then
    printf '        Everything is installed, only the questions at the end were cut short.\n' >&2
    printf '        Run %s again to get them back.\n' "$RERUN" >&2
  elif [[ -n $KEEP_DIR ]]; then
    restore_previous
    if ((RESTORED)); then
      printf '        %s is back in place.\n' "${INSTALLED_VERSION:-The earlier version}" >&2
    fi
    printf '        Run %s again to finish.\n' "$RERUN" >&2
  elif ((STAGE_INDEX < 5 && ! SWITCHED_ANY)); then
    if [[ -n $INSTALLED_VERSION ]]; then
      printf '        Nothing was switched over: installed %s is unchanged.\n' "$INSTALLED_VERSION" >&2
    else
      printf '        Nothing was switched over.\n' >&2
    fi
    printf '        Run %s again to finish.\n' "$RERUN" >&2
  else
    printf '        Partly updated, run %s again to finish.\n' "$RERUN" >&2
  fi
  # Re-raising SIGINT bypasses bash's EXIT trap, so run cleanup before terminating by signal.
  cleanup_tmp
  unlock
  trap - EXIT INT
  kill -INT $$
}
trap on_int INT

init_build_log() {
  ((BUILD_LOG_INIT)) && return 0
  mkdir -p -- "$ENGINE_ROOT"
  if [[ -L $BUILD_LOG ]]; then
    fail "$(disp "$BUILD_LOG") is a symlink; refusing to write to it. Remove the link, then run $RERUN again"
  elif [[ -e $BUILD_LOG && ! -f $BUILD_LOG ]]; then
    fail "$(disp "$BUILD_LOG") is not a regular file; refusing to write to it. Remove or rename it, then run $RERUN again"
  fi
  : > "$BUILD_LOG"
  chmod 600 -- "$BUILD_LOG"
  BUILD_LOG_INIT=1
}

STEP_LOG_OFFSET=0
STEP_START_SEC=0
STEP_LABEL=

progress_printer() {
  [[ -z ${LOCK_FD:-} ]] || exec {LOCK_FD}<&-  # drop lock fd so a SIGKILLed run's spinner cannot block reruns
  local label=$1 mode=$2 watch_file=$3 expected_bytes=$4 read_pos=$5 start_sec=$6
  local idx=0 nframes=${#SPINNER_FRAMES[@]} max_pct=-1 hide_pct=0 pct_str=""
  local spid="" elapsed cur_size line cur_pct n m frame left pad
  trap '[[ -n $spid ]] && kill "$spid" 2>/dev/null || true; exit 0' TERM
  trap '' INT
  while :; do
    if [[ $mode == log && -f $BUILD_LOG ]]; then
      cur_size=$(stat -c %s -- "$BUILD_LOG" 2>/dev/null || echo "$read_pos")
      if ((cur_size > read_pos)); then
        while IFS= read -r line || [[ -n $line ]]; do
          cur_pct=-1
          if [[ $line =~ \[[[:space:]]*([0-9]{1,3})%\] ]]; then
            cur_pct=$((10#${BASH_REMATCH[1]}))
          elif [[ $line =~ \[[[:space:]]*([0-9]+)/([0-9]+)\] ]]; then
            n=$((10#${BASH_REMATCH[1]}))
            m=$((10#${BASH_REMATCH[2]}))
            if ((m > 0 && n <= m)); then
              cur_pct=$((n * 100 / m))
            fi
          fi
          if ((cur_pct >= 0 && cur_pct <= 100)); then
            if ((cur_pct > max_pct)); then
              max_pct=$cur_pct
              hide_pct=0
            elif ((cur_pct < max_pct && max_pct == 100)); then
              hide_pct=1
            fi
          fi
        done < <(tail -c +$((read_pos + 1)) -- "$BUILD_LOG" 2>/dev/null)
        read_pos=$cur_size
      fi
      if ((max_pct >= 0 && ! hide_pct)); then
        pct_str="${max_pct}%"
      else
        pct_str=""
      fi
    elif [[ $mode == file && -n $watch_file && $expected_bytes -gt 0 ]]; then
      cur_size=$(stat -c %s -- "$watch_file" 2>/dev/null || echo 0)
      if ((cur_size > 0)); then
        cur_pct=$((cur_size * 100 / expected_bytes))
        ((cur_pct > 100)) && cur_pct=100
        if ((expected_bytes >= 1000000)); then
          pct_str="${cur_pct}% ($((cur_size / 1000000))/$(((expected_bytes + 500000) / 1000000)) MB)"
        else
          pct_str="${cur_pct}%"
        fi
      fi
    fi
    elapsed=$((SECONDS - start_sec))
    frame=${SPINNER_FRAMES[idx % nframes]}
    idx=$((idx + 1))
    if [[ -n $pct_str ]]; then
      left="  ${frame}     ${label}   ${pct_str}"
      pad=$((58 - ${#left}))
      ((pad < 2)) && pad=2
      printf '\r\033[K  %s%s%s     %s   %s%s%s%*s%s%d:%02d%s' \
        "$C_SPIN" "$frame" "$C_RST" "$label" "$C_H" "$pct_str" "$C_RST" \
        "$pad" "" "$C_DIM" $((elapsed / 60)) $((elapsed % 60)) "$C_RST"
    else
      left="  ${frame}     ${label}"
      pad=$((58 - ${#left}))
      ((pad < 2)) && pad=2
      printf '\r\033[K  %s%s%s     %s%*s%s%d:%02d%s' \
        "$C_SPIN" "$frame" "$C_RST" "$label" \
        "$pad" "" "$C_DIM" $((elapsed / 60)) $((elapsed % 60)) "$C_RST"
    fi
    sleep 0.2 &
    spid=$!
    wait "$spid" 2>/dev/null || true
    spid=""
  done
}

long_step_begin() {
  local label=$1 mode=$2 watch_file=${3:-} expected_bytes=${4:-0} plain_msg=${5:-}
  init_build_log
  STEP_LABEL=$label
  CURRENT_SUBSTEP=$label
  printf '\n=== %s ===\n' "$label" >> "$BUILD_LOG"
  STEP_LOG_OFFSET=$(stat -c %s -- "$BUILD_LOG" 2>/dev/null || echo 0)
  STEP_START_SEC=$SECONDS
  if ((LIVE_PROGRESS)); then
    progress_printer "$label" "$mode" "$watch_file" "$expected_bytes" "$STEP_LOG_OFFSET" "$STEP_START_SEC" &
    PROGRESS_PID=$!
  elif [[ -n $plain_msg ]]; then
    printf '  ...   %s\n' "$(disp "$plain_msg")"
  fi
}

show_build_log_tail() {
  local offset=${1:-0} tail_out=""
  if [[ -f $BUILD_LOG ]]; then
    tail_out=$(tail -c +$((offset + 1)) -- "$BUILD_LOG" 2>/dev/null | tail -n 20 || true)
    if [[ -z $tail_out ]]; then
      tail_out=$(tail -n 20 -- "$BUILD_LOG" 2>/dev/null || true)
    fi
    if [[ -n $tail_out ]]; then
      printf '%s\n' "$tail_out" | sed 's/^/        /' >&2
    fi
    printf '        %slog: %s%s\n' "$CE_DIM" "$(disp "$BUILD_LOG")" "$CE_RST" >&2
  fi
}

run_logged() {
  local rc=0
  "$@" >> "$BUILD_LOG" 2>&1 || rc=$?
  if ((rc != 0)); then
    ((INTERRUPTED)) && return "$rc"
    stop_progress_printer
    ((LIVE_PROGRESS)) && printf '\r\033[K'
    CURRENT_SUBSTEP=
    show_build_log_tail "$STEP_LOG_OFFSET"
    return "$rc"
  fi
  return 0
}

long_step_done() {
  local msg
  msg=$(disp "$1")
  local show_time=${2:-1}
  stop_progress_printer
  local elapsed=$((SECONDS - STEP_START_SEC))
  CURRENT_SUBSTEP=
  if ((LIVE_PROGRESS)); then
    if ((show_time)); then
      local left="  ok    ${msg}" pad
      pad=$((58 - ${#left}))
      ((pad < 2)) && pad=2
      printf '\r\033[K  %sok%s    %s%*s%s%d:%02d%s\n' \
        "$C_OK" "$C_RST" "$msg" "$pad" "" "$C_DIM" $((elapsed / 60)) $((elapsed % 60)) "$C_RST"
    else
      printf '\r\033[K  %sok%s    %s\n' "$C_OK" "$C_RST" "$msg"
    fi
  else
    if ((show_time)); then
      printf '  ok    %s (%d:%02d)\n' "$msg" $((elapsed / 60)) $((elapsed % 60))
    else
      printf '  ok    %s\n' "$msg"
    fi
  fi
}

# put() grouping state: 0 = standalone (default, backwards-compatible), 1 = collect per stage, 2 = silent state only.
PUT_GROUP_ACTIVE=0
PUT_GROUP_BASE=
PUT_GROUP_SAME=()
PUT_GROUP_CHANGED=()
PUT_LAST_STATE=

put_group_begin() {
  PUT_GROUP_ACTIVE=1
  PUT_GROUP_BASE=${1%/}
  PUT_GROUP_SAME=()
  PUT_GROUP_CHANGED=()
}

put_group_end() {
  PUT_GROUP_ACTIVE=0
  PUT_GROUP_BASE=
}

TODOS=0
CHANGED_TODOS=0  # those of TODOS that a repair by the installed copy cannot close
CONFLICTS=0
FAILURES=0

# Installed up to 1.17.0; removed only when the manifest proves them ours.
OLD_TEST_FILES=(
  test_voice.py test_install.py tests/fixtures/herdr-voice-v1.6.2.tar.gz
  tests/fixtures/v1.4.0/whisptastic-pill-symbolic.svg tests/fixtures/v1.4.0/whisptastic-studio-symbolic.svg
  tests/fixtures/v1.13.2/claude-editor
)
ENGINE_CPU_FILES=(
  build/bin/parakeet-cli build/bin/whisper-cli
  build/bin/libparakeet.so.1 build/bin/libwhisper.so.1
  build/bin/libggml.so.0 build/bin/libggml-cpu.so.0 build/bin/libggml-base.so.0
)
ENGINE_VULKAN_FILES=(
  build-vulkan/bin/libggml-vulkan.so.0
  build-vulkan/bin/parakeet-cli build-vulkan/bin/whisper-cli
)

# Hash of stdin in REPLY, without the two more processes that $(...) with cut would cost for each file.
# Files come through stdin because sha256sum puts a backslash before the hash of a name that holds one.
read_sha256() {
  REPLY=$(sha256sum) || return 1
  REPLY=${REPLY%% *}
}
file_sha256() {
  local REPLY
  [[ -r $1 ]] && read_sha256 < "$1" && printf '%s\n' "$REPLY"
}

# One sha256sum for many files: hash_files <path>... fills FILE_SHA, for files that nothing changes until they are used.
# A file that is missing here is hashed on its own later.
declare -A FILE_SHA=()
hash_files() {
  local path i
  local -a files=() lines=()
  for path in "$@"; do
    if [[ -f $path && -r $path ]]; then files+=("$path"); fi
  done
  ((${#files[@]})) || return 0
  mapfile -t lines < <(sha256sum -- "${files[@]}")
  ((${#lines[@]} == ${#files[@]})) || return 0  # one could not be read: the lines no longer match the files
  for i in "${!files[@]}"; do
    lines[i]=${lines[i]#\\}  # sha256sum marks a name with a backslash or line break this way
    FILE_SHA[${files[i]}]=${lines[i]%% *}
  done
}

existing_dir() {  # the folder itself or the nearest one above it that exists
  REPLY=$1
  while [[ ! -d $REPLY ]]; do REPLY=${REPLY%/*}; REPLY=${REPLY:-/}; done
}

# A writer keeps its descriptor through chmod and rename. A probe suffices for estimates, but each mutation
# must acquire its own Linux read lease and keep it until the name changes. Never copy across filesystems.
download_file() {
  /usr/bin/python3 -I -B -c '
import fcntl, os, signal, stat, subprocess, sys

action, src, *args = sys.argv[1:]
# A waiting writer may already have passed the permission check before chmod. Even a parent
# ignoring SIGIO must not let us publish after the kernel asks us to release the lease.
signal.signal(signal.SIGIO, lambda *_: os._exit(3))

def lease(path, optional=False):
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            sys.exit(3)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if optional:
            return None
        sys.exit(3)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        sys.exit(3)
    try:
        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_RDLCK)
    except OSError:
        sys.exit(3)
    return fd

def require_same(fd, path):
    if fcntl.fcntl(fd, fcntl.F_GETLEASE) != fcntl.F_RDLCK:
        sys.exit(3)
    if not os.path.samestat(os.fstat(fd), os.lstat(path)):
        sys.exit(4 if action == "publish" else 3)

def rename_new(fd, src, dest):
    # No lease on a missing name: even a last-moment symlink must win over the installer.
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    at_fdcwd, rename_noreplace = -100, 1
    require_same(fd, src)
    if libc.renameat2(at_fdcwd, os.fsencode(src), at_fdcwd, os.fsencode(dest), rename_noreplace):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))

try:
    fd = lease(src, action in ("check", "remove"))
    if fd is None or action == "check":
        sys.exit(0)
    if src.endswith(".bin"):
        lease(src + ".http", optional=True)
    elif src.endswith(".bin.http"):
        lease(src[:-5], optional=True)
    if action == "remove":
        require_same(fd, src)
        os.unlink(src)
        sys.exit(0)
    dest = args[0]
    links = os.fstat(fd).st_nlink
    if not links:
        sys.exit(3)
    if links != 1:
        sys.exit(1)
    if action == "publish":
        os.fchmod(fd, 0o444)
        require_same(fd, src)
        # A lease prevents writes, not unlink. Check and flush the original inode, never a replacement.
        pinned = f"/proc/self/fd/{fd}"
        if (os.fstat(fd).st_size != int(args[1]) or
                subprocess.check_output(["sha256sum", "--", pinned], pass_fds=(fd,)).split()[0].decode() != args[2]):
            require_same(fd, src)
            os.unlink(src)
            sys.exit(2)
        subprocess.run(["sync", "--", pinned], pass_fds=(fd,), check=True)
    # Only an existing saved partial may be replaced, and only while it is still the file we leased.
    previous = lease(dest, optional=True) if action == "move" and dest.endswith(".part") else None
    if previous is None:
        rename_new(fd, src, dest)
    else:
        require_same(fd, src)
        require_same(previous, dest)
        os.replace(src, dest)
except FileExistsError:
    sys.exit(4)
except FileNotFoundError:
    sys.exit(0 if action == "remove" else 3)
except (OSError, subprocess.CalledProcessError):
    sys.exit(1)
' "$@"
}

download_idle() { [[ ! -e $1 ]] || download_file check "$1"; }
remove_download() { [[ ! -e $1 ]] || download_file remove "$1"; }

find_partial() {  # find_partial ID: the largest saved file on the disk of the models, in REPLY
  local dir file disk size best=0 found=
  existing_dir "$MODELS_DIR"
  disk=$(stat -Lc %d -- "$REPLY") || return 1
  for dir in "${PARTIAL_DIRS[@]}"; do
    file=$dir/$1.part
    [[ -d $dir && ! -L $dir && -f $file && ! -L $file && $(stat -c %d -- "$file" 2>/dev/null) == "$disk" ]] || continue
    size=$(stat -c %s -- "$file" 2>/dev/null) || continue
    if ((size > best && size <= MODEL_BYTES[$1])) && download_idle "$file"; then best=$size found=$file; fi
  done
  REPLY=$found
  [[ -n $found ]]
}

declare -A MANIFEST_MAP=()
MANIFEST_DIRTY=0
# One installer at a time, or two interleave their files. The lock is on the home folder itself, so taking it creates
# nothing. unlock releases it for children that inherited the descriptor and may outlive this run.
if ((! CHECK)) && command -v flock >/dev/null 2>&1; then
  exec {LOCK_FD}< "$HOME"
  locked=0
  flock -n -E 75 "$LOCK_FD" || locked=$?
  if ((locked == 75)); then
    printf 'Another Whisptastic install is running. Wait for it to finish, then run %s again.\n' "$RERUN" >&2
    exit 1
  fi
fi

MANIFEST_UNREADABLE=0
if [[ -f $MANIFEST && ! -L $MANIFEST && ! -r $MANIFEST ]]; then
  if ((CHECK)) && [[ $SHELL_INT != off ]]; then
    MANIFEST_UNREADABLE=1
  else
    again=$RERUN
    if [[ $SHELL_INT == off ]]; then
      repair="Move $(disp "$MANIFEST") out of the way, then run $again again"
    elif ((IN_TARGET)); then
      repair=$(fresh_copy "$MANIFEST")
    else
      repair="Move $(disp "$MANIFEST") out of the way, then run $again again"
    fi
    if [[ $SHELL_INT == off ]]; then
      printf '%s cannot be read. Restore permissions on it, then run %s again. Or %s. Afterward, put the manifest back and restore its permissions before updating.\n' "$(disp "$MANIFEST")" "$again" "${repair,}" >&2
    else
      printf '%s cannot be read. Restore permissions on it, then run %s again. To replace it, %s.\n' "$(disp "$MANIFEST")" "$again" "${repair,}" >&2
    fi
    exit 1
  fi
fi
if ((!MANIFEST_UNREADABLE)) && [[ -L $MANIFEST || ( -e $MANIFEST && ( ! -f $MANIFEST || ! -r $MANIFEST || ! -w $MANIFEST ) ) ]]; then
  problem='is not a readable, writable regular file'
  [[ ! -L $MANIFEST ]] || problem='is a symlink and was left untouched'
  if ((IN_TARGET && !IS_CHECKOUT)); then
    printf '%s %s. %s.\n' "$(disp "$MANIFEST")" "$problem" "$(fresh_copy "$MANIFEST")" >&2
  else
    printf '%s %s. Move it out of the way, then run %s again.\n' "$(disp "$MANIFEST")" "$problem" "$RERUN" >&2
  fi
  exit 1
fi
if [[ -f $MANIFEST && -r $MANIFEST && ! -L $MANIFEST ]]; then
  while IFS= read -r line || [[ -n $line ]]; do
    [[ $line =~ ^([0-9a-f]{64})[[:space:]][[:space:]](.+)$ ]] || continue
    # An interrupted update leaves a path listed with its old and its new hash; either one is ours.
    MANIFEST_MAP[${BASH_REMATCH[2]}]+="${MANIFEST_MAP[${BASH_REMATCH[2]}]:+ }${BASH_REMATCH[1]}"
  done < "$MANIFEST"
fi

# The manifest lists whole paths. After the home folder was renamed (or HOME got a trailing slash) they name the old
# one, and every file would look foreign. The content hash still has to match, so only the names are moved.
suffix=/.local/share/whisptastic/VERSION
for listed in "${!MANIFEST_MAP[@]}"; do
  [[ $listed == /*"$suffix" && $listed != "$HOME$suffix" ]] || continue
  old_home=${listed%"$suffix"}
  for path in "${!MANIFEST_MAP[@]}"; do
    [[ $path == "$old_home"/.* ]] || continue
    moved=$HOME${path#"$old_home"}
    [[ $moved != "$path" ]] || continue
    hashes=${MANIFEST_MAP[$path]}
    unset "MANIFEST_MAP[$path]"
    MANIFEST_MAP[$moved]+="${MANIFEST_MAP[$moved]:+ }$hashes"
    MANIFEST_DIRTY=1
  done
done

manifest_matches() {  # manifest_matches <path> [its hash, if already known]
  local path=$1 sha=${2:-} REPLY
  [[ -f $path && ! -L $path && -r $path ]] || return 1
  [[ -n ${MANIFEST_MAP[$path]:-} ]] || return 1
  if [[ -z $sha ]]; then
    read_sha256 < "$path" || return 1
    sha=$REPLY
  fi
  [[ " ${MANIFEST_MAP[$path]} " == *" $sha "* ]]
}

record_manifest() {
  local path=$1 sha=$2
  if [[ ${MANIFEST_MAP[$path]:-} != "$sha" ]]; then
    MANIFEST_MAP[$path]=$sha
    MANIFEST_DIRTY=1
  fi
}

# Lists a file on disk before it is put in place: save_manifest runs only at the end, and a power cut
# must not leave new files that no later run can tell from someone else's.
note_manifest() {
  local path=$1 sha=$2
  # A manifest would end the pre-manifest upgrade's claim on the files it has not replaced yet.
  ((PRE_MANIFEST_TARGET)) && return 0
  [[ -d $TARGET && ! -L $TARGET && ! -L $MANIFEST ]] || return 0
  keep "$MANIFEST"
  (umask 077; printf '%s  %s\n' "$sha" "$path" >> "$MANIFEST")
  sync -- "$MANIFEST" "$TARGET"
}

save_manifest() {
  ((CHECK)) && return 0
  ((MANIFEST_DIRTY)) || [[ ! -f $MANIFEST ]] || return 0
  [[ -d $TARGET && ! -L $TARGET && ! -L $MANIFEST && ( ! -e $MANIFEST || -f $MANIFEST ) ]] || return 0
  local tmp k sha
  keep "$MANIFEST"
  tmp=$(mktemp "$TARGET/.install-manifest.tmp.XXXXXX")
  TMP_PATHS+=("$tmp")
  {
    for k in "${!MANIFEST_MAP[@]}"; do
      for sha in ${MANIFEST_MAP[$k]}; do printf '%s  %s\n' "$sha" "$k"; done
    done | LC_ALL=C sort -k2
  } > "$tmp"
  chmod 600 -- "$tmp"
  sync -- "$tmp"
  mv -f -- "$tmp" "$MANIFEST"
  MANIFEST_DIRTY=0
}

# Exact historical SHA256 hashes of files shipped by Whisptastic 1.0.0..1.14.2 (for safe pre-manifest upgrades).
is_known_svg_hash() {
  case $1 in
    e947f8676418e9c5a08bc3ef1657d75ae6063530eebf2516fc0c4948400aa2d4) return 0 ;;
    2cf3637e345d96d2811095ce45878d8d6b2c73a8ca00b4fed521d5f8056fd9a3) return 0 ;;
  esac
  return 1
}

is_known_launcher_hash() {
  local name=$1 sha=$2
  case $name:$sha in
    whisptastic:7de07526b31749d8ff9212651c73bafa3aa7942567e217dd0fcb0abb91561ea5) return 0 ;;
    whisptastic:7f2b4b635426e0d9164d7d0f3b033679dbcc16e19328a265f6ab9253d8689275) return 0 ;;
    whisptastic:c62f66a32f53e6b7fd5949e049fefbb0aa4870bab0ec81048a90d1b937e2e1ef) return 0 ;;
    whisptastic:2a270a77bf15ebdaeddb5ea85dd1872e7d7fc638cce5376b4756bd8979aee06a) return 0 ;;
    whisptastic:3b26d776b6d4dfb6983eb801ce81c0f830fe242c119827fa51cda14baa09d44c) return 0 ;;
    herdr-voice:0fa68eaf10418a10308a193d343bacb1aed0ef85e459a855fcf46955d2db4860) return 0 ;;
    claude-voice:3486bae953662933087c9f1bc33fea069dfdf26fe95ada4c0cd2da1ffbca7e05) return 0 ;;
    claude-voice:f5c88e463dc01ca680d4d27d3e79fdc1e79cbd6269bc00e7479ce19d760b42ad) return 0 ;;
    claude-voice:b4cf07c58cdde1d0f6554e40c842135ffa4ef01c4378f2fe4f6c8ece409c65c0) return 0 ;;
    claude-voice:8a1c13d799ee4865974f7a544f829411e9e7378f1e568cf80cbba2ce398f2c60) return 0 ;;
    claude-voice:122a9b3d140e830def3acfb19b344d9838f395088be200eb1fb70d22dbcf381e) return 0 ;;
    claude-voice:e6e75c466a1a4f4d9c805d8c48ab8e751880361dca67794c3ccc271b95fa7da5) return 0 ;;
    claude-voice:5ddc38311068a0b7611c2632ed24ddd1c6c9e5e84612de3adf039844cbe702b9) return 0 ;;
    claude-voice:1b1618db0d7866f5b64d7e4ecef03888d9975aaf1e0290bd8c406fa967dd4e18) return 0 ;;
    codex-voice:5932f927679644b31eb6e49c674df0c39bbbad4ad69efa6a2dcdb3407dfa349b) return 0 ;;
    codex-voice:8b1e75a09cde3eebc24cd540cbd69af05c7ffd98c2100b80a949c607020d5948) return 0 ;;
    codex-voice:506ca5f40c580471eb336874a33af05a4c2228e8ef1d4499b483db1f4314275b) return 0 ;;
    codex-voice:d3c601d18f97008dadd3c1b80f89c4d8dc828ea771ec1ab35eb734175e4b6aba) return 0 ;;
    codex-voice:dfa347fd2331780a92ea4a0a3ee1e9a490fcb496a07cd6992388e824d360c100) return 0 ;;
    agent-voice:8897d55df6819370e7f7cec6591b0d4174e8a3a1a1bfa423b9dad2e241877c75) return 0 ;;
    agent-voice:a34285d4406a17feabc62abd6f901b6ea0bd2343f50b8ad7d5596290c17efab0) return 0 ;;
    opencode-voice:ecb0cca18360f00e2d22ef2c4241856bc1bf9c7590c0ebd0458aa81493a4994d) return 0 ;;
    opencode-voice:d8816fee760a33855102f0398adb9d41660f2363e0911f66e7bc5aa71ee6ca95) return 0 ;;
    aider-voice:a3cf837a9705fb10b00b226b2b6879c5770b61e78513c7dd7320499528180256) return 0 ;;
    aider-voice:7670c407ac6ad5895a05437de845a6549d97eed6f80d1468aad87f4b44f8082f) return 0 ;;
  esac
  return 1
}

is_known_old_symbolic_icon() {
  local path=$1 sha
  [[ -f $path && ! -L $path ]] || return 1
  manifest_matches "$path" && return 0
  sha=$(file_sha256 "$path")
  case ${path##*/}:$sha in
    whisptastic-pill-symbolic.svg:f2f600597914abb4d5eef9c6124f33fac226bcddc3aa1e900b7945e50f086480) return 0 ;;
    whisptastic-studio-symbolic.svg:73682b17885f4c243e0f8417ff4bbd8c2c704393a1b3ba066d813a817eeb87f4) return 0 ;;
  esac
  return 1
}

DESKTOP_EXEC="$HOME/.local/bin/whisptastic"
DESKTOP_EXEC=${DESKTOP_EXEC//%/%%}  # % starts a field code in Exec
[[ $DESKTOP_EXEC == *[[:space:]]* ]] && DESKTOP_EXEC="\"$DESKTOP_EXEC\""

emit_desktop_entry() {
  cat <<EOF
[Desktop Entry]
Type=Application
Name=Whisptastic
GenericName=Local dictation
GenericName[de]=Lokales Diktat
Comment=Local voice dictation, audio stays on this computer
Comment[de]=Lokales Diktat, Audio bleibt auf dem Rechner
Exec=$DESKTOP_EXEC
Icon=whisptastic
Terminal=false
Categories=Utility;
StartupWMClass=whisptastic
EOF
}

emit_pre17_desktop_entry() {
  cat <<EOF
[Desktop Entry]
Type=Application
Name=Whisptastic
GenericName=Lokales Diktat
Comment=Lokales Diktat mit Parakeet, Audio bleibt auf dem Rechner
Exec=$HOME/.local/bin/herdr-voice
Icon=whisptastic
Terminal=false
Categories=Utility;
StartupWMClass=whisptastic
EOF
}

emit_pi_extension() {
  cat <<EOF
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { matchesKey, truncateToWidth } from "@earendil-works/pi-tui";
import { registerVoice } from "$TARGET/harness.mjs";

export default function (pi: ExtensionAPI) {
  registerVoice(pi, "Pi", matchesKey, truncateToWidth);
}
EOF
}

emit_omp_extension() {
  cat <<EOF
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { matchesKey, truncateToWidth } from "@oh-my-pi/pi-tui";
import { registerVoice } from "$TARGET/harness.mjs";

export default function (omp: ExtensionAPI) {
  registerVoice(omp, "OMP", matchesKey, truncateToWidth, "voice-local");
}
EOF
}

# Shell integration (--shell-integration): bash and zsh source shell-init.sh through a marked block at the end of
# their startup file, fish reads its own conf.d file, which sources shell-init.fish. Both name the file through
# $HOME, so the block holds no path that would need quoting and does nothing once Whisptastic is gone.
BASH_RC="$HOME/.bashrc"
ZSH_RC="${ZDOTDIR:-$HOME}/.zshrc"
[[ $ZSH_RC == /* ]] || ZSH_RC="$HOME/.zshrc"
FISH_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/fish"
[[ $FISH_DIR == /* ]] || FISH_DIR="$HOME/.config/fish"
FISH_CONF="$FISH_DIR/conf.d/whisptastic.fish"
# Every startup file that got the integration, one per line: a later shell may lack the ZDOTDIR or XDG_CONFIG_HOME it
# was installed with, and --no-shell-integration still has to reach it.
SHELL_FILES="$HOME/.local/state/whisptastic/shell-files"
RC_FILES=("$BASH_RC" "$ZSH_RC")
FISH_ELSEWHERE=()
SHELL_FILES_UNREADABLE=0
if [[ $SHELL_INT == off ]]; then
  if [[ -d $STATE_DIR && ! -L $STATE_DIR && ( ! -r $STATE_DIR || ! -x $STATE_DIR ) ]]; then
    printf '%s is not readable and writable. Restore permissions on it, then run %s again.\n' "$(disp "$STATE_DIR")" "$RERUN" >&2
    exit 1
  elif [[ -L $SHELL_FILES ]]; then
    printf '%s is a symlink; refusing to read or overwrite it. Remove the link, then run %s again.\n' "$(disp "$SHELL_FILES")" "$RERUN" >&2
    exit 1
  elif [[ -e $SHELL_FILES && ! -f $SHELL_FILES ]]; then
    printf '%s exists and is not a regular file. Move or remove it yourself, then run %s again.\n' "$(disp "$SHELL_FILES")" "$RERUN" >&2
    exit 1
  elif [[ -f $SHELL_FILES && ! -r $SHELL_FILES ]]; then
    printf '%s cannot be read. Restore permissions on it, then run %s again.\n' "$(disp "$SHELL_FILES")" "$RERUN" >&2
    exit 1
  fi
fi
if [[ -f $SHELL_FILES && ! -L $SHELL_FILES && ! -r $SHELL_FILES ]]; then SHELL_FILES_UNREADABLE=1; fi
if [[ -f $SHELL_FILES && -r $SHELL_FILES && ! -L $SHELL_FILES ]]; then
  while IFS= read -r line || [[ -n $line ]]; do
    [[ $line != '~/'* ]] || line=$HOME/${line#'~/'}
    case $line in
      /*/.zshrc | /*/.bashrc) [[ $line == "$BASH_RC" || $line == "$ZSH_RC" ]] || RC_FILES+=("$line") ;;
      /*/fish/conf.d/whisptastic.fish) [[ $line == "$FISH_CONF" ]] || FISH_ELSEWHERE+=("$line") ;;
    esac
  done < "$SHELL_FILES"
fi
note_shell_file() {
  ((!CHECK && !SHELL_FILES_UNREADABLE)) || return 0
  local entry=$1  # below the home folder as ~/, so a renamed or copied home never points back at the old one
  [[ $entry != "$HOME"/* ]] || entry="~/${entry#"$HOME"/}"
  [[ -f $SHELL_FILES ]] && grep -qxF -- "$entry" "$SHELL_FILES" && return 0
  mkdir -p -- "$STATE_DIR"
  keep "$SHELL_FILES"
  printf '%s\n' "$entry" >> "$SHELL_FILES"
}

emit_rc_block() {
  cat <<'EOF'
# >>> whisptastic >>>
# Whisptastic shell integration: plain claude, codex, agy, opencode and aider start with dictation.
# ~/.local/share/whisptastic/install.sh --no-shell-integration removes this block.
if [ -r "$HOME/.local/share/whisptastic/shell-init.sh" ]; then . "$HOME/.local/share/whisptastic/shell-init.sh"; fi
# <<< whisptastic <<<
EOF
}

emit_fish_conf() {
  cat <<'EOF'
# >>> whisptastic >>>
# Whisptastic shell integration: plain claude, codex, agy, opencode and aider start with dictation.
# ~/.local/share/whisptastic/install.sh --no-shell-integration removes this file.
if test -r ~/.local/share/whisptastic/shell-init.fish
    source ~/.local/share/whisptastic/shell-init.fish
end
# <<< whisptastic <<<
EOF
}

# rc_block state|add|remove FILE: the marked block in a bash or zsh startup file. state prints absent (no file), off
# (no block), current, outdated (another version's block), broken (markers unpaired or repeated) or unreadable (a
# dangling link or something other than a file); add and remove exit 3 on the last two and change nothing. add and
# remove print the backup they made before changing the file, or nothing when there was nothing to change. A new file
# gets its folder ($ZDOTDIR may not exist yet). Everything outside the block stays byte for byte, so remove after add
# restores the file (except a final newline add had to supply). A startup file kept as a symlink (dotfile manager)
# stays one: its target is edited.
rc_block() {
  /usr/bin/python3 -I -B -c '
import os, sys, time
mode, path, block = sys.argv[1], sys.argv[2], sys.argv[3].encode() + b"\n"
START, END = b"# >>> whisptastic >>>", b"# <<< whisptastic <<<"
real = os.path.realpath(path)
if os.path.lexists(path) and not os.path.isfile(real):
    if mode == "state":
        print("unreadable")
        sys.exit(0)
    sys.exit(3)  # never written through a dangling link or into something else
try:
    with open(real, "rb") as f:
        data = f.read()
except FileNotFoundError:
    data = None
except PermissionError:
    if mode == "state":
        print("unreadable")
        sys.exit(0)
    sys.exit(3)
lines = data.splitlines(keepends=True) if data is not None else []
starts = [i for i, line in enumerate(lines) if line.rstrip(b"\r\n") == START]
ends = [i for i, line in enumerate(lines) if line.rstrip(b"\r\n") == END]
if data is None:
    state = "absent"
elif not starts and not ends:
    state = "off"
elif len(starts) != 1 or len(ends) != 1 or ends[0] < starts[0]:
    state = "broken"
else:
    old = b"".join(lines[starts[0]:ends[0] + 1])
    state = "current" if old.rstrip(b"\r\n") == block.rstrip(b"\n") else "outdated"
if mode == "state":
    print(state)
    sys.exit(0)
if state == "broken":
    sys.exit(3)
if mode == "add" and state != "current":
    if state == "outdated":
        new = b"".join(lines[:starts[0]]) + block + b"".join(lines[ends[0] + 1:])
    else:
        new = (data or b"") + (b"\n" if data and not data.endswith(b"\n") else b"") + block
elif mode == "remove" and state in ("current", "outdated"):
    new = b"".join(lines[:starts[0]] + lines[ends[0] + 1:])
else:
    sys.exit(0)
try:
    file_mode = 0o600
    if data is None:
        os.makedirs(os.path.dirname(real), exist_ok=True)
    else:
        file_mode = os.stat(real).st_mode & 0o7777
        stamp, n = time.strftime("%Y%m%d%H%M%S"), 0
        while True:
            backup = f"{real}.before-whisptastic.{stamp}" + (f".{n}" if n else "")
            try:
                fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, file_mode)
                break
            except FileExistsError:
                n += 1
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        print(backup)
    tmp = f"{real}.whisptastic-tmp"
    try:
        os.unlink(tmp)  # a leftover of a crashed run, or something planted: never written through
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(new)
    os.chmod(tmp, file_mode)
    os.replace(tmp, real)  # atomic: a shell starting now reads the old or the new file, never half of one
except OSError as e:
    sys.exit(f"{path}: {e.strerror}")
' "$1" "$2" "$(emit_rc_block)"
}

is_known_whisptastic_desktop() {
  local path=$1 line
  [[ -f $path && ! -L $path && -r $path ]] || return 1
  manifest_matches "$path" && return 0
  grep -qxF '[Desktop Entry]' "$path" || return 1
  grep -qxF 'Name=Whisptastic' "$path" || return 1
  grep -qxF 'Icon=whisptastic' "$path" || return 1
  grep -qxF 'StartupWMClass=whisptastic' "$path" || return 1
  { grep -qxF "Exec=$DESKTOP_EXEC" "$path" || grep -qxF "Exec=$HOME/.local/bin/whisptastic" "$path"; } || return 1
  while IFS= read -r line; do
    [[ -z $line ]] && continue
    [[ $line =~ ^(\[Desktop\ Entry\]|(Type|Name|GenericName(\[de\])?|Comment(\[de\])?|Exec|Icon|Terminal|Categories|StartupWMClass)=) ]] || return 1
  done < "$path"
  return 0
}

# Exact desktop entry written by v1.0.0..v1.6.2 (before the herdr-voice -> whisptastic rename);
# byte-exact matching keeps any user-edited copy a conflict.
is_known_pre17_whisptastic_desktop() {
  local path=$1
  [[ -f $path && ! -L $path ]] || return 1
  [[ $(file_sha256 "$path") == "$(emit_pre17_desktop_entry | sha256sum | cut -d' ' -f1)" ]]
}

is_known_herdr_desktop() {
  local path=$1 line
  [[ -f $path && ! -L $path && -r $path ]] || return 1
  manifest_matches "$path" && return 0
  grep -qxF '[Desktop Entry]' "$path" || return 1
  grep -qxF "Exec=$HOME/.local/bin/herdr-voice" "$path" || return 1
  grep -qxE '(Icon=(vox|whisptastic)|StartupWMClass=(herdr-voice|whisptastic))' "$path" || return 1
  grep -qxE '(Name=(VOX|Whisptastic|herdr-voice)|StartupWMClass=(herdr-voice|whisptastic))' "$path" || return 1
  while IFS= read -r line; do
    [[ -z $line ]] && continue
    [[ $line =~ ^(\[Desktop\ Entry\]|(Type|Name|GenericName(\[de\])?|Comment(\[de\])?|Exec|Icon|Terminal|Categories|StartupWMClass)=) ]] || return 1
  done < "$path"
  return 0
}

is_known_extension() {
  local kind=$1 path=$2 lines
  [[ -f $path && ! -L $path && -r $path ]] || return 1
  manifest_matches "$path" && return 0
  lines=$(wc -l < "$path")
  ((lines <= 12)) || return 1
  grep -qF 'registerVoice' "$path" || return 1
  { grep -qF "$TARGET/harness.mjs" "$path" || grep -qF "$OLD_TARGET/harness.mjs" "$path"; } || return 1
  case $kind in
    pi)  grep -qF '@earendil-works/pi-coding-agent' "$path" && grep -qF 'registerVoice(pi,' "$path" ;;
    omp) grep -qF '@oh-my-pi/pi-coding-agent' "$path" && grep -qF 'registerVoice(omp,' "$path" ;;
    old) grep -qF "$OLD_TARGET/harness.mjs" "$path" ;;
    *)   return 1 ;;
  esac
}

emit_editor_forwarder() {
  cat <<EOF
#!/bin/sh
exec "$TARGET/agent-editor" "\$@"
EOF
}

# $TARGET/claude-editor is Whisptastic's own only by its manifest entry, by the exact SHA-256 of one of the nine
# versions 1.7.0..1.15.0 installed there byte for byte (git log -- claude-editor), or as the forwarder this
# installer writes. A pattern match on its content would also replace a copy the user changed.
is_known_old_claude_editor() {
  local path=$1 sha
  [[ -f $path && ! -L $path ]] || return 1
  manifest_matches "$path" && return 0
  sha=$(file_sha256 "$path")
  case $sha in
    83291071191c9eb8b9a077673d378d36d60358374554be1636cfe3493a1f6313) return 0 ;;
    3ba939c58bc395f2452ea16c5dfa5d7b599b0a67fd3101bc745732b1aad29dd0) return 0 ;;
    e0da928c52d207a638369656141a3ab97d3b3a5f6a3f26a7e7601871f677d51b) return 0 ;;
    bfb2ea6cb610d342b10bf964a270685e7115e3b97aec57c33b8eb897ac4a29cb) return 0 ;;
    863eb0cd9f3081216285e38fc00e29ce423186e40cf33d516869e406d56f9012) return 0 ;;
    2556b3d3202b1dac01ca723aab74e82ec603c46812a5cdad105b64e110b0b99e) return 0 ;;
    7ce11757f6d383ed0762d96cea40cae800252c784111e4a48e475437673a5967) return 0 ;;
    8c620c60821d50e885f23e32068b53c4bd37b41183a4b5fcc67407e34c49c162) return 0 ;;
    0529113d7da8ef1110c82f071c0d78e046a507b1c4e281f758e19cbe40ba91be) return 0 ;;
  esac
  [[ $sha == "$(emit_editor_forwarder | sha256sum | cut -d' ' -f1)" ]]
}

# Genuine pre-manifest Whisptastic install in $TARGET (1.0.0..1.14.2 before .install-manifest.sha256 existed).
PRE_MANIFEST_TARGET=0
BACKUP_DIR=
if [[ $SHELL_INT != off && ! -e $MANIFEST && -d $TARGET && ! -L $TARGET \
      && -f "$TARGET/install.sh" && -r "$TARGET/install.sh" && ! -L "$TARGET/install.sh" \
      && -f "$TARGET/VERSION" && -r "$TARGET/VERSION" && ! -L "$TARGET/VERSION" ]] \
   && grep -qF '# Whisptastic installer' "$TARGET/install.sh" \
   && grep -qxE '[0-9]+\.[0-9]+\.[0-9]+' "$TARGET/VERSION"; then
  PRE_MANIFEST_TARGET=1
fi

# Earlier installers wrote ./install.sh in the comment. Without a manifest only that text shows the file is ours.
is_known_fish_conf() {
  local sha
  [[ -r $1 ]] || return 1
  manifest_matches "$1" && return 0
  sha=$(file_sha256 "$1")
  [[ $sha == "$(emit_fish_conf | sha256sum | cut -d' ' -f1)" \
     || $sha == "$(emit_fish_conf | sed 's|^# .*/install.sh |# ./install.sh |' | sha256sum | cut -d' ' -f1)" ]]
}

is_owned_put_target() {
  local role=$1 path=$2 sha=$3
  [[ -f $path && ! -L $path ]] || return 1
  manifest_matches "$path" "$sha" && return 0
  case $role in
    target)    ((PRE_MANIFEST_TARGET)) && return 0 ;;
    pyc)       return 0 ;;  # a cache under one of our module names, whoever wrote it
    launcher)  is_known_launcher_hash "${path##*/}" "$(file_sha256 "$path")" && return 0 ;;
    icon)      is_known_svg_hash "$(file_sha256 "$path")" && return 0 ;;
    desktop)   { is_known_whisptastic_desktop "$path" || is_known_pre17_whisptastic_desktop "$path"; } && return 0 ;;
    fish_conf) is_known_fish_conf "$path" && return 0 ;;
    pi_ext)    is_known_extension pi "$path" && return 0 ;;
    omp_ext)   is_known_extension omp "$path" && return 0 ;;
    old_ed)    is_known_old_claude_editor "$path" && return 0 ;;
    legacy_ed) is_known_pre17_file claude-editor "$path" && return 0 ;;
  esac
  return 1
}

# Read-only preflight check for one put target: check_put_target <role> <path> [hash of the content]  (content on stdin)
check_put_target() {
  local role=$1 path=$2 new=${3:-} sha=${FILE_SHA[$2]:-} REPLY
  if [[ -L $path ]]; then
    conflict "$path is a symlink; refusing to overwrite or follow it. Move or remove it yourself, then run $RERUN again"
    return 1
  fi
  if [[ -e $path && ! -f $path ]]; then
    conflict "$path exists and is not a regular file; refusing to overwrite it. Move or remove it yourself, then run $RERUN again"
    return 1
  fi
  [[ -e $path ]] || return 0
  if [[ ! -r $path ]]; then
    conflict "$path cannot be read; left untouched. Give yourself read access to it or move it away, then run $RERUN again"
    return 1
  fi
  if [[ -z $sha ]] && read_sha256 < "$path"; then sha=$REPLY; fi
  if [[ -z $new ]] && read_sha256; then new=$REPLY; fi
  if [[ -n $sha && $new == "$sha" ]]; then return 0; fi
  is_owned_put_target "$role" "$path" "$sha" && return 0
  ((MANIFEST_UNREADABLE)) && return 0
  conflict "$path already exists and does not match any known Whisptastic file or install manifest; left untouched. Move or back it up manually, then run $RERUN again"
  return 1
}

# Write a file only if its content differs AND ownership is proven (defense in depth after preflight).
put() {  # put <role> <mode> <path> [hash of the content]  (content on stdin)
  local role=$1 mode=$2 path=$3 new=${4:-} tmp= dir stage sha= rel backup_dest grp_name REPLY
  PUT_LAST_STATE=
  if [[ -L $path ]]; then
    fail "$path is a symlink; refusing to overwrite it. Move or remove it yourself, then run $RERUN again"
  fi
  if [[ -e $path && ! -f $path ]]; then
    fail "$path exists and is not a regular file; refusing to overwrite it. Move or remove it yourself, then run $RERUN again"
  fi
  if [[ -f $path && ! -r $path ]]; then
    fail "$path cannot be read; left untouched. Give yourself read access to it or move it away, then run $RERUN again"
  fi
  if [[ -f $path ]]; then
    # Hashed now, not taken from FILE_SHA: the file may have changed since the preflight.
    if read_sha256 < "$path"; then sha=$REPLY; fi
    if [[ -z $new ]]; then
      tmp=$(mktemp)
      TMP_PATHS+=("$tmp")
      cat > "$tmp"
      read_sha256 < "$tmp"
      new=$REPLY
    fi
  fi
  if [[ -n $sha && $new == "$sha" ]]; then
    record_manifest "$path" "$sha"
    PUT_LAST_STATE=same
    if ((PUT_GROUP_ACTIVE == 1)); then
      grp_name=${path#"$PUT_GROUP_BASE/"}
      PUT_GROUP_SAME+=("$grp_name")
    elif ((PUT_GROUP_ACTIVE == 0)); then
      ok "$path"
    fi
    return 0
  fi
  if [[ -f $path ]] && ! is_owned_put_target "$role" "$path" "$sha" && ((!CHECK || !MANIFEST_UNREADABLE)); then
    fail "$path does not match any known Whisptastic file or install manifest; left untouched. Move or back it up yourself, then run $RERUN again"
  fi
  if ((CHECK)); then
    PUT_LAST_STATE=todo
    if ((PUT_GROUP_ACTIVE == 1)); then
      grp_name=${path#"$PUT_GROUP_BASE/"}
      PUT_GROUP_CHANGED+=("$grp_name")
    elif ((PUT_GROUP_ACTIVE == 0)); then
      todo "$path missing or different"
    fi
    return 0
  fi
  if [[ -f $path && $role == target && $PRE_MANIFEST_TARGET == 1 ]] && ! manifest_matches "$path" "$sha"; then
    if [[ -z $BACKUP_DIR ]]; then
      BACKUP_DIR="$TARGET/.bak.$(date +%Y%m%d%H%M%S)"
      mkdir -p -- "$BACKUP_DIR"
    fi
    rel=${path#"$TARGET/"}
    backup_dest="$BACKUP_DIR/$rel"
    mkdir -p -- "$(dirname -- "$backup_dest")"
    cp -p -- "$path" "$backup_dest"
    info "Backed up pre-manifest $path to $backup_dest"
  fi
  keep "$path"
  dir=${path%/*}
  [[ -d $dir ]] || mkdir -p -- "$dir"
  stage=$(mktemp "$dir/.whisptastic-put.XXXXXX")
  TMP_PATHS+=("$stage")
  if [[ -n $tmp ]]; then cat -- "$tmp" > "$stage"; else cat > "$stage"; fi
  chmod "$mode" -- "$stage"
  sha=$(file_sha256 "$stage")
  sync -- "$stage"  # or a power cut can leave an empty file under the listed name
  note_manifest "$path" "$sha"
  mv -f -- "$stage" "$path"
  SWITCHED_ANY=1
  record_manifest "$path" "$sha"
  PUT_LAST_STATE=written
  if ((PUT_GROUP_ACTIVE == 1)); then
    grp_name=${path#"$PUT_GROUP_BASE/"}
    PUT_GROUP_CHANGED+=("$grp_name")
  elif ((PUT_GROUP_ACTIVE == 0)); then
    ok "$path written"
  fi
}

pyc_blocked() { [[ -L $1 || (-e $1 && ! (-f $1 && -r $1)) ]]; }

# Without bytecode every start compiles the modules again. Checked hashes make Python compare the source itself, so a
# module replaced or put back without its bytecode never runs old code. The program runs without bytecode too, so
# whatever is in the way inside __pycache__ is kept and never stops an update.
compile_modules() {
  local cache="$TARGET/__pycache__" out built path f stem changed=0
  local -a modules=()
  local -A wanted=()
  if [[ -L $cache || (-e $cache && ! -d $cache) ]]; then
    info "kept $cache (not a folder); Python may compile at every start"
    return 0
  fi
  if [[ -d $cache ]]; then
    ((CHECK)) || chmod 700 -- "$cache" 2>/dev/null || true  # fails on a folder root left behind
    if [[ ! -r $cache || ! -w $cache || ! -x $cache ]]; then
      info "kept $cache (no permission to change it); Python may compile at every start"
      return 0
    fi
  fi
  for f in "${PROGRAM_FILES[@]}"; do  # a start_*.py runs as the main script, which Python never caches
    [[ $f == *.py && $f != start_* ]] && modules+=("$f")
  done
  out=$(mktemp -d)
  TMP_PATHS+=("$out")
  if ! built=$(/usr/bin/python3 -I -B -c '
import importlib.util, os, py_compile, sys
source, target, out, *names = sys.argv[1:]
for name in names:
    path = importlib.util.cache_from_source(os.path.join(target, name))
    py_compile.compile(os.path.join(source, name), os.path.join(out, os.path.basename(path)),
                       os.path.join(target, name), doraise=True,
                       invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
    print(path)
' "$HERE" "$TARGET" "$out" "${modules[@]}" 2>/dev/null); then
    info "Python files not compiled; Python may compile at every start"
    return 0
  fi
  PUT_GROUP_ACTIVE=2
  while IFS= read -r path; do
    wanted[$path]=1
    stem=${path##*/}
    # The changed module is an open item itself, and nothing but moving it away closes that one.
    if ((CHECK)) && [[ " ${changed_files[*]} " == *" ${stem%%.*}.py "* ]]; then continue; fi
    if pyc_blocked "$path"; then
      info "kept $path (not a readable file); Python may compile this module at every start"
      continue
    fi
    put pyc 600 "$path" < "$out/${path##*/}"
    [[ $PUT_LAST_STATE == same ]] || changed=$((changed + 1))
  done <<< "$built"
  PUT_GROUP_ACTIVE=0
  # Bytecode of a module no longer shipped, or of the Python before an upgrade
  for path in "$cache"/*.pyc "${!MANIFEST_MAP[@]}"; do
    [[ $path == "$cache"/*.pyc && -z ${wanted[$path]:-} ]] || continue
    stem=${path##*/}
    [[ -n ${MANIFEST_MAP[$path]:-} || (-e $path && " ${modules[*]%.py} " == *" ${stem%%.*} "*) ]] || continue
    wanted[$path]=1
    if pyc_blocked "$path"; then
      info "kept $path (not a readable file)"
      continue
    fi
    [[ -e $path || -L $path ]] && changed=$((changed + 1))
    ((CHECK)) && continue
    drop "$path"
    unset "MANIFEST_MAP[$path]"
    MANIFEST_DIRTY=1
  done
  ((changed)) || return 0
  if ((CHECK)); then todo "$changed compiled Python files missing or outdated"
  else ok "$changed compiled Python files updated"; fi
}

write_engine_stamp() {
  local dir=$1 tmp f
  tmp=$(mktemp "$dir/.whisptastic-build.tmp.XXXXXX")
  TMP_PATHS+=("$tmp")
  {
    printf '# whisptastic-engine commit=%s\n' "$WHISPER_COMMIT"
    (
      cd "$dir"
      for f in "${ENGINE_CPU_FILES[@]}"; do
        sha256sum -- "$f"
      done
      if [[ -f build-vulkan/bin/libggml-vulkan.so.0 ]]; then
        for f in "${ENGINE_VULKAN_FILES[@]}"; do
          sha256sum -- "$f"
        done
      fi
    )
  } > "$tmp"
  chmod 600 -- "$tmp"
  sync -f -- "$tmp"  # the whole filesystem: a stamp that outlives the files it lists blocks every later run
  mv -f -- "$tmp" "$dir/.whisptastic-build.sha256"
}

verify_engine_artifact() {
  local dir=$1 rel=$2 full real dir_real
  full="$dir/$rel"
  [[ -f $full ]] || return 1
  dir_real=$(realpath -e -- "$dir") || return 1
  real=$(realpath -e -- "$full") || return 1
  [[ $real == "$dir_real/"* ]] || return 1
  return 0
}

verify_engine_dir() {
  local dir=$1 commit status stamp f
  [[ -d $dir && ! -L $dir && -d "$dir/.git" ]] || return 1
  stamp="$dir/.whisptastic-build.sha256"
  [[ -f $stamp && ! -L $stamp ]] || return 1
  grep -qxF "# whisptastic-engine commit=$WHISPER_COMMIT" "$stamp" || return 1
  commit=$(git -C "$dir" rev-parse 'HEAD^{commit}' 2>/dev/null || echo unknown)
  [[ $commit == "$WHISPER_COMMIT" ]] || return 1
  status=$(git -C "$dir" status --porcelain -- \
    ':!build' ':!build-vulkan' ':!.whisptastic-build.sha256' \
    ':!/.build-vulkan.tmp.*' ':!/.whisptastic-build.tmp.*' 2>/dev/null || echo dirty)
  [[ -z $status ]] || return 1
  for f in "${ENGINE_CPU_FILES[@]}"; do
    verify_engine_artifact "$dir" "$f" || return 1
    grep -qE "^[0-9a-f]{64}  $f\$" "$stamp" || return 1
  done
  (cd "$dir" && grep -v '^#' "$stamp" | sha256sum -c --status -) || return 1
  return 0
}

engine_has_verified_vulkan() {
  local dir=$1 stamp="$1/.whisptastic-build.sha256" f
  [[ -f $stamp ]] || return 1
  for f in "${ENGINE_VULKAN_FILES[@]}"; do
    verify_engine_artifact "$dir" "$f" || return 1
    grep -qE "^[0-9a-f]{64}  $f\$" "$stamp" || return 1
  done
  return 0
}

switch_engine_current() {
  local tmp_link
  mkdir -p -- "$ENGINE_ROOT"
  rm -f -- "$ENGINE_ROOT"/.current.tmp.*
  tmp_link="$ENGINE_ROOT/.current.tmp.$$"
  ln -s -- "$ENGINE_NAME" "$tmp_link"
  mv -Tf -- "$tmp_link" "$ENGINE_CURRENT"
  SWITCHED_ANY=1
}

[[ -e /lib64/ld-linux-x86-64.so.2 ]] || { printf 'Whisptastic supports x86_64 Linux only (no /lib64/ld-linux-x86-64.so.2).\n' >&2; exit 1; }
LIB_DIR=$(dirname -- "$(readlink -f /lib64/ld-linux-x86-64.so.2)")

VULKAN_DEPS=1
command -v glslc >/dev/null 2>&1 || VULKAN_DEPS=0
for f in /usr/include/vulkan/vulkan.h /usr/include/spirv/unified1/spirv.hpp "$LIB_DIR/libvulkan.so" \
         /usr/share/vulkan/icd.d/radeon_icd.x86_64.json; do
  [[ -e $f ]] || VULKAN_DEPS=0
done
# The same rule as pick_gpu in backend.py: Whisptastic computes only on AMD cards (PCI vendor 0x1002).
AMD_CARD=1
grep -qsx 0x1002 /sys/class/drm/renderD*/device/vendor || { AMD_CARD=0; VULKAN_DEPS=0; }

is_recognized_old_target() {
  [[ ! -L $HOME/.local && ! -L $HOME/.local/share && -d $OLD_TARGET && ! -L $OLD_TARGET \
     && $(realpath -- "$OLD_TARGET") != "$HERE" && ! -e $OLD_TARGET/.git && ! -L $OLD_TARGET/.git ]] || return 1
  { [[ -f $OLD_TARGET/install.sh && ! -L $OLD_TARGET/install.sh ]] && grep -qF 'Whisptastic' "$OLD_TARGET/install.sh"; } \
    || manifest_matches "$OLD_TARGET/claude-editor"
}

# Fresh first install detection (read-only, before printing the header or modifying anything).
FRESH_INSTALL=0
if [[ ! -e $TARGET && ! -L $TARGET && ! -e $ENGINE_CURRENT && ! -L $ENGINE_CURRENT \
      && ! -e $MODELS_DIR && ! -L $MODELS_DIR \
      && ! -e "$HOME/.local/bin/whisptastic" && ! -L "$HOME/.local/bin/whisptastic" ]] \
   && ! is_recognized_old_target; then
  FRESH_INSTALL=1
fi

declare -A RC_STATE=()
LOGIN_SHELL=${SHELL:-}
LOGIN_SHELL=${LOGIN_SHELL##*/}
SHELL_ON=0
FISH_OURS=0
WANT_FISH=0

probe_shell_state() {
  LOGIN_SHELL=${SHELL:-}
  LOGIN_SHELL=${LOGIN_SHELL##*/}
  SHELL_ON=0
  RC_STATE=()
  local rc
  for rc in "${RC_FILES[@]}"; do
    RC_STATE[$rc]=$(rc_block state "$rc" 2>/dev/null) || RC_STATE[$rc]=unreadable
    [[ ${RC_STATE[$rc]} == current || ${RC_STATE[$rc]} == outdated ]] && SHELL_ON=1
  done
  FISH_OURS=0
  if [[ -f $FISH_CONF && ! -L $FISH_CONF ]] && is_known_fish_conf "$FISH_CONF"; then
    FISH_OURS=1
    SHELL_ON=1
  fi
  WANT_FISH=0  # write or refresh conf.d/whisptastic.fish
  if [[ $SHELL_INT == on ]]; then
    if [[ -d $FISH_DIR || $LOGIN_SHELL == fish ]] || command -v fish >/dev/null 2>&1; then WANT_FISH=1; fi
  elif [[ -z $SHELL_INT ]] && ((FISH_OURS)); then
    WANT_FISH=1
  fi
}

# Shell integration: only on request (--shell-integration), then kept and refreshed by later runs until
# --no-shell-integration. Each startup file is backed up before it changes; nothing outside the block is touched.
shell_integration() {
  SHELL_ACTIVE=0  # a startup file or the fish file loads the integration now
  SHELL_FOUND=0   # a shell to add it to
  local rc state wanted backup conf again=$RERUN
  if ((SHELL_FILES_UNREADABLE)); then
    todo "$SHELL_FILES cannot be read, so shell integration was not changed. Restore permissions on it, then run $again"
    return
  fi
  for rc in "${RC_FILES[@]}"; do
    state=${RC_STATE[$rc]}
    wanted=0  # a startup file that is there, or the login shell's
    if [[ $SHELL_INT == on && ( $rc == "$BASH_RC" || $rc == "$ZSH_RC" ) ]]; then
      [[ -f $rc ]] && wanted=1
      [[ $rc == "$BASH_RC" && $LOGIN_SHELL == bash ]] && wanted=1
      [[ $rc == "$ZSH_RC" && $LOGIN_SHELL == zsh ]] && wanted=1
    fi
    [[ -z $SHELL_INT && ( $state == current || $state == outdated ) ]] && wanted=1
    ((wanted)) && SHELL_FOUND=1
    if [[ $state == broken ]]; then
      todo "$rc: the Whisptastic block markers are unpaired; left untouched. Remove the lines from '# >>> whisptastic >>>' to '# <<< whisptastic <<<' yourself, then run $again again"
    elif [[ $state == unreadable ]]; then
      # Only a file the integration should go into, or may still be in, is worth a note.
      if ((wanted)) || [[ $SHELL_INT == off && ( -e $rc || -L $rc ) ]]; then
        todo "$rc cannot be read or is not a regular file (a dangling link?); left untouched, shell integration not changed there. Fix or remove it, then run $again"
      fi
    elif [[ $SHELL_INT == off ]]; then
      [[ $state == current || $state == outdated ]] || continue
      if ((CHECK)); then todo "shell integration in $rc (removed with --no-shell-integration)"; continue; fi
      keep "$(realpath -m -- "$rc")"
      if backup=$(rc_block remove "$rc"); then changed "shell integration removed from $rc (backup: $backup)"
      else todo "could not remove the shell integration from $rc. Check that you may write to it, then run $again, or remove the lines from '# >>> whisptastic >>>' to '# <<< whisptastic <<<' yourself"; fi
    elif ((wanted)); then
      if [[ $state == current ]]; then
        note_shell_file "$rc"
        ok "shell integration in $rc"; SHELL_ACTIVE=1; continue
      fi
      if ((CHECK)); then todo "shell integration missing or outdated in $rc"; continue; fi
      keep "$(realpath -m -- "$rc")"
      if ! backup=$(rc_block add "$rc"); then todo "could not add the shell integration to $rc. Check that you may write to it, then run $again"; continue; fi
      SHELL_ACTIVE=1
      note_shell_file "$rc"
      if [[ -n $backup ]]; then changed "shell integration added to $rc (backup: $backup)"
      else changed "shell integration added to $rc (new file)"; fi
    fi
  done
  if [[ $SHELL_INT == off && ( -e $FISH_CONF || -L $FISH_CONF ) ]]; then
    if ((FISH_OURS)) && ((CHECK)); then todo "$FISH_CONF (removed with --no-shell-integration)"
    elif ((FISH_OURS)); then
      drop "$FISH_CONF"
      unset "MANIFEST_MAP[$FISH_CONF]"
      MANIFEST_DIRTY=1
      changed "$FISH_CONF removed"
    elif [[ -f $FISH_CONF && ! -r $FISH_CONF ]]; then
      todo "$FISH_CONF cannot be read and was kept. Give yourself read access to it, then run $again, or delete it yourself"
    else
      todo "$FISH_CONF differs from Whisptastic's and was kept: delete it yourself to turn the fish integration off"
    fi
  elif ((WANT_FISH)); then
    SHELL_FOUND=1
    put fish_conf 644 "$FISH_CONF" < <(emit_fish_conf)
    # put leaves it missing or different under --check
    if [[ -f $FISH_CONF && $(file_sha256 "$FISH_CONF") == "$(emit_fish_conf | sha256sum | cut -d' ' -f1)" ]]; then
      note_shell_file "$FISH_CONF"
      SHELL_ACTIVE=1
    fi
  fi
  for conf in "${FISH_ELSEWHERE[@]+"${FISH_ELSEWHERE[@]}"}"; do
    [[ $SHELL_INT == off && -f $conf && ! -L $conf ]] || continue
    if [[ ! -r $conf ]]; then
      todo "$conf cannot be read and was kept. Give yourself read access to it, then run $again, or delete it yourself"
      continue
    fi
    if ! is_known_fish_conf "$conf"; then
      todo "$conf differs from Whisptastic's and was kept: delete it yourself to turn the fish integration off"
      continue
    fi
    if ((CHECK)); then todo "$conf (removed with --no-shell-integration)"; continue; fi
    drop "$conf"
    unset "MANIFEST_MAP[$conf]"
    MANIFEST_DIRTY=1
    changed "$conf removed"
  done
  if [[ $SHELL_INT == on ]] && ((!SHELL_FOUND)); then
    info "no startup file for bash, zsh or fish found (login shell: ${LOGIN_SHELL:-unknown}), shell integration not added"
  elif ((SHELL_ACTIVE)) && [[ $SHELL_INT == on ]] && ((!CHECK)); then
    detail "plain claude, codex, agy, opencode and aider start with dictation in shells opened from now on (new terminals, new Herdr panes)"
  elif ((!SHELL_ACTIVE)) && [[ -z $SHELL_INT ]]; then
    detail "optional: $BASE_RERUN --shell-integration lets plain claude, codex, agy, opencode and aider start with dictation"
  fi
}

# Shared preflight for the known write destinations before installation starts,
# reused by the installed-copy check and Stage 2 (fish conf.d can still be requested interactively at the end).
BLOCKED_WRITE_PATHS=()
BLOCKED_WRITE_REASONS=()
BLOCKED_WRITE_MOVE=()

add_blocked_write_path() {  # add_blocked_write_path <path> <reason> <move:0|1>
  local path=$1 reason=$2 move=$3 existing
  for existing in "${BLOCKED_WRITE_PATHS[@]+"${BLOCKED_WRITE_PATHS[@]}"}"; do
    [[ $existing == "$path" ]] && return 0
  done
  BLOCKED_WRITE_PATHS+=("$path")
  BLOCKED_WRITE_REASONS+=("$reason")
  BLOCKED_WRITE_MOVE+=("$move")
}

check_writable_dir() {  # check_writable_dir <owned:0|1> <path>
  local owned=$1 path=$2 p
  if [[ -L $path || -e $path ]]; then
    if ((owned)) && [[ -L $path ]]; then
      add_blocked_write_path "$path" "is a symlink; refusing to install into it. Move or remove it yourself" 1
    elif [[ ! -d $path ]]; then
      add_blocked_write_path "$path" "is not a directory. Move or remove it yourself" 1
    elif [[ ! -r $path || ! -w $path || ! -x $path ]]; then
      add_blocked_write_path "$path" "is not readable and writable. Restore permissions on it" 0
    fi
    return 0
  fi
  p=${path%/*}
  while [[ $p != / && $p != "$HOME" && ! -e $p && ! -L $p ]]; do p=${p%/*}; done
  if [[ ! -d $p ]]; then
    add_blocked_write_path "$p" "is not a directory. Move or remove it yourself" 1
  elif [[ ! -r $p || ! -w $p || ! -x $p ]]; then
    add_blocked_write_path "$p" "is not readable and writable. Restore permissions on it" 0
  fi
}

check_writable_file() {  # check_writable_file <need_read:0|1> <path>
  local need_read=$1 path=$2
  if [[ -L $path ]]; then
    add_blocked_write_path "$path" "is a symlink; refusing to overwrite or follow it. Remove the link" 1
  elif [[ -e $path && ! -f $path ]]; then
    add_blocked_write_path "$path" "exists and is not a regular file. Move or remove it yourself" 1
  elif [[ -f $path ]] && { [[ ! -w $path ]] || [[ $need_read == 1 && ! -r $path ]]; }; then
    if [[ $need_read == 1 ]]; then
      add_blocked_write_path "$path" "is not readable and writable. Restore permissions on it" 0
    else
      add_blocked_write_path "$path" "is not writable. Restore permissions on it" 0
    fi
  fi
}

collect_blocked_write_paths() {  # collect_blocked_write_paths [all|program|other]
  local scope=${1:-all} dir
  BLOCKED_WRITE_PATHS=()
  BLOCKED_WRITE_REASONS=()
  BLOCKED_WRITE_MOVE=()
  if [[ $scope == all || $scope == program ]]; then
    for dir in "$TARGET" "$TARGET/bin" "$TARGET/icons" "$TARGET/sounds" "$TARGET/LICENSES"; do
      check_writable_dir 1 "$dir"
    done
  fi
  if [[ $scope == all || $scope == other ]]; then
    for dir in "$ENGINE_ROOT" "$MODELS_DIR" "$STATE_DIR" "${PARTIAL_DIRS[@]}"; do
      check_writable_dir 1 "$dir"
    done
    for dir in "$MODELS_DIR"/.download.*; do
      [[ -d $dir && ! -L $dir ]] || continue
      check_writable_dir 1 "$dir"
    done
    for dir in "$HOME/.local/bin" "$HOME/.local/share/icons/hicolor/scalable/apps" "$HOME/.local/share/applications"; do
      check_writable_dir 0 "$dir"
    done
    [[ -d $HOME/.pi/agent ]] && check_writable_dir 0 "$HOME/.pi/agent/extensions"
    [[ -d $HOME/.omp/agent ]] && check_writable_dir 0 "$HOME/.omp/agent/extensions"
    if [[ ${WANT_FISH:-0} == 1 || ( $SHELL_INT == on && -d $FISH_DIR ) ]]; then
      check_writable_dir 0 "$FISH_DIR/conf.d"
    fi
    # switch_engine_current uses mv -Tf to swap a symlink, which fails on a directory and would overwrite a foreign file.
    if [[ ! -L $ENGINE_CURRENT && -e $ENGINE_CURRENT ]]; then
      add_blocked_write_path "$ENGINE_CURRENT" "exists and is not a symlink. Move or remove it yourself" 1
    fi
    check_writable_file 0 "$BUILD_LOG"
    if [[ $scope == other ]] || ((!SHELL_FILES_UNREADABLE)); then check_writable_file 1 "$SHELL_FILES"; fi
    check_writable_file 1 "$ANSWER_FILE"
    check_writable_file 0 "$STATE_DIR/open.log"
  fi
}

if [[ $SHELL_INT == off ]]; then
  STAGES=("Shell|Shell integration")
  STAGE_TOTAL=1
  step
  probe_shell_state
  if ((!CHECK)); then
    BLOCKED_WRITE_PATHS=() BLOCKED_WRITE_REASONS=() BLOCKED_WRITE_MOVE=()
    check_writable_dir 1 "$STATE_DIR"
    check_writable_file 1 "$ANSWER_FILE"
    if ((${#BLOCKED_WRITE_PATHS[@]})); then
      fail "${BLOCKED_WRITE_PATHS[0]} ${BLOCKED_WRITE_REASONS[0]}, then run $RERUN again"
    fi
  fi
  shell_integration
  # An empty manifest would keep the next update from taking over the files of an install that has none.
  [[ ! -e $MANIFEST ]] || save_manifest
  if ((!CHECK)); then  # turning it off answers the question a later install would ask
    mkdir -p -- "$STATE_DIR"
    printf 'no\n' > "$ANSWER_FILE"
  fi
  close_stage
  if ((CHECK || TODOS)); then
    printf '\n%sSummary%s\n' "$C_H" "$C_RST"
    if ((TODOS)); then
      printf '  1 %-16s %s%2d open%s' "Shell" "$C_TODO" "$TODOS" "$C_RST"
      [[ -n ${STAGE_FIRST_OPEN[1]:-} ]] && printf '   %s' "${STAGE_FIRST_OPEN[1]}"
      printf '\n'
    else
      printf '  1 %-16s   %sok%s\n' "Shell" "$C_OK" "$C_RST"
    fi
  fi
  if ((CHECK && TODOS)); then
    printf '%s%d open item(s).%s\n' "$C_TODO" "$TODOS" "$C_RST"
    exit 1
  fi
  if ((TODOS)); then
    printf '%d open items (see TODO above).\n' "$TODOS"
  fi
  exit 0
fi

# A surviving writer could change bytes after verification. Require our exact destination, catalog URL and open
# status file, not just a path in a curl argument. A pidfd keeps the signal from reaching a reused process ID.
stop_orphaned_downloads() {
  [[ -n $LOCK_FD && $locked == 0 ]] || return 0
  local id
  local -a models=()
  for id in "${MODEL_IDS[@]}"; do models+=("${MODEL_FILE[$id]}" "${MODEL_URL[$id]}"); done
  /usr/bin/python3 -I -B -c '
import os, select, signal, sys
from pathlib import Path
root = Path(sys.argv[1])
urls = dict(zip(sys.argv[2::2], sys.argv[3::2]))
for proc in Path("/proc").glob("[0-9]*"):
    try:
        if (proc / "comm").read_bytes() != b"curl\n":
            continue
        fd = os.pidfd_open(int(proc.name))
    except OSError:
        continue
    try:
        args = os.fsdecode((proc / "cmdline").read_bytes()).rstrip("\0").split("\0")
        if len(args) < 4 or args[-3] != "-o":
            continue
        path = Path(args[-2])
        status = Path(str(path) + ".http")
        if (path.parent.parent != root or not path.parent.name.startswith(".download.")
                or path.parent.is_symlink() or urls.get(path.name) != args[-1]
                or status.is_symlink() or not (proc / "fd/1").samefile(status)):
            continue
        signal.pidfd_send_signal(fd, signal.SIGKILL)
        if not select.select([fd], [], [], 5)[0]:
            sys.exit(1)
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        continue
    finally:
        os.close(fd)
' "$MODELS_DIR" "${models[@]}" || fail "Could not stop the previous model download. Wait for it to finish, then run $RERUN again"
}

estimate_download_bytes() {
  local _id _wanted _w _have _mpath _saved _part _psize
  _bytes=0 _busy_download=0
  for _id in "${MODEL_IDS[@]}"; do
    _wanted=0
    [[ $_id == "$REQUIRED_MODEL" ]] && _wanted=1
    for _w in "${WANTED[@]+"${WANTED[@]}"}"; do [[ $_w == "$_id" ]] && _wanted=1; done
    ((_wanted)) || continue
    _have=0
    for _mpath in "$MODELS_DIR/${MODEL_FILE[$_id]}" "$LEGACY_WHISPER/models/${MODEL_FILE[$_id]}"; do
      [[ -f $_mpath && ! -L $_mpath ]] \
        && [[ $(stat -c %s -- "$_mpath" 2>/dev/null || echo 0) == "${MODEL_BYTES[$_id]}" ]] && _have=1
    done
    if ((!_have)); then
      _saved=0
      find_partial "$_id" && _saved=$(stat -c %s -- "$REPLY" 2>/dev/null || echo 0)
      for _part in "$MODELS_DIR"/.download.*/"${MODEL_FILE[$_id]}"; do
        [[ -f $_part && ! -L $_part && ! -L ${_part%/*} ]] || continue
        _psize=$(stat -c %s -- "$_part" 2>/dev/null || echo 0)
        ((_psize > _saved && _psize <= MODEL_BYTES[$_id])) || continue
        if download_idle "$_part" && download_idle "$_part.http"; then _saved=$_psize
        else _busy_download=1; fi
      done
      _bytes=$((_bytes + MODEL_BYTES[$_id] - _saved))
    fi
  done
}

DEFAULT_MODEL_MB=$(((MODEL_BYTES[$REQUIRED_MODEL] + 500000) / 1000000))
PROGRAM_TOTAL=$((${#PROGRAM_FILES[@]} + ${#PROGRAM_BINS[@]}))
[[ -z $THIS_COMMIT ]] || PROGRAM_TOTAL=$((PROGRAM_TOTAL + 1))
AGENT_LAUNCHER_COUNT=$((${#LAUNCHERS[@]} - 1))

if ((CHECK)); then
  printf '%sWhisptastic %s installer %s check only, changes nothing%s\n' "$C_H" "$THIS_LABEL" "$SEP" "$C_RST"
  if ((FRESH_INSTALL)); then
    printf 'Not installed yet (fresh first install) %s this folder: %s\n' "$SEP" "$THIS_VERSION"
  elif [[ -n $INSTALLED_VERSION ]]; then
    if [[ $INSTALLED_VERSION == "$THIS_VERSION" ]]; then
      printf 'Installed: %s %s this folder: %s\n' "$INSTALLED_VERSION" "$SEP" "$THIS_VERSION"
    else
      printf 'Installed: %s %s this folder: %s %s update available\n' "$INSTALLED_VERSION" "$SEP" "$THIS_VERSION" "$SEP"
    fi
  else
    printf 'Installed: partial or unknown version %s this folder: %s\n' "$SEP" "$THIS_VERSION"
  fi
else
  _kind="update"
  if ((FRESH_INSTALL)); then _kind="first install"
  elif [[ $INSTALLED_VERSION == "$THIS_VERSION" ]]; then _kind="repair"
  elif [[ -n $INSTALLED_VERSION ]]; then _kind="update from $INSTALLED_VERSION"
  fi
  printf '%sWhisptastic %s installer %s %s%s\n' "$C_H" "$THIS_LABEL" "$SEP" "$_kind" "$C_RST"
fi

if ((CHECK)); then
  _engine_desc="whisper.cpp $WHISPER_TAG, built here for CPU"
  ((VULKAN_DEPS)) && _engine_desc="whisper.cpp $WHISPER_TAG, built here for CPU and GPU"
  _extra_models=()
  for _w in "${WANTED[@]+"${WANTED[@]}"}"; do
    [[ $_w != "$REQUIRED_MODEL" ]] && _extra_models+=("$_w")
  done
  if ((${#_extra_models[@]})); then
    _model_desc="$REQUIRED_MODEL, ~${DEFAULT_MODEL_MB} MB default model (+ $(join_comma "${_extra_models[@]}")), SHA256-checked"
  else
    _model_desc="$REQUIRED_MODEL, ~${DEFAULT_MODEL_MB} MB default model, SHA256-checked"
  fi

  printf '\n%sWhat gets installed%s\n' "$C_H" "$C_RST"
  printf '  Speech engine  %s\n' "$_engine_desc"
  printf '  Model          %s\n' "$_model_desc"
  printf '  Program        %d files in ~/.local/share/whisptastic\n' "$PROGRAM_TOTAL"
  printf '  Commands       whisptastic + %d agent launchers in ~/.local/bin\n' "$AGENT_LAUNCHER_COUNT"
  printf '  Menu entry     Whisptastic, with icon\n'
  printf 'Needs: x86_64 Linux (Wayland + PipeWire), git, system Python (/usr/bin/python3),\n'
  printf '       C++ build tools and internet on first run.\n'
else
  # What takes time: an engine build and model downloads.
  _build=
  if command -v git >/dev/null 2>&1 && command -v sha256sum >/dev/null 2>&1 \
     && verify_engine_dir "$WHISPER_DIR" 2>/dev/null; then
    ((!VULKAN_DEPS)) || engine_has_verified_vulkan "$WHISPER_DIR" 2>/dev/null || _build="the GPU speech engine"
  elif [[ ! -e $WHISPER_DIR && ! -L $WHISPER_DIR ]]; then
    _build="the speech engine"
  fi
  estimate_download_bytes
  _mb=$(((_bytes + 500000) / 1000000))
  if [[ -n $_build ]] && ((_bytes)); then
    printf 'Builds %s and downloads %d MB. Takes several minutes.\n' "$_build" "$_mb"
  elif [[ -n $_build ]]; then
    printf 'Builds %s. Takes several minutes.\n' "$_build"
  elif ((_bytes)); then
    printf 'Downloads %d MB.\n' "$_mb"
  fi
  printf 'Program folder: %s\n\n' "$(disp "$TARGET")"
fi

# Hashed before the first stage: the stages run and copy these files.
# Without sha256sum nothing can be compared, and the first stage stops with the packages to install.
changed_files=() changed_paths=()
HAVE_SHA256SUM=0
if command -v sha256sum >/dev/null 2>&1; then
  HAVE_SHA256SUM=1
  hash_files "${PROGRAM_FILES[@]/#/"$HERE/"}" "${PROGRAM_BINS[@]/#/"$HERE/bin/"}" "${LAUNCHERS[@]/#/"$HERE/bin/"}" \
    "${PROGRAM_FILES[@]/#/"$TARGET/"}" "${PROGRAM_BINS[@]/#/"$TARGET/bin/"}" "${LAUNCHERS[@]/#/"$HOME/.local/bin/"}"
fi
if ((IN_TARGET && HAVE_SHA256SUM)); then
  # What this run executes, reads, compares or copies out of the program folder. A changed one would do harm, crash or
  # blame an intact file, while the user's own edit of any other file only has to be named.
  USED_FILES=" models.json backend.py i18n.py bridge.py relay.py hotkey.py keytest.py opencheck.py right-ctrl-service keyservice.py whisptastic-keys.service whisptastic.svg ${PROGRAM_BINS[*]/#/bin/} "
  broken=() broken_paths=() unreadable_paths=() used=() used_paths=() blocked_prog=() perm_prog=() listed=0 unlisted=0
  if ((!IS_CHECKOUT)); then
    collect_blocked_write_paths program
    for i in "${!BLOCKED_WRITE_PATHS[@]}"; do
      if ((BLOCKED_WRITE_MOVE[i])); then blocked_prog+=("${BLOCKED_WRITE_PATHS[i]}")
      else perm_prog+=("${BLOCKED_WRITE_PATHS[i]}"); fi
    done
  fi
  for f in "${PROGRAM_FILES[@]}" "${PROGRAM_BINS[@]/#/bin/}"; do
    path=$TARGET/$f
    if [[ -z ${MANIFEST_MAP[$path]:-} ]]; then unlisted=1; else listed=1; fi
    if [[ ! -f $path || ! -r $path ]]; then
      broken+=("$f"); broken_paths+=("$path")
      [[ ! -f $path || -r $path ]] || unreadable_paths+=("$path")
    elif ((IS_CHECKOUT || MANIFEST_UNREADABLE)); then
      continue
    elif manifest_matches "$path" "${FILE_SHA["$path"]:-}"; then
      continue
    elif [[ $USED_FILES == *" $f "* ]]; then
      used+=("$f"); used_paths+=("$path")
    else
      changed_files+=("$f"); changed_paths+=("$path")
    fi
  done
  # A partial list cannot establish ownership of its missing entries.
  if ((listed && unlisted && !IS_CHECKOUT)) && [[ -f $MANIFEST && ! -L $MANIFEST ]]; then
    fail "$MANIFEST does not list every program file, so they cannot be checked. $(fresh_copy "$MANIFEST")."
  fi
  # The install command takes unlisted program files over only when there is no manifest at all.
  ((listed || MANIFEST_UNREADABLE)) || broken_paths+=("$MANIFEST")
  also= perm_note= model_warning=
  in_the_way=() perm_paths=("${perm_prog[@]}")
  if ((listed && !IS_CHECKOUT && ${#broken[@]} + ${#used[@]} + ${#blocked_prog[@]} + ${#perm_prog[@]})); then
    # The install command stops on each of these, so one message names them all, unless the model list is unchecked.
    [[ $own_modules != trusted ]] || FILES_COMPARED=1
    in_the_way=("${changed_paths[@]}")
    ((${#broken[@]} == 0)) || in_the_way+=("${used_paths[@]}")
    ((${#broken[@]} + ${#used[@]} == 0)) || in_the_way+=("${blocked_prog[@]}")
    for entry in "target:$TARGET/COMMIT" "${LAUNCHERS[@]/#/"launcher:$HOME/.local/bin/"}" \
      "icon:$HOME/.local/share/icons/hicolor/scalable/apps/whisptastic.svg" \
      "desktop:$HOME/.local/share/applications/whisptastic.desktop" \
      "pi_ext:$HOME/.pi/agent/extensions/whisptastic.ts" "omp_ext:$HOME/.omp/agent/extensions/whisptastic.ts"; do
      path=${entry#*:}
      [[ ! -e $path && ! -L $path ]] || is_owned_put_target "${entry%%:*}" "$path" "" || in_the_way+=("$path")
    done
    collect_blocked_write_paths other
    for i in "${!BLOCKED_WRITE_PATHS[@]}"; do
      path=${BLOCKED_WRITE_PATHS[i]}
      if ((BLOCKED_WRITE_MOVE[i])); then
        in_the_way+=("$path")
      else
        dup=0
        for existing in "${perm_paths[@]+"${perm_paths[@]}"}"; do
          [[ $existing == "$path" ]] && { dup=1; break; }
        done
        ((dup)) || perm_paths+=("$path")
      fi
    done
    [[ ! -e $WHISPER_DIR && ! -L $WHISPER_DIR ]] || verify_engine_dir "$WHISPER_DIR" || in_the_way+=("$WHISPER_DIR")
    if [[ -d $MODELS_DIR && ! -L $MODELS_DIR && -r $MODELS_DIR && -w $MODELS_DIR && -x $MODELS_DIR ]]; then
      for id in "${MODEL_IDS[@]}"; do
        path=$MODELS_DIR/${MODEL_FILE[$id]}
        if [[ -L $path || ( -e $path && ( ! -f $path || ! -r $path || $(stat -c %s -- "$path" 2>/dev/null || echo 0) != "${MODEL_BYTES[$id]}" ) ) ]]; then
          in_the_way+=("$path")
        elif [[ -f $path && ! -L $path ]]; then
          # Full model files can exceed 1 GB, so same-size corruption is left for the install command's SHA256 check.
          model_warning=" Model checksums are checked during the install command; a damaged model file is reported there."
        fi
      done
    fi
    ((${#in_the_way[@]} == 0)) || also=" Also changed, and in the way of a new install: $(join_comma "${in_the_way[@]}")."
    broken_paths+=("${in_the_way[@]}") used_paths+=("${in_the_way[@]}")
  fi
  ((${#perm_paths[@]} == 0)) || perm_note=" Restore permissions on: $(join_comma "${perm_paths[@]}")."
  broken_paths+=("${blocked_prog[@]}") used_paths+=("${blocked_prog[@]}")
  unreadable_note=
  ((${#unreadable_paths[@]} == 0)) || unreadable_note="$(join_comma "${unreadable_paths[@]}") cannot be read. Restore permissions or move it out of the way. "
  ((${#broken[@]} == 0)) || fail "${unreadable_note}Missing or unreadable in $TARGET: $(join_comma "${broken[@]}").$also$perm_note $(fresh_copy "${broken_paths[@]}").$model_warning"
  ((${#blocked_prog[@]} == 0)) || fail "Not an accessible directory: $(join_comma "${blocked_prog[@]}").$also$perm_note $(fresh_copy "${blocked_prog[@]}" "${in_the_way[@]}" "${broken_paths[@]}").$model_warning"
  # Going on would also write a manifest without the program files, and the next update would take them for foreign.
  ((listed || IS_CHECKOUT || MANIFEST_UNREADABLE)) || fail "$MANIFEST is missing or lists no program files, so they cannot be checked.$perm_note $(fresh_copy "$MANIFEST")."
  ((${#used[@]} == 0)) || fail "Changed since it was installed, and needed for this run: $(join_comma "${used[@]}").$also$perm_note $(fresh_copy "${used_paths[@]}").$model_warning"
  if ((${#perm_prog[@]})); then
    if ((${#changed_files[@]})); then
      hint=$(fresh_copy "${in_the_way[@]}")
      fail "Permissions prevent using $(join_comma "${perm_prog[@]}"). Changed since it was installed: $(join_comma "${changed_files[@]}"). Restore permissions on $(join_comma "${perm_paths[@]}"). Leave the changed files if you edited them yourself and run $RERUN again, or to get the installed version back: ${hint,}.$model_warning"
    fi
    fail "Permissions prevent using $(join_comma "${perm_prog[@]}").$also Restore permissions on $(join_comma "${perm_paths[@]}"), then run $RERUN again.$model_warning"
  fi
  FILES_COMPARED=1
fi
# The two modules may not have been compared, although the file check passed: --check goes on with a list it cannot
# read, and an update that finishes in between completes the list. --check then runs none of the installed copy's own
# files, while an install would need them.
OWN_FILES_UNVERIFIED=0
[[ $own_modules == trusted ]] || OWN_FILES_UNVERIFIED=1
if ((OWN_FILES_UNVERIFIED && HAVE_SHA256SUM && !CHECK)); then
  fail "The installed files changed while this run was starting. Nothing was modified. Run $RERUN again."
fi

step
# backend.py runs some tools only from here: one found elsewhere on PATH would pass setup and fail at recording.
SYSTEM_BIN=/usr/bin
BWRAP=$SYSTEM_BIN/bwrap
find_missing() {
  local cmd
  for cmd in python3 flock sha256sum curl git cmake make c++; do
    command -v "$cmd" >/dev/null 2>&1 || missing+=("$cmd")
  done
  for cmd in bwrap pw-record pw-dump prlimit setpriv findmnt; do
    [[ -f $SYSTEM_BIN/$cmd && -x $SYSTEM_BIN/$cmd ]] || missing+=("$cmd")
  done
  /usr/bin/python3 -I -B -c 'import cairo, gi; gi.require_foreign("cairo"); gi.require_version("Gtk", "4.0"); from gi.repository import Gtk' \
    2>/dev/null || missing+=("PyGObject with cairo/GTK 4")
}
missing=()
find_missing
if ((${#missing[@]})) && offer_packages "${missing[*]}"; then
  hash -r
  missing=()
  find_missing
fi
if ((${#missing[@]})); then
  fail "Missing: ${missing[*]}
        $PKG $BASE_PKGS
        Then run $RERUN again."
fi
ok "Python/GTK 4, bubblewrap, PipeWire tools, build tools"
if [[ -f $LIB_DIR/libgtk4-layer-shell.so.0 ]] \
   && /usr/bin/python3 -I -B -c 'import gi; gi.require_version("Gtk4LayerShell", "1.0")' 2>/dev/null; then
  ok "gtk4-layer-shell (floating layer above the chat)"
else
  info "Optional, for the floating layer: $PKG $LAYER_PKGS. Without it Whisptastic opens a normal window"
fi
if ((VULKAN_DEPS)); then ok "Vulkan build dependencies"
elif ((! AMD_CARD)); then detail "No AMD graphics card found, no GPU build needed"
else
  info "Optional, for AMD GPUs: $PKG $GPU_PKGS"
fi
# Runtime environment diagnostics before building (Wayland/PipeWire are informational; a blocked sandbox counts as open).
if [[ -n ${WAYLAND_DISPLAY:-} ]]; then ok "Wayland session ($WAYLAND_DISPLAY)"
else info "No Wayland display in this shell (WAYLAND_DISPLAY is unset); Whisptastic needs a Wayland session"; fi
if [[ -n ${XDG_RUNTIME_DIR:-} && -S ${XDG_RUNTIME_DIR}/pipewire-0 ]]; then ok "PipeWire socket available"
else info "PipeWire socket not detected in XDG_RUNTIME_DIR; recording needs a running PipeWire session"; fi

((OWN_FILES_UNVERIFIED)) || mapfile -d '' -t BWRAP_PROBE_ARGS < <("${OWN_PYTHON[@]}" -I -c '
import sys
sys.path.insert(0, sys.argv[1])
import backend
for arg in backend.box()[1:] + ["--ro-bind", "/", "/"] + backend.SEAL + ["/usr/bin/true"]:
    sys.stdout.buffer.write(arg.encode() + b"\0")
' "$HERE")

BWRAP_ERR=
bwrap_probe() {
  BWRAP_ERR=$("$BWRAP" "${BWRAP_PROBE_ARGS[@]}" 2>&1 >/dev/null)
}

BWRAP_AA_SRC=/usr/share/apparmor/extra-profiles/bwrap-userns-restrict
BWRAP_AA_DST=/etc/apparmor.d/bwrap-userns-restrict
BWRAP_AA_SYSCTL=/proc/sys/kernel/apparmor_restrict_unprivileged_userns

is_ubuntu() {
  [[ ${ID:-} == ubuntu || " ${ID_LIKE:-} " == *" ubuntu "* ]]
}

bwrap_userns_err() {
  case ${BWRAP_ERR,,} in
    *"bwrap:"*"uid map"*|*"bwrap:"*"gid map"*|*"bwrap:"*"new namespace"*|*"bwrap:"*"loopback"*) return 0 ;;
    *) return 1 ;;
  esac
}

apparmor_blocks_bwrap() {
  is_ubuntu || return 1
  [[ -r $BWRAP_AA_SYSCTL && $(< "$BWRAP_AA_SYSCTL") == 1 ]] || return 1
  bwrap_userns_err
}

BWRAP_AA_EDIT='s/flags=(attach_disconnected)/flags=(attach_disconnected,mediate_deleted)/g'

# A profile header the edit does not match would be installed uncorrected.
bwrap_aa_src_ok() {
  local headers
  headers=$(sed "$BWRAP_AA_EDIT" "$BWRAP_AA_SRC" | grep -E '^[[:space:]]*profile[[:space:]].*\{') || return 1
  ! grep -qv mediate_deleted <<<"$headers"
}

offer_bwrap_apparmor() {
  local answer=
  apparmor_blocks_bwrap || return 1
  if ((CHECK)) || [[ $PKG != sudo\ * || ! -t 0 || ! -t 1 ]]; then return 1; fi
  if [[ -L $BWRAP_AA_DST && ! -e $BWRAP_AA_DST ]]; then
    info "$BWRAP_AA_DST is a broken symlink; leaving it untouched."
    return 1
  fi
  if [[ ! -e $BWRAP_AA_DST && -f $BWRAP_AA_SRC ]] && ! bwrap_aa_src_ok; then return 1; fi
  printf '\nbubblewrap user namespaces are blocked by Ubuntu AppArmor.\n'
  printf 'Note: loading bwrap-userns-restrict applies to all /usr/bin/bwrap callers.\n'
  if [[ -e $BWRAP_AA_DST ]]; then
    if ! grep -q 'mediate_deleted' "$BWRAP_AA_DST" 2>/dev/null; then
      printf 'Note: %s lacks mediate_deleted and can prevent Flatpak apps from saving files (LP #2072811).\n' "$BWRAP_AA_DST"
    fi
    printf 'This reloads the existing bwrap-userns-restrict profile, with your password:\n'
    printf '  sudo apparmor_parser -r %s\n' "$BWRAP_AA_DST"
  else
    printf 'This installs a copy with mediate_deleted added (LP #2072811 so Flatpak apps\n'
    printf 'can still save files; this copy will not receive Ubuntu\x27s updates automatically),\n'
    printf 'with your password:\n'
    [[ -f $BWRAP_AA_SRC ]] || printf '  sudo apt install apparmor-profiles\n'
    printf '  sed \x27s/flags=(attach_disconnected)/flags=(attach_disconnected,mediate_deleted)/g\x27 %s | sudo tee %s >/dev/null\n' "$BWRAP_AA_SRC" "$BWRAP_AA_DST"
    printf '  sudo apparmor_parser -r %s\n' "$BWRAP_AA_DST"
    printf 'Undo later: sudo apparmor_parser -R %s && sudo rm %s\n' "$BWRAP_AA_DST" "$BWRAP_AA_DST"
  fi
  read -r -p 'Run it now? [y/N] ' answer || return 1
  [[ $answer == [Yy] || $answer == [Yy][Ee][Ss] ]] || return 1
  if [[ -e $BWRAP_AA_DST ]]; then
    sudo apparmor_parser -r "$BWRAP_AA_DST" || return 1
    return 0
  fi
  if [[ ! -f $BWRAP_AA_SRC ]]; then
    sudo apt install apparmor-profiles || return 1
  fi
  if [[ ! -f $BWRAP_AA_SRC ]]; then
    printf 'Profile not found at %s; nothing written.\n' "$BWRAP_AA_SRC" >&2
    return 1
  fi
  if [[ -e $BWRAP_AA_DST || -L $BWRAP_AA_DST ]]; then
    printf '%s already exists; leaving it untouched.\n' "$BWRAP_AA_DST" >&2
    return 1
  fi
  bwrap_aa_src_ok || return 1
  sed "$BWRAP_AA_EDIT" "$BWRAP_AA_SRC" | sudo tee "$BWRAP_AA_DST" >/dev/null || return 1
  if ! sudo apparmor_parser -r "$BWRAP_AA_DST"; then
    printf 'Loading failed; the new copy is still at %s.\nUndo: sudo rm %s\n' "$BWRAP_AA_DST" "$BWRAP_AA_DST" >&2
    return 1
  fi
}

if ((OWN_FILES_UNVERIFIED)); then
  info "bubblewrap sandbox not checked: backend.py could not be verified"
elif bwrap_probe; then
  ok "bubblewrap user namespace sandbox works"
else
  offer_bwrap_apparmor || true
  if bwrap_probe; then
    ok "bubblewrap user namespace sandbox works"
  else
    if bwrap_userns_err; then
      todo "bubblewrap user namespace sandbox failed (user namespaces blocked)"
    else
      todo "bubblewrap sandbox probe failed"
    fi
    if [[ -n $BWRAP_ERR ]]; then
      first_line=${BWRAP_ERR%%$'\n'*}
      info "bwrap: ${first_line#bwrap: }"
    fi
    if apparmor_blocks_bwrap; then
      if [[ -e $BWRAP_AA_DST ]]; then
        info "On Ubuntu, reload the profile: sudo apparmor_parser -r $BWRAP_AA_DST"
      elif [[ -L $BWRAP_AA_DST ]]; then
        info "$BWRAP_AA_DST is a broken symlink: remove it, then run $RERUN again"
      elif [[ -f $BWRAP_AA_SRC ]] && ! bwrap_aa_src_ok; then
        info "$BWRAP_AA_SRC is not in the expected form, so no copy with mediate_deleted can be made from it"
      else
        info "On Ubuntu 24.04, copy bwrap-userns-restrict with mediate_deleted (LP #2072811): sudo apt install apparmor-profiles && sed 's/flags=(attach_disconnected)/flags=(attach_disconnected,mediate_deleted)/g' $BWRAP_AA_SRC | sudo tee $BWRAP_AA_DST >/dev/null && sudo apparmor_parser -r $BWRAP_AA_DST"
      fi
    elif bwrap_userns_err; then
      info "Allow unprivileged user namespaces for bubblewrap on your system, then run $RERUN again"
    else
      info "Fix what keeps bubblewrap from running, then run $RERUN again"
    fi
  fi
fi
ON_PATH=0
case ":${PATH:-}:" in
  *":$HOME/.local/bin:"*) ON_PATH=1 ;;
esac
if ((ON_PATH)); then ok "$HOME/.local/bin is on PATH"
else info "$HOME/.local/bin is not on PATH; add it or start directly with: $HOME/.local/bin/whisptastic"; fi

step
if ((MANIFEST_UNREADABLE)); then
  todo "$MANIFEST cannot be read, so installed file ownership could not be checked. Restore permissions, then run $RERUN again"
fi
collect_blocked_write_paths all
for i in "${!BLOCKED_WRITE_PATHS[@]}"; do
  conflict "${BLOCKED_WRITE_PATHS[i]} ${BLOCKED_WRITE_REASONS[i]}, then run $RERUN again"
done
# On a full disk the engine check below cannot write and would call the engine modified.
if ((! CHECK)); then
  free_kb=$(df -Pk -- "$HOME" 2>/dev/null | { read -r _; read -r _ _ _ free _; printf '%s' "${free:-}"; }) || free_kb=
  if [[ $free_kb =~ ^[0-9]+$ ]]; then
    if ((free_kb < 2048)); then
      fail "less than 2 MB free in your home folder; free some space and run $RERUN again. Nothing was modified."
    fi
  fi
  if ((_bytes > 0 && !CONFLICTS)); then
    # The estimate excludes open files. Only a confirmed orphan can release bytes for this run.
    if ((_busy_download)); then
      stop_orphaned_downloads
      estimate_download_bytes
    fi
    existing_dir "$MODELS_DIR"  # may be on another disk than the home folder
    models_disk=$REPLY
    free_kb=$(df -Pk -- "$models_disk" 2>/dev/null | { read -r _; read -r _ _ _ free _; printf '%s' "${free:-}"; }) || free_kb=
    if [[ $free_kb =~ ^[0-9]+$ ]]; then
      need_kb=$(((_bytes + 1023) / 1024 + 2048))
      if ((free_kb < need_kb)); then
        fail "not enough free space in $(disp "$models_disk"): need at least $(((need_kb + 1023) / 1024)) MB for the model download, only $((free_kb / 1024)) MB free. Free some space and run $RERUN again. Nothing was modified."
      fi
    fi
  fi
fi
if [[ -e $WHISPER_DIR || -L $WHISPER_DIR ]]; then
  if ! verify_engine_dir "$WHISPER_DIR" 2>/dev/null; then
    unreadable=$(find "$WHISPER_DIR" ! -type l ! -readable -print -quit 2>/dev/null) || true
    if [[ -n $unreadable ]]; then
      conflict "$unreadable cannot be read, so the engine could not be checked and was left untouched. Give yourself read access to it or move $WHISPER_DIR aside, then run $RERUN again"
    else
      conflict "$WHISPER_DIR exists with unexpected or modified contents and was left untouched. Inspect or move it aside before rerunning $RERUN"
    fi
  fi
fi
if ((!IN_TARGET)); then
  for f in "${PROGRAM_FILES[@]}"; do
    [[ -f "$HERE/$f" ]] || fail "Missing source file in $HERE: $f. $(fresh_copy)"
    check_put_target target "$TARGET/$f" "${FILE_SHA["$HERE/$f"]:-}" < "$HERE/$f" || true
  done
  for f in "${PROGRAM_BINS[@]}"; do
    [[ -f "$HERE/bin/$f" ]] || fail "Missing source file in $HERE: bin/$f. $(fresh_copy)"
    check_put_target target "$TARGET/bin/$f" "${FILE_SHA["$HERE/bin/$f"]:-}" < "$HERE/bin/$f" || true
  done
  [[ -z $THIS_COMMIT ]] || check_put_target target "$TARGET/COMMIT" < <(printf '%s\n' "$THIS_COMMIT") || true
else
  # Not a conflict: it may be the user's own edit, and this run does not write these files.
  if ((${#changed_files[@]})); then
    CHANGED_TODOS=1
    record_stage_open "program files changed, see TODO above"
    hint=$(fresh_copy "${changed_paths[@]}")
    todo "changed since it was installed: $(join_comma "${changed_files[@]}"). Leave it if you edited it yourself. To get the installed version back: ${hint,}"
  fi
fi
for f in "${LAUNCHERS[@]}"; do
  check_put_target launcher "$HOME/.local/bin/$f" "${FILE_SHA["$HERE/bin/$f"]:-}" < "$HERE/bin/$f" || true
done
check_put_target icon "$HOME/.local/share/icons/hicolor/scalable/apps/whisptastic.svg" < "$HERE/whisptastic.svg" || true
check_put_target desktop "$HOME/.local/share/applications/whisptastic.desktop" < <(emit_desktop_entry) || true
if [[ -d "$HOME/.pi/agent" ]]; then
  check_put_target pi_ext "$HOME/.pi/agent/extensions/whisptastic.ts" < <(emit_pi_extension) || true
fi
if [[ -d "$HOME/.omp/agent" ]]; then
  check_put_target omp_ext "$HOME/.omp/agent/extensions/whisptastic.ts" < <(emit_omp_extension) || true
fi
# Shell integration as it stands: on when a startup file carries the block or the fish file is Whisptastic's own.
probe_shell_state
if ((WANT_FISH)); then
  if [[ $SHELL_INT != on ]]; then
    BLOCKED_WRITE_PATHS=() BLOCKED_WRITE_REASONS=() BLOCKED_WRITE_MOVE=()
    check_writable_dir 0 "$FISH_DIR/conf.d"
    for i in "${!BLOCKED_WRITE_PATHS[@]}"; do
      conflict "${BLOCKED_WRITE_PATHS[i]} ${BLOCKED_WRITE_REASONS[i]}, then run $RERUN again"
    done
  fi
  check_put_target fish_conf "$FISH_CONF" < <(emit_fish_conf) || true
fi
if ((CONFLICTS)); then
  if ! ((CHECK)); then
    fail "$CONFLICTS conflict(s) found (see CONFLICT above). Nothing was modified. Resolve them and run $RERUN again."
  fi
elif ((MANIFEST_UNREADABLE)); then
  info "target ownership could not be fully checked"
else
  ok "no target conflicts"
fi
if [[ -e $LEGACY_WHISPER ]]; then
  info "$LEGACY_WHISPER stays untouched"
fi

# In --check mode on a completely fresh account, summarize cleanly instead of listing dozens of uninstalled files.
if ((CHECK && FRESH_INSTALL)); then
  info "Whisptastic is not installed yet (fresh first install)."
  info "Running $APPLY_RERUN will install $PROGRAM_TOTAL program files ($TARGET), build whisper.cpp $WHISPER_TAG ($ENGINE_ROOT), download $REQUIRED_MODEL (~$DEFAULT_MODEL_MB MB), and add ${#LAUNCHERS[@]} launchers in $HOME/.local/bin."
  if [[ -d "$HOME/.pi/agent" ]]; then info "Pi detected: $APPLY_RERUN will install its extension"; else
    info "Pi not found (~/.pi/agent missing); after starting Pi for the first time, run $APPLY_RERUN to install its extension, then /reload in Pi"; fi
  if [[ -d "$HOME/.omp/agent" ]]; then info "OMP detected: $APPLY_RERUN will install its extension"; else
    info "OMP not found (~/.omp/agent missing); after starting OMP for the first time, run $APPLY_RERUN to install its extension, then restart OMP"; fi
  printf '\n'
  if ((CONFLICTS)); then
    printf 'Fresh install blocked by %d conflict(s) (see CONFLICT above). Resolve them, then run %s.\n' "$CONFLICTS" "$RERUN"
  else
    printf 'Not installed yet (fresh first install). System packages are ready; run %s to install.\n' "$APPLY_RERUN"
  fi
  exit 1
fi

fetch_sleep() {  # interruptible backoff so SIGTERM/SIGHUP stops prefetch immediately
  local secs=$1
  if ((BASHPID == $$)); then
    sleep "$secs"
  else
    sleep "$secs" &
    wait $!
  fi
}

fetch_model() {  # fetch_model ID FILE: resumes drops/stalls, retries transient outages, falls back if Range fails
  local id=$1 file=$2 expect=${MODEL_BYTES[$1]} have=0 size rc try=0 transient=0 range_fallback=0 http_code=""
  local -a cmd
  if [[ -f $file && ! -L $file ]]; then
    have=$(stat -c %s -- "$file" 2>/dev/null || echo 0)
    ((have == expect)) && return 0  # put_model checks the completed partial under its lease
    if ((have > expect)); then remove_download "$file" || return 23; have=0; fi
  fi
  while ((try < 5)); do
    try=$((try + 1))
    rc=0
    http_code=
    # -q must come first so ~/.curlrc cannot alter flags or write headers; --max-filesize counts per connection.
    # No limit on the whole time: a slow line may need long, only a line that stands still counts as dropped.
    # Omit curl --retry because curl < 8.17 discards already-downloaded bytes on stall retries; this loop retries instead.
    cmd=(curl -q -sSL --fail --proto '=https' --proto-redir '=https'
      --connect-timeout 15 --speed-limit 1024 --speed-time 30
      -w '%{http_code}' --max-filesize $((expect - have)))
    ((range_fallback)) || cmd+=(-C -)
    cmd+=(-o "$file" "${MODEL_URL[$id]}")
    if ((BASHPID == $$)); then
      ( release_lock_fd; exec "${cmd[@]}" ) > "$file.http" 2>> "$BUILD_LOG" || rc=$?
    else
      # In the job of start_prefetch curl is a job of its own, so that a signal ends it at once.
      "${cmd[@]}" > "$file.http" 2>/dev/null &
      wait $! || rc=$?
    fi
    if [[ -f $file.http ]]; then
      read -r http_code < "$file.http" || true
      remove_download "$file.http" || return 23
    fi
    ((INTERRUPTED)) && return "$rc"
    size=$(stat -c %s -- "$file" 2>/dev/null || echo 0)
    ((size == expect)) && return 0
    # The last failure must leave the file for the next run, including a drop during a byte-zero retry.
    ((try < 5)) || break
    if ((have > 0 && !range_fallback)) && [[ $rc == @(33|63) ]]; then
      remove_download "$file" || return 23
      have=0
      range_fallback=1
      continue
    fi
    if [[ $rc == @(18|28|56|92) ]] && ((size > have && size < expect)); then
      if ((range_fallback)); then
        # Without -C -, curl always fetches from byte 0, so --max-filesize must stay the full size.
        remove_download "$file" || return 23
        have=0
      else
        have=$size
      fi
      transient=0
      continue
    fi
    # Not 28 here: a line that stood still for 30 s without a byte would hold up setup for minutes.
    if { [[ $rc == @(6|7|18|35|52|56|92) ]] || [[ $rc == 22 && $http_code == @(408|429|500|502|503|504) ]]; } \
       && ((transient < 2)); then
      transient=$((transient + 1))
      fetch_sleep "$transient" || return "$rc"
      continue
    fi
    break
  done
  return "$rc"
}

model_intact() {  # model_intact ID FILE: size and SHA256 as in models.json
  [[ -r $2 && $(stat -c %s -- "$2") == "${MODEL_BYTES[$1]}" ]] \
    && [[ $(sha256sum -- "$2" | cut -d' ' -f1) == "${MODEL_SHA[$1]}" ]]
}

put_model() {  # 2: corrupt bytes discarded under lease. 3: busy. 4: a name changed, leave it alone.
  download_file publish "$2" "$3" "${MODEL_BYTES[$1]}" "${MODEL_SHA[$1]}"
}

save_partial() {
  local id=$1 src=$2 dir p size rc busy=0
  [[ -f $src && ! -L $src ]] || return 0
  size=$(stat -c %s -- "$src" 2>/dev/null) || return 3
  if ((size == 0 || size > MODEL_BYTES[$id])); then
    remove_download "$src"
    return
  fi
  for dir in "${PARTIAL_DIRS[@]}"; do
    [[ ! -L ${dir%/*} && ! -L $dir ]] || continue
    mkdir -p -- "$dir" 2>/dev/null || continue
    [[ -w $dir && -x $dir ]] || continue
    p=$dir/$id.part
    [[ ! -L $p && ( ! -e $p || -f $p ) ]] || continue
    download_file move "$src" "$p" && return 0
    rc=$?
    ((rc == 3 || rc == 4)) && busy=1
  done
  ((busy)) && return 3
  return 1
}

# If permissions changed mid-transfer, the download folder itself is the recovery copy. Never put it in TMP_PATHS.
finish_download() {
  local id=$1 file=$2
  download_idle "$file" && download_idle "$file.http" || return 0
  save_partial "$id" "$file" || {
    [[ $? == 3 ]] && return 0
    printf '  Kept %s in %s. Check permissions and free space, then run %s again.\n' "$id" "$(disp "${file%/*}")" "$RERUN" >&2
  }
  remove_download "$file.http" || true
  rmdir -- "${file%/*}" 2>/dev/null || true
}

load_partial() {
  local dest=$2 p
  find_partial "$1" || return 1
  p=$REPLY
  local rc=0
  download_file move "$p" "$dest" || rc=$?
  ((rc != 3)) || return 1  # the partial disappeared or acquired a writer after find_partial
  if ((rc == 4)); then
    ((BASHPID == $$)) || exit 4
    fail "Cannot resume $p because $dest appeared during setup. Inspect it, then run $RERUN again."
  fi
  if ((rc)) || [[ $(stat -c %h -- "$dest" 2>/dev/null) != 1 ]] || ! chmod 600 -- "$dest"; then
    fail "Cannot resume $p. Check its permissions and hard links, then run $RERUN again"
  fi
  rmdir -- "${p%/*}" 2>/dev/null || true
}

drop_partial() {
  local dir
  for dir in "${PARTIAL_DIRS[@]}"; do
    [[ -d $dir && ! -L $dir && -w $dir && ! -L $dir/$1.part ]] || continue
    remove_download "$dir/$1.part" || continue
    rmdir -- "$dir" 2>/dev/null || true
  done
}

# A killed download may be the largest surviving copy. Ignore unrelated files even inside a staging folder.
clear_downloads() {
  local id f dir have size
  local -a left=("$MODELS_DIR"/.download.*)
  [[ -e ${left[0]} || -L ${left[0]} ]] || return 0
  stop_orphaned_downloads
  for dir in "${left[@]}"; do
    [[ -d $dir && ! -L $dir ]] || continue
    for id in "${MODEL_IDS[@]}"; do
      f=$dir/${MODEL_FILE[$id]}
      download_idle "$f" && download_idle "$f.http" || continue
      if [[ -f $f && ! -L $f ]]; then
        have=0
        find_partial "$id" && have=$(stat -c %s -- "$REPLY" 2>/dev/null || echo 0)
        size=$(stat -c %s -- "$f" 2>/dev/null || echo 0)
        if [[ ! -e $MODELS_DIR/${MODEL_FILE[$id]} ]] && ((size > have)); then
          save_partial "$id" "$f" || {
            [[ $? == 3 ]] && continue
            fail "Cannot save $f. Check for other writers, permissions and free space, then run $RERUN again"
          }
        else
          remove_download "$f" || {
            [[ $? == 3 ]] && continue
            fail "Cannot remove $f. Restore permissions and run $RERUN again"
          }
        fi
      fi
      remove_download "$f.http" || true
    done
    rmdir -- "$dir" 2>/dev/null || true
  done
}

prepare_model_storage() {
  local probe rc=0
  mkdir -p -- "$MODELS_DIR"
  # Only a private, closed file distinguishes unavailable leases from a busy download.
  probe=$(mktemp "$MODELS_DIR/.lease.XXXXXX") || fail "Cannot write to $MODELS_DIR. Check permissions and free space, then run $RERUN again"
  TMP_PATHS+=("$probe")
  download_file check "$probe" || rc=$?
  rm -f -- "$probe"
  unset 'TMP_PATHS[-1]'
  ((rc == 0)) || fail "$MODELS_DIR needs Linux read leases to install models safely. Use a local filesystem with leases enabled, then run $RERUN again."
}

# Downloads the default model while the engine builds. The job checks and moves the file itself, so a finished model
# outlives a failed build. save_partial keeps the bytes of a dropped connection for stage 4.
PREFETCH_PID=
start_prefetch() {
  local id=$REQUIRED_MODEL dir="$MODELS_DIR/.download.build.$$"
  local model=${MODEL_FILE[$id]}
  local path="$MODELS_DIR/$model" legacy="$LEGACY_WHISPER/models/$model"
  [[ ! -e $path && ! -L $path ]] || return 0
  if [[ -f $legacy && ! -L $legacy ]] && model_intact "$id" "$legacy"; then return 0; fi
  prepare_model_storage
  clear_downloads
  mkdir -- "$dir" 2>/dev/null || return 0
  PREFETCH_STATE=$(mktemp -d "$ENGINE_ROOT/.staging-$WHISPER_TAG.XXXXXX")
  TMP_PATHS+=("$PREFETCH_STATE")
  PREFETCH_FILE="$dir/$model"
  PREFETCH_TARGET=$path
  (
    [[ -z ${LOCK_FD:-} ]] || exec {LOCK_FD}<&-  # drop lock fd so an orphaned prefetch cannot block reruns after SIGKILL
    # Only the lock holder saves a partial (in stage 4 or cleanup_tmp). An orphan must not race the next run's rename.
    # Ctrl+C reaches no background command, so on_int ends this job with SIGTERM. A closed terminal sends SIGHUP as well.
    trap 'trap "" TERM HUP; [[ -z ${!:-} ]] || { kill $! 2>/dev/null || true; await_end $!; }; exit 1' TERM HUP
    resumed=0
    load_partial "$id" "$PREFETCH_FILE" && resumed=1
    while :; do
      mkdir -- "$PREFETCH_STATE/fetching" || exit 1
      fetch_model "$id" "$PREFETCH_FILE" || exit 1
      rmdir -- "$PREFETCH_STATE/fetching" || exit 1
      if put_model "$id" "$PREFETCH_FILE" "$path"; then
        rmdir -- "$dir" && exit 0
        exit 1
      else
        case $? in 2) ;; 4) exit 4 ;; *) exit 1 ;; esac
      fi
      ((resumed)) || break
      resumed=0
    done
    rmdir -- "$dir" 2>/dev/null || true
    exit 1
  ) >/dev/null 2>&1 &
  PREFETCH_PID=$!
}

clone_engine() {  # clone_engine DEST: retries transient network drops and aborts stalled clones
  local dest=$1 try rc
  for try in 1 2 3; do
    rc=0
    if ((try > 1)); then
      rm -rf -- "$dest" && mkdir -p -- "$dest"
      sleep "$((try - 1))"
    fi
    ( release_lock_fd
      exec git clone -c advice.detachedHead=false -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=30 \
        --quiet --depth 1 --branch "$WHISPER_TAG" \
        https://github.com/ggml-org/whisper.cpp.git "$dest" ) >> "$BUILD_LOG" 2>&1 || rc=$?
    ((rc == 0 || INTERRUPTED)) && return "$rc"
  done
  return "$rc"
}

step
if verify_engine_dir "$WHISPER_DIR" 2>/dev/null; then
  # interrupted earlier GPU build, stamp write, or engine link switch
  ((CHECK)) || rm -rf -- "$WHISPER_DIR"/.build-vulkan.tmp.* "$WHISPER_DIR"/.whisptastic-build.tmp.* "$ENGINE_ROOT"/.current.tmp.*
  ok "whisper.cpp $WHISPER_TAG verified (commit ${WHISPER_COMMIT:0:12})"
  if [[ ! -L $ENGINE_CURRENT || $(readlink -- "$ENGINE_CURRENT") != "$ENGINE_NAME" ]]; then
    if ((CHECK)); then
      todo "engine current link does not point to $ENGINE_NAME"
      STAGE_FIRST_OPEN[STAGE_INDEX]="switch engine link"
    else
      switch_engine_current
      ok "switched $ENGINE_CURRENT -> $ENGINE_NAME"
    fi
  else
    ok "CPU build active ($ENGINE_CURRENT)"
  fi
  if engine_has_verified_vulkan "$WHISPER_DIR"; then
    ok "GPU build (Vulkan) active"
  elif ((! VULKAN_DEPS)); then
    detail "No Vulkan build, Whisptastic runs on the CPU"
  elif ((CHECK)); then
    todo "GPU build (Vulkan) missing (dependencies are there)"
    [[ -z ${STAGE_FIRST_OPEN[STAGE_INDEX]:-} ]] && STAGE_FIRST_OPEN[STAGE_INDEX]="build GPU (Vulkan)"
  else
    vstage=$(mktemp -d "$WHISPER_DIR/.build-vulkan.tmp.XXXXXX")
    TMP_PATHS+=("$vstage")
    long_step_begin "GPU build (Vulkan)" log "" 0 "GPU build (Vulkan) started"
    run_logged cmake -S "$WHISPER_DIR" -B "$vstage" -DGGML_VULKAN=ON -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF \
      || fail "GPU build (Vulkan) configure failed (see $BUILD_LOG). Fix what it shows, such as a missing package or a full disk, then run $RERUN again"
    run_logged cmake --build "$vstage" --target whisper-cli parakeet-cli -j "$(nproc)" \
      || fail "GPU build (Vulkan) failed (see $BUILD_LOG). Fix what it shows, such as a missing package or a full disk, then run $RERUN again"
    for f in "${ENGINE_VULKAN_FILES[@]}"; do
      rel=${f#build-vulkan/}
      [[ -f "$vstage/$rel" ]] || fail "Vulkan build incomplete: missing $rel (see $BUILD_LOG). Run $RERUN again; if it happens again, report it on GitHub"
    done
    SWITCHED_ANY=1
    rm -rf -- "$WHISPER_DIR/build-vulkan"
    mv -- "$vstage" "$WHISPER_DIR/build-vulkan"
    write_engine_stamp "$WHISPER_DIR"
    long_step_done "GPU build (Vulkan) done"
  fi
elif ((CHECK)); then
  if ((! CONFLICTS)); then
    if ((VULKAN_DEPS)); then
      todo "whisper.cpp $WHISPER_TAG not built yet (CPU + GPU, several minutes)"
    else
      todo "whisper.cpp $WHISPER_TAG not built yet (CPU, several minutes)"
    fi
    STAGE_FIRST_OPEN[STAGE_INDEX]="build whisper.cpp $WHISPER_TAG"
  fi
else
  mkdir -p -- "$ENGINE_ROOT"
  rm -rf -- "$ENGINE_ROOT"/.staging-"$WHISPER_TAG".*  # interrupted earlier build attempts
  stage=$(mktemp -d "$ENGINE_ROOT/.staging-$WHISPER_TAG.XXXXXX")
  TMP_PATHS+=("$stage")
  long_step_begin "Source download" spin "" 0 ""
  clone_engine "$stage" \
    || { run_logged false || true; fail "whisper.cpp $WHISPER_TAG clone failed (see $BUILD_LOG). Check your connection to github.com, then run $RERUN again"; }
  tag=$(git -C "$stage" describe --tags 2>/dev/null || echo unknown)
  commit=$(git -C "$stage" rev-parse 'HEAD^{commit}' 2>/dev/null || echo unknown)
  if [[ $commit != "$WHISPER_COMMIT" ]]; then
    fail "whisper.cpp tag $WHISPER_TAG resolved to $tag ($commit), expected $WHISPER_COMMIT. Stopping before building. Run $RERUN again; if it happens again, report it on GitHub under Security > Report a vulnerability."
  fi
  status=$(git -C "$stage" status --porcelain 2>/dev/null || echo dirty)
  [[ -z $status ]] || fail "Fresh whisper.cpp checkout is not clean. Stopping before building. Run $RERUN again; if it happens again, report it on GitHub."
  long_step_done "source $tag downloaded, commit ${WHISPER_COMMIT:0:12} verified" 0
  start_prefetch
  long_step_begin "CPU build" log "" 0 "CPU build started"
  run_logged cmake -S "$stage" -B "$stage/build" -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF \
    || fail "CPU configure failed (see $BUILD_LOG). Fix what it shows, such as a missing package or a full disk, then run $RERUN again"
  run_logged cmake --build "$stage/build" --target whisper-cli parakeet-cli -j "$(nproc)" \
    || fail "CPU build failed (see $BUILD_LOG). Fix what it shows, such as a missing package or a full disk, then run $RERUN again"
  for f in "${ENGINE_CPU_FILES[@]}"; do
    [[ -f "$stage/$f" ]] || fail "CPU build incomplete: missing $f (see $BUILD_LOG). Run $RERUN again; if it happens again, report it on GitHub"
  done
  long_step_done "CPU build done"
  if ((VULKAN_DEPS)); then
    long_step_begin "GPU build (Vulkan)" log "" 0 "GPU build (Vulkan) started"
    run_logged cmake -S "$stage" -B "$stage/build-vulkan" -DGGML_VULKAN=ON -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF \
      || fail "GPU build (Vulkan) configure failed (see $BUILD_LOG). Fix what it shows, such as a missing package or a full disk, then run $RERUN again"
    run_logged cmake --build "$stage/build-vulkan" --target whisper-cli parakeet-cli -j "$(nproc)" \
      || fail "GPU build (Vulkan) failed (see $BUILD_LOG). Fix what it shows, such as a missing package or a full disk, then run $RERUN again"
    for f in "${ENGINE_VULKAN_FILES[@]}"; do
      [[ -f "$stage/$f" ]] || fail "Vulkan build incomplete: missing $f (see $BUILD_LOG). Run $RERUN again; if it happens again, report it on GitHub"
    done
    long_step_done "GPU build (Vulkan) done"
  else
    detail "No Vulkan build, Whisptastic runs on the CPU"
  fi
  write_engine_stamp "$stage"
  verify_engine_dir "$stage" || fail "Engine build verification failed; previous installation left untouched. Check for a full disk, then run $RERUN again."
  mv -- "$stage" "$WHISPER_DIR"
  switch_engine_current
  ok "switched $ENGINE_CURRENT -> $ENGINE_NAME"
fi

step
if [[ -n $PREFETCH_PID ]]; then
  if [[ -n $(jobs -pr) ]]; then
    long_step_begin "Downloading $REQUIRED_MODEL" file "$PREFETCH_FILE" "${MODEL_BYTES[$REQUIRED_MODEL]}" \
      "$REQUIRED_MODEL: still downloading"
  fi
  wait_prefetch
  stop_progress_printer
  CURRENT_SUBSTEP=
  ((LIVE_PROGRESS)) && printf '\r\033[K'
  if ((prefetch_rc == 4)); then
    fail "$REQUIRED_MODEL: a model path changed during setup. Inspect $MODELS_DIR, then run $RERUN again."
  elif ((prefetch_rc == 0)); then SWITCHED_ANY=1
  else info "$REQUIRED_MODEL: background download failed, trying again"; fi
fi
opt_legacy=()
opt_missing=()
((CHECK)) || clear_downloads
PREFETCH_FILE=
for id in "${MODEL_IDS[@]}"; do
  model=${MODEL_FILE[$id]}
  path="$MODELS_DIR/$model"
  legacy_path="$LEGACY_WHISPER/models/$model"
  wanted=0
  [[ $id == "$REQUIRED_MODEL" ]] && wanted=1
  for w in "${WANTED[@]+"${WANTED[@]}"}"; do [[ $w == "$id" ]] && wanted=1; done
  if [[ -f "$path" && ! -L "$path" ]]; then
    [[ -r $path ]] || fail "$id: $path cannot be read. Give yourself read access to it, then run $RERUN again"
    if model_intact "$id" "$path"; then
      ok "$id (SHA256 verified)"
      ((CHECK)) || drop_partial "$id"
    else
      fail "$id: checksum or size wrong in $path. Do not use the file; inspect or remove it and rerun $RERUN"
    fi
  elif [[ -L "$path" ]]; then
    fail "$path is a symlink; refusing to overwrite or use it. Remove the link, then run $RERUN again"
  elif [[ -e "$path" ]]; then
    fail "$path exists and is not a regular file; refusing to overwrite or use it. Move or remove it yourself, then run $RERUN again"
  elif [[ -f "$legacy_path" && ! -L "$legacy_path" ]] && model_intact "$id" "$legacy_path"; then
    if ((CHECK)); then
      if ((wanted)); then
        todo "$id: copy verified file from $LEGACY_WHISPER"
        ((STAGE_TODOS[STAGE_INDEX] == 1)) && STAGE_FIRST_OPEN[STAGE_INDEX]="copy $id"
      else
        opt_legacy+=("$id")
      fi
    else
      prepare_model_storage
      dir=$(mktemp -d "$MODELS_DIR/.download.XXXXXX")
      ACTIVE_DOWNLOAD_ID=$id
      ACTIVE_DOWNLOAD_FILE="$dir/$model"
      model_mb=$(((MODEL_BYTES[$id] + 500000) / 1000000))
      long_step_begin "Copying $id" file "$dir/$model" "${MODEL_BYTES[$id]}" \
        "$id: copying ${model_mb} MB from $LEGACY_WHISPER"
      run_logged cp -- "$legacy_path" "$dir/$model" \
        || { remove_download "$dir/$model" || true; fail "$id: copy from $legacy_path failed (see $BUILD_LOG). Check the free disk space, then run $RERUN again"; }
      put_model "$id" "$dir/$model" "$path" || {
        [[ $? != 4 ]] || ACTIVE_DOWNLOAD_FILE=
        fail "$id: cannot install the copy from $legacy_path. Check for other writers, permissions and free space, then run $RERUN again"
      }
      ACTIVE_DOWNLOAD_ID=
      ACTIVE_DOWNLOAD_FILE=
      drop_partial "$id"
      SWITCHED_ANY=1
      rmdir -- "$dir"
      long_step_done "$id copied and verified (original kept)"
    fi
  elif ((!wanted)); then
    opt_missing+=("$id")
  elif ((CHECK)); then
    model_mb=$(((MODEL_BYTES[$id] + 500000) / 1000000))
    todo "$id missing (~${model_mb} MB download on install)"
    ((STAGE_TODOS[STAGE_INDEX] == 1)) && STAGE_FIRST_OPEN[STAGE_INDEX]="download $id"
  else
    # Untrusted download: own empty directory on the same file system (so the final mv is atomic), size and
    # SHA256 verified before the file appears under its real name.
    prepare_model_storage
    dir=$(mktemp -d "$MODELS_DIR/.download.XXXXXX")
    resumed=0
    load_partial "$id" "$dir/$model" && resumed=1
    # Until resume finishes the name might belong to someone else. A moved partial is recoverable in the staging folder.
    ACTIVE_DOWNLOAD_ID=$id
    ACTIVE_DOWNLOAD_FILE="$dir/$model"
    model_mb=$(((MODEL_BYTES[$id] + 500000) / 1000000))
    long_step_begin "Downloading $id" file "$dir/$model" "${MODEL_BYTES[$id]}" \
      "$id: downloading ~${model_mb} MB"
    while :; do
      if ! fetch_model "$id" "$dir/$model"; then
        run_logged false || true  # shows the end of the log
        fail "$id: download failed (see $BUILD_LOG). Check your internet connection, then run $RERUN again."
      fi
      put_model "$id" "$dir/$model" "$path" && break
      rc=$?
      ((rc != 4)) || ACTIVE_DOWNLOAD_FILE=
      ((rc == 2)) || fail "$id: cannot install the model. Check for other writers, permissions and free space, then run $RERUN again."
      if ((!resumed)); then
        drop_partial "$id"
        fail "$id: size or checksum wrong, download discarded. Run $RERUN again; if it happens again, report it on GitHub."
      fi
      resumed=0  # retry a corrupt saved prefix only once, from byte zero
    done
    ACTIVE_DOWNLOAD_ID=
    ACTIVE_DOWNLOAD_FILE=
    drop_partial "$id"
    SWITCHED_ANY=1; rmdir -- "$dir"
    long_step_done "$id downloaded and verified"
  fi
done
if ((${#opt_legacy[@]})); then
  detail "also in $LEGACY_WHISPER: $(join_comma "${opt_legacy[@]}")"
fi
if ((${#opt_missing[@]})); then
  detail "not installed: $(join_comma "${opt_missing[@]}") (--model <id>)"
fi

# The opening check needs the window lock, and a window still dictating would go on with the old program. A window whose
# text is finished has given the lock up: the update goes ahead, and that preview runs the old program until it closes.
window_is_open() { "${OWN_PYTHON[@]}" -Es "$HERE/opencheck.py" running 2>/dev/null; }
if ((! CHECK)) && window_is_open; then
  if [[ -t 0 && -t 1 ]]; then
    printf '\n'
    while window_is_open; do
      read -r -p "Whisptastic is open. Close its window, then press $(key_block Enter): " _ || break
    done
  fi
  window_is_open && fail "Whisptastic is open. Close its window and run $RERUN again. Nothing was switched over."
fi
# A first install has nothing to go back to: its files stay, and it says that it is not working.
if ((! CHECK && ! FRESH_INSTALL)); then arm_restore; fi

step
if ((!IN_TARGET)); then
  put_group_begin "$TARGET"
  for f in "${PROGRAM_FILES[@]}"; do
    mode=600; [[ $f == *-editor || $f == right-ctrl-service || $f == install.sh ]] && mode=700
    put target "$mode" "$TARGET/$f" "${FILE_SHA["$HERE/$f"]:-}" < "$HERE/$f"
  done
  for f in "${PROGRAM_BINS[@]}"; do put target 700 "$TARGET/bin/$f" "${FILE_SHA["$HERE/bin/$f"]:-}" < "$HERE/bin/$f"; done
  [[ -z $THIS_COMMIT ]] || put target 600 "$TARGET/COMMIT" < <(printf '%s\n' "$THIS_COMMIT")
  put_group_end
  p_changed=${#PUT_GROUP_CHANGED[@]}
  p_same=${#PUT_GROUP_SAME[@]}
  p_total=$((p_changed + p_same))
  if ((CHECK)); then
    if ((p_changed > 0)); then
      collapse_stage_files "${PUT_GROUP_CHANGED[@]}"
      todo_group "$p_changed" "update $p_changed of $p_total files" \
        "$p_changed of $p_total to update:" "${COLLAPSED_ITEMS[@]}"
      ((p_same > 0)) && ok "$p_same up to date"
    else
      ok "all $p_total files up to date"
    fi
  else
    if ((p_changed > 0 && p_same > 0)); then
      ok "$p_changed updated, $p_same unchanged"
    elif ((p_changed > 0)); then
      ok "$p_changed installed"
    else
      ok "all $p_total unchanged"
    fi
  fi
  old_tests=0
  for f in "${OLD_TEST_FILES[@]}"; do
    [[ -e $TARGET/$f || -L $TARGET/$f ]] || continue
    if ! manifest_matches "$TARGET/$f"; then
      info "kept $TARGET/$f (not recognized as an installed test file)"
      continue
    fi
    old_tests=$((old_tests + 1))
    ((CHECK)) && continue
    drop "$TARGET/$f"
    unset "MANIFEST_MAP[$TARGET/$f]"
    MANIFEST_DIRTY=1
  done
  if ((old_tests && CHECK)); then todo "$old_tests old test files (removed on install)"
  elif ((old_tests)); then
    for d in tests/fixtures/v1.4.0 tests/fixtures/v1.13.2 tests/fixtures tests; do
      rmdir -- "$TARGET/$d" 2>/dev/null || true
    done
    ok "$old_tests old test files removed"
  fi
else
  ok "already running from $TARGET"
fi
compile_modules
if ! ((CHECK)); then  # sounds/ and LICENSES/ are created by put with the umask
  for d in "$TARGET" "$TARGET/sounds" "$TARGET/LICENSES" "$TARGET/icons" "$TARGET/bin"; do
    [[ -d $d && ! -L $d ]] && chmod 700 -- "$d"
  done
fi

step
put_group_begin "$HOME/.local/bin"
for f in "${LAUNCHERS[@]}"; do
  put launcher 755 "$HOME/.local/bin/$f" "${FILE_SHA["$HERE/bin/$f"]:-}" < "$HERE/bin/$f"
done
put_group_end
l_changed=("${PUT_GROUP_CHANGED[@]+"${PUT_GROUP_CHANGED[@]}"}")
l_same_n=${#PUT_GROUP_SAME[@]}
l_changed_n=${#l_changed[@]}
l_total=$((l_changed_n + l_same_n))

PUT_GROUP_ACTIVE=2
put icon 644 "$HOME/.local/share/icons/hicolor/scalable/apps/whisptastic.svg" < "$HERE/whisptastic.svg"
icon_state=$PUT_LAST_STATE
put desktop 644 "$HOME/.local/share/applications/whisptastic.desktop" < <(emit_desktop_entry)
desk_state=$PUT_LAST_STATE
PUT_GROUP_ACTIVE=0

s6_icon_menu_open=0
_l_changed_word="launchers"; ((l_changed_n == 1)) && _l_changed_word="launcher"
_l_same_word="launchers"; ((l_same_n == 1)) && _l_same_word="launcher"
if ((CHECK)); then
  if ((l_changed_n == 1)); then
    todo_group 1 "update ${l_changed[0]}" "1 launcher to update:" "${l_changed[@]}"
    ((l_same_n > 0)) && ok "$l_same_n $_l_same_word up to date"
  elif ((l_changed_n > 1)); then
    todo_group "$l_changed_n" "update $l_changed_n launchers" "$l_changed_n launchers to update:" "${l_changed[@]}"
    ((l_same_n > 0)) && ok "$l_same_n $_l_same_word up to date"
  else
    ok "all $l_total launchers up to date"
  fi
  if [[ $icon_state == same && $desk_state == same ]]; then
    ok "icon and menu entry"
  else
    [[ $icon_state == todo ]] && { todo "icon to update"; s6_icon_menu_open=$((s6_icon_menu_open + 1)); }
    [[ $desk_state == todo ]] && { todo "menu entry to update"; s6_icon_menu_open=$((s6_icon_menu_open + 1)); }
    [[ $icon_state == same ]] && ok "icon up to date"
    [[ $desk_state == same ]] && ok "menu entry up to date"
  fi
else
  if ((l_changed_n > 0)) && [[ $icon_state == same && $desk_state == same ]]; then
    if ((l_same_n > 0)); then
      ok "$l_changed_n $_l_changed_word updated, $l_same_n unchanged, icon and menu entry unchanged"
    else
      ok "$l_changed_n $_l_changed_word updated, icon and menu entry unchanged"
    fi
  elif ((l_changed_n == 0)) && [[ $icon_state == same && $desk_state == same ]]; then
    ok "all $l_total launchers, icon and menu entry unchanged"
  else
    if ((l_changed_n > 0 && l_same_n > 0)); then
      ok "$l_changed_n $_l_changed_word updated, $l_same_n unchanged"
    elif ((l_changed_n > 0)); then
      ok "$l_changed_n $_l_changed_word installed"
    else
      ok "all $l_total launchers unchanged"
    fi
    if [[ $icon_state == written && $desk_state == written ]]; then
      ok "icon and menu entry written"
    elif [[ $icon_state == written ]]; then
      ok "icon updated, menu entry unchanged"
    elif [[ $desk_state == written ]]; then
      ok "menu entry updated, icon unchanged"
    else
      ok "icon and menu entry unchanged"
    fi
  fi
fi

s6_before_legacy=${STAGE_TODOS[STAGE_INDEX]:-0}

# Icons of 1.4.0 that moved to icons/ under new names: removed only if proven Whisptastic's own.
for old in "$TARGET/whisptastic-pill-symbolic.svg" "$TARGET/whisptastic-studio-symbolic.svg"; do
  [[ -e $old || -L $old ]] || continue
  if ! is_known_old_symbolic_icon "$old"; then
    info "kept $old (not recognized as an old Whisptastic icon)"
    continue
  fi
  if ((CHECK)); then todo "Old icon $old (removed on install)"; else drop "$old"; ok "$old removed"; fi
done

# Entries of the earlier name VOX: removed only if proven to be Whisptastic's own.
old="$HOME/.local/share/applications/herdr-voice.desktop"
if [[ -e $old || -L $old ]]; then
  if is_known_herdr_desktop "$old"; then
    if ((CHECK)); then todo "Old VOX entry $old (removed on install)"; else drop "$old"; ok "$old removed"; fi
  else
    info "kept $old (not recognized as a Whisptastic desktop entry)"
  fi
fi
old="$HOME/.local/share/icons/hicolor/scalable/apps/vox.svg"
if [[ -e $old || -L $old ]]; then
  if [[ -f $old && ! -L $old ]] && { manifest_matches "$old" || is_known_svg_hash "$(file_sha256 "$old")"; }; then
    if ((CHECK)); then todo "Old VOX icon $old (removed on install)"; else drop "$old"; ok "$old removed"; fi
  else
    info "kept $old (not recognized as a Whisptastic icon)"
  fi
fi

# Hashes are tied to both path and bytes from tagged releases before 1.7.0.
is_known_pre17_file() {
  local rel=$1 path=$2
  [[ -f $path && ! -L $path ]] || return 1
  case "$rel:$(file_sha256 "$path")" in
    CHANGELOG.md:024b3805a3d66789fa97af791f9ccddabf5ec151dc83be92b5eccec3f2c91a2c) return 0 ;;
    CHANGELOG.md:0d78ffd5e3b7866d86d0f91b5e84fd08f2634bc8be3a48d0e1b9b9993db5d0a9) return 0 ;;
    CHANGELOG.md:247ab23b67c42bece088770399502e93bea48271713466e1925d383bed73f75c) return 0 ;;
    CHANGELOG.md:32197a0717a3c16c09eb7a75a1d1be021fcd72de2d1ad0104c52f22f9df89317) return 0 ;;
    CHANGELOG.md:486fca899358640e51dce09ae7a27a85572d4e4a2068379cc08aec471770458c) return 0 ;;
    CHANGELOG.md:63f5395d7d8fe44efda4a12261ac07633e1a3393da3c3e4ad6385c0e68b015ec) return 0 ;;
    CHANGELOG.md:7db2db416175a0c9fe89353c695e3ad56402fb5c8e5de05b0e9f1c786d02f6af) return 0 ;;
    CHANGELOG.md:939d44913f6a80f83c184e3273176757eeee2bd5bbb5a00e94cce2e331e59469) return 0 ;;
    CHANGELOG.md:a1801b1cac1cac386647f1280f9923f25e003757af26fa698a157e16bf690a3b) return 0 ;;
    CHANGELOG.md:bb6bb9480a0cd7568e80c5762f580a56766a1d195738dbb1f8526bf144161a5b) return 0 ;;
    CHANGELOG.md:bf7100f1a2b214abf1f7aa6d119aa138290ccd04f7c237cfb76cce246dd911dc) return 0 ;;
    CHANGELOG.md:fa02260ad480a184fa0006bc1243615bda812e7d6f45134497260aadb162df21) return 0 ;;
    LICENSE:508e9dfff8c9ae173151add5be33d8aee1ba5d1742e4b2f4a5461c4bbc8fb3d7) return 0 ;;
    MODELLE.md:46695127e68f588a57987c963eb9fd6e3ce61126aae6db16860e383d3866c11b) return 0 ;;
    MODELLE.md:7c3d2cd9a827e4720e8c04dd658326e783c8bede844a80a2e22d63e3c40ec6dc) return 0 ;;
    MODELS.md:17b76e8134f51302c64bce561171037b866acad007fe8204c1bed58932634bd2) return 0 ;;
    README.de.md:ace073b13c19446f21ef872b4a9868a0a5723169483f749ccd44a1b60774ca38) return 0 ;;
    README.md:114d78268e79356be80301404d992023c0abca08fe0021eb6684da8ec2134a5a) return 0 ;;
    README.md:39d0ae5eb2cab10974643e8f576fe78cd401e60462e224e14324f064ecb45a22) return 0 ;;
    README.md:3fa6ef182825222261c359a74824684815dac504da81852ba8e3b1e27a63081a) return 0 ;;
    README.md:5ed4d78fd92457708f9763c15f5936d4f101fccd3504a2d0461ae3ca12d88f56) return 0 ;;
    README.md:725f832a1888962eade149e8283ec7846d867cbdc571a500ea9579ab25caa2cc) return 0 ;;
    README.md:9460230723f16a555d29b47be288cfbd9293452748851973f40fa58e2a23f5e3) return 0 ;;
    README.md:c77499c4822ad2327453786008b357265297302ef9d50253cd69fc94c2797827) return 0 ;;
    README.md:cec0f92f86674b131e3e7836b38e81d4a1dd4342b4d575f390022d85323350dc) return 0 ;;
    README.md:d2cf9ec39964b4e7368bf676b897bbb68af4664ebd617384ffe9e2376c4e0e4b) return 0 ;;
    SECURITY.md:3619a4e51e297649ddd0e26d7f11d7131d64293638da2e0285c3aaa198483043) return 0 ;;
    THIRD_PARTY.md:63e9f1eff084743a7687f9237e2118c17bd1f7f5aeaa91f02813e57293b1d0a7) return 0 ;;
    VERSION:10e2e117b01523891ca271a615ae36e9d5e52348fd7d642f66727602c1b8dcbe) return 0 ;;
    VERSION:1575e1af4a95f12f70b4ee6a6adce8160953d93ea17dc2611b90883ccc3ad3b8) return 0 ;;
    VERSION:1e5b51cde515396a9fa762909cf8ca6584ccc564b325d2eebeea76175fe95c4d) return 0 ;;
    VERSION:44e161e4495cac2cf7858043e9e6418e9579f0ddcfae826f9a372622968ce066) return 0 ;;
    VERSION:59854984853104df5c353e2f681a15fc7924742f9a2e468c29af248dce45ce03) return 0 ;;
    VERSION:6430a242e9486093ef6f71d9086d48f61ba102f0d2fb0f5b95334c6007a46db3) return 0 ;;
    VERSION:64d23f858ef51b0f996e4966d4e27c0371b437e2d2787890b1f7ad22d4ec5663) return 0 ;;
    VERSION:78b591400c56b7b67b8cb3b2b8a8e65e9093897f02ce0878e6b5405c68620fa7) return 0 ;;
    VERSION:a2d5e268fe70979caccd895156b3d33bd61a3cc7e660ab7a5b07066849b3e248) return 0 ;;
    VERSION:acb57a7135b2d7d6e665f67f056e21353023b93835f54def1ae523bf76f1bfb3) return 0 ;;
    VERSION:cb1d9a30bc4ab8a397f39b7d786bb82aca0b816077eefc35d7c822017d75f6a5) return 0 ;;
    VERSION:cc52f678848b814373757b460383bf61960e4943c203735adde0a350b3e50989) return 0 ;;
    backend.py:271261d529be9bd35466a6f03e1f593d5e7762f0491af51ffc03af1b40e8fd2a) return 0 ;;
    backend.py:4068b8a9710117e8b093070e6aea613e3dddc80d242561a8da6c4c1184e76d10) return 0 ;;
    backend.py:6bc3e7ad1a8e047e5c54255ff9c91643f8b4d1c094b8bc4b114ae00261776812) return 0 ;;
    backend.py:91035a659947492327326fbb8a216ff54cbf09236cd7e756594c1d7e01284450) return 0 ;;
    backend.py:986d246c3b92e551450a9b93dfc777b7aa9a2cb877359b1645f1d0879ed5c469) return 0 ;;
    backend.py:9b4e0dcf559e37003047cf74e64e94806bb9b8439764c3fe14a0b8c3ad4b6a2d) return 0 ;;
    backend.py:f2c966e71a999bed8368c22f22ac5029fd9e8f05d3b7ee39f6ac4c7d2d217460) return 0 ;;
    backend.py:f48d27bb3b4bda61d0384830c02ecc3a610f1ff79056068699f5a7db67510c09) return 0 ;;
    bin/claude-voice:1b1618db0d7866f5b64d7e4ecef03888d9975aaf1e0290bd8c406fa967dd4e18) return 0 ;;
    bin/herdr-voice:0fa68eaf10418a10308a193d343bacb1aed0ef85e459a855fcf46955d2db4860) return 0 ;;
    claude-editor:30cc589256b56b998f54e1c9dbd20a6f94590973f5d82395c3516ed7d738395f) return 0 ;;
    claude-editor:e324d17a80ce39543befb2e2d0e1a494e277792009d4adab7ace529c41980e77) return 0 ;;
    harness.mjs:0cec36a6597bdb55fa2b781e66859f252cb3ab6854cb83e3c0bf692932b17c44) return 0 ;;
    i18n.py:0fd744ec9a3ef9027f2d94d4e04498ad01324e9156d64f22fa2fbe27b18cccf4) return 0 ;;
    i18n.py:455eb6454a9d1e8a77a9aaa2b811360bf4f66ff20f6621e5b723705cd76bce5f) return 0 ;;
    i18n.py:45703d44648450ba6b1430c20420f2bfdfb9eb777c1079675f2dbbb6004e0869) return 0 ;;
    i18n.py:5533977ace11c8e9197d10aaf8e556e45c3dfa5c3cd890702940e3375dace0f3) return 0 ;;
    i18n.py:91ee39c9a38760652d8c9b2f7db643046357700dc1c056733072f931783dc516) return 0 ;;
    i18n.py:ab0a4b3f38f5e9ad74b71fd4c053136d7cf22fb8a1fced6e9d4fa74c3e26412c) return 0 ;;
    i18n.py:dbd8c719ca52a286ed78749f1aef5305026edd50b567c6a3d48affe91ecd4d2e) return 0 ;;
    i18n.py:df145a8776fbee4230730ee9e0882c94f4d42f2f2cf9845362eb16fbf0832de6) return 0 ;;
    icons/whisptastic-expand-symbolic.svg:893bd80333b20653ad7de1caeee39490ed95160f33136287fa31b8e6e74b58df) return 0 ;;
    icons/whisptastic-mini-symbolic.svg:e9568724f1d4df04de91881379c1b4a79e9256805722284ca236cd4b423e4739) return 0 ;;
    install.sh:8009f3c7f56256605d66e519122390b1b3aebd694c320ff005a4ddf996661668) return 0 ;;
    install.sh:8959c8cb7d4ac8fa0922349d5039e91a9e71f9a8c823e940a6de812298a15d57) return 0 ;;
    install.sh:9e78803223a9995bcf9653a7827bac0801ba8fe1b5de92ae04d1d501da47eb6d) return 0 ;;
    install.sh:adae9eb1193740a08ec4ffdb169d2840b50cff5cc42c1b7bf86b062507ca3476) return 0 ;;
    install.sh:bcfed3ada1370920f1200eb86e95e4f69f26f25bbb90bb7238c6b61cba1e7a03) return 0 ;;
    install.sh:cb5ec2e50f3dd4b8ada2bc0ef7c25393a759d5327eb73c9f908bf4e90b183e9c) return 0 ;;
    install.sh:d5ce5db7467d60822818bcc2e40b5a46d6ad28d14c922c9401514c748d2ddb50) return 0 ;;
    models.json:3ee09066c36cba107442bc767b50d744bd101f04e0ac247077dc4bedb75993f2) return 0 ;;
    models.json:8462e6131871bbfd06674991f042d7d431d34ef725258c5190c0e3404c8c1fb7) return 0 ;;
    settings_window.py:022f4114ada9b132528944df80f5d1bb812f334d6d81bf6f375886b5e950c898) return 0 ;;
    settings_window.py:169d9ff1dd871bb18c109b96af34a272b0608077c270885a84bd3b6f6c7e2a94) return 0 ;;
    settings_window.py:1af87ee9c9cff16b0e981258e63fb455a9ef44be87225baad98c839929b0f71f) return 0 ;;
    settings_window.py:2ae849d7f8a86a7070b696cdab17941443957afe78f3c4538eca224c36f31fd3) return 0 ;;
    settings_window.py:39c55bbbf9bcd6f1e8b5acb2e6d3deb22997d46b4daa7f3cab59ca23758570e0) return 0 ;;
    settings_window.py:59c27a36b08637a2269890ed6150bf53169ea500d9787cb706df8c639f809e59) return 0 ;;
    settings_window.py:9c6b87b67b873e205d58b99be3838825cdcb600caf764d63a95fa5492bca25ca) return 0 ;;
    settings_window.py:bc5972ec6eb8eac624a2d7a883a9b5dee0dfdefa51bf6380d42530134a456e29) return 0 ;;
    settings_window.py:d7cd7841ee052fb10dee9e690ac21c76395a579d36a6128a0ea76834826a1680) return 0 ;;
    settings_window.py:ed93d6899bf523d7eb3c7f149fd1415ca95fe6e7946d52daf8463dee8b1dfc2e) return 0 ;;
    test_voice.py:16d67534c64a31ce5708aeefbd1fe10d2b98d54770118d73925f44d42316b16b) return 0 ;;
    test_voice.py:277f27835b7dc28754d8370999ff95c7fe8444b795591fc50ac288b8404ba307) return 0 ;;
    test_voice.py:561dc222a15e671ed540f0abf036adc18f5ebe82dc5665a3d351f4c75e96f8c1) return 0 ;;
    test_voice.py:5aed53e10cb1cd93e8ef1dd94316f67ffee61d4b11b3f6c63fe1491c1ead5150) return 0 ;;
    test_voice.py:8460f4b49cd746e0f8c2a6b42930cccd8d78cc992ec1b837b4f0dc416105d013) return 0 ;;
    test_voice.py:a64af7852cba2f6bccb0fa8f480c56486deed3046921e172b62a57b8ae9d424c) return 0 ;;
    test_voice.py:ae77dd5c179fcd88ed64772f358cd1edd08b4178969da2d9d1975e2c0a972ccd) return 0 ;;
    test_voice.py:ba5dc12642a4af2b439bf70c645812afa2569f0eac14c114395f266f1f36ba78) return 0 ;;
    test_voice.py:c05d2335c470086fc65631f4f0ba1603ee703f5638fff390939dc56b199a9127) return 0 ;;
    test_voice.py:c0fb9ce238e7f40aa939170c8d96a0fe4d80849ea16c3471db81eef4d16b4868) return 0 ;;
    test_voice.py:f8d0b3c18093b87473c695e0d7e40c8ab2da6350536be608d004ae8b7b006d4d) return 0 ;;
    test_voice.py:fd270d937b4b13581c84956464fa7df394dc1ed0fa6d09c940c3d66d99b2d930) return 0 ;;
    voice.css:25a66726575a58488f1cebd913964e6cc44678f566d1eeb12fdf9af144fe62d2) return 0 ;;
    voice.css:43a816cc308c77920d62fb9520ca5d2ab85f682c18054a3dc0fa4ea87b1b71e6) return 0 ;;
    voice.css:552b21bd36fd1a0754242b35378d6759728f248d1f8ca2768de70dba98b443d9) return 0 ;;
    voice.css:645559d2bd1a14e497f5808ca8b5acb722f11fc4bde0d87a3bee28d3944715ae) return 0 ;;
    voice.css:e40304eb3f7ecb7b6a10074311760089c0b67eaebc5b02cb5dab4ac08e026f22) return 0 ;;
    voice.css:ef13f004500d65fea81e342e4a5ad66f8ffc64782c88482f48a74749dbe2ae0b) return 0 ;;
    voice.py:235cff0bf07b39f4b01e9893b56b67df6df9407e587cb95780de3891c4cacd57) return 0 ;;
    voice.py:2787c069f5cc9a21cf4c15b2fb79c71da52595a76914863ac0d9f22367658fcb) return 0 ;;
    voice.py:68182a7c557c6fa06dd39c53dee82d11a9d61c456c6255c83cf3b0c7d0d39426) return 0 ;;
    voice.py:790c6bde86cf0654280d0b40c584b36aec178a2f427aa9b7fdab78410fcfd1dd) return 0 ;;
    voice.py:8169cf8941987e520b520bcfb6e5cbae75a93f8def74e5765b21c2f0f43f5106) return 0 ;;
    voice.py:a90d6026711a8636e4207478eec6cc39c8a555a8a4ecd47502d0e97aa1b9d3bf) return 0 ;;
    voice.py:bc0c20bbf6cdffda34b5be73cdeac67ae8827be0c3c299ecae0982415d904f97) return 0 ;;
    voice.py:d20794c630cd908d2dab86ec1507005ff0aec3bb3442ec2449c0818a0f2666c3) return 0 ;;
    voice.py:f66b3e18aad77a36924522cc88a960d9452445d2d40f52981cc24ebe90327fa9) return 0 ;;
    whisptastic-pill-symbolic.svg:f2f600597914abb4d5eef9c6124f33fac226bcddc3aa1e900b7945e50f086480) return 0 ;;
    whisptastic-studio-symbolic.svg:73682b17885f4c243e0f8417ff4bbd8c2c704393a1b3ba066d813a817eeb87f4) return 0 ;;
    whisptastic-mark.svg:b59f1cfa2cc998dbd62f2a558b9b385a2bac39712c44df659dd67f591ca4a8b8) return 0 ;;
    whisptastic.svg:e947f8676418e9c5a08bc3ef1657d75ae6063530eebf2516fc0c4948400aa2d4) return 0 ;;
  esac
  return 1
}

# Before 1.7.0 Whisptastic lived under the name herdr-voice. Settings move over once; old files are removed
# only if their content is proven to be Whisptastic's own, the old folder only file by file and never if it
# is a git checkout, so nothing foreign is ever deleted.
retire() {  # retire <path> <reason>
  if ((CHECK)); then todo "$1 ($2, removed on install)"; return 0; fi
  drop "$1"; ok "$1 removed ($2)"
  case $1 in
    "$HOME/.local/bin/claude-voice") REMOVED_COMMANDS+=("claude-voice, use whisptastic-agent claude instead") ;;
    "$HOME/.local/bin/herdr-voice") REMOVED_COMMANDS+=("herdr-voice, use whisptastic instead") ;;
  esac
}
REMOVED_COMMANDS=()
OLD_CONFIG="$HOME/.config/herdr-voice"
NEW_CONFIG="$HOME/.config/whisptastic"
if [[ -d $OLD_CONFIG && ! -L $OLD_CONFIG ]]; then
  if [[ -e $NEW_CONFIG || -L $NEW_CONFIG ]]; then todo "Old settings $OLD_CONFIG next to $NEW_CONFIG: check the old folder and delete it"
  elif ((CHECK)); then todo "Settings $OLD_CONFIG will move to $NEW_CONFIG"
  else MOVED_FROM=$OLD_CONFIG MOVED_TO=$NEW_CONFIG; mv -- "$OLD_CONFIG" "$NEW_CONFIG"; changed "Settings moved to $NEW_CONFIG"; fi
fi
old="$HOME/.local/bin/herdr-voice"
if [[ -e $old || -L $old ]]; then
  if [[ -f $old && ! -L $old ]] && { manifest_matches "$old" || is_known_launcher_hash herdr-voice "$(file_sha256 "$old")"; }; then
    retire "$old" "old launcher"
  else
    info "kept $old (not recognized as a Whisptastic launcher)"
  fi
fi
# Before the rename the Claude launcher was called claude-voice and its editor adapter claude-editor. Both names
# contain Anthropic's product name and were replaced by whisptastic-agent claude and agent-editor. The old
# launchers are removed only if proven Whisptastic's own (install manifest or known hash), so nothing stale stays on
# PATH. A claude-editor in the program folder that is Whisptastic's own becomes a two-line forwarder: Claude
# sessions started before the rename still call it as their $VISUAL until they are restarted. A changed one stays.
claude_voice_retire=()
for old in "$HOME/.local/bin/claude-voice" "$TARGET/bin/claude-voice"; do
  [[ -e $old || -L $old ]] || continue
  if [[ -f $old && ! -L $old ]] && { manifest_matches "$old" || is_known_launcher_hash claude-voice "$(file_sha256 "$old")"; }; then
    claude_voice_retire+=("$old")
  else
    info "kept $old (not recognized as a Whisptastic launcher; start Claude with whisptastic-agent claude)"
  fi
done
if ((${#claude_voice_retire[@]} > 1)); then
  if ((CHECK)); then
    todo_group "${#claude_voice_retire[@]}" "remove ${#claude_voice_retire[@]} old claude-voice launchers" \
      "${#claude_voice_retire[@]} old claude-voice launchers to remove"
  else
    for old in "${claude_voice_retire[@]}"; do
      drop "$old"
      [[ $old != "$HOME/.local/bin/claude-voice" ]] || REMOVED_COMMANDS+=("claude-voice, use whisptastic-agent claude instead")
    done
    ok "${#claude_voice_retire[@]} old claude-voice launchers removed"
  fi
elif ((${#claude_voice_retire[@]} == 1)); then
  retire "${claude_voice_retire[0]}" "old launcher, now whisptastic-agent claude"
fi
old="$TARGET/claude-editor"
if ((!IN_TARGET)) && [[ -e $old || -L $old ]]; then
  if is_known_old_claude_editor "$old"; then
    PUT_GROUP_ACTIVE=2
    put old_ed 755 "$old" < <(emit_editor_forwarder)
    PUT_GROUP_ACTIVE=0
    case $PUT_LAST_STATE in
      same)    ok "claude-editor forwards to agent-editor" ;;
      todo)    todo "claude-editor to replace with a forwarder to agent-editor" ;;
      written) ok "claude-editor now forwards to agent-editor" ;;
    esac
  else
    info "kept $old (not recognized as a Whisptastic editor; whisptastic-agent claude uses agent-editor)"
  fi
fi
for old in "$HOME/.pi/agent/extensions/herdr-voice.ts" "$HOME/.omp/agent/extensions/herdr-voice.ts"; do
  [[ -e $old || -L $old ]] || continue
  if is_known_extension old "$old"; then
    retire "$old" "old extension, /voice would exist twice"
  else
    info "kept $old (not recognized as a Whisptastic extension)"
  fi
done
if [[ ! -L $HOME/.local && ! -L $HOME/.local/share && -d $OLD_TARGET && ! -L $OLD_TARGET \
      && $(realpath -- "$OLD_TARGET") != "$HERE" && ! -e $OLD_TARGET/.git && ! -L $OLD_TARGET/.git ]]; then
  # Only migrate if OLD_TARGET itself is proven to be an old Whisptastic/herdr-voice install.
  if is_recognized_old_target; then
    for f in backend.py i18n.py voice.py settings_window.py voice.css harness.mjs whisptastic.svg \
             whisptastic-mark.svg whisptastic-pill-symbolic.svg whisptastic-studio-symbolic.svg \
             icons/whisptastic-mini-symbolic.svg icons/whisptastic-expand-symbolic.svg test_voice.py \
             README.md README.de.md MODELLE.md MODELS.md LICENSE THIRD_PARTY.md SECURITY.md install.sh models.json \
             VERSION CHANGELOG.md bin/herdr-voice bin/claude-voice; do
      old="$OLD_TARGET/$f"
      if [[ $f == */* && -L $OLD_TARGET/${f%%/*} ]]; then
        info "kept $old (parent directory is a symlink)"
      elif [[ -e $old || -L $old ]]; then
        if is_known_pre17_file "$f" "$old"; then
          retire "$old" "old program folder"
        else
          info "kept $old (not a recognized original)"
        fi
      fi
    done
    # Claude sessions started before 1.7.0 still call this editor (their $VISUAL). It stays as a two-line forwarder
    # to the new one, so Ctrl+G in those sessions still opens an editor until they are restarted.
    old="$OLD_TARGET/claude-editor"
    if is_known_pre17_file claude-editor "$old"; then
      put legacy_ed 755 "$old" < <(emit_editor_forwarder)
    elif manifest_matches "$old"; then
      ok "$old (legacy editor forwarder)"
    elif [[ -e $old || -L $old ]]; then
      info "kept $old (not a recognized original editor)"
    fi
    if ! ((CHECK)); then
      [[ -L $OLD_TARGET/icons ]] || rmdir -- "$OLD_TARGET/icons" 2>/dev/null || true
      [[ -L $OLD_TARGET/bin ]] || rmdir -- "$OLD_TARGET/bin" 2>/dev/null || true
    fi
    left=0
    while IFS= read -r -d '' entry; do
      rel=${entry#"$OLD_TARGET/"}
      if [[ -d $entry && ! -L $entry ]]; then
        [[ $rel == bin || $rel == icons ]] || left=1
      elif [[ $rel == claude-editor ]] && manifest_matches "$entry"; then
        :
      elif ((CHECK)) && is_known_pre17_file "$rel" "$entry"; then
        :
      else
        left=1
      fi
    done < <(find -P "$OLD_TARGET" -mindepth 1 -print0 2>/dev/null)
    ((left)) && todo "$OLD_TARGET still holds other files, please check it yourself"
  else
    info "kept $OLD_TARGET (not recognized as an old Whisptastic folder)"
  fi
elif [[ -e $OLD_TARGET || -L $OLD_TARGET ]]; then
  info "kept $OLD_TARGET (linked, a checkout, or the current source folder)"
fi
if ! ((CHECK)); then
  refresh_menu_caches
fi
s6_legacy_open=$(( ${STAGE_TODOS[STAGE_INDEX]:-0} - s6_before_legacy ))
if ((CHECK)); then
  if ((l_changed_n > 0 && s6_legacy_open > 0)); then
    STAGE_FIRST_OPEN[STAGE_INDEX]="update $l_changed_n, remove or replace $s6_legacy_open old"
  elif ((l_changed_n > 0 && s6_icon_menu_open > 0)); then
    STAGE_FIRST_OPEN[STAGE_INDEX]="update $l_changed_n launchers, icon/menu"
  fi
fi

step
pi_ext_state=absent
if [[ -d "$HOME/.pi/agent" ]]; then
  PUT_GROUP_ACTIVE=2
  put pi_ext 644 "$HOME/.pi/agent/extensions/whisptastic.ts" < <(emit_pi_extension)
  PUT_GROUP_ACTIVE=0
  pi_ext_state=$PUT_LAST_STATE
  [[ $pi_ext_state == todo ]] && todo "$HOME/.pi/agent/extensions/whisptastic.ts missing or different"
fi
omp_ext_state=absent
if [[ -d "$HOME/.omp/agent" ]]; then
  PUT_GROUP_ACTIVE=2
  put omp_ext 644 "$HOME/.omp/agent/extensions/whisptastic.ts" < <(emit_omp_extension)
  PUT_GROUP_ACTIVE=0
  omp_ext_state=$PUT_LAST_STATE
  [[ $omp_ext_state == todo ]] && todo "$HOME/.omp/agent/extensions/whisptastic.ts missing or different"
fi
shell_integration
SERVICE_OFFER=
if ((!MANIFEST_UNREADABLE && !OWN_FILES_UNVERIFIED)) && [[ -x $TARGET/right-ctrl-service ]]; then
  service_status=$("$TARGET/right-ctrl-service" status || true)
  service_line=${service_status//Right Ctrl/$(key_block 'Right Ctrl')}
  case $service_status in
    *"not installed"*) SERVICE_OFFER=$service_line; detail "$service_line" ;;
    *"installed and running"*) detail "$service_line" ;;
    *) info "$service_line" ;;
  esac
fi
HERDR_CONFIG="$HOME/.config/herdr/config.toml"
# Before 1.10.0 Whisptastic added a Herdr key binding for Ctrl+Alt+V. The relay in whisptastic-agent and codex-voice now
# handles the key in every terminal, Herdr included, so the binding is removed (backup first, restored if Herdr
# rejects the result). Herdr ran it through a shell: paths with blanks or shell characters were single-quoted.
shell_path() {
  if [[ $1 == *[[:space:]\;\&\|\<\>\(\)\*\?\[\]\#\~\!\{\}]* ]]; then printf "'%s'" "$1"; else printf '%s' "$1"; fi
}
HERDR_CMDS=("command = \"$(shell_path "$TARGET/claude-editor") --overlay\""
            "command = \"$(shell_path "$OLD_TARGET/claude-editor") --overlay\"")
HERDR_BIN=$(command -v herdr 2>/dev/null || true)
[[ -z $HERDR_BIN && -x "$HOME/.local/bin/herdr" ]] && HERDR_BIN="$HOME/.local/bin/herdr"
if [[ -f $HERDR_CONFIG ]] && grep -qsxF -e "${HERDR_CMDS[0]}" -e "${HERDR_CMDS[1]}" "$HERDR_CONFIG"; then
  if ((CHECK)); then info "old Whisptastic key binding in Herdr is no longer needed (removed on install)"; else
    keep "$(realpath -m -- "$HERDR_CONFIG")"
    backup="$HERDR_CONFIG.before-whisptastic.$(date +%Y%m%d%H%M%S)"
    cp -p -- "$HERDR_CONFIG" "$backup"
    # Removes exactly the [[keys.command]] table holding one of these command lines, plus the comment line
    # Whisptastic wrote above it. Everything else stays byte for byte.
    /usr/bin/python3 -I -B -c '
import os, sys
path, *commands = sys.argv[1:]
path = os.path.realpath(path)  # a config.toml kept as a symlink (dotfile manager) stays a symlink
with open(path, encoding="utf-8") as f:
    lines = f.read().split("\n")
out, i = [], 0
while i < len(lines):
    if lines[i].strip() == "[[keys.command]]":
        j = i + 1
        while j < len(lines) and lines[j].strip() and not lines[j].lstrip().startswith("["):
            j += 1
        if any(line in commands for line in lines[i + 1:j]):
            while out and out[-1].startswith("# Whisptastic:"):
                out.pop()
            while out and not out[-1].strip() and (j >= len(lines) or not lines[j].strip()):
                out.pop()
            i = j
            continue
    out.append(lines[i])
    i += 1
tmp = f"{path}.whisptastic-tmp"
try:
    os.unlink(tmp)  # a leftover of a crashed run, or something planted: never written through
except FileNotFoundError:
    pass
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as f:
    f.write("\n".join(out))
os.chmod(tmp, os.stat(path).st_mode & 0o7777)
os.replace(tmp, path)  # atomic: Herdr never sees a half-written config
' "$HERDR_CONFIG" "${HERDR_CMDS[@]}" || true
    if ! grep -qsxF -e "${HERDR_CMDS[0]}" -e "${HERDR_CMDS[1]}" "$HERDR_CONFIG" \
        && { [[ -z $HERDR_BIN ]] || "$HERDR_BIN" config check >/dev/null 2>&1; }; then
      # The running Herdr server is never touched: reloading it is the user's call.
      changed "old Whisptastic key binding removed from Herdr (backup: $backup)"
      info "Herdr uses it after 'herdr server reload-config' or its next start, then $(key_block 'Ctrl+Alt+V') goes to the relay"
    else
      cp -p -- "$backup" "$HERDR_CONFIG"
      todo "could not remove the old Whisptastic key binding from $HERDR_CONFIG, previous state restored. Delete the [[keys.command]] entry that runs claude-editor there yourself"
    fi
  fi
fi
# start <plain> <launcher>: how to start a harness with dictation, plain when the shell integration is on
EXTRA_KEY=
((OWN_FILES_UNVERIFIED)) || EXTRA_KEY=$("${OWN_PYTHON[@]}" -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import hotkey; print(hotkey.label(hotkey.configured()) if hotkey.configured() else "")' "$HERE")
start() { if ((SHELL_ACTIVE)); then printf '%s (or %s)' "$1" "$2"; else printf '%s' "$2"; fi; }
agent_row() {
  local name=$1 cmd=$2 keys colw=25
  keys=$(key_block "${EXTRA_KEY:-Ctrl+Alt+V}")
  ((SHELL_ACTIVE)) && colw=37
  ok "$(printf '%-12s %-*s %s' "$name" "$colw" "$cmd" "$keys")"
}
found_agents=0
missing_agents=()
FIRST_AGENT=
if command -v claude >/dev/null 2>&1 || [[ -x $HOME/.local/bin/claude ]]; then
  agent_row "Claude Code" "$(start claude 'whisptastic-agent claude')"
  FIRST_AGENT=${FIRST_AGENT:-claude}
  found_agents=$((found_agents + 1))
else
  missing_agents+=("Claude Code")
fi
if command -v codex >/dev/null 2>&1; then
  agent_row "Codex" "$(start codex codex-voice)"
  FIRST_AGENT=${FIRST_AGENT:-codex}
  found_agents=$((found_agents + 1))
else
  missing_agents+=("Codex")
fi
if command -v opencode >/dev/null 2>&1; then
  agent_row "OpenCode" "$(start opencode opencode-voice)"
  FIRST_AGENT=${FIRST_AGENT:-opencode}
  found_agents=$((found_agents + 1))
else
  missing_agents+=("OpenCode")
fi
if command -v aider >/dev/null 2>&1; then
  agent_row "Aider" "$(start aider aider-voice)"
  FIRST_AGENT=${FIRST_AGENT:-aider}
  found_agents=$((found_agents + 1))
else
  missing_agents+=("Aider")
fi
if command -v agy >/dev/null 2>&1 || [[ -x $HOME/.local/bin/agy ]]; then
  agent_row "Antigravity" "$(start agy agy-voice)"
  FIRST_AGENT=${FIRST_AGENT:-agy}
  found_agents=$((found_agents + 1))
else
  missing_agents+=("Antigravity")
fi
pi_bin=0
if command -v pi >/dev/null 2>&1 || [[ -x $HOME/bin/pi ]]; then pi_bin=1; fi
if ((pi_bin)) || [[ $pi_ext_state != absent ]]; then
  if [[ $pi_ext_state == written ]] && ((pi_bin)); then _pi_cmd="extension updated, pi-voice"
  elif [[ $pi_ext_state == written ]]; then _pi_cmd="extension updated"
  elif [[ $pi_ext_state != absent ]] && ((pi_bin)); then _pi_cmd="extension or pi-voice"
  elif [[ $pi_ext_state != absent ]]; then _pi_cmd="extension"
  else _pi_cmd="pi-voice"
  fi
  agent_row "Pi" "$_pi_cmd"
  ((!pi_bin)) || FIRST_AGENT=${FIRST_AGENT:-pi}
  found_agents=$((found_agents + 1))
else
  missing_agents+=("Pi")
fi
if [[ $omp_ext_state != absent ]]; then
  _omp_cmd="extension"
  [[ $omp_ext_state == written ]] && _omp_cmd="extension updated"
  agent_row "OMP" "$_omp_cmd"
  ! command -v omp >/dev/null 2>&1 || FIRST_AGENT=${FIRST_AGENT:-omp}
  found_agents=$((found_agents + 1))
else
  missing_agents+=("OMP")
fi
if [[ -x /usr/bin/notify-send ]]; then
  ok "notify-send"
else
  info "optional: notify-send (package libnotify, on Debian/Ubuntu libnotify-bin) shows a message when an agent did not take a text or Whisptastic is already open"
fi
if ((${#missing_agents[@]})); then
  detail "not installed, skipped: $(join_comma "${missing_agents[@]}")"
fi
if ((!CHECK)); then
  unstarted=()
  ((pi_bin)) && [[ $pi_ext_state == absent ]] && unstarted+=("Pi")
  [[ $omp_ext_state == absent ]] && command -v omp >/dev/null 2>&1 && unstarted+=("OMP")
  ((${#unstarted[@]} == 0)) || info "$(join_comma "${unstarted[@]}"): start once, then run $RERUN again"
fi
if ((CHECK)) && [[ $pi_ext_state == absent && $omp_ext_state == absent ]]; then
  info "Pi and OMP extensions skipped (~/.pi/agent, ~/.omp/agent not found); after starting them, run $APPLY_RERUN to install them, then /reload in Pi or restart OMP"
elif ((CHECK)) && [[ $pi_ext_state == absent ]]; then
  info "Pi extension skipped (~/.pi/agent not found); after starting Pi, run $APPLY_RERUN to install it, then /reload in Pi"
elif ((CHECK)) && [[ $omp_ext_state == absent ]]; then
  info "OMP extension skipped (~/.omp/agent not found); after starting OMP, run $APPLY_RERUN to install it, then restart OMP"
fi
STAGE_NOTE[STAGE_INDEX]="$found_agents found, ${#missing_agents[@]} not installed"

save_manifest

step
DESKTOP_FILE="$HOME/.local/share/applications/whisptastic.desktop"
OPEN_LOG="$STATE_DIR/open.log"
WINDOW=      # opened, failed, no-desktop, or empty: not tried
KEY=         # works, extra, fallback, none, off, or empty: not tested
RIGHT_CTRL_MISS=0

has_desktop() {
  local socket=${WAYLAND_DISPLAY:-}
  [[ -n $socket ]] || return 1
  [[ $socket == /* ]] || socket=${XDG_RUNTIME_DIR:-}/$socket
  [[ -S $socket ]]
}

opencheck() { "${OWN_PYTHON[@]}" -Es "$TARGET/opencheck.py" "$@"; }

window_failed() {  # window_failed REASON
  local repair="Run $RERUN to repair" again="run $RERUN again"
  if ((CHECK)); then repair="Run $RERUN again after fixing the problem"; fi
  if ((IN_TARGET)); then repair=$(fresh_copy "${changed_paths[@]}"); again=${repair,}; fi
  WINDOW=failed
  fail_item "the window did not open"
  printf '        %s\n' "$(disp "$1")" >&2
  if ((CHECK)); then
    printf '        %s. To see the whole error, start %s in a terminal.\n' \
      "$repair" "$(disp "$HOME/.local/bin/whisptastic")" >&2
  else
    printf '        log: %s\n        Read it, then %s.\n' "$(disp "$OPEN_LOG")" "$again" >&2
  fi
}

check_window() {
  local reason rc=0
  reason=$(opencheck menu "$DESKTOP_FILE" "$OPEN_LOG") || { window_failed "$reason"; return; }
  ok "opened from the menu entry"
  reason=$(opencheck rightctrl "$OPEN_LOG") || rc=$?
  case $rc in
    0) ok "opened through the $(key_block 'Right Ctrl') path" ;;
    3) KEY=off; info "$reason" ;;
    *) window_failed "$reason"; return ;;
  esac
  WINDOW=opened
}

if ((MANIFEST_UNREADABLE || OWN_FILES_UNVERIFIED)); then
  info "not checked: installed helpers could not be verified"
elif window_is_open; then
  info "not checked: Whisptastic is open (close its window to check it)"
elif ((CHECK && TODOS > CHANGED_TODOS)); then
  info "not checked: the installation is missing or not up to date"
elif ! has_desktop; then
  if [[ -n ${DISPLAY:-} ]]; then
    WINDOW=no-wayland
    info "not opened: this shell is on X11 without a Wayland display; Whisptastic needs a Wayland session"
  else
    WINDOW=no-desktop
    info "not opened: this shell has no desktop (SSH or a text console)"
  fi
  info "open Whisptastic from the app menu on the desktop, or run $CHECK_RERUN in a terminal there"
elif ((CHECK)); then
  # nothing in the home folder may change: a log and a cache of the check's own
  OPEN_LOG=$(mktemp)
  TMP_PATHS+=("$OPEN_LOG")
  check_cache=$(mktemp -d)
  TMP_PATHS+=("$check_cache")
  XDG_CACHE_HOME=$check_cache check_window
else
  mkdir -p -- "$STATE_DIR"
  rm -f -- "$OPEN_LOG"
  : > "$OPEN_LOG"
  check_window
fi

case $WINDOW in
  opened | failed) ;;
  *) STAGE_NOTE[STAGE_INDEX]="not opened" ;;
esac

if [[ $WINDOW == failed ]]; then
  if [[ -n $KEEP_DIR ]]; then
    restore_previous
    ((RESTORED)) && ok "${INSTALLED_VERSION:-the earlier version} is back in place"
  fi
else
  discard_previous
  if ((!CHECK)) && [[ ! -e $STATE_DIR/ctrl-space-notice && ( -z $INSTALLED_VERSION || $INSTALLED_VERSION != "$THIS_VERSION" ) ]]; then
    if [[ -n $INSTALLED_VERSION && $INSTALLED_VERSION != "$THIS_VERSION" ]] &&
       "${OWN_PYTHON[@]}" -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import hotkey; sys.exit(0 if "dictation_key" not in hotkey.read_settings() else 1)' "$HERE"; then
      info "The new extra key is $(key_block 'Ctrl+Space'); Settings › Dictation key can restore $(key_block 'Meta+Space')."
    fi
    mkdir -p -- "$STATE_DIR"
    : > "$STATE_DIR/ctrl-space-notice"
  fi
fi

# Which program receives the keys here, with its version, for the message about a key that did not arrive.
key_place() {
  local version= name=
  if [[ ${HERDR_ENV:-} == 1 ]]; then
    [[ -n $HERDR_BIN ]] && version=$("$HERDR_BIN" --version 2>/dev/null | head -n 1)
    printf '%s' "${version:-Herdr}" | sed 's/^herdr /Herdr /'
    return
  fi
  name=${TERM_PROGRAM:-}
  if [[ -n $name ]]; then version=${TERM_PROGRAM_VERSION:-}
  else name=$("${OWN_PYTHON[@]}" -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import keytest
print(keytest.detect()[0] or "")' "$TARGET" 2>/dev/null || true)
  fi
  printf '%s%s' "${name:-this terminal}" "${version:+ $version}"
}

# Only a press that was received counts.
check_key() {
  local rc=0 tested=0
  if [[ $KEY != off ]]; then
    opencheck key "$OPEN_LOG" "Press $(key_block 'Right Ctrl') now ($(key_block Enter) skips)" rightctrl || rc=$?
    if ((rc == 0)); then KEY=works; ok "$(key_block 'Right Ctrl') works here"; return; fi
    if ((rc == 3)); then
      info "$(key_block 'Right Ctrl') not tested"
    else
      tested=1; RIGHT_CTRL_MISS=1
      info "$(key_block 'Right Ctrl') did not open it here"
      if [[ ${HERDR_ENV:-} == 1 ]]; then
        printf '        You are inside %s. %s reaches it only when Herdr was started\n' "$(key_place)" "$(key_block 'Right Ctrl')"
        printf '        after this install (whisptastic-agent herdr, or plain herdr with the shell integration).\n'
      else
        printf '        You are in %s.\n' "$(key_place)"
      fi
    fi
  fi
  if [[ -n $EXTRA_KEY ]]; then
    rc=0
    opencheck key "$OPEN_LOG" "Press $(key_block "$EXTRA_KEY") now ($(key_block Enter) skips)" extra || rc=$?
    if ((rc == 0)); then KEY=extra; ok "$(key_block "$EXTRA_KEY") works here"; return; fi
    if ((rc == 3)); then info "$(key_block "$EXTRA_KEY") not tested"
    else tested=1; info "$(key_block "$EXTRA_KEY") did not open it here"; fi
  fi
  rc=0
  opencheck key "$OPEN_LOG" "Press $(key_block 'Ctrl+Alt+V') now ($(key_block Enter) skips)" ctrlaltv || rc=$?
  if ((rc == 0)); then KEY=fallback; ok "$(key_block 'Ctrl+Alt+V') works here"
  elif ((rc == 3)); then
    info "$(key_block 'Ctrl+Alt+V') not tested"
    if ((tested)); then KEY=none; elif [[ $KEY != off ]]; then KEY=; fi
  else KEY=none; info "$(key_block 'Ctrl+Alt+V') did not open it either"; fi
}

ask_shell_integration() {
  local answer=
  read -r -p "$(key_block 'Right Ctrl') for plain claude and codex too? [Y/n] " answer || return 0
  mkdir -p -- "$STATE_DIR"
  if [[ -n $answer && $answer != [Yy] && $answer != [Yy][Ee][Ss] ]]; then
    printf 'no\n' > "$ANSWER_FILE"
    info "left as it is; $BASE_RERUN --shell-integration turns it on later"
    return 0
  fi
  printf 'yes\n' > "$ANSWER_FILE"
  SHELL_INT=on
  if [[ -d $FISH_DIR || $LOGIN_SHELL == fish ]] || command -v fish >/dev/null 2>&1; then
    # not check_put_target: a fish file of the user's must not count as a conflict of the verified install
    if [[ ! -e $FISH_CONF && ! -L $FISH_CONF ]] || ((FISH_OURS)); then WANT_FISH=1
    elif [[ -f $FISH_CONF && ! -r $FISH_CONF ]]; then
      todo "$FISH_CONF cannot be read and was kept. Give yourself read access to it or move it away, then run $BASE_RERUN --shell-integration for fish"
    else todo "$FISH_CONF is not Whisptastic's and was kept: move it away and run $BASE_RERUN --shell-integration for fish"; fi
  fi
  shell_integration
  save_manifest
}

if [[ $WINDOW == opened && -t 0 && -t 1 ]] && ((!CHECK)); then
  STAGE_DIRECT=1  # notes about a key press belong under its prompt
  INSTALL_DONE=1
  if [[ ${TERM:-} == dumb ]]; then
    info "Key not checked: run $RERUN again in a normal terminal to check it."
  elif [[ -n ${WHISPTASTIC_RELAY:-} ]]; then
    info "keys not tested: this shell runs inside an agent started by Whisptastic"
  else
    check_key
  fi
  if [[ -z $SHELL_INT && ! -e $ANSWER_FILE ]] && ((!SHELL_ACTIVE)); then ask_shell_integration; fi
fi

close_stage
((!RIGHT_CTRL_MISS)) || [[ -z $SERVICE_OFFER ]] || info "$SERVICE_OFFER"
if ((CHECK || TODOS || CONFLICTS || FAILURES)); then
printf '\n%sSummary%s\n' "$C_H" "$C_RST"
open_stages=0
stage_count=$STAGE_TOTAL
((STAGE_INDEX > stage_count)) && stage_count=$STAGE_INDEX
for ((i = 1; i <= stage_count; i++)); do
  s_short=${STAGE_SHORT[i]:-${STAGES[i - 1]%%|*}}
  s_fail=${STAGE_FAILURES[i]:-0}
  s_conf=${STAGE_CONFLICTS[i]:-0}
  s_todo=${STAGE_TODOS[i]:-0}
  s_open=${STAGE_FIRST_OPEN[i]:-}
  s_note=${STAGE_NOTE[i]:-}
  if ((s_fail > 0)); then
    open_stages=$((open_stages + 1))
    printf '  %d %-16s %s%2d failed%s' "$i" "$s_short" "$C_ERR" "$s_fail" "$C_RST"
    [[ -n $s_open ]] && printf '  %s' "$s_open"
    printf '\n'
  elif ((s_conf > 0)); then
    open_stages=$((open_stages + 1))
    _conf_word="conflict"
    ((s_conf > 1)) && _conf_word="conflicts"
    printf '  %d %-16s %s%2d %s%s' "$i" "$s_short" "$C_ERR" "$s_conf" "$_conf_word" "$C_RST"
    [[ -n $s_open ]] && printf '  %s' "$s_open"
    printf '\n'
  elif ((s_todo > 0)); then
    open_stages=$((open_stages + 1))
    printf '  %d %-16s %s%2d open%s' "$i" "$s_short" "$C_TODO" "$s_todo" "$C_RST"
    [[ -n $s_open ]] && printf '   %s' "$s_open"
    printf '\n'
  elif ((i == 2)); then
    printf '  %d %-16s   %snone%s\n' "$i" "$s_short" "$C_OK" "$C_RST"
  else
    printf '  %d %-16s   %sok%s' "$i" "$s_short" "$C_OK" "$C_RST"
    [[ -n $s_note ]] && printf '       %s' "$s_note"
    printf '\n'
  fi
done
fi

if ((FAILURES || CONFLICTS)); then
  printf '%sSetup failed: %d failure(s), %d conflict(s)' "$CE_ERR" "$FAILURES" "$CONFLICTS" >&2
  ((TODOS)) && printf ', %d open item(s)' "$TODOS" >&2
  printf '. See diagnosis above.%s\n' "$CE_RST" >&2
  if [[ $WINDOW == failed ]] && ((!CHECK)); then
    if ((RESTORED)); then printf '%s was not installed.\n' "$THIS_VERSION" >&2
    else printf '%s is installed but not working: its window did not open.\n' "$THIS_VERSION" >&2; fi
  fi
  exit 1
fi
if ((CHECK && TODOS)); then
  _stage_word="stages"
  ((open_stages == 1)) && _stage_word="stage"
  printf '%sIncomplete or outdated installation: %d open items in %d %s.%s\n' \
    "$C_TODO" "$TODOS" "$open_stages" "$_stage_word" "$C_RST"
  _rest=; ((!CHANGED_TODOS)) || _rest=" the rest"
  if ((TODOS > CHANGED_TODOS)); then printf 'Run %s to update or repair%s.\n' "$APPLY_RERUN" "$_rest"; fi
  exit 1
fi
if ((TODOS)); then
  printf '%d open items (see TODO above).\n' "$TODOS"
fi
if ! ((CHECK)); then
  # the first agent found, so the line never names one that is not there; OMP has no launcher of its own
  case ${FIRST_AGENT:-claude} in
    claude) AGENT_CMD="whisptastic-agent claude" ;;
    omp) AGENT_CMD=omp ;;
    *) AGENT_CMD="$FIRST_AGENT-voice" ;;
  esac
  LAUNCHER_CMD="whisptastic"
  if ((!ON_PATH)); then
    LAUNCHER_CMD="~/.local/bin/whisptastic"
    [[ $AGENT_CMD == omp ]] || AGENT_CMD="~/.local/bin/$AGENT_CMD"
  elif ((SHELL_ACTIVE)) && [[ ${FIRST_AGENT:-claude} != @(pi|omp) ]]; then
    AGENT_CMD="${FIRST_AGENT:-claude} in a new terminal"
  fi
  printf '\nRestart agents that are already running.\n'
  printf 'Start with: %s, or %s\n' "$LAUNCHER_CMD" "$AGENT_CMD"
  for removed in "${REMOVED_COMMANDS[@]+"${REMOVED_COMMANDS[@]}"}"; do
    printf 'Removed: %s.\n' "$removed"
  done
fi

# The last line says what was proven.
_verb="is installed"
((CHECK)) && _verb="is installed (check only)"
case $WINDOW in
  opened)
    case $KEY in
      works) _proof="and has opened. $(key_block 'Right Ctrl' "$C_OK") works here." ;;
      extra | fallback)
        _key=$EXTRA_KEY; [[ $KEY == fallback ]] && _key='Ctrl+Alt+V'
        if ((RIGHT_CTRL_MISS)); then _proof="and has opened. $(key_block 'Right Ctrl' "$C_OK") does not work here, use $(key_block "$_key" "$C_OK")."
        else _proof="and has opened. Use $(key_block "$_key" "$C_OK") here."; fi ;;
      none) _proof="and has opened. None of the tested keys arrived here." ;;
      off) _proof="and has opened. $(key_block 'Right Ctrl' "$C_OK") dictation is switched off." ;;
      *) _proof="and has opened. $(key_block 'Right Ctrl' "$C_OK") not tested." ;;
    esac ;;
  no-wayland) _proof="but was not opened: this shell has no Wayland session." ;;
  no-desktop) _proof="but was not opened: this shell has no desktop." ;;
  *) _proof="but was not opened." ;;
esac
printf '%s%s %s %s%s\n' "$C_OK" "Whisptastic $THIS_LABEL" "$_verb" "$_proof" "$C_RST"
