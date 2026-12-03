#!/usr/bin/env bash
# Create or update the `stackchan` Hermes profile. Run ON the Pi, as the user that owns ~/.hermes.
# Idempotent: a second run leaves config.yaml, SOUL.md and .env untouched.
#
#   hermes-profile/install.sh            # apply overlay, verify toolsets
#   PROFILE=stackchan HERMES_HOME=~/.hermes hermes-profile/install.sh
#
# AI-drafted (Claude Sonnet 5.5); human review pending. Secrets are never printed.
set -euo pipefail

PROFILE="${PROFILE:-stackchan}"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PATH="$HOME/.local/bin:$PATH"

command -v hermes >/dev/null || { echo "hermes CLI not found on PATH (expected ~/.local/bin/hermes)" >&2; exit 1; }
python3 -c 'import yaml' 2>/dev/null || { echo "python3 needs PyYAML (apt install python3-yaml)" >&2; exit 1; }
[[ "$PROFILE" =~ ^[a-z0-9]+$ ]] || { echo "PROFILE must be lowercase alphanumeric" >&2; exit 1; }

PROFILE_DIR="$HERMES_HOME/profiles/$PROFILE"
if [[ ! -d "$PROFILE_DIR" ]]; then
  echo "creating profile $PROFILE"
  # --no-credentials: nothing is cloned from the default profile; apply_overlay.py copies
  # only the DeepSeek key. --no-skills keeps the skills index out of the prompt.
  hermes profile create "$PROFILE" --no-alias --no-skills --no-credentials \
    --description "StackChan robot voice brain" >/dev/null
fi

python3 "$HERE/apply_overlay.py" --profile-dir "$PROFILE_DIR" --src "$HERE" \
  --default-env "$HERMES_HOME/.env"

chmod 600 "$PROFILE_DIR/.env" "$PROFILE_DIR/config.yaml"
find "$HERMES_HOME" -name .env -not -path '*/hermes-agent/*' -exec chmod 600 {} +

# Verify what Hermes actually enables for the API server against the allow-list.
want="$(python3 - "$HERE/stackchan/config.overlay.yaml" <<'PY'
import sys, yaml
print("\n".join(sorted(yaml.safe_load(open(sys.argv[1]))["platform_toolsets"]["api_server"])))
PY
)"
got="$(hermes -p "$PROFILE" tools list --platform api_server 2>/dev/null \
  | sed -n 's/^ *✓ enabled  \([A-Za-z0-9_-]*\) .*/\1/p' | sort)"
echo "allow-list : $(echo "$want" | tr '\n' ' ')"
echo "enabled    : $(echo "$got" | tr '\n' ' ')"
if [[ "$want" != "$got" ]]; then
  echo "MISMATCH: enabled built-in toolsets differ from the allow-list" >&2
  exit 1
fi
echo "profile $PROFILE ready: $PROFILE_DIR"
