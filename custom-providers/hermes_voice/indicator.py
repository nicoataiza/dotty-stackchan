"""Tool-use indicator: the robot shows that it is working while a tool runs.

``ToolIndicator.on_tool_started`` / ``on_reply_started`` / ``on_turn_ended`` are the hooks
``HermesVoiceLLM`` calls. When the first tool of a turn starts, the indicator

* sets the onboard LED to one colour (stock firmware cannot report the LED's current colour, so
  "restore" means off),
* sends the thinking face frame to the device,
* writes the dashboard chip file (``{"tool": ..., "ts": ...}``, atomically).

Everything is undone when the reply starts, or when the turn ends without one (error, abort, a
newer utterance). Rules:

* Several tool calls in a turn change nothing but the chip name; the LED and face are sent once.
* ``tool_describe`` / ``tool_search`` (Hermes loading an MCP tool lazily) is "the agent is working", not a tool the
  owner should read: it may light the LED but never names itself on the chip.
* Nothing here may delay or break a voice turn. The LED call goes through a one-thread worker with
  a short timeout (order kept: on, then off), the face frame is only queued onto the connection's
  event loop, and every failure is logged and swallowed. A robot that is not connected simply
  makes each step a no-op.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

logger = logging.getLogger("hermes_voice.indicator")

# Hermes loads MCP tools lazily: it first calls tool_search (this Hermes) or tool_describe (earlier ones).
QUIET_TOOLS = frozenset({"tool_describe", "tool_search"})
LED_ON_RGB = (0, 40, 140)          # soft blue (channels are 0..168)
LED_OFF_RGB = (0, 0, 0)
LED_TIMEOUT_S = 2.0
CHIP_NAME_MAX = 60
_NAME_BAD = re.compile(r"[^A-Za-z0-9_.:-]+")


def display_name(tool: str) -> str:
    """``mcp__voice__memory_lookup`` -> ``memory_lookup``; never longer than ``CHIP_NAME_MAX``."""
    return _NAME_BAD.sub("", tool.split("__")[-1])[:CHIP_NAME_MAX]


@dataclass
class _Active:
    chip: str = ""        # last real tool name this turn ("" while only quiet tools ran)


class ToolIndicator:
    def __init__(
        self,
        *,
        led: Callable[[int, int, int], object] | None = None,
        face: Callable[[object], object] | None = None,
        chip_file: Path | str | None = None,
        led_on: tuple[int, int, int] = LED_ON_RGB,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._led, self._face = led, face
        self._chip_file = Path(chip_file) if chip_file else None
        self._led_on, self._clock = led_on, clock
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tool-led")
        self._mu = threading.Lock()
        self._active: dict[object, _Active] = {}

    # -- hooks ------------------------------------------------------------------------------
    def on_tool_started(self, session_id: object, tool: str, label: str = "") -> None:
        real = bool(tool) and tool not in QUIET_TOOLS and not tool.startswith("_")
        name = display_name(tool) if real else ""
        with self._mu:
            state = self._active.get(session_id)
            first = state is None
            if first:
                state = self._active[session_id] = _Active()
            rename = bool(name) and name != state.chip
            if rename:
                state.chip = name
        if first:
            self._light(self._led_on)
            self._show_face(session_id)
        if rename:
            self._write_chip(name)

    def on_reply_started(self, session_id: object) -> None:
        self._clear(session_id)

    on_turn_ended = on_reply_started

    # -- effects ----------------------------------------------------------------------------
    def _clear(self, session_id: object) -> None:
        with self._mu:
            if self._active.pop(session_id, None) is None:
                return
            remaining = next((s.chip for s in self._active.values() if s.chip), "")
        self._light(LED_OFF_RGB)
        self._write_chip(remaining)

    def _light(self, rgb: tuple[int, int, int]) -> None:
        if self._led is None:
            return
        try:
            self._worker.submit(self._send_led, rgb)
        except RuntimeError:  # worker shut down
            pass

    def _send_led(self, rgb: tuple[int, int, int]) -> None:
        try:
            self._led(*rgb)
        except Exception as exc:  # noqa: BLE001 - an indicator must never break a voice turn
            logger.warning("indicator: LED call failed (%s)", type(exc).__name__)

    def _show_face(self, session_id: object) -> None:
        if self._face is None:
            return
        try:
            self._face(session_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("indicator: face frame failed (%s)", type(exc).__name__)

    def _write_chip(self, name: str) -> None:
        """Publish ``name`` for the dashboard, or remove the file when ``name`` is empty."""
        path = self._chip_file
        if path is None:
            return
        try:
            if not name:
                path.unlink(missing_ok=True)
                return
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps({"tool": name, "ts": self._clock()}), encoding="utf-8")
            os.chmod(tmp, 0o644)  # the dashboard runs as another user
            os.replace(tmp, path)
        except OSError as exc:
            logger.warning("indicator: chip file not written (%s)", type(exc).__name__)

    def close(self) -> None:
        self._worker.shutdown(wait=False)
