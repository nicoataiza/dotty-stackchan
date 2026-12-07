#!/usr/bin/env bash
# Check the stackchan profile on the Pi: provider/model/reasoning, allow-listed toolsets,
# and mode 600 on every .env under ~/.hermes. Exit 1 on any failure. Prints no secrets.
set -uo pipefail
PROFILE="${PROFILE:-stackchan}"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
export PATH="$HOME/.local/bin:$PATH"
fail=0
check() { # name expected actual
  if [[ "$2" == "$3" ]]; then echo "ok   $1 = $3"; else echo "FAIL $1: want '$2' got '$3'"; fail=1; fi
}
get() { hermes -p "$PROFILE" config get "$1" 2>/dev/null | head -1 | sed 's/^ *//'; }

check "model.provider" "deepseek" "$(get model.provider)"
check "model.default" "deepseek-flash" "$(get model.default)"
check "agent.reasoning_overrides" "deepseek-flash: medium" "$(get agent.reasoning_overrides)"
# Expected = the allow-list install.sh wrote (the overlay's list, plus `web` while a search key is set).
want="$(python3 -c 'import sys, yaml; print(" ".join(sorted(yaml.safe_load(open(sys.argv[1]))["platform_toolsets"]["api_server"])))' \
  "$HERMES_HOME/profiles/$PROFILE/config.yaml" 2>/dev/null)"
check "api_server toolsets" "$want" "$(hermes -p "$PROFILE" tools list --platform api_server 2>/dev/null \
  | sed -n 's/^ *✓ enabled  \([A-Za-z0-9_-]*\) .*/\1/p' | sort | tr '\n' ' ' | sed 's/ $//')"
while IFS= read -r f; do
  check "mode of ${f/#$HOME/~}" "600" "$(stat -c %a "$f")"
done < <(find "$HERMES_HOME" -name .env -not -path '*/hermes-agent/*')
exit $fail
