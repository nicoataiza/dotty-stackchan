"""The Pi photo sink (custom-providers/xiaozhi-patches/vision_sink.py) and its wiring in http_server.py.

Decision #29: the robot's photo POST is kept in memory; ``GET /mcp/vision/latest?since=`` answers 204
until a newer photo exists, then the image bytes, to loopback callers only.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import importlib.util as ilu
import hashlib
import hmac
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import aiohttp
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


_SINK_MOD: list = [None]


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
    seen = {"apps": [], "sites": []}

    class Runner:
        def __init__(self, app):
            seen.setdefault("app", app)
            seen["apps"].append(app)

        async def setup(self):
            pass

    class Site:
        def __init__(self, *a, **kw):
            seen["sites"].append((a[1:], kw))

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
    server.dotty_seen = seen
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
                 "/mcp/vision/stream/stop", "/mcp/vision/stream/wake", "/mcp/vision/stream/head"):
        assert path in paths, path
    monkeypatch.delenv("DOTTY_VISION_SINK", raising=False)
    _, paths = routes_after_start(http_server_mod, monkeypatch, {})
    assert "/mcp/vision/stream" not in paths


def test_the_encrypted_upload_port_holds_only_the_upload(http_server_mod, monkeypatch, tmp_path):
    import subprocess
    subprocess.run(["bash", str(Path(__file__).resolve().parents[1] / "deploy" / "pi" / "stream-tls.sh"), str(tmp_path)],
                   check=True, capture_output=True)
    server, _ = routes_after_start(http_server_mod, monkeypatch,
                                   {"DOTTY_VISION_SINK": "1", "DOTTY_STREAM_TLS_DIR": str(tmp_path)})
    seen = server.dotty_seen
    assert len(seen["apps"]) == 2 and seen["sites"][1][0][1] == 8443 and seen["sites"][1][1]["ssl_context"] is not None
    tls_paths = {r.resource.canonical for r in seen["apps"][1].router.routes()}
    assert tls_paths == {"/mcp/vision/stream"}                      # nothing else is served on the TLS port
    assert "ssl_context" not in seen["sites"][0][1]                 # the plain port is unchanged
    server, _ = routes_after_start(http_server_mod, monkeypatch,    # no certificate: no TLS port (and no stream)
                                   {"DOTTY_VISION_SINK": "1", "DOTTY_STREAM_TLS_DIR": str(tmp_path / "none")})
    assert len(server.dotty_seen["apps"]) == 1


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
                    web.post("/mcp/vision/stream/wake", handler.handle_stream_wake),
                    web.post("/mcp/vision/stream/head", handler.handle_stream_head)])
    return TestClient(TestServer(app))


@pytest.fixture(autouse=True)
def stream_secret(sink_mod, monkeypatch):
    """The apps secret the stream key derives from, and robot_apps importable as in the xiaozhi image."""
    spec = ilu.spec_from_file_location("core.api.robot_apps", PATCHES / "robot_apps.py")
    apps = ilu.module_from_spec(spec)
    spec.loader.exec_module(apps)
    monkeypatch.setitem(sys.modules, "core.api.robot_apps", apps)
    monkeypatch.setattr(sys.modules["core.api"], "robot_apps", apps, raising=False)
    monkeypatch.setenv("DOTTY_APPS_SECRET", "s" * 40)
    _SINK_MOD[0] = sink_mod
    return apps


def robot_headers(device="dev-1", key=None):
    from_sink = _SINK_MOD[0]
    return {"Device-Id": device, "Content-Type": f"multipart/x-mixed-replace; boundary={BOUNDARY}",
            "Authorization": f"Bearer {key if key is not None else from_sink.stream_key(device)}"}


async def push(handler, body_gen, headers=None, tls_only=False):
    handler.stream_tls_only = tls_only       # the plain test server; the real port is TLS (test_stream_over_real_tls)
    async with stream_client(handler) as c:
        r = await c.post("/mcp/vision/stream", data=body_gen(), headers=headers or robot_headers())
        if r.content_type == "application/json":
            return r.status, await r.json(content_type=None)
        # the open reply: text lines ("H <yaw> <pitch>", "S", and a last "E <why>" for the log)
        lines = (await r.text()).splitlines()
        ended = next((ln[2:] for ln in lines if ln.startswith("E ")), None)
        return r.status, {"lines": lines, "ended": ended, "frames": handler.frames.frames}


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
    assert status == 200 and body["ended"] == "the robot ended it" and body["frames"] == 3
    assert "S" not in body["lines"]                       # she ended it herself: no stop line
    assert h.frames.latest() == (f3, 3) and h.frames.status()["active"] is False


def test_stream_upload_needs_tls_and_her_stream_key(sink_mod, no_kid_mode, stream_secret):
    """Only over TLS, only with the stream key (written to her over USB). Her apps key and the vision token travel in
    plain HTTP elsewhere, so a listener could know them: neither opens the stream."""
    h = sink_mod.VisionSinkHandler({})
    status, body = run(push(h, frames_then_end(JPEG), tls_only=True))          # plain HTTP: refused
    assert status == 403 and "only over TLS" in body["message"] and h.frames.latest() is None
    key = sink_mod.stream_key("aa:bb:cc:dd:ee:ff")
    assert key == hmac.new(b"s" * 40, b"dotty-camera-stream-v1|aa:bb:cc:dd:ee:ff", hashlib.sha256).hexdigest()
    assert sink_mod.stream_key("AA:BB:CC:DD:EE:FF") == key                      # the id's case does not matter
    status, body = run(push(h, frames_then_end(JPEG), headers=robot_headers("aa:bb:cc:dd:ee:ff")))
    assert status == 200 and body["frames"] == 1 and h.frames.latest() == (JPEG, 1)
    apps_key = stream_secret.derive_key("s" * 40, "aa:bb:cc:dd:ee:ff")
    for bad in (f"Bearer {key[:-1]}{'0' if key[-1] != '0' else '1'}", "Bearer ", "", f"Bearer {apps_key}"):
        hd = {**robot_headers("aa:bb:cc:dd:ee:ff"), "Authorization": bad}
        assert run(push(sink_mod.VisionSinkHandler({}), frames_then_end(JPEG), headers=hd))[0] == 401, bad
    other = robot_headers("11:22:33:44:55:66", key=key)                         # another device's key
    assert run(push(sink_mod.VisionSinkHandler({}), frames_then_end(JPEG), headers=other))[0] == 401


def test_stream_key_is_off_without_the_apps_secret(sink_mod, no_kid_mode, monkeypatch):
    key = sink_mod.stream_key("dev-1")
    monkeypatch.delenv("DOTTY_APPS_SECRET")
    assert sink_mod.stream_key("dev-1") is None
    hd = robot_headers(key=key)
    assert run(push(sink_mod.VisionSinkHandler({}), frames_then_end(JPEG), headers=hd))[0] == 401


def test_stream_over_real_tls_with_the_pis_own_certificate(sink_mod, no_kid_mode, tmp_path, monkeypatch):
    """The real thing: a certificate like deploy/pi/stream-tls.sh makes, the upload over TLS, a client that trusts
    exactly that certificate (as the robot does); a client that trusts nothing else cannot be fooled by another one."""
    import ssl
    import subprocess
    script = Path(__file__).resolve().parents[1] / "deploy" / "pi" / "stream-tls.sh"
    subprocess.run(["bash", str(script), str(tmp_path)], check=True, capture_output=True)
    assert oct((tmp_path / "key.pem").stat().st_mode & 0o777) == "0o600"
    monkeypatch.setenv("DOTTY_STREAM_TLS_DIR", str(tmp_path))
    server_ctx = sink_mod.stream_tls_context()
    assert server_ctx is not None and server_ctx.minimum_version == ssl.TLSVersion.TLSv1_2
    h = sink_mod.VisionSinkHandler({})
    app = web.Application()
    app.add_routes([web.post("/mcp/vision/stream", h.handle_stream_post)])

    async def go():
        srv = TestServer(app)
        await srv.start_server(ssl=server_ctx)
        try:
            pinned = ssl.create_default_context(cafile=str(tmp_path / "cert.pem"))
            pinned.check_hostname = False                       # the robot pins the certificate, not a name
            async with aiohttp.ClientSession() as cs:
                url = f"https://127.0.0.1:{srv.port}/mcp/vision/stream"
                r = await cs.post(url, data=frames_then_end(JPEG)(), headers=robot_headers(), ssl=pinned)
                assert r.status == 200 and "E the robot ended it" in await r.text()
                with pytest.raises(aiohttp.ClientConnectorCertificateError):
                    await cs.post(url, data=b"x", ssl=ssl.create_default_context())   # trusts the usual CAs only
        finally:
            await srv.close()
    run(go())
    assert h.frames.latest() == (JPEG, 1)
    monkeypatch.setenv("DOTTY_STREAM_TLS_DIR", str(tmp_path / "missing"))
    assert sink_mod.stream_tls_context() is None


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
    assert body["ended"] == "stopped from the Pi" and body["frames"] == 1 and body["lines"][0] == "S"
    assert h.frames.status()["ended"] == "stopped from the Pi"           # the dashboard can say why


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


# --- the open reply: head moves and an immediate stop (hg_stream::ReplyReader on the robot) -----------------------------
def test_head_moves_reach_the_robot_on_the_open_reply_newest_wins(sink_mod, no_kid_mode, monkeypatch):
    monkeypatch.setattr(sink_mod, "HEAD_MIN_INTERVAL_S", 0.05)
    h = sink_mod.VisionSinkHandler({})
    assert h.frames.set_head(1, 5) is False                 # nothing streaming: refused

    def gen():
        async def body():
            yield frame_part(JPEG)
            await asyncio.sleep(0.02)
            assert h.frames.set_head(10, 20)
            await asyncio.sleep(0.1)
            assert h.frames.set_head(-5, 30) and h.frames.set_head(-999, 999)   # coalesced, clamped
            await asyncio.sleep(0.15)
            yield frame_part(JPEG)
            yield f"--{BOUNDARY}--\r\n".encode()
        return body()
    status, body = run(push(h, gen))
    heads = [ln for ln in body["lines"] if ln.startswith("H ")]
    assert status == 200 and heads == ["H 10 20", "H -128 87"] and body["frames"] == 2


def test_head_route(sink_mod, no_kid_mode):
    h = sink_mod.VisionSinkHandler({})

    async def scenario():
        async with stream_client(h) as c:
            r = await c.post("/mcp/vision/stream/head", json={"yaw": 1, "pitch": 10})
            assert r.status == 409 and (await r.json())["error"] == "not_streaming"
            h.frames.open("dev-1")
            assert (await c.post("/mcp/vision/stream/head", json={"yaw": 1, "pitch": 10})).status == 200
            assert h.frames.take_head() == (1, 10)
            for bad in ({"yaw": "1", "pitch": 10}, {"yaw": True, "pitch": 10}, {"yaw": 1}, [1, 2]):
                assert (await c.post("/mcp/vision/stream/head", json=bad)).status == 400, bad
    run(scenario())
    assert run(h.handle_stream_head(types.SimpleNamespace(remote="192.168.1.9"))).status == 403


def test_a_stalled_link_ends_the_stream_quickly(sink_mod, no_kid_mode, monkeypatch):
    monkeypatch.setattr(sink_mod, "FRAME_GAP_TIMEOUT_S", 0.2)
    h = sink_mod.VisionSinkHandler({})

    def gen():
        async def body():
            yield frame_part(JPEG)
            await asyncio.sleep(1.0)                        # Wi-Fi stalls: nothing arrives
            yield frame_part(JPEG)
        return body()
    status, body = run(push(h, gen))
    assert "stalled" in body["ended"] and body["lines"][0] == "S" and h.frames.status()["active"] is False
    assert "stalled" in h.frames.status()["ended"]


# --- frames over UDP (cam-udp.patch, 2026-12-08) ---------------------------------------------

def udp_datagrams(mod, session: int, key: bytes, frame: int, jpeg: bytes, part_bytes: int | None = None):
    """What her firmware sends for one frame (hg_stream::PackUdpHeader + AES-256-GCM)."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    size = part_bytes or mod.UDP_PART_BYTES
    chunks = [jpeg[i:i + size] for i in range(0, len(jpeg), size)] or [b""]
    out = []
    for i, chunk in enumerate(chunks):
        header = mod.UDP_HEADER.pack(mod.UDP_MAGIC, session, frame, i, len(chunks))
        out.append(header + AESGCM(key).encrypt(header[4:] + b"\0\0", chunk, header))
    return out


def big_jpeg(n: int, tag: int = 0) -> bytes:
    return b"\xff\xd8\xff\xe0" + bytes([tag]) * n + b"\xff\xd9"


def test_udp_assembler_rebuilds_frames_in_any_part_order(sink_mod):
    got = []
    a = sink_mod.UdpFrameAssembler(7, b"k" * 32, got.append)
    jpeg = big_jpeg(3000)
    parts = udp_datagrams(sink_mod, 7, b"k" * 32, 1, jpeg)
    assert len(parts) == 3
    assert not a.datagram(parts[2]) and not a.datagram(parts[0]) and a.datagram(parts[1])
    assert got == [jpeg] and a.last_frame == 1 and a.dropped == 0


def test_udp_frame_missing_a_part_is_dropped_and_the_next_frame_still_shows(sink_mod):
    got = []
    a = sink_mod.UdpFrameAssembler(7, b"k" * 32, got.append)
    f1, f2 = big_jpeg(2500, 1), big_jpeg(2500, 2)
    p1, p2 = udp_datagrams(sink_mod, 7, b"k" * 32, 1, f1), udp_datagrams(sink_mod, 7, b"k" * 32, 2, f2)
    a.datagram(p1[0])                                   # frame 1 loses its other parts on the Wi-Fi
    for d in p2:
        a.datagram(d)
    assert got == [f2]
    for d in p1[1:]:                                    # frame 1's parts arriving late are not shown (older)
        assert not a.datagram(d)
    assert got == [f2]


def test_udp_refuses_forged_tampered_replayed_and_foreign_datagrams(sink_mod):
    got = []
    key = b"k" * 32
    a = sink_mod.UdpFrameAssembler(7, key, got.append)
    good = udp_datagrams(sink_mod, 7, key, 5, JPEG)[0]
    flipped = good[:-1] + bytes([good[-1] ^ 1])
    moved = sink_mod.UDP_HEADER.pack(sink_mod.UDP_MAGIC, 7, 6, 0, 1) + good[sink_mod.UDP_HEADER.size:]  # other frame no.
    wrong_key = udp_datagrams(sink_mod, 7, b"x" * 32, 5, JPEG)[0]
    other_session = udp_datagrams(sink_mod, 8, key, 5, JPEG)[0]
    for bad in (flipped, moved, wrong_key, other_session, b"HGV1" + b"\0" * 10, b"junk", good[:20]):
        assert not a.datagram(bad)
    assert got == [] and a.dropped == 7
    assert a.datagram(good) and got == [JPEG]
    assert not a.datagram(good) and got == [JPEG]      # a replay of the same frame is not shown again


def test_udp_caps_pending_frames_and_frame_size(sink_mod, monkeypatch):
    got = []
    key = b"k" * 32
    a = sink_mod.UdpFrameAssembler(7, key, got.append)
    for f in range(1, 10):                              # many first parts, never completed: memory stays bounded
        a.datagram(udp_datagrams(sink_mod, 7, key, f, big_jpeg(2500, f))[0])
    assert len(a._pending) == sink_mod.UDP_PENDING_FRAMES
    monkeypatch.setattr(sink_mod, "MAX_FRAME_BYTES", 2000)
    for d in udp_datagrams(sink_mod, 7, key, 20, big_jpeg(2500)):
        a.datagram(d)
    assert got == []


def test_udp_server_routes_by_session_and_forgets_removed_streams(sink_mod):
    srv = sink_mod.UdpFrameServer()
    got = []
    session, key, stream = srv.add(got.append)
    assert len(key) == 32 and session != 0 and srv.streams[session] is stream
    for d in udp_datagrams(sink_mod, session, key, 1, JPEG):
        srv.datagram_received(d, ("192.0.2.1", 5000))
    assert got == [JPEG]
    srv.remove(session)
    for d in udp_datagrams(sink_mod, session, key, 2, JPEG):
        srv.datagram_received(d, ("192.0.2.1", 5000))
    assert got == [JPEG]
    srv.datagram_received(b"nope", ("192.0.2.1", 5000))      # not ours: ignored


async def raw_upload(c, headers):
    """Opens the upload the way her firmware does: a raw chunked POST whose reply is read while the body stays open."""
    reader, writer = await asyncio.open_connection(c.server.host, c.server.port)
    head = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
    writer.write(f"POST /mcp/vision/stream HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n{head}\r\n".encode())
    await writer.drain()
    while (await reader.readline()) not in (b"\r\n", b""):
        pass                                              # the reply's status line and headers
    return reader, writer


async def reply_lines(reader, until=None, timeout=5.0):
    """The reply body's text lines (chunk-size lines skipped), up to the line ``until`` or the end."""
    lines = []
    while True:
        raw = await asyncio.wait_for(reader.readline(), timeout)
        if not raw:
            return lines
        text = raw.decode().strip()
        if not text or all(ch in "0123456789abcdef" for ch in text):
            continue
        lines.append(text)
        if until is not None and text.startswith(until):
            return lines


def end_body(writer):
    tail = f"--{BOUNDARY}--\r\n".encode()
    writer.write(f"{len(tail):x}\r\n".encode() + tail + b"\r\n0\r\n\r\n")


def test_stream_in_udp_mode_hands_the_key_over_tls_and_takes_udp_frames(sink_mod, no_kid_mode):
    """The whole path: she asks for UDP on the (TLS) upload, the first reply line carries the port, session and key, her
    frames arrive as datagrams, and the stream ends when she closes the upload."""
    h = sink_mod.VisionSinkHandler({})
    h.stream_udp_port = 0                                 # any free port for the test
    h.stream_tls_only = False
    f1, f2 = big_jpeg(3000, 1), big_jpeg(100, 2)

    async def full():
        async with stream_client(h) as c:
            reader, writer = await raw_upload(c, {**robot_headers(), "X-HG-Transport": "udp"})
            (first,) = await reply_lines(reader, until="U ")
            tag, port, session_hex, key_hex = first.split()
            assert int(port) == h.udp_port and len(key_hex) == 64
            transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                asyncio.DatagramProtocol, remote_addr=("127.0.0.1", int(port)))
            for n, jpeg in ((1, f1), (2, f2)):
                for d in udp_datagrams(sink_mod, int(session_hex, 16), bytes.fromhex(key_hex), n, jpeg):
                    transport.sendto(d)
            for _ in range(100):
                if h.frames.frames == 2:
                    break
                await asyncio.sleep(0.02)
            transport.close()
            end_body(writer)
            rest = await reply_lines(reader, until="E ")
            writer.close()
            return rest

    rest = run(full())
    assert h.frames.frames == 2 and h.frames.latest() == (f2, 2)
    assert "E the robot ended it" in rest
    assert h.udp.streams == {}                            # the session (and its key) is gone


def test_stream_without_the_udp_header_still_takes_tls_frames(sink_mod, no_kid_mode):
    h = sink_mod.VisionSinkHandler({})
    h.stream_udp_port = 0
    status, body = run(push(h, frames_then_end(JPEG)))
    assert status == 200 and body["frames"] == 1 and not any(ln.startswith("U ") for ln in body["lines"])
    assert h.udp is None                                  # the UDP port is opened only when a robot asks for it


def test_udp_stream_ends_when_no_frame_completes_in_time(sink_mod, no_kid_mode, monkeypatch):
    monkeypatch.setattr(sink_mod, "UDP_GAP_TIMEOUT_S", 0.3)
    h = sink_mod.VisionSinkHandler({})
    h.stream_udp_port = 0
    h.stream_tls_only = False

    async def go():
        async with stream_client(h) as c:
            reader, writer = await raw_upload(c, {**robot_headers(), "X-HG-Transport": "udp"})
            lines = await reply_lines(reader, until="E ")
            writer.close()
            return lines

    lines = run(go())
    assert lines[0].startswith("U ") and "S" in lines and lines[-1] == "E no frames for 0 s"
    assert h.frames.status()["active"] is False and h.udp.streams == {}
