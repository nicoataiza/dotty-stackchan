#!/bin/sh
# NetworkManager dispatcher: while an Ethernet cable is connected, keep the Pi off WiFi.
#
# Why: with the Pi on both, avahi announces two addresses for stackchan-pi.local and the robot may pick
# the WiFi one, so every audio and camera packet still crosses the air twice (robot -> router -> Pi).
# Wired, it crosses once. Unplug the cable and WiFi comes straight back, so travel (hotspot, venue WiFi)
# works as before.
#
# Fails safe: only a WiFi link this script disconnected is reconnected, the marker lives in /run (gone
# at boot) and `nmcli device disconnect` does not survive a reboot, so a reboot without the cable always
# comes up on WiFi. The robot needs nothing: a failed connect drops her cached address and she resolves
# stackchan-pi.local again.
#
# Install (sudo, once):
#   sudo install -m 755 -o root -g root deploy/pi/wired-wifi-handoff.sh \
#     /etc/NetworkManager/dispatcher.d/70-stackchan-wired-wifi
# Remove: sudo rm /etc/NetworkManager/dispatcher.d/70-stackchan-wired-wifi && nmcli device connect wlan0
#
# Caveat: a cable into a different network than the robot's WiFi (a separate switch, a venue port) cuts
# the Pi off from her. Unplug it, or remove this script, in that case.
# AI-drafted (Claude Opus 5.5); human review pending.

ACTION="$2"
MARK_DIR="${STACKCHAN_HANDOFF_DIR:-/run/stackchan-wired-wifi}"
NMCLI="${NMCLI:-nmcli}"

case "$ACTION" in
    up|down|pre-down|connectivity-change) ;;
    *) exit 0 ;;
esac

log() { logger -t stackchan-wired-wifi "$1" 2>/dev/null || true; }

devices=$("$NMCLI" -t -f DEVICE,TYPE,STATE device 2>/dev/null) || exit 0

# A cable counts only once NetworkManager has it fully up (address assigned); "connecting" does not.
wired_up=$(printf '%s\n' "$devices" | awk -F: '$2=="ethernet" && $3=="connected" {print $1; exit}')
# A pre-down for the wired device means it is going away now: treat it as gone.
if [ "$ACTION" = "pre-down" ] && [ "$1" = "$wired_up" ]; then
    wired_up=""
fi

if [ -n "$wired_up" ]; then
    printf '%s\n' "$devices" | awk -F: '$2=="wifi" && ($3=="connected" || $3 ~ /^connecting/) {print $1}' |
    while read -r wifi; do
        [ -n "$wifi" ] || continue
        mkdir -p "$MARK_DIR" && : > "$MARK_DIR/$wifi"
        if "$NMCLI" device disconnect "$wifi" >/dev/null 2>&1; then
            log "cable up on $wired_up: WiFi $wifi disconnected"
        else
            log "cable up on $wired_up: could not disconnect WiFi $wifi"
        fi
    done
else
    for mark in "$MARK_DIR"/*; do
        [ -e "$mark" ] || continue
        wifi=$(basename "$mark")
        rm -f "$mark"
        if "$NMCLI" device connect "$wifi" >/dev/null 2>&1; then
            log "no cable: WiFi $wifi reconnected"
        else
            log "no cable: WiFi $wifi reconnect failed (autoconnect will keep trying)"
            "$NMCLI" device set "$wifi" autoconnect yes >/dev/null 2>&1 || true
        fi
    done
fi
exit 0
