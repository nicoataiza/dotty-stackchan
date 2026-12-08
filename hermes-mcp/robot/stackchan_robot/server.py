#!/usr/bin/env python3
"""stackchan-robot: stdio MCP server exposing the allow-listed StackChan robot tools to Hermes.

A thin wrapper over ``stackchan_robot.tools.call``; all behaviour lives there. The model sees
``{"ok", "say"}`` only (``data`` stays in the Python API).

Run (Hermes starts it from ``hermes-profile/mcp/robot.yaml``):
  uv run --no-project --quiet --with 'mcp>=1.2,<2' --with requests python server.py
  ... --selftest      offline checks against a loopback fake (needs no ``mcp``)
Env: see hermes-mcp/robot/README.md. ``STACKCHAN_PHOTO_TIMEOUT_S`` (25) budgets the photo tool; others get 5 s.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import os
import sys
from typing import Any, Optional

if __package__ in (None, ""):  # pragma: no cover - run as a script: make the package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stackchan_robot import tools  # noqa: E402


def _budget(tool: str) -> float:
    if tool == "robot_camera":
        return 20.0  # arm (or wake the idle robot: tools.STREAM_WAKE_FIRST_FRAME_S) + the first frame + slack
    if tool != "robot_what_do_you_see":
        return 5.0
    try:
        return max(1.0, float(os.environ.get("STACKCHAN_PHOTO_TIMEOUT_S", "")))
    except ValueError:
        return 25.0


async def _run(tool: str, **args: Any) -> dict[str, Any]:
    res = await asyncio.to_thread(tools.call, tool, args, _budget(tool))
    return {"ok": res["ok"], "say": res["say"]}


def build_server() -> Any:
    """Create the FastMCP app. Imports ``mcp`` lazily so ``--selftest`` works without it."""
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("stackchan-robot")

    @mcp.tool(name="robot_lights", description=tools.TOOLS["robot_lights"]["description"])
    async def robot_lights(color: Optional[str] = None, brightness: Optional[int] = None, off: bool = False) -> dict:
        return await _run("robot_lights", color=color, brightness=brightness, off=off)

    @mcp.tool(name="robot_look", description=tools.TOOLS["robot_look"]["description"])
    async def robot_look(yaw: int, pitch: int) -> dict:
        return await _run("robot_look", yaw=yaw, pitch=pitch)

    @mcp.tool(name="robot_what_do_you_see", description=tools.TOOLS["robot_what_do_you_see"]["description"])
    async def robot_what_do_you_see(question: str) -> dict:
        return await _run("robot_what_do_you_see", question=question)

    @mcp.tool(name="robot_camera", description=tools.TOOLS["robot_camera"]["description"])
    async def robot_camera(on: bool = True, minutes: Optional[int] = None) -> dict:
        return await _run("robot_camera", on=on, minutes=minutes)

    return mcp


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        from stackchan_robot.selftest import selftest

        return selftest()
    build_server().run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
