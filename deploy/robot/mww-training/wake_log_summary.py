#!/usr/bin/env python3
"""Summarise a robot serial log for the wake-word comparison (MultiNet vs microWakeWord, same firmware).

    wake_log_summary.py robot-multinet.log robot-mww.log

For each log (one boot, then the "Hey Jenny" test): which engine ran, internal SRAM and PSRAM right after the engine
started, the boot-time low point of internal SRAM, how long the engine took to load, every wake, and microWakeWord's
per-inference time. Reads the timestamped lines the serial logger writes; colour codes are ignored.
AI-drafted (Claude Opus 5.5); human review pending.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

# Group 1 is the log line's own tick, the clock "Model 0:" is stamped with too (the "ms since boot" in the text is another).
ENGINE = re.compile(r"\((\d+)\) AfeAudioEngine: wake engine (\S+): internal free=(\d+) min=(\d+), PSRAM free=(\d+) min=(\d+), \d+ ms since boot")
BEFORE_AFE = re.compile(r"\((\d+)\) AfeAudioEngine: Before AFE create: free=(\d+) min=(\d+) largest=(\d+)")
MODEL0 = re.compile(r"\((\d+)\) AfeAudioEngine: Model 0:")
MWW_READY = re.compile(r"mww: ready, .*arena used (\d+) of (\d+).*internal -?(\d+) B, PSRAM -?(\d+) B")
MWW_STATS = re.compile(r"mww: frame (\d+) us avg, (\d+) us max, prob max (\d+)/255")
WAKE = re.compile(r"^(\S+) .*(?:mww: wake \"|Custom wake word detected)")
FALLBACK = re.compile(r"microWakeWord failed to start|unknown wake-word engine")


def summarise(path: Path) -> dict:
    text = path.read_bytes().decode("utf-8", "replace").replace("\x1b", "")
    out: dict = {"log": path.name, "wakes": [], "frame_us": []}
    model0_ms = None
    for line in text.splitlines():
        if m := ENGINE.search(line):
            out.update(engine=m[2], internal_free=int(m[3]), internal_min=int(m[4]), psram_free=int(m[5]),
                       psram_min=int(m[6]), engine_ready_ms=int(m[1]))
        elif m := BEFORE_AFE.search(line):
            out.update(before_afe_free=int(m[2]), before_afe_min=int(m[3]))
        elif m := MODEL0.search(line):
            model0_ms = int(m[1])
        elif m := MWW_READY.search(line):
            out.update(arena_used=int(m[1]), arena=int(m[2]), mww_internal=int(m[3]), mww_psram=int(m[4]))
        elif m := MWW_STATS.search(line):
            out["frame_us"].append((int(m[1]), int(m[2]), int(m[3])))
        elif FALLBACK.search(line):
            out["fallback"] = line.strip()
        if m := WAKE.search(line):
            out["wakes"].append(m[1])
    if model0_ms is not None and "engine_ready_ms" in out:
        out["engine_load_ms"] = out["engine_ready_ms"] - model0_ms
    return out


def show(s: dict) -> str:
    rows = [f"== {s['log']}: engine {s.get('engine', '?')}" + (f"  (FELL BACK: {s['fallback']})" if "fallback" in s else "")]
    if "internal_free" in s:
        rows.append(f"  internal SRAM after engine start: free {s['internal_free']} B, boot low point {s['internal_min']} B")
        rows.append(f"  PSRAM after engine start: free {s['psram_free']} B (low point {s['psram_min']} B)")
    if "before_afe_free" in s:
        rows.append(f"  before AFE create: internal free {s['before_afe_free']} B, boot low point {s['before_afe_min']} B")
    if "engine_load_ms" in s:
        rows.append(f"  engine load: {s['engine_load_ms']} ms")
    if "arena_used" in s:
        rows.append(f"  microWakeWord: arena used {s['arena_used']} of {s['arena']} B; took internal {s['mww_internal']} B, "
                    f"PSRAM {s['mww_psram']} B")
    if s["frame_us"]:
        avg = sum(f[0] for f in s["frame_us"]) / len(s["frame_us"])
        rows.append(f"  inference: {avg:.0f} us avg per 30 ms of audio ({avg / 300:.1f}% of one core), "
                    f"worst {max(f[1] for f in s['frame_us'])} us")
    rows.append(f"  wakes: {len(s['wakes'])}" + (f" at {', '.join(s['wakes'])}" if s["wakes"] else ""))
    return "\n".join(rows)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    sums = [summarise(Path(p)) for p in argv[1:]]
    print("\n".join(show(s) for s in sums))
    if len(sums) == 2 and all("internal_free" in s for s in sums):
        a, b = sums
        print(f"\n{b.get('engine')} vs {a.get('engine')}: PSRAM free {b['psram_free'] - a['psram_free']:+d} B, "
              f"internal free {b['internal_free'] - a['internal_free']:+d} B, "
              f"boot low point {b['internal_min'] - a['internal_min']:+d} B")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
