#!/usr/bin/env bash
# One-time: connect this Mac to the TV's Developer Mode.
# Run after Dev Mode Status + Key Server are ON in the TV's Developer Mode app.
#   ./devmode-setup.sh        # asks once for the 6-character passphrase the TV shows
set -euo pipefail
TV=${TV:?usage: TV=<tv-ip> ./devmode-setup.sh}

ares() {
  if command -v "ares-$1" >/dev/null; then "ares-$1" "${@:2}"
  else npx -y -p @webos-tools/cli "ares-$1" "${@:2}"; fi
}

ares setup-device -a lgtv -i "{'host':'$TV','port':'9922','username':'prisoner'}" 2>/dev/null \
  || ares setup-device -m lgtv -i "{'host':'$TV','port':'9922','username':'prisoner'}"
read -r -s -p "Passphrase shown in the TV's Developer Mode app: " PASS; echo
ares novacom --device lgtv --getkey --passphrase "$PASS"   # fetches the SSH key and stores the passphrase
ares device --system-info -d lgtv                           # proves the Mac can reach Developer Mode
echo "✓ Connected. Next: ./install-tv.sh"
