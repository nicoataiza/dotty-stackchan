"""The robot's flashcard deck picker routes (custom-providers/xiaozhi-patches/robot_apps.py AnkiDeckApi, http_server.py):
GET /xiaozhi/apps/anki-decks and POST /xiaozhi/apps/anki-deck. Deck names are personal data, so: per-device key on both,
browsers refused, bounded input and output, rate limits, ownership of what is written, nothing secret in logs.
Deck names here are made up. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import asyncio
import json
import logging
import sys
import types
from unittest import mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests import test_focus_timer_endpoint as fte
from tests.test_robot_apps_write import ENV, MAC, OTHER_SECRET, SECRET, Mono, key_for

ra, hs = fte.ra, fte.hs
from stackchan_apps import anki_study as st  # noqa: E402

LIST, PICK = "/xiaozhi/apps/anki-decks", "/xiaozhi/apps/anki-deck"
DECKS = [{"name": "Garden", "due": 3}, {"name": "Garden::Herbs", "due": 2}, {"name": "Maths \U0001F9EE \"quoted\" \\ slash", "due": 0}]
NOW = 5_000_000.0


@pytest.fixture
def rig(monkeypatch, tmp_path):
    path = tmp_path / "state" / "anki-study.json"
    mono = Mono()
    api = ra.AnkiDeckApi(ENV, mono=mono)
    monkeypatch.setattr(hs, "_dotty_anki_api", api)
    monkeypatch.setenv("STACKCHAN_ANKI_STUDY_FILE", str(path))
    study = st.AnkiStudy(path, lambda: NOW)
    study.update_decks(DECKS)
    return types.SimpleNamespace(path=path, api=api, mono=mono, study=study)


def request(method, route, body=None, headers=None, *, raw=None, auth=True, device=MAC, key=None, auth_cfg=None):
    h = {"Device-Id": device} if device else {}
    if auth:
        h["Authorization"] = "Bearer " + (key if key is not None else key_for(device or MAC))
    h.update(headers or {})
    data = raw if raw is not None else (json.dumps(body, ensure_ascii=False).encode() if body is not None else None)
    server = fte.make_server(auth_cfg)

    async def go():
        app = web.Application()
        app.add_routes([web.get(LIST, server._dotty_anki_decks), web.post(PICK, server._dotty_anki_deck)])
        async with TestClient(TestServer(app)) as c:
            r = await c.request(method, route, data=data, headers=h)
            return r.status, dict(r.headers), await r.read()
    status, headers_, payload = asyncio.run(go())
    return status, headers_, (json.loads(payload) if payload else None), payload


def get(**kw):
    return request("GET", LIST, **kw)


def pick(body=None, **kw):
    return request("POST", PICK, body, **kw)


# ---- the list ----------------------------------------------------------------------------------------
def test_the_list_is_names_due_counts_the_selection_and_the_snapshot_age(rig):
    rig.study.select("Garden::Herbs", "phone")
    status, headers, body, raw = get()
    assert status == 200 and headers["Cache-Control"] == "no-store" and headers["Content-Type"] == "application/json; charset=utf-8"
    assert body["sel"] == "Garden::Herbs" and body["age_s"] == int(__import__("time").time() - NOW) or body["age_s"] >= 0
    assert [(d["n"], d["d"]) for d in body["decks"]] == [(d["name"], d["due"]) for d in DECKS]
    assert set(body) == {"sel", "age_s", "sync", "sync_res", "sync_age_s", "decks"}
    assert "\U0001F9EE".encode() in raw                           # raw UTF-8, not a surrogate-pair escape
    assert b"\\ud83e" not in raw and body["decks"][2]["n"] == DECKS[2]["name"]
    assert len(raw) < 24 * 1024


def test_an_empty_state_is_an_empty_list_not_an_error(rig):
    rig.path.unlink()
    status, _, body, _ = get()
    assert status == 200 and body == {"sel": "", "age_s": -1, "sync": "idle", "sync_res": "", "sync_age_s": -1, "decks": []}


def test_a_selection_whose_deck_is_gone_is_not_offered(rig):
    rig.study.select("Garden")
    rig.study.update_decks([{"name": "Other", "due": 1}])
    assert get()[2]["sel"] == ""


def test_the_biggest_possible_list_still_fits_the_robots_buffer(rig):
    rig.study.update_decks([{"name": f"{i:03d}" + ("\U0001F40D" * 39 if i % 2 else "é" * 77), "due": 999_999 - i}
                            for i in range(st.MAX_DECKS + 30)])
    status, _, body, raw = get()
    assert status == 200 and len(body["decks"]) == st.MAX_DECKS and len(raw) < 24 * 1024


def test_a_list_of_escaped_names_is_trimmed_to_fit_the_robots_24k_buffer(rig):
    rig.study.update_decks([{"name": f"{i:03d}" + "\\" * 157, "due": 1} for i in range(st.MAX_DECKS)])    # every byte doubles when encoded
    full = rig.study.status()
    assert len(json.dumps({"d": [d["name"] for d in full["decks"]]}).encode()) > 24576          # untrimmed it would overflow
    status, _, body, raw = get()
    assert status == 200 and len(raw) <= 24576 and 0 < len(body["decks"]) < st.MAX_DECKS
    assert [d["n"] for d in body["decks"]] == [d["name"] for d in full["decks"][:len(body["decks"])]]    # a prefix, in order
    assert body["sel"] == "" and body["age_s"] >= 0


# ---- authentication ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("kw", [{"auth": False}, {"key": ""}, {"key": "x" * 64}, {"key": key_for(MAC, OTHER_SECRET)},
                                {"key": key_for("11:22:33:44:55:66")}, {"key": key_for(MAC)[:-1]}])
def test_wrong_missing_or_foreign_keys_get_nothing_on_either_route(rig, kw):
    for status, headers, body, raw in (get(**kw), pick({"deck": "Garden"}, **kw)):
        assert status == 401 and body == {"error": "not authorised"} and headers["WWW-Authenticate"] == "Bearer"
        assert b"Garden" not in raw                                # no deck name leaves with a refusal
    assert rig.study.status()["selected_deck"] is None


def test_a_device_id_alone_is_not_enough_to_read_the_decks(rig):
    status, _, body, raw = get(auth=False)
    assert status == 401 and b"Garden" not in raw


def test_the_device_id_is_required_well_formed_and_allowlisted(rig):
    assert get(device=None)[0] == 400 and pick({"deck": None}, device=None)[0] == 400
    assert get(device="bad id!", key="x")[0] == 400
    cfg = {"enabled": True, "allowed_devices": ["11:22:33:44:55:66"]}
    assert get(auth_cfg=cfg)[:3:2] == (403, {"error": "unknown device"})
    assert pick({"deck": None}, auth_cfg=cfg)[0] == 403


def test_browsers_are_refused_even_with_the_key(rig):
    for h in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
        for status, _, body, raw in (get(headers=h), pick({"deck": "Garden"}, headers=h)):
            assert status == 403 and "browser" in body["error"] and b"Garden" not in raw
    assert rig.study.status()["selected_deck"] is None


def test_a_key_attempt_flood_is_stopped_for_the_caller_and_recovers(rig):
    for _ in range(10):
        assert get(key="0" * 64)[0] == 401
    assert get(key="0" * 64)[0] == 429 and pick({"deck": None})[0] == 429
    status, headers, _, _ = get()
    assert status == 429 and headers["Retry-After"] == "60"        # even the right key waits
    rig.mono.now += 61
    assert get()[0] == 200


def test_reads_and_writes_are_limited_per_device_separately(rig):
    for _ in range(ra.READ_LIMIT):
        assert get()[0] == 200
    assert get()[0] == 429
    for _ in range(ra.WRITE_LIMIT):
        assert pick({"deck": "Garden"})[0] == 200
    assert pick({"deck": "Garden"})[0] == 429
    rig.mono.now += 61
    assert get()[0] == 200 and pick({"deck": "Garden"})[0] == 200


def test_a_spoofer_failing_for_the_real_device_cannot_use_up_its_budget(rig):
    for _ in range(5):
        get(key="0" * 64)
    for _ in range(ra.READ_LIMIT):
        assert get()[0] == 200


def test_the_feature_is_off_without_a_secret_or_a_state_path(rig, monkeypatch):
    rig.api._environ = {}
    assert get()[0] == 503 and pick({"deck": None})[0] == 503
    rig.api._environ = {"DOTTY_APPS_SECRET": "short"}
    assert get()[0] == 503
    rig.api._environ = ENV
    monkeypatch.setenv("STACKCHAN_ANKI_STUDY_FILE", "")
    status, _, body, _ = get()
    assert status == 503 and body == {"error": "flashcards are not enabled"}


def test_a_missing_apps_package_is_503(rig):
    with mock.patch.dict(sys.modules, {"stackchan_apps": None}):
        assert get()[:3:2] == (503, {"error": "flashcards unavailable"})
        assert pick({"deck": None})[0] == 503


# ---- selecting -----------------------------------------------------------------------------------------------
def test_select_writes_the_shared_state_as_the_robot_and_replies_with_the_new_list(rig):
    status, _, body, _ = pick({"deck": "Garden::Herbs"})
    assert status == 200 and body["sel"] == "Garden::Herbs" and len(body["decks"]) == 3
    v = rig.study.status()
    assert (v["selected_deck"], v["selected_by"]) == ("Garden::Herbs", "robot")


def test_select_round_trips_a_name_with_quotes_emoji_and_backslashes_exactly_as_the_robot_sends_it(rig):
    name = DECKS[2]["name"]
    raw_token = [d for d in json.loads(get()[3])["decks"]][2]["n"]
    assert raw_token == name
    # the robot pastes the list's raw JSON string token into its body: build that token the way the server wrote it
    token = json.dumps(name, ensure_ascii=False)
    status, _, body, _ = pick(raw=('{"deck":' + token + '}').encode())
    assert status == 200 and rig.study.status()["selected_deck"] == name and body["sel"] == name


def test_null_clears_the_pick(rig):
    pick({"deck": "Garden"})
    status, _, body, _ = pick({"deck": None})
    assert status == 200 and body["sel"] == "" and rig.study.status()["selected_deck"] is None
    assert pick({"deck": None})[0] == 200                          # again: nothing to clear, not an error


def test_an_unknown_deck_is_409_so_the_robot_reloads_and_a_bad_name_is_400(rig):
    status, _, body, _ = pick({"deck": "Not a deck"})
    assert status == 409 and "list may have changed" in body["error"]
    assert pick({"deck": ""})[0] == 400 and pick({"deck": "x" * 200})[0] == 400
    assert rig.study.status()["selected_deck"] is None


@pytest.mark.parametrize("body", [{"deck": 5}, {"deck": ["Garden"]}, {"deck": True}, {"deck": "Garden", "extra": 1}, {}, {"name": "Garden"},
                                  [], "Garden", 5, None])
def test_only_a_string_or_null_deck_alone_is_accepted(rig, body):
    status, _, out, _ = pick(raw=json.dumps(body).encode())
    assert status == 400 and "error" in out and rig.study.status()["selected_deck"] is None


@pytest.mark.parametrize("raw", [b"", b"not json", b"{", b"\xff\xfe", b"NaN"])
def test_garbage_bodies_are_400(rig, raw):
    assert pick(raw=raw)[0] == 400


def test_an_oversize_body_is_413_whether_or_not_it_declares_its_length(rig):
    assert pick(raw=b'{"deck":"' + b"a" * 600 + b'"}')[0] == 413

    async def chunked():
        async def gen():
            for _ in range(10):
                yield b"a" * 100
        server = fte.make_server()
        app = web.Application()
        app.add_routes([web.post(PICK, server._dotty_anki_deck)])
        async with TestClient(TestServer(app)) as c:
            r = await c.post(PICK, data=gen(), headers={"Device-Id": MAC, "Authorization": "Bearer " + key_for(MAC)})
            return r.status
    assert asyncio.run(chunked()) == 413


def test_a_busy_or_broken_store_is_503(rig):
    with mock.patch.object(st, "LOCK_WAIT_S", 0.05), st.AnkiStudy(rig.path)._locked():
        assert pick({"deck": "Garden"})[0] == 503
    rig.study.status()
    with mock.patch.object(st.json, "dump", side_effect=OSError("full")):
        status, _, body, _ = pick({"deck": "Garden"})
    assert status == 503 and "save" in body["error"]


def test_the_write_hands_files_to_the_state_directorys_owner_and_the_read_does_not(rig):
    seen = []
    real = st.AnkiStudy.__init__

    def spy(self, path, clock=None, adopt_dir_owner=False):
        seen.append(adopt_dir_owner)
        real(self, path, adopt_dir_owner=adopt_dir_owner)
    with mock.patch.object(st.AnkiStudy, "__init__", spy):
        get()
        pick({"deck": "Garden"})
    assert seen == [False, True]


def test_the_read_never_writes_into_the_state_directory(rig):
    before = {p.name: p.stat().st_mtime_ns for p in rig.path.parent.iterdir()}
    for _ in range(3):
        get()
    assert {p.name: p.stat().st_mtime_ns for p in rig.path.parent.iterdir()} == before


def test_logs_carry_neither_keys_nor_the_secret_nor_deck_names(rig, caplog):
    with caplog.at_level(logging.DEBUG, logger="robot_apps"):
        get(key="0" * 64)
        get()
        pick({"deck": "Garden"})
        pick({"deck": None})
        pick({"deck": "Not a deck"})
    text = caplog.text
    assert "anki-deck selected from the robot" in text and "anki-deck cleared from the robot" in text
    for secret in (key_for(MAC), SECRET, "Garden", "Not a deck"):
        assert secret not in text


def test_the_routes_are_registered_on_the_server():
    src = (fte.ROOT / "custom-providers/xiaozhi-patches/http_server.py").read_text()
    assert '"/xiaozhi/apps/anki-decks",\n                            self._dotty_anki_decks' in src
    assert '"/xiaozhi/apps/anki-deck",\n                            self._dotty_anki_deck' in src
    assert "/xiaozhi/apps/" not in hs._ADMIN_PREFIX                # robot routes: their own key, not the admin token
