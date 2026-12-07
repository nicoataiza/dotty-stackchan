<!-- AI-drafted (Claude Sonnet 5.5) from measured Pi runs; human review pending. -->

# Pi benchmark: `HermesVoiceLLM` (Phase 5, DW-5.7)

Date: 2026-12-04. Raspberry Pi 5, 4 GB, fan not turning (owner has a replacement on order), Hermes `stackchan` profile
(DeepSeek direct, `deepseek-flash`, reasoning `low`, **with the Phase 3 MCP voice tools loaded**), reached on `127.0.0.1:8650`.
Harness: `deploy/pi/bench_hermes_voice.py` in the `stackchan-xiaozhi-pi:local` image, same loop, 40 prompts, VAD constant (0.6 s),
clause chunker and Piper voice as `2026-12-04-openaicompat.md`; the provider is the **real** `HermesVoiceLLM`
(router, direct tools, Hermes stream, face and filter guards, a fresh Hermes conversation per turn like the single-turn baseline).
First audio = VAD wait + ASR + time to the first clause + Piper for that clause (a projection from stage timings, not audio out of a robot).

## DW-5.7: plain turns against the baseline

| Run | First audio, clause-level median | p95 | max | LLM first token median | Pi temperature start -> end | `get_throttled` start -> end |
|---|---|---|---|---|---|---|
| Baseline `OpenAICompat` (2026-12-04-openaicompat.md) | **2.55 s** (2.38 s without the 8 DeepSeek retry stalls) | 8.32 s | 12.26 s | 1.19 s | 75.7 -> 80.7 C | 0xe0000 |
| `HermesVoiceLLM`, run 1 | **2.34 s** | 2.93 s | 5.08 s | 1.27 s | 68.6 -> 84.0 C | 0x80000 -> 0xe0008 |
| `HermesVoiceLLM`, run 2 (hotter) | **2.46 s** | 3.49 s | 6.20 s | 1.33 s | 80.1 -> 85.6 C | 0xe0000 -> 0xe0006 |

**Result: PASS.** The target was a median no more than 0.1 s worse than the baseline (<= 2.65 s); both runs are better (-0.21 s, -0.09 s).
Be careful with the sign: the difference is DeepSeek weather, not the provider. Neither run hit the retry stalls that put 8 turns at
5.9-11 s in the baseline, so p95 and max are far lower here. Against the baseline *without* its stalls (2.38 s) the provider is
-0.04 s and +0.08 s, i.e. level; the provider's own overhead (routing regex, request build, SSE parse) is not measurable next to the
LLM. The Pi throttled in both runs (`0xe0006` = capped and throttled right now), so all of this is a hot-Pi number.

Sentence-level first audio (runs 1 and 2): median 2.88 s and 3.07 s. A plain turn carries about 3.9 k prompt tokens with the MCP voice tools loaded (decision #16; 3.1 k before Phase 3; not re-measured
here). In run 1, one of the 40 prompts made Hermes call `play_song` (tools are logged per turn); the bench container has no admin
URL, so nothing played and the turn is included in the plain figures.

## Tool-calling turns, reported separately (about 12 k prompt tokens)

Hermes decides to call its MCP tools (`BENCH_SET=tool`, 8 unique prompts that ask it to search its memory; all 8 called
`mcp__voice__memory_lookup`; 4 of them also showed `tool_describe` or `recall_person`):

| Stage | median | p95 | max |
|---|---|---|---|
| LLM first token | 3.11 s | 5.56 s | 5.56 s |
| First audio, clause-level | **4.55 s** | 6.91 s | 6.91 s |

Tool turns cost about +2.2 s over a plain turn (a second LLM round trip plus the tool, and Hermes loads the tool description
first on some turns). That is above the 2.5 s target; it is the price of letting Hermes choose tools, and why the router sends the
explicit phrasings straight to the tool.

## Direct-tool turns (router -> `stackchan_voice.tools.call`, no LLM)

6 read-only prompts (`BENCH_SET=direct`; the memory dir was mounted read-only and empty, so replies are the "I don't remember"
line): first audio median **1.12 s** (VAD 0.6 + ASR 0.18 + the tool call, which is milliseconds, + Piper 0.34), max 1.16 s. Two
of six replies were identical and are flagged as cache hits by the harness; the figure does not depend on them.

## Resources

Bench process peak RSS 728-733 MB on top of the running voice server and Hermes; system `MemAvailable` minimum 1361-1569 MB; swap 0
in every run. After the runs: `free` shows 952 MB free, 1286 MB cache, swap 0.

## Environment and overlap

The Pi was otherwise idle before each run (load average 0.10-0.14 at the start of run 1, 0.93 at the start of run 2 right after run 1 and the
`direct`/`tool` sets). No other benchmark was running; my own fake-device checks and the one-off `remember` test ran before and after,
not during, the timed sets. Raw logs: `~/stackchan-evidence/bench-hermes-voice-20261204-033644.txt` and `...-034021.txt` on the Pi.

## Reproduce

```bash
cd ~/stackchan-repo && set -a && . ~/.hermes/profiles/stackchan/.env && set +a
for set in plain direct tool; do   # TURNS=40 / 6 / 8
docker run --rm --network host -e API_SERVER_KEY -e TURNS=40 -e BENCH_SET=$set \
  -e PYTHONPATH=/opt/stackchan/pi_voice:/opt/stackchan/voice -e STACKCHAN_MEMORY_DIR=/data/hermes-memories \
  --entrypoint python -v <MODELS_DIR>:/models:ro -v $PWD:/repo:ro \
  -v ~/.hermes/profiles/stackchan/memories:/data/hermes-memories:ro \
  -v $PWD/deploy/pi/data/.config.yaml:/opt/xiaozhi-esp32-server/data/.config.yaml:ro \
  -v $PWD/custom-providers/hermes_voice:/opt/xiaozhi-esp32-server/core/providers/llm/hermes_voice:ro \
  -v $PWD/custom-providers/pi_voice:/opt/stackchan/pi_voice:ro -v $PWD/hermes-mcp/voice:/opt/stackchan/voice:ro \
  -v $PWD/custom-providers/piper_local/clause_chunker.py:/opt/xiaozhi-esp32-server/core/providers/tts/piper_clause_chunker.py:ro \
  -v $PWD/custom-providers/textUtils.py:/opt/xiaozhi-esp32-server/core/utils/textUtils.py:ro \
  stackchan-xiaozhi-pi:local /repo/deploy/pi/bench_hermes_voice.py
done
```

Re-run when the fan is fitted: a cool Pi should be a little faster on Piper and ASR, and the DeepSeek stalls come and go on their own.
