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
check "agent.reasoning_overrides" "deepseek-flash: low" "$(get agent.reasoning_overrides)"
check "api_server toolsets" "memory" "$(hermes -p "$PROFILE" tools list --platform api_server 2>/dev/null \
  | sed -n 's/^ *✓ enabled  \([A-Za-z0-9_-]*\) .*/\1/p' | sort | tr '\n' ' ' | sed 's/ $//')"
while IFS= read -r f; do
  check "mode of ${f/#$HOME/~}" "600" "$(stat -c %a "$f")"
done < <(find "$HERMES_HOME" -name .env -not -path '*/hermes-agent/*')
exit $fail
