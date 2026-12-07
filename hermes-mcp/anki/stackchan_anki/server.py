#!/usr/bin/env python3
"""stackchan-anki: stdio MCP server exposing the Anki review tools to Hermes.

A thin wrapper over ``stackchan_anki.tools.call``. Started from ``hermes-profile/mcp/anki.yaml`` only while
the profile ``.env`` holds ``STACKCHAN_ANKI_HKEY`` (the owner ran ``deploy/pi/anki-login.sh``).

Run: uv run --no-project --quiet --python 3.13 --with 'mcp>=1.2,<2' --with 'anki>=25,<27' python server.py
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import os
import sys
import threading
from typing import Any

if __package__ in (None, ""):  # pragma: no cover - run as a script: make the package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stackchan_anki import tools  # noqa: E402


async def _run(tool: str, **args: Any) -> dict[str, Any]:
    return await asyncio.to_thread(tools.call, tool, args)


def build_server() -> Any:
    """Create the FastMCP app. ``mcp`` is imported here so the tools stay importable without it."""
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("stackchan-anki")
    desc = {name: spec["description"] for name, spec in tools.TOOLS.items()}

    @mcp.tool(name="anki_decks", description=desc["anki_decks"])
    async def anki_decks() -> dict:
        return await _run("anki_decks")

    @mcp.tool(name="anki_start", description=desc["anki_start"])
    async def anki_start(deck: str = "") -> dict:
        return await _run("anki_start", deck=deck)

    @mcp.tool(name="anki_select_deck", description=desc["anki_select_deck"])
    async def anki_select_deck(name: str) -> dict:
        return await _run("anki_select_deck", name=name)

    @mcp.tool(name="anki_check", description=desc["anki_check"])
    async def anki_check(user_answer: str = "") -> dict:
        return await _run("anki_check", user_answer=user_answer)

    @mcp.tool(name="anki_grade", description=desc["anki_grade"])
    async def anki_grade(ease: str) -> dict:
        return await _run("anki_grade", ease=ease)

    @mcp.tool(name="anki_regrade_last", description=desc["anki_regrade_last"])
    async def anki_regrade_last(ease: str) -> dict:
        return await _run("anki_regrade_last", ease=ease)

    @mcp.tool(name="anki_skip", description=desc["anki_skip"])
    async def anki_skip() -> dict:
        return await _run("anki_skip")

    @mcp.tool(name="anki_sync", description=desc["anki_sync"])
    async def anki_sync() -> dict:
        return await _run("anki_sync")

    @mcp.tool(name="anki_status", description=desc["anki_status"])
    async def anki_status() -> dict:
        return await _run("anki_status")

    @mcp.tool(name="anki_stop", description=desc["anki_stop"])
    async def anki_stop() -> dict:
        return await _run("anki_stop")

    return mcp


def main() -> int:
    stop = threading.Event()
    try:
        tools.start_refresher(stop)  # the deck list for the dashboard and the robot, every 30 minutes
        build_server().run()
    finally:
        stop.set()
        tools.shutdown()  # release the collection lock on the way out
    return 0


if __name__ == "__main__":
    sys.exit(main())
