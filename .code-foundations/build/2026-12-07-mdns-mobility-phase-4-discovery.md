# Discovery + Design: Phase 4 - Pi WiFi host helper

## Files Found
pi-health.sh + its unit in install.sh (pattern), compose.yml (dashboard volumes), tests/test_deploy_pi.py, robot BOUNDARY VECTORS in test_hg_wifi_add.cc. tests/fixtures did not exist.

## Current State / Gaps
- Pi: nmcli 1.52.1, bash 5.2, python3 present, NO jq (so JSON parsing uses `python3 -I`). Profiles are netplan-generated (`netplan-wlan0-<HOME_SSID_5G>`, `netplan-eth0`); /etc/NetworkManager/system-connections is root-only, so profiles added by nmcli persist there independent of netplan (not probed with writes).
- polkit action needed: `org.freedesktop.NetworkManager.settings.modify.system` (confirmed via pkaction). Also covers delete (cannot be split).
- Password transport: `nmcli --ask connection add` (stdin) for new; `nmcli connection edit uuid U` with a stdin script for update. Neither is verifiable without the real nmcli write (DW-4.2 checks add only; update path unverified on-device).

## DW Verification
| DW-ID | Status | Tests |
|---|---|---|
| DW-4.1 | COVERED | tests/test_pi_wifi_helper.py (accept, update, refuse-current, shared vectors, malformed, wrong types, nmcli failure, stale result, hygiene) |
| DW-4.2 | PENDING owner sudo | polkit rule install, then ad hoc probe |

## Design
- `wifi-helper.sh [DIR] [--once]`: poll 1 s; request read (4 KiB cap, symlinks refused) and deleted at once; python3 parses/type-checks only; length/charset rules in bash (LC_ALL=C, bytes); result via tmp+mv.
- Anchor: optional `"anchor": true` in the request -> autoconnect-priority -10, default 0.
