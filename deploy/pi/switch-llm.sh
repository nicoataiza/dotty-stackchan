#!/usr/bin/env bash
# Switch the Pi voice brain in one step.   ./switch-llm.sh OpenAICompat      (rollback: stock provider -> Hermes)
#                                          ./switch-llm.sh HermesVoiceLLM    (router + direct tools + Hermes)
# Sets LLM_PROVIDER in deploy/pi/.env, re-renders the config, saves the server log, recreates the container
# (the rendered config is a single-file bind mount, so only a recreate picks it up). Hermes is not touched.
# AI-drafted (Claude Sonnet 5.5); human review pending. Secrets are never printed.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
want="${1:-}"
case "$want" in
  HermesVoiceLLM|OpenAICompat) ;;
  *) echo "usage: $0 HermesVoiceLLM|OpenAICompat" >&2; exit 2 ;;
esac

cd "$HERE"
[[ -f .env ]] || { echo "deploy/pi/.env not found; run install.sh first" >&2; exit 1; }

tmp="$(mktemp ./.env.XXXXXX)"
trap 'rm -f "$tmp"' EXIT
grep -v '^LLM_PROVIDER=' .env > "$tmp" || true
echo "LLM_PROVIDER=$want" >> "$tmp"
chmod 600 "$tmp"
mv "$tmp" .env

python3 render_config.py

evidence="${STACKCHAN_EVIDENCE_DIR:-$HOME/stackchan-evidence}"
if docker inspect xiaozhi-esp32-server >/dev/null 2>&1; then
  mkdir -p "$evidence"
  log="$evidence/xiaozhi-$(date +%Y%m%d-%H%M%S).log"
  docker logs xiaozhi-esp32-server > "$log" 2>&1 || true
  chmod 600 "$log"
  echo "saved the previous server log to $log"
fi
docker compose up -d --force-recreate
echo "voice brain is now $want"
