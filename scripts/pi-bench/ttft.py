"""Hermes time-to-first-token / first-sentence probe (no ASR, no TTS).

    docker run --rm --network host -e API_SERVER_KEY -v "$PWD/scripts/pi-bench:/bench:ro" \
        --entrypoint python voice-bench /bench/ttft.py

Env: TURNS (default 20), PROMPTS_FILE (prompts.txt next to this file), HERMES_URL.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import voice_bench as vb  # noqa: E402


def main() -> int:
    key = os.environ.get("API_SERVER_KEY")
    if not key:
        print("API_SERVER_KEY is not set", file=sys.stderr)
        return 2
    url = os.environ.get("HERMES_URL", "http://127.0.0.1:8650/v1/chat/completions")
    prompts = vb.load_prompts(Path(os.environ.get("PROMPTS_FILE", vb.HERE / "prompts.txt")),
                              int(os.environ.get("TURNS", "20")))
    rows = []
    for q in prompts:
        r = vb.stream_turn(url, key, q + " Answer in one short spoken sentence.")
        rows.append(r)
        print(f"{r['t_token']:5.2f}s first-token {r['t_sentence']:5.2f}s first-sentence | {r['reply'][:60]!r}")
    for field in ("t_token", "t_sentence"):
        s = vb.summarize([r[field] for r in rows])
        print(f"{field:11s} median {s['median']:.2f}s p95 {s['p95']:.2f}s max {s['max']:.2f}s")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except vb.BenchAbort as exc:
        print(f"ABORTED: {exc}", file=sys.stderr)
        sys.exit(3)
