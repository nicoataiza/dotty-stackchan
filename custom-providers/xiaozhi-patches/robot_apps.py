"""Robot-facing app helpers for the patched xiaozhi HTTP server (mounted at core/api/robot_apps.py).

Standard library plus aiohttp (already in the xiaozhi image), so it is importable and testable without xiaozhi.
http_server.py and ota_handler.py import it; it imports nothing from xiaozhi.

Presence: the robot holds a WebSocket only during a conversation, but while idle it polls
GET /xiaozhi/apps/focus-timer about every 5 s. ``SeenRegistry`` remembers (in memory only, never a file) when each
device id last did, and ``presence`` joins that with the live WebSocket ids for GET /xiaozhi/admin/devices, so the
dashboard can tell "asleep or off" from "idle but online".

Write path (the robot's Settings > Focus timer page): ``POST /xiaozhi/apps/focus-timer`` with a per-device bearer key.
The key is ``HMAC-SHA256(DOTTY_APPS_SECRET, label | device id)``: nothing is stored per device, and a key opens
exactly one device id. ``apps_section`` hands the key to a robot in the OTA reply (OTA is plain HTTP on the LAN, like
the WebSocket token: it keeps blind and browser-borne writes out, not an attacker who is already on the LAN, see
docs/nous-girl-firmware.md section 11). ``FocusWriter`` checks the key in constant time, bounds the body, rate-limits,
and writes through ``stackchan_apps.focus_timer.FocusTimer`` (one set of rules for phone, voice and robot). This
process is root and the state directory belongs to the host user, so the timer is told to hand every file it
writes to the directory's owner.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import time
from collections import deque
from typing import Any, Callable, Iterable, Mapping

from aiohttp import web

log = logging.getLogger("robot_apps")

DEVICE_ID_RE = re.compile(r"[A-Za-z0-9:_-]{1,64}")
SECRET_ENV = "DOTTY_APPS_SECRET"
MIN_SECRET_LEN = 32
KEY_LABEL = b"stackchan-apps/focus-timer/v1|"   # domain separation: this key opens this one route family
MAX_BODY = 256                                  # a real body is ~35 bytes
WRITE_LIMIT, FAIL_LIMIT, WINDOW_S = 10, 10, 60.0
NO_STORE = {"Cache-Control": "no-store"}


class SeenRegistry:
    """Device id -> monotonic time of its last poll. Bounded: ids come from a LAN request header, so a flood of
    made-up ids must not grow memory; the oldest entry is dropped first."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, max_devices: int = 64) -> None:
        self._clock = clock
        self._max = max_devices
        self._seen: dict[str, float] = {}

    def note(self, device_id: str) -> None:
        """Record a poll now. An id that is not well formed is ignored (the caller has already refused it)."""
        if not DEVICE_ID_RE.fullmatch(device_id):
            return
        key = device_id.lower()
        self._seen.pop(key, None)   # re-insert so dict order is oldest-first
        self._seen[key] = self._clock()
        while len(self._seen) > self._max:
            del self._seen[next(iter(self._seen))]

    def ages(self) -> dict[str, float]:
        """Seconds since each device's last poll."""
        now = self._clock()
        return {device: max(0.0, now - at) for device, at in self._seen.items()}


def presence(ages: dict[str, float], ws_ids: Iterable[str]) -> list[dict]:
    """One entry per device id known either way: ``{"device_id", "last_seen_s", "ws"}``. ``last_seen_s`` is whole
    seconds since its last poll, or None if it never polled; ``ws`` is true while it holds a live WebSocket.
    Ids match case-insensitively (the firmware sends lower-case MACs). Live WebSocket devices come first."""
    entries: dict[str, dict] = {}
    for device in ws_ids:
        entries.setdefault(str(device).lower(), {"device_id": str(device), "last_seen_s": None, "ws": True})
    for device, age in ages.items():
        entry = entries.setdefault(device, {"device_id": device, "last_seen_s": None, "ws": False})
        entry["last_seen_s"] = int(age)
    return sorted(entries.values(), key=lambda e: (not e["ws"], e["device_id"]))


def device_ok(headers: Mapping[str, str], auth_cfg: Mapping | None) -> "tuple[int, str]":
    """(status, why). A well-formed Device-Id is required (the robot always sends one, as it does to the OTA route);
    when the owner has configured server.auth with allowed_devices, the id must be on that list."""
    device_id = (headers.get("Device-Id", "") or "").strip()
    if not DEVICE_ID_RE.fullmatch(device_id):
        return 400, "Device-Id header required"
    if (auth_cfg or {}).get("enabled") and (auth_cfg or {}).get("allowed_devices"):
        if device_id not in set(auth_cfg["allowed_devices"]):
            return 403, "unknown device"
    return 200, ""


def apps_secret(environ: Mapping[str, str]) -> str | None:
    """The server secret, or None when it is unset or too short to trust (the feature is then off)."""
    value = (environ.get(SECRET_ENV) or "").strip()
    return value if len(value) >= MIN_SECRET_LEN else None


def derive_key(secret: str, device_id: str) -> str:
    """The device's bearer key: 64 hex characters. Ids are lower-cased so a MAC's case never matters."""
    return hmac.new(secret.encode("utf-8"), KEY_LABEL + device_id.lower().encode("utf-8"), hashlib.sha256).hexdigest()


def apps_section(environ: Mapping[str, str], headers: Mapping[str, str], remote: str | None,
                 auth_cfg: Mapping | None) -> dict | None:
    """The OTA reply's ``apps`` object (``{"token": key}``) for this request, or None to send none. Issued only when
    the secret is set, the Device-Id is well formed and (if configured) on the allowlist, the caller is on a private
    or loopback address (a port forward from the internet is refused), and the request is not from a browser: the
    OTA route answers any origin (``Access-Control-Allow-Origin: *``), so a web page could otherwise read the key out
    of the reply. A browser always sends ``Origin`` or ``Sec-Fetch-Site`` and a page cannot remove them."""
    secret = apps_secret(environ)
    if secret is None or "Origin" in headers or "Sec-Fetch-Site" in headers:
        return None
    if device_ok(headers, auth_cfg)[0] != 200:
        return None
    try:
        addr = ipaddress.ip_address((remote or "").split("%")[0])
    except ValueError:
        return None
    if not (addr.is_private or addr.is_loopback or addr.is_link_local):
        return None
    return {"token": derive_key(secret, headers["Device-Id"].strip())}


class RateLimiter:
    """At most ``limit`` events per ``window_s`` per key (sliding window). Bounded: keys come from the network."""

    def __init__(self, limit: int, window_s: float = WINDOW_S, clock: Callable[[], float] = time.monotonic,
                 max_keys: int = 256) -> None:
        self._limit, self._window, self._clock, self._max = limit, window_s, clock, max_keys
        self._events: dict[str, deque[float]] = {}

    def _recent(self, key: str) -> deque[float]:
        events = self._events.get(key)
        if events is None:
            if len(self._events) >= self._max:   # make room: drop keys with nothing recent, else the oldest
                now = self._clock()
                for k in [k for k, v in self._events.items() if not v or now - v[-1] >= self._window] or [next(iter(self._events))]:
                    del self._events[k]
            events = self._events[key] = deque()
        cutoff = self._clock() - self._window
        while events and events[0] <= cutoff:
            events.popleft()
        return events

    def allowed(self, key: str) -> bool:
        return len(self._recent(key)) < self._limit

    def record(self, key: str) -> None:
        self._recent(key).append(self._clock())


def _json(status: int, body: dict, **headers: str) -> web.Response:
    return web.json_response(body, status=status, headers={**NO_STORE, **headers})


class FocusWriter:
    """POST /xiaozhi/apps/focus-timer: ``{"action": "start", "minutes": 25}`` or ``{"action": "stop"}``."""

    def __init__(self, environ: Mapping[str, str] = os.environ, clock: Callable[[], float] = time.time,
                 mono: Callable[[], float] = time.monotonic) -> None:
        self._environ, self._clock = environ, clock
        self.failures = RateLimiter(FAIL_LIMIT, clock=mono)   # per caller address: guessing a key is not free
        self.writes = RateLimiter(WRITE_LIMIT, clock=mono)    # per device, authenticated calls only: a spoofed id
                                                              # with a bad key cannot use up the real robot's budget

    async def handle(self, request: "web.Request", device_id: str, timer_path: str,
                     view: Callable[[str, float], dict]) -> web.Response:
        secret = apps_secret(self._environ)
        if secret is None or not timer_path:
            return _json(503, {"error": "robot apps are not enabled"})
        if "Origin" in request.headers or "Sec-Fetch-Site" in request.headers:
            return _json(403, {"error": "browser requests are not accepted"})   # the robot never sends either
        caller = request.remote or "?"
        if not self.failures.allowed(caller):
            return _json(429, {"error": "too many failed attempts"}, **{"Retry-After": str(int(WINDOW_S))})
        auth = request.headers.get("Authorization", "")
        presented = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        if not hmac.compare_digest(presented.encode("utf-8"), derive_key(secret, device_id).encode("utf-8")):
            self.failures.record(caller)
            log.warning("focus-timer write refused: bad or missing key (device=%s)", device_id)
            return _json(401, {"error": "not authorised"}, **{"WWW-Authenticate": "Bearer"})
        if not self.writes.allowed(device_id.lower()):
            return _json(429, {"error": "too many requests"}, **{"Retry-After": str(int(WINDOW_S))})
        self.writes.record(device_id.lower())
        if (request.content_length or 0) > MAX_BODY:
            return _json(413, {"error": "body too large"})
        raw = await request.content.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY:
            return _json(413, {"error": "body too large"})
        command = self._parse(raw)
        if isinstance(command, str):
            return _json(400, {"error": command})
        try:
            await asyncio.to_thread(self._apply, timer_path, command, device_id)
        except _Refused as exc:
            return _json(exc.status, {"error": exc.say})
        return _json(200, view(timer_path, self._clock()))

    @staticmethod
    def _parse(raw: bytes) -> "dict[str, Any] | str":
        """The command, or the reason it is refused. Strict: unknown keys, wrong types and out-of-range minutes fail."""
        try:
            body = json.loads(raw)
        except ValueError:
            return "body must be JSON"
        if not isinstance(body, dict) or not set(body) <= {"action", "minutes"}:
            return "body must be an object with action and minutes"
        action = body.get("action")
        if action == "stop":
            return {"action": "stop"} if "minutes" not in body else "stop takes no minutes"
        if action != "start":
            return "action must be start or stop"
        minutes = body.get("minutes")
        if type(minutes) is not int or not 1 <= minutes <= 180:
            return "minutes must be a whole number from 1 to 180"
        return {"action": "start", "minutes": minutes}

    @staticmethod
    def _apply(timer_path: str, command: dict, device_id: str) -> None:
        """Blocking (a file lock, bounded to a few seconds): called through a thread, never on the event loop."""
        try:
            from stackchan_apps import focus_timer as ft
        except ImportError:
            log.error("focus-timer write: stackchan_apps is not mounted")
            raise _Refused(503, "focus timer unavailable") from None
        timer = ft.FocusTimer(timer_path, adopt_dir_owner=True)
        try:
            if command["action"] == "start":
                timer.start(command["minutes"], source="robot")
            else:
                timer.stop(source="robot")
        except ft.TimerError as exc:
            raise _Refused(503 if exc.code in ("busy", "storage") else 400, exc.say) from None
        log.info("focus-timer %s from the robot (device=%s)", command["action"], device_id)


class _Refused(Exception):
    def __init__(self, status: int, say: str) -> None:
        super().__init__(say)
        self.status, self.say = status, say
