import asyncio
from aiohttp import web
from config.logger import setup_logging
from core.api.ota_handler import OTAHandler
from core.api.vision_handler import VisionHandler
# DOTTY-PATCH: presence of the idle robot (it polls the focus-timer route while it holds no WebSocket).
from core.api.robot_apps import AnkiDeckApi as _AnkiDeckApi
from core.api.robot_apps import FocusWriter as _FocusWriter
from core.api.robot_apps import RobotStatusRegistry as _RobotStatusRegistry
from core.api.robot_apps import SeenRegistry as _SeenRegistry
from core.api.robot_apps import STATUS_HEADER as _STATUS_HEADER
from core.api.robot_apps import device_ok as _dotty_focus_timer_device_ok
from core.api.robot_apps import presence as _presence
# DOTTY-PATCH: shared registry populated by the patched WebSocketServer
# and consumed by the /xiaozhi/admin/inject-text route below. Lets the
# Dotty admin dashboard fire `startToChat` against an active device WS.
from core.portal_bridge import active_connections as _dotty_active_connections
from core.portal_bridge import record_device_state as _dotty_record_device_state
# DOTTY-PATCH: DeviceCommand seam — monotonic MCP request ids + the
# envelope + per-conn serialized sends live in one module shared with
# receiveAudioHandle.py (mounted at core/utils/device_command.py).
from core.utils import device_command as _dotty_device_command

TAG = __name__

# DOTTY-PATCH: pin fire-and-forget tasks so asyncio's weakref doesn't
# GC them mid-flight. Use _spawn() in place of bare asyncio.create_task
# wherever the returned Task isn't kept by the caller.
_BACKGROUND_TASKS: set = set()


def _spawn(coro, *, name: str | None = None):
    t = asyncio.create_task(coro, name=name)
    _BACKGROUND_TASKS.add(t)
    t.add_done_callback(_BACKGROUND_TASKS.discard)
    return t


# DOTTY-PATCH: play-asset path confinement. /xiaozhi/admin/play-asset hands its
# `asset` field straight to ffmpeg (via pydub). Unauthenticated on the LAN, so
# without confinement a caller could point the decoder at any readable file in
# the container (existence-probe via 404-vs-403, exercise libav demuxer CVEs).
# Restrict to known asset roots + an audio-extension allowlist. Default roots:
# the songs mount and the dotty-behaviour assets dir (purr / security tones).
# Override with DOTTY_PLAY_ASSET_ROOTS (os.pathsep-separated absolute paths).
import os as _os_mod

# MIDI is rendered server-side (fluidsynth, as dance mode does); the firmware
# only ever receives Opus frames, so it needs no MIDI support of its own.
_MIDI_EXT = {".mid", ".midi"}
_ASSET_OK_EXT = {".opus", ".ogg", ".wav", ".mp3"} | _MIDI_EXT
_DEFAULT_ASSET_ROOTS = (
    "/opt/xiaozhi-esp32-server/config/assets",
    "/var/lib/dotty-behaviour/assets",
)


def _allowed_asset_roots() -> "list[str]":
    env = _os_mod.environ.get("DOTTY_PLAY_ASSET_ROOTS", "").strip()
    raw = env.split(_os_mod.pathsep) if env else list(_DEFAULT_ASSET_ROOTS)
    return [_os_mod.path.realpath(r) for r in raw if r]


def _resolve_play_asset(asset: str) -> "str | None":
    """Canonicalise `asset` and confirm it sits under an allowed root with an
    allowed audio extension. Returns the real (symlink-resolved) path, or None
    if rejected. realpath collapses `..` and resolves symlinks, so traversal
    and symlink-escape both fail the root check."""
    real = _os_mod.path.realpath(asset)
    if _os_mod.path.splitext(real)[1].lower() not in _ASSET_OK_EXT:
        return None
    for root in _allowed_asset_roots():
        if real == root or real.startswith(root + _os_mod.sep):
            return real
    return None


# DOTTY-PATCH: play-asset `after_turn`. play_song runs as a pi tool call in
# the middle of a voice turn, while that turn's reply is still to be spoken.
# Streaming the song straight away loses it: the turn's own TTS ends with a
# `tts stop`, the firmware leaves its speaking state and drops every song
# frame after that. With after_turn the route accepts the request and the
# song waits for the turn to finish speaking. A barge-in, a dropped
# connection or a turn that never ends drops the song instead.
_AFTER_TURN_POLL_S = 0.1
_AFTER_TURN_MAX_WAIT_S = 120.0
# The speaking flag clears just before the `tts stop` frame goes out; start
# after it, or the stop would land on the song's first frames.
_AFTER_TURN_GRACE_S = 0.5


def _conn_interrupted(conn) -> bool:
    return bool(getattr(conn, "client_abort", False)) or bool(
        getattr(conn, "is_exiting", False)
    )


async def _wait_for_turn_end(conn) -> bool:
    """Wait until `conn` has finished speaking its turn. True means play now;
    False means drop the asset (barge-in, connection closing, a new turn
    already speaking, or the wait timed out)."""
    polls = int(_AFTER_TURN_MAX_WAIT_S / _AFTER_TURN_POLL_S)
    for _ in range(polls):
        if _conn_interrupted(conn):
            return False
        if not getattr(conn, "client_is_speaking", False):
            break
        await asyncio.sleep(_AFTER_TURN_POLL_S)
    else:
        return False
    await asyncio.sleep(_AFTER_TURN_GRACE_S)
    return not (
        _conn_interrupted(conn) or getattr(conn, "client_is_speaking", False)
    )


# DOTTY-PATCH: admin-route authentication. The /xiaozhi/admin/* surface is
# otherwise unauthenticated on the LAN — anyone reaching :8003 can drive the
# robot (inject-text is a prompt-injection vector into the pi agent; set-state,
# take-photo, play-asset, say all fire with no auth). Gate it behind a shared
# secret: when DOTTY_ADMIN_TOKEN is set, every /xiaozhi/admin/* request must
# carry a matching X-Admin-Token header (401 otherwise). When the env var is
# UNSET (or exactly empty) and DOTTY_ADMIN_AUTH_REQUIRED is off, enforcement is off so this stays backward-compatible with deployments
# that haven't provisioned a token yet — turn it on by setting the same secret
# here AND in every caller (bridge, dotty-behaviour, dotty-pi-ext). OTA / WS /
# vision paths are never gated (device-facing / separately authed).
import hmac as _hmac

_ADMIN_PREFIX = "/xiaozhi/admin/"


@web.middleware
async def _dotty_admin_auth_middleware(request, handler):
    raw_token = _os_mod.environ.get("DOTTY_ADMIN_TOKEN")
    token = (raw_token or "").strip()
    if request.path.startswith(_ADMIN_PREFIX) and not token:
        # Fail closed on a misconfigured secret: a whitespace-only value (set, but strips to empty) or any
        # empty value when DOTTY_ADMIN_AUTH_REQUIRED is on (the Pi deploy sets it). A completely unset or
        # exactly-empty token without that flag stays the documented legacy "permissive" mode.
        required = _os_mod.environ.get("DOTTY_ADMIN_AUTH_REQUIRED", "").strip().lower() in ("1", "true", "yes")
        if required or raw_token not in (None, ""):
            return web.json_response({"error": "admin auth misconfigured"}, status=503)
    if token and request.path.startswith(_ADMIN_PREFIX):
        provided = request.headers.get("X-Admin-Token", "").strip()
        # Compare on bytes: compare_digest raises TypeError on a non-ASCII str,
        # so a header with a latin-1 byte (>0x7f) would 500 instead of a clean
        # 401. encode() both sides — also keeps the strip symmetric with the
        # env token above so an incidentally-whitespaced secret still matches.
        if not _hmac.compare_digest(provided.encode("utf-8"), token.encode("utf-8")):
            return web.json_response({"error": "unauthorized"}, status=401)
    return await handler(request)


# DOTTY-PATCH: shared conn resolution for every admin route. Named device
# first, else the first available connection; (None, 503-response) when no
# device is connected. Was copy-pasted into all eight handlers.
def _dotty_resolve_conn(device_id: str):
    if device_id:
        conn = _dotty_active_connections.get(device_id)
    else:
        conn = next(iter(_dotty_active_connections.values()), None)
    if conn is None:
        return None, web.json_response(
            {"error": "no device connected",
             "known": list(_dotty_active_connections)},
            status=503,
        )
    return conn, None


def _dotty_not_advertised(conn, tool: str):
    """409 when the connected device's tool list is known and lacks `tool`, else None. Without this the
    fire-and-forget routes answer ok:true for a command the firmware only answers with "Unknown tool"
    (stock robot told to use a Nous-Girl tool, or the reverse)."""
    if _dotty_device_command.is_advertised(conn, tool):
        return None
    return web.json_response({"error": "tool not advertised by the device", "tool": tool}, status=409)


async def _dotty_mcp_call_wait(conn, tool: str, arguments: dict):
    """The "wait": true half of /xiaozhi/admin/mcp-call (see _dotty_mcp_call). Never logs `arguments`."""
    try:
        result = await _dotty_device_command.call_tool_wait(conn, tool, arguments)
    except asyncio.TimeoutError:
        return web.json_response({"ok": False, "error": "timeout"}, status=504)
    except _dotty_device_command.NoMcpClient:
        return web.json_response({"ok": False, "error": "device has no MCP client", "tool": tool}, status=409)
    except Exception as exc:  # an MCP error frame, or a send that failed: say which kind, never the arguments
        return web.json_response({"ok": False, "error": "device_error", "kind": type(exc).__name__}, status=502)
    return web.json_response({"ok": True, "result": result})


def _dotty_conn_device_id(conn, fallback: str = "") -> str:
    return (getattr(conn, "headers", {}) or {}).get("device-id", "") or fallback


# DOTTY-PATCH: GET /xiaozhi/apps/focus-timer. The robot (idle, no WebSocket) polls this to draw the focus timer on
# her screen and to alert when it ends. READ-ONLY on purpose: it never takes the timer's lock and never writes. This
# process runs as root while the file belongs to the host user (the dashboard and Hermes replace it atomically), so
# any write here would hand them a root-owned file they cannot replace. It reads the file once and settles an
# expired timer in memory only. The record rules mirror hermes-mcp/apps/stackchan_apps/focus_timer.py (_coerce/view);
# tests/test_focus_timer_endpoint.py pins the two together.
import json as _json
import math as _math
import stat as _stat
import time as _time
import unicodedata as _unicodedata

_FOCUS_STATES = ("idle", "running", "stopped", "finished")
_FOCUS_MAX_S = 180 * 60
_FOCUS_LABEL_MAX = 40
_FOCUS_MAX_BYTES = 8192          # a real record is under 400 bytes
_dotty_seen = _SeenRegistry()   # device id -> last focus-timer poll, in memory only (never a file)
_dotty_status = _RobotStatusRegistry()   # device id -> its latest X-HG-Status report (robot_apps.py), in memory only
_FOCUS_IDLE = {"state": "idle", "remaining_s": 0, "duration_s": 0, "rev": 0, "id": 0, "label": "", "finished_ago_s": 0}


def _focus_num(raw: dict, key: str) -> float:
    value = raw.get(key, 0.0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not _math.isfinite(value) or value < 0:
        raise ValueError(key)
    return float(value)


def _focus_label(value) -> str:
    if not isinstance(value, str):
        raise ValueError("label")
    kept = "".join(" " if ch.isspace() else ch for ch in value
                   if ch.isspace() or _unicodedata.category(ch)[0] != "C")
    text = " ".join(kept.split())
    if len(text) > _FOCUS_LABEL_MAX:
        raise ValueError("label")
    return text


def _focus_read(path: str) -> bytes:
    """The file's bytes, only if it is a regular file of sane size. O_NONBLOCK so a FIFO planted at the path cannot
    block the open (and with it the event loop), O_NOFOLLOW so a symlink is refused; fstat on the opened fd (no
    check-then-open race) must say regular file, so a FIFO, directory or device node is refused. OSError/ValueError
    for anything else; the caller answers idle."""
    fd = _os_mod.open(path, _os_mod.O_RDONLY | _os_mod.O_NONBLOCK | _os_mod.O_NOFOLLOW | _os_mod.O_CLOEXEC)
    try:
        if not _stat.S_ISREG(_os_mod.fstat(fd).st_mode):
            raise ValueError("not a regular file")
        raw = _os_mod.read(fd, _FOCUS_MAX_BYTES + 1)
    finally:
        _os_mod.close(fd)
    if len(raw) > _FOCUS_MAX_BYTES:
        raise ValueError("size")
    return raw


def _dotty_focus_timer_view(path: str, now: float) -> dict:
    """The robot-facing picture of the focus-timer file. Missing, unreadable, oversized or odd content is idle
    (never an error: the robot just shows nothing). Only these keys leave the process, whatever else the file holds."""
    try:
        rec = _json.loads(_focus_read(path))
    except (OSError, ValueError):
        return dict(_FOCUS_IDLE)
    try:
        if not isinstance(rec, dict) or rec.get("state") not in _FOCUS_STATES:
            raise ValueError("state")
        state = rec["state"]
        ends_at, finished_at = _focus_num(rec, "ends_at"), _focus_num(rec, "finished_at")
        started_at = _focus_num(rec, "started_at")
        duration, stored_left = int(_focus_num(rec, "duration_s")), _focus_num(rec, "remaining_s")
        rev = int(_focus_num(rec, "rev"))
        label = _focus_label(rec.get("label", ""))
        if state != "idle" and not 0 < duration <= _FOCUS_MAX_S:
            raise ValueError("duration_s")
        if state == "running" and ends_at <= 0:
            raise ValueError("ends_at")
    except (ValueError, OverflowError):
        return dict(_FOCUS_IDLE)
    left, ago = 0.0, 0.0
    if state == "running" and now >= ends_at:        # over, not yet marked by the watcher: settle in memory
        state, finished_at = "finished", ends_at
    if state == "running":
        left = ends_at - now
    elif state == "stopped":
        left = stored_left
    elif state == "finished":
        ago = max(0.0, now - finished_at)
    return {"state": state, "remaining_s": _math.ceil(min(left, _FOCUS_MAX_S)),
            "duration_s": duration if state != "idle" else 0,
            # rev changes on EVERY save (a finished timer is saved 2-3 more times as the watcher claims and records it),
            # so it cannot say "same timer". id can: the start time in epoch seconds, fixed until the next start. The
            # robot keys its alert-once on it. 0 = none (idle, or a record with no start time: the robot ignores it).
            "rev": rev, "id": int(started_at) % 2147483647, "label": label, "finished_ago_s": int(min(ago, 86400))}


# END DOTTY-PATCH


# States whose admin transition also ends the listening session by default.
# Not sleep: a sleeping robot never reconnects, so the dashboard could not wake
# it; the firmware privacy gate already stops voice (2026-10-23 A/V run).
_END_SESSION_STATES = ("idle",)


async def _dotty_set_state_then_maybe_end(conn, state: str, end_session: bool) -> None:
    """Send set_state, then (optionally) close the listening session.

    One task, so the WebSocket close can never overtake the MCP frame; the
    grace period lets the firmware apply it and echo state_changed first.
    """
    await _dotty_device_command.call_tool(
        conn, "self.robot.set_state", {"state": state},
    )
    if end_session:
        # The firmware's state_changed echo may not arrive before the socket
        # closes; remember the requested state for the next connection (#170).
        _dotty_record_device_state(_dotty_conn_device_id(conn), state)
        await _dotty_device_command.end_session(
            conn,
            reason=f"admin set-state {state}",
            grace_s=_dotty_device_command.DEFAULT_END_SESSION_GRACE_S,
        )


def _dotty_make_vision_handler(config: dict):
    """DOTTY-PATCH: the Pi keeps the robot's latest photo in memory (vision_sink.py) instead of
    running upstream's VLM handler. Opt-in via DOTTY_VISION_SINK so other deploys are unchanged."""
    if _os_mod.environ.get("DOTTY_VISION_SINK", "").strip().lower() in ("1", "true", "yes"):
        from core.api.vision_sink import VisionSinkHandler
        return VisionSinkHandler(config)
    return VisionHandler(config)


# DOTTY-PATCH: the robot's focus-timer write path (bearer key, rate limits, FocusTimer; see robot_apps.py).
_dotty_focus_writer = _FocusWriter()
# DOTTY-PATCH: the robot's flashcard deck picker (Settings > Flashcards): list the decks, select one. Personal data, so
# all three routes need the per-device bearer key (see robot_apps.py AnkiDeckApi).
_dotty_anki_api = _AnkiDeckApi()


class SimpleHttpServer:
    def __init__(self, config: dict):
        self.config = config
        self.logger = setup_logging()
        self.ota_handler = OTAHandler(config)
        self.vision_handler = _dotty_make_vision_handler(config)

    # DOTTY-PATCH ------------------------------------------------------------
    async def _dotty_inject_text(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/admin/inject-text

        Body: {"text": "...", "device_id": "<optional>"}

        Routes the text through xiaozhi-server's normal post-ASR pipeline
        for the named (or first available) active device. The device
        will speak/emote/dispatch MCP tools as if the user had said it.
        Fire-and-forget — returns immediately, the chat task runs async.
        """
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON"}, status=400)
        text = (data.get("text") or "").strip()
        device_id = data.get("device_id", "") or ""
        if not text:
            return web.json_response({"error": "text required"}, status=400)
        conn, err = _dotty_resolve_conn(device_id)
        if err is not None:
            return err
        # Lazy import to avoid pulling the chat pipeline at server startup.
        from core.handle.receiveAudioHandle import startToChat
        _spawn(startToChat(conn, text, injected=True), name="inject_text_chat")
        return web.json_response({
            "ok": True,
            "device_id": _dotty_conn_device_id(conn, device_id),
        })

    async def _dotty_list_devices(self, request: "web.Request") -> "web.Response":
        """GET /xiaozhi/admin/devices — list connected device-ids (live WebSocket), plus ``presence``: every device id
        seen either way with ``last_seen_s`` (seconds since its last focus-timer poll, null if never) and ``ws``."""
        ws_ids = list(_dotty_active_connections)
        return web.json_response({"devices": ws_ids, "presence": _presence(_dotty_seen.ages(), ws_ids)})

    async def _dotty_robot_status(self, request: "web.Request") -> "web.Response":
        """GET /xiaozhi/admin/robot-status -- the latest X-HG-Status report of each robot that sent one with its focus-timer
        poll: ``{"devices": [{"device_id", "age_s", "report": {...}}]}`` (robot_apps.py). Empty until one has."""
        return web.json_response({"devices": _dotty_status.snapshot()}, headers={"Cache-Control": "no-store"})

    async def _dotty_abort(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/admin/abort  Body: {"device_id": "<optional>"}

        Stops current TTS, drains queues, sends the device-side stop
        frame — same path xiaozhi-server takes on barge-in. Fire-and-forget.
        """
        try:
            data = await request.json()
        except Exception:
            data = {}
        device_id = (data.get("device_id") or "").strip() if isinstance(data, dict) else ""
        conn, err = _dotty_resolve_conn(device_id)
        if err is not None:
            return err
        from core.handle.abortHandle import handleAbortMessage
        _spawn(handleAbortMessage(conn), name="inject_abort")
        return web.json_response({
            "ok": True,
            "device_id": _dotty_conn_device_id(conn, device_id),
        })

    async def _dotty_set_head_angles(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/admin/set-head-angles
        Body: {"device_id": "<optional>", "yaw": int, "pitch": int, "speed": int}

        Direct MCP self.robot.set_head_angles call against the named
        (or first available) device. Phase 1.6 ambient perception
        consumer (sound-direction head-turn) calls this from the
        bridge.
        """
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON"}, status=400)
        device_id = (data.get("device_id") or "").strip()
        try:
            yaw = int(data.get("yaw", 0))
            pitch = int(data.get("pitch", 0))
            speed = int(data.get("speed", 250))
        except (TypeError, ValueError):
            return web.json_response({"error": "yaw/pitch/speed must be ints"}, status=400)
        conn, err = _dotty_resolve_conn(device_id)
        if err is not None:
            return err
        err = _dotty_not_advertised(conn, "self.robot.set_head_angles")
        if err is not None:
            return err
        _spawn(
            _dotty_device_command.call_tool(
                conn, "self.robot.set_head_angles",
                {"yaw": yaw, "pitch": pitch, "speed": speed},
            ),
            name="set_head_angles_send",
        )
        return web.json_response({
            "ok": True,
            "device_id": _dotty_conn_device_id(conn, device_id),
            "yaw": yaw, "pitch": pitch, "speed": speed,
        })

    async def _dotty_set_state(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/admin/set-state
        Body: {"device_id": "<optional>", "state": "<idle|talk|story_time|security|sleep|dance>"}

        Direct MCP self.robot.set_state call. Phase 4 — voice phrases and the
        dashboard route through here (and through the bridge) so the state pip
        and idle profile flip without a daemon restart.

        `idle` and `sleep` also end the listening session (optional
        `"end_session": false` opts out). StateManager changes the state arc,
        but xiaozhi's own device state stays LISTENING with the mic open until
        the WebSocket closes — previously that meant until the 120 s no-voice
        timeout, answering room audio in the meantime.
        """
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON"}, status=400)
        device_id = (data.get("device_id") or "").strip()
        state = (data.get("state") or "").strip()
        if state not in ("idle", "talk", "story_time", "security", "sleep", "dance"):
            return web.json_response({"error": f"unknown state: {state!r}"}, status=400)
        end_session = data.get("end_session", state in _END_SESSION_STATES)
        if not isinstance(end_session, bool):
            return web.json_response({"error": "end_session must be a bool"}, status=400)
        conn, err = _dotty_resolve_conn(device_id)
        if err is not None:
            return err
        # Publish intent before spawning the MCP send. A finishing dance uses
        # this synchronous value to avoid restoring IDLE over an admin state
        # change while the firmware state_changed echo is still in flight.
        conn._dotty_desired_state = state
        _spawn(
            _dotty_set_state_then_maybe_end(conn, state, end_session),
            name="set_state_send",
        )
        return web.json_response({
            "ok": True,
            "device_id": _dotty_conn_device_id(conn, device_id),
            "state": state,
            "end_session": end_session,
        })

    async def _dotty_end_session(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/admin/end-session  Body: {"device_id": "<optional>"}

        Ends the device's listening session without changing its State: stops
        any reply in flight and closes the WebSocket exactly as the no-voice
        timeout does, so the firmware drops to idle with the mic closed.
        Fire-and-forget.
        """
        try:
            data = await request.json()
        except Exception:
            data = {}
        device_id = (data.get("device_id") or "").strip() if isinstance(data, dict) else ""
        conn, err = _dotty_resolve_conn(device_id)
        if err is not None:
            return err
        _spawn(
            _dotty_device_command.end_session(conn, reason="admin end-session"),
            name="end_session",
        )
        return web.json_response({
            "ok": True,
            "device_id": _dotty_conn_device_id(conn, device_id),
        })

    async def _dotty_set_toggle(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/admin/set-toggle
        Body: {"device_id": "<optional>", "name": "<kid_mode|smart_mode>", "enabled": bool}

        Direct MCP self.robot.set_toggle call. Phase 4 — toggles compose with
        State; this endpoint flips them without disturbing the active state.
        """
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON"}, status=400)
        device_id = (data.get("device_id") or "").strip()
        name = (data.get("name") or "").strip()
        if name not in ("kid_mode", "smart_mode"):
            return web.json_response({"error": f"unknown toggle: {name!r}"}, status=400)
        enabled = bool(data.get("enabled"))
        conn, err = _dotty_resolve_conn(device_id)
        if err is not None:
            return err
        _spawn(
            _dotty_device_command.call_tool(
                conn, "self.robot.set_toggle", {"name": name, "enabled": enabled},
            ),
            name="set_toggle_send",
        )
        return web.json_response({
            "ok": True,
            "device_id": _dotty_conn_device_id(conn, device_id),
            "name": name, "enabled": enabled,
        })

    async def _dotty_set_face_identified(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/admin/set-face-identified
        Body: {"device_id": "<optional>"}

        Direct MCP self.robot.set_face_identified call. The bridge fires this
        after a successful room-view VLM identification so the firmware lights
        the right-ring face pixel green for ~4 seconds. No-op on the firmware
        side if no face is currently detected.
        """
        try:
            data = await request.json()
        except Exception:
            data = {}
        device_id = (data.get("device_id") or "").strip()
        conn, err = _dotty_resolve_conn(device_id)
        if err is not None:
            return err
        _spawn(
            _dotty_device_command.call_tool(
                conn, "self.robot.set_face_identified", {},
            ),
            name="set_face_identified_send",
        )
        return web.json_response({
            "ok": True,
            "device_id": _dotty_conn_device_id(conn, device_id),
        })

    async def _dotty_take_photo(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/admin/take-photo
        Body: {"device_id": "<optional>", "question": str}

        Direct MCP self.camera.take_photo call. The firmware grabs a JPEG
        and POSTs it to the bridge's /api/vision/explain, which runs the
        VLM and caches the description. Used by bridge/security_watch.py
        to drive the security-state photo cycle (every 20 s) — same MCP
        tool the voice "what do you see?" path already uses, just routed
        through an admin endpoint instead of the chat pipeline.
        """
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON"}, status=400)
        device_id = (data.get("device_id") or "").strip()
        question = (data.get("question") or "").strip()
        if not question:
            return web.json_response({"error": "question required"}, status=400)
        conn, err = _dotty_resolve_conn(device_id)
        if err is not None:
            return err
        _spawn(
            _dotty_device_command.call_tool(
                conn, "self.camera.take_photo", {"question": question},
            ),
            name="take_photo_send",
        )
        return web.json_response({
            "ok": True,
            "device_id": _dotty_conn_device_id(conn, device_id),
            "question": question,
        })

    async def _dotty_mcp_call(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/admin/mcp-call
        Body: {"device_id": "<optional>", "tool": "self.x.y", "arguments": {...}, "wait": <optional bool>}

        Allow-listed firmware MCP tools that have no dedicated admin route
        (device status, volume, brightness, theme, LEDs, reminders). Fire and
        forget like the other routes: the response carries `request_id` and
        `session_id`, and the device's reply is logged by xiaozhi's MCP
        handler as an `id`-matched result frame that scripts/dotty_mcp_check.py
        reads back. See device_command.MCP_CALL_TOOLS for the allow-list.

        With "wait": true (only tools in device_command.MCP_CALL_WAIT_TOOLS) the route returns the device's reply:
        200 {"ok": true, "result": <JSON-RPC result>}; 504 {"ok": false, "error": "timeout"} after
        device_command.WAIT_TIMEOUT_S; 404 when no device is connected; 409 when the device does not advertise the
        tool (or has no MCP client); 502 when the device answers with an MCP error. `arguments` are never logged.
        """
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON"}, status=400)
        tool = data.get("tool")
        arguments = data.get("arguments", {})
        problem = _dotty_device_command.validate_mcp_call(tool, arguments)
        if problem:
            return web.json_response({"error": problem}, status=400)
        wait = data.get("wait", False)
        if wait is not False and (wait is not True or tool not in _dotty_device_command.MCP_CALL_WAIT_TOOLS):
            return web.json_response({"error": f"wait is not allowed for {tool}"}, status=400)
        device_id = (data.get("device_id") or "").strip()
        conn, err = _dotty_resolve_conn(device_id)
        if err is not None:
            if wait:
                return web.json_response({"ok": False, "error": "no device connected"}, status=404)
            return err
        err = _dotty_not_advertised(conn, tool)
        if err is not None:
            return err
        if wait:
            return await _dotty_mcp_call_wait(conn, tool, arguments)
        request_id = await _dotty_device_command.call_tool(conn, tool, arguments)
        return web.json_response({
            "ok": True,
            "device_id": _dotty_conn_device_id(conn, device_id),
            "tool": tool,
            "request_id": request_id,
            "session_id": getattr(conn, "session_id", ""),
        })

    async def _dotty_list_songs(self, request: "web.Request") -> "web.Response":
        """GET /xiaozhi/admin/songs — list audio files mounted at
        /opt/xiaozhi-esp32-server/config/assets/songs/.

        Files are sorted by name; only canonical audio extensions are
        returned (opus, ogg, wav, mp3) so junk files in the mount don't
        leak through. Used by the dashboard to populate its song picker.
        """
        import os as _os
        base = "/opt/xiaozhi-esp32-server/config/assets/songs"
        try:
            names = sorted(_os.listdir(base))
        except OSError as exc:
            return web.json_response({"error": str(exc), "base": base}, status=500)
        # Same set play-asset accepts. MIDI used to be filtered out here, so
        # the dashboard and play_song listed only purr.opus while the songs
        # dir held six .mid tunes.
        files = [n for n in names if _os.path.splitext(n)[1].lower() in _ASSET_OK_EXT]
        return web.json_response({"base": base, "files": files})

    async def _dotty_play_asset(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/admin/play-asset
        Body: {"device_id": "<optional>", "asset": "/abs/path/to/file",
               "after_turn": <optional bool>}

        Decodes the named audio asset (WAV, Opus, MP3, etc.) and streams
        it to the device as Opus 60 ms frames using the same push path as
        dance/singing mode.  Returns 200 immediately; playback is
        fire-and-forget.  Respects conn.client_abort for barge-in.

        Mid-turn, a plain request is refused (409). With after_turn (the
        play_song voice tool) it is accepted and plays once the turn has
        finished speaking; the response then carries "after_turn": true.
        """
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON"}, status=400)
        asset_path = (data.get("asset") or "").strip()
        device_id = (data.get("device_id") or "").strip()
        if not asset_path:
            return web.json_response({"error": "asset required"}, status=400)
        import os as _os
        # DOTTY-PATCH: confine to allowed asset roots + audio extensions before
        # the path ever reaches ffmpeg (see _resolve_play_asset above).
        real_path = _resolve_play_asset(asset_path)
        if real_path is None:
            return web.json_response(
                {"error": "asset not permitted", "asset": asset_path}, status=403
            )
        asset_path = real_path
        if not _os.path.exists(asset_path):
            return web.json_response(
                {"error": f"asset not found: {asset_path}"}, status=404
            )
        conn, err = _dotty_resolve_conn(device_id)
        if err is not None:
            return err
        resolved_id = _dotty_conn_device_id(conn, device_id)

        # DOTTY-PATCH: don't clobber a live chat turn. play-asset is timer-driven
        # on the first available device, so a purr/song landing mid-conversation
        # would reset client_abort/client_is_speaking (below) and mark the device
        # idle in its finally block while chat TTS is still streaming — cancelling
        # the user's barge-in and corrupting the turn. Refuse instead; a dropped
        # ambient asset is the correct outcome here.
        mid_turn = getattr(conn, "client_is_speaking", False) and not getattr(
            conn, "client_abort", False
        )
        wait_for_turn = mid_turn and data.get("after_turn") is True
        if mid_turn and not wait_for_turn:
            return web.json_response(
                {"error": "device busy (mid-turn)", "device_id": resolved_id},
                status=409,
            )

        async def _dispatch() -> None:
            import json as _json
            import numpy as _np
            from math import gcd as _gcd
            from scipy import signal as _sp_sig
            from pydub import AudioSegment as _AS
            from core.utils import opus_encoder_utils as _oeu

            def _decode() -> list:
                ext = _os.path.splitext(asset_path)[1].lower().lstrip(".")
                fmt = {"opus": "ogg", "ogg": "ogg", "wav": "wav", "mp3": "mp3"}.get(ext)
                kw: dict = {"parameters": ["-nostdin"]}
                if fmt:
                    kw["format"] = fmt
                audio = _AS.from_file(asset_path, **kw).set_channels(1).set_sample_width(2)
                src_rate = audio.frame_rate
                pcm = _np.frombuffer(audio.raw_data, dtype=_np.int16)
                tgt = conn.sample_rate
                if src_rate != tgt:
                    g = _gcd(src_rate, tgt)
                    pcm = _sp_sig.resample_poly(
                        pcm.astype(_np.float32), tgt // g, src_rate // g
                    )
                    pcm = _np.clip(pcm, -32768, 32767).astype(_np.int16)
                enc = _oeu.OpusEncoderUtils(
                    sample_rate=tgt, channels=1, frame_size_ms=60
                )
                fsz = int(tgt * 60 / 1000) * 2
                raw = pcm.tobytes()
                pkts: list = []

                def _collect(b: bytes) -> None:
                    if b:
                        pkts.append(b)

                for i in range(0, len(raw), fsz):
                    chunk = raw[i: i + fsz]
                    if len(chunk) < fsz:
                        chunk += b"\x00" * (fsz - len(chunk))
                    enc.encode_pcm_to_opus_stream(
                        chunk,
                        end_of_stream=(i + fsz >= len(raw)),
                        callback=_collect,
                    )
                enc.close()
                return pkts

            try:
                if _os.path.splitext(asset_path)[1].lower() in _MIDI_EXT:
                    # ffmpeg cannot decode MIDI; reuse dance mode's
                    # fluidsynth renderer (cached by path + mtime + rate).
                    from core.handle.receiveAudioHandle import _encode_midi_to_opus
                    pkts = await _encode_midi_to_opus(asset_path, conn.sample_rate)
                else:
                    pkts = await asyncio.get_running_loop().run_in_executor(None, _decode)
            except Exception as exc:
                self.logger.bind(tag=TAG).warning(
                    f"play-asset decode failed {asset_path!r}: {exc}"
                )
                return

            if wait_for_turn and not await _wait_for_turn_end(conn):
                self.logger.bind(tag=TAG).info(
                    f"play-asset dropped: turn did not end cleanly "
                    f"device={resolved_id} asset={_os.path.basename(asset_path)}"
                )
                return

            conn.client_abort = False
            conn.client_is_speaking = True
            sent = 0
            # DOTTY-PATCH: frame sends routed through the DeviceCommand
            # per-conn send lock so a concurrent admin MCP call (e.g. a
            # sound-turner head-turn) can't interleave mid-frame.
            _send = _dotty_device_command.send_serialized
            try:
                await _send(conn, _json.dumps({
                    "type": "tts",
                    "state": "sentence_start",
                    "text": "",
                    "session_id": conn.session_id,
                }))
                for pkt in pkts:
                    if conn.client_abort or getattr(conn, "is_exiting", False):
                        self.logger.bind(tag=TAG).info(
                            f"play-asset aborted after {sent}/{len(pkts)} packets"
                        )
                        break
                    await _send(conn, pkt)
                    sent += 1
                    await asyncio.sleep(0.06)
            except Exception as exc:
                self.logger.bind(tag=TAG).warning(f"play-asset stream error: {exc}")
            finally:
                conn.client_is_speaking = False
                try:
                    await _send(conn, _json.dumps({
                        "type": "tts",
                        "state": "stop",
                        "session_id": conn.session_id,
                    }))
                except Exception:
                    pass
                self.logger.bind(tag=TAG).info(
                    f"play-asset complete device={resolved_id} "
                    f"asset={_os.path.basename(asset_path)} "
                    f"sent={sent}/{len(pkts)}"
                )

        _spawn(_dispatch(), name="play_asset_dispatch")
        body = {"ok": True, "device_id": resolved_id, "asset": asset_path}
        if wait_for_turn:
            body["after_turn"] = True
        return web.json_response(body)

    async def _dotty_say(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/admin/say
        Body: {"text": "...", "device_id": "<optional>"}

        Speaks `text` verbatim on the device by pushing it onto the
        device's existing TTS text queue — the same queue the LLM
        chat-path uses for tool-call responses. Bypasses ASR + LLM
        entirely; nothing is appended to dialogue history. Used by
        Layer 6 ProactiveGreeter so a server-generated greeting plays
        as Dotty's speech instead of being treated as fake user input.

        Implementation note: the obvious-looking `conn.tts.to_tts(text)`
        path doesn't work — its `asyncio.run(text_to_speak(...))` wrapper
        misbehaves with providers (e.g. EdgeTTS) whose `text_to_speak`
        is structured to spawn a background task and return None
        synchronously. Each retry erroring on the return value still
        leaves the side-effect tasks running, producing 3-5× duplicate
        playback. `tts_one_sentence` is the canonical "say this" API
        that goes through the same priority threads chat turns use.
        """
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON"}, status=400)
        text = (data.get("text") or "").strip()
        device_id = (data.get("device_id") or "").strip()
        if not text:
            return web.json_response({"error": "text required"}, status=400)
        conn, err = _dotty_resolve_conn(device_id)
        if err is not None:
            return err
        if not getattr(conn, "tts", None):
            return web.json_response(
                {"error": "device has no tts provider"}, status=503,
            )
        resolved_id = _dotty_conn_device_id(conn, device_id)

        # Lazy imports — keep module load cheap and the dependency on
        # xiaozhi-server's TTS DTO module local to this handler.
        import uuid as _uuid
        from core.providers.tts.dto.dto import (
            ContentType as _ContentType,
            SentenceType as _SentenceType,
            TTSMessageDTO as _TTSMessageDTO,
        )

        sentence_id = _uuid.uuid4().hex
        server_push_ids = getattr(conn, "_dotty_server_push_sentence_ids", None)
        if server_push_ids is None:
            server_push_ids = set()
            conn._dotty_server_push_sentence_ids = server_push_ids

        def _enqueue() -> None:
            try:
                # Stamp the connection so an idle device treats this as its
                # active utterance. Explicitly register this ID as a server
                # push so the patched TTS consumer accepts it independently
                # if a concurrent chat replaces conn.sentence_id (#104).
                server_push_ids.add(sentence_id)
                #
                # Frame the utterance with FIRST/MIDDLE/LAST: FIRST inits
                # consumer state, MIDDLE carries the text into the
                # buffer, LAST triggers `_process_remaining_text_stream`
                # which is the actual flush. Skipping LAST is the bug
                # that left "this should play once." stuck in the buffer
                # behind a mid-string comma.
                #
                # Clear a stale abort first: upstream's TTS thread drops
                # every message while client_abort is set, and nothing
                # resets it until the next chat turn, so a greeting after
                # an abort (face_lost_aborter, a dashboard stop) was lost.
                # play-asset does the same; the aborted turn's leftover
                # text is still discarded by the sentence_id swap.
                conn.client_abort = False
                conn.sentence_id = sentence_id
                for st, body in (
                    (_SentenceType.FIRST, ""),
                    (_SentenceType.MIDDLE, text),
                    (_SentenceType.LAST, ""),
                ):
                    conn.tts.tts_text_queue.put(_TTSMessageDTO(
                        sentence_id=sentence_id,
                        sentence_type=st,
                        content_type=_ContentType.TEXT,
                        content_detail=body,
                    ))
            except Exception as exc:
                self.logger.bind(tag=TAG).warning(
                    f"say enqueue failed text={text[:60]!r}: {exc}"
                )

        # The puts are sync on a thread-safe queue, but we hop a thread
        # so the aiohttp loop never blocks on producer-side contention.
        await asyncio.to_thread(_enqueue)
        # Consumers need the marker through text synthesis, audio queuing and
        # sendAudioMessage's stale-sentence check (both patched at image build
        # by scripts/patch-tts-server-push.py), but not forever. Expiry bounds per-connection state without risking
        # eviction of an active push during a short burst.
        asyncio.get_running_loop().call_later(
            120.0, server_push_ids.discard, sentence_id,
        )
        self.logger.bind(tag=TAG).info(
            f"say queued device={resolved_id} sid={sentence_id[:8]} "
            f"text={text[:60]!r}"
        )
        return web.json_response({
            "ok": True, "device_id": resolved_id, "sentence_id": sentence_id,
        })
    async def _dotty_focus_timer(self, request: "web.Request") -> "web.Response":
        """GET /xiaozhi/apps/focus-timer -- see _dotty_focus_timer_view. Read-only, cheap, never an error for a
        bad or missing file (idle). Needs a well-formed Device-Id header (and the allowlist if configured)."""
        status, why = _dotty_focus_timer_device_ok(
            request.headers, (self.config.get("server") or {}).get("auth"))
        if status != 200:
            return web.json_response({"error": why}, status=status, headers={"Cache-Control": "no-store"})
        _dotty_seen.note(request.headers["Device-Id"].strip())
        _dotty_status.offer(request.headers["Device-Id"].strip(), request.headers.getall(_STATUS_HEADER, []))
        path = _os_mod.environ.get("STACKCHAN_FOCUS_TIMER_FILE", "").strip()
        # off the event loop: a slow or odd filesystem must never stall the voice server
        body = await asyncio.to_thread(_dotty_focus_timer_view, path, _time.time()) if path else dict(_FOCUS_IDLE)
        wake = getattr(getattr(self, "vision_handler", None), "wake_fields", None)
        if wake is not None:                 # DOTTY-PATCH: a pending live-camera wake request (vision_sink.py)
            extra = await asyncio.to_thread(wake)
            if isinstance(extra, dict):
                body.update(extra)
        return web.json_response(body, headers={"Cache-Control": "no-store"})

    async def _dotty_focus_timer_write(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/apps/focus-timer -- the robot's Settings page starts / stops the shared focus timer. Device-Id
        plus ``Authorization: Bearer <key>`` (robot_apps.py); the reply is the same picture as the GET."""
        status, why = _dotty_focus_timer_device_ok(
            request.headers, (self.config.get("server") or {}).get("auth"))
        if status != 200:
            return web.json_response({"error": why}, status=status, headers={"Cache-Control": "no-store"})
        path = _os_mod.environ.get("STACKCHAN_FOCUS_TIMER_FILE", "").strip()
        return await _dotty_focus_writer.handle(request, request.headers["Device-Id"].strip(), path, _dotty_focus_timer_view)

    async def _dotty_anki_decks(self, request: "web.Request") -> "web.Response":
        """GET /xiaozhi/apps/anki-decks -- the deck snapshot and the selected deck for the robot's Settings page."""
        status, why = _dotty_focus_timer_device_ok(
            request.headers, (self.config.get("server") or {}).get("auth"))
        if status != 200:
            return web.json_response({"error": why}, status=status, headers={"Cache-Control": "no-store"})
        path = _os_mod.environ.get("STACKCHAN_ANKI_STUDY_FILE", "").strip()
        return await _dotty_anki_api.handle_list(request, request.headers["Device-Id"].strip(), path)

    async def _dotty_anki_deck(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/apps/anki-deck -- the robot picks the deck Jenny studies (or clears the pick)."""
        status, why = _dotty_focus_timer_device_ok(
            request.headers, (self.config.get("server") or {}).get("auth"))
        if status != 200:
            return web.json_response({"error": why}, status=status, headers={"Cache-Control": "no-store"})
        path = _os_mod.environ.get("STACKCHAN_ANKI_STUDY_FILE", "").strip()
        return await _dotty_anki_api.handle_select(request, request.headers["Device-Id"].strip(), path)

    async def _dotty_anki_sync(self, request: "web.Request") -> "web.Response":
        """POST /xiaozhi/apps/anki-sync -- the robot's Sync button asks the Anki server (through the state file) to sync."""
        status, why = _dotty_focus_timer_device_ok(
            request.headers, (self.config.get("server") or {}).get("auth"))
        if status != 200:
            return web.json_response({"error": why}, status=status, headers={"Cache-Control": "no-store"})
        path = _os_mod.environ.get("STACKCHAN_ANKI_STUDY_FILE", "").strip()
        return await _dotty_anki_api.handle_sync(request, request.headers["Device-Id"].strip(), path)

    # END DOTTY-PATCH --------------------------------------------------------

    async def start(self):
        try:
            server_config = self.config["server"]
            read_config_from_api = self.config.get("read_config_from_api", False)
            host = server_config.get("ip", "0.0.0.0")
            port = int(server_config.get("http_port", 8003))

            if port:
                # DOTTY-PATCH: gate /xiaozhi/admin/* behind X-Admin-Token when
                # DOTTY_ADMIN_TOKEN is set (no-op when unset).
                app = web.Application(
                    middlewares=[_dotty_admin_auth_middleware]
                )

                if not read_config_from_api:
                    app.add_routes(
                        [
                            web.get("/xiaozhi/ota/", self.ota_handler.handle_get),
                            web.post("/xiaozhi/ota/", self.ota_handler.handle_post),
                            web.options(
                                "/xiaozhi/ota/", self.ota_handler.handle_options
                            ),
                            web.get(
                                "/xiaozhi/ota/download/{filename}",
                                self.ota_handler.handle_download,
                            ),
                            web.options(
                                "/xiaozhi/ota/download/{filename}",
                                self.ota_handler.handle_options,
                            ),
                        ]
                    )
                app.add_routes(
                    [
                        web.get("/mcp/vision/explain", self.vision_handler.handle_get),
                        web.post(
                            "/mcp/vision/explain", self.vision_handler.handle_post
                        ),
                        web.options(
                            "/mcp/vision/explain", self.vision_handler.handle_options
                        ),
                        # DOTTY-PATCH: admin routes for dashboard text injection.
                        web.post(
                            "/xiaozhi/admin/inject-text", self._dotty_inject_text
                        ),
                        web.get(
                            "/xiaozhi/admin/devices", self._dotty_list_devices
                        ),
                        web.get(
                            "/xiaozhi/admin/robot-status", self._dotty_robot_status
                        ),
                        web.post(
                            "/xiaozhi/admin/abort", self._dotty_abort
                        ),
                        web.post(
                            "/xiaozhi/admin/set-head-angles",
                            self._dotty_set_head_angles,
                        ),
                        web.post(
                            "/xiaozhi/admin/set-state",
                            self._dotty_set_state,
                        ),
                        web.post(
                            "/xiaozhi/admin/end-session",
                            self._dotty_end_session,
                        ),
                        web.post(
                            "/xiaozhi/admin/set-toggle",
                            self._dotty_set_toggle,
                        ),
                        web.post(
                            "/xiaozhi/admin/set-face-identified",
                            self._dotty_set_face_identified,
                        ),
                        web.post(
                            "/xiaozhi/admin/take-photo",
                            self._dotty_take_photo,
                        ),
                        web.post(
                            "/xiaozhi/admin/play-asset",
                            self._dotty_play_asset,
                        ),
                        web.post(
                            "/xiaozhi/admin/mcp-call", self._dotty_mcp_call
                        ),
                        web.get(
                            "/xiaozhi/admin/songs",
                            self._dotty_list_songs,
                        ),
                        web.post(
                            "/xiaozhi/admin/say",
                            self._dotty_say,
                        ),
                        # DOTTY-PATCH: robot-facing, read-only (Device-Id header, no admin token).
                        web.get(
                            "/xiaozhi/apps/focus-timer",
                            self._dotty_focus_timer,
                        ),
                        # DOTTY-PATCH: robot-facing write (Device-Id + per-device bearer key; no admin token).
                        web.post(
                            "/xiaozhi/apps/focus-timer",
                            self._dotty_focus_timer_write,
                        ),
                        # DOTTY-PATCH: the flashcard deck picker (Device-Id + per-device bearer key on both).
                        web.get(
                            "/xiaozhi/apps/anki-decks",
                            self._dotty_anki_decks,
                        ),
                        web.post(
                            "/xiaozhi/apps/anki-deck",
                            self._dotty_anki_deck,
                        ),
                        web.post(
                            "/xiaozhi/apps/anki-sync",
                            self._dotty_anki_sync,
                        ),
                    ]
                )

                if hasattr(self.vision_handler, "handle_latest"):
                    # DOTTY-PATCH: loopback-only read side of the photo sink (see vision_sink.py).
                    app.add_routes([web.get("/mcp/vision/latest", self.vision_handler.handle_latest)])
                if hasattr(self.vision_handler, "handle_stream_post"):
                    # DOTTY-PATCH: the robot's live camera stream (upload: device token; reads: loopback only).
                    vh = self.vision_handler
                    app.add_routes([
                        web.post("/mcp/vision/stream", vh.handle_stream_post),
                        web.get("/mcp/vision/stream/latest", vh.handle_stream_latest),
                        web.get("/mcp/vision/stream/status", vh.handle_stream_status),
                        web.post("/mcp/vision/stream/stop", vh.handle_stream_stop),
                        web.post("/mcp/vision/stream/wake", vh.handle_stream_wake),
                        web.post("/mcp/vision/stream/head", vh.handle_stream_head),
                    ])

                runner = web.AppRunner(app)
                await runner.setup()
                site = web.TCPSite(runner, host, port)
                await site.start()

                # DOTTY-PATCH: the encrypted camera upload (vision_sink.py). Its own port and app, holding ONLY the
                # upload route: the robot trusts exactly this certificate, and her stream key never travels in plain.
                tls_ctx = getattr(self.vision_handler, "stream_tls_context", None)
                tls_ctx = tls_ctx() if callable(tls_ctx) else None
                if tls_ctx is not None:
                    STREAM_TLS_PORT = getattr(self.vision_handler, "stream_tls_port", 8443)
                    tls_app = web.Application()
                    tls_app.add_routes([web.post("/mcp/vision/stream", self.vision_handler.handle_stream_post)])
                    tls_runner = web.AppRunner(tls_app)
                    await tls_runner.setup()
                    await web.TCPSite(tls_runner, host, STREAM_TLS_PORT, ssl_context=tls_ctx).start()
                    self.logger.bind(tag=TAG).info(f"camera stream: encrypted upload on port {STREAM_TLS_PORT}")
                elif hasattr(self.vision_handler, "handle_stream_post"):
                    self.logger.bind(tag=TAG).warning(
                        "camera stream: no TLS certificate (deploy/pi/stream-tls.sh), so the robot cannot stream")

                while True:
                    await asyncio.sleep(3600)
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"HTTP服务器启动失败: {e}")
            import traceback
            self.logger.bind(tag=TAG).error(f"错误堆栈: {traceback.format_exc()}")
            raise
