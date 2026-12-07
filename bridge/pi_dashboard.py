"""The Pi's dashboard cards (router mounted at ``/ui/pi`` when ``DOTTY_DASHBOARD_PROFILE=pi``).

Dotty's dashboard assumes ``dotty-behaviour`` and the Dotty firmware. The standalone Pi has neither,
so its page (``templates/dashboard_pi.html``) carries only what works on the stock robot, plus what
only exists here:

* Robot: connection, say / songs (the original ``/ui/actions/*`` routes), take a photo, head and LED.
  Head and LED go through ``stackchan_robot.tools`` (the same clamped, allow-listed code Hermes
  uses), so the dashboard cannot send the robot anything Hermes could not.
* Last photo: the robot's latest picture from the xiaozhi photo sink (loopback, never on disk).
* Live camera (Jenny firmware ``camera-stream.patch``): start/stop through ``stackchan_robot.tools.camera_stream``
  and an MJPEG view (``/ui/pi/camera.mjpeg``) re-served from the sink's loopback stream routes, so the frames
  are only ever reachable behind this dashboard's login.
* Hermes memory: ``bridge.hermes_memory.HermesMemory`` behind forms (edit, delete, compress, restore).
* Pi health, recent voice turns, tools inventory, the avatar, and ``/active-tool``, the hook where
  Phase 7's tool-use indicator will show what Hermes is doing.

Everything here sits behind the dashboard's Basic auth and CSRF. Blocking work runs on a thread.
Perception, security, smart mode, story, dance and mood cards are simply not on the Pi page.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import requests
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse

from bridge import dashboard as dash
from bridge import pi_host
from bridge.hermes_memory import HermesMemory, MemoryAdminError, TARGETS

log = logging.getLogger("pi-dashboard")

REPO = Path(__file__).resolve().parent.parent
PHOTO_QUESTION = "Dashboard photo."
PHOTO_WAIT_S = 20.0
PHOTO_POLL_S = 0.7
PHOTO_MIN_GAP_S = 5.0
ACTIVE_TOOL_FRESH_S = 30.0
LIVE_MINUTES = 5
LIVE_MAX_VIEW_S = 11 * 60     # one MJPEG response never outlives the robot's own 10-minute cap
LIVE_BOUNDARY = "stackchanframe"
# One kept-alive connection pool to xiaozhi's loopback stream routes: a frame, a status read or a head move is one request
# on an open connection, not a new TCP handshake each time (urllib3's pool is thread-safe).
_SINK = requests.Session()
AVATAR_TYPES = {".gif": "image/gif", ".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}

router = APIRouter(prefix="/ui/pi", tags=["dashboard-pi"], dependencies=[Depends(dash._verify_dashboard_auth)])


@dataclass
class PiSettings:
    memory: HermesMemory
    host_paths: pi_host.HostPaths
    log_dir: Path
    avatar_dir: Path
    active_tool_file: Path
    tools_manifest: Path
    vision_url: str

    @property
    def stream_url(self) -> str:
        """The sink's stream routes sit next to its photo route (``.../latest`` -> ``.../stream``)."""
        base = self.vision_url.rstrip("/")
        return (base[: -len("/latest")] if base.endswith("/latest") else base) + "/stream"

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "PiSettings":
        health_dir = Path(env.get("STACKCHAN_HEALTH_DIR", "/data/health"))
        return cls(
            memory=HermesMemory(
                env.get("STACKCHAN_MEMORY_DIR", "/data/hermes-memories"),
                env.get("STACKCHAN_BACKUP_DIR", "/data/memory-backups"),
                hermes_url=env.get("HERMES_API_URL", "http://127.0.0.1:8650/v1"),
                api_key=env.get("API_SERVER_KEY", ""), environ=dict(env)),
            host_paths=pi_host.HostPaths(throttled=health_dir / "throttled"),
            log_dir=Path(env.get("STACKCHAN_HERMES_LOG_DIR", "/data/hermes-logs")),
            avatar_dir=Path(env.get("STACKCHAN_AVATAR_DIR", "/data/avatar")),
            active_tool_file=Path(env.get("STACKCHAN_ACTIVE_TOOL_FILE", "/data/state/active-tool.json")),
            tools_manifest=Path(env.get("STACKCHAN_TOOLS_MANIFEST", str(REPO / "docs" / "stock-firmware-tools.json"))),
            vision_url=env.get("DOTTY_VISION_LATEST_URL", "http://127.0.0.1:8003/mcp/vision/latest"),
        )


settings = PiSettings.from_env()
_photo_lock = asyncio.Lock()
_last_photo_at = [float("-inf")]


def _render(request: Request, name: str, **ctx: Any) -> HTMLResponse:
    return dash.templates.TemplateResponse(request, f"pi/{name}", ctx)


def _result(request: Request, ok: bool, message: str) -> HTMLResponse:
    return _render(request, "result.html", ok=ok, message=message)


def _import_tools(package_dir: str, module: str):
    """Hermes's tool libraries live in hermes-mcp/<x>; the image ships them next to bridge/."""
    path = str(REPO / "hermes-mcp" / package_dir)
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module(module)


def _robot_tools():
    return _import_tools("robot", "stackchan_robot.tools")


def _admin() -> tuple[str, dict[str, str]]:
    url = os.environ.get("DOTTY_ADMIN_URL", "").strip().rstrip("/")
    token = os.environ.get("DOTTY_ADMIN_TOKEN", "").strip()
    return url, ({"X-Admin-Token": token} if token else {})


def _kid_mode_on() -> bool:
    getter = dash._state.get("kid_mode_getter")
    try:
        return bool(getter()) if getter else True  # unknown means on: the camera is denied in Kid Mode
    except Exception:
        return True


# --- robot ------------------------------------------------------------------------------------------
@router.get("/robot", response_class=HTMLResponse, include_in_schema=False)
async def robot_card(request: Request) -> Any:
    devices = await dash._xiaozhi_connected_devices()
    presence = dash.robot_presence(devices, await dash._xiaozhi_presence())
    return _render(request, "robot.html", devices=devices, presence=presence, kid_mode=_kid_mode_on())


def _spoken_failure(data: dict) -> str | None:
    """A robot-tool failure in dashboard words (the tools' own text is written to be spoken)."""
    return {"robot_offline": "Robot offline: it holds no connection to the server right now.",
            "admin_unreachable": "The voice server is not reachable.",
            "unauthorized": "The voice server refused the admin token."}.get(data.get("error", ""))


async def _run_robot_tool(request: Request, tool: str, args: dict, done: str) -> HTMLResponse:
    result = await asyncio.to_thread(_robot_tools().call, tool, args, 6.0)
    if result["ok"]:
        return _result(request, True, done.format(**result["data"]))
    return _result(request, False, _spoken_failure(result["data"]) or result["say"])


@router.post("/actions/look", response_class=HTMLResponse, include_in_schema=False)
async def look(request: Request, yaw: int = Form(...), pitch: int = Form(...)) -> Any:
    return await _run_robot_tool(request, "robot_look", {"yaw": yaw, "pitch": pitch},
                                 "Head turned to yaw {yaw}, pitch {pitch}.")


@router.post("/actions/led", response_class=HTMLResponse, include_in_schema=False)
async def led(request: Request, color: str = Form(""), brightness: int = Form(40), off: str = Form("")) -> Any:
    args: dict[str, Any] = {"color": color, "brightness": brightness}
    if off:
        args = {"off": True}
    return await _run_robot_tool(request, "robot_lights", args, "LED set ({rgb}).")


def _poll_photo(since: float) -> bytes | None:
    """Wait for the sink to hold a photo newer than ``since``; None when none arrives in time."""
    deadline = time.monotonic() + PHOTO_WAIT_S
    while time.monotonic() < deadline:
        try:
            got = requests.get(settings.vision_url, params={"since": f"{since:.3f}"}, timeout=3)
        except requests.RequestException:
            return None
        if got.status_code == 200:
            return got.content
        if got.status_code != 204:
            return None
        time.sleep(PHOTO_POLL_S)
    return None


def _take_photo_blocking() -> tuple[bool, str]:
    url, headers = _admin()
    if not url:
        return False, "The voice server address is not configured."
    since = time.time() - 1.0
    try:
        resp = requests.post(f"{url}/xiaozhi/admin/take-photo", json={"question": PHOTO_QUESTION},
                             headers=headers, timeout=5)
    except requests.RequestException:
        return False, "The voice server is not reachable."
    if resp.status_code == 503 and "no device" in resp.text:
        return False, "Robot offline: it holds no connection to the server right now."
    if resp.status_code != 200:
        return False, f"The server refused the request (HTTP {resp.status_code})."
    if _poll_photo(since) is None:
        return False, "No photo arrived. The robot may not have uploaded it."
    return True, "Photo taken."


@router.post("/actions/photo", response_class=HTMLResponse, include_in_schema=False)
async def take_photo(request: Request) -> Any:
    if _kid_mode_on():
        return _result(request, False, "The camera is denied while Kid Mode is on.")
    async with _photo_lock:
        wait = PHOTO_MIN_GAP_S - (time.monotonic() - _last_photo_at[0])
        if wait > 0:
            return _result(request, False, f"Give it {wait:.0f} more seconds between photos.")
        _last_photo_at[0] = time.monotonic()
        ok, message = await asyncio.to_thread(_take_photo_blocking)
    return _render(request, "photo.html", ok=ok, message=message, stamp=time.time()) if ok else _result(request, False, message)


def _latest_photo() -> tuple[bytes, str, float] | None:
    try:
        got = requests.get(settings.vision_url, timeout=3)
    except requests.RequestException:
        return None
    if got.status_code != 200:
        return None
    try:
        stamp = float(got.headers.get("X-Photo-Time", ""))
    except ValueError:
        stamp = time.time()
    return got.content, got.headers.get("Content-Type", "image/jpeg"), stamp


@router.get("/photo", include_in_schema=False)
async def photo_bytes() -> Response:
    got = await asyncio.to_thread(_latest_photo)
    if got is None:
        raise HTTPException(404, "no photo yet")
    return Response(content=got[0], media_type=got[1], headers={"Cache-Control": "no-store"})


@router.get("/photo-card", response_class=HTMLResponse, include_in_schema=False)
async def photo_card(request: Request) -> Any:
    got = await asyncio.to_thread(_latest_photo)
    age = None if got is None else max(0, int(time.time() - got[2]))
    return _render(request, "photo.html", ok=got is not None, message="No photo yet.", stamp=None if got is None else got[2], age=age)


# --- live camera -------------------------------------------------------------------------------------
def _live_status() -> dict | None:
    try:
        got = _SINK.get(settings.stream_url + "/status", timeout=3)
        status = got.json() if got.status_code == 200 else None
    except (requests.RequestException, ValueError):
        return None
    return status if isinstance(status, dict) else None


# Stream ends worth telling the owner about (the sink's "ended" reason); a normal stop, time up or Exit is not.
_BAD_ENDS = ("stalled", "broke off", "not a JPEG", "too large")


def _live_context(status: dict | None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    if status is None:
        return {"reachable": False, "active": False}
    started = status.get("started") or 0
    elapsed = max(0, int(now - started)) if status.get("active") and started else 0
    return {"reachable": True, "active": status.get("active") is True, "fps": status.get("fps", 0),
            "elapsed": f"{elapsed // 60}:{elapsed % 60:02d}", "kid_mode": status.get("kid_mode") is True,
            "waking": status.get("waking") is True and status.get("active") is not True,
            "ended": status.get("ended") or "",
            "ended_badly": any(w in (status.get("ended") or "") for w in _BAD_ENDS)}


@router.get("/live", response_class=HTMLResponse, include_in_schema=False)
async def live_card(request: Request, waiting: str = "", error: str = "") -> Any:
    """The Camera app. ``waiting=1`` is the page polling after Open camera: when the sink no longer holds a wake
    request and no stream runs, she did not start, and the card says so instead of going back to Ready silently."""
    ctx = _live_context(await asyncio.to_thread(_live_status))
    sink_kid = ctx.pop("kid_mode", False)
    kid = _kid_mode_on() or sink_kid
    failed = waiting == "1" and ctx["reachable"] and not ctx["active"] and not ctx.get("waking")
    return _render(request, "live.html", kid_mode=kid, minutes=LIVE_MINUTES, stamp=time.time(),
                   failed=failed, error=error, **ctx)


@router.get("/live/status", response_class=HTMLResponse, include_in_schema=False)
async def live_status(request: Request) -> Any:
    return _render(request, "live_status.html", **_live_context(await asyncio.to_thread(_live_status)))


_LIVE_FAILURES = {
    "no_first_frame": "No frame arrived. Is the robot on the Jenny firmware with camera-stream.patch, with the "
                      "light wake word on and the camera enabled in her Settings?",
    "unsupported_by_firmware": "This robot's firmware has no live camera (STACKCHAN_FIRMWARE is stock).",
    "stream_sink_unreachable": "The voice server's stream sink is not reachable.",
}


@router.post("/actions/live", response_class=HTMLResponse, include_in_schema=False)
async def live_action(request: Request, on: str = Form("")) -> Any:
    start = on == "1"
    if start and _kid_mode_on():
        return await live_card(request)          # the card itself says Kid Mode
    # wait=False: the request is placed (and sent at once if she is mid-conversation); an idle robot picks it up
    # from her next poll (~5 s), so the card shows "Waking up" and polls the sink's status instead of blocking here.
    result = await asyncio.to_thread(_robot_tools().camera_stream, start, LIVE_MINUTES, 6.0, False)
    if not result["ok"]:
        data = result["data"]
        message = _spoken_failure(data) or _LIVE_FAILURES.get(data.get("error", ""), result["say"])
        return await live_card(request, error=message)
    return await live_card(request)


async def _mjpeg_frames():
    """Newest frames from the sink as multipart parts, until the stream ends or the viewer leaves."""
    after, began = 0, time.monotonic()
    while time.monotonic() - began < LIVE_MAX_VIEW_S:
        try:
            got = await asyncio.to_thread(_SINK.get, settings.stream_url + "/latest",
                                          params={"after": after, "wait": "4"}, timeout=8)
        except requests.RequestException:
            return
        if got.status_code == 200:
            try:
                after = int(got.headers.get("X-Frame-Seq", ""))
            except ValueError:
                after += 1
            head = f"--{LIVE_BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(got.content)}\r\n\r\n"
            yield head.encode() + got.content + b"\r\n"
        elif got.status_code == 204:
            status = await asyncio.to_thread(_live_status)
            if not status or not status.get("active"):
                return
        else:
            return


def _sink_head(yaw: int, pitch: int) -> int:
    try:
        return _SINK.post(settings.stream_url + "/head", json={"yaw": yaw, "pitch": pitch}, timeout=2).status_code
    except requests.RequestException:
        return 502


@router.post("/camera/head", include_in_schema=False)
async def camera_head(yaw: int = Form(...), pitch: int = Form(...)) -> Response:
    """The Camera tab's head pad: move her head while she streams (204). 409 when no stream runs. The page sends at
    most one move every ~100 ms and only the newest position; xiaozhi coalesces again before it reaches her."""
    if _kid_mode_on():
        raise HTTPException(403, "Kid Mode is on")
    status = await asyncio.to_thread(_sink_head, max(-128, min(128, yaw)), max(3, min(87, pitch)))
    return Response(status_code=204 if status == 200 else (409 if status == 409 else 502))


@router.get("/camera.mjpeg", include_in_schema=False)
async def camera_mjpeg() -> Response:
    if _kid_mode_on():
        raise HTTPException(403, "Kid Mode is on")
    return StreamingResponse(_mjpeg_frames(), media_type=f"multipart/x-mixed-replace; boundary={LIVE_BOUNDARY}",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# --- Hermes memory ----------------------------------------------------------------------------------
def _memory_context(error: str | None = None, notice: str | None = None, compressed: dict | None = None) -> dict:
    views = {}
    for name in TARGETS:
        try:
            views[name] = {"view": settings.memory.list(name), "error": None}
        except MemoryAdminError as exc:
            views[name] = {"view": None, "error": str(exc)}
    return {"views": views, "backups": settings.memory.backups(), "error": error, "notice": notice,
            "compressed": compressed}


async def _memory_response(request: Request, op, notice: str | None = None, keep: str = "") -> HTMLResponse:
    """Run one memory operation on a thread and re-render the card with its outcome. Failures are
    shown, never raised: ``conflict`` also reloads, so the user sees what Hermes changed."""
    error = compressed = None
    try:
        outcome = await asyncio.to_thread(op)
        if isinstance(outcome, dict) and "diff" in outcome:
            compressed = outcome
    except MemoryAdminError as exc:
        error = str(exc)
        notice = None
    ctx = await asyncio.to_thread(_memory_context, error, notice, compressed)
    return _render(request, "memory.html", open_target=keep, **ctx)


@router.get("/memory", response_class=HTMLResponse, include_in_schema=False)
async def memory_card(request: Request) -> Any:
    return _render(request, "memory.html", open_target="", **await asyncio.to_thread(_memory_context))


@router.post("/actions/memory/edit", response_class=HTMLResponse, include_in_schema=False)
async def memory_edit(request: Request, target: str = Form(...), index: int = Form(...),
                      text: str = Form(...), expected_hash: str = Form(...)) -> Any:
    return await _memory_response(
        request, lambda: settings.memory.edit(target, index, text, expected_hash), "Entry saved.", target)


@router.post("/actions/memory/delete", response_class=HTMLResponse, include_in_schema=False)
async def memory_delete(request: Request, target: str = Form(...), index: int = Form(...),
                        expected_hash: str = Form(...)) -> Any:
    return await _memory_response(
        request, lambda: settings.memory.delete(target, index, expected_hash), "Entry deleted.", target)


@router.post("/actions/memory/compress", response_class=HTMLResponse, include_in_schema=False)
async def memory_compress(request: Request, target: str = Form(...)) -> Any:
    return await _memory_response(request, lambda: settings.memory.compress(target), None, target)


@router.post("/actions/memory/restore", response_class=HTMLResponse, include_in_schema=False)
async def memory_restore(request: Request, backup_id: str = Form(...)) -> Any:
    return await _memory_response(
        request, lambda: settings.memory.restore(backup_id), "Backup restored (the previous file was backed up first).")


# --- health, turns, tools, avatar, active-tool hook ---------------------------------------------------
@router.get("/health", response_class=HTMLResponse, include_in_schema=False)
async def health_card(request: Request) -> Any:
    h = await asyncio.to_thread(pi_host.health, settings.host_paths)
    temp = h["cpu_temp_c"]
    warn = (temp is not None and temp >= 75) or bool(h["throttled"] and h["throttled"]["now"])
    return _render(request, "health.html", h=h, warn=warn)


@router.get("/turns", response_class=HTMLResponse, include_in_schema=False)
async def turns_card(request: Request) -> Any:
    turns = await asyncio.to_thread(pi_host.recent_turns, settings.log_dir)
    return _render(request, "turns.html", turns=turns)


def _tools_inventory() -> dict:
    try:
        device = [{"name": t["name"], "about": str(t.get("description", "")).split(". ")[0][:140]}
                  for t in json.loads(settings.tools_manifest.read_text(encoding="utf-8"))]
    except (OSError, ValueError, KeyError, TypeError):
        device = []
    hermes = []
    for package, module in (("voice", "stackchan_voice.tools"), ("robot", "stackchan_robot.tools"),
                            ("apps", "stackchan_apps.tools")):
        try:
            hermes += [{"name": n, "about": spec["description"].split(". ")[0][:140]}
                       for n, spec in _import_tools(package, module).TOOLS.items()]
        except ImportError:  # pragma: no cover - the image ships both packages
            log.warning("tools inventory: %s is not installed", module)
    return {"device": device, "hermes": hermes}


@router.get("/tools", response_class=HTMLResponse, include_in_schema=False)
async def tools_card(request: Request) -> Any:
    return _render(request, "tools.html", **await asyncio.to_thread(_tools_inventory))


@router.get("/avatar", include_in_schema=False)
async def avatar() -> Response:
    """The owner's robot picture from the gitignored data dir, else Dotty's icon."""
    try:
        files = sorted(p for p in settings.avatar_dir.glob("robot.*") if p.suffix in AVATAR_TYPES and p.is_file())
        if files:
            return Response(content=files[0].read_bytes(), media_type=AVATAR_TYPES[files[0].suffix],
                            headers={"Cache-Control": "no-cache"})
    except OSError:
        log.warning("avatar unreadable; using the default icon")
    return Response(content=dash._ICON_SVG, media_type="image/svg+xml", headers={"Cache-Control": "no-cache"})


def _active_tool(now: float) -> str | None:
    """The tool Hermes is running, or None (the tool-use indicator's chip).

    ``HermesVoiceLLM`` (custom-providers/hermes_voice/indicator.py) writes
    ``{"tool": "<name>", "ts": <epoch>}`` to ``STACKCHAN_ACTIVE_TOOL_FILE`` when a tool starts and
    removes it when the reply starts; a file older than ``ACTIVE_TOOL_FRESH_S`` is ignored."""
    try:
        data = json.loads(settings.active_tool_file.read_text(encoding="utf-8"))
        tool, stamp = data["tool"], float(data["ts"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return tool[:60] if isinstance(tool, str) and tool and 0 <= now - stamp <= ACTIVE_TOOL_FRESH_S else None


@router.get("/active-tool", response_class=HTMLResponse, include_in_schema=False)
async def active_tool(request: Request) -> Any:
    return _render(request, "active_tool.html", tool=await asyncio.to_thread(_active_tool, time.time()))
