#!/usr/bin/env python3
"""stackchan-voice: stdio MCP server exposing the seven StackChan voice tools to Hermes.

A thin wrapper over ``stackchan_voice.tools.call``; all behaviour lives there.

Run (Hermes starts it from ``hermes-profile/mcp/voice.yaml``):
  uv run --no-project --quiet --with 'mcp>=1.2,<2' --with requests python server.py
  ... --selftest      offline checks against a loopback fake (needs no ``mcp``)
Env: see hermes-mcp/voice/README.md. ``STACKCHAN_THINK_TIMEOUT_S`` (25) and
``STACKCHAN_PHOTO_TIMEOUT_S`` (20) set the slower tools' budgets; others get 8 s.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import os
import sys
from typing import Any

if __package__ in (None, ""):  # run as a script: make the package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stackchan_voice import tools  # noqa: E402


def _budget(tool: str) -> float:
    env = {"think_hard": ("STACKCHAN_THINK_TIMEOUT_S", 25.0), "take_photo": ("STACKCHAN_PHOTO_TIMEOUT_S", 20.0)}
    name, default = env.get(tool, ("", 8.0))
    try:
        return max(1.0, float(os.environ.get(name, ""))) if name else default
    except ValueError:
        return default


async def _run(tool: str, **args: Any) -> dict[str, Any]:
    return await asyncio.to_thread(tools.call, tool, args, _budget(tool))


def build_server() -> Any:
    """Create the FastMCP app. Imports ``mcp`` lazily so ``--selftest`` works without it."""
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("stackchan-voice")

    @mcp.tool(name="remember", description=tools.TOOLS["remember"]["description"])
    async def remember(fact: str) -> dict:
        return await _run("remember", fact=fact)

    @mcp.tool(name="remember_person", description=tools.TOOLS["remember_person"]["description"])
    async def remember_person(name: str, fact: str) -> dict:
        return await _run("remember_person", name=name, fact=fact)

    @mcp.tool(name="recall_person", description=tools.TOOLS["recall_person"]["description"])
    async def recall_person(name: str) -> dict:
        return await _run("recall_person", name=name)

    @mcp.tool(name="memory_lookup", description=tools.TOOLS["memory_lookup"]["description"])
    async def memory_lookup(query: str) -> dict:
        return await _run("memory_lookup", query=query)

    @mcp.tool(name="think_hard", description=tools.TOOLS["think_hard"]["description"])
    async def think_hard(question: str) -> dict:
        return await _run("think_hard", question=question)

    @mcp.tool(name="play_song", description=tools.TOOLS["play_song"]["description"])
    async def play_song(name: str) -> dict:
        return await _run("play_song", name=name)

    @mcp.tool(name="take_photo", description=tools.TOOLS["take_photo"]["description"])
    async def take_photo() -> dict:
        return await _run("take_photo")

    return mcp


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        from stackchan_voice.selftest import selftest

        return selftest()
    build_server().run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
