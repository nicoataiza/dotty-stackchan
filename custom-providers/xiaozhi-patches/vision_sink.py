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

**Encrypted, robot-only upload** (owner's decision 2026-12-07: nobody else on the Wi-Fi may see or fake the stream).
The upload is accepted ONLY over TLS, on its own port (``STREAM_TLS_PORT``, 8443; ``http_server.py`` serves just this
route there), with a certificate the Pi made for itself (``deploy/pi/stream-tls.sh``). The robot trusts exactly that
certificate (pinned in her NVS ``hg/stream_ca``), so nobody can pose as the Pi. She proves herself with her **stream key**,
``HMAC-SHA256(DOTTY_APPS_SECRET, "dotty-camera-stream-v1|" + device id)``, which is written to her NVS
``hg/stream_key`` over USB (``deploy/robot/provision_stream_tls.py``) and only ever travels inside the TLS connection.
Unlike her apps key (handed out in the plain-HTTP OTA reply), nobody listening can learn it. The head moves and the
stop she reads from the reply travel inside the same TLS connection.
Additions AI-drafted (Claude Opus 5.5); human review pending.

**Frames over UDP** (2026-12-08, Jenny firmware ``cam-udp.patch``): on TCP one lost Wi-Fi packet holds every later frame
back until it is resent, so a few seconds of bad Wi-Fi ended the stream. A robot that sends ``X-HG-Transport: udp`` on the
TLS upload gets one reply line first, ``U <port> <session hex8> <key hex64>``: a fresh AES-256 key for this stream only,
delivered inside the pinned TLS connection. Her frames then come as UDP datagrams to ``STREAM_UDP_PORT``:

    "HGV1" | session (4, big-endian) | frame number (4) | part index (1) | part count (1) | AES-256-GCM(part) + 16-byte tag

with nonce = bytes 4..13 of that header + two zero bytes (unique: one key per stream, frame numbers only increase) and the
14-byte header as associated data, so a datagram cannot be read, forged, replayed or moved to another frame. A frame
missing a part is dropped. The TLS upload stays open for the head moves and the stop; the stream ends when the robot
ends that upload, or after ``UDP_GAP_TIMEOUT_S`` without a complete frame. A robot without the header, or a Pi whose UDP
port could not be opened, uses the TLS frames as before.
"""
from __future__ import annotations

import asyncio
import hmac
import struct
import json
import os
import secrets
import ssl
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
STREAM_TLS_PORT = 8443       # the encrypted upload port (Jenny firmware hg_stream::kTlsPort)
STREAM_TLS_DIR_ENV = "DOTTY_STREAM_TLS_DIR"    # holds cert.pem + key.pem (deploy/pi/stream-tls.sh)
STREAM_KEY_LABEL = b"dotty-camera-stream-v1|"
FRAME_GAP_TIMEOUT_S = 8.0    # no frame for this long: the link stalled, the stream ends. Above the robot's own frame
                             # deadline (6 s with link-resilience.patch, 2 s before), so the robot rides a stall out first
HEAD_MIN_INTERVAL_S = 0.08   # head moves go to the robot at most this often (only the newest is sent)
YAW_RANGE, PITCH_RANGE = (-128, 128), (3, 87)
STREAM_UDP_PORT = 8444        # the robot's frames as encrypted UDP datagrams (Jenny firmware hg_stream::kUdpPort)
UDP_MAGIC = b"HGV1"
UDP_HEADER = struct.Struct(">4sIIBB")   # magic, session, frame, part, parts: 14 bytes, also the GCM associated data
UDP_TAG_BYTES = 16
UDP_PART_BYTES = 1200          # her plaintext per datagram (hg_stream::kUdpPartBytes); a datagram is at most 1230 bytes
UDP_PENDING_FRAMES = 4         # incomplete frames kept while parts arrive (older ones are dropped)
UDP_GAP_TIMEOUT_S = 20.0       # no complete frame for this long: the stream ends (TCP stalls no longer end it)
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
        self._head: Optional[tuple[int, int]] = None           # the newest head target not yet sent to her
        self.signal = asyncio.Event()                          # wakes the open upload's reply writer
        self.last_end = ""                                     # why the last stream ended, for the dashboard

    def open(self, device: str) -> int:
        self.generation += 1
        self.active, self.device, self._stop = True, device, False
        self.started, self.frames = self._clock(), 0
        self._wake = None            # she is here: the wake request is answered
        self._notify()
        return self.generation

    def owns(self, generation: int) -> bool:
        return self.active and generation == self.generation and not self._stop

    def close(self, generation: int, why: str = "") -> None:
        if generation == self.generation:
            self.active = False
            self._head = None
            if why:
                self.last_end = why
            self._notify()

    def request_stop(self) -> bool:
        """Ask the open upload to end; True if one was open."""
        was = self.active
        self._stop = True
        self._wake = None
        self.signal.set()
        return was

    def set_head(self, yaw: int, pitch: int) -> bool:
        """Queue a head move for the streaming robot (newest wins). False when no stream runs."""
        if not self.active or self._stop:
            return False
        self._head = (min(max(int(yaw), YAW_RANGE[0]), YAW_RANGE[1]), min(max(int(pitch), PITCH_RANGE[0]), PITCH_RANGE[1]))
        self.signal.set()
        return True

    def take_head(self) -> Optional[tuple[int, int]]:
        got, self._head = self._head, None
        return got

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
                "waking": self.pending_wake() is not None, "ended": self.last_end}

    def _notify(self) -> None:
        self._changed.set()


class UdpFrameAssembler:
    """One UDP stream's frames: decrypts each datagram (AES-256-GCM, see the module docstring) and hands every complete,
    newer frame to ``on_frame``. Anything that does not authenticate, repeats, or belongs to an older frame is dropped."""

    def __init__(self, session: int, key: bytes, on_frame) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        self.session = session
        self._aead = AESGCM(key)
        self._on_frame = on_frame
        self._pending: dict[int, dict] = {}    # frame -> {"parts": n, "got": {index: bytes}, "size": bytes so far}
        self.last_frame = 0                    # the newest frame handed on
        self.dropped = 0                       # datagrams that failed to authenticate or were malformed
        self.last_complete = time.monotonic()

    def datagram(self, data: bytes) -> bool:
        """Feeds one datagram; True when it completed a frame."""
        if len(data) < UDP_HEADER.size + UDP_TAG_BYTES or len(data) > UDP_HEADER.size + UDP_PART_BYTES + UDP_TAG_BYTES:
            self.dropped += 1
            return False
        magic, session, frame, part, parts = UDP_HEADER.unpack_from(data)
        if magic != UDP_MAGIC or session != self.session or parts == 0 or part >= parts or frame <= self.last_frame:
            self.dropped += 1
            return False
        header = data[:UDP_HEADER.size]
        try:
            plain = self._aead.decrypt(header[4:] + b"\0\0", data[UDP_HEADER.size:], header)
        except Exception:  # cryptography.exceptions.InvalidTag: forged, damaged, or not ours
            self.dropped += 1
            return False
        slot = self._pending.get(frame)
        if slot is None:
            if len(self._pending) >= UDP_PENDING_FRAMES:
                del self._pending[min(self._pending)]
            slot = self._pending[frame] = {"parts": parts, "got": {}, "size": 0}
        if slot["parts"] != parts or part in slot["got"]:
            return False
        slot["size"] += len(plain)
        if slot["size"] > MAX_FRAME_BYTES:
            del self._pending[frame]
            return False
        slot["got"][part] = plain
        if len(slot["got"]) < parts:
            return False
        jpeg = b"".join(slot["got"][i] for i in range(parts))
        for older in [f for f in self._pending if f <= frame]:
            del self._pending[older]
        self.last_frame = frame
        self.last_complete = time.monotonic()
        self._on_frame(jpeg)
        return True


class UdpFrameServer(asyncio.DatagramProtocol):
    """The UDP port's receiver: routes each datagram to its stream's assembler by session number."""

    def __init__(self) -> None:
        self.streams: dict[int, UdpFrameAssembler] = {}

    def datagram_received(self, data: bytes, addr) -> None:
        if len(data) < UDP_HEADER.size or data[:4] != UDP_MAGIC:
            return
        stream = self.streams.get(int.from_bytes(data[4:8], "big"))
        if stream is not None:
            stream.datagram(data)

    def add(self, on_frame) -> tuple[int, bytes, UdpFrameAssembler]:
        key = secrets.token_bytes(32)
        session = 0
        while session == 0 or session in self.streams:
            session = secrets.randbits(32)
        stream = self.streams[session] = UdpFrameAssembler(session, key, on_frame)
        return session, key, stream

    def remove(self, session: int) -> None:
        self.streams.pop(session, None)


def stream_key(device: str, environ=os.environ) -> Optional[str]:
    """This device's camera-stream key (64 hex), or None when the apps secret is unset or the id is malformed.
    Written to the robot over USB only (provision_stream_tls.py); she sends it only inside the TLS upload."""
    try:
        from core.api import robot_apps
    except ImportError:  # pragma: no cover - outside the xiaozhi image
        return None
    secret = robot_apps.apps_secret(environ)
    if secret is None or not robot_apps.DEVICE_ID_RE.fullmatch(device or ""):
        return None
    return hmac.new(secret.encode("utf-8"), STREAM_KEY_LABEL + device.lower().encode("utf-8"), "sha256").hexdigest()


def stream_tls_context(environ=os.environ) -> Optional[ssl.SSLContext]:
    """The server context for the encrypted upload port, or None when no certificate was made (no stream then)."""
    folder = environ.get(STREAM_TLS_DIR_ENV, "")
    cert, key = os.path.join(folder, "cert.pem"), os.path.join(folder, "key.pem")
    if not folder or not (os.path.isfile(cert) and os.path.isfile(key)):
        return None
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    return ctx


def _fail(message: str, status: int = 200) -> web.Response:
    # Upstream answers client errors with HTTP 200 and success=false; 401 is the one real status.
    return web.Response(text=json.dumps({"success": False, "message": message}, separators=(",", ":")),
                        content_type="application/json", status=status)


class VisionSinkHandler(VisionHandler):
    def __init__(self, config: dict) -> None:
        super().__init__(config)
        self.store = PhotoStore()
        self.frames = FrameStore()
        self.udp: Optional[UdpFrameServer] = None
        self.udp_port = 0
        self._udp_tried = False

    async def _udp_server(self) -> Optional[UdpFrameServer]:
        """The UDP frame port, opened on first use (None when it cannot be opened: then frames come over TLS)."""
        if not self._udp_tried:
            self._udp_tried = True
            try:
                transport, proto = await asyncio.get_running_loop().create_datagram_endpoint(
                    UdpFrameServer, local_addr=("0.0.0.0", self.stream_udp_port))
                self.udp, self.udp_port = proto, transport.get_extra_info("sockname")[1]
                self.logger.bind(tag=TAG).info(f"camera stream: encrypted UDP frames on port {self.udp_port}")
            except (OSError, ImportError) as exc:
                self.logger.bind(tag=TAG).warning(f"camera stream: no UDP frame port ({exc}); frames stay on TLS")
        return self.udp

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
        # Answer at once and keep the reply open while she uploads: it carries her head moves ("H <yaw> <pitch>") and the
        # stop ("S"), so she needs no second connection and the Pi never has to reach her (hg_stream::ReplyReader).
        reply = web.StreamResponse(status=200, headers={"Content-Type": "text/plain; charset=utf-8",
                                                        "Cache-Control": "no-store", "Connection": "close"})
        self._cors(reply)
        reply.enable_chunked_encoding()
        generation = self.frames.open(device)
        try:
            await reply.prepare(request)
        except (ConnectionError, aiohttp.ClientError) as exc:
            self.frames.close(generation, "the upload broke off")
            raise web.HTTPBadRequest() from exc
        udp = None
        if request.headers.get("X-HG-Transport", "").strip().lower() == "udp":
            server = await self._udp_server()
            if server is not None:
                session, key, udp = server.add(lambda jpeg, g=generation: self._udp_frame(g, jpeg))
                try:
                    await reply.write(f"U {self.udp_port} {session:08x} {key.hex()}\n".encode())
                except (ConnectionError, aiohttp.ClientError):
                    server.remove(session)
                    self.frames.close(generation, "the upload broke off")
                    raise web.HTTPBadRequest() from None
                key = b""
        log.info(f"camera stream: started by {device}" + (" (frames over UDP)" if udp else ""))
        writer = asyncio.create_task(self._reply_writer(reply, generation))
        why = "the robot ended it"
        kid_checked = time.monotonic()
        udp_next = None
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
                if udp is not None:
                    # Frames arrive over UDP; the upload only stays open. It ends when she closes it, or when no
                    # complete frame has come for UDP_GAP_TIMEOUT_S (Wi-Fi gone for good, not just a stall).
                    # The body is read raw: it holds no parts, only her closing boundary, then its end.
                    nxt = asyncio.ensure_future(request.content.readany()) if udp_next is None else udp_next
                    done, _ = await asyncio.wait({nxt}, timeout=1.0)
                    udp_next = None if done else nxt
                    if done and not nxt.result():
                        break                             # end of the upload body: she ended it
                    if time.monotonic() - udp.last_complete > UDP_GAP_TIMEOUT_S:
                        why = f"no frames for {UDP_GAP_TIMEOUT_S:.0f} s"
                        break
                    continue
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
            why = f"the link stalled (no frame for {FRAME_GAP_TIMEOUT_S:.0f} s)"
        except (AssertionError, ValueError, aiohttp.ClientError, ConnectionError):
            why = "the upload broke off"
        finally:
            if udp is not None:
                self.udp.remove(udp.session)
                if udp_next is not None:
                    udp_next.cancel()
                if udp.dropped:
                    log.info(f"camera stream: {udp.dropped} UDP datagrams dropped (not ours, damaged or late)")
            status = self.frames.status()
            self.frames.close(generation, why)
            writer.cancel()
            try:
                await writer
            except (asyncio.CancelledError, ConnectionError, aiohttp.ClientError, RuntimeError):
                pass
        log.info(f"camera stream: ended ({why}) after {status['frames']} frames, {status['fps']} fps")
        try:
            if why != "the robot ended it":
                await reply.write(b"S\n")          # she stops at her next frame, even if the close is slow to reach her
            await reply.write(f"E {why}\n".encode())
            await reply.write_eof()
        except (ConnectionError, aiohttp.ClientError, RuntimeError):
            pass
        return reply

    def _udp_frame(self, generation: int, jpeg: bytes) -> None:
        if sniff_image(jpeg) == "image/jpeg":
            self.frames.put(generation, jpeg)

    async def _reply_writer(self, reply: web.StreamResponse, generation: int) -> None:
        """Sends her the newest head target (at most every HEAD_MIN_INTERVAL_S) and "S" the moment the Pi stops it."""
        sent_at = 0.0
        while True:
            await self.frames.signal.wait()
            self.frames.signal.clear()
            if not self.frames.owns(generation):
                await reply.write(b"S\n")
                return
            wait = HEAD_MIN_INTERVAL_S - (time.monotonic() - sent_at)
            if wait > 0:
                await asyncio.sleep(wait)        # coalesce: a fast-moving pad sends only its newest position
            head = self.frames.take_head()
            if head is not None and self.frames.owns(generation):
                await reply.write(f"H {head[0]} {head[1]}\n".encode())
                sent_at = time.monotonic()

    # Uploads only over TLS (the encrypted port). Only the tests' plain test server turns this off.
    stream_tls_only = True
    stream_tls_port = STREAM_TLS_PORT
    stream_udp_port = STREAM_UDP_PORT

    @staticmethod
    def stream_tls_context() -> Optional[ssl.SSLContext]:
        """For http_server.py: the encrypted upload port's context (None: no certificate, no stream)."""
        return stream_tls_context()

    def _stream_device(self, request: web.Request) -> tuple[Optional[str], str, int]:
        """(device id, "", 200) for an upload the robot may make, else (None, why, status). Only over TLS, and only
        with her stream key (see the module docstring): her apps key and the vision token travel in plain HTTP
        elsewhere, so they are not accepted here."""
        if self.stream_tls_only and not request.secure:
            return None, f"the camera stream is accepted only over TLS (port {STREAM_TLS_PORT})", 403
        device = request.headers.get("Device-Id", "")
        auth = request.headers.get("Authorization", "")
        presented = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        key = stream_key(device)
        if key is None or not presented or not hmac.compare_digest(presented.encode(), key.encode()):
            return None, "wrong or missing stream key", 401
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

    async def handle_stream_head(self, request: web.Request) -> web.Response:
        """POST /mcp/vision/stream/head {"yaw": -128..128, "pitch": 3..87} (loopback only): move her head while she
        streams. 409 when no stream runs. Values outside the ranges are clamped."""
        if request.remote not in LOOPBACK:
            return web.json_response({"error": "loopback only"}, status=403)
        try:
            body = await request.json()
            yaw, pitch = (body.get("yaw"), body.get("pitch")) if isinstance(body, dict) else (None, None)
            if any(isinstance(v, bool) or not isinstance(v, int) for v in (yaw, pitch)):
                raise ValueError("yaw/pitch")
        except ValueError:
            return web.json_response({"ok": False, "error": "yaw and pitch must be integers"}, status=400)
        if not self.frames.set_head(yaw, pitch):
            return web.json_response({"ok": False, "error": "not_streaming"}, status=409)
        return web.json_response({"ok": True})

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
