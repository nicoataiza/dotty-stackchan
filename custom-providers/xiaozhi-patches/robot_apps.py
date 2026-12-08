"""Robot-facing app helpers for the patched xiaozhi HTTP server (mounted at core/api/robot_apps.py).

Standard library plus aiohttp (already in the xiaozhi image), so it is importable and testable without xiaozhi.
http_server.py and ota_handler.py import it; it imports nothing from xiaozhi.

Presence: the robot holds a WebSocket only during a conversation, but while idle it polls
GET /xiaozhi/apps/focus-timer about every 5 s. ``SeenRegistry`` remembers (in memory only, never a file) when each
device id last did, and ``presence`` joins that with the live WebSocket ids for GET /xiaozhi/admin/devices, so the
dashboard can tell "asleep or off" from "idle but online".

Status: the same poll carries one request header, ``X-HG-Status: v=1;if=..;im=..;pf=..;bat=..;chg=..;rssi=..;t=..;up=..``
(integers only; the firmware's robot-status.patch). ``parse_status_header`` reads it strictly and ``RobotStatusRegistry``
keeps the latest report per device in memory (bounded, never a file) for GET /xiaozhi/admin/robot-status. It is untrusted
LAN input: only a request that passed ``device_ok`` is offered, anything malformed is dropped whole, and the raw value is
never logged.

Write path (the robot's Settings > Focus timer page): ``POST /xiaozhi/apps/focus-timer`` with a per-device bearer key.
The key is ``HMAC-SHA256(DOTTY_APPS_SECRET, label | device id)``: nothing is stored per device, and a key opens
exactly one device id. ``apps_section`` hands the key to a robot in the OTA reply (OTA is plain HTTP on the LAN, like
the WebSocket token: it keeps blind and browser-borne writes out, not an attacker who is already on the LAN, see
docs/nous-girl-firmware.md section 11). ``FocusWriter`` checks the key in constant time, bounds the body, rate-limits,
and writes through ``stackchan_apps.focus_timer.FocusTimer`` (one set of rules for phone, voice and robot). This
process is root and the state directory belongs to the host user, so the timer is told to hand every file it
writes to the directory's owner.

Flashcard deck picker (Settings > Flashcards): ``AnkiDeckApi`` serves ``GET /xiaozhi/apps/anki-decks`` (the deck names, due
counts and the selected deck) and ``POST /xiaozhi/apps/anki-deck`` (select, or clear with ``null``). ``POST
/xiaozhi/apps/anki-sync`` (the page's Sync button, empty body) only leaves a request in the same state file: the Anki
server owns the collection, answers within seconds, and the sync status rides on the list reply (``sync``, ``sync_res``,
``sync_age_s``). Deck names are the
owner's personal data, so BOTH need the same per-device bearer key as the timer write (a Device-Id alone, which anyone on
the LAN can send, is not enough), both refuse browsers, and the state lives in ``stackchan_apps.anki_study`` (one set of
rules for the phone, voice and robot; ``adopt_dir_owner`` because this process is root).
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


STATUS_HEADER = "X-HG-Status"
STATUS_MAX_LEN = 200            # a full header is about 90 characters
STATUS_MAX_TOKENS = 16
STATUS_MAX_DEVICES = 8          # one robot in practice; a flood of made-up ids must not grow memory
# wire key -> (report key, lowest, highest): the same ranges as hg_status_logic.h in the firmware patch
STATUS_FIELDS = {
    "if": ("internal_free", 0, 1 << 30), "im": ("internal_min", 0, 1 << 30), "pf": ("psram_free", 0, 1 << 30),
    "bat": ("battery", 0, 100), "chg": ("charging", 0, 1), "rssi": ("rssi", -127, -1),
    "t": ("temp_c", -40, 150), "up": ("uptime_s", 0, 2**31 - 1),
}
_STATUS_INT = re.compile(r"0|-?[1-9][0-9]{0,9}")
_STATUS_UNKNOWN_KEY = re.compile(r"[a-z][a-z0-9_]{0,7}")
_STATUS_UNKNOWN_VALUE = re.compile(r"[A-Za-z0-9_.-]{0,16}")


def parse_status_header(value: object) -> "dict[str, int] | None":
    """The robot's status header value -> ``{"internal_free": .., ...}`` or None. Strict and total: it never raises.
    The whole value is refused (None) when it is not a string, longer than STATUS_MAX_LEN, not ASCII, does not start
    ``v=1``, has an empty or malformed token or too many tokens, repeats a key, has a non-integer or out-of-range value
    for a known key, or carries no known field. A well-formed token with an unknown key is ignored (a newer firmware)."""
    if not isinstance(value, str) or len(value) > STATUS_MAX_LEN or not value.isascii():
        return None
    tokens = value.split(";")
    if len(tokens) > STATUS_MAX_TOKENS or tokens[0] != "v=1":
        return None
    seen = {"v"}
    report: dict[str, int] = {}
    for token in tokens[1:]:
        key, eq, raw = token.partition("=")
        if not eq or key in seen:
            return None
        seen.add(key)
        field = STATUS_FIELDS.get(key)
        if field is None:
            if not (_STATUS_UNKNOWN_KEY.fullmatch(key) and _STATUS_UNKNOWN_VALUE.fullmatch(raw)):
                return None
            continue
        name, lo, hi = field
        if not _STATUS_INT.fullmatch(raw) or not lo <= int(raw) <= hi:
            return None
        report[name] = int(raw)
    return report or None


class RobotStatusRegistry:
    """Device id -> (monotonic receive time, latest report), in memory only. Bounded like SeenRegistry."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, max_devices: int = STATUS_MAX_DEVICES) -> None:
        self._clock = clock
        self._max = max_devices
        self._latest: dict[str, tuple[float, dict[str, int]]] = {}

    def offer(self, device_id: str, header_values: "list[str]") -> bool:
        """Store the report of one poll. ``header_values`` is every X-HG-Status header the request carried: none, or
        more than one, stores nothing. True when a report was stored. A malformed device id stores nothing."""
        if len(header_values) != 1 or not DEVICE_ID_RE.fullmatch(device_id):
            return False
        report = parse_status_header(header_values[0])
        if report is None:
            return False
        key = device_id.lower()
        self._latest.pop(key, None)
        self._latest[key] = (self._clock(), report)
        while len(self._latest) > self._max:
            del self._latest[next(iter(self._latest))]
        return True

    def snapshot(self) -> "list[dict]":
        """``[{"device_id", "age_s", "report"}]``, most recently heard first; ``age_s`` is whole seconds."""
        now = self._clock()
        rows = [{"device_id": device, "age_s": int(max(0.0, now - at)), "report": dict(report)}
                for device, (at, report) in self._latest.items()]
        return sorted(rows, key=lambda r: (r["age_s"], r["device_id"]))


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


def authenticate(request: "web.Request", device_id: str, secret: str, failures: "RateLimiter", what: str) -> "web.Response | None":
    """The shared door of the robot's authenticated routes: None to let the request through, else the refusal.
    Browsers are refused (the robot sends neither Origin nor Sec-Fetch-Site), a caller that keeps failing is
    rate-limited per address, and the bearer key must be this device's, compared in constant time."""
    if "Origin" in request.headers or "Sec-Fetch-Site" in request.headers:
        return _json(403, {"error": "browser requests are not accepted"})
    caller = request.remote or "?"
    if not failures.allowed(caller):
        return _json(429, {"error": "too many failed attempts"}, **{"Retry-After": str(int(WINDOW_S))})
    auth = request.headers.get("Authorization", "")
    presented = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
    if not hmac.compare_digest(presented.encode("utf-8"), derive_key(secret, device_id).encode("utf-8")):
        failures.record(caller)
        log.warning("%s refused: bad or missing key (device=%s)", what, device_id)
        return _json(401, {"error": "not authorised"}, **{"WWW-Authenticate": "Bearer"})
    return None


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
        refused = authenticate(request, device_id, secret, self.failures, "focus-timer write")
        if refused is not None:
            return refused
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


READ_LIMIT = 30                 # deck-list reads per device per minute (the page asks once when it opens)
MAX_SELECT_BODY = 512           # a name is at most 160 bytes; escapes at most double it
MAX_SYNC_BODY = 16              # the Sync button sends nothing; "{}" is tolerated
SYNC_LIMIT = 6                  # Sync presses per device per minute (the page also re-reads the list while it waits)
MAX_REPLY_BYTES = 24000           # the robot reads at most 24576 bytes of body (hg_anki::kMaxReply); stay under with room for the envelope


def robot_view(study: dict[str, Any]) -> dict[str, Any]:
    """What leaves the process for the robot: the selected deck (only if it still exists), the age of the snapshot
    in seconds (-1: none yet), the sync picture (``sync``: idle | pending | waiting | stalled, ``sync_res``: the last
    sync's result class or "", ``sync_age_s``: seconds since it, -1 never; flat scalars, so a robot that predates the
    Sync button ignores them) and the decks as ``{"n": name, "d": due}``. Bounded by ``anki_study`` (at most 120
    decks of at most 160 bytes) and then trimmed so the encoded reply never exceeds ``MAX_REPLY_BYTES``, the
    robot's buffer (a worst case of escaped names would otherwise reach about 41 KB and the robot would refuse the
    whole list). Decks that do not fit are dropped from the end of the list."""
    out = {"sel": study["selected_deck"] if study["selected_exists"] else "",
           "age_s": study["age_s"] if study["age_s"] is not None else -1, "sync": study["sync_state"],
           "sync_res": study["last_sync_result"], "sync_age_s": study["sync_age_s"] if study["sync_age_s"] is not None else -1,
           "decks": []}
    size = len(json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode()) + 16
    for d in study["decks"]:
        row = {"n": d["name"], "d": d["due"]}
        cost = len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode()) + 1
        if size + cost > MAX_REPLY_BYTES:
            break
        out["decks"].append(row)
        size += cost
    return out


def _body_json(status: int, body: dict) -> web.Response:
    """Unescaped UTF-8 (the robot decodes the few escapes JSON requires, not surrogate pairs)."""
    return web.Response(text=json.dumps(body, ensure_ascii=False, separators=(",", ":")), status=status,
                        content_type="application/json", charset="utf-8", headers=NO_STORE)


class AnkiDeckApi:
    """The robot's flashcard deck picker: ``GET /xiaozhi/apps/anki-decks`` and ``POST /xiaozhi/apps/anki-deck``
    with ``{"deck": "<name from the list>"}`` (select) or ``{"deck": null}`` (ask each time)."""

    def __init__(self, environ: Mapping[str, str] = os.environ, mono: Callable[[], float] = time.monotonic) -> None:
        self._environ = environ
        self.failures = RateLimiter(FAIL_LIMIT, clock=mono)
        self.reads = RateLimiter(READ_LIMIT, clock=mono)
        self.writes = RateLimiter(WRITE_LIMIT, clock=mono)
        self.syncs = RateLimiter(SYNC_LIMIT, clock=mono)

    def _gate(self, request: "web.Request", device_id: str, study_path: str, limiter: "RateLimiter") -> "web.Response | None":
        secret = apps_secret(self._environ)
        if secret is None or not study_path:
            return _json(503, {"error": "flashcards are not enabled"})
        refused = authenticate(request, device_id, secret, self.failures, "anki-deck")
        if refused is not None:
            return refused
        if not limiter.allowed(device_id.lower()):
            return _json(429, {"error": "too many requests"}, **{"Retry-After": str(int(WINDOW_S))})
        limiter.record(device_id.lower())
        return None

    async def handle_list(self, request: "web.Request", device_id: str, study_path: str) -> web.Response:
        refused = self._gate(request, device_id, study_path, self.reads)
        if refused is not None:
            return refused
        try:
            study = await asyncio.to_thread(self._read, study_path)
        except _Refused as exc:
            return _json(exc.status, {"error": exc.say})
        return _body_json(200, robot_view(study))

    async def handle_select(self, request: "web.Request", device_id: str, study_path: str) -> web.Response:
        refused = self._gate(request, device_id, study_path, self.writes)
        if refused is not None:
            return refused
        if (request.content_length or 0) > MAX_SELECT_BODY:
            return _json(413, {"error": "body too large"})
        raw = await request.content.read(MAX_SELECT_BODY + 1)
        if len(raw) > MAX_SELECT_BODY:
            return _json(413, {"error": "body too large"})
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict) or set(body) != {"deck"} or not (body["deck"] is None or isinstance(body["deck"], str)):
            return _json(400, {"error": 'body must be {"deck": name} or {"deck": null}'})
        try:
            study = await asyncio.to_thread(self._write, study_path, body["deck"], device_id)
        except _Refused as exc:
            return _json(exc.status, {"error": exc.say})
        return _body_json(200, robot_view(study))

    async def handle_sync(self, request: "web.Request", device_id: str, study_path: str) -> web.Response:
        """POST /xiaozhi/apps/anki-sync: ask the Anki server for a sync now. Same door as the others; the body is empty
        (or ``{}``) and bounded. Replies at once with the list picture, whose ``sync`` says ``pending``."""
        refused = self._gate(request, device_id, study_path, self.syncs)
        if refused is not None:
            return refused
        if (request.content_length or 0) > MAX_SYNC_BODY:
            return _json(413, {"error": "body too large"})
        raw = await request.content.read(MAX_SYNC_BODY + 1)
        if len(raw) > MAX_SYNC_BODY:
            return _json(413, {"error": "body too large"})
        if raw.strip() not in (b"", b"{}"):
            return _json(400, {"error": "the body must be empty"})
        try:
            study = await asyncio.to_thread(self._request_sync, study_path, device_id)
        except _Refused as exc:
            return _json(exc.status, {"error": exc.say})
        return _body_json(200, robot_view(study))

    @staticmethod
    def _module() -> Any:
        try:
            from stackchan_apps import anki_study
        except ImportError:
            log.error("anki-deck: stackchan_apps is not mounted")
            raise _Refused(503, "flashcards unavailable") from None
        return anki_study

    @classmethod
    def _read(cls, study_path: str) -> dict[str, Any]:
        """Blocking, off the event loop. A lock-free read: the file is replaced atomically, never half written."""
        return cls._module().AnkiStudy(study_path).status()

    @classmethod
    def _request_sync(cls, study_path: str, device_id: str) -> dict[str, Any]:
        mod = cls._module()
        try:
            out = mod.AnkiStudy(study_path, adopt_dir_owner=True).request_sync("robot")
        except mod.StudyError as exc:
            raise _Refused(503, exc.say) from None
        log.info("anki-sync requested from the robot (device=%s)", device_id)
        return out

    @classmethod
    def _write(cls, study_path: str, deck: "str | None", device_id: str) -> dict[str, Any]:
        mod = cls._module()
        study = mod.AnkiStudy(study_path, adopt_dir_owner=True)
        try:
            out = study.clear("robot") if deck is None else study.select(deck, "robot")
        except mod.StudyError as exc:
            status = {"bad_deck": 400, "unknown_deck": 409}.get(exc.code, 503)
            raise _Refused(status, exc.say) from None
        log.info("anki-deck %s from the robot (device=%s)", "cleared" if deck is None else "selected", device_id)
        return out
