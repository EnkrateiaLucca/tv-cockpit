#!/usr/bin/env bash
# Optional: run the phone remote + Home watcher at login (macOS LaunchAgent).
#   ./autostart.sh        # install and start
#   ./restore.sh          # removes it again
set -euo pipefail
cd "$(dirname "$0")"
UV=$(command -v uv) || { echo "uv not found: https://docs.astral.sh/uv/"; exit 1; }
PLIST=~/Library/LaunchAgents/com.tvcockpit.watcher.plist
LOG=~/Library/Logs/tvcockpit.log
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.tvcockpit.watcher</string>
  <key>ProgramArguments</key>
  <array><string>$UV</string><string>run</string><string>--script</string><string>$PWD/tvcockpit.py</string></array>
  <key>WorkingDirectory</key><string>$PWD</string>
  <key>EnvironmentVariables</key>
  <dict><key>PYTHONUNBUFFERED</key><string>1</string><key>PATH</key><string>$(dirname "$UV"):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
PL
launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "✓ starts at login. Log: $LOG"
echo "  First run: allow Python on the local network (System Settings → Privacy & Security → Local Network)."
