"""The robot's own health for the Pi dashboard's "Robot health" card (plan 2026-12-07-mdns-mobility, DW-8.3).

The robot sends a status header with its focus-timer poll (firmware robot-status.patch); the voice server keeps the latest
report per device and serves it at ``GET /xiaozhi/admin/robot-status``. ``fetch`` reads that route, ``view`` turns the rows
into display strings. Nothing here trusts the reply's shape: an odd row or value becomes "n/a" and the page never fails.
A robot not heard from for more than ``OFFLINE_AFTER_S`` (or never) is shown as offline, with no stale numbers.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

from typing import Any

import requests

OFFLINE_AFTER_S = 60          # her poll is every 5-12 s; a minute of silence is "offline"
STRONG_DBM, MEDIUM_DBM = -60, -70   # the firmware's own thresholds (wifi_board.cc GetDeviceStatusJson)
NA = "n/a"


def fetch(url: str, headers: dict[str, str], timeout: float = 3.0) -> list[dict] | None:
    """The admin route's device rows, or None when the voice server cannot be asked or answers oddly."""
    if not url:
        return None
    try:
        resp = requests.get(f"{url}/xiaozhi/admin/robot-status", headers=headers, timeout=timeout)
        rows = resp.json().get("devices") if resp.status_code == 200 else None
    except (requests.RequestException, ValueError, AttributeError):
        return None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else None


def _int(value: Any, lo: int, hi: int) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and lo <= value <= hi else None


def size(n: int | None) -> str:
    """Bytes in human units: KB below a megabyte (RAM is scarce, so one decimal), MB above."""
    if n is None:
        return NA
    return f"{n / 1024:.1f} KB" if n < 1024 * 1024 else f"{n / 1048576:.1f} MB"


def signal(dbm: int | None) -> tuple[str, str]:
    """(text, strength) for an RSSI: ``("-58 dBm (strong)", "strong")``; n/a for no reading."""
    if dbm is None:
        return NA, ""
    strength = "strong" if dbm >= STRONG_DBM else ("medium" if dbm >= MEDIUM_DBM else "weak")
    return f"{dbm} dBm ({strength})", strength


def uptime(seconds: int | None) -> str:
    if seconds is None:
        return NA
    h, rem = divmod(seconds, 3600)
    return f"{h}h {rem // 60:02d}m" if h else f"{rem // 60}m {rem % 60:02d}s"


def view(rows: list[dict] | None) -> dict[str, Any]:
    """What the card shows. ``state``: ``unknown`` (the voice server cannot be asked), ``offline`` (no report yet, or the
    newest is older than OFFLINE_AFTER_S) or ``online``. Online carries ``age_s`` and display strings (``fields``);
    ``warn`` marks a weak Wi-Fi signal. Of several devices the freshest report is shown (one robot in practice)."""
    if rows is None:
        return {"state": "unknown", "age_s": None, "fields": {}, "warn": False}
    best = None
    for row in rows:
        age, report = _int(row.get("age_s"), 0, 10**9), row.get("report")
        if age is not None and isinstance(report, dict) and (best is None or age < best[0]):
            best = (age, report)
    if best is None or best[0] > OFFLINE_AFTER_S:
        return {"state": "offline", "age_s": None if best is None else best[0], "fields": {}, "warn": False}
    age, r = best
    gib = 1 << 30
    battery, charging = _int(r.get("battery"), 0, 100), _int(r.get("charging"), 0, 1)
    wifi, strength = signal(_int(r.get("rssi"), -127, -1))
    temp = _int(r.get("temp_c"), -40, 150)
    internal_free, internal_min = _int(r.get("internal_free"), 0, gib), _int(r.get("internal_min"), 0, gib)
    psram = _int(r.get("psram_free"), 0, gib)
    fields = {
        "ram": NA if internal_free is None else f"{size(internal_free)} free" + ("" if internal_min is None else f" (lowest {size(internal_min)})"),
        "psram": NA if psram is None else f"{size(psram)} free",
        "battery": NA if battery is None else f"{battery}%" + (" (charging)" if charging == 1 else ""),
        "wifi": wifi,
        "temp": NA if temp is None else f"{temp} °C",
        "uptime": uptime(_int(r.get("uptime_s"), 0, 2**31 - 1)),
    }
    return {"state": "online", "age_s": age, "fields": fields, "warn": strength == "weak"}
