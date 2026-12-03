<!-- base-commit: 93cbdb6 -->
<!-- generated: 2026-12-03 -->
<!-- AI-drafted (Claude Opus 5.5) from a scan of this repo; human review pending. -->

# Code Standards

Conventions for the Python side of Dotty (xiaozhi custom providers, tests, dashboard). `CLAUDE.md` is the architecture reference, and its AI-transparency rules are binding.

## 1. Forbidden Patterns

| Don't | Why | Do instead |
|---|---|---|
| Let a logging, dashboard-report or memory call raise into a voice turn | A failed side effect must never silence the robot | `except Exception:  # logging must never break a voice turn` (`custom-providers/pi_voice/pi_voice.py:117`) |
| Let a kid-mode read fail open | Safety toggle | Fall back to `DOTTY_KID_MODE`, which defaults to **on** (`openai_compat.py:_read_kid_mode`) |
| Yield whitespace or text before the leading emoji | Firmware parses the first glyph into a face | Use `enforce_face_stream` / `_enforce_leading_emoji` |
| Append long rules to every user turn | Stopped small models from calling tools (2026-10-20 A/V run) | Put HARD CONSTRAINTS in the system prompt (`pi_voice.py:_turn_rules`) |
| Hard-code hosts, keys or model IDs | Repo uses placeholders | `<XIAOZHI_HOST>` and similar placeholders, env vars, `data/.config.yaml` |
| Overwrite `data/.config.yaml` wholesale | Breaks user overrides | Merge keys |
| Fuzzy-match voice intents | False tool calls | Anchored regexes only; questions and negations fall through (`voice_intents.py` docstring) |

## 2. Code Examples

**Container-only imports get a dev fallback, so modules stay unit-testable outside xiaozhi:**
```python
try:
    from config.logger import setup_logging
except ImportError:  # pragma: no cover — only on dev workstation
    ...
```
Why: providers import `config.*` and `core.*`, which exist only inside the xiaozhi image.

**Pure logic lives in its own dependency-free module:**
`voice_intents.py` has no xiaozhi or pi imports and exposes `match_voice_intent(text) -> VoiceIntent | None`. Why: it can be reused across brains and tested with plain `unittest`.

## 3. Error Handling

- Use a typed client error at the transport boundary (`PiClientError`), caught in the provider and turned into a spoken fallback, never a crash.
- Side effects (dashboard POSTs, log forwarding) are fire-and-forget on a thread, with `except Exception` and a log line.
- Missing model files raise `FileNotFoundError` at provider `__init__` with the fix in the message (`custom-providers/asr/sensevoice_onnx.py`: "run `make fetch-models`").

## 4. Imports & Dependency Direction

- `custom-providers/<name>/` → may import xiaozhi `core.*` / `config.*` (guarded as above) and its own siblings. Never imports `bridge/` or `dotty-behaviour/`.
- Cross-service calls go over HTTP (`/xiaozhi/admin/*`, `dotty-behaviour :8090`), not imports.
- Use `from __future__ import annotations` in new modules (see `voice_intents.py`).

## 5. Testing Patterns

- Framework: `pytest` running `unittest.TestCase` classes. Gate: `make check` (ruff `E,F` + `pytest --cov-fail-under=56`).
- Tests for providers stub container modules in `sys.modules` **before** loading by path, then restore them so they don't leak into sibling tests. Exemplar: `tests/test_openai_compat.py`.
- Provider-local tests sit beside the provider: `custom-providers/pi_voice/tests/`. They add the provider dir to `sys.path`.
- Table-driven cases (`ROUTED = [(utterance, VoiceIntent(...)), ...]`) for parsers. Exemplar: `custom-providers/pi_voice/tests/test_voice_intents.py`.
- Fake subprocess or HTTP rather than real services (`tests/test_pi_client.py`).
- A new provider dir must be added to `make test` paths and `[tool.coverage.run].source`.

## 6. Naming Conventions

- Provider dirs and files: `snake_case` (`pi_voice/pi_voice.py`). Class names follow the xiaozhi selection key (`PiVoiceLLM`, `OpenAICompat`, `LocalPiper`, `SenseVoiceOnnx`).
- Private helpers: leading underscore, module-level (`_read_kid_mode`, `_turn_rules`).
- Env vars: `DOTTY_*` (`DOTTY_KID_MODE`, `DOTTY_KID_MODE_STATE`).
- Issue numbers are cited in comments and docstrings (`(#165)`), as are dated incident notes.

## 7. File Organization

- New xiaozhi provider → `custom-providers/<name>/` with `__init__.py`, `<name>.py`, `README.md`, `tests/`.
- Upstream xiaozhi overrides → `custom-providers/xiaozhi-patches/` (keep upstream structure; E402 allowed).
- Docs → `docs/<topic>.md`; behaviour or state changes must agree with `docs/modes.md`.
- Persona prompts → `personas/`.

## 8. Technology Decisions

- Python 3.10 target inside the xiaozhi image (`ruff target-version = "py310"`), even though hosts may run 3.13.
- ASR is sherpa-onnx SenseVoice int8 (no PyTorch, #135). TTS is Piper `piper-tts==1.8.0`. Pins live in `Dockerfile`.
- The xiaozhi base image is pinned by digest (`Dockerfile:2`).
- Streaming contract: an LLM provider's `response()` is a **sync generator of text deltas**, which xiaozhi pipes straight to TTS.
- Every response must start with a face emoji (see CLAUDE.md, Emotion/Expression Protocol).

## 9. Exemplar Files

| Task | Look at |
|---|---|
| LLM provider over HTTP | `custom-providers/openai_compat/openai_compat.py` |
| Pure parser + table tests | `custom-providers/pi_voice/voice_intents.py`, `tests/test_voice_intents.py` |
| Provider with turn serialisation + direct tool dispatch | `custom-providers/pi_voice/pi_voice.py` |
| Stubbing container imports in tests | `tests/test_openai_compat.py` |
| Local model provider | `custom-providers/asr/sensevoice_onnx.py` |
| Stdio MCP server (Hermes style, external ref) | `../nous-girl-stackchan/server/addons/local-memes/hermes/nousgirl_localmeme_mcp.py` |
