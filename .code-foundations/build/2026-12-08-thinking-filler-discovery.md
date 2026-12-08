# Discovery + Design: Thinking filler ("Hmm...", "Let me think...")
<!-- AI-drafted (Claude Sonnet 5.5); human review pending. -->

## Files Found
- `receiveAudioHandle.py` (mounted over upstream): `startToChat` ends with `_submit_chat(conn, actual_text)` for plain chat; earlier branches (state phrases, goodbye, help, dance, vision-with-description) `return` after their own `conn.chat`. `injected=True` marks server-originated text (greeter, admin inject, end prompt).
- `custom-providers/piper_local/piper_local.py`: `TTSProvider` (SINGLE_STREAM). `tts_text_priority_thread` consumes `tts_text_queue`; `text_to_speak` puts `(FIRST, [], text)` then opus packets (`handle_opus` -> `(MIDDLE, packet, None)`) on `tts_audio_queue`; `_process_before_stop_play_files` ends a reply with LAST.
- `custom-providers/piper_local/clause_chunker.py`: precedent for a pure helper mounted beside the provider (`core/providers/tts/piper_clause_chunker.py`).
- `custom-providers/hermes_voice/hermes_voice.py`: already has a tool filler (`ProviderText("🤔 Let me check. ")`, text path, emoji-safe via `guard_tts_stream`) and `on_reply_started`; no handle to the connection's TTS.
- Config: `deploy/pi/config.template.yaml` (`TTS.LocalPiper`), `.config.yaml.template` (root). Mounts of piper helper: `deploy/pi/compose.yml:82`, `docker-compose.yml.template:75`, `compose.all-in-one.yml:104`, `docs/quickstart.md:224`.
- Tests: `tests/test_piper_clause_provider.py` / `test_piper_voice_cache.py` (stub container modules, load by path), `tests/test_abort_flag_cleared_on_new_turn.py` (drives `startToChat` with a SimpleNamespace conn).
- Upstream xiaozhi source is NOT in this repo or image on this machine; queue formats are taken from `piper_local.py` itself (it works on the Pi).

## Current State
No pre-rendered audio path exists. `ContentType.FILE` goes through `_process_audio_file_stream` (decodes a file each time) - not instant. The only filler is the text-path tool filler.

## Gaps vs brief
- No `conn` in the LLM provider, so a timer there cannot reach the audio queue cleanly -> timer lives in the TTS provider.
- Brief says reuse FILE/handle_audio_file "or the audio queue": chose the audio queue with the exact tuples `text_to_speak` uses (same packet pacing/opus path as normal TTS; no file I/O).
- `docs/code-standards.md` read and applied (`from __future__ import annotations`, AI-drafted marker, stub-container tests, "side effect must never break a voice turn").

## Design (design-it-twice)
| Criterion | A: timer + state machine in TTS provider, armed by startToChat | B: timer in HermesVoiceLLM, uses `_device_of`->conn | C: timer in startToChat (asyncio call_later), TTS exposes play_filler |
|---|---|---|---|
| Knows "reply started" exactly | first non-FIRST message on the TTS text queue (reply text arrived) | first chunk (exact) | needs a back-signal from TTS thread -> two modules share state |
| Ordering vs reply audio | same thread/queue owner, one lock | reaches into TTS queue from LLM thread | cross-thread, two owners |
| Pre-rendered voice/rate | TTS owns voice, resample, opus | would need TTS internals | TTS owns |
| Works with OpenAICompat rollback | yes (LLM-agnostic) | no | yes |
| Interface | arm(), cancel() | hooks + queue poking | arm + play + cancel |
Choice: A. Pure module `filler.py` (`parse_config`, `FillerClips`, `ThinkingFiller`) with a 2-method runtime interface (`arm()`, `cancel()`); `piper_local.py` only supplies render + emit; `receiveAudioHandle` only decides eligibility and calls `arm()`.

### Behaviour
- Arm: end of `startToChat`, plain-chat fall-through only, `injected=False`, text not a `[...]` marker, and not greeting-only (hi/hey/hello/names/"good morning"...). Delay `filler.delay_ms` (600) from hand-off to `conn.chat`.
- Cancel: any non-FIRST message on `tts_text_queue` (first reply TEXT, FILE, or LAST), new `arm()`, `close()`. FIRST (turn start) deliberately does not cancel (it arrives after arm).
- Fire (timer thread): under one lock: generation still current, `conn.client_abort`/`is_exiting` false (unreadable -> treated as aborted), clips ready -> enqueue `(FIRST, [], phrase)` + all opus packets in one go. `cancel()` takes the same lock, so a reply can never interleave with a half-queued filler, and a fired timer is spent (generation bump): never twice per arm.
- Barge-in: `handleAbortMessage` clears queues (queued filler packets dropped) and sets `client_abort`; a timer still pending sees it and stays silent. Residual race (abort lands between the check and the put) is dropped by the sender's `client_abort` check.
- Emotion protocol: the filler is audio on the TTS queue, never LLM text, so `enforce_face_stream`/emoji enforcement never sees it; the face is already 🤔 from the turn-start thinking frame and the reply's own emoji frame follows. Its `sentence_start` text is the plain phrase (no emoji).
- Cache: clips rendered once per process (shared registry keyed by model/config/pitch/length/phrases) in a background thread started at first provider init (not on the connection path: Piper work froze the loop before, see test_piper_voice_cache). Own throwaway `OpusEncoderUtils` per clip so the live stream encoder state is untouched. Not ready yet -> no filler (logged).
- Wake greeting: skipped (greeting-only utterances) - "Good question..." before "How can I help?" is wrong. Slow tool turns with a `ProviderText` preamble keep both fillers ("Hmm... Let me check.") - acceptable.
- Config (under `TTS.LocalPiper.filler`): `enabled` true, `delay_ms` 600 (clamped 0-5000), `phrases` (ASCII-stripped, <=60 chars, <=16; no valid entry -> defaults). Bad values fall back to defaults with a log line; never raise into TTS init.

## DW Verification
No DW-IDs supplied in the dispatch prompt (brief only). Covered as brief items: timer fires only after delay / never twice / cancelled by reply and abort; cache rendered once; wiring into startToChat and the TTS thread with fakes; config defaults in both templates and render test; full gate.

## Prerequisites
- [x] files exist  - [x] deps available (tests stub piper/xiaozhi)

## Recommendation
BUILD
