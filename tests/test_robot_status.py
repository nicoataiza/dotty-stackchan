"""The robot's status header on the Pi (custom-providers/xiaozhi-patches/robot_apps.py + the two routes in http_server.py):
DW-8.2. ``X-HG-Status`` rides on her focus-timer poll; the parser is strict and total, the registry keeps the latest report
per device in memory, GET /xiaozhi/admin/robot-status (admin token) returns it with its age. Untrusted LAN input: the raw
header is never logged and a request that fails the Device-Id gate is ignored.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import asyncio
import logging

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests import test_focus_timer_endpoint as fte

ra, hs = fte.ra, fte.hs
ADMIN = {"X-Admin-Token": "s3cret-admin"}
FULL = "v=1;if=61234;im=48012;pf=6123456;bat=87;chg=1;rssi=-58;t=41;up=3600"
FULL_REPORT = {"internal_free": 61234, "internal_min": 48012, "psram_free": 6123456, "battery": 87, "charging": 1,
               "rssi": -58, "temp_c": 41, "uptime_s": 3600}
parse = ra.parse_status_header


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


# --- the parser: DW-8.2 ----------------------------------------------------------------------------------------
def test_DW_8_2_a_full_header_parses_to_named_integers():
    assert parse(FULL) == FULL_REPORT


def test_DW_8_2_the_header_the_robot_sends_without_a_battery_parses():
    assert parse("v=1;if=100;im=90;pf=5;rssi=-70;t=-5;up=0") == {
        "internal_free": 100, "internal_min": 90, "psram_free": 5, "rssi": -70, "temp_c": -5, "uptime_s": 0}


def test_DW_8_2_boundaries_are_inclusive():
    assert parse("v=1;if=0;im=1073741824;bat=100;chg=0;rssi=-127;t=-40;up=2147483647") == {
        "internal_free": 0, "internal_min": 1073741824, "battery": 100, "charging": 0, "rssi": -127, "temp_c": -40,
        "uptime_s": 2147483647}
    assert parse("v=1;rssi=-1;t=150") == {"rssi": -1, "temp_c": 150}


@pytest.mark.parametrize("bad", [
    "", "v=1", "v=1;", ";v=1;up=1", "v=2;up=1", "up=1;v=1", "up=1", "V=1;up=1", "v=1;;up=1",   # shape / version / nothing known
    "v=1;up=1;up=2",                       # duplicate known key
    "v=1;x=1;x=2;up=1",                    # duplicate unknown key
    "v=1;v=1;up=1",                        # duplicate version
    "v=1;up", "v=1;=5", "v=1;up=", "v=1;up==1", "v=1;up=1=2",   # malformed token
    "v=1;up=abc", "v=1;up=1.5", "v=1;up=+5", "v=1;up= 5", "v=1;up=5 ", "v=1;up=0x10", "v=1;up=1e3", "v=1;up=007",
    "v=1;up=-0", "v=1;up=99999999999999999999", "v=1;up=-", "v=1;up=٥",   # non-integers, leading zeros, huge, non-ASCII digit
    "v=1;if=-1", "v=1;if=1073741825", "v=1;bat=101", "v=1;bat=-1", "v=1;chg=2", "v=1;rssi=0", "v=1;rssi=-128",
    "v=1;t=151", "v=1;t=-41", "v=1;up=2147483648",   # out of range
    "v=1;up=1;Bad=1", "v=1;up=1;k-ey=1", "v=1;up=1;toolongkey1=1", "v=1;up=1;x=a b", "v=1;up=1;x=" + "a" * 17,   # unknown but malformed
    "v=1;up=1\r\nX-Evil: 1", "v=1;up=1\n", "v=1;up=1\x00", "v=1;up=1;é=1",
    "v=1;" + ";".join(f"k{i}=1" for i in range(16)),     # too many tokens
    "v=1;up=1;" + "x" * 300,                              # over the length cap
])
def test_DW_8_2_anything_malformed_is_refused_whole(bad):
    assert parse(bad) is None


@pytest.mark.parametrize("not_text", [None, 5, 5.0, b"v=1;up=1", ["v=1;up=1"], {"v": 1}, object()])
def test_DW_8_2_a_non_string_never_raises(not_text):
    assert parse(not_text) is None


def test_DW_8_2_unknown_well_formed_keys_are_ignored_for_a_newer_firmware():
    assert parse("v=1;up=5;fut=12;new_key=a.b-c;z=") == {"uptime_s": 5}
    assert parse("v=1;fut=1") is None            # nothing she knows: no report


def test_DW_8_2_the_length_cap_is_exact():
    ok = "v=1;up=5;k=" + "a" * 16
    assert len(ok) <= ra.STATUS_MAX_LEN and parse(ok) == {"uptime_s": 5}
    pad = "v=1;up=5;" + ";".join(f"k{i}=1" for i in range(13))
    assert len(pad) <= ra.STATUS_MAX_LEN and parse(pad) == {"uptime_s": 5}
    assert parse("v=1;up=5;" + "k=" + "a" * ra.STATUS_MAX_LEN) is None


def test_the_firmware_ranges_and_the_server_ranges_are_the_same_table():
    """hg_status_logic.h (in robot-status.patch) and STATUS_FIELDS must agree: pinned in test_robot_status_patch.py too."""
    assert {k: v[1:] for k, v in ra.STATUS_FIELDS.items()} == {
        "if": (0, 1 << 30), "im": (0, 1 << 30), "pf": (0, 1 << 30), "bat": (0, 100), "chg": (0, 1), "rssi": (-127, -1),
        "t": (-40, 150), "up": (0, 2**31 - 1)}


# --- the registry ------------------------------------------------------------------------------------------------
def test_DW_8_2_the_registry_keeps_the_latest_report_and_its_age():
    clock = Clock()
    reg = ra.RobotStatusRegistry(clock)
    assert reg.snapshot() == []
    assert reg.offer("AA:BB", [FULL])
    clock.now += 12.9
    assert reg.snapshot() == [{"device_id": "aa:bb", "age_s": 12, "report": FULL_REPORT}]
    assert reg.offer("aa:bb", ["v=1;up=4000"])                   # same device, any case: replaced, age restarts
    assert reg.snapshot() == [{"device_id": "aa:bb", "age_s": 0, "report": {"uptime_s": 4000}}]


def test_DW_8_2_a_bad_report_keeps_the_previous_one():
    reg = ra.RobotStatusRegistry(Clock())
    reg.offer("a", [FULL])
    assert not reg.offer("a", ["v=1;up=abc"])
    assert reg.snapshot()[0]["report"] == FULL_REPORT


@pytest.mark.parametrize("values", [[], [FULL, FULL], [FULL, "junk"]])
def test_DW_8_2_none_or_repeated_headers_store_nothing(values):
    reg = ra.RobotStatusRegistry(Clock())
    assert not reg.offer("a", values) and reg.snapshot() == []


def test_DW_8_2_a_malformed_device_id_stores_nothing():
    reg = ra.RobotStatusRegistry(Clock())
    for bad in ("", "x" * 65, "a b", "a/b", "é"):
        assert not reg.offer(bad, [FULL])
    assert reg.snapshot() == []


def test_DW_8_2_the_registry_is_bounded_and_drops_the_oldest():
    clock = Clock()
    reg = ra.RobotStatusRegistry(clock, max_devices=3)
    for n in range(5):
        reg.offer(f"dev{n}", [FULL])
        clock.now += 1
    assert [r["device_id"] for r in reg.snapshot()] == ["dev4", "dev3", "dev2"]     # newest first
    assert ra.STATUS_MAX_DEVICES <= 8


def test_the_snapshot_never_goes_negative_if_the_clock_steps_back_and_is_a_copy():
    clock = Clock()
    reg = ra.RobotStatusRegistry(clock)
    reg.offer("a", [FULL])
    clock.now -= 50
    rows = reg.snapshot()
    assert rows[0]["age_s"] == 0
    rows[0]["report"]["battery"] = -999
    assert reg.snapshot()[0]["report"] == FULL_REPORT


# --- the routes ----------------------------------------------------------------------------------------------------
@pytest.fixture
def server(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(hs, "_dotty_seen", ra.SeenRegistry(clock))
    monkeypatch.setattr(hs, "_dotty_status", ra.RobotStatusRegistry(clock))
    monkeypatch.setattr(hs, "_dotty_active_connections", {})
    monkeypatch.setenv("DOTTY_ADMIN_TOKEN", "s3cret-admin")
    monkeypatch.delenv("STACKCHAN_FOCUS_TIMER_FILE", raising=False)
    return clock


def drive(steps, auth=None):
    async def go():
        srv = fte.make_server(auth)
        app = web.Application(middlewares=[hs._dotty_admin_auth_middleware])
        app.add_routes([web.get(fte.ROUTE, srv._dotty_focus_timer), web.get("/xiaozhi/admin/robot-status", srv._dotty_robot_status)])
        async with TestClient(TestServer(app)) as c:
            return await steps(c)
    return asyncio.run(go())


def test_DW_8_2_a_poll_with_the_header_is_listed_with_its_age(server):
    async def steps(c):
        assert (await c.get(fte.ROUTE, headers={**fte.MAC, "X-HG-Status": FULL})).status == 200
        server.now += 7.2
        r = await c.get("/xiaozhi/admin/robot-status", headers=ADMIN)
        return r.status, dict(r.headers), await r.json()
    status, headers, body = drive(steps)
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert body == {"devices": [{"device_id": "aa:bb:cc:dd:ee:ff", "age_s": 7, "report": FULL_REPORT}]}


def test_DW_8_2_the_read_route_needs_the_admin_token(server):
    async def steps(c):
        await c.get(fte.ROUTE, headers={**fte.MAC, "X-HG-Status": FULL})
        none = await c.get("/xiaozhi/admin/robot-status")
        wrong = await c.get("/xiaozhi/admin/robot-status", headers={"X-Admin-Token": "nope"})
        return none.status, wrong.status, await none.text(), await wrong.text()
    s1, s2, t1, t2 = drive(steps)
    assert (s1, s2) == (401, 401) and "61234" not in t1 + t2


def test_DW_8_2_empty_until_a_robot_reports(server):
    async def steps(c):
        await c.get(fte.ROUTE, headers=fte.MAC)                    # a poll without the header (older firmware)
        return await (await c.get("/xiaozhi/admin/robot-status", headers=ADMIN)).json()
    assert drive(steps) == {"devices": []}


def test_DW_8_2_a_malformed_or_repeated_header_leaves_the_poll_answer_alone_and_stores_nothing(server):
    async def steps(c):
        ok = await c.get(fte.ROUTE, headers={**fte.MAC, "X-HG-Status": "v=1;up=abc"})
        dup = await c.get(fte.ROUTE, headers=[*fte.MAC.items(), ("X-HG-Status", FULL), ("X-HG-Status", FULL)])
        listing = await (await c.get("/xiaozhi/admin/robot-status", headers=ADMIN)).json()
        return ok.status, dup.status, listing
    assert drive(steps) == (200, 200, {"devices": []})


def test_DW_8_2_a_device_that_fails_the_existing_gate_is_ignored(server):
    async def steps(c):
        no_id = await c.get(fte.ROUTE, headers={"X-HG-Status": FULL})
        bad_id = await c.get(fte.ROUTE, headers={"Device-Id": "bad id!", "X-HG-Status": FULL})
        off_list = await c.get(fte.ROUTE, headers={**fte.MAC, "X-HG-Status": FULL})
        listing = await (await c.get("/xiaozhi/admin/robot-status", headers=ADMIN)).json()
        return no_id.status, bad_id.status, off_list.status, listing
    auth = {"enabled": True, "allowed_devices": ["11:22:33:44:55:66"]}
    assert drive(steps, auth) == (400, 400, 403, {"devices": []})


def test_DW_8_2_the_raw_header_is_never_logged(server, caplog):
    secret = "v=1;up=1;canary=CANARY123"
    caplog.set_level(logging.DEBUG)

    async def steps(c):
        await c.get(fte.ROUTE, headers={**fte.MAC, "X-HG-Status": secret})
        await c.get(fte.ROUTE, headers={**fte.MAC, "X-HG-Status": "v=1;up=CANARY123;é"})
    drive(steps)
    assert "CANARY123" not in caplog.text and "X-HG-Status" not in caplog.text


def test_polling_with_a_report_writes_nothing_to_disk(server, tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("STACKCHAN_FOCUS_TIMER_FILE", str(state / "focus-timer.json"))

    async def steps(c):
        await c.get(fte.ROUTE, headers={**fte.MAC, "X-HG-Status": FULL})
    drive(steps)
    assert list(state.iterdir()) == []


def test_the_route_is_registered_under_the_admin_prefix():
    src = open(hs.__file__, encoding="utf-8").read()
    assert 'web.get(\n                            "/xiaozhi/admin/robot-status", self._dotty_robot_status' in src
    assert "/xiaozhi/admin/robot-status".startswith(hs._ADMIN_PREFIX)   # so the admin-token middleware covers it
