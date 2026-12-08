"""The "Robot health" card on the Pi dashboard (bridge/pi_robot_health.py, GET /ui/pi/robot-health, the card in
dashboard_pi.html): DW-8.3. A stdlib fake stands in for the voice server's GET /xiaozhi/admin/robot-status.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
# ruff: noqa: F811
from __future__ import annotations

import re
from pathlib import Path

import pytest

from bridge import pi_robot_health as prh
from tests.test_dashboard_pi import (  # noqa: F401  (fixtures)
    AUTH, bridge_app, client, dash, env, hermes, stack, tc,
)

ROOT = Path(__file__).resolve().parents[1]
REPORT = {"internal_free": 61234, "internal_min": 48012, "psram_free": 6123456, "battery": 87, "charging": 1,
          "rssi": -58, "temp_c": 41, "uptime_s": 3600}


def row(age=7, report=None, device="aa:bb:cc:dd:ee:ff"):
    return {"device_id": device, "age_s": age, "report": REPORT if report is None else report}


# --- the formatters ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("n, text", [(None, "n/a"), (0, "0.0 KB"), (61234, "59.8 KB"), (1048575, "1024.0 KB"),
                                     (1048576, "1.0 MB"), (6123456, "5.8 MB")])
def test_DW_8_3_sizes_are_in_human_units(n, text):
    assert prh.size(n) == text


@pytest.mark.parametrize("dbm, text, strength", [(None, "n/a", ""), (-30, "-30 dBm (strong)", "strong"),
                                                 (-60, "-60 dBm (strong)", "strong"), (-61, "-61 dBm (medium)", "medium"),
                                                 (-70, "-70 dBm (medium)", "medium"), (-71, "-71 dBm (weak)", "weak")])
def test_DW_8_3_signal_uses_the_firmware_thresholds(dbm, text, strength):
    assert prh.signal(dbm) == (text, strength)


@pytest.mark.parametrize("s, text", [(None, "n/a"), (0, "0m 00s"), (59, "0m 59s"), (125, "2m 05s"), (3600, "1h 00m"),
                                     (3600 * 26 + 5 * 60 + 59, "26h 05m")])
def test_DW_8_3_uptime_is_hours_and_minutes(s, text):
    assert prh.uptime(s) == text


# --- the view: online, stale, none ---------------------------------------------------------------------------------
def test_DW_8_3_a_fresh_report_is_online_with_every_value():
    v = prh.view([row(7)])
    assert v["state"] == "online" and v["age_s"] == 7 and v["warn"] is False
    assert v["fields"] == {"ram": "59.8 KB free (lowest 46.9 KB)", "psram": "5.8 MB free", "battery": "87% (charging)",
                           "wifi": "-58 dBm (strong)", "temp": "41 °C", "uptime": "1h 00m"}


def test_DW_8_3_the_boundary_is_60_seconds():
    assert prh.view([row(60)])["state"] == "online"
    assert prh.view([row(61)]) == {"state": "offline", "age_s": 61, "fields": {}, "warn": False}


def test_DW_8_3_no_report_yet_is_offline():
    assert prh.view([]) == {"state": "offline", "age_s": None, "fields": {}, "warn": False}


def test_DW_8_3_an_unreachable_server_is_unknown():
    assert prh.view(None)["state"] == "unknown"


def test_DW_8_3_missing_fields_read_na_and_a_weak_signal_warns():
    v = prh.view([row(1, {"internal_free": 100, "rssi": -80, "uptime_s": 5})])
    assert v["fields"] == {"ram": "0.1 KB free", "psram": "n/a", "battery": "n/a", "wifi": "-80 dBm (weak)", "temp": "n/a",
                           "uptime": "0m 05s"} and v["warn"] is True
    assert prh.view([row(1, {"battery": 50, "charging": 0})])["fields"]["battery"] == "50%"


def test_DW_8_3_the_freshest_of_several_devices_wins():
    v = prh.view([row(40, device="old"), row(3, {"uptime_s": 9}, device="new"), row(90, device="older")])
    assert v["age_s"] == 3 and v["fields"]["uptime"] == "0m 09s"


@pytest.mark.parametrize("rows", [[{}], [{"age_s": "7", "report": REPORT}], [{"age_s": 7, "report": "x"}],
                                  [{"age_s": -1, "report": REPORT}], [{"age_s": True, "report": REPORT}], [{"age_s": 7}]])
def test_DW_8_3_odd_rows_are_skipped_not_fatal(rows):
    assert prh.view(rows)["state"] == "offline"


def test_DW_8_3_odd_values_read_na():
    v = prh.view([row(1, {"internal_free": "lots", "internal_min": True, "psram_free": -5, "battery": 101, "charging": 1,
                          "rssi": 0, "temp_c": 1.5, "uptime_s": None})])
    assert v["fields"] == {"ram": "n/a", "psram": "n/a", "battery": "n/a", "wifi": "n/a", "temp": "n/a", "uptime": "n/a"}


# --- the fetch -----------------------------------------------------------------------------------------------------
def test_DW_8_3_fetch_sends_the_admin_token_and_returns_the_rows(stack):
    stack.robot_status = [row(2)]
    url, headers = f"http://127.0.0.1:{stack.port}", {"X-Admin-Token": stack.TOKEN}
    assert prh.fetch(url, headers) == [row(2)]
    assert prh.fetch(url, {"X-Admin-Token": "wrong"}) is None          # 401
    stack.robot_status = None
    assert prh.fetch(url, headers) is None                              # an older server (404)
    assert prh.fetch("", headers) is None
    assert prh.fetch("http://127.0.0.1:1", headers, timeout=0.5) is None   # nothing listening


def test_DW_8_3_fetch_survives_a_reply_that_is_not_the_expected_json(stack, monkeypatch):
    class R:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            if isinstance(self.payload, Exception):
                raise self.payload
            return self.payload
    for payload in (ValueError("not json"), [1, 2], {"devices": "x"}, {"nodevices": []}, {"devices": [1, "a", None]}):
        monkeypatch.setattr(prh.requests, "get", lambda *a, payload=payload, **k: R(payload))
        got = prh.fetch("http://x", {})
        assert got is None or got == []


# --- the card on the page ------------------------------------------------------------------------------------------
def test_DW_8_3_the_page_puts_the_card_beside_the_pi_health_card_with_the_same_refresh(client):
    page = client.get("/ui").text
    health = re.search(r'id="pi-health-card"[^>]*?hx-trigger="([^"]+)"', page, re.S).group(1)
    robot = re.search(r'id="pi-robot-health-card"[^>]*?hx-get="([^"]+)"[^>]*?hx-trigger="([^"]+)"', page, re.S)
    assert robot.group(1) == "/ui/pi/robot-health" and robot.group(2) == health == "load, every 10s"
    assert page.index('id="pi-health-card"') < page.index('id="pi-robot-health-card"') < page.index('id="pi-turns-card"')


def test_DW_8_3_the_card_shows_the_values_and_last_seen(client, stack):
    stack.robot_status = [row(7)]
    html = client.get("/ui/pi/robot-health").text
    assert 'data-robot-health="online"' in html and "last seen 7 s ago" in html
    for text in ("59.8 KB free (lowest 46.9 KB)", "5.8 MB free", "87% (charging)", "-58 dBm (strong)", "41 °C", "1h 00m"):
        assert text in html, text
    assert "Traceback" not in html and "offline" not in html


def test_DW_8_3_a_weak_signal_is_marked(client, stack):
    stack.robot_status = [row(7, {**REPORT, "rssi": -82})]
    html = client.get("/ui/pi/robot-health").text
    assert 'data-robot-health="online-warn"' in html and "text-warning" in html and "-82 dBm (weak)" in html


def test_DW_8_3_a_stale_report_says_offline_and_shows_no_numbers(client, stack):
    stack.robot_status = [row(61)]
    html = client.get("/ui/pi/robot-health").text
    assert 'data-robot-health="offline"' in html and "offline" in html and "last seen 61 s ago" in html
    assert "KB" not in html and "dBm" not in html


def test_DW_8_3_no_report_yet_says_offline(client, stack):
    html = client.get("/ui/pi/robot-health").text
    assert 'data-robot-health="offline"' in html and "no report yet" in html


def test_DW_8_3_an_older_voice_server_does_not_break_the_card(client, stack):
    stack.robot_status = None
    r = client.get("/ui/pi/robot-health")
    assert r.status_code == 200 and 'data-robot-health="unknown"' in r.text and "voice server unreachable" in r.text


def test_DW_8_3_the_card_is_behind_the_login(env, stack):
    assert tc().get("/ui/pi/robot-health").status_code == 401
    assert tc(("owner", "wrong password!!")).get("/ui/pi/robot-health").status_code == 401
    assert tc(AUTH).get("/ui/pi/robot-health").status_code == 200


def test_DW_8_3_html_in_a_value_is_escaped_never_rendered(client, stack, monkeypatch):
    monkeypatch.setattr(prh, "view", lambda rows: {"state": "online", "age_s": 1, "warn": False,
                                                   "fields": {k: "<script>x</script>" for k in ("ram", "psram", "battery", "wifi", "temp", "uptime")}})
    html = client.get("/ui/pi/robot-health").text
    assert "<script>x" not in html and "&lt;script&gt;" in html
