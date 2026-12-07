"""Firmware profiles: which device command each robot tool sends, chosen by ``STACKCHAN_FIRMWARE``.

* ``stock`` (default): M5's V1.6.2 firmware, manifest ``docs/stock-firmware-tools.json``.
* ``nous-girl``: nous-girl-stackchan v3.6.7-dj7, manifest ``docs/nous-girl-firmware-tools.json``.

A profile only names device tools and shapes their arguments; ranges, clamping and refusals stay in
``tools.py``. Every ``self.*`` name below must be in that profile's manifest (a unit test checks it), and
sending it through ``/xiaozhi/admin/mcp-call`` also needs it in ``device_command.MCP_CALL_TOOLS``.
An unknown profile name is refused (fail closed) rather than guessed.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable

LED_MAX = 168  # stock: per-channel range of self.robot.set_led_color
MCP_CALL = "/xiaozhi/admin/mcp-call"
HEAD_ROUTE = "/xiaozhi/admin/set-head-angles"
LOOK_SPEED = 150  # stock manifest: "150 is natural"

# A command is (admin path, JSON body).
Command = tuple[str, dict[str, Any]]


def _mcp(tool: str, arguments: dict[str, Any]) -> Command:
    return MCP_CALL, {"tool": tool, "arguments": arguments}


def _stock_led(rgb: tuple[int, int, int], off: bool) -> Command:
    return _mcp("self.robot.set_led_color", dict(zip(("red", "green", "blue"), rgb)))


def _stock_look(yaw: int, pitch: int) -> Command:
    return HEAD_ROUTE, {"yaw": yaw, "pitch": pitch, "speed": LOOK_SPEED}


def _nous_led(rgb: tuple[int, int, int], off: bool) -> Command:
    """``off`` is an explicit "light off"; all-zero otherwise means "stop overriding" (the indicator's restore),
    which hands the lights back to her automatic state colours instead of leaving them black."""
    if off:
        return _mcp("self.led.off", {})
    if rgb == (0, 0, 0):
        return _mcp("self.led.auto", {})
    r, g, b = (round(c * 255 / LED_MAX) for c in rgb)
    return _mcp("self.led.set_color", {"r": r, "g": g, "b": b, "bright": 100})


def _nous_look(yaw: int, pitch: int) -> Command:
    return _mcp("self.servo.set_angles", {"yaw": yaw, "pitch": pitch})


def _nous_camera_stream(on: bool, seconds: int, end_chat: bool) -> Command:
    """Jenny firmware ``camera-stream.patch``: arm (frames go to the Pi's /mcp/vision/stream) or stop. ``end_chat`` on a
    stop (the voice path): she says her line, then the conversation closes; either way she goes to sleep after."""
    if not on:
        return _mcp("self.camera.stream", {"on": False, "end_chat": True} if end_chat else {"on": False})
    return _mcp("self.camera.stream", {"on": True, "seconds": seconds, "end_chat": end_chat})


@dataclass(frozen=True)
class Profile:
    name: str
    manifest: str  # file under docs/ listing the device's tools
    led: Callable[[tuple[int, int, int], bool], Command]
    look: Callable[[int, int], Command]
    photo_tool: str = "self.camera.take_photo"  # sent by the take-photo route; the same on both firmwares
    camera_stream: Callable[[bool, int, bool], Command] | None = None  # None: this firmware cannot stream


PROFILES = {
    "stock": Profile("stock", "stock-firmware-tools.json", _stock_led, _stock_look),
    "nous-girl": Profile("nous-girl", "nous-girl-firmware-tools.json", _nous_led, _nous_look,
                         camera_stream=_nous_camera_stream),
}


class UnknownProfile(ValueError):
    """``STACKCHAN_FIRMWARE`` names no profile."""


def active() -> Profile:
    """The profile for this process; empty or unset means ``stock``."""
    name = os.environ.get("STACKCHAN_FIRMWARE", "").strip().lower()
    if not name or name.startswith("${"):  # unset, or Hermes left the ${VAR} placeholder unexpanded: stock
        name = "stock"
    try:
        return PROFILES[name]
    except KeyError:
        raise UnknownProfile(name) from None
