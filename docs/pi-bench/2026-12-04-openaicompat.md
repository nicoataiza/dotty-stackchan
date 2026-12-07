<!-- AI-drafted (Claude Sonnet 5.5) from measured Pi runs; human review pending. -->

# Pi benchmark: stock `OpenAICompat` -> Hermes `stackchan` (Phase 2 baseline for Phase 5)

Date: 2026-12-04. Hardware: Raspberry Pi 5, 4 GB, Debian 13 (fan not spinning; see Thermal). Provider: DeepSeek direct,
`deepseek-flash`, reasoning `low`, through the `stackchan` Hermes gateway (`127.0.0.1:8650`, systemd user service).

Harness: `deploy/pi/bench_openai_compat.py` inside the `stackchan-xiaozhi-pi:local` image (host networking). Per turn:
SenseVoice int8 (2 threads) transcribes a short Piper-synthesised clip (the same 40 unique prompts as the Phase 1 run), the
transcript goes through the **real** `OpenAICompat.response()` (system prompt, per-turn suffix, face guard, Kid Mode off) to
Hermes, the first TTS chunk is cut by the **real** `clause_chunker` (first clause once it has >= 3 words, else first
sentence), and Piper `en_GB-cori-medium` synthesises that chunk. First audio = VAD wait (0.6 s, the
configured `min_silence_duration_ms`) + ASR + LLM time to the chunk + Piper time for the chunk. It is a projection from
stage timings, not an audio-out measurement from a robot.

## Result (40 unique prompts, 0 cache hits)

| Stage (seconds) | median | p95 | max |
|---|---|---|---|
| ASR (SenseVoice, 1.1-2.2 s clips) | 0.13 | 0.15 | 0.17 |
| LLM first token | 1.19 | 6.94 | 10.95 |
| LLM first sentence | 1.37 | 7.07 | 11.08 |
| LLM first clause | 1.28 | 7.04 | 11.08 |
| TTS first sentence | 0.76 | 1.32 | 1.38 |
| TTS first clause | 0.34 | 0.87 | 0.97 |
| **First audio, sentence-level** | 3.10 | 8.43 | 12.24 |
| **First audio, clause-level** | **2.55** | **8.32** | **12.26** |

Against the success criteria: median 2.55 s vs target < 2.5 s (miss by 0.05 s); p95 8.3 s vs < 4 s (miss).

## Why the tail is bad: upstream, not this path

The distribution is bimodal. 32 of 40 turns reach the first clause in 0.9-2.9 s; 8 turns (2, 3, 4, 5, 12, 18, 34, 37) stall for
5.9-11 s before the first token. The Hermes gateway log reports the same 6.3-11.1 s `time=` for those turns and its
`errors.log` shows `Retrying API call ... provider=deepseek (attempt 1/3)`, so the stall is DeepSeek-side (error + retry)
and sits before this repo's code. Phase 1 saw the same pattern at a lower rate (3-4 turns in 40, 3.4-4.0 s). Excluding the 8
stalled turns the clause-level median is 2.38 s and the worst turn 3.96 s.

Other differences from the Phase 1 run (median 2.20 s): the real provider adds the persona prompt and per-turn suffix
(bigger request; LLM first token median 1.19 s vs 1.02 s), and the Pi was hot (below), which slowed Piper (first clause 0.34
s vs 0.22 s).

## Resources and thermal

- During the run: bench process peak RSS 713 MB, system `MemAvailable` min 879 MB, swap used up to 412 MB. The bench process
  (ASR + Piper + Python) loads on top of the running voice server, Hermes and the Phase 3 agent's work, so this is a
  harness-on-top-of-production peak, not the steady state (see `docs/standalone-pi.md`, steady RAM).
- Thermal: 75.7 C before, 80.7 C after; `get_throttled` = 0xe0000 (soft-temperature-limit and frequency-cap events have
  occurred since boot). The fan is not turning. Re-run this benchmark after the fan is fixed before treating the median as final.

## End-to-end smoke (fake device, text in -> audio frames out)

`deploy/pi/fake_device.py` drives the real WebSocket server (hello, MCP handshake, `listen detect`): first audio frame after
the text arrives, server side only (no ASR, no VAD): 1.27, 1.32, 1.69, 1.91 s on four warm turns (4.5 s on the very first turn of
a fresh server: Piper and the connection's first-use costs). Add ASR 0.13 s + VAD 0.6 s for a spoken-turn estimate of
about 2.0-2.6 s warm.

## Reproduce

```bash
cd ~/stackchan-repo && set -a && . ~/.hermes/profiles/stackchan/.env && set +a
docker run --rm --network host -e API_SERVER_KEY -e TURNS=40 --entrypoint python \
  -v <MODELS_DIR>:/models:ro -v $PWD:/repo:ro \
  -v $PWD/deploy/pi/data/.config.yaml:/opt/xiaozhi-esp32-server/data/.config.yaml:ro \
  -v $PWD/custom-providers/openai_compat:/opt/xiaozhi-esp32-server/core/providers/llm/openai_compat:ro \
  -v $PWD/custom-providers/piper_local/clause_chunker.py:/opt/xiaozhi-esp32-server/core/providers/tts/piper_clause_chunker.py:ro \
  -v $PWD/custom-providers/textUtils.py:/opt/xiaozhi-esp32-server/core/utils/textUtils.py:ro \
  stackchan-xiaozhi-pi:local /repo/deploy/pi/bench_openai_compat.py
```
