#!/usr/bin/env bash
# Owner-run, ON the Pi: log in to AnkiWeb once so Jenny can review your flashcards.
#
#   deploy/pi/anki-login.sh
#
# It asks for your AnkiWeb email and password (the password is hidden). The password is handed to the anki library
# to obtain a sync key and is never stored; only the key lands in the Hermes profile .env (mode 600), and the
# key is never printed. Then it does the FIRST SYNC, which can only download (AnkiWeb overwrites the Pi's local
# copy; nothing is ever uploaded as a whole), prints your decks and due counts, and switches the Anki tools on
# (hermes-profile/install.sh + a gateway restart). Safe to rerun: it replaces the key and syncs again.
#
# Environment: PROFILE (default stackchan), HERMES_HOME (default ~/.hermes), STACKCHAN_ANKI_DIR (local profile).
# ANKI_LOGIN_NO_ENABLE=1 skips the install/restart step. Extra arguments (--endpoint URL for a local test
# server, --data-dir DIR) go to the login program.
#
# AI-drafted (Claude Sonnet 5.5); human review pending.
set -euo pipefail

PROFILE="${PROFILE:-stackchan}"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
export PATH="$HOME/.local/bin:$PATH"
[[ "$PROFILE" =~ ^[a-z0-9]+$ ]] || { echo "PROFILE must be lowercase alphanumeric" >&2; exit 1; }

# uv: on PATH, or the copy Hermes installed for itself.
UV="$(command -v uv || true)"
[[ -n "$UV" ]] || UV="$(ls "$HERMES_HOME"/tools/uv-*/uv "$HOME"/.hermes/tools/uv-*/uv 2>/dev/null | sort -V | tail -1 || true)"
[[ -x "$UV" ]] || { echo "uv not found (expected on PATH or under ~/.hermes/tools)" >&2; exit 1; }

PROFILE_DIR="$HERMES_HOME/profiles/$PROFILE"
[[ -d "$PROFILE_DIR" ]] || { echo "profile $PROFILE not found; run hermes-profile/install.sh first" >&2; exit 1; }

# The local collection directory is private (mode 700) and lives outside the repo; the program creates it.
PYTHONPATH="$REPO/hermes-mcp/anki" "$UV" run --no-project --quiet --python 3.13 --with 'anki>=25,<27' \
  python -m stackchan_anki.login --env-file "$PROFILE_DIR/.env" "$@"

if [[ -n "${ANKI_LOGIN_NO_ENABLE:-}" ]]; then
  echo "Skipped enabling the Anki tools (ANKI_LOGIN_NO_ENABLE is set)."
  exit 0
fi
PROFILE="$PROFILE" HERMES_HOME="$HERMES_HOME" "$REPO/hermes-profile/install.sh"
systemctl --user restart "hermes-gateway-$PROFILE"
echo "Anki is on. Say: \"let's review my flashcards\"."
