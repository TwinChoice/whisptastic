#!/usr/bin/bash
# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
# ci-install.sh DIST: in a throwaway container, install the release packed in DIST as a new user with its own
# get-whisptastic.sh and let its last stage open the window on a headless screen. The release is not published
# yet, so its three files come from DIST; the engine source and the model are downloaded as for any user.
# Needs root, the packages of install.sh, weston and setpriv (util-linux).
set -euo pipefail

dist=$(cd -- "${1:?usage: ci-install.sh DIST}" && pwd -P)
[[ $EUID == 0 ]] || { printf 'ci-install.sh runs as root in a container\n' >&2; exit 1; }
work=$(mktemp -d /tmp/whisptastic-release.XXXXXX)
mkdir -p "$work/bin" "$work/dist" "$work/home"
cp -- "$dist"/* "$work/dist/"

cat > "$work/bin/curl" <<CURL
#!/usr/bin/bash
# serves the unpublished release files from $work/dist, everything else goes to curl
out= url=
args=("\$@")
for ((i = 0; i < \${#args[@]}; i++)); do
  case \${args[i]} in
    -o) out=\${args[i + 1]} ;;
    https://github.com/TwinChoice/whisptastic/releases/*) url=\${args[i]} ;;
  esac
done
[[ -n \$url ]] || exec /usr/bin/curl "\$@"
if [[ -n \$out ]]; then exec cp -- "$work/dist/\${url##*/}" "\$out"; fi
exec cat -- "$work/dist/\${url##*/}"
CURL

cat > "$work/run.sh" <<RUN
#!/usr/bin/bash
set -euo pipefail
export HOME=$work/home XDG_RUNTIME_DIR=/dev/shm/whisptastic-release WAYLAND_DISPLAY=wayland-ci
export PATH=$work/bin:$work/home/.local/bin:/usr/bin:/usr/sbin LANG=C.UTF-8
mkdir -m 700 "\$XDG_RUNTIME_DIR"
weston --backend=headless --socket=wayland-ci --idle-time=0 > $work/weston.log 2>&1 &
weston=\$!
trap 'kill "\$weston" 2>/dev/null || true; rm -rf -- "\$XDG_RUNTIME_DIR"' EXIT
for _ in \$(seq 100); do [[ -S \$XDG_RUNTIME_DIR/wayland-ci ]] && break; sleep 0.1; done
status=0
curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash \\
  > $work/install.log 2>&1 || status=\$?
cat $work/install.log
if ((status)); then cat "\$HOME/.local/state/whisptastic/open.log" 2>/dev/null || true; exit "\$status"; fi
grep -q 'opened from the menu entry' $work/install.log
grep -q 'opened through the right Ctrl path' $work/install.log
grep -q ' is installed and has opened' $work/install.log
"\$HOME/.local/bin/whisptastic" --version
RUN

chmod 755 "$work/bin/curl" "$work/run.sh"
chmod -R a+rX "$work"
chown 4242:4242 "$work/home" "$work"
status=0
setpriv --reuid=4242 --regid=4242 --clear-groups env -i /usr/bin/bash "$work/run.sh" || status=$?
rm -rf -- "$work"
exit "$status"
