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
"""
from __future__ import annotations

import asyncio
import json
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


def _fail(message: str, status: int = 200) -> web.Response:
    # Upstream answers client errors with HTTP 200 and success=false; 401 is the one real status.
    return web.Response(text=json.dumps({"success": False, "message": message}, separators=(",", ":")),
                        content_type="application/json", status=status)


class VisionSinkHandler(VisionHandler):
    def __init__(self, config: dict) -> None:
        super().__init__(config)
        self.store = PhotoStore()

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

    def _cors(self, response: web.Response) -> web.Response:
        add = getattr(self, "_add_cors_headers", None)
        if add is not None:
            add(response)
        return response
