"""Robot presence on the voice server (custom-providers/xiaozhi-patches/robot_apps.py + the two routes in http_server.py):
each GET /xiaozhi/apps/focus-timer with a valid Device-Id is remembered in memory; GET /xiaozhi/admin/devices reports
every device with last_seen_s and whether it holds a live WebSocket. Nothing is written to disk.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests import test_focus_timer_endpoint as fte

ra, hs = fte.ra, fte.hs
ADMIN = {"X-Admin-Token": "s3cret-admin"}


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def test_seen_registry_ages_and_refreshes():
    clock = Clock()
    reg = ra.SeenRegistry(clock)
    reg.note("AA:BB")
    clock.now += 12.5
    assert reg.ages() == {"aa:bb": 12.5}
    reg.note("aa:bb")                      # same device, any case: one entry, age restarts
    assert reg.ages() == {"aa:bb": 0.0}


def test_seen_registry_ignores_malformed_ids_and_is_bounded():
    reg = ra.SeenRegistry(Clock(), max_devices=3)
    for bad in ("", "x" * 65, "a b", "a/b", "é"):
        reg.note(bad)
    assert reg.ages() == {}
    for n in range(5):
        reg.note(f"dev{n}")
    assert list(reg.ages()) == ["dev2", "dev3", "dev4"]      # oldest dropped first


def test_seen_registry_never_goes_negative_if_the_clock_steps_back():
    clock = Clock()
    reg = ra.SeenRegistry(clock)
    reg.note("a")
    clock.now -= 5
    assert reg.ages() == {"a": 0.0}


def test_presence_joins_ws_and_seen_case_insensitively():
    rows = ra.presence({"aa:bb": 7.9, "cc": 70.0}, ["AA:BB", "zz"])
    assert rows == [{"device_id": "AA:BB", "last_seen_s": 7, "ws": True},
                    {"device_id": "zz", "last_seen_s": None, "ws": True},
                    {"device_id": "cc", "last_seen_s": 70, "ws": False}]
    assert ra.presence({}, []) == []


@pytest.fixture
def server(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(hs, "_dotty_seen", ra.SeenRegistry(clock))
    monkeypatch.setattr(hs, "_dotty_active_connections", {})
    monkeypatch.setenv("DOTTY_ADMIN_TOKEN", "s3cret-admin")
    monkeypatch.delenv("STACKCHAN_FOCUS_TIMER_FILE", raising=False)
    return clock


def drive(steps):
    async def go():
        srv = fte.make_server()
        app = web.Application(middlewares=[hs._dotty_admin_auth_middleware])
        app.add_routes([web.get(fte.ROUTE, srv._dotty_focus_timer), web.get("/xiaozhi/admin/devices", srv._dotty_list_devices)])
        async with TestClient(TestServer(app)) as c:
            return await steps(c)
    return asyncio.run(go())


def test_a_poll_is_remembered_and_listed_with_its_age_without_a_live_ws(server):
    async def steps(c):
        assert (await c.get(fte.ROUTE, headers=fte.MAC)).status == 200
        server.now += 9.4
        r = await c.get("/xiaozhi/admin/devices", headers=ADMIN)
        return r.status, await r.json()
    status, body = drive(steps)
    assert status == 200 and body["devices"] == []
    assert body["presence"] == [{"device_id": "aa:bb:cc:dd:ee:ff", "last_seen_s": 9, "ws": False}]


def test_a_live_ws_shows_ws_true_and_keeps_the_poll_age(server, monkeypatch):
    monkeypatch.setattr(hs, "_dotty_active_connections", {"AA:BB:CC:DD:EE:FF": object()})

    async def steps(c):
        await c.get(fte.ROUTE, headers=fte.MAC)
        return await (await c.get("/xiaozhi/admin/devices", headers=ADMIN)).json()
    body = drive(steps)
    assert body["devices"] == ["AA:BB:CC:DD:EE:FF"]
    assert body["presence"] == [{"device_id": "AA:BB:CC:DD:EE:FF", "last_seen_s": 0, "ws": True}]


def test_refused_polls_are_not_remembered_and_the_listing_needs_the_admin_token(server):
    async def steps(c):
        assert (await c.get(fte.ROUTE)).status == 400                       # no Device-Id
        assert (await c.get(fte.ROUTE, headers={"Device-Id": "bad id!"})).status == 400
        assert (await c.get("/xiaozhi/admin/devices")).status == 401
        return await (await c.get("/xiaozhi/admin/devices", headers=ADMIN)).json()
    assert drive(steps)["presence"] == []


def test_polling_writes_nothing_to_disk(server, tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("STACKCHAN_FOCUS_TIMER_FILE", str(state / "focus-timer.json"))

    async def steps(c):
        await c.get(fte.ROUTE, headers=fte.MAC)
    drive(steps)
    assert list(state.iterdir()) == []
