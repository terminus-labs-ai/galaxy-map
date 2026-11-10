#!/usr/bin/env bash
# Install the macOS handler for gmap:// launch links: an AppleScript app that
# runs `gmap launch <url>` and shows its result line as a notification,
# registered with LaunchServices.
#
#   GMAP_HANDLER_DIR=<dir>      where the app goes (default ~/Applications)
#   GMAP_HANDLER_NO_REGISTER=1  build the app without registering it
#
# The app runs the gmap found on PATH now, with this shell's PATH, so bd, tmux
# and the harnesses resolve as they do here. Rerun it after moving any of them.
set -euo pipefail

gmap=$(command -v gmap) || { echo "install-macos: gmap is not on PATH" >&2; exit 1; }
dir=${GMAP_HANDLER_DIR:-$HOME/Applications}
app=$dir/GmapLaunch.app
id=com.divante.gmap-launch

as_string() {  # $1 as an AppleScript string literal
  printf '"%s"' "$(printf '%s' "$1" | sed 's/[\\"]/\\&/g')"
}

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cat >"$work/handler.applescript" <<EOF
on open location theURL
	try
		set theResult to do shell script "PATH=" & quoted form of $(as_string "$PATH") & " " & quoted form of $(as_string "$gmap") & " launch " & quoted form of theURL
		display notification theResult with title "gmap"
	on error errorMessage
		display notification errorMessage with title "gmap"
	end try
end open location
EOF

mkdir -p "$dir"
rm -rf "$app"
osacompile -o "$app" "$work/handler.applescript"
plist=$app/Contents/Info.plist
plutil -replace CFBundleIdentifier -string "$id" "$plist"
plutil -replace CFBundleURLTypes -json "[{\"CFBundleURLName\":\"$id\",\"CFBundleURLSchemes\":[\"gmap\"]}]" "$plist"
plutil -replace LSUIElement -bool YES "$plist"

if [ "${GMAP_HANDLER_NO_REGISTER:-}" = 1 ]; then
  echo "install-macos: built $app (not registered)"
  exit 0
fi
# lsregister is not on PATH normally; one found there (a test recorder) wins.
lsregister=$(command -v lsregister ||
  echo /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister)
"$lsregister" -f "$app"
echo "install-macos: $app handles gmap:// links"
