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
# This file checks what Python needs to start and reads what differs between computers. Everything else is in
# installer/, run by /usr/bin/python3.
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
# A release folder run directly is the installed copy like the links beside it.
if ((!IN_TARGET)) && [[ ! -L $TARGET && $HERE == */releases/* && ${HERE%/releases/*} -ef $TARGET ]]; then
  HERE=${HERE%/releases/*}
  IN_TARGET=1
fi
# A symlink at TARGET is refused and the advice is to remove it, which takes the path through it along. Run from
# another folder, only the path of the folder behind it still names this installer then.
if [[ -z ${WHISPTASTIC_RERUN:-} && -L $TARGET && $HERE -ef $TARGET && ! $PWD -ef $HERE ]]; then
  printf -v RERUN '%q' "$HERE/install.sh"
fi
IS_CHECKOUT=0
[[ ! -f $HERE/.git && ! -f $HERE/.git/HEAD ]] || IS_CHECKOUT=1  # .git is a file in a linked worktree

# Only what this file needs of the options; installer/ parses and refuses them.
SELF_TEST=0 SHELL_OFF=0 CHECK=0
for arg in "$@"; do
  case $arg in
    --self-test) SELF_TEST=1 ;;
    --no-shell-integration) SHELL_OFF=1 ;;
    --check) CHECK=1 ;;
  esac
done

if ((SELF_TEST)); then
  [[ -f $HERE/test_voice.py ]] || {
    printf 'No unit tests here: --self-test runs from a source folder, not from an install or a release. Run it from a clone of the repository, or leave out --self-test to install.\n' >&2; exit 1; }
  # A whisptastic-agent session this may run in stays untouched: tools/sealed.sh starts the tests from an empty
  # environment, so the tests keep their own folder for the dictation daemon's socket and run without that session's
  # relay id; tests that need a private screen skip when none starts.
  if (cd "$HERE" && "$HERE/tools/sealed.sh" /usr/bin/python3 -B -m unittest); then exit 0; fi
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
    # apt does not refresh its lists by itself: with those of a months-old image (WSL, cloud) downloads answer 404.
    # With ";" because one broken extra source fails the update, yet the packages may still install.
    PKG="sudo apt update; sudo apt install"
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
  [[ $PKG != "sudo apt update; "* ]] || sudo apt update || true
  read -r -a command <<< "${PKG#*; } $BASE_PKGS"
  "${command[@]}" || return 1
}

# The rest of the installer is Python.
if [[ ! -x /usr/bin/python3 ]] && ! offer_packages python3; then
  printf 'Missing: python3. Install Python 3 and these packages, then run %s again:\n  %s %s\n' "$RERUN" "$PKG" "$BASE_PKGS" >&2
  exit 1
fi
# Recognition needs math.sumprod, new in 3.12. Without this check the install succeeds and the first recording fails.
# Turning the shell integration off stays possible on an older system.
((SHELL_OFF)) || python_version=$(/usr/bin/python3 -I -B -c 'import sys; print("%d.%d" % sys.version_info[:2]); sys.exit(sys.version_info < (3, 12))') || {
  printf 'Whisptastic needs Python 3.12 or newer, and /usr/bin/python3 is %s. Use a release of your distribution that ships it, such as Ubuntu 24.04 or Debian 13. Nothing was changed.\n' "${python_version:-not working}" >&2
  exit 1
}

# What differs between computers, or between an installed copy and a test, is read here and handed to Python.
WHISPER_TAG=v1.9.5
WHISPER_COMMIT=d1be6fde11ac6e0407606b4e42fe72d34add8037  # tags can be moved, the commit cannot
# backend.py runs some tools only from here: one found elsewhere on PATH would pass setup and fail at recording.
SYSTEM_BIN=/usr/bin
LIB_DIR=
[[ ! -e /lib64/ld-linux-x86-64.so.2 ]] || LIB_DIR=$(dirname -- "$(readlink -f /lib64/ld-linux-x86-64.so.2)")

VULKAN_DEPS=1
command -v glslc >/dev/null 2>&1 || VULKAN_DEPS=0
for f in /usr/include/vulkan/vulkan.h /usr/include/spirv/unified1/spirv.hpp "$LIB_DIR/libvulkan.so" \
         /usr/share/vulkan/icd.d/radeon_icd.x86_64.json; do
  [[ -e $f ]] || VULKAN_DEPS=0
done
# The same rule as pick_gpu in backend.py: Whisptastic computes only on AMD cards (PCI vendor 0x1002).
AMD_CARD=1
grep -qsx 0x1002 /sys/class/drm/renderD*/device/vendor || { AMD_CARD=0; VULKAN_DEPS=0; }

WSL_OSRELEASE=/proc/sys/kernel/osrelease
WSLG_PULSE_SOCKET=/mnt/wslg/PulseServer
BWRAP_AA_SRC=/usr/share/apparmor/extra-profiles/bwrap-userns-restrict
BWRAP_AA_DST=/etc/apparmor.d/bwrap-userns-restrict
BWRAP_AA_SYSCTL=/proc/sys/kernel/apparmor_restrict_unprivileged_userns

# The installed copy runs its own installer modules before it can check anything, so those the file list names are
# compared here. Any home folder will do: after a rename the list still names the old one.
MANIFEST="$TARGET/.install-manifest.sha256"
if ((IN_TARGET && !IS_CHECKOUT)) && [[ -f $MANIFEST && -r $MANIFEST && ! -L $MANIFEST ]] \
   && command -v sha256sum >/dev/null 2>&1; then
  folder=.local/share/whisptastic
  [[ ! -L $TARGET/current ]] || folder+=/$(readlink -- "$TARGET/current")
  declare -A listed=()
  while IFS= read -r line || [[ -n $line ]]; do
    [[ $line == *"/$folder/installer/"* ]] || continue
    listed[installer/${line##*"/$folder/installer/"}]+=" ${line%% *} "
  done < "$MANIFEST"
  for name in "${!listed[@]}"; do
    sha=
    [[ ! -f $TARGET/$name || ! -r $TARGET/$name ]] || sha=$(sha256sum < "$TARGET/$name")
    [[ -z $sha || ${listed[$name]} != *" ${sha%% *} "* ]] || continue
    repair="run the install command again: curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash. If you installed from source, run ./install.sh in that folder instead"
    if [[ -e $TARGET/$name || -L $TARGET/$name ]]; then repair="Move ${TARGET/#"$HOME/"/"~/"}/$name out of the way, then $repair"
    else repair=${repair^}; fi
    ((!CHECK)) || repair+='. To repair instead of previewing, omit --check; this changes files'
    printf 'Changed since it was installed, and needed for this run: %s. %s.\n' "$name" "$repair" >&2
    exit 1
  done
fi

[[ -f $HERE/installer/__init__.py ]] || {
  printf 'The installer folder next to install.sh is missing. Get a fresh copy of Whisptastic and run %s again. Nothing was changed.\n' "$RERUN" >&2
  exit 1
}
for name in HERE RERUN IN_TARGET IS_CHECKOUT SYSTEM_BIN WSL_OSRELEASE WSLG_PULSE_SOCKET BWRAP_AA_SRC BWRAP_AA_DST \
    BWRAP_AA_SYSCTL VULKAN_DEPS AMD_CARD LIB_DIR PKG BASE_PKGS LAYER_PKGS GPU_PKGS WHISPER_TAG WHISPER_COMMIT; do
  export "WT_$name=${!name}"
done
export "WT_OS_ID=${ID:-}" "WT_OS_ID_LIKE=${ID_LIKE:-}"
# Python would see neither as it was: bash fills in an unset SHELL without exporting it, and Python turns the C locale
# into a UTF-8 one.
export "WT_LOGIN_SHELL=${SHELL:-}" "WT_LOCALE=${LC_ALL:-${LC_CTYPE:-${LANG:-}}}"
# The package is loaded from its folder, not by name: Python's own installer module of the same name must not take its
# place, and a file in this folder must not take the place of one of Python's. pycache_prefix: see installer/base.py.
exec /usr/bin/python3 -I -B -X utf8 -X pycache_prefix=/dev/null -c '
import importlib.util, sys
here = sys.argv.pop(1)
folder = here + "/installer"
spec = importlib.util.spec_from_file_location("installer", folder + "/__init__.py", submodule_search_locations=[folder])
sys.modules["installer"] = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(sys.modules["installer"])
    from installer.main import main
except (OSError, ImportError, SyntaxError) as error:
    sys.exit(f"The installer in {folder} is incomplete or damaged ({error}). Get a fresh copy of Whisptastic.")
main()
' "$HERE" "$@"
