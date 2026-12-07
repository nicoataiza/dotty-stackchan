"""Voice-loop benchmark for the Pi: SenseVoice ONNX -> Hermes (stream) -> Piper.

Run inside the voice-bench image (see Dockerfile.bench) with host networking so the
libraries match production and Hermes is reachable on 127.0.0.1:8650:

    set -a; . ~/.hermes/profiles/stackchan/.env; set +a
    docker run --rm --network host -e API_SERVER_KEY -e TURNS=40 \
        -v ~/stack-test/models:/models:ro -v "$PWD/scripts/pi-bench:/bench:ro" \
        --entrypoint python voice-bench /bench/voice_bench.py

Per turn: a short spoken clip (synthesised with Piper at start-up, never downloaded) is
transcribed by SenseVoice, the transcript is streamed through Hermes, and Piper
synthesises the first sentence and the first clause. Reports median/p95/max per stage,
the projected first audio with clause-level TTS, per-turn prompt tokens and peak RSS.

Env: TURNS (default 40), VAD_SILENCE_S (0.7, end-of-speech wait added as a constant),
PROMPTS_FILE (prompts.txt next to this file), HERMES_URL, MODELS_DIR (/models),
API_SERVER_KEY (required).
"""
from __future__ import annotations

import json
import math
import os
import re
import resource
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SENT_END = re.compile(r"[.!?…](\s|$)")
CLAUSE_END = re.compile(r"[,;:—]")
MIN_CLAUSE_WORDS = 3
MAX_CONSECUTIVE_FAILURES = 3


class BenchAbort(RuntimeError):
    """The run cannot continue (auth/rate-limit, repeated failures); never retried."""


def load_prompts(path: Path, turns: int) -> list[str]:
    """Unique, non-empty prompt lines. Fewer unique prompts than turns is an error:
    repeats would let provider-side caching flatter the numbers."""
    seen: dict[str, None] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            seen.setdefault(line, None)
    prompts = list(seen)
    if turns < 1:
        raise ValueError("TURNS must be >= 1")
    if len(prompts) < turns:
        raise ValueError(f"{path}: {len(prompts)} unique prompts, need {turns}")
    return prompts[:turns]


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile (pct in 0..100)."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def summarize(values: list[float]) -> dict:
    return {"median": statistics.median(values), "p95": percentile(values, 95), "max": max(values)}


def speakable(text: str) -> str:
    """Drop the leading face emoji / punctuation: TTS never speaks it."""
    return re.sub(r"^[\W_]+", "", text.strip())


def first_sentence(text: str) -> str | None:
    """The first complete sentence of text, or None while it is still open."""
    body = speakable(text)
    m = SENT_END.search(body)
    return body[: m.end()].strip() if m else None


def first_clause(text: str) -> str | None:
    """First TTS chunk under clause-level chunking: ends at the first `, ; : —` once it
    has >= 3 words, else at the first sentence end. None while still open."""
    body = speakable(text)
    sent = SENT_END.search(body)
    limit = sent.end() if sent else len(body)
    for m in CLAUSE_END.finditer(body, 0, limit):
        if len(body[: m.end()].split()) >= MIN_CLAUSE_WORDS:
            return body[: m.end()].strip()
    return body[:limit].strip() if sent else None


def parse_sse_line(raw: bytes) -> tuple[str | None, int | None]:
    """One SSE line -> (content delta, prompt_tokens). Malformed or other lines -> (None, None)."""
    line = raw.decode("utf-8", "replace").strip()
    if not line.startswith("data:") or line.endswith("[DONE]"):
        return None, None
    try:
        obj = json.loads(line[5:])
    except ValueError:
        return None, None
    if not isinstance(obj, dict):
        return None, None
    usage = obj.get("usage")
    tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
    choices = obj.get("choices")
    delta = None
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        d = choices[0].get("delta")
        if isinstance(d, dict):
            delta = d.get("content") or None
    return delta, tokens if isinstance(tokens, int) else None


def is_cache_hit(reply: str, previous: set[str]) -> bool:
    """Identical repeated reply text (case/space-insensitive) marks a cache hit."""
    return " ".join(reply.lower().split()) in previous


def norm_reply(reply: str) -> str:
    return " ".join(reply.lower().split())


def aggregate(rows: list[dict]) -> dict:
    """Per-stage summaries over the rows that are not cache hits."""
    kept = [r for r in rows if not r["cache_hit"]]
    if not kept:
        raise BenchAbort("every turn was a cache hit or failed; nothing to summarise")
    stages = ["asr", "llm_first_token", "llm_first_sentence", "llm_first_clause",
              "tts_sentence", "tts_clause", "first_audio_sentence", "first_audio_clause"]
    return {s: summarize([r[s] for r in kept]) for s in stages}


def peak_rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def mem_snapshot() -> dict:
    """System-wide MemAvailable and swap used (MB) from /proc/meminfo."""
    info = {}
    with open("/proc/meminfo") as fh:
        for line in fh:
            k, _, v = line.partition(":")
            info[k] = int(v.split()[0]) / 1024
    return {"avail": info["MemAvailable"], "swap_used": info["SwapTotal"] - info["SwapFree"]}


def stream_turn(url: str, key: str, text: str, timeout: float = 60.0) -> dict:
    """Stream one user turn through Hermes; timestamps are seconds since request start."""
    body = json.dumps({"model": "hermes-agent", "stream": True,
                       "stream_options": {"include_usage": True},
                       "messages": [{"role": "user", "content": text}]}).encode()
    req = urllib.request.Request(url, body, {"Authorization": "Bearer " + key,
                                             "Content-Type": "application/json"})
    t0 = time.monotonic()
    out = {"t_token": None, "t_sentence": None, "t_clause": None, "reply": "", "prompt_tokens": None}
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 429):
            raise BenchAbort(f"HTTP {exc.code} from Hermes ({'auth' if exc.code != 429 else 'rate limit'}); not retrying") from exc
        raise
    with resp:
        for raw in resp:
            delta, tokens = parse_sse_line(raw)
            if tokens is not None:
                out["prompt_tokens"] = tokens
            if not delta:
                continue
            now = time.monotonic() - t0
            out["reply"] += delta
            if out["t_token"] is None:
                out["t_token"] = now
            if out["t_clause"] is None and first_clause(out["reply"]):
                out["t_clause"] = now
            if out["t_sentence"] is None and first_sentence(out["reply"]):
                out["t_sentence"] = now
    end = time.monotonic() - t0
    for k in ("t_token", "t_sentence", "t_clause"):
        if out[k] is None:
            out[k] = end  # reply ended without a boundary: whole reply is the chunk
    return out


def probe_prompt_tokens(url: str, key: str) -> int | None:
    """One non-streaming request; `usage.prompt_tokens` is the fixed per-turn prompt size."""
    body = json.dumps({"model": "hermes-agent", "stream": False,
                       "messages": [{"role": "user", "content": "Say hi."}]}).encode()
    req = urllib.request.Request(url, body, {"Authorization": "Bearer " + key,
                                             "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            usage = json.load(resp).get("usage") or {}
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 429):
            raise BenchAbort(f"HTTP {exc.code} from Hermes on token probe; not retrying") from exc
        raise
    tokens = usage.get("prompt_tokens")
    return tokens if isinstance(tokens, int) else None


def run_turns(prompts, *, url, key, vad_s, make_clip, transcribe, synth_first,
              stream=stream_turn, log=print) -> tuple[list[dict], dict]:
    """The benchmark loop with injectable ASR/TTS/stream callables.

    make_clip(prompt) -> (sample_rate, audio); transcribe(sr, audio) -> text;
    synth_first(text) -> seconds. Returns (rows, {"mem_min", "swap_max"}).
    401/403/429 raise BenchAbort at once; other failures are skipped, and
    MAX_CONSECUTIVE_FAILURES in a row abort (a provider 401/429 can surface as a 5xx).
    """
    rows, seen, fails = [], set(), 0
    mem_min, swap_max = 1e9, 0.0
    for i, prompt in enumerate(prompts, 1):
        sr, audio = make_clip(prompt)
        t0 = time.monotonic()
        heard = (transcribe(sr, audio) or "").strip() or prompt
        t_asr = time.monotonic() - t0
        try:
            r = stream(url, key, heard + " Answer in one short spoken sentence.")
        except BenchAbort:
            raise
        except Exception as exc:  # network/5xx: record, keep going, but not forever
            fails += 1
            log(f"turn {i:2d}: FAILED {type(exc).__name__}: {exc}")
            if fails >= MAX_CONSECUTIVE_FAILURES:
                raise BenchAbort(
                    f"{fails} consecutive failures (last: {type(exc).__name__}: {exc}); stopping. "
                    "Hermes can report a DeepSeek 401/429 as a 5xx: check the provider key and quota "
                    "in the gateway log") from exc
            continue
        fails = 0
        sent = first_sentence(r["reply"]) or speakable(r["reply"])
        clause = first_clause(r["reply"]) or speakable(r["reply"])
        if not sent:
            log(f"turn {i:2d}: empty reply, skipped")
            continue
        tts_s, tts_c = synth_first(sent), synth_first(clause)
        hit = is_cache_hit(r["reply"], seen)
        seen.add(norm_reply(r["reply"]))
        row = {"asr": t_asr, "llm_first_token": r["t_token"], "llm_first_sentence": r["t_sentence"],
               "llm_first_clause": r["t_clause"], "tts_sentence": tts_s, "tts_clause": tts_c,
               "first_audio_sentence": vad_s + t_asr + r["t_sentence"] + tts_s,
               "first_audio_clause": vad_s + t_asr + r["t_clause"] + tts_c,
               "prompt_tokens": r["prompt_tokens"], "clip_s": len(audio) / sr, "cache_hit": hit}
        rows.append(row)
        m = mem_snapshot()
        mem_min, swap_max = min(mem_min, m["avail"]), max(swap_max, m["swap_used"])
        log(f"turn {i:2d}: clip {row['clip_s']:.1f}s asr {t_asr:.2f} tok {r['t_token']:.2f} "
            f"sent {r['t_sentence']:.2f} clause {r['t_clause']:.2f} tts {tts_s:.2f}/{tts_c:.2f} "
            f"=> audio {row['first_audio_sentence']:.2f}s (clause {row['first_audio_clause']:.2f}s)"
            f"{' CACHE-HIT' if hit else ''} tokens={r['prompt_tokens']} | {r['reply'][:50]!r}")
    return rows, {"mem_min": mem_min, "swap_max": swap_max}


def print_report(rows, mem, vad_s, base_tokens, log=print) -> None:
    """Summary: per-stage median/p95/max (cache hits excluded), tokens, RSS, memory, swap."""
    agg = aggregate(rows)
    kept = [r for r in rows if not r["cache_hit"]]
    log(f"\nturns run {len(rows)}, cache hits excluded {len(rows) - len(kept)}, "
        f"clip length {min(r['clip_s'] for r in rows):.1f}-{max(r['clip_s'] for r in rows):.1f}s, "
        f"VAD wait constant {vad_s:.1f}s")
    for stage, v in agg.items():
        log(f"{stage:24s} median {v['median']:.2f}s  p95 {v['p95']:.2f}s  max {v['max']:.2f}s")
    toks = [r["prompt_tokens"] for r in kept if r["prompt_tokens"]]
    if toks:
        log(f"prompt tokens per turn: median {statistics.median(toks):.0f} max {max(toks)}")
    log(f"prompt tokens probe: {base_tokens}")
    log(f"RSS peak (bench process) {peak_rss_mb():.0f} MB | system MemAvailable min {mem['mem_min']:.0f} MB "
        f"| swap used max {mem['swap_max']:.0f} MB")


def main() -> int:  # pragma: no cover - model loading needs the Pi image (sherpa_onnx, piper)
    key = os.environ.get("API_SERVER_KEY")
    if not key:
        print("API_SERVER_KEY is not set (source the profile .env)", file=sys.stderr)
        return 2
    turns = int(os.environ.get("TURNS", "40"))
    vad_s = float(os.environ.get("VAD_SILENCE_S", "0.7"))
    prompts = load_prompts(Path(os.environ.get("PROMPTS_FILE", HERE / "prompts.txt")), turns)
    url = os.environ.get("HERMES_URL", "http://127.0.0.1:8650/v1/chat/completions")
    models = os.environ.get("MODELS_DIR", "/models")

    import numpy as np
    import sherpa_onnx
    from piper.voice import PiperVoice

    asr = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=f"{models}/sv/model.int8.onnx", tokens=f"{models}/sv/tokens.txt",
        num_threads=2, use_itn=True, language="en")
    voice = PiperVoice.load(f"{models}/piper/en_GB-cori-medium.onnx",
                            f"{models}/piper/en_GB-cori-medium.onnx.json")

    def synth_first(text: str) -> float:
        t = time.monotonic()
        next(iter(voice.synthesize(text)))
        return time.monotonic() - t

    def make_clip(text: str):
        chunks = list(voice.synthesize(text))
        audio = np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32)
        return chunks[0].sample_rate, audio

    def transcribe(sr, audio) -> str:
        s = asr.create_stream()
        s.accept_waveform(sr, audio)
        asr.decode_stream(s)
        return s.result.text

    print(f"RSS after loads {peak_rss_mb():.0f} MB peak")
    synth_first("warm up")  # first onnx run is slow; not a turn cost
    base_tokens = probe_prompt_tokens(url, key)
    print(f"prompt tokens per turn (fixed prompt, probe): {base_tokens}")
    rows, mem = run_turns(prompts, url=url, key=key, vad_s=vad_s, make_clip=make_clip,
                          transcribe=transcribe, synth_first=synth_first)
    print_report(rows, mem, vad_s, base_tokens)
    return 0


if __name__ == "__main__":  # pragma: no cover
    try:
        sys.exit(main())
    except BenchAbort as exc:
        print(f"BENCH ABORTED: {exc}", file=sys.stderr)
        sys.exit(3)
