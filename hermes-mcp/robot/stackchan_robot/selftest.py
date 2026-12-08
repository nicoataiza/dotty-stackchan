"""Offline self-test and fake backend for the robot tools.

``FakeBackend`` is a loopback HTTP server imitating xiaozhi's admin routes (mcp-call,
set-head-angles, take-photo), the photo sink and DeepSeek's chat endpoint. ``selftest()`` runs
every tool against it with no network beyond 127.0.0.1. The unit tests reuse ``FakeBackend``
so the fake and the self-test cannot drift apart.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator

from . import tools

FAKE_TOKEN = "fake-admin-token"
FAKE_KEY = "fake-deepseek-key"
FAKE_JPEG = b"\xff\xd8\xff\xe0fake-jpeg-bytes"


class FakeBackend:
    """Configurable fake of the admin routes, the photo sink and DeepSeek."""

    def __init__(self) -> None:
        self.token = FAKE_TOKEN
        self.status: dict[str, int] = {}  # admin path -> forced HTTP status
        self.admin_body: Any = None  # replaces the admin JSON body when set
        self.photo_polls_until_ready = 0  # sink answers 404 this many times first
        self.sink_kind = "image"  # image | description | garbage
        self.sink_status = 200
        self.sink_bytes = FAKE_JPEG
        self.chat_status = 200
        self.chat_reply = "A tidy desk with a plant."
        self.chat_raw: bytes | None = None
        # live camera stream sink (/vision/stream/*): a frame appears once an arming mcp-call was sent
        self.stream_kid_mode = False
        self.stream_active = False
        self.stream_starts = True
        self.stream_status_code = 200
        self.stream_wake_code = 200      # /vision/stream/wake (403 = Kid Mode)
        self.stream_wakes = True         # the idle robot picks the wake request up from her poll
        self.calls: list[dict[str, Any]] = []
        backend = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:  # silence
                pass

            def _send(self, status: int, body: Any = None, raw: bytes | None = None, ctype: str = "application/json") -> None:
                raw = json.dumps(body).encode() if raw is None else raw
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                path = self.path.split("?")[0]
                backend.calls.append({"method": method, "path": path, "body": body,
                                      "token": self.headers.get("X-Admin-Token"),
                                      "auth": self.headers.get("Authorization")})
                if path.startswith("/xiaozhi/admin/"):
                    if self.headers.get("X-Admin-Token", "") != backend.token:
                        return self._send(401, {"error": "unauthorized"})
                    status = backend.status.get(path, 200)
                    reply = backend.admin_body if backend.admin_body is not None else {"ok": status == 200}
                    return self._send(status, reply)
                if path == "/vision/latest":
                    polls = sum(c["path"] == "/vision/latest" for c in backend.calls)
                    if backend.sink_status != 200 or polls <= backend.photo_polls_until_ready:
                        return self._send(backend.sink_status if backend.sink_status != 200 else 404, {"error": "none yet"})
                    if backend.sink_kind == "image":
                        return self._send(200, raw=backend.sink_bytes, ctype="image/jpeg")
                    if backend.sink_kind == "description":
                        return self._send(200, {"description": "A cat on a sofa."})
                    return self._send(200, raw=b"not json", ctype="text/plain")
                if path.startswith("/vision/stream/"):
                    return self._stream(path)
                if path == "/v1/chat/completions":
                    if self.headers.get("Authorization") != f"Bearer {FAKE_KEY}":
                        return self._send(401, {"error": "bad key"})
                    reply = {"choices": [{"message": {"content": backend.chat_reply}}]}
                    return self._send(backend.chat_status, reply, backend.chat_raw)
                self._send(404, {"error": "not found"})

            def _stream(self, path: str) -> None:
                armed = any(c["path"] == "/xiaozhi/admin/mcp-call" and c["body"].get("tool") == "self.camera.stream"
                            and c["body"].get("arguments", {}).get("on") is True for c in backend.calls)
                if backend.status.get("/xiaozhi/admin/mcp-call", 200) != 200:
                    armed = False            # the command never reached her
                woken = backend.stream_wakes and any(c["path"] == "/vision/stream/wake" for c in backend.calls)
                armed = armed or woken
                if path == "/vision/stream/status":
                    if backend.stream_status_code != 200:
                        return self._send(backend.stream_status_code, {"error": "forced"})
                    return self._send(200, {"active": backend.stream_active, "seq": 7, "frames": 0, "fps": 0.0,
                                            "kid_mode": backend.stream_kid_mode})
                if path == "/vision/stream/latest":
                    if armed and backend.stream_starts:
                        return self._send(200, raw=FAKE_JPEG, ctype="image/jpeg")
                    return self._send(204, raw=b"")
                if path == "/vision/stream/wake":
                    if backend.stream_wake_code != 200:
                        return self._send(backend.stream_wake_code, {"ok": False, "error": "kid_mode"})
                    return self._send(200, {"ok": True, "active": False, "id": 1234})
                if path == "/vision/stream/stop":
                    return self._send(200, {"ok": True, "was_active": backend.stream_active})
                self._send(404, {"error": "not found"})

            def do_GET(self) -> None:  # noqa: N802
                self._handle("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._handle("POST")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@contextmanager
def fake_environment(backend: FakeBackend) -> Iterator[None]:
    """Point the tools' env at the fake backend; restore on exit."""
    env = {
        "DOTTY_ADMIN_URL": backend.url, "DOTTY_ADMIN_TOKEN": FAKE_TOKEN,
        "DEEPSEEK_API_KEY": FAKE_KEY, "DEEPSEEK_BASE_URL": backend.url + "/v1",
        "DOTTY_VISION_LATEST_URL": backend.url + "/vision/latest",
    }
    saved = {k: os.environ.get(k) for k in list(env) + ["STACKCHAN_VISION_MODEL"]}
    os.environ.update(env)
    os.environ.pop("STACKCHAN_VISION_MODEL", None)
    tools._reset_state()
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        tools._reset_state()


def selftest() -> int:
    """Exercise every tool offline. Returns 0 on success, 1 on the first failure."""
    backend = FakeBackend()
    steps = [
        ("robot_lights", {"color": "blue", "brightness": 40}, True),
        ("robot_lights", {"off": True}, True),
        ("robot_lights", {"color": "chartreuse"}, False),
        ("robot_look", {"yaw": 30, "pitch": 40}, True),
        ("robot_look", {"yaw": "far", "pitch": 40}, False),
        ("robot_what_do_you_see", {"question": "What is on the desk?"}, True),
        ("robot_what_do_you_see", {"question": "again?"}, False),  # within the 5 s photo gap
    ]
    try:
        with fake_environment(backend):
            for tool, args, expect in steps:
                res = tools.call(tool, args, timeout_s=5.0)
                if res["ok"] is not expect or not res["say"] or not isinstance(res["data"], dict):
                    print(f"selftest FAIL: {tool} {args} -> {res}")
                    return 1
                print(f"ok   {tool:<22} {res['say'][:60]}")
    finally:
        backend.close()
    print("selftest passed")
    return 0
