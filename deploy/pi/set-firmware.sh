#!/usr/bin/env bash
# One switch for the robot's firmware, everywhere.   ./set-firmware.sh nous-girl     (after flashing Nous-Girl)
#                                                    ./set-firmware.sh stock          (after restoring the stock backup)
# Sets STACKCHAN_FIRMWARE in deploy/pi/.env, then: re-renders the config (validates the value), copies the value
# into the Hermes `stackchan` profile .env (hermes-profile/install.sh) and restarts the Hermes gateway so the robot
# tools pick it up, saves the voice server log and recreates the containers (the voice server and the dashboard
# both read it from compose). Run ON the Pi as the user that owns ~/.hermes.
# AI-drafted (Claude Sonnet 5.5); human review pending. Secrets are never printed.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
want="${1:-}"
case "$want" in
  stock|nous-girl) ;;
  *) echo "usage: $0 stock|nous-girl" >&2; exit 2 ;;
esac

cd "$HERE"
[[ -f .env ]] || { echo "deploy/pi/.env not found; run install.sh first" >&2; exit 1; }
export PATH="$HOME/.local/bin:$PATH"

tmp="$(mktemp ./.env.XXXXXX)"
trap 'rm -f "$tmp"' EXIT
grep -v '^STACKCHAN_FIRMWARE=' .env > "$tmp" || true
echo "STACKCHAN_FIRMWARE=$want" >> "$tmp"
chmod 600 "$tmp"
mv "$tmp" .env

python3 render_config.py
"$HERE/../../hermes-profile/install.sh"
systemctl --user restart hermes-gateway-stackchan.service

evidence="${STACKCHAN_EVIDENCE_DIR:-$HOME/stackchan-evidence}"
if docker inspect xiaozhi-esp32-server >/dev/null 2>&1; then
  mkdir -p "$evidence"
  log="$evidence/xiaozhi-$(date +%Y%m%d-%H%M%S).log"
  docker logs xiaozhi-esp32-server > "$log" 2>&1 || true
  chmod 600 "$log"
  echo "saved the previous server log to $log"
fi
docker compose up -d --force-recreate
if docker inspect stackchan-dashboard >/dev/null 2>&1; then
  docker compose --profile dashboard up -d --force-recreate dashboard
fi
echo "robot firmware is now $want (voice server, dashboard and Hermes robot tools)"
