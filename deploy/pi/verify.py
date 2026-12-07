#!/usr/bin/env python3
"""Health, admin-auth and memory checks for the Pi deploy (run on the Pi; stdlib only).

    verify.py                      # health + admin auth
    verify.py --idle-seconds 600   # also sample RAM/swap for 10 min (DW-2.6)
Exit 0 only if every check passes. The admin token is read from deploy/pi/.env or the
DOTTY_ADMIN_TOKEN env var and is never printed. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
HERMES_HEALTH = "http://127.0.0.1:8650/health"
OTA_URL = "http://127.0.0.1:8003/xiaozhi/ota/"
ADMIN_URL = "http://127.0.0.1:8003/xiaozhi/admin/devices"
RAM_LIMIT_MB = 3 * 1024


def http_status(url: str, headers: dict | None = None, timeout: float = 5.0) -> int:
    """HTTP status code, or 0 when the server cannot be reached."""
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, OSError):
        return 0


def container_health(name: str = "xiaozhi-esp32-server", run=subprocess.run) -> str:
    """Docker health status (`healthy`, `starting`, ...) or `missing` when there is no container."""
    out = run(["docker", "inspect", "--format", "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}", name],
              capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else "missing"


def admin_auth_probe(url: str, token: str, status=http_status) -> dict:
    """401 expected without a token and with a wrong one; the real token must pass (not 401/0)."""
    wrong = "x" * max(8, len(token))
    return {"no_token": status(url), "wrong_token": status(url, {"X-Admin-Token": wrong}),
            "right_token": status(url, {"X-Admin-Token": token})}


def meminfo_mb(text: str) -> dict:
    info = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts:
            info[key] = int(parts[0]) / 1024
    return {"used": info["MemTotal"] - info["MemAvailable"], "swap_used": info["SwapTotal"] - info["SwapFree"]}


def sample_memory(seconds: float, interval: float, read=lambda: Path("/proc/meminfo").read_text(),
                  sleep=time.sleep) -> dict:
    """Max used RAM and max swap used (MB) over `seconds`, one sample at least."""
    peak_used = peak_swap = 0.0
    end_after = max(1, int(seconds // interval) + 1) if seconds > 0 else 1
    for i in range(end_after):
        m = meminfo_mb(read())
        peak_used, peak_swap = max(peak_used, m["used"]), max(peak_swap, m["swap_used"])
        if i < end_after - 1:
            sleep(interval)
    return {"peak_used_mb": peak_used, "peak_swap_mb": peak_swap, "samples": end_after}


def read_token(env_file: Path, environ=os.environ) -> str:
    if environ.get("DOTTY_ADMIN_TOKEN"):
        return environ["DOTTY_ADMIN_TOKEN"]
    try:
        for line in env_file.read_text().splitlines():
            if line.startswith("DOTTY_ADMIN_TOKEN="):
                return line.partition("=")[2].strip().strip("\"'")
    except FileNotFoundError:
        pass
    return ""


def thermal(run=subprocess.run) -> dict:
    """vcgencmd temperature and throttle flags; empty when vcgencmd is absent."""
    out = {}
    for key, args in (("temp", ["measure_temp"]), ("throttled", ["get_throttled"])):
        try:
            res = run(["vcgencmd", *args], capture_output=True, text=True)
            if res.returncode == 0:
                out[key] = res.stdout.strip()
        except FileNotFoundError:
            pass
    return out


def run_checks(token: str, idle_seconds: float = 0, interval: float = 30, status=http_status,
               health=container_health, memory=sample_memory) -> tuple[bool, dict]:
    report: dict = {}
    report["hermes_health"] = status(HERMES_HEALTH)
    report["voice_ota_get"] = status(OTA_URL)
    report["container_health"] = health()
    report["admin_auth"] = admin_auth_probe(ADMIN_URL, token, status) if token else "no token available"
    ok = report["hermes_health"] == 200 and report["voice_ota_get"] == 200 and report["container_health"] == "healthy"
    auth = report["admin_auth"]
    ok = ok and isinstance(auth, dict) and auth["no_token"] == 401 and auth["wrong_token"] == 401 \
        and auth["right_token"] not in (0, 401)
    mem = memory(idle_seconds, interval)
    report["memory"] = mem
    ok = ok and mem["peak_used_mb"] < RAM_LIMIT_MB and mem["peak_swap_mb"] == 0
    return ok, report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--idle-seconds", type=float, default=0)
    ap.add_argument("--interval", type=float, default=30)
    ap.add_argument("--env", type=Path, default=HERE / ".env")
    args = ap.parse_args(argv)
    ok, report = run_checks(read_token(args.env), args.idle_seconds, args.interval)
    report["thermal"] = thermal()
    print(json.dumps(report, indent=2, default=str))
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
