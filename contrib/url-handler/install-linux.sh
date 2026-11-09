#!/usr/bin/env bash
# Install the Linux handler for gmap:// launch links: an XDG desktop entry for
# x-scheme-handler/gmap whose Exec runs `gmap launch %u` through a small
# wrapper that shows the result line with notify-send when that is on PATH,
# registered with xdg-mime.
#
#   XDG_DATA_HOME=<dir>         where the entry and wrapper go (default ~/.local/share)
#   GMAP_HANDLER_NO_REGISTER=1  write the files without registering them
#
# The handler runs the gmap found on PATH now, with this shell's PATH, so bd,
# tmux and the harnesses resolve as they do here. Rerun it after moving any of them.
set -euo pipefail

gmap=$(command -v gmap) || { echo "install-linux: gmap is not on PATH" >&2; exit 1; }
data=${XDG_DATA_HOME:-$HOME/.local/share}
wrapper=$data/gmap/gmap-url-handler
entry=$data/applications/gmap-launch.desktop

for path in "$gmap" "$wrapper"; do
  case $path in
    *[!A-Za-z0-9/._+-]*)
      echo "install-linux: $path: an Exec path may hold only letters, digits and /._+-" >&2
      exit 1 ;;
  esac
done

sh_quote() {  # $1 as a single-quoted sh word
  printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

mkdir -p "$data/gmap" "$data/applications"
cat >"$wrapper" <<EOF
#!/bin/sh
# gmap:// handler written by galaxy-map's install-linux.sh: runs its arguments
# (gmap launch <url>) with the installer's PATH, shows their output with
# notify-send when that is on PATH, and exits with their status.
PATH=$(sh_quote "$PATH"); export PATH
out=\$("\$@" 2>&1)
status=\$?
printf '%s\n' "\$out"
if command -v notify-send >/dev/null 2>&1; then
  notify-send gmap "\$out"
fi
exit "\$status"
EOF
chmod 755 "$wrapper"

cat >"$entry" <<EOF
[Desktop Entry]
Type=Application
Name=gmap launch link
Exec=$wrapper $gmap launch %u
MimeType=x-scheme-handler/gmap;
NoDisplay=true
Terminal=false
EOF

if [ "${GMAP_HANDLER_NO_REGISTER:-}" = 1 ]; then
  echo "install-linux: wrote $entry (not registered)"
  exit 0
fi
xdg-mime default gmap-launch.desktop x-scheme-handler/gmap
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$data/applications"
fi
echo "install-linux: $entry handles gmap:// links"
