#!/usr/bin/env bash
# Host helper for the dashboard's Pi health card: writes `vcgencmd get_throttled` to data/health/throttled
# every 10 s. /dev/vcio is not given to containers, so the dashboard reads this file; a file older than
# 2 minutes shows as "n/a". Run by the stackchan-pi-health user unit that install.sh creates.
set -euo pipefail
OUT="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/data/health}"
mkdir -p "$OUT"
while :; do
  if word="$(vcgencmd get_throttled 2>/dev/null)" && [[ "$word" =~ ^throttled=0x[0-9a-fA-F]+$ ]]; then
    printf '%s\n' "$word" > "$OUT/throttled.tmp" && mv -f "$OUT/throttled.tmp" "$OUT/throttled"
  fi
  sleep 10
done
