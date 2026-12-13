#!/usr/bin/env bash
# Put the TV back the way LG shipped it.
#   ./restore.sh
# Stops the Mac Home watcher + phone remote (and its login item, if installed) and removes
# Cockpit from the TV. LG's home was never modified, so Home simply opens it again.
set -uo pipefail
cd "$(dirname "$0")"
ares() {
  if command -v "ares-$1" >/dev/null; then "ares-$1" "${@:2}"
  else npx -y -p @webos-tools/cli "ares-$1" "${@:2}" 2>/dev/null; fi
}

PLIST=~/Library/LaunchAgents/com.tvcockpit.watcher.plist
if [ -f "$PLIST" ]; then
  launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null
  rm -f "$PLIST" && echo "✓ login item removed"
fi
pkill -f "tvcockpit.py" 2>/dev/null && echo "✓ Mac Home watcher + phone remote stopped"
ares install -d lgtv --remove com.tvcockpit.app && echo "✓ Cockpit removed from the TV"
cat <<'EOF'
Home opens LG's home again. Optional, on the TV:
  - delete the Developer Mode app (removes anything installed through it)
  - Network > DNS back to "Set Automatically" if you changed it
EOF
