# HermesVoiceLLM

xiaozhi LLM provider that makes the Hermes `stackchan` profile the robot's brain. AI-drafted (Claude Sonnet 5.5); human review pending.

```
ASR text -> split_room_view -> match_voice_intent (voice_intents.py, unchanged)
              |-- explicit tool phrasing -> stackchan_voice.tools.call -> speak its `say`
              `-- anything else          -> Hermes /v1/chat/completions (stream) -> TTS chunks
every chunk -> guard_tts_stream: one leading face emoji, Kid Mode filter (fail closed)
```

Select it with `selected_module.LLM: HermesVoiceLLM` and:

```yaml
LLM:
  HermesVoiceLLM:
    type: hermes_voice
    base_url: http://127.0.0.1:8650/v1
    api_key_env: API_SERVER_KEY     # NAME of the env var holding the Hermes API key
    timeout_s: 60                   # first reply text, and each later read
    kid_mode_default: false         # until the Kid Mode state file exists
```

In the container the provider needs: `voice_intents.py` (mount `custom-providers/pi_voice` and put it on `PYTHONPATH`), `stackchan_voice` (mount `hermes-mcp/voice`, `PYTHONPATH`), and for the memory tools `STACKCHAN_MEMORY_DIR` plus the Hermes memory dir mounted read-write. `deploy/pi/compose.yml` does all of this; on a workstation the sibling directories are found automatically.

## Behaviour

* **Direct tools.** `remember`, `memory_lookup`, `recall_person`, `play_song`, `take_photo`, `think_hard` run through `tools.call` (one call per turn, Hermes is not asked). The tool's `say` is spoken: face `😊` when `ok`, `😐` when not. A malformed result or an exception is "I couldn't do that."; a failure is never spoken as success. `think_hard` first speaks "Let me think hard about that." In Kid Mode `take_photo` is refused without calling the tool.
* **Hermes.** One Hermes conversation per xiaozhi connection: `X-Hermes-Session-Id: stackchan-<session id>`, and only `[system, user]` are sent (Hermes keeps the history, tool calls included). xiaozhi's prompt, the per-turn rules (`build_turn_suffix`) and the room view are in the system message, so stored user turns stay clean. Direct-tool turns are not in Hermes's history of that conversation.
* **Failures.** Hermes refused / timeout (no first reply text within `timeout_s`) / HTTP error / cut stream: a spoken fallback line (`HERMES_DOWN_LINES`), unless some text was already spoken.
* **Turns.** One turn at a time per session; a newer utterance supersedes an older one (a queued turn is skipped, a running one stops at its next chunk and closes its HTTP stream). xiaozhi closing the generator (barge-in) closes the stream too.
* **Kid Mode.** `DOTTY_KID_MODE_STATE` (default `/var/lib/dotty-bridge/state/kid-mode`): file absent gives `kid_mode_default`; a file that exists but is unreadable or not `true/false` turns the filter **on**.
* **Memory ownership.** The container runs as root; after `remember` / `remember_person` the provider hands the files in `STACKCHAN_MEMORY_DIR` back to the directory's owner, so Hermes (the Pi user) can still read and lock them.

## Hook points and the tool-use indicator

```python
provider.on_tool_started = lambda session_id, tool, label: ...   # a tool began (Hermes, or a direct call)
provider.on_reply_started = lambda session_id: ...               # first chunk of the reply goes to TTS
provider.on_turn_ended = lambda session_id: ...                  # the turn is over, however it ended
```

By default the three hooks drive `indicator.ToolIndicator` (config `tool_indicator: true`): the first tool of a turn lights the onboard LED (`STACKCHAN_INDICATOR_RGB`, default soft blue; off when the turn ends because stock firmware cannot read the colour back), sends the thinking face frame to the device that owns the session, and writes `STACKCHAN_ACTIVE_TOOL_FILE` for the dashboard chip. The LED goes through a one-thread worker so the voice turn never waits for it; a robot that is not connected is skipped; `tool_describe` / `tool_search` are quiet (LED yes, chip name no). `tool_filler` (default on) speaks "Let me check." once before a slow tool (`tool_filler_tools`, default fragments `web_`, `calendar_`, `anki_sync`).

Hermes tool signal (verified against the Pi's Hermes): during a streamed chat completion Hermes sends `event: hermes.tool.progress` frames, `{"tool","emoji","label","toolCallId","status":"running"}` then `{"tool","toolCallId","status":"completed"}`. Hermes lazy-loads MCP tools, so a turn first shows `tool: tool_describe`, then the real tool (`mcp__voice__memory_lookup`, ...). Tools whose name starts with `_` are not sent, and `platforms.api_server.tool_progress_events: false` would switch the frames off. `HermesClient` surfaces them as `ToolProgress`; the provider calls `on_tool_started` on `running` only. Exceptions in hooks are logged and swallowed.

## Files

`hermes_voice.py` (provider), `hermes_client.py` (HTTP + SSE, one error type), `indicator.py` (tool-use indicator), `tests/` (`pytest custom-providers/hermes_voice/tests`).
