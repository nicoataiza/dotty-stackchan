#!/usr/bin/env bash
# Host helper for the dashboard's "Add WiFi" form: adds a WiFi network to the Pi's NetworkManager.
# Run by the stackchan-pi-wifi user unit that install.sh creates (polkit rule: wifi-polkit.rules).
#
# File contract (folder data/wifi/, mode 700, files 600; the dashboard mounts it as /data/wifi):
#   request.json  written by the dashboard (atomic rename):
#                 {"id": str, "ssid": str, "password": str, "anchor"?: bool}
#                 anchor=true saves the profile at autoconnect priority -10 (the phone-hotspot travel
#                 anchor, used only when no venue network is in range); otherwise priority 0.
#   result.json   written here within ~1 s, replacing any earlier one:
#                 {"id": str, "ok": bool, "error"?: "current_network"|"invalid_ssid"|"invalid_password"|
#                  "invalid_request"|"nmcli_failed"}
# The request is deleted as soon as it is read. Rules (same vectors as the robot and the dashboard,
# tests/fixtures/wifi_credential_cases.json): SSID 1-32 bytes, no NUL; password empty (open network)
# or 8-63 printable ASCII. An SSID that is the ACTIVE connection is refused; one matching a saved,
# inactive profile has that profile updated; otherwise a new autoconnect profile is added.
# The password reaches nmcli on stdin (a `connection edit` script), never in argv. Beyond the shared vectors,
# nmcli's editor cannot carry an SSID or password with leading/trailing blanks, or an SSID with CR/LF: those are
# refused as invalid_ssid / invalid_password rather than saved altered. Logs carry only
# the SSID and the outcome. Usage: wifi-helper.sh [DIR] [--once]   (--once: handle one pass and exit)
set -uo pipefail
export LC_ALL=C
umask 077
DIR="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/data/wifi}"
ONCE="${2:-}"
MAX_REQUEST_BYTES=4096

log() { printf 'wifi-helper: %s\n' "$*" >&2; }

# JSON parse + type check. Stdin: request body. Stdout (NUL-separated): status, id, ssid, password, anchor.
# status is "ok" or an error code; id is "" unless it was a usable string.
parse_request() {
  python3 -I -c '
import json, sys
def out(status, i="", s="", p="", a=""):
    sys.stdout.buffer.write("\0".join((status, i, s, p, a)).encode("utf-8") + b"\0")
    sys.exit(0)
try:
    d = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    if not isinstance(d, dict):
        out("invalid_request")
    i, s, p, a = d.get("id"), d.get("ssid"), d.get("password"), d.get("anchor", False)
    if not (isinstance(i, str) and len(i) <= 128 and isinstance(s, str) and isinstance(p, str) and isinstance(a, bool)):
        out("invalid_request", i if isinstance(i, str) and len(i) <= 128 else "")
    if "\0" in s:
        out("invalid_ssid", i)
    if "\0" in p:
        out("invalid_password", i)
    out("ok", i, s, p, "1" if a else "")
except Exception:
    out("invalid_request")
'
}

write_result() {   # id ok error
  python3 -I -c '
import json, sys
i, ok, err = sys.argv[1:4]
r = {"id": i, "ok": ok == "1"}
if err:
    r["error"] = err
print(json.dumps(r))
' "$1" "$2" "$3" > "$DIR/result.json.tmp" && mv -f "$DIR/result.json.tmp" "$DIR/result.json"
}

wifi_uuids() { nmcli -t -f UUID,TYPE connection show "$@" 2>/dev/null | sed -n 's/^\(.*\):802-11-wireless$/\1/p'; }
ssid_of() { nmcli --escape no -g 802-11-wireless.ssid connection show uuid "$1" 2>/dev/null; }

# Prints the UUID of a saved profile for $1 (active=1 -> only active ones); empty when none.
find_profile() {
  local want="$1" scope="$2" u
  while IFS= read -r u; do
    [[ -n "$u" && "$(ssid_of "$u")" == "$want" ]] && { printf '%s' "$u"; return; }
  done < <(if [[ "$scope" == active ]]; then wifi_uuids --active; else wifi_uuids; fi)
}

# nmcli's interactive editor is the only way to hand it a password without argv/`--ask` prompts (on trixie
# `--ask` asks for the interface name first and eats the password line). It takes the REST of the line as the
# value (spaces, quotes and backslashes are literal) but strips leading/trailing whitespace and treats a newline
# as a new command, so handle_request refuses SSIDs/passwords it cannot carry (invalid_ssid / invalid_password).
# `save` asks "Do you still want to save? (yes/no)" when autoconnect=yes and eats the next line as the answer;
# the extra `yes` is a harmless unknown command if the prompt does not appear. Exit codes are not trusted: the
# profile is read back (verify_profile).
edit_profile() {   # target-args... ; script on stdin
  nmcli connection edit "$@" >/dev/null 2>&1
  return 0
}

profile_script() {   # ssid password prio new(1|"")
  local ssid="$1" pw="$2" prio="$3" new="$4" s=""
  if [[ -n "$new" ]]; then s=$'set connection.id '"$ssid"$'\nset 802-11-wireless.ssid '"$ssid"$'\n'; fi
  if [[ -z "$pw" ]]; then [[ -z "$new" ]] && s+=$'remove wifi-sec\n'
  else s+=$'set wifi-sec.key-mgmt wpa-psk\nset wifi-sec.psk '"$pw"$'\n'; fi
  printf '%sset connection.autoconnect yes\nset connection.autoconnect-priority %s\nsave\nyes\nquit\n' "$s" "$prio"
}

# 0 when the saved profile for $1 now has autoconnect yes, priority $3 and the PSK $2 (empty = open).
verify_profile() {
  local ssid="$1" pw="$2" prio="$3" uuid auto got_prio got_psk
  uuid="$(find_profile "$ssid" saved)"; [[ -n "$uuid" ]] || return 1
  { read -r got_prio; read -r auto; } < <(nmcli --escape no -g connection.autoconnect-priority,connection.autoconnect connection show uuid "$uuid" 2>/dev/null)
  got_psk="$(nmcli -s --escape no -g 802-11-wireless-security.psk connection show uuid "$uuid" 2>/dev/null)"
  [[ "$got_prio" == "$prio" && "$auto" == yes && "$got_psk" == "$pw" ]]
}

add_network() {   # ssid password prio -> 0 on success; password only on stdin
  profile_script "$1" "$2" "$3" 1 | edit_profile type wifi
  verify_profile "$1" "$2" "$3"
}

update_network() {   # ssid uuid password prio
  profile_script "$1" "$3" "$4" "" | edit_profile uuid "$2"
  verify_profile "$1" "$3" "$4"
}

handle_request() {
  local file="$DIR/request.json" body status id ssid pw anchor prio=0 uuid err=""
  if [[ -L "$file" || ! -f "$file" ]]; then rm -f -- "$file"; return; fi
  body="$(head -c $((MAX_REQUEST_BYTES + 1)) -- "$file")"
  rm -f -- "$file"
  local -a f
  if (( ${#body} > MAX_REQUEST_BYTES )); then f=(invalid_request "" "" "" "")
  else mapfile -d '' -t f < <(printf '%s' "$body" | parse_request); fi
  body=""
  status="${f[0]:-invalid_request}"; id="${f[1]:-}"; ssid="${f[2]:-}"; pw="${f[3]:-}"; anchor="${f[4]:-}"
  if [[ "$status" == ok ]]; then
    if (( ${#ssid} < 1 || ${#ssid} > 32 )) || [[ "$ssid" == [[:blank:]]* || "$ssid" == *[[:blank:]] || "$ssid" == *[$'\r\n']* ]]; then status=invalid_ssid
    elif [[ "$pw" == [[:blank:]]* || "$pw" == *[[:blank:]] ]]; then status=invalid_password
    elif [[ -n "$pw" ]] && { (( ${#pw} < 8 || ${#pw} > 63 )) || [[ ! "$pw" =~ ^[\ -~]+$ ]]; }; then status=invalid_password
    fi
  fi
  if [[ "$status" != ok ]]; then err="$status"
  else
    [[ -n "$anchor" ]] && prio=-10
    if [[ -n "$(find_profile "$ssid" active)" ]]; then err=current_network
    else
      uuid="$(find_profile "$ssid" saved)"
      if [[ -n "$uuid" ]]; then update_network "$ssid" "$uuid" "$pw" "$prio" || err=nmcli_failed
      else add_network "$ssid" "$pw" "$prio" || err=nmcli_failed; fi
    fi
  fi
  pw=""
  log "ssid=$(printf '%q' "$ssid") outcome=${err:-ok}"
  write_result "$id" "$([[ -z "$err" ]] && echo 1 || echo 0)" "$err"
}

mkdir -p -m 700 -- "$DIR" && chmod 700 -- "$DIR" || { log "cannot prepare $DIR"; exit 1; }
rm -f -- "$DIR"/*.tmp
while :; do
  handle_request
  [[ "$ONCE" == --once ]] && exit 0
  sleep 1
done
