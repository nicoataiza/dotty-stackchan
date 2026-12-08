"""deploy/pi/wired-wifi-handoff.sh: the Pi leaves WiFi while a cable is up and returns when it goes.

Runs the real script with a fake nmcli on PATH. AI-drafted (Claude Opus 5.5); human review pending.
"""
import os
import pathlib
import stat
import subprocess

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "deploy" / "pi" / "wired-wifi-handoff.sh"


@pytest.fixture
def rig(tmp_path):
    state = tmp_path / "devices"
    calls = tmp_path / "calls"
    fake = tmp_path / "nmcli"
    fake.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = "-t" ]; then cat "{state}"; exit 0; fi\n'
        f'echo "$*" >> "{calls}"\n'
        'exit "${FAKE_NMCLI_RC:-0}"\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    marks = tmp_path / "marks"

    def run(iface, action, devices, rc=0):
        state.write_text("\n".join(devices) + "\n")
        env = dict(os.environ, NMCLI=str(fake), STACKCHAN_HANDOFF_DIR=str(marks), FAKE_NMCLI_RC=str(rc))
        out = subprocess.run(["sh", str(SCRIPT), iface, action], env=env, capture_output=True, text=True)
        assert out.returncode == 0, out.stderr
        got = calls.read_text().splitlines() if calls.exists() else []
        if calls.exists():
            calls.unlink()
        return got

    run.marks = marks
    return run


WIRED = "eth0:ethernet:connected"
UNPLUGGED = "eth0:ethernet:unavailable"
WIFI_ON = "wlan0:wifi:connected"
WIFI_OFF = "wlan0:wifi:disconnected"


def test_cable_up_disconnects_wifi_and_remembers_it(rig):
    assert rig("eth0", "up", [WIRED, WIFI_ON]) == ["device disconnect wlan0"]
    assert (rig.marks / "wlan0").exists()


def test_wifi_coming_up_while_wired_is_disconnected_again(rig):
    # boot order: the cable came up first, WiFi autoconnected after
    assert rig("wlan0", "up", [WIRED, WIFI_ON]) == ["device disconnect wlan0"]


def test_cable_unplugged_reconnects_only_the_wifi_it_took_down(rig):
    rig("eth0", "up", [WIRED, WIFI_ON])
    assert rig("eth0", "down", [UNPLUGGED, WIFI_OFF]) == ["device connect wlan0"]
    assert not (rig.marks / "wlan0").exists()
    assert rig("eth0", "down", [UNPLUGGED, WIFI_OFF]) == []      # nothing left to restore


def test_pre_down_of_the_cable_counts_as_gone(rig):
    rig("eth0", "up", [WIRED, WIFI_ON])
    assert rig("eth0", "pre-down", [WIRED, WIFI_OFF]) == ["device connect wlan0"]


def test_without_a_cable_a_wifi_the_user_turned_off_stays_off(rig):
    assert rig("wlan0", "down", [UNPLUGGED, WIFI_OFF]) == []


def test_failed_reconnect_falls_back_to_autoconnect(rig):
    rig("eth0", "up", [WIRED, WIFI_ON])
    assert rig("eth0", "down", [UNPLUGGED, WIFI_OFF], rc=1) == [
        "device connect wlan0", "device set wlan0 autoconnect yes"]


@pytest.mark.parametrize("action", ["dhcp4-change", "hostname", "vpn-up", ""])
def test_unrelated_events_do_nothing(rig, action):
    assert rig("eth0", action, [WIRED, WIFI_ON]) == []


def test_cable_still_connecting_does_not_drop_wifi(rig):
    assert rig("eth0", "up", ["eth0:ethernet:connecting (getting IP configuration)", WIFI_ON]) == []
