#!/usr/bin/env python3
"""Benchmark the HermesVoiceLLM path: SenseVoice -> HermesVoiceLLM (router, direct tools, Hermes stream)
-> clause chunker -> Piper. Same harness, prompts and first-audio arithmetic as bench_openai_compat.py, so
the plain-turn numbers compare directly with docs/pi-bench/2026-12-04-openaicompat.md.

    BENCH_SET=plain|direct|tool   plain: scripts/pi-bench/prompts.txt (Hermes, no tools expected)
                                  direct: bench_prompts/direct.txt (router -> stackchan_voice.tools.call, no LLM)
                                  tool: bench_prompts/tool.txt (Hermes decides to call its MCP tools; ~12k prompt tokens)
Run inside the stackchan-xiaozhi-pi image with the same mounts and PYTHONPATH as compose (see
docs/pi-bench/2026-12-04-hermes-voice.md, "Reproduce"). The memory directory is mounted read-only: a turn
that tries to write memory fails loudly instead of changing the owner's data. The tool-start hook is the
Phase 7 indicator hook, used here to record which turns really used a tool. AI-drafted (Claude Sonnet 5.5).
"""
from __future__ import annotations

import itertools
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_openai_compat as base  # noqa: E402

vb = base.vb
PROMPT_FILES = {"plain": base.REPO / "scripts" / "pi-bench" / "prompts.txt",
                "direct": HERE / "bench_prompts" / "direct.txt",
                "tool": HERE / "bench_prompts" / "tool.txt"}


def tool_logging_stream(provider, chunker, log=print, clock=time.monotonic):
    """A `stream` callable for vb.run_turns that also logs which tools the turn started."""
    started: list[str] = []
    provider.on_tool_started = lambda session_id, tool, label: started.append(tool)
    turn = itertools.count(1)

    def stream(url, key, text):
        started.clear()
        t0 = clock()
        # a fresh Hermes conversation per turn, like the independent single-turn baseline
        result = base.provider_stream(provider, chunker, text, clock=clock, session_id=f"bench-{next(turn)}")
        log(f"        tools={started or 'none'} total={clock() - t0:.2f}s")
        return result

    return stream


def main() -> int:  # pragma: no cover - needs the Pi image (sherpa_onnx, piper, xiaozhi modules)
    if not os.environ.get("API_SERVER_KEY"):
        print("API_SERVER_KEY is not set (source the profile .env)", file=sys.stderr)
        return 2
    sys.path.insert(0, "/opt/xiaozhi-esp32-server")

    import numpy as np
    import sherpa_onnx
    from core.providers.llm.hermes_voice.hermes_voice import LLMProvider
    from core.providers.tts import piper_clause_chunker as chunker
    from piper.voice import PiperVoice

    os.environ.setdefault("DOTTY_KID_MODE_STATE", "/nonexistent")
    which = os.environ.get("BENCH_SET", "plain")
    provider = LLMProvider({"base_url": "http://127.0.0.1:8650/v1", "api_key_env": "API_SERVER_KEY",
                            "timeout_s": 60, "kid_mode_default": False})
    turns = int(os.environ.get("TURNS", "40"))
    vad_s = float(os.environ.get("VAD_SILENCE_S", "0.6"))
    prompts = vb.load_prompts(PROMPT_FILES[which], turns)
    models = os.environ.get("MODELS_DIR", "/models")
    asr = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=f"{models}/sv/model.int8.onnx", tokens=f"{models}/sv/tokens.txt",
        num_threads=2, use_itn=True, language="en")
    voice = PiperVoice.load(f"{models}/piper/en_GB-cori-medium.onnx", f"{models}/piper/en_GB-cori-medium.onnx.json")

    def synth_first(text: str) -> float:
        t = time.monotonic()
        next(iter(voice.synthesize(text)))
        return time.monotonic() - t

    def make_clip(text: str):
        chunks = list(voice.synthesize(text))
        return chunks[0].sample_rate, np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32)

    def transcribe(sr, audio) -> str:
        s = asr.create_stream()
        s.accept_waveform(sr, audio)
        asr.decode_stream(s)
        return s.result.text

    synth_first("warm up")
    print(f"BENCH_SET={which} turns={len(prompts)}")
    rows, mem = vb.run_turns(prompts, url="", key="", vad_s=vad_s, make_clip=make_clip, transcribe=transcribe,
                             synth_first=synth_first, stream=tool_logging_stream(provider, chunker))
    vb.print_report(rows, mem, vad_s, None)
    return 0


if __name__ == "__main__":  # pragma: no cover
    try:
        sys.exit(main())
    except vb.BenchAbort as exc:
        print(f"BENCH ABORTED: {exc}", file=sys.stderr)
        sys.exit(3)
