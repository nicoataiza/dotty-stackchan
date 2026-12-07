#!/usr/bin/env python3
"""Benchmark the production path: SenseVoice -> the real OpenAICompat provider -> Hermes `stackchan`
-> clause chunker -> Piper. Run inside the stackchan-xiaozhi-pi image (see docs/standalone-pi.md):

    set -a; . ~/.hermes/profiles/stackchan/.env; set +a
    # from the repo root on the Pi, after install.sh has rendered deploy/pi/data/.config.yaml
    docker run --rm --network host -e API_SERVER_KEY -e TURNS=40 --entrypoint python \
      -v <MODELS_DIR>:/models:ro -v $PWD:/repo:ro \
      -v $PWD/deploy/pi/data/.config.yaml:/opt/xiaozhi-esp32-server/data/.config.yaml:ro \
      -v $PWD/custom-providers/openai_compat:/opt/xiaozhi-esp32-server/core/providers/llm/openai_compat:ro \
      -v $PWD/custom-providers/piper_local/clause_chunker.py:/opt/xiaozhi-esp32-server/core/providers/tts/piper_clause_chunker.py:ro \
      -v $PWD/custom-providers/textUtils.py:/opt/xiaozhi-esp32-server/core/utils/textUtils.py:ro \
      stackchan-xiaozhi-pi:local /repo/deploy/pi/bench_openai_compat.py

Reuses scripts/pi-bench/voice_bench.py's loop and reporting; only the LLM stage differs: the turn
goes through OpenAICompat.response() (persona prompt, per-turn suffix, face guard, kid-mode switch)
and the first TTS chunk is cut by the same chunker LocalPiper uses. AI-drafted (Claude Sonnet 5.5).
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "pi-bench"))
import voice_bench as vb  # noqa: E402

SUFFIX = " Answer in one short spoken sentence."  # appended by vb.run_turns; removed here
SYSTEM_PROMPT = "You are the voice of a small desktop robot. Your reply is spoken aloud: plain sentences, no markdown."


def provider_stream(provider, chunker, text: str, system_prompt: str = SYSTEM_PROMPT,
                    clock=time.monotonic, session_id: str = "bench") -> dict:
    """Drive one turn through provider.response() and time the first token/sentence/clause.

    Same return shape as voice_bench.stream_turn. `chunker.next_segment_end(text, first)` decides
    the first-clause and first-sentence boundaries exactly as LocalPiper does.
    """
    user = text[:-len(SUFFIX)] if text.endswith(SUFFIX) else text
    dialogue = [{"role": "system", "content": system_prompt}, {"role": "user", "content": user}]
    t0 = clock()
    out = {"t_token": None, "t_sentence": None, "t_clause": None, "reply": "", "prompt_tokens": None}
    for chunk in provider.response(session_id, dialogue):
        now = clock() - t0
        out["reply"] += chunk
        body = out["reply"]
        if out["t_token"] is None and chunk.strip():
            out["t_token"] = now
        if out["t_clause"] is None and chunker.next_segment_end(body, True):
            out["t_clause"] = now
        if out["t_sentence"] is None and chunker.next_segment_end(body, False):
            out["t_sentence"] = now
    end = clock() - t0
    for key in ("t_token", "t_sentence", "t_clause"):
        if out[key] is None:
            out[key] = end
    return out


def main() -> int:  # pragma: no cover - needs the Pi image (sherpa_onnx, piper, xiaozhi modules)
    key = os.environ.get("API_SERVER_KEY")
    if not key:
        print("API_SERVER_KEY is not set (source the profile .env)", file=sys.stderr)
        return 2
    sys.path.insert(0, "/opt/xiaozhi-esp32-server")

    import numpy as np
    import sherpa_onnx
    from core.providers.llm.openai_compat.openai_compat import LLMProvider
    from core.providers.tts import piper_clause_chunker as chunker
    from piper.voice import PiperVoice

    os.environ.setdefault("DOTTY_KID_MODE", "false")
    os.environ.setdefault("DOTTY_KID_MODE_STATE", "/nonexistent")
    provider = LLMProvider({"url": "http://127.0.0.1:8650/v1", "api_key": key, "model": "hermes-agent",
                            "max_tokens": 256, "timeout": 60})
    turns = int(os.environ.get("TURNS", "40"))
    vad_s = float(os.environ.get("VAD_SILENCE_S", "0.6"))
    prompts = vb.load_prompts(Path(os.environ.get("PROMPTS_FILE", REPO / "scripts/pi-bench/prompts.txt")), turns)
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
    stream = lambda url, k, text: provider_stream(provider, chunker, text)  # noqa: E731
    rows, mem = vb.run_turns(prompts, url="", key=key, vad_s=vad_s, make_clip=make_clip,
                             transcribe=transcribe, synth_first=synth_first, stream=stream)
    vb.print_report(rows, mem, vad_s, None)
    return 0


if __name__ == "__main__":  # pragma: no cover
    try:
        sys.exit(main())
    except vb.BenchAbort as exc:
        print(f"BENCH ABORTED: {exc}", file=sys.stderr)
        sys.exit(3)
