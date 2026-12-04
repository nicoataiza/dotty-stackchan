#!/usr/bin/env python3
"""stackchan-apps: stdio MCP server exposing the focus-timer tools to Hermes.

A thin wrapper over ``stackchan_apps.tools.call``; the model sees ``{"ok", "say"}`` only. It needs no
network and no secret: just ``STACKCHAN_FOCUS_TIMER_FILE``, the state file the dashboard shares.

Run (Hermes starts it from ``hermes-profile/mcp/apps.yaml``):
  uv run --no-project --quiet --with 'mcp>=1.2,<2' python server.py
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import os
import sys
from typing import Any, Optional

if __package__ in (None, ""):  # pragma: no cover - run as a script: make the package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stackchan_apps import tools  # noqa: E402


async def _run(tool: str, **args: Any) -> dict[str, Any]:
    res = await asyncio.to_thread(tools.call, tool, args)
    return {"ok": res["ok"], "say": res["say"]}


def build_server() -> Any:
    """Create the FastMCP app. ``mcp`` is imported here so the tools stay importable without it."""
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("stackchan-apps")

    @mcp.tool(name="focus_timer_start", description=tools.TOOLS["focus_timer_start"]["description"])
    async def focus_timer_start(minutes: int, label: Optional[str] = None) -> dict:
        return await _run("focus_timer_start", minutes=minutes, label=label)

    @mcp.tool(name="focus_timer_stop", description=tools.TOOLS["focus_timer_stop"]["description"])
    async def focus_timer_stop() -> dict:
        return await _run("focus_timer_stop")

    @mcp.tool(name="focus_timer_status", description=tools.TOOLS["focus_timer_status"]["description"])
    async def focus_timer_status() -> dict:
        return await _run("focus_timer_status")

    @mcp.tool(name="focus_timer_extend", description=tools.TOOLS["focus_timer_extend"]["description"])
    async def focus_timer_extend(minutes: int) -> dict:
        return await _run("focus_timer_extend", minutes=minutes)

    return mcp


def main() -> int:
    build_server().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
