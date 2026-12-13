#!/usr/bin/env bash
# Sync the TV's apps, package the on-TV Cockpit launcher and install it through LG Developer Mode.
#   ./install-tv.sh              # sync + package + install + open it on the TV
#   NO_LAUNCH=1 ./install-tv.sh  # install without switching what's on screen
#
# One-time device setup, after Dev Mode Status + Key Server are ON in the Developer Mode app:
#   npx -y -p @webos-tools/cli ares-setup-device -a lgtv -i "{'host':'<tv-ip>','port':'9922','username':'prisoner'}"
#   npx -y -p @webos-tools/cli ares-novacom --device lgtv --getkey      # type the passphrase the TV shows
#   npx -y -p @webos-tools/cli ares-setup-device -m lgtv -i "{'privatekey':'lgtv_webos','passphrase':'<PASSPHRASE>'}"
set -euo pipefail
cd "$(dirname "$0")"
DEVICE=${DEVICE:-lgtv}
APP_ID=com.tvcockpit.app

ares() {
  if command -v "ares-$1" >/dev/null; then "ares-$1" "${@:2}"
  else npx -y -p @webos-tools/cli "ares-$1" "${@:2}"; fi
}

uv run tvcockpit.py --sync                 # read-only: apps + icons from the TV
rm -rf build && ares package webos-app -o build
ares install -d "$DEVICE" build/${APP_ID}_*.ipk
if [ -z "${NO_LAUNCH:-}" ]; then ares launch -d "$DEVICE" "$APP_ID"; fi
echo "Installed. Open it, then hold 1 on the remote to make it a one-press shortcut."
