"""Offline self-test and fake feed server for the calendar tools.

``FakeFeed`` is a loopback HTTP server that serves ICS bodies (or misbehaves on request).
``selftest()`` runs both tools against it with no network beyond 127.0.0.1. The unit tests reuse
``FakeFeed`` and the fixtures so the fake and the self-test cannot drift apart.

The fixture calendar is built around Sunday 5 April 2026, when Australia/Adelaide leaves daylight
saving (03:00 ACDT -> 02:00 ACST).

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterator
from zoneinfo import ZoneInfo

from . import tools

ADELAIDE = ZoneInfo("Australia/Adelaide")
NOW = datetime(2026, 4, 4, 8, 0, tzinfo=ADELAIDE)  # Saturday morning, the day before DST ends


def vevent(uid: str, summary: str, *lines: str) -> str:
    return "\r\n".join(["BEGIN:VEVENT", f"UID:{uid}", "DTSTAMP:20260101T000000Z", f"SUMMARY:{summary}", *lines, "END:VEVENT"])


def calendar(*events: str) -> bytes:
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//stackchan//test//EN", *events, "END:VCALENDAR", ""]).encode()


FIXTURE = calendar(
    vevent("standup", "Standup", "DTSTART;TZID=Australia/Adelaide:20260404T090000", "DURATION:PT30M",
           "RRULE:FREQ=DAILY;COUNT=5"),                                              # recurring across DST
    vevent("trip", "Beach trip", "DTSTART;VALUE=DATE:20260405", "DTEND;VALUE=DATE:20260407"),  # all-day, 2 days
    vevent("birthday", "Sam's birthday", "DTSTART;VALUE=DATE:20260404", "DTEND;VALUE=DATE:20260405"),  # all-day
    vevent("conf", "Night shift", "DTSTART;TZID=Australia/Adelaide:20260404T220000",
           "DTEND;TZID=Australia/Adelaide:20260405T060000"),                         # crosses midnight and DST
    vevent("utc", "Call with Perth", "DTSTART:20260404T060000Z", "DTEND:20260404T070000Z"),  # UTC -> 16:30 ACDT
    vevent("cancelled", "Cancelled thing", "DTSTART;TZID=Australia/Adelaide:20260404T100000",
           "DTEND;TZID=Australia/Adelaide:20260404T110000", "STATUS:CANCELLED"),
)


class FakeFeed:
    """Serves ``bodies[path]``; ``mode`` makes it misbehave: ``ok`` | ``slow`` | ``huge`` | ``status``."""

    def __init__(self) -> None:
        self.bodies: dict[str, bytes] = {"/a.ics": FIXTURE}
        self.mode = "ok"
        self.status = 500
        self.slow_s = 5.0
        self.hits: list[str] = []
        feed = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:  # silence
                pass

            def do_GET(self) -> None:  # noqa: N802
                feed.hits.append(self.path)
                if feed.mode == "status":
                    self.send_response(feed.status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = feed.bodies.get(self.path)
                if body is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/calendar")
                if feed.mode == "huge":
                    self.send_header("Content-Length", str(tools.MAX_FEED_BYTES + 100_000))
                    self.end_headers()
                    try:
                        for _ in range(0, tools.MAX_FEED_BYTES + 100_000, 65536):
                            self.wfile.write(b"x" * 65536)
                    except OSError:  # pragma: no cover - client hung up at the cap
                        pass
                    return
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if feed.mode == "slow":
                    time.sleep(feed.slow_s)
                try:
                    self.wfile.write(body)
                except OSError:  # pragma: no cover - client gave up (timeout tests)
                    pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@contextmanager
def fake_environment(feed: FakeFeed, *paths: str) -> Iterator[None]:
    """Point the tools at ``feed`` (default: ``/a.ics``); restore the environment on exit."""
    urls = " ".join(feed.url + p for p in (paths or ("/a.ics",)))
    saved = {k: os.environ.get(k) for k in ("STACKCHAN_CALENDAR_ICS_URLS", "STACKCHAN_CALENDAR_TZ", "STACKCHAN_CALENDAR_ALLOW_PRIVATE")}
    os.environ["STACKCHAN_CALENDAR_ICS_URLS"] = urls
    os.environ.pop("STACKCHAN_CALENDAR_TZ", None)
    os.environ["STACKCHAN_CALENDAR_ALLOW_PRIVATE"] = "1"   # the fake feed is on loopback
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
    """Exercise both tools offline. Returns 0 on success, 1 on the first failure."""
    feed = FakeFeed()
    steps = [
        ("calendar_today", {}, True, "Standup at 9 AM"),
        ("calendar_upcoming", {"days": 2}, True, "Tomorrow"),
        ("calendar_upcoming", {"days": "soon"}, False, ""),
    ]
    try:
        with fake_environment(feed):
            for tool, args, expect, needle in steps:
                res = tools.call(tool, args, timeout_s=5.0, now=NOW)
                if res["ok"] is not expect or not res["say"] or needle not in res["say"]:
                    print(f"selftest FAIL: {tool} {args} -> {res}")
                    return 1
                print(f"ok   {tool:<18} {res['say'][:70]}")
        with fake_environment(feed, "/missing.ics"):
            res = tools.call("calendar_today", {}, timeout_s=5.0, now=NOW)
            if res["ok"] or "could" not in res["say"]:
                print(f"selftest FAIL: missing feed -> {res}")
                return 1
            print(f"ok   missing feed       {res['say']}")
    finally:
        feed.close()
    print("selftest passed")
    return 0
