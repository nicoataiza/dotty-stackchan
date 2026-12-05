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
