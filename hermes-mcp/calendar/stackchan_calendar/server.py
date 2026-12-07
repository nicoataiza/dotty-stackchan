#!/usr/bin/env python3
"""stackchan-calendar: stdio MCP server exposing the read-only calendar tools to Hermes.

A thin wrapper over ``stackchan_calendar.tools.call``; all behaviour lives there. With no
``STACKCHAN_CALENDAR_ICS_URLS`` the server registers no tools at all, so the model is never
offered a calendar it cannot read. The model sees ``{"ok", "say"}`` only.

Run (Hermes starts it from ``hermes-profile/mcp/calendar.yaml``):
  uv run --no-project --quiet --with 'mcp>=1.2,<2' --with requests --with icalendar \\
      --with recurring-ical-events python server.py
  ... --selftest      offline checks against a loopback fake (needs no ``mcp``)

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import os
import sys
from typing import Any, Optional

if __package__ in (None, ""):  # pragma: no cover - run as a script: make the package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stackchan_calendar import tools  # noqa: E402


async def _run(tool: str, **args: Any) -> dict[str, Any]:
    res = await asyncio.to_thread(tools.call, tool, args)
    return {"ok": res["ok"], "say": res["say"]}


def build_server() -> Any:
    """Create the FastMCP app. Imports ``mcp`` lazily so ``--selftest`` works without it."""
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("stackchan-calendar")
    if not tools.configured():
        return mcp  # nothing to read: offer nothing

    @mcp.tool(name="calendar_today", description=tools.TOOLS["calendar_today"]["description"])
    async def calendar_today() -> dict:
        return await _run("calendar_today")

    @mcp.tool(name="calendar_upcoming", description=tools.TOOLS["calendar_upcoming"]["description"])
    async def calendar_upcoming(days: Optional[int] = 3) -> dict:
        return await _run("calendar_upcoming", days=days)

    return mcp


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        from stackchan_calendar.selftest import selftest

        return selftest()
    build_server().run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
