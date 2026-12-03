#!/usr/bin/env python3
"""A stand-in for the robot: speaks the xiaozhi device WebSocket protocol so the Pi voice loop can be
exercised without the hardware (server, Hermes, Piper, MCP handshake, tool capture).

    fake_device.py --text "what is two plus two"        # prints a timeline and exits 0 on audio
Handshake: hello -> server hello (session id) -> answers the server's MCP initialize and tools/list
with a small fake tool set -> `listen detect <text>` -> counts binary audio frames until `tts stop`.
Time to the first audio frame is the server-side latency from text in (no ASR/VAD, no network to
a real robot). Run it where `websockets` is installed (the xiaozhi container has it):
    docker exec -i xiaozhi-esp32-server python - --text hi < deploy/pi/fake_device.py
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time

FAKE_TOOLS = [
    {"name": "self.get_device_status", "description": "fake device status",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "self.audio_speaker.set_volume", "description": "fake volume",
     "inputSchema": {"type": "object", "properties": {"volume": {"type": "integer", "minimum": 0, "maximum": 100}},
                     "required": ["volume"]}},
]
HELLO = {"type": "hello", "version": 1, "transport": "websocket", "features": {"mcp": True},
         "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60}}


def mcp_reply(frame: dict, tools=FAKE_TOOLS) -> dict | None:
    """Device-side answer to one server `mcp` frame, or None when no reply is due."""
    payload = frame.get("payload")
    if not isinstance(payload, dict) or "method" not in payload:
        return None
    method, rid = payload["method"], payload.get("id")
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "fake-device", "version": "0"}}
    elif method == "tools/list":
        result = {"tools": tools}
    elif method == "tools/call":
        result = {"content": [{"type": "text", "text": "{}"}], "isError": False}
    else:
        return None
    return {"session_id": frame.get("session_id", ""), "type": "mcp",
            "payload": {"jsonrpc": "2.0", "id": rid, "result": result}}


async def run(connect, text: str, timeout: float = 45.0, clock=time.monotonic, log=print) -> dict:
    """One conversation turn. `connect()` is an async context manager yielding a websocket."""
    t0 = clock()
    stats = {"session_id": "", "tools_listed": False, "audio_frames": 0, "t_first_audio": None,
             "sentences": [], "tts_stop": False}
    async with connect() as ws:
        await ws.send(json.dumps(HELLO))
        sent_listen, t_listen = False, t0
        while clock() - t0 < timeout:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=max(0.1, timeout - (clock() - t0)))
            except asyncio.TimeoutError:
                break
            if isinstance(msg, (bytes, bytearray)):
                stats["audio_frames"] += 1
                if stats["t_first_audio"] is None and sent_listen:
                    stats["t_first_audio"] = clock() - t_listen
                continue
            try:
                frame = json.loads(msg)
            except ValueError:
                continue
            kind = frame.get("type")
            if kind == "hello":
                stats["session_id"] = frame.get("session_id", "")
            elif kind == "mcp":
                reply = mcp_reply(frame)
                if reply:
                    reply["session_id"] = stats["session_id"]
                    await ws.send(json.dumps(reply))
                if (frame.get("payload") or {}).get("method") == "tools/list":
                    stats["tools_listed"] = True
                    if not sent_listen:
                        await ws.send(json.dumps({"session_id": stats["session_id"], "type": "listen",
                                                  "state": "detect", "text": text}))
                        sent_listen, t_listen = True, clock()
                        log(f"+{t_listen - t0:5.2f}s listen/detect sent")
            elif kind == "tts":
                if frame.get("state") == "sentence_start":
                    stats["sentences"].append(frame.get("text", ""))
                if frame.get("state") == "stop":
                    stats["tts_stop"] = True
                    break
    return stats


def main(argv=None) -> int:  # pragma: no cover - needs a live server
    import websockets
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="ws://127.0.0.1:8000/xiaozhi/v1/")
    ap.add_argument("--text", default="Tell me a short fun fact.")
    ap.add_argument("--device-id", default="aa:bb:cc:dd:ee:ff")
    ap.add_argument("--timeout", type=float, default=45.0)
    args = ap.parse_args(argv)
    headers = {"device-id": args.device_id, "client-id": "fake-device"}

    def connect():
        return websockets.connect(args.url, additional_headers=headers, max_size=None)

    stats = asyncio.run(run(connect, args.text, args.timeout))
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0 if stats["audio_frames"] and stats["tts_stop"] else 1


if __name__ == "__main__":
    sys.exit(main())
