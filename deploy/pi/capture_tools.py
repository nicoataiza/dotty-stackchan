#!/usr/bin/env python3
"""Write docs/stock-firmware-tools.json from the device's own MCP `tools/list` reply.

The xiaozhi server logs every device MCP frame at INFO (`收到mcp消息：{...}`); the firmware sends its
tool list right after the hello handshake of each session. This reads those log lines (from
`docker logs`, a file, or stdin), takes the newest session that reported tools, merges its paginated
replies and writes `[{"name", "description", "inputSchema"}]`. It refuses to write an empty list.
Optionally (--probe) it also calls `self.get_device_status` through the admin route to prove the path.

    capture_tools.py --out docs/stock-firmware-tools.json            # docker logs xiaozhi-esp32-server
    capture_tools.py --log-file saved.log --out /tmp/tools.json
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

MARKER = "收到mcp消息"
FIELDS = ("name", "description", "inputSchema")


class CaptureError(RuntimeError):
    """No usable tools/list reply was found."""


def parse_frames(log_text: str) -> list[dict]:
    """JSON frames after the marker, oldest first; unparseable lines are skipped."""
    frames = []
    for line in log_text.splitlines():
        if MARKER not in line:
            continue
        raw = line.split(MARKER, 1)[1].lstrip("：: ").strip()
        try:
            frame = json.loads(raw)
        except ValueError:
            continue
        if isinstance(frame, dict):
            frames.append(frame)
    return frames


def tools_of(frame: dict) -> list[dict] | None:
    payload = frame.get("payload")
    result = payload.get("result") if isinstance(payload, dict) else None
    tools = result.get("tools") if isinstance(result, dict) else None
    return tools if isinstance(tools, list) else None


def extract_tools(frames: list[dict]) -> list[dict]:
    """Tools of the newest session that reported any (all its pages), de-duplicated by name."""
    session = None
    for frame in reversed(frames):
        if tools_of(frame) is not None:
            session = frame.get("session_id")
            break
    else:
        raise CaptureError("no tools/list reply in the log (connect the robot, then retry)")
    merged: dict[str, dict] = {}
    for frame in frames:
        tools = tools_of(frame)
        if tools is None or frame.get("session_id") != session:
            continue
        for tool in tools:
            if isinstance(tool, dict) and isinstance(tool.get("name"), str):
                merged[tool["name"]] = {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "inputSchema": tool.get("inputSchema", {"type": "object", "properties": {}}),
                }
    if not merged:
        raise CaptureError("the device reported an empty tool list; refusing to write it")
    return sorted(merged.values(), key=lambda t: t["name"])


def probe_admin(base_url: str, token: str, urlopen=urllib.request.urlopen) -> dict:
    """POST self.get_device_status through /xiaozhi/admin/mcp-call; returns the server's JSON."""
    req = urllib.request.Request(
        base_url.rstrip("/") + "/xiaozhi/admin/mcp-call",
        json.dumps({"tool": "self.get_device_status", "arguments": {}}).encode(),
        {"Content-Type": "application/json", "X-Admin-Token": token}, method="POST")
    with urlopen(req, timeout=10) as resp:
        return json.load(resp)


def read_log(args, run=subprocess.run) -> str:
    if args.log_file:
        return Path(args.log_file).read_text(encoding="utf-8", errors="replace")
    if args.stdin:
        return sys.stdin.read()
    res = run(["docker", "logs", args.container], capture_output=True, text=True)
    if res.returncode != 0:
        raise CaptureError(f"docker logs {args.container} failed: {res.stderr.strip()[:200]}")
    return res.stdout + res.stderr  # xiaozhi logs to stderr


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--container", default="xiaozhi-esp32-server")
    ap.add_argument("--log-file")
    ap.add_argument("--stdin", action="store_true")
    ap.add_argument("--probe", metavar="TOKEN_ENV_FILE", help="also call get_device_status via the admin route")
    ap.add_argument("--admin-url", default="http://127.0.0.1:8003")
    args = ap.parse_args(argv)
    try:
        tools = extract_tools(parse_frames(read_log(args)))
    except CaptureError as exc:
        print(f"capture_tools: {exc}", file=sys.stderr)
        return 2
    args.out.write_text(json.dumps(tools, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {len(tools)} tools to {args.out}: " + ", ".join(t["name"] for t in tools))
    if args.probe:
        sys.path.insert(0, str(Path(__file__).parent))
        from verify import read_token
        reply = probe_admin(args.admin_url, read_token(Path(args.probe)))
        print("admin mcp-call probe:", json.dumps({k: reply.get(k) for k in ("ok", "tool", "request_id")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
