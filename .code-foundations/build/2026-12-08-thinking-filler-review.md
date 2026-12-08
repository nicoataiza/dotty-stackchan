# Review: Thinking filler (R1-R8)

## Executed Results
- Targeted: ci-tests.sh (6 files) -> 200 passed, lint "All checks passed!" (ruff inside script)
- Full: ci-tests.sh -> 317 passed, 1 warning
- docker compose config: docker not installed here -> not run (NOT verified; test_compose_files_mount_the_filler_helper_next_to_piper_local checks the mount line in all 3 compose files)
- Probe (python -I, real ThinkingFiller): 200 cancel-vs-fire races -> filler packets always wholly precede the reply marker, never interleaved; double arm -> 1 fire, no leaked threads; bad config (None, 5, "x", NaN, -5, 1e9, junk phrases) -> safe defaults/clamp, no raise.

## Requirements
- R1 PASS. receiveAudioHandle.py startToChat arms right before _submit_chat; filler.py ThinkingFiller.arm/_fire; text thread cancels on first non-FIRST message (piper_local.py tts_text_priority_thread). Tests: test_fires_when_no_reply_arrived, test_reply_before_the_delay_means_no_filler, test_real_timer_fires_once_after_the_delay.
- R2 PASS. gen counter + lock; _fire emits whole clip under lock, cancel() takes same lock (probe + test_cancel_waits_for_a_filler_that_is_mid_queue, test_fired_filler_is_fully_queued_before_the_reply_sentence, test_never_twice_for_one_arm).
- R3 PASS. is_aborted checks conn.client_abort/is_exiting at fire time; exception -> treated as aborted; queued audio shares tts_audio_queue so abort clears it. startToChat clears client_abort before arming, so the stale-flag case cannot suppress a fresh turn. Tests: test_abort_before_the_delay_keeps_it_silent, test_unreadable_abort_state_counts_as_aborted, test_abort_and_exiting_flags_count_as_aborted.
- R4 PASS. FillerClips renders once per key in a daemon thread via _render_clip using the same _synth_pcm24k/_encode_pcm path (24 kHz, 60 ms frames, resample); private encoder, closed in finally; pick() returns None until ready; per-phrase failure skipped. Tests: test_clips_render_once_in_the_background_and_skip_failures, test_shared_clips_returns_one_instance_per_key..., test_rendered_clip_uses_a_private_encoder_and_closes_it, test_clip_that_will_not_render_is_logged_and_skipped.
- R5 PASS. Filler is audio only (FIRST tuple + opus packets onto tts_audio_queue); nothing goes through the LLM/emoji path; phrases ASCII-only (test_default_phrases_are_short_ascii_and_emoji_free). Reply handling untouched.
- R6 PASS. _wants_thinking_filler rejects injected, "[" markers, greeting-only words; arm placed after all early-return intent branches (wake/state/goodbye/help/dance/vision-with-description). Tests in test_thinking_filler_turn.py (greeting, injected, intent, marker cases).
- R7 PASS. parse_config never raises; enabled false -> _build_filler returns None, no timer or render (test_disabled_gives_no_filler_and_no_rendering); delay clamped 0-5000; phrases validated; templates carry defaults (test_templates_ship_the_thinking_filler_defaults).
- R8 PASS (with compose caveat). text_to_speak refactor: same frame/EOS logic via _encode_pcm, no-audio and exception paths preserved (test_text_to_speak_*, test_no_audio_warns..., test_synth_failure...; existing clause/voice-cache tests pass). Mount line present in deploy/pi/compose.yml, docker-compose.yml.template, compose.all-in-one.yml; filler.py is a tracked repo file so it exists wherever the tree is rsynced (no directory-creation hazard); quickstart, standalone-pi and CHANGELOG document it. `docker compose config` not executed (no docker).

## Edge cases
- Timer vs text thread race: handled (shared lock + generation); probe confirmed.
- New turn arming while previous pending: arm() drops old timer, bumps gen (test_rearm_supersedes_the_previous_timer).
- Close with pending timer: TTSProvider.close() cancels (test_close_cancels_the_pending_timer); daemon one-shot timers, no per-turn thread leak (active_count==1 after fires).
- Exceptions in callback: emit/is_aborted/pick guarded; log only, one line per fire.
- Shared clip cache: dict under _SHARED_LOCK; _clips.append from the single render thread, pick copies list (safe under GIL); one phrase failing is skipped.
- Mount path: see R8.

## Correctness dimensions
Concurrency PASS; Error handling PASS; Resources PASS (encoder closed, daemon timers, cache bounded by MAX_PHRASES per key); Boundaries PASS (empty/None/NaN/neg/huge config traced); Security N/A (no untrusted input beyond operator config, validated).

## Notes (non-blocking)
- A pending timer from an aborted turn is not cancelled by a subsequent non-filler turn (greeting/intent) or /admin/say clearing client_abort inside the 600 ms window; would need an abort+new utterance in <600 ms. Low.
- An LLM turn that fails before enqueuing any TTS message still plays the filler. Minor.
- FillerClips._clips appended without lock (safe in CPython).
- docs/quickstart.md lists the clause_chunker target path inconsistently (pre-existing).
- Untracked uv.lock and discovery file are not part of the reviewed change.

**Verdict: PASS**
