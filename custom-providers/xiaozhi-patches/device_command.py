"""DeviceCommand — the single seam for server→firmware MCP tool calls.

Mounted into the xiaozhi container at `core/utils/device_command.py`
(importable as `core.utils.device_command`) so both patch surfaces that
talk MCP to the device — the `/xiaozhi/admin/*` handlers in
`http_server.py` and the chat-pipeline helpers in
`receiveAudioHandle.py` — build and send tool calls through one module.

Before this seam, twelve call sites each hand-rolled the same JSON-RPC
envelope, and every shared defect was twelve defects (2026-06-06
audit): request ids were `int(time.time()*1000) % 0x7FFFFFFF`, so two
calls in the same millisecond collided; and every site fired
`conn.websocket.send()` with no coordination, racing the other senders
on the same ServerConnection (the websockets library does not allow
interleaved sends).

What this module owns:

  * **Monotonic per-connection request ids** — a plain counter stored
    on the conn, so ids are unique for the life of the connection and
    a future reply-correlation layer has something to correlate on.
  * **The MCP envelope** — one place to change the wire shape.
  * **Serialized device-bound sends** — a per-connection asyncio.Lock;
    every send routed through here is mutually exclusive with every
    other send routed through here. (Upstream xiaozhi's own chat-path
    writer does not take this lock — full serialization would mean
    patching upstream send sites; this seam is where that lands when
    it does.)

Reply correlation is deliberately NOT implemented yet: device-side MCP
replies are still fire-and-forget. `call_tool` returns the request id
so a correlation layer can be added behind this interface without
touching the twelve callers again.

State is attached to the conn object (`_dotty_mcp_next_id`,
`_dotty_send_lock`) rather than a side table so it lives and dies with
the connection — no leak across reconnects, no weakref bookkeeping.
All attachment happens on the event-loop thread with no awaits between
check and set, so initialisation cannot race.
"""

import asyncio
import json
import time

_ID_ATTR = "_dotty_mcp_next_id"
_LOCK_ATTR = "_dotty_send_lock"


def next_request_id(conn) -> int:
    """Monotonic JSON-RPC id, unique per connection lifetime."""
    current = getattr(conn, _ID_ATTR, 1)
    setattr(conn, _ID_ATTR, current + 1)
    return current


def mcp_envelope(conn, tool: str, arguments: dict, request_id: int) -> str:
    """Serialize one MCP tools/call frame for `conn`."""
    return json.dumps({
        "session_id": getattr(conn, "session_id", ""),
        "type": "mcp",
        "payload": {
            "jsonrpc": "2.0",
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
            "id": request_id,
        },
    })


def _send_lock(conn) -> asyncio.Lock:
    lock = getattr(conn, _LOCK_ATTR, None)
    if lock is None:
        lock = asyncio.Lock()
        setattr(conn, _LOCK_ATTR, lock)
    return lock


async def send_serialized(conn, message) -> None:
    """Send one frame (str or bytes) on the device WebSocket, mutually
    exclusive with every other send routed through this module."""
    async with _send_lock(conn):
        await conn.websocket.send(message)


# ---------------------------------------------------------------------------
# Allow-list for the generic /xiaozhi/admin/mcp-call route (coverage checks).
#
# Only the ordinary firmware tools that have no dedicated admin route. Never
# reboot/upgrade/image tools. The firmware re-validates ranges from its own
# input schema; the server-side limits below are the safety floor for an
# unattended caller (a reminder shorter than 60 s or a repeating one would
# leave a sticky popup nobody can dismiss).
# ---------------------------------------------------------------------------

MCP_CALL_TOOLS = {
    "self.get_device_status": {},
    "self.robot.get_head_angles": {},
    "self.robot.get_reminders": {},
    "self.audio_speaker.set_volume": {"volume": int},
    "self.screen.set_brightness": {"brightness": int},
    "self.screen.set_theme": {"theme": str},
    "self.robot.set_led_color": {"red": int, "green": int, "blue": int},
    "self.robot.set_led_multi": {"index": int, "red": int, "green": int, "blue": int},
    "self.robot.create_reminder": {"duration_seconds": int, "message": str, "repeat": bool},
    "self.robot.stop_reminder": {"id": int},
    # Nous-Girl firmware (docs/nous-girl-firmware-tools.json): lights and neck. Not advertised by the
    # stock robot; the routes refuse them with 409 there (see is_advertised).
    "self.led.set_color": {"r": int, "g": int, "b": int, "bright": int},
    "self.led.off": {},
    "self.led.auto": {},
    "self.servo.set_angles": {"yaw": int, "pitch": int},
    # Jenny firmware camera-stream.patch: arm/stop the live camera stream (frames go to /mcp/vision/stream).
    "self.camera.stream": {"on": bool, "seconds": int, "end_chat": bool},
    # Jenny firmware wifi-add.patch: add-only; refuses the connected network, a bad SSID/password or a full list.
    "self.wifi.add_network": {"ssid": str, "password": str},
}
# Tools whose call may set "wait": true on the route (the reply is returned). Only where the reply matters.
MCP_CALL_WAIT_TOOLS = frozenset({"self.wifi.add_network"})
WAIT_TIMEOUT_S = 5.0
_MCP_CALL_REQUIRED = {
    "self.audio_speaker.set_volume": ("volume",),
    "self.screen.set_brightness": ("brightness",),
    "self.screen.set_theme": ("theme",),
    "self.robot.stop_reminder": ("id",),
    "self.led.set_color": ("r", "g", "b"),
    "self.servo.set_angles": ("yaw", "pitch"),
    "self.camera.stream": ("on",),
    "self.wifi.add_network": ("ssid", "password"),
}
# Inclusive (low, high) per argument, from the firmware's own input schema. Only the Nous-Girl tools are
# enforced here; the stock tools keep passing out-of-range values through so the device's rejection shows.
_MCP_CALL_RANGES = {
    "self.led.set_color": {"r": (0, 255), "g": (0, 255), "b": (0, 255), "bright": (0, 100)},
    "self.servo.set_angles": {"yaw": (-128, 128), "pitch": (3, 87)},
    "self.camera.stream": {"seconds": (10, 600)},
}
MIN_REMINDER_SECONDS = 60
MAX_REMINDER_MESSAGE = 80


def validate_mcp_call(tool, arguments):
    """Return None if `tool(arguments)` may be sent, else an error string.

    Types are exact (a bool is not an int). Out-of-range values for the
    firmware's own bounds are deliberately passed through so the device's
    rejection can be observed; only the unattended-safety floors are enforced.
    """
    spec = MCP_CALL_TOOLS.get(tool)
    if spec is None:
        return f"tool not allowed: {tool!r}"
    if not isinstance(arguments, dict):
        return "arguments must be an object"
    for key, value in arguments.items():
        want = spec.get(key)
        if want is None:
            return f"unknown argument {key!r} for {tool}"
        if type(value) is not want:
            return f"argument {key!r} must be {want.__name__}"
    for key in _MCP_CALL_REQUIRED.get(tool, ()):
        if key not in arguments:
            return f"argument {key!r} required for {tool}"
    for key, (low, high) in _MCP_CALL_RANGES.get(tool, {}).items():
        if key in arguments and not low <= arguments[key] <= high:
            return f"argument {key!r} must be {low}..{high} for {tool}"
    if tool == "self.robot.create_reminder":
        if arguments.get("duration_seconds", 60) < MIN_REMINDER_SECONDS:
            return f"reminder must be at least {MIN_REMINDER_SECONDS} s"
        if arguments.get("repeat", False):
            return "repeating reminders are not allowed"
        if len(arguments.get("message", "")) > MAX_REMINDER_MESSAGE:
            return "reminder message too long"
    return None


def advertised_tools(conn):
    """Original names of the tools the device listed in its MCP tools/list, or None while unknown (no MCP
    client on the connection, or the list has not fully arrived yet).

    The firmware sends its list in pages (`nextCursor`) and upstream fills `name_mapping` page by page, setting
    `mcp_client.ready` only after the last one. A partial list must count as unknown: on 2026-12-08 a dashboard
    call 3 s after the robot connected got 409 for `self.wifi.add_network`, which was on a page still in flight."""
    client = getattr(conn, "mcp_client", None)
    if getattr(client, "ready", True) is not True:
        return None
    mapping = getattr(client, "name_mapping", None)
    if not isinstance(mapping, dict) or not mapping:
        return None
    return set(mapping.values()) | set(mapping)


def is_advertised(conn, tool: str) -> bool:
    """False only when the device's tool list is known and lacks `tool`. The admin routes use it to answer 409
    instead of "ok" for a command the firmware would only answer with "Unknown tool". While the list is
    unknown the call goes through as before."""
    names = advertised_tools(conn)
    return names is None or tool in names


async def call_tool(conn, tool: str, arguments: dict) -> int:
    """Build + send one MCP tools/call. Returns the request id.

    Fire-and-forget at the protocol level (no reply wait — see module
    docstring), but the send itself is serialized against other
    device-bound sends from this module.
    """
    request_id = next_request_id(conn)
    await send_serialized(conn, mcp_envelope(conn, tool, arguments, request_id))
    return request_id


class NoMcpClient(RuntimeError):
    """The connection has no upstream MCP client, so there is nothing to correlate a reply with."""


async def call_tool_wait(conn, tool: str, arguments: dict, timeout=None) -> dict:
    """Send one MCP tools/call and return the device's reply (the JSON-RPC `result` object).

    Reuses upstream's reply futures (`mcp_client.register_call_result_future`, resolved by `handle_mcp_message`),
    with the id taken from upstream's own counter so it cannot collide with a call it made. Raises
    asyncio.TimeoutError when no reply arrives, NoMcpClient without an MCP client, and whatever upstream sets on
    the future for an MCP error frame. The future is always released. Nothing here logs `arguments`: they may
    carry a password (upstream logs the outgoing frame only at DEBUG).
    """
    client = getattr(conn, "mcp_client", None)
    if client is None:
        raise NoMcpClient("no MCP client on the connection")
    request_id = await client.get_next_id()
    future = asyncio.get_running_loop().create_future()
    await client.register_call_result_future(request_id, future)
    try:
        await send_serialized(conn, mcp_envelope(conn, tool, arguments, request_id))
        return await asyncio.wait_for(future, WAIT_TIMEOUT_S if timeout is None else timeout)
    finally:
        await client.cleanup_call_result(request_id)


# ---------------------------------------------------------------------------
# Ending a listening session.
#
# The xiaozhi protocol has no server→device "listen stop" frame: a `tts stop`
# only takes the firmware from Speaking back to Listening in auto mode, and the
# only `system` command the firmware honours is `reboot`. The one clean way to
# make the device stop listening is the one the no-voice timeout already uses
# (`no_voice_close_connect` → `conn.close()`): close the WebSocket. The
# firmware's OnAudioChannelClosed handler then drops to kDeviceStateIdle, which
# closes the mic and clears the listening pip; the channel reopens lazily on
# the next wake word, head-pet hold, or perception event.
# ---------------------------------------------------------------------------

_ENDING_ATTR = "_dotty_session_ending"

# Time for the firmware to apply an MCP frame sent just before the close (and
# echo its state_changed event) before the socket goes away.
DEFAULT_END_SESSION_GRACE_S = 0.5


async def end_session(conn, *, reason: str = "", grace_s: float = 0.0) -> bool:
    """Close the device's listening session the way the no-voice timeout does.

    Stops any reply in flight (the same abort path a barge-in takes), marks
    the connection so the no-voice timeout cannot start a second close, waits
    ``grace_s`` so an MCP frame sent just before has time to be applied, then
    closes the WebSocket. Returns False when a close is already under way.
    """
    if getattr(conn, _ENDING_ATTR, False) or getattr(conn, "is_exiting", False):
        return False
    setattr(conn, _ENDING_ATTR, True)
    logger = getattr(conn, "logger", None)
    if getattr(conn, "client_is_speaking", False):
        try:
            from core.handle.abortHandle import handleAbortMessage
            await handleAbortMessage(conn)
        except Exception as exc:  # pragma: no cover - logged, close still runs
            _log(logger, "warning", f"end_session abort failed: {exc}")
    # handleAbortMessage clears this; set it after so no_voice_close_connect
    # (which checks it) does not fire its own close during the grace period.
    conn.close_after_chat = True
    if grace_s > 0:
        await asyncio.sleep(grace_s)
    _log(logger, "info", f"ending listening session ({reason or 'requested'})")
    await conn.close(getattr(conn, "websocket", None))
    return True


# A sleeping robot sends no audio, so xiaozhi's inactivity check (no-voice
# time + 60 s) would close its WebSocket; asleep, it never reconnects, and the
# dashboard could no longer wake it as docs/modes.md promises (2026-10-23 A/V
# run, S05). The firmware's privacy gate keeps the mic and wake word off, so
# holding the connection open hears nothing.
SLEEP_KEEPALIVE_INTERVAL_S = 30.0
_KEEPALIVE_ATTR = "_dotty_sleep_keepalive"


def keep_alive_while_asleep(conn, *, interval_s: float = SLEEP_KEEPALIVE_INTERVAL_S):
    """Refresh ``conn.last_activity_time`` while the device reports sleep.

    One task per connection; it ends when the state leaves sleep or the
    connection stops. Must be called from the event loop.
    """
    existing = getattr(conn, _KEEPALIVE_ATTR, None)
    if existing is not None and not existing.done():
        return existing

    async def _run():
        stop = getattr(conn, "stop_event", None)
        while getattr(conn, "current_state", "") == "sleep" and not (stop and stop.is_set()):
            conn.last_activity_time = time.time() * 1000
            await asyncio.sleep(interval_s)

    task = asyncio.get_running_loop().create_task(_run())
    setattr(conn, _KEEPALIVE_ATTR, task)
    return task


def _log(logger, level: str, message: str) -> None:
    if logger is None:
        return
    try:
        getattr(logger.bind(tag=__name__), level)(message)
    except Exception:
        pass
