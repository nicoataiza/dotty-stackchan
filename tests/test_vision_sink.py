"""The Pi photo sink (custom-providers/xiaozhi-patches/vision_sink.py) and its wiring in http_server.py.

Decision #29: the robot's photo POST is kept in memory; ``GET /mcp/vision/latest?since=`` answers 204
until a newer photo exists, then the image bytes, to loopback callers only.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import importlib.util as ilu
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

PATCHES = Path(__file__).resolve().parents[1] / "custom-providers" / "xiaozhi-patches"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


class FakeStockHandler:
    """Stands in for upstream's VisionHandler: token check, logger, CORS."""

    valid = (True, "dev-1")

    def __init__(self, config: dict) -> None:
        self.config = config
        self.logger = MagicMock()

    def _verify_auth_token(self, request):
        return self.valid

    def _add_cors_headers(self, response):
        response.headers["Access-Control-Allow-Origin"] = "*"

    async def handle_get(self, request):
        return web.Response(text="stock")

    handle_post = handle_options = handle_get


@pytest.fixture(scope="module")
def sink_mod():
    stub = types.ModuleType("core.api.vision_handler")
    stub.VisionHandler = FakeStockHandler
    saved = {n: sys.modules.get(n) for n in ("core", "core.api", "core.api.vision_handler")}
    sys.modules.setdefault("core", types.ModuleType("core"))
    sys.modules.setdefault("core.api", types.ModuleType("core.api"))
    sys.modules["core.api.vision_handler"] = stub
    spec = ilu.spec_from_file_location("vision_sink_under_test", PATCHES / "vision_sink.py")
    mod = ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    yield mod
    for name, old in saved.items():
        if old is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = old


def run(coro):
    return asyncio.run(coro)


def client_for(handler):
    app = web.Application()
    app.add_routes([web.post("/mcp/vision/explain", handler.handle_post),
                    web.get("/mcp/vision/latest", handler.handle_latest)])
    return TestClient(TestServer(app))


def upload(data: bytes, *, question: str | None = "what is this", filename: str = "photo.jpg") -> FormData:
    form = FormData()
    if question is not None:
        form.add_field("question", question)
    form.add_field("file", data, filename=filename, content_type="image/jpeg")
    return form


async def post_and_get(handler, form, headers=None):
    async with client_for(handler) as c:
        resp = await c.post("/mcp/vision/explain", data=form, headers=headers or {"Device-Id": "dev-1"})
        return resp.status, await resp.json(content_type=None), resp.headers.get("Access-Control-Allow-Origin")


# --- store ---------------------------------------------------------------------------------
def test_sniff_image_accepts_jpeg_and_png_only(sink_mod):
    assert sink_mod.sniff_image(JPEG) == "image/jpeg"
    assert sink_mod.sniff_image(PNG) == "image/png"
    for junk in (b"", b"GIF89a....", b"<html>", b"\xff\xd8"):
        assert sink_mod.sniff_image(junk) is None


def test_store_latest_boundaries_below_equal_above(sink_mod):
    store = sink_mod.PhotoStore()
    assert store.latest() is None and store.latest(0.0) is None
    stamp = store.put(JPEG, "image/jpeg", now=100.0)
    assert stamp == 100.0
    assert store.latest() == (JPEG, "image/jpeg", 100.0)
    assert store.latest(99.999) is not None          # since below the photo
    assert store.latest(100.0) is None               # since equal: not newer
    assert store.latest(100.001) is None             # since above
    assert store.put(PNG, "image/png")  # default clock


# --- POST ---------------------------------------------------------------------------------
def test_post_keeps_the_photo_and_answers_the_robot(sink_mod):
    h = sink_mod.VisionSinkHandler({})
    status, body, cors = run(post_and_get(h, upload(JPEG)))
    assert status == 200 and body == {"success": True, "action": "RESPONSE", "response": "Photo received."}
    assert cors == "*"
    data, mime, _ = h.store.latest()
    assert (data, mime) == (JPEG, "image/jpeg")
    h.logger.bind.assert_called()


def test_post_accepts_png_and_a_missing_question(sink_mod):
    h = sink_mod.VisionSinkHandler({})
    assert run(post_and_get(h, upload(PNG, question=None, filename="p.png")))[1]["success"] is True
    assert h.store.latest()[1] == "image/png"


@pytest.mark.parametrize("data, why", [
    (b"GIF89a" + b"\x00" * 20, "only JPEG and PNG"),
    (b"not an image at all", "only JPEG and PNG"),
    (b"", "photo is empty"),
])
def test_post_refuses_bad_images_and_keeps_the_previous_photo(sink_mod, data, why):
    h = sink_mod.VisionSinkHandler({})
    h.store.put(JPEG, "image/jpeg", now=1.0)
    status, body, _ = run(post_and_get(h, upload(data)))
    assert status == 200 and body["success"] is False and why in body["message"]
    assert h.store.latest()[2] == 1.0


def test_post_with_a_bad_token_is_401_and_stores_nothing(sink_mod):
    class Denied(sink_mod.VisionSinkHandler):
        def _verify_auth_token(self, request):
            return False, None
    h = Denied({})
    status, body, _ = run(post_and_get(h, upload(JPEG)))
    assert status == 401 and body["success"] is False and h.store.latest() is None
    # A refused upload is logged, so "the robot never sent it" and "we refused it" can be told apart.
    warned = h.logger.bind.return_value.warning.call_args
    assert warned is not None and "invalid or expired token" in warned.args[0]


def test_post_with_a_device_id_that_does_not_match_the_token(sink_mod):
    h = sink_mod.VisionSinkHandler({})
    status, body, _ = run(post_and_get(h, upload(JPEG), headers={"Device-Id": "someone-else"}))
    assert status == 200 and "does not match" in body["message"] and h.store.latest() is None


def test_post_over_the_size_cap_is_refused_by_header_and_by_stream(sink_mod, monkeypatch):
    h = sink_mod.VisionSinkHandler({})
    monkeypatch.setattr(sink_mod, "MAX_PHOTO_BYTES", 1000)
    big = JPEG + b"\x00" * 2000
    # Content-Length alone is over the cap (+ question + framing slack).
    monkeypatch.setattr(sink_mod, "MAX_QUESTION_BYTES", 0)
    assert "too large" in run(post_and_get(h, upload(big * 3)))[1]["message"]
    # Chunked upload: no Content-Length, so the streaming cap catches it.

    async def chunked():
        async def gen():
            yield b"--B\r\nContent-Disposition: form-data; name=\"file\"; filename=\"p.jpg\"\r\n\r\n"
            yield JPEG
            for _ in range(8):
                yield b"\x00" * 500
            yield b"\r\n--B--\r\n"
        async with client_for(h) as c:
            r = await c.post("/mcp/vision/explain", data=gen(), headers={
                "Device-Id": "dev-1", "Content-Type": "multipart/form-data; boundary=B"})
            return await r.json(content_type=None)
    assert "too large" in run(chunked())["message"]
    assert h.store.latest() is None


def test_post_that_is_not_multipart_or_has_no_file(sink_mod):
    h = sink_mod.VisionSinkHandler({})

    async def plain():
        async with client_for(h) as c:
            r = await c.post("/mcp/vision/explain", data=b"{}", headers={"Device-Id": "dev-1", "Content-Type": "application/json"})
            return await r.json(content_type=None)
    assert "multipart" in run(plain())["message"]
    only_question = FormData(default_to_multipart=True)
    only_question.add_field("question", "hi")
    assert "no photo" in run(post_and_get(h, only_question))[1]["message"]
    assert h.store.latest() is None


def test_post_without_the_base_class_cors_helper_still_answers(sink_mod):
    class NoCors(sink_mod.VisionSinkHandler):
        _add_cors_headers = None
    status, body, cors = run(post_and_get(NoCors({}), upload(JPEG)))
    assert status == 200 and body["success"] is True and cors is None


# --- GET /mcp/vision/latest ---------------------------------------------------------------------
async def fetch(handler, query=""):
    async with client_for(handler) as c:
        r = await c.get("/mcp/vision/latest" + query)
        return r.status, await r.read(), dict(r.headers)


def test_get_is_204_until_a_photo_newer_than_since_exists(sink_mod):
    h = sink_mod.VisionSinkHandler({})
    assert run(fetch(h, "?since=0"))[0] == 204                      # nothing yet
    h.store.put(JPEG, "image/jpeg", now=500.0)
    assert run(fetch(h, "?since=500.0"))[0] == 204                  # not newer
    assert run(fetch(h, "?since=1e9"))[0] == 204
    status, body, headers = run(fetch(h, "?since=499.5"))
    assert status == 200 and body == JPEG
    assert headers["Content-Type"] == "image/jpeg" and headers["X-Photo-Time"] == "500.000"
    assert headers["Cache-Control"] == "no-store"


def test_get_without_since_returns_the_latest_whatever_its_age(sink_mod):
    h = sink_mod.VisionSinkHandler({})
    assert run(fetch(h))[0] == 204
    h.store.put(PNG, "image/png", now=1.0)
    status, body, headers = run(fetch(h))
    assert (status, body, headers["Content-Type"]) == (200, PNG, "image/png")


@pytest.mark.parametrize("since", ["abc", "", "nan"])
def test_get_rejects_a_bad_since(sink_mod, since):
    h = sink_mod.VisionSinkHandler({})
    h.store.put(JPEG, "image/jpeg", now=1.0)
    assert run(fetch(h, f"?since={since}"))[0] == 400


def test_get_refuses_every_non_loopback_peer(sink_mod):
    h = sink_mod.VisionSinkHandler({})
    h.store.put(JPEG, "image/jpeg", now=1.0)
    for remote in ("192.168.1.50", "10.0.0.2", "fe80::1", None, "::ffff:127.0.0.1"):
        resp = run(h.handle_latest(types.SimpleNamespace(remote=remote, query={})))
        assert resp.status == 403, remote
    ok = run(h.handle_latest(types.SimpleNamespace(remote="::1", query={})))
    assert ok.status == 200


# --- http_server.py wiring ---------------------------------------------------------------------
@pytest.fixture
def http_server_mod(sink_mod):
    names = ("config", "config.logger", "core", "core.api", "core.api.ota_handler", "core.api.vision_handler",
             "core.api.robot_apps", "core.portal_bridge", "core.utils", "core.utils.device_command", "core.api.vision_sink")
    saved = {n: sys.modules.get(n) for n in names}
    for n in names:
        sys.modules[n] = MagicMock()
    sys.modules["config.logger"].setup_logging = lambda: MagicMock()
    sys.modules["core.portal_bridge"].active_connections = {}
    sys.modules["core.api.vision_sink"].VisionSinkHandler = sink_mod.VisionSinkHandler
    sys.modules["core.api.vision_handler"].VisionHandler = FakeStockHandler  # upstream's handler has no handle_latest
    spec = ilu.spec_from_file_location("http_server_sink_wiring", PATCHES / "http_server.py")
    mod = ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    yield mod
    for n, old in saved.items():
        if old is None:
            sys.modules.pop(n, None)
        else:
            sys.modules[n] = old


class _Stop(Exception):
    pass


def routes_after_start(mod, monkeypatch, env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    seen = {}

    class Runner:
        def __init__(self, app):
            seen["app"] = app

        async def setup(self):
            pass

    class Site:
        def __init__(self, *a):
            pass

        async def start(self):
            pass

    async def stop(_):
        raise _Stop

    monkeypatch.setattr(mod.web, "AppRunner", Runner)
    monkeypatch.setattr(mod.web, "TCPSite", Site)
    monkeypatch.setattr(mod.asyncio, "sleep", stop)
    server = mod.SimpleHttpServer({"server": {"http_port": 8003}})
    with pytest.raises(_Stop):
        run(server.start())
    return server, {r.resource.canonical for r in seen["app"].router.routes() if r.resource is not None}


def test_sink_is_wired_only_when_enabled(http_server_mod, monkeypatch, sink_mod):
    monkeypatch.delenv("DOTTY_VISION_SINK", raising=False)
    server, paths = routes_after_start(http_server_mod, monkeypatch, {})
    assert "/mcp/vision/latest" not in paths and "/mcp/vision/explain" in paths
    assert not isinstance(server.vision_handler, sink_mod.VisionSinkHandler)
    server, paths = routes_after_start(http_server_mod, monkeypatch, {"DOTTY_VISION_SINK": "1"})
    assert "/mcp/vision/latest" in paths and "/mcp/vision/explain" in paths
    assert isinstance(server.vision_handler, sink_mod.VisionSinkHandler)


def test_stream_routes_are_wired_with_the_sink(http_server_mod, monkeypatch):
    _, paths = routes_after_start(http_server_mod, monkeypatch, {"DOTTY_VISION_SINK": "1"})
    for path in ("/mcp/vision/stream", "/mcp/vision/stream/latest", "/mcp/vision/stream/status",
                 "/mcp/vision/stream/stop", "/mcp/vision/stream/wake"):
        assert path in paths, path
    monkeypatch.delenv("DOTTY_VISION_SINK", raising=False)
    _, paths = routes_after_start(http_server_mod, monkeypatch, {})
    assert "/mcp/vision/stream" not in paths


# --- live camera stream (plan 2026-12-07; AI-drafted, Claude Opus 5.5) ----------------------------
BOUNDARY = "hgframe"


def frame_part(jpeg: bytes) -> bytes:
    return (f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n".encode()
            + jpeg + b"\r\n")


def stream_client(handler):
    app = web.Application()
    app.add_routes([web.post("/mcp/vision/stream", handler.handle_stream_post),
                    web.get("/mcp/vision/stream/latest", handler.handle_stream_latest),
                    web.get("/mcp/vision/stream/status", handler.handle_stream_status),
                    web.post("/mcp/vision/stream/stop", handler.handle_stream_stop),
                    web.post("/mcp/vision/stream/wake", handler.handle_stream_wake)])
    return TestClient(TestServer(app))


async def push(handler, body_gen, headers=None):
    async with stream_client(handler) as c:
        r = await c.post("/mcp/vision/stream", data=body_gen(), headers=headers or {
            "Device-Id": "dev-1", "Content-Type": f"multipart/x-mixed-replace; boundary={BOUNDARY}"})
        return r.status, await r.json(content_type=None)


def frames_then_end(*jpegs):
    async def gen():
        for j in jpegs:
            yield frame_part(j)
        yield f"--{BOUNDARY}--\r\n".encode()
    return gen


@pytest.fixture
def no_kid_mode(monkeypatch, tmp_path):
    state = tmp_path / "kid-mode"
    state.write_text("false")
    monkeypatch.setenv("DOTTY_KID_MODE_STATE", str(state))
    return state


def test_frame_store_keeps_only_the_newest_frame_and_owner(sink_mod):
    clock = iter([10.0, 11.0, 12.0, 13.0, 14.0]).__next__
    fs = sink_mod.FrameStore(clock=clock)
    assert fs.latest() is None and fs.status()["active"] is False
    g1 = fs.open("dev-1")                       # started 10.0
    assert fs.put(g1, b"a") and fs.put(g1, b"b")  # 11.0, 12.0
    assert fs.latest() == (b"b", 2) and fs.latest(1) == (b"b", 2) and fs.latest(2) is None
    assert fs.status()["fps"] == 1.0
    g2 = fs.open("dev-1")                       # the robot reconnected: the old upload loses ownership
    assert not fs.owns(g1) and not fs.put(g1, b"old")
    fs.close(g1)                                # the old upload's close does not end the new one
    assert fs.status()["active"] is True
    assert fs.request_stop() is True and not fs.owns(g2) and not fs.put(g2, b"x")
    fs.close(g2)
    assert fs.status()["active"] is False and fs.request_stop() is False


def test_stream_upload_keeps_frames_and_ends_cleanly(sink_mod, no_kid_mode):
    h = sink_mod.VisionSinkHandler({})
    f1, f2, f3 = (JPEG[:-2] + bytes([i]) + b"\xff\xd9" for i in range(3))
    status, body = run(push(h, frames_then_end(f1, f2, f3)))
    assert status == 200 and body == {"success": True, "ended": "the robot ended it", "frames": 3}
    assert h.frames.latest() == (f3, 3) and h.frames.status()["active"] is False


def test_stream_upload_auth_and_device_checks(sink_mod, no_kid_mode):
    class Denied(sink_mod.VisionSinkHandler):
        def _verify_auth_token(self, request):
            return False, None
    assert run(push(Denied({}), frames_then_end(JPEG)))[0] == 401
    h = sink_mod.VisionSinkHandler({})
    status, body = run(push(h, frames_then_end(JPEG), headers={
        "Device-Id": "other", "Content-Type": f"multipart/x-mixed-replace; boundary={BOUNDARY}"}))
    assert status == 200 and "does not match" in body["message"] and h.frames.latest() is None


def test_stream_upload_with_the_robots_apps_key(sink_mod, no_kid_mode, monkeypatch):
    """Woken from idle she may hold no live vision token (it expires after an hour): her per-device apps key works."""
    spec = ilu.spec_from_file_location("core.api.robot_apps", PATCHES / "robot_apps.py")
    apps = ilu.module_from_spec(spec)
    spec.loader.exec_module(apps)
    monkeypatch.setitem(sys.modules, "core.api.robot_apps", apps)
    monkeypatch.setattr(sys.modules["core.api"], "robot_apps", apps, raising=False)
    monkeypatch.setenv("DOTTY_APPS_SECRET", "s" * 40)
    key = apps.derive_key("s" * 40, "aa:bb:cc:dd:ee:ff")

    class Expired(sink_mod.VisionSinkHandler):
        def _verify_auth_token(self, request):
            return False, None
    head = {"Device-Id": "aa:bb:cc:dd:ee:ff", "Content-Type": f"multipart/x-mixed-replace; boundary={BOUNDARY}"}
    h = Expired({})
    status, body = run(push(h, frames_then_end(JPEG), headers={**head, "Authorization": f"Bearer {key}"}))
    assert status == 200 and body["frames"] == 1 and h.frames.latest() == (JPEG, 1)
    for bad in (f"Bearer {key[:-1]}0", "Bearer ", ""):          # wrong key, empty, none
        assert run(push(Expired({}), frames_then_end(JPEG), headers={**head, "Authorization": bad}))[0] == 401, bad
    other = {**head, "Device-Id": "11:22:33:44:55:66", "Authorization": f"Bearer {key}"}   # another device's key
    assert run(push(Expired({}), frames_then_end(JPEG), headers=other))[0] == 401
    monkeypatch.delenv("DOTTY_APPS_SECRET")                     # no secret: the key path is off
    assert run(push(Expired({}), frames_then_end(JPEG), headers={**head, "Authorization": f"Bearer {key}"}))[0] == 401


@pytest.mark.parametrize("state", ["true", "garbage", None])
def test_stream_is_refused_in_kid_mode_and_when_the_state_is_unclear(sink_mod, monkeypatch, tmp_path, state):
    path = tmp_path / "kid-mode"
    if state is None:
        path.mkdir()                     # unreadable as a file: fail closed
    else:
        path.write_text(state)
    monkeypatch.setenv("DOTTY_KID_MODE_STATE", str(path))
    h = sink_mod.VisionSinkHandler({})
    status, body = run(push(h, frames_then_end(JPEG)))
    assert status == 403 and "Kid Mode" in body["message"] and h.frames.latest() is None


def test_kid_mode_default_comes_from_the_env_when_there_is_no_state_file(sink_mod, tmp_path):
    missing = str(tmp_path / "nope")
    assert sink_mod.kid_mode_on({"DOTTY_KID_MODE_STATE": missing}) is False
    assert sink_mod.kid_mode_on({"DOTTY_KID_MODE_STATE": missing, "DOTTY_KID_MODE": "true"}) is True
    assert sink_mod.kid_mode_on({}) is False


@pytest.mark.parametrize("bad, why", [(b"GIF89a....", "not a JPEG"), (JPEG + b"\x00" * 300, "too large")])
def test_a_bad_frame_ends_the_stream(sink_mod, no_kid_mode, monkeypatch, bad, why):
    monkeypatch.setattr(sink_mod, "MAX_FRAME_BYTES", 200)
    h = sink_mod.VisionSinkHandler({})
    status, body = run(push(h, frames_then_end(JPEG, bad, JPEG)))
    assert status == 200 and why in body["ended"] and body["frames"] == 1


def test_stop_from_the_pi_ends_the_upload_at_the_next_frame(sink_mod, no_kid_mode):
    h = sink_mod.VisionSinkHandler({})

    def gen():
        async def body():
            yield frame_part(JPEG)
            await asyncio.sleep(0.05)
            h.frames.request_stop()
            yield frame_part(JPEG)
            yield frame_part(JPEG)
            yield f"--{BOUNDARY}--\r\n".encode()
        return body()
    status, body = run(push(h, gen))
    assert body["ended"] == "stopped from the Pi" and body["frames"] == 1


def test_kid_mode_turning_on_mid_stream_ends_it(sink_mod, no_kid_mode, monkeypatch):
    monkeypatch.setattr(sink_mod, "KID_RECHECK_S", 0.0)
    h = sink_mod.VisionSinkHandler({})

    def gen():
        async def body():
            yield frame_part(JPEG)
            await asyncio.sleep(0.05)
            no_kid_mode.write_text("true")
            yield frame_part(JPEG)
            yield f"--{BOUNDARY}--\r\n".encode()
        return body()
    assert run(push(h, gen))[1]["ended"] == "Kid Mode turned on"


def test_stream_latest_long_polls_and_is_loopback_only(sink_mod):
    h = sink_mod.VisionSinkHandler({})

    async def scenario():
        g = h.frames.open("dev-1")
        async with stream_client(h) as c:
            r = await c.get("/mcp/vision/stream/latest?after=0")
            assert r.status == 204
            later = asyncio.get_running_loop().call_later(0.05, h.frames.put, g, JPEG)
            r = await c.get("/mcp/vision/stream/latest?after=0&wait=2")
            assert r.status == 200 and await r.read() == JPEG and r.headers["X-Frame-Seq"] == "1"
            later.cancel()
            r = await c.get("/mcp/vision/stream/latest?after=1&wait=0.05")
            assert r.status == 204
            for q in ("after=x", "wait=nan", "wait=abc"):
                assert (await c.get(f"/mcp/vision/stream/latest?{q}")).status == 400, q
            st = await (await c.get("/mcp/vision/stream/status")).json()
            assert st["active"] is True and st["seq"] == 1 and st["kid_mode"] is False
            assert (await (await c.post("/mcp/vision/stream/stop")).json()) == {"ok": True, "was_active": True}
    run(scenario())
    for handler in (h.handle_stream_latest, h.handle_stream_status, h.handle_stream_stop):
        resp = run(handler(types.SimpleNamespace(remote="192.168.1.9", query={})))
        assert resp.status == 403


# --- waking the idle robot (the wake request rides on her focus-timer poll) -------------------------------------------
def test_wake_request_lifecycle(sink_mod):
    now = [100.0]
    fs = sink_mod.FrameStore(clock=lambda: now[0])
    assert fs.pending_wake() is None and fs.status()["waking"] is False
    rid = fs.request_wake(5)                       # clamped to 10..600
    assert fs.pending_wake() == (rid, 10) and rid > 0 and fs.status()["waking"] is True
    rid2 = fs.request_wake(9999)
    assert rid2 != rid and fs.pending_wake() == (rid2, 600)   # a new press is a new id: she acts once per id
    fs.open("dev-1")                               # her upload arrived: the request is answered
    assert fs.pending_wake() is None
    fs.request_wake(300)
    fs.request_stop()                              # Stop before she woke: she must not start later
    assert fs.pending_wake() is None
    fs.request_wake(300)
    now[0] += sink_mod.WAKE_TTL_S + 1              # nobody picked it up: it expires, no stale start after a reboot
    assert fs.pending_wake() is None


def test_wake_route_and_poll_fields(sink_mod, no_kid_mode):
    h = sink_mod.VisionSinkHandler({})

    async def scenario():
        async with stream_client(h) as c:
            r = await c.post("/mcp/vision/stream/wake", json={"seconds": 120})
            body = await r.json()
            assert r.status == 200 and body["ok"] is True and body["active"] is False
            assert h.wake_fields() == {"cam_req": body["id"], "cam_s": 120}
            for bad in ({"seconds": "x"}, {"seconds": True}, ["x"]):
                assert (await c.post("/mcp/vision/stream/wake", json=bad)).status == 400, bad
            assert (await c.post("/mcp/vision/stream/wake", data=b"not json")).status == 400
            no_kid_mode.write_text("true")
            assert h.wake_fields() == {}            # Kid Mode turned on after the press: she is not woken
            r = await c.post("/mcp/vision/stream/wake", json={"seconds": 120})
            assert r.status == 403 and (await r.json())["error"] == "kid_mode"
            no_kid_mode.write_text("false")
            h.frames.open("dev-1")
            r = await c.post("/mcp/vision/stream/wake", json={})
            assert (await r.json()) == {"ok": True, "active": True}
            assert h.wake_fields() == {}
    run(scenario())
    resp = run(h.handle_stream_wake(types.SimpleNamespace(remote="192.168.1.9", query={})))
    assert resp.status == 403
