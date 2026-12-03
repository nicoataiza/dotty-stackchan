"""Offline self-test and fake backend for the voice tools.

``FakeBackend`` is a loopback HTTP server that imitates xiaozhi's admin routes, a vision
sink and DeepSeek's chat endpoint. ``selftest()`` runs every tool against it with a
temporary memory directory and no network beyond 127.0.0.1. The unit tests reuse
``FakeBackend`` so the fake and the self-test cannot drift apart.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator

from . import tools

FAKE_TOKEN = "fake-admin-token"
FAKE_KEY = "fake-deepseek-key"


class FakeBackend:
    """Configurable fake of the admin routes, the vision sink and DeepSeek."""

    def __init__(self) -> None:
        self.songs = ["purr.opus", "twinkle twinkle.mid", "happy birthday.mp3"]
        self.base = "/songs"
        self.token = FAKE_TOKEN
        self.delay = 0.0
        self.photo_status = 200
        self.play_status = 200
        self.description: str | None = "A tidy desk with a plant."
        self.think_status = 200
        self.think_reply = "It is 42."
        self.songs_status = 200
        self.songs_raw: Any = None  # replaces the songs JSON body when set
        self.think_raw: bytes | None = None  # replaces the chat JSON body when set
        self.vision_delay = 0.0
        # The photo sink (decision #29): 204 for the first `sink_204s` polls, then the image bytes.
        # Set `photo_image = None` to fall back to a sink that answers {"description": ...} itself.
        self.photo_image: bytes | None = b"\xff\xd8\xff\xe0fake-jpeg\xff\xd9"
        self.photo_mime = "image/jpeg"
        self.sink_204s = 1
        self.sink_polls = 0
        self.vision_reply = "A tidy desk with a plant."
        self.vision_status = 200
        self.calls: list[dict[str, Any]] = []
        backend = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:  # silence
                pass

            def _send(self, status: int, body: Any, raw: bytes | None = None) -> None:
                raw = json.dumps(body).encode() if raw is None else raw
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                path = self.path.split("?")[0]
                backend.calls.append({"method": method, "path": path, "body": body, "query": self.path.partition("?")[2],
                                      "token": self.headers.get("X-Admin-Token"),
                                      "auth": self.headers.get("Authorization")})
                if backend.delay:
                    time.sleep(backend.delay)
                if path.startswith("/xiaozhi/admin/") and self.headers.get("X-Admin-Token", "") != backend.token:
                    return self._send(401, {"error": "unauthorized"})
                if path == "/xiaozhi/admin/songs":
                    body = backend.songs_raw if backend.songs_raw is not None else {"base": backend.base, "files": backend.songs}
                    return self._send(backend.songs_status, body)
                if path == "/xiaozhi/admin/play-asset":
                    return self._send(backend.play_status, {"ok": backend.play_status == 200})
                if path == "/xiaozhi/admin/take-photo":
                    return self._send(backend.photo_status, {"ok": backend.photo_status == 200})
                if path == "/vision/latest":
                    time.sleep(backend.vision_delay)
                    backend.sink_polls += 1
                    if backend.photo_image is not None:
                        if backend.sink_polls <= backend.sink_204s:
                            return self._send(204, None, b"")
                        self.send_response(200)
                        self.send_header("Content-Type", backend.photo_mime)
                        self.send_header("Content-Length", str(len(backend.photo_image)))
                        self.end_headers()
                        self.wfile.write(backend.photo_image)
                        return
                    if backend.description is None:
                        return self._send(404, {"error": "no vision result in time"})
                    return self._send(200, {"description": backend.description})
                if path == "/v1/chat/completions":
                    if self.headers.get("Authorization") != f"Bearer {FAKE_KEY}":
                        return self._send(401, {"error": "bad key"})
                    asks_vision = isinstance(body.get("messages", [{}, {}])[-1].get("content"), list)
                    reply = {"choices": [{"message": {"content": backend.vision_reply if asks_vision else backend.think_reply}}]}
                    status = backend.vision_status if asks_vision else backend.think_status
                    return self._send(status, reply, None if asks_vision else backend.think_raw)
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
def fake_environment(backend: FakeBackend, memory_dir: str) -> Iterator[None]:
    """Point the tools' env at the fake backend and a memory dir; restore on exit."""
    env = {
        "DOTTY_ADMIN_URL": backend.url, "DOTTY_ADMIN_TOKEN": FAKE_TOKEN,
        "DEEPSEEK_API_KEY": FAKE_KEY, "DEEPSEEK_BASE_URL": backend.url + "/v1",
        "DOTTY_VISION_LATEST_URL": backend.url + "/vision/latest",
        "STACKCHAN_MEMORY_DIR": memory_dir,
    }
    saved = {k: os.environ.get(k) for k in list(env) + ["STACKCHAN_REVIEW_NAMES", "STACKCHAN_MEMORY_CHAR_LIMIT"]}
    os.environ.update(env)
    os.environ.pop("STACKCHAN_REVIEW_NAMES", None)
    os.environ.pop("STACKCHAN_MEMORY_CHAR_LIMIT", None)
    tools._reset_state()
    poll = tools.PHOTO_POLL_S
    tools.PHOTO_POLL_S = 0.05  # the fake sink answers 204 once; do not wait a real second
    try:
        yield
    finally:
        tools.PHOTO_POLL_S = poll
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        tools._reset_state()


def selftest() -> int:
    """Exercise all seven tools offline. Returns 0 on success, 1 on the first failure."""
    backend = FakeBackend()
    steps = [
        ("remember", {"fact": "The wifi password is on the fridge"}, True),
        ("remember_person", {"name": "Sam", "fact": "Sam likes dinosaurs"}, True),
        ("recall_person", {"name": "sam"}, True),
        ("memory_lookup", {"query": "wifi fridge"}, True),
        ("memory_lookup", {"query": "zzzqqq"}, False),
        ("think_hard", {"question": "What is 6 times 7?"}, True),
        ("play_song", {"name": "twinkle"}, True),
        ("play_song", {"name": "no such tune"}, False),
        ("take_photo", {}, True),
    ]
    try:
        with tempfile.TemporaryDirectory() as mem, fake_environment(backend, mem):
            for tool, args, expect in steps:
                res = tools.call(tool, args, timeout_s=5.0)
                if res["ok"] is not expect or not res["say"] or not isinstance(res["data"], dict):
                    print(f"selftest FAIL: {tool} {args} -> {res}")
                    return 1
                print(f"ok   {tool:<16} {res['say'][:60]}")
    finally:
        backend.close()
    print("selftest passed")
    return 0
