"""The robot's Sync button route (custom-providers/xiaozhi-patches/robot_apps.py AnkiDeckApi.handle_sync, http_server.py):
POST /xiaozhi/apps/anki-sync. It only leaves a request in the shared state file (the Anki server owns the collection), so
the tests check the door (key, browsers, limits, bounded body), that the request is what lands in the file, and what the
list reply says about the sync. Deck names are made up. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import asyncio
import json
import sys
import types
from unittest import mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests import test_focus_timer_endpoint as fte
from tests.test_robot_apps_write import ENV, MAC, OTHER_SECRET, Mono, key_for

ra, hs = fte.ra, fte.hs
from stackchan_apps import anki_study as st  # noqa: E402

LIST, SYNC = "/xiaozhi/apps/anki-decks", "/xiaozhi/apps/anki-sync"
DECKS = [{"name": "Garden", "due": 3}, {"name": "Garden::Herbs", "due": 2}]


@pytest.fixture
def rig(monkeypatch, tmp_path):
    path = tmp_path / "state" / "anki-study.json"
    mono = Mono()
    api = ra.AnkiDeckApi(ENV, mono=mono)
    monkeypatch.setattr(hs, "_dotty_anki_api", api)
    monkeypatch.setenv("STACKCHAN_ANKI_STUDY_FILE", str(path))
    study = st.AnkiStudy(path)
    study.update_decks(DECKS)
    return types.SimpleNamespace(path=path, api=api, mono=mono, study=study)


def call(method, route, *, raw=None, headers=None, auth=True, device=MAC, key=None, auth_cfg=None):
    h = {"Device-Id": device} if device else {}
    if auth:
        h["Authorization"] = "Bearer " + (key if key is not None else key_for(device or MAC))
    h.update(headers or {})
    server = fte.make_server(auth_cfg)

    async def go():
        app = web.Application()
        app.add_routes([web.get(LIST, server._dotty_anki_decks), web.post(SYNC, server._dotty_anki_sync)])
        async with TestClient(TestServer(app)) as c:
            r = await c.request(method, route, data=raw, headers=h)
            return r.status, dict(r.headers), await r.read()
    status, headers_, payload = asyncio.run(go())
    return status, headers_, (json.loads(payload) if payload else None), payload


def sync(**kw):
    return call("POST", SYNC, **kw)


# ---- the request -----------------------------------------------------------------------------------------------
def test_the_button_leaves_a_pending_request_from_the_robot_and_says_so(rig):
    status, headers, body, raw = sync()
    assert status == 200 and headers["Cache-Control"] == "no-store" and body["sync"] == "pending"
    assert body["sync_res"] == "" and body["sync_age_s"] == -1 and len(body["decks"]) == 2
    v = rig.study.status()
    assert v["sync_state"] == "pending" and v["sync_requested_by"] == "robot" and v["rev"] == 2
    assert b"Garden" in raw                                      # the reply is the same picture as the list


def test_an_empty_json_object_is_tolerated_and_other_bodies_are_not(rig):
    assert sync(raw=b"{}")[0] == 200 and sync(raw=b"  ")[0] == 200
    for raw in (b'{"a":1}', b"x", b"[]"):
        status, _, body, _ = sync(raw=raw)
        assert status == 400 and body == {"error": "the body must be empty"}


def test_a_press_while_one_is_pending_is_the_same_request(rig):
    sync()
    rev = rig.study.status()["rev"]
    status, _, body, _ = sync()
    assert status == 200 and body["sync"] == "pending" and rig.study.status()["rev"] == rev


def test_the_list_reply_carries_the_servers_answer(rig):
    sync()
    rig.study.record_sync("ok", "", started=rig.study.status()["now"] + 1)
    body = call("GET", LIST)[2]
    assert body["sync"] == "idle" and body["sync_res"] == "ok" and 0 <= body["sync_age_s"] < 5
    rig.study.request_sync("phone")
    rig.study.hold_sync()
    assert call("GET", LIST)[2]["sync"] == "waiting"
    rig.study.record_sync("network", "robot")
    assert call("GET", LIST)[2]["sync_res"] == "network"


def test_the_reply_stays_inside_the_robots_buffer_with_the_sync_fields(rig):
    rig.study.update_decks([{"name": f"{i:03d}" + "\\" * 157, "due": 1} for i in range(st.MAX_DECKS)])
    rig.study.record_sync("failed", "robot")
    status, _, body, raw = sync()
    assert status == 200 and len(raw) <= ra.MAX_REPLY_BYTES + 200 and len(raw) <= 24576
    assert body["sync"] == "pending" and body["sync_res"] == "failed"


# ---- the door ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kw", [{"auth": False}, {"key": ""}, {"key": "x" * 64}, {"key": key_for(MAC, OTHER_SECRET)},
                                {"key": key_for("11:22:33:44:55:66")}])
def test_wrong_missing_or_foreign_keys_ask_for_nothing(rig, kw):
    status, headers, body, _ = sync(**kw)
    assert status == 401 and body == {"error": "not authorised"} and headers["WWW-Authenticate"] == "Bearer"
    assert rig.study.status()["sync_state"] == "idle"


def test_browsers_are_refused_even_with_the_key(rig):
    for h in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
        status, _, body, _ = sync(headers=h)
        assert status == 403 and "browser" in body["error"]
    assert rig.study.status()["sync_state"] == "idle"


def test_the_device_id_is_required_well_formed_and_allowlisted(rig):
    assert sync(device=None)[0] == 400 and sync(device="bad id!", key="x")[0] == 400
    assert sync(auth_cfg={"enabled": True, "allowed_devices": ["11:22:33:44:55:66"]})[:3:2] == (403, {"error": "unknown device"})
    assert rig.study.status()["sync_state"] == "idle"


def test_presses_are_limited_per_device_and_recover(rig):
    for _ in range(ra.SYNC_LIMIT):
        assert sync()[0] == 200
    status, headers, _, _ = sync()
    assert status == 429 and headers["Retry-After"] == "60"
    assert call("GET", LIST)[0] == 200                          # reading the list to follow the sync is a separate budget
    rig.mono.now += 61
    assert sync()[0] == 200


def test_failed_key_attempts_are_rate_limited_for_the_caller(rig):
    for _ in range(10):
        assert sync(key="0" * 64)[0] == 401
    assert sync()[0] == 429


def test_the_body_is_bounded_declared_or_not(rig):
    assert sync(raw=b"a" * 17)[0] == 413

    async def chunked():
        async def gen():
            for _ in range(10):
                yield b"a" * 100
        server = fte.make_server()
        app = web.Application()
        app.add_routes([web.post(SYNC, server._dotty_anki_sync)])
        async with TestClient(TestServer(app)) as c:
            r = await c.post(SYNC, data=gen(), headers={"Device-Id": MAC, "Authorization": "Bearer " + key_for(MAC)})
            return r.status
    assert asyncio.run(chunked()) == 413


def test_off_without_a_secret_a_state_path_or_the_apps_package(rig, monkeypatch):
    rig.api._environ = {}
    assert sync()[0] == 503
    rig.api._environ = ENV
    with mock.patch.dict(sys.modules, {"stackchan_apps": None}):
        assert sync()[:3:2] == (503, {"error": "flashcards unavailable"})
    monkeypatch.setenv("STACKCHAN_ANKI_STUDY_FILE", "")
    assert sync()[:3:2] == (503, {"error": "flashcards are not enabled"})


def test_a_busy_or_broken_store_is_503_and_asks_for_nothing(rig):
    with mock.patch.object(st, "LOCK_WAIT_S", 0.05), st.AnkiStudy(rig.path)._locked():
        status, _, body, _ = sync()
    assert status == 503 and "busy" in body["error"]
    assert rig.study.status()["sync_state"] == "idle"


def test_the_write_is_done_as_the_robot_with_ownership_handed_to_the_state_directorys_owner(rig):
    seen = []
    real = st.AnkiStudy.__init__

    def spy(self, path, clock=None, adopt_dir_owner=False):
        seen.append(adopt_dir_owner)
        real(self, path, adopt_dir_owner=adopt_dir_owner)
    with mock.patch.object(st.AnkiStudy, "__init__", spy):
        sync()
    assert seen == [True]


def test_the_log_names_the_device_but_never_the_key(rig, caplog):
    caplog.set_level("INFO")
    sync()
    assert "anki-sync requested from the robot" in caplog.text and key_for(MAC) not in caplog.text
