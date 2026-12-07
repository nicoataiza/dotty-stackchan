"""Read-only facts about the Raspberry Pi host and the Hermes gateway, for the Pi dashboard.

* ``health()``: CPU temperature, fan RPM, decoded ``get_throttled`` flags, RAM and swap. The
  container reads ``/sys`` and ``/proc`` directly (both are the host's); the throttle word needs
  ``vcgencmd`` and a device the container must not have, so a tiny host helper
  (``deploy/pi/pi-health.sh``) writes it to a file this module reads. A missing or stale file means
  ``throttled`` is ``None`` ("n/a"), never a guess.
* ``recent_turns()``: what the robot heard lately, from the tail of Hermes's ``agent.log`` (mounted
  read-only). Hermes logs the user's words, the turn's tool count and its timing, but not the reply.

Every reader tolerates a missing or odd file and returns "unknown" (``None`` / ``[]``): a status page
must never fail because a sensor is absent (Pi without a fan, helper not running, logs rotated).
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

# `vcgencmd get_throttled` bit -> meaning (Raspberry Pi firmware documentation).
_NOW = {0: "under-voltage", 1: "ARM frequency capped", 2: "throttled", 3: "soft temperature limit"}
_SINCE_BOOT = {16: "under-voltage", 17: "ARM frequency capped", 18: "throttled", 19: "soft temperature limit"}
THROTTLE_STALE_S = 120.0
TAIL_BYTES = 512 * 1024


@dataclass(frozen=True)
class HostPaths:
    thermal: Path = Path("/sys/class/thermal/thermal_zone0/temp")
    hwmon: Path = Path("/sys/class/hwmon")
    meminfo: Path = Path("/proc/meminfo")
    throttled: Path = Path("/data/health/throttled")


def decode_throttled(word: int) -> dict:
    """Flags in effect now, flags seen since boot, and the raw word as the firmware prints it."""
    return {
        "raw": f"0x{word:x}",
        "now": [label for bit, label in _NOW.items() if word >> bit & 1],
        "since_boot": [label for bit, label in _SINCE_BOOT.items() if word >> bit & 1],
    }


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _cpu_temp(paths: HostPaths) -> float | None:
    raw = _read(paths.thermal)
    return int(raw) / 1000.0 if raw.lstrip("-").isdigit() else None


def _fan_rpm(paths: HostPaths) -> int | None:
    """First ``fan1_input`` under hwmon; None when the board has no fan sensor (0 is a real reading)."""
    for candidate in sorted(paths.hwmon.glob("hwmon*/fan1_input")):  # a missing dir globs to nothing
        raw = _read(candidate)
        if raw.isdigit():
            return int(raw)
    return None


def _throttled(paths: HostPaths, now: float) -> dict | None:
    try:
        age = now - paths.throttled.stat().st_mtime
    except OSError:
        return None
    match = re.fullmatch(r"(?:throttled=)?(0x[0-9a-fA-F]+)", _read(paths.throttled))
    if age > THROTTLE_STALE_S or not match:
        return None
    return decode_throttled(int(match.group(1), 16))


def _memory(paths: HostPaths) -> tuple[dict | None, dict | None]:
    fields: dict[str, int] = {}
    for line in _read(paths.meminfo).splitlines():
        key, _, rest = line.partition(":")
        if rest.split()[:1] and rest.split()[0].isdigit():
            fields[key] = int(rest.split()[0])  # kB

    def usage(total_key: str, free_key: str) -> dict | None:
        total, free = fields.get(total_key, 0), fields.get(free_key)
        if not total or free is None:
            return None
        used = max(0, total - free)
        return {"used_mb": used // 1024, "total_mb": total // 1024, "pct": round(100 * used / total)}

    return usage("MemTotal", "MemAvailable"), usage("SwapTotal", "SwapFree")


def health(paths: HostPaths | None = None, now: Callable[[], float] = time.time) -> dict:
    """``{cpu_temp_c, fan_rpm, throttled, ram, swap}``; any value may be None when unavailable.
    ``swap`` is ``{used_mb: 0, total_mb: 0, pct: 0}`` for a host with no swap configured."""
    p = paths or HostPaths()
    ram, swap = _memory(p)
    return {
        "cpu_temp_c": _cpu_temp(p),
        "fan_rpm": _fan_rpm(p),
        "throttled": _throttled(p, now()),
        "ram": ram,
        "swap": swap or ({"used_mb": 0, "total_mb": 0, "pct": 0} if ram else None),
    }


# --- recent voice turns ---------------------------------------------------------------------------
_TURN = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ INFO .*conversation turn: "
    r"session=(?P<sid>stackchan-\S+) .* msg=(?P<msg>'.*')\s*$")
_ENDED = re.compile(r"Turn ended: .*tool_turns=(?P<tools>\d+) .*response_len=(?P<chars>\d+) session=(?P<sid>stackchan-\S+)")
_READY = re.compile(r"response ready: platform=api_server chat=(?P<sid>stackchan-\S+) .* time=(?P<secs>[\d.]+)s")
HEARD_MAX = 200


def recent_turns(log_dir: Path | str, limit: int = 15) -> list[dict]:
    """The newest ``limit`` robot turns (``session`` ids start with ``stackchan-``; bench and CLI
    sessions are skipped), newest first: ``{ts, session, heard, tools, seconds, reply_chars}``."""
    path = Path(log_dir) / "agent.log"
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - TAIL_BYTES))
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    turns: list[dict] = []
    open_turn: dict[str, dict] = {}
    for line in text.splitlines():
        if m := _TURN.match(line):
            heard = m["msg"][1:-1].replace("\\'", "'").strip()
            turn = {"ts": m["ts"], "session": m["sid"][-6:], "heard": heard[:HEARD_MAX],
                    "tools": None, "seconds": None, "reply_chars": None}
            turns.append(turn)
            open_turn[m["sid"]] = turn
        elif (m := _ENDED.search(line)) and m["sid"] in open_turn:
            open_turn[m["sid"]].update(tools=int(m["tools"]), reply_chars=int(m["chars"]))
        elif (m := _READY.search(line)) and m["sid"] in open_turn:
            open_turn[m["sid"]]["seconds"] = float(m["secs"])
    return turns[::-1][:limit]
