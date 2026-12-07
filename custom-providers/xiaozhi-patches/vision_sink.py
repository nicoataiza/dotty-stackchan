"""DOTTY-PATCH: the Pi's photo sink (mounted at core/api/vision_sink.py).

The stock firmware answers ``self.camera.take_photo`` by POSTing the JPEG to the server's
``/mcp/vision/explain``, where upstream's ``VisionHandler`` needs a configured vision model. The Pi
has none: Hermes describes photos itself. ``VisionSinkHandler`` keeps the robot's **latest photo** in
memory instead (nothing is written to disk, so a picture of the room never persists) and serves it
on ``GET /mcp/vision/latest``:

* ``?since=<epoch seconds>`` -> 204 until a photo newer than that arrives, then the image bytes
  (``Content-Type: image/jpeg`` or ``image/png``, ``X-Photo-Time: <epoch seconds>``). This is the
  contract ``DOTTY_VISION_LATEST_URL`` expects (decision #29; hermes-mcp ``robot_what_do_you_see``).
* Without ``since`` it returns the latest photo whatever its age (the dashboard's last-photo card).
* The route is outside ``/xiaozhi/admin/`` because the Hermes tool sends no admin token, so it
  refuses every peer that is not loopback. Hermes and the dashboard run on the same host (host
  networking), the LAN cannot read it.

The POST keeps the stock auth (device token from the OTA reply), caps the body, and accepts only
JPEG or PNG bytes. Enabled by ``DOTTY_VISION_SINK=1`` in ``http_server.py``; without it the stock
handler stays in place. AI-drafted (Claude Sonnet 5.5); human review pending.

**Live camera stream** (Jenny firmware ``camera-stream.patch``; plan 2026-12-07). While the stream is
armed the robot holds ONE chunked ``POST /mcp/vision/stream`` open (same token and Device-Id check as a
photo) with a ``multipart/x-mixed-replace`` body, one JPEG part per frame. ``FrameStore`` keeps only the
newest frame, in memory. Loopback readers (the dashboard's MJPEG page, the ``robot_camera`` tool):

* ``GET /mcp/vision/stream/latest?after=<seq>[&wait=<s>]`` -> the newest frame once its sequence number
  is above ``after`` (``X-Frame-Seq``), waiting up to ``wait`` seconds (max 5), else 204.
* ``GET /mcp/vision/stream/status`` -> JSON: active, seq, frames, fps, started, last_frame, kid_mode.
* ``POST /mcp/vision/stream/stop`` -> the open upload is answered and closed at its next frame; the robot
  takes a failed write as "stop". Kid Mode turning on does the same (the state file is re-read every
  second, fail closed like the voice filter).
Additions AI-drafted (Claude Opus 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
import time
from typing import Optional

import aiohttp
from aiohttp import web

try:
    from core.api.vision_handler import VisionHandler
except ImportError:  # pragma: no cover - only on a dev workstation outside the xiaozhi image
    class VisionHandler:  # type: ignore[no-redef]
        def __init__(self, config: dict) -> None: ...

TAG = __name__
MAX_PHOTO_BYTES = 5 * 1024 * 1024  # same ceiling as upstream's handler
MAX_QUESTION_BYTES = 4096
LOOPBACK = frozenset({"127.0.0.1", "::1"})
_MAGIC = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"))
# Live stream limits. A 320x240 frame at quality 50 is ~8-15 KB; the cap leaves room for a busy scene.
MAX_FRAME_BYTES = 256 * 1024
FRAME_GAP_TIMEOUT_S = 10.0   # no frame for this long: the upload is treated as dead and answered
MAX_STREAM_S = 15 * 60       # the robot stops itself at 10 min at most; this is the server's backstop
MAX_WAIT_S = 5.0
KID_RECHECK_S = 1.0
# Waking the idle robot: she holds no WebSocket while idle, but she polls the focus-timer route every ~5 s. A wake
# request rides on that reply ("cam_req" id + "cam_s" seconds) until her upload starts, a stop, or WAKE_TTL_S.
WAKE_TTL_S = 30.0
WAKE_MIN_S, WAKE_MAX_S = 10, 600
_TRUE, _FALSE = {"true", "1", "yes", "on"}, {"false", "0", "no", "off"}


class _Refused(ValueError):
    """An upload refused with a reason that is safe to show the robot."""


def sniff_image(data: bytes) -> Optional[str]:
    """MIME type for JPEG or PNG bytes, else None (the extension and the client are not trusted)."""
    return next((mime for magic, mime in _MAGIC if data.startswith(magic)), None)


class PhotoStore:
    """The one most recent photo, in memory."""

    def __init__(self) -> None:
        self._photo: Optional[tuple[bytes, str, float]] = None

    def put(self, data: bytes, mime: str, now: Optional[float] = None) -> float:
        stamp = time.time() if now is None else now
        self._photo = (data, mime, stamp)
        return stamp

    def latest(self, since: Optional[float] = None) -> Optional[tuple[bytes, str, float]]:
        """The photo, or None when there is none or it is not newer than ``since``."""
        if self._photo is None or (since is not None and self._photo[2] <= since):
            return None
        return self._photo


def kid_mode_on(environ=os.environ) -> bool:
    """Kid Mode now, read like ``HermesVoiceLLM`` reads it: no state file -> ``DOTTY_KID_MODE``; a file
    that cannot be read or understood -> on (the camera must fail closed)."""
    path = environ.get("DOTTY_KID_MODE_STATE", "").strip()
    text = None
    if path:
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except FileNotFoundError:
            text = None
        except (OSError, UnicodeError):
            return True
    if text is None:
        return environ.get("DOTTY_KID_MODE", "false").strip().lower() in _TRUE
    value = text.strip().lower()
    return False if value in _FALSE else True


class FrameStore:
    """The live stream's newest frame, in memory, plus counters for the status card.

    One upload owns the stream at a time: ``open()`` returns a generation number and a newer upload
    (the robot reconnected) makes the older one's ``owns()`` false, so it ends at its next frame.
    """

    def __init__(self, clock=time.time) -> None:
        self._clock = clock
        self._frame: Optional[bytes] = None
        self.seq = 0
        self.generation = 0
        self.active = False
        self.device = ""
        self.started = 0.0
        self.first_frame = 0.0
        self.last_frame = 0.0
        self.frames = 0
        self._stop = False
        self._changed = asyncio.Event()
        self._wake: Optional[tuple[int, int, float]] = None   # (id, seconds, asked at)

    def open(self, device: str) -> int:
        self.generation += 1
        self.active, self.device, self._stop = True, device, False
        self.started, self.frames = self._clock(), 0
        self._wake = None            # she is here: the wake request is answered
        self._notify()
        return self.generation

    def owns(self, generation: int) -> bool:
        return self.active and generation == self.generation and not self._stop

    def close(self, generation: int) -> None:
        if generation == self.generation:
            self.active = False
            self._notify()

    def request_stop(self) -> bool:
        """Ask the open upload to end; True if one was open."""
        was = self.active
        self._stop = True
        self._wake = None
        return was

    def request_wake(self, seconds: int) -> int:
        """Ask the idle robot to start streaming at her next poll. Returns the request id (random, never 0, never the
        previous one: she acts once per id, and the ids must not repeat after a restart of this process)."""
        seconds = min(max(int(seconds), WAKE_MIN_S), WAKE_MAX_S)
        old = self._wake[0] if self._wake else 0
        rid = old
        while rid in (0, old):
            rid = secrets.randbelow(2**31 - 1) + 1
        self._wake = (rid, seconds, self._clock())
        self._notify()
        return rid

    def pending_wake(self) -> Optional[tuple[int, int]]:
        if self._wake is None:
            return None
        rid, seconds, asked = self._wake
        if self._clock() - asked > WAKE_TTL_S:
            self._wake = None
            return None
        return rid, seconds

    def put(self, generation: int, jpeg: bytes) -> bool:
        if not self.owns(generation):
            return False
        self._frame = jpeg
        self.seq += 1
        self.frames += 1
        self.last_frame = self._clock()
        if self.frames == 1:
            self.first_frame = self.last_frame
        self._notify()
        return True

    def latest(self, after: int = 0) -> Optional[tuple[bytes, int]]:
        if self._frame is None or self.seq <= after:
            return None
        return self._frame, self.seq

    async def wait_newer(self, after: int, timeout: float) -> Optional[tuple[bytes, int]]:
        deadline = time.monotonic() + timeout
        while (got := self.latest(after)) is None:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), left)
            except asyncio.TimeoutError:
                return self.latest(after)
        return got

    def status(self) -> dict:
        span = max(self.last_frame - self.first_frame, 0.0)
        fps = round((self.frames - 1) / span, 1) if self.frames > 1 and span > 0 else 0.0
        # a stream that was asked to stop reads as stopped at once (its upload ends at the next frame)
        return {"active": self.active and not self._stop, "seq": self.seq, "frames": self.frames, "fps": fps,
                "started": round(self.started, 3), "last_frame": round(self.last_frame, 3),
                "waking": self.pending_wake() is not None}

    def _notify(self) -> None:
        self._changed.set()


def _apps_key(device: str) -> Optional[str]:
    """This device's apps key (robot_apps.derive_key), or None when the apps secret is unset or the id is malformed."""
    try:
        from core.api import robot_apps
    except ImportError:  # pragma: no cover - outside the xiaozhi image
        return None
    secret = robot_apps.apps_secret(os.environ)
    if secret is None or not robot_apps.DEVICE_ID_RE.fullmatch(device or ""):
        return None
    return robot_apps.derive_key(secret, device)


def _fail(message: str, status: int = 200) -> web.Response:
    # Upstream answers client errors with HTTP 200 and success=false; 401 is the one real status.
    return web.Response(text=json.dumps({"success": False, "message": message}, separators=(",", ":")),
                        content_type="application/json", status=status)


class VisionSinkHandler(VisionHandler):
    def __init__(self, config: dict) -> None:
        super().__init__(config)
        self.store = PhotoStore()
        self.frames = FrameStore()

    async def handle_post(self, request: web.Request) -> web.Response:
        """The robot's photo upload (multipart: ``question`` text + the image file)."""
        valid, token_device = self._verify_auth_token(request)
        if not valid:
            return self._refuse(request, "invalid or expired token", 401)
        if request.headers.get("Device-Id", "") != token_device:
            return self._refuse(request, "device id does not match the token")
        if (request.content_length or 0) > MAX_PHOTO_BYTES + MAX_QUESTION_BYTES + 4096:
            return self._refuse(request, "photo too large")
        try:
            image = await self._read_image(request)
        except _Refused as exc:
            return self._refuse(request, str(exc))
        mime = sniff_image(image)
        if mime is None:
            return self._refuse(request, "only JPEG and PNG photos are accepted")
        self.store.put(image, mime)
        self.logger.bind(tag=TAG).info(f"vision sink: kept a {mime} photo ({len(image)} bytes)")
        body = {"success": True, "action": "RESPONSE", "response": "Photo received."}
        return self._cors(web.Response(text=json.dumps(body, separators=(",", ":")),
                                       content_type="application/json"))

    def _refuse(self, request: web.Request, message: str, status: int = 200) -> web.Response:
        """Refuse an upload and say so in the log: a silent refusal looks exactly like a robot that never sent the photo."""
        self.logger.bind(tag=TAG).warning(f"vision sink: refused an upload from {request.remote}: {message}")
        return self._cors(_fail(message, status))

    @staticmethod
    async def _read_image(request: web.Request) -> bytes:
        """The first part that is not the ``question`` field, read in chunks under the size cap."""
        try:
            reader = await request.multipart()
            while (part := await reader.next()) is not None:
                if part.name == "question":
                    await part.read_chunk(MAX_QUESTION_BYTES)  # drain; the question is not used
                    continue
                data = bytearray()
                while chunk := await part.read_chunk(64 * 1024):
                    data += chunk
                    if len(data) > MAX_PHOTO_BYTES:
                        raise _Refused("photo too large")
                if not data:
                    raise _Refused("photo is empty")
                return bytes(data)
        except _Refused:
            raise
        except (AssertionError, KeyError, ValueError, web.HTTPException, aiohttp.ClientError, asyncio.TimeoutError):
            raise _Refused("expected a multipart upload") from None
        raise _Refused("no photo in the upload")

    async def handle_latest(self, request: web.Request) -> web.Response:
        """GET /mcp/vision/latest[?since=<epoch>] (loopback only)."""
        if request.remote not in LOOPBACK:
            return web.json_response({"error": "loopback only"}, status=403)
        since: Optional[float] = None
        if "since" in request.query:
            try:
                since = float(request.query["since"])
            except ValueError:
                return web.json_response({"error": "since must be a number"}, status=400)
            if since != since:  # NaN would compare false against everything
                return web.json_response({"error": "since must be a number"}, status=400)
        got = self.store.latest(since)
        if got is None:
            return web.Response(status=204, headers={"Cache-Control": "no-store"})
        data, mime, stamp = got
        return web.Response(body=data, content_type=mime,
                            headers={"X-Photo-Time": f"{stamp:.3f}", "Cache-Control": "no-store"})

    # -- live stream ------------------------------------------------------------------------

    async def handle_stream_post(self, request: web.Request) -> web.Response:
        """The robot's live stream upload: one long multipart/x-mixed-replace body, one JPEG per part."""
        device, why, status = self._stream_device(request)
        if device is None:
            return self._refuse(request, why, status)
        if kid_mode_on():
            return self._refuse(request, "the camera is off in Kid Mode", 403)
        try:
            reader = await request.multipart()
        except (AssertionError, KeyError, ValueError, web.HTTPException):
            return self._refuse(request, "expected a multipart stream")
        log = self.logger.bind(tag=TAG)
        generation = self.frames.open(device)
        log.info(f"camera stream: started by {device}")
        why = "the robot ended it"
        kid_checked = time.monotonic()
        try:
            while True:
                if not self.frames.owns(generation):
                    why = "stopped from the Pi"
                    break
                if time.monotonic() - kid_checked >= KID_RECHECK_S:
                    kid_checked = time.monotonic()
                    if kid_mode_on():
                        why = "Kid Mode turned on"
                        break
                if time.time() - self.frames.started > MAX_STREAM_S:
                    why = "too long"
                    break
                part = await asyncio.wait_for(reader.next(), FRAME_GAP_TIMEOUT_S)
                if part is None:
                    break
                frame = await asyncio.wait_for(self._read_frame(part), FRAME_GAP_TIMEOUT_S)
                if sniff_image(frame) != "image/jpeg":
                    why = "a frame that is not a JPEG"
                    break
                self.frames.put(generation, frame)
        except _Refused as exc:
            why = str(exc)
        except asyncio.TimeoutError:
            why = f"no frame for {FRAME_GAP_TIMEOUT_S:.0f} s"
        except (AssertionError, ValueError, aiohttp.ClientError, ConnectionError):
            why = "the upload broke off"
        finally:
            status = self.frames.status()
            self.frames.close(generation)
        log.info(f"camera stream: ended ({why}) after {status['frames']} frames, {status['fps']} fps")
        body = {"success": True, "ended": why, "frames": status["frames"]}
        return self._cors(web.Response(text=json.dumps(body, separators=(",", ":")),
                                       content_type="application/json", headers={"Connection": "close"}))

    def _stream_device(self, request: web.Request) -> tuple[Optional[str], str, int]:
        """(device id, "", 200) for an upload the robot may make, else (None, why, status). Two credentials work:
        the vision token the server gives her in a conversation (expires after an hour), or her per-device apps key
        (robot_apps.py, the focus timer's key; never expires): woken from idle, she may hold no live vision token."""
        device = request.headers.get("Device-Id", "")
        auth = request.headers.get("Authorization", "")
        presented = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        key = _apps_key(device)
        if key is not None and presented and hmac.compare_digest(presented.encode(), key.encode()):
            return device, "", 200
        valid, token_device = self._verify_auth_token(request)
        if not valid:
            return None, "invalid or expired token", 401
        if device != token_device:
            return None, "device id does not match the token", 200
        return device, "", 200

    @staticmethod
    async def _read_frame(part) -> bytes:
        data = bytearray()
        while chunk := await part.read_chunk(16 * 1024):
            data += chunk
            if len(data) > MAX_FRAME_BYTES:
                raise _Refused("frame too large")
        return bytes(data)

    async def handle_stream_latest(self, request: web.Request) -> web.Response:
        """GET /mcp/vision/stream/latest?after=<seq>&wait=<s> (loopback only)."""
        if request.remote not in LOOPBACK:
            return web.json_response({"error": "loopback only"}, status=403)
        try:
            after = int(request.query.get("after", "0"))
            wait = float(request.query.get("wait", "0"))
        except ValueError:
            return web.json_response({"error": "after must be an integer, wait a number"}, status=400)
        if wait != wait:
            return web.json_response({"error": "wait must be a number"}, status=400)
        got = await self.frames.wait_newer(after, min(max(wait, 0.0), MAX_WAIT_S))
        if got is None:
            return web.Response(status=204, headers={"Cache-Control": "no-store"})
        frame, seq = got
        return web.Response(body=frame, content_type="image/jpeg",
                            headers={"X-Frame-Seq": str(seq), "Cache-Control": "no-store"})

    async def handle_stream_status(self, request: web.Request) -> web.Response:
        if request.remote not in LOOPBACK:
            return web.json_response({"error": "loopback only"}, status=403)
        return web.json_response({**self.frames.status(), "kid_mode": kid_mode_on()}, headers={"Cache-Control": "no-store"})

    async def handle_stream_stop(self, request: web.Request) -> web.Response:
        if request.remote not in LOOPBACK:
            return web.json_response({"error": "loopback only"}, status=403)
        return web.json_response({"ok": True, "was_active": self.frames.request_stop()})

    async def handle_stream_wake(self, request: web.Request) -> web.Response:
        """POST /mcp/vision/stream/wake {"seconds": 10..600} (loopback only): ask the robot to start streaming at her
        next focus-timer poll (~5 s while idle). Refused in Kid Mode. A stream that already runs is left alone."""
        if request.remote not in LOOPBACK:
            return web.json_response({"error": "loopback only"}, status=403)
        if kid_mode_on():
            return web.json_response({"ok": False, "error": "kid_mode"}, status=403)
        try:
            body = await request.json()
            seconds = body.get("seconds", 300) if isinstance(body, dict) else None
            if isinstance(seconds, bool) or not isinstance(seconds, int):
                raise ValueError("seconds")
        except ValueError:
            return web.json_response({"ok": False, "error": "seconds must be an integer"}, status=400)
        if self.frames.active:
            return web.json_response({"ok": True, "active": True})
        return web.json_response({"ok": True, "active": False, "id": self.frames.request_wake(seconds)})

    def wake_fields(self) -> dict:
        """The keys added to the robot's focus-timer reply while a wake request is pending (flat numbers: her parser
        takes no nested objects, and firmware without the live camera ignores unknown numeric keys)."""
        got = self.frames.pending_wake()
        if got is None or kid_mode_on():
            return {}
        return {"cam_req": got[0], "cam_s": got[1]}

    def _cors(self, response: web.Response) -> web.Response:
        add = getattr(self, "_add_cors_headers", None)
        if add is not None:
            add(response)
        return response
