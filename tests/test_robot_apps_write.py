"""The robot's focus-timer write path (custom-providers/xiaozhi-patches/robot_apps.py, http_server.py, ota_handler.py):
per-device keys, the OTA field that carries one, POST /xiaozhi/apps/focus-timer (auth, bounds, rate limits, effects,
ownership of what it writes) and what must never leak. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import asyncio
import hashlib
import hmac
import importlib.util as ilu
import json
import logging
import sys
import types
from unittest import mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from multidict import CIMultiDict

from tests import test_focus_timer_endpoint as fte

ra, hs, ft, ROOT = fte.ra, fte.hs, fte.ft, fte.ROOT
SECRET = "S" * 20 + "e" * 20
OTHER_SECRET = "T" * 40
MAC = "aa:bb:cc:dd:ee:ff"
ROUTE = fte.ROUTE


def key_for(device, secret=SECRET):
    return hmac.new(secret.encode(), b"stackchan-apps/focus-timer/v1|" + device.lower().encode(), hashlib.sha256).hexdigest()


# ---- keys ------------------------------------------------------------------------------------------
def test_the_key_is_hmac_sha256_of_the_labelled_device_id():
    assert ra.derive_key(SECRET, MAC) == key_for(MAC)
    assert len(ra.derive_key(SECRET, MAC)) == 64 and int(ra.derive_key(SECRET, MAC), 16) >= 0


def test_keys_differ_per_device_and_per_secret_but_not_by_case():
    assert ra.derive_key(SECRET, MAC) != ra.derive_key(SECRET, "aa:bb:cc:dd:ee:00")
    assert ra.derive_key(SECRET, MAC) != ra.derive_key(OTHER_SECRET, MAC)
    assert ra.derive_key(SECRET, MAC) == ra.derive_key(SECRET, MAC.upper())


@pytest.mark.parametrize("env,expected", [({}, None), ({"DOTTY_APPS_SECRET": ""}, None), ({"DOTTY_APPS_SECRET": "  " + "x" * 31 + "  "}, None),
                                          ({"DOTTY_APPS_SECRET": " " + SECRET + "\n"}, SECRET)])
def test_the_secret_must_be_set_and_long_enough(env, expected):
    assert ra.apps_secret(env) == expected


# ---- the OTA field -----------------------------------------------------------------------------------
ENV = {"DOTTY_APPS_SECRET": SECRET}


def hdr(**kw):
    return CIMultiDict({"Device-Id": MAC, **kw})


def test_apps_section_issues_the_devices_key_to_a_private_caller():
    assert ra.apps_section(ENV, hdr(), "192.0.2.50", None) == {"token": key_for(MAC)}
    for remote in ("10.1.2.3", "172.16.0.9", "127.0.0.1", "::1", "fe80::1%eth0", "fd00::5", "169.254.1.1"):
        assert ra.apps_section(ENV, hdr(), remote, None), remote


@pytest.mark.parametrize("remote", ["8.8.8.8", "2606:4700::1111", "", None, "not-an-ip", "999.1.1.1"])
def test_apps_section_refuses_public_or_unparseable_callers(remote):
    assert ra.apps_section(ENV, hdr(), remote, None) is None


def test_apps_section_is_off_without_a_secret_or_for_browsers_or_bad_ids():
    assert ra.apps_section({}, hdr(), "10.0.0.2", None) is None
    assert ra.apps_section({"DOTTY_APPS_SECRET": "short"}, hdr(), "10.0.0.2", None) is None
    assert ra.apps_section(ENV, hdr(Origin="http://evil.example"), "10.0.0.2", None) is None        # a web page cannot have it
    assert ra.apps_section(ENV, hdr(**{"Sec-Fetch-Site": "cross-site"}), "10.0.0.2", None) is None
    assert ra.apps_section(ENV, CIMultiDict(), "10.0.0.2", None) is None
    assert ra.apps_section(ENV, CIMultiDict({"Device-Id": "bad id!"}), "10.0.0.2", None) is None


def test_apps_section_honours_the_device_allowlist():
    auth = {"enabled": True, "allowed_devices": [MAC]}
    assert ra.apps_section(ENV, hdr(), "10.0.0.2", auth)
    assert ra.apps_section(ENV, CIMultiDict({"Device-Id": "11:22:33:44:55:66"}), "10.0.0.2", auth) is None
    assert ra.apps_section(ENV, CIMultiDict({"Device-Id": "11:22:33:44:55:66"}), "10.0.0.2", {"enabled": False, "allowed_devices": [MAC]})
    assert ra.apps_section(ENV, CIMultiDict({"Device-Id": "11:22:33:44:55:66"}), "10.0.0.2", {"enabled": True, "allowed_devices": []})


class _Log:
    lines: list = []

    def bind(self, **_):
        return self

    def __getattr__(self, level):
        return lambda msg, *a, **k: _Log.lines.append((level, str(msg)))


class _Base:
    def __init__(self, config):
        self.config, self.logger = config, _Log()

    def _add_cors_headers(self, response):
        response.headers["Access-Control-Allow-Origin"] = "*"


class _Auth:
    def __init__(self, **_):
        pass

    def generate_token(self, *a):
        return "ws-token"


def _load_ota():
    stubs = {"config": types.SimpleNamespace(), "config.logger": types.SimpleNamespace(setup_logging=lambda: _Log()),
             "core": types.SimpleNamespace(), "core.auth": types.SimpleNamespace(AuthManager=_Auth),
             "core.utils": types.SimpleNamespace(), "core.utils.util": types.SimpleNamespace(get_local_ip=lambda: "10.0.0.1"),
             "core.api": types.SimpleNamespace(), "core.api.base_handler": types.SimpleNamespace(BaseHandler=_Base),
             "core.api.robot_apps": ra}
    saved = {n: sys.modules.get(n) for n in stubs}
    sys.modules.update(stubs)
    try:
        spec = ilu.spec_from_file_location("ota_handler_apps_under_test", ROOT / "custom-providers/xiaozhi-patches/ota_handler.py")
        mod = ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        yield mod
    finally:
        for n, old in saved.items():
            if old is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = old


@pytest.fixture
def ota():
    yield from _load_ota()


class FakeOtaRequest:
    def __init__(self, headers, remote="192.0.2.20"):
        self.headers, self.remote, self.method = CIMultiDict(headers), remote, "POST"

    async def text(self):
        return "{}"


def ota_post(mod, headers=None, remote="192.0.2.20", auth=None):
    config = {"server": {"auth_key": "k", "websocket": "ws://10.0.0.1:8000/xiaozhi/v1/", **({"auth": auth} if auth else {})}}
    handler = mod.OTAHandler(config)
    handler._refresh_bin_cache_if_needed = lambda: None
    resp = asyncio.run(handler.handle_post(FakeOtaRequest({"Device-Id": MAC, "Client-Id": "c", **(headers or {})}, remote)))
    return json.loads(resp.text), resp


def test_ota_reply_carries_the_apps_key_for_the_device_and_keeps_everything_else(ota, monkeypatch):
    monkeypatch.setenv("DOTTY_APPS_SECRET", SECRET)
    body, resp = ota_post(ota)
    assert body["apps"] == {"token": key_for(MAC)}
    assert {"server_time", "firmware", "websocket"} <= set(body)       # additive: the reply an old robot reads is intact
    assert key_for(MAC) not in json.dumps({k: v for k, v in body.items() if k != "apps"})


def test_ota_reply_has_no_apps_field_when_off_or_refused(ota, monkeypatch):
    monkeypatch.delenv("DOTTY_APPS_SECRET", raising=False)
    assert "apps" not in ota_post(ota)[0]
    monkeypatch.setenv("DOTTY_APPS_SECRET", SECRET)
    assert "apps" not in ota_post(ota, remote="8.8.8.8")[0]
    assert "apps" not in ota_post(ota, headers={"Origin": "http://evil.example"})[0]


def test_a_failure_issuing_the_key_never_costs_the_robot_its_ota_reply(ota, monkeypatch):
    monkeypatch.setenv("DOTTY_APPS_SECRET", SECRET)
    _Log.lines.clear()
    with mock.patch.object(ra, "apps_section", side_effect=RuntimeError(f"boom {SECRET}")):
        body, _ = ota_post(ota)
    assert "websocket" in body and "apps" not in body and body.get("success") is not False
    assert any("not issued" in m for _, m in _Log.lines) and not any(SECRET in m for _, m in _Log.lines)


def test_issuing_a_key_logs_the_device_but_never_the_key(ota, monkeypatch):
    monkeypatch.setenv("DOTTY_APPS_SECRET", SECRET)
    _Log.lines.clear()
    ota_post(ota)
    text = "\n".join(m for _, m in _Log.lines)
    assert "key issued" in text and key_for(MAC) not in text and SECRET not in text


# ---- rate limiter ------------------------------------------------------------------------------------
class Clock:
    now = 100.0

    def __call__(self):
        return self.now


def test_rate_limiter_is_a_sliding_window_per_key():
    clock = Clock()
    rl = ra.RateLimiter(3, 60, clock)
    for _ in range(3):
        assert rl.allowed("a")
        rl.record("a")
    assert not rl.allowed("a") and rl.allowed("b")
    clock.now += 59.9
    assert not rl.allowed("a")
    clock.now += 0.2
    assert rl.allowed("a")


def test_rate_limiter_memory_is_bounded():
    clock = Clock()
    rl = ra.RateLimiter(1, 60, clock, max_keys=4)
    for n in range(10):
        rl.record(f"k{n}")
        clock.now += 1
    assert len(rl._events) <= 4
    clock.now += 100                          # all stale: new keys evict the idle ones
    rl.record("fresh")
    assert len(rl._events) == 1 and not rl.allowed("fresh")


# ---- the POST route ----------------------------------------------------------------------------------
class Mono:
    now = 5000.0

    def __call__(self):
        return self.now


@pytest.fixture
def rig(monkeypatch, tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    path = state / "focus-timer.json"
    mono = Mono()
    writer = ra.FocusWriter(ENV, clock=lambda: fte.NOW, mono=mono)
    monkeypatch.setattr(hs, "_dotty_focus_writer", writer)
    monkeypatch.setenv("STACKCHAN_FOCUS_TIMER_FILE", str(path))
    monkeypatch.setenv("DOTTY_ADMIN_TOKEN", "s3cret-admin")
    monkeypatch.setattr(hs._time, "time", lambda: fte.NOW)
    monkeypatch.setattr(ft.time, "time", lambda: fte.NOW)
    monkeypatch.setattr(ra.FocusWriter, "_apply", staticmethod(_apply_with_clock(ra.FocusWriter._apply)))
    return types.SimpleNamespace(path=path, state=state, writer=writer, mono=mono)


def _apply_with_clock(real):
    def apply(timer_path, command, device_id):
        with mock.patch.object(ft.FocusTimer, "__init__", _init_with_clock(ft.FocusTimer.__init__)):
            real(timer_path, command, device_id)
    return apply


def _init_with_clock(orig):
    def init(self, path, clock=None, adopt_dir_owner=False):
        orig(self, path, lambda: fte.NOW, adopt_dir_owner)
    return init


def post(body=None, headers=None, *, raw=None, auth=True, device=MAC, key=None, secret=SECRET, remote_env=None):
    h = {"Device-Id": device} if device else {}
    if auth:
        h["Authorization"] = "Bearer " + (key if key is not None else key_for(device or MAC, secret))
    h.update(headers or {})
    data = raw if raw is not None else json.dumps(body).encode()

    async def go():
        app = web.Application(middlewares=[hs._dotty_admin_auth_middleware])
        app.add_routes([web.post(ROUTE, fte.make_server()._dotty_focus_timer_write)])
        async with TestClient(TestServer(app)) as c:
            r = await c.post(ROUTE, data=data, headers=h)
            return r.status, dict(r.headers), await r.text()
    status, headers_, text = asyncio.run(go())
    return status, headers_, (json.loads(text) if text else None)


def test_start_writes_the_shared_timer_with_source_robot_and_replies_with_the_snapshot(rig):
    status, headers, body = post({"action": "start", "minutes": 25})
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert body["state"] == "running" and body["remaining_s"] == 1500 and body["duration_s"] == 1500
    stored = json.loads(rig.path.read_text())
    assert stored["state"] == "running" and stored["source"] == "robot" and stored["duration_s"] == 1500


def test_stop_stops_a_running_timer_and_is_harmless_when_nothing_runs(rig):
    assert post({"action": "stop"})[2]["state"] == "idle"                 # nothing running: idle, no error
    post({"action": "start", "minutes": 5})
    status, _, body = post({"action": "stop"})
    assert status == 200 and body["state"] == "stopped" and body["remaining_s"] == 300
    assert json.loads(rig.path.read_text())["source"] == "robot"


def test_a_robot_start_is_what_the_phone_and_voice_side_read(rig):
    post({"action": "start", "minutes": 15})
    seen = ft.FocusTimer(rig.path, lambda: fte.NOW).status()
    assert seen["state"] == "running" and seen["duration_s"] == 900 and seen["source"] == "robot"


@pytest.mark.parametrize("kw", [
    {"auth": False}, {"key": ""}, {"key": "x" * 64}, {"key": key_for(MAC, OTHER_SECRET)},
    {"key": key_for("11:22:33:44:55:66")},                            # another device's key
    {"key": key_for(MAC)[:-1]}, {"key": key_for(MAC) + "0"}, {"key": key_for(MAC).upper()},
])
def test_wrong_missing_or_foreign_keys_are_401_and_change_nothing(rig, kw):
    status, headers, body = post({"action": "start", "minutes": 25}, **kw)
    assert status == 401 and body == {"error": "not authorised"} and headers["WWW-Authenticate"] == "Bearer"
    assert not rig.path.exists()


@pytest.mark.parametrize("auth_header", ["Basic " + key_for(MAC), key_for(MAC), "Bearer", "bearer", "Bearer  ", "Token " + key_for(MAC)])
def test_only_the_bearer_scheme_is_accepted(rig, auth_header):
    assert post({"action": "stop"}, {"Authorization": auth_header}, auth=False)[0] == 401


def test_the_bearer_scheme_name_is_case_insensitive_and_padding_is_tolerated(rig):
    assert post({"action": "stop"}, {"Authorization": "bearer  " + key_for(MAC) + " "}, auth=False)[0] == 200


def test_a_non_ascii_key_is_a_clean_401_not_a_crash(rig):
    assert post({"action": "stop"}, key="é" * 10)[0] == 401


def test_the_device_id_is_required_and_must_be_well_formed(rig):
    assert post({"action": "stop"}, device=None)[0] == 400
    assert post({"action": "stop"}, device="bad id!", key="x")[0] == 400
    assert not rig.path.exists()


def test_the_allowlist_gates_the_post_too(rig, monkeypatch):
    monkeypatch.setattr(fte, "make_server", lambda auth=None: fte.hs.SimpleHttpServer(
        {"server": {"http_port": 8003, "auth": {"enabled": True, "allowed_devices": ["11:22:33:44:55:66"]}}}))
    status, _, body = post({"action": "stop"})
    assert status == 403 and body == {"error": "unknown device"}


def test_the_feature_is_off_without_a_secret_or_a_state_file_path(rig, monkeypatch):
    rig.writer._environ = {}
    assert post({"action": "stop"})[0] == 503
    rig.writer._environ = {"DOTTY_APPS_SECRET": "short"}
    assert post({"action": "stop"})[0] == 503
    rig.writer._environ = ENV
    monkeypatch.setenv("STACKCHAN_FOCUS_TIMER_FILE", "")
    status, _, body = post({"action": "stop"})
    assert status == 503 and body == {"error": "robot apps are not enabled"}


@pytest.mark.parametrize("body", [
    {"action": "start"}, {"action": "start", "minutes": 0}, {"action": "start", "minutes": 181}, {"action": "start", "minutes": -5},
    {"action": "start", "minutes": 2.5}, {"action": "start", "minutes": "25"}, {"action": "start", "minutes": True},
    {"action": "start", "minutes": None}, {"action": "start", "minutes": [25]}, {"action": "start", "minutes": 10 ** 30},
    {"action": "stop", "minutes": 5}, {"action": "pause"}, {"action": 5}, {"minutes": 5}, {},
    {"action": "start", "minutes": 5, "label": "x"}, {"action": "start", "minutes": 5, "extra": 1},
    [], "start", 5, None,
])
def test_only_start_1_to_180_whole_minutes_and_stop_are_accepted(rig, body):
    status, _, out = post(body)
    assert status == 400 and "error" in out and not rig.path.exists()


@pytest.mark.parametrize("minutes", [1, 180])
def test_the_bounds_themselves_are_accepted(rig, minutes):
    assert post({"action": "start", "minutes": minutes})[0] == 200


@pytest.mark.parametrize("raw", [b"", b"not json", b"{", b"\xff\xfe", b"NaN"])
def test_garbage_bodies_are_400(rig, raw):
    assert post(raw=raw)[0] == 400


def test_an_oversize_body_is_413_whether_or_not_it_declares_its_length(rig):
    big = b'{"action":"stop","pad":"' + b"a" * 300 + b'"}'
    assert post(raw=big)[0] == 413

    async def chunked():                           # no Content-Length: the bounded read still stops it
        async def gen():
            for _ in range(10):
                yield b"a" * 100
        app = web.Application()
        app.add_routes([web.post(ROUTE, fte.make_server()._dotty_focus_timer_write)])
        async with TestClient(TestServer(app)) as c:
            r = await c.post(ROUTE, data=gen(), headers={"Device-Id": MAC, "Authorization": "Bearer " + key_for(MAC)})
            return r.status
    assert asyncio.run(chunked()) == 413
    assert not rig.path.exists()


def test_a_key_attempt_flood_is_stopped_before_the_key_is_even_compared(rig):
    for _ in range(10):
        assert post({"action": "stop"}, key="0" * 64)[0] == 401
    status, headers, _ = post({"action": "stop"}, key="0" * 64)
    assert status == 429 and headers["Retry-After"] == "60"
    assert post({"action": "stop"})[0] == 429                            # even the right key waits: the caller is blocked
    rig.mono.now += 61
    assert post({"action": "stop"})[0] == 200


def test_authenticated_writes_are_limited_per_device_and_a_spoofer_cannot_use_up_the_real_budget(rig):
    for _ in range(5):
        post({"action": "stop"}, key="0" * 64)                           # five failures spoofing this device's id
    for _ in range(10):
        assert post({"action": "stop"})[0] == 200                        # the real robot still has all ten
    assert post({"action": "stop"})[0] == 429
    rig.mono.now += 61
    assert post({"action": "stop"})[0] == 200


def test_invalid_commands_from_an_authenticated_device_count_against_its_budget(rig):
    for _ in range(10):
        assert post({"action": "bad"})[0] == 400
    assert post({"action": "bad"})[0] == 429


def test_browsers_are_refused_even_with_a_key(rig):
    for h in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
        status, _, body = post({"action": "stop"}, h)
        assert status == 403 and "browser" in body["error"]
    assert not rig.path.exists()


def test_a_busy_or_broken_store_is_503_and_a_missing_module_is_503(rig):
    with mock.patch.object(ft, "LOCK_WAIT_S", 0.05):
        timer = ft.FocusTimer(rig.path)
        with timer._locked():
            status, _, body = post({"action": "stop"})
    assert status == 503 and "busy" in body["error"].lower()
    with mock.patch.object(ft.FocusTimer, "_save", side_effect=ft.TimerError("storage", "I couldn't save the timer.")):
        assert post({"action": "start", "minutes": 5})[0] == 503
    with mock.patch.dict(sys.modules, {"stackchan_apps": None}):
        status, _, body = post({"action": "stop"})
    assert status == 503 and body == {"error": "focus timer unavailable"}


def test_a_refusal_from_the_timer_is_a_400_with_its_words(rig):
    with mock.patch.object(ft.FocusTimer, "start", side_effect=ft.TimerError("minutes_out_of_range", "A focus timer can run from 1 to 180 minutes.")):
        status, _, body = post({"action": "start", "minutes": 5})
    assert status == 400 and "1 to 180" in body["error"]


def test_nothing_secret_is_in_any_response_or_log(rig, caplog):
    caplog.set_level(logging.DEBUG)
    outputs = [post({"action": "start", "minutes": 5}), post({"action": "stop"}), post({"action": "x"}), post({"action": "stop"}, key="0" * 64),
               post({"action": "stop"}, auth=False)]
    blob = json.dumps(outputs) + caplog.text
    assert SECRET not in blob and key_for(MAC) not in blob
    assert "0" * 64 not in caplog.text                                   # a wrong key a caller sent is not logged either
    assert "bad or missing key" in caplog.text and MAC in caplog.text    # but the refusal is, with the device id


def test_the_reply_and_the_get_agree(rig):
    status, _, posted = post({"action": "start", "minutes": 25})

    async def get():
        app = web.Application()
        app.add_routes([web.get(ROUTE, fte.make_server()._dotty_focus_timer)])
        async with TestClient(TestServer(app)) as c:
            return await (await c.get(ROUTE, headers={"Device-Id": MAC})).json()
    assert asyncio.run(get()) == posted and set(posted) == fte.KEYS


def test_the_post_never_blocks_the_event_loop_on_the_lock(rig):
    """A held lock makes the POST wait (up to the lock's bound) in a thread; a concurrent GET is still answered at once."""
    async def go():
        app = web.Application()
        srv = fte.make_server()
        app.add_routes([web.post(ROUTE, srv._dotty_focus_timer_write), web.get(ROUTE, srv._dotty_focus_timer)])
        async with TestClient(TestServer(app)) as c:
            with mock.patch.object(ft, "LOCK_WAIT_S", 0.6):
                with ft.FocusTimer(rig.path)._locked():
                    slow = asyncio.create_task(c.post(ROUTE, data=b'{"action":"stop"}', headers={"Device-Id": MAC, "Authorization": "Bearer " + key_for(MAC)}))
                    await asyncio.sleep(0.1)
                    t0 = asyncio.get_running_loop().time()
                    fast = await c.get(ROUTE, headers={"Device-Id": MAC})
                    assert fast.status == 200 and asyncio.get_running_loop().time() - t0 < 0.3
                    assert not slow.done()
                resp = await slow
                return resp.status
    assert asyncio.run(go()) in (200, 503)


# ---- ownership: xiaozhi is root, the state directory is the host user's ----------------------------------
def test_when_run_as_root_the_post_hands_the_state_file_and_the_lock_to_the_directory_owner(rig):
    owner = rig.state.stat()
    chowned = []
    with mock.patch.object(ft.os, "geteuid", return_value=0), \
         mock.patch.object(ft.os, "fchown", side_effect=lambda fd, uid, gid: chowned.append((uid, gid))):
        assert post({"action": "start", "minutes": 5})[0] == 200
    assert chowned == [(owner.st_uid, owner.st_gid)] * 2                  # the lock, then the file that replaces the state
    assert (rig.path.stat().st_mode & 0o777) == 0o600
    assert (rig.state / "focus-timer.json.lock").stat().st_mode & 0o777 == 0o600


_real_apply = ra.FocusWriter._apply     # the rig wraps _apply with a fixed clock; this is the unwrapped one


def test_the_post_asks_the_timer_to_adopt_the_directory_owner(rig):
    with mock.patch.object(ft, "FocusTimer") as timer_cls:
        timer_cls.return_value.stop.return_value = {}
        _real_apply(str(rig.path), {"action": "stop"}, MAC)
    assert timer_cls.call_args.kwargs == {"adopt_dir_owner": True}


def test_start_registers_the_get_and_the_post_and_the_admin_devices_route():
    captured = {}

    class Runner:
        def __init__(self, app):
            captured["app"] = app

        async def setup(self):
            pass

    class Site:
        def __init__(self, *a, **k):
            pass

        async def start(self):
            raise RuntimeError("stop here")

    with mock.patch.object(hs.web, "AppRunner", Runner), mock.patch.object(hs.web, "TCPSite", Site):
        with pytest.raises(RuntimeError, match="stop here"):
            asyncio.run(fte.make_server().start())
    routes = {(r.method, r.resource.canonical) for r in captured["app"].router.routes()}
    assert {("GET", ROUTE), ("POST", ROUTE), ("GET", "/xiaozhi/admin/devices")} <= routes
    assert ("DELETE", ROUTE) not in routes and ("PUT", ROUTE) not in routes
