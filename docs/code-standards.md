<!-- base-commit: 5663a69 -->
<!-- generated: 2026-12-06; updated 2026-12-07 -->
<!-- AI-drafted (Claude Opus 5.5) from a scan of this repo; human review pending. -->

# Code Standards

Conventions for Dotty/Jenny: the Python side (xiaozhi custom providers, Hermes MCP tool servers, tests, dashboard) and the robot firmware patches (`deploy/robot/nous-girl-build/`). `CLAUDE.md` is the architecture reference, and its AI-transparency rules are binding.

## 1. Forbidden Patterns

| Don't | Why | Do instead |
|---|---|---|
| Let a logging, dashboard-report or memory call raise into a voice turn | A failed side effect must never silence the robot | `except Exception:  # logging must never break a voice turn` (`custom-providers/pi_voice/pi_voice.py:117`) |
| Let a kid-mode read fail open | Safety toggle | Fall back to `DOTTY_KID_MODE`, which defaults to **on** (`openai_compat.py:_read_kid_mode`) |
| Yield whitespace or text before the leading emoji | Firmware parses the first glyph into a face | Use `enforce_face_stream` / `_enforce_leading_emoji` |
| Append long rules to every user turn | Stopped small models from calling tools (2026-10-20 A/V run) | Put HARD CONSTRAINTS in the system prompt (`pi_voice.py:_turn_rules`) |
| Hard-code hosts, keys or model IDs | Repo uses placeholders | `<XIAOZHI_HOST>` and similar placeholders, env vars, `data/.config.yaml` |
| Overwrite `data/.config.yaml` wholesale | Breaks user overrides | Merge keys |
| Edit the firmware tree in place or commit a built tree | `build.sh` rebuilds from pristine dj7 every time | Change a `*.patch` in `deploy/robot/nous-girl-build/`; build into a new empty `work-*` dir |
| Flash the robot without the owner's go in that session | They fear bricking it | `flash_firmware.py --plan` (read-only), then `--update --backup-now` only on an explicit go |
| Raise out of an MCP tool's `call()` | A tool failure must never silence a voice turn | `_ToolError(say, **data)` inside, `{"ok","say","data"}` out (`hermes-mcp/robot/stackchan_robot/tools.py:call`) |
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

**Firmware logic that can be tested on the host goes in a pure header the patch creates:**
`focus-timer-overlay.patch` adds `hg_timer_logic.h` (no ESP-IDF includes); `host-tests/test_hg_timer.cc` includes it with a tiny `CHECK` macro, and `tests/test_focus_timer_firmware_patch.py` extracts the header from the patch with `new_file()` and compiles it with `g++ -std=c++17 -Wall -Wextra -Werror -fsanitize=address,undefined`. Why: the tested code is byte-for-byte the code that gets built, without a device.

## 3. Error Handling

- Use a typed client error at the transport boundary (`PiClientError`), caught in the provider and turned into a spoken fallback, never a crash.
- Side effects (dashboard POSTs, log forwarding) are fire-and-forget on a thread, with `except Exception` and a log line.
- MCP tools: input is cleaned at a barricade (`_clean`), every network step shares one `_Deadline`, and refusals are `_fail(say, error=...)` with a speakable `say`.
- Firmware: on-device failures log `ESP_LOGE/W` with times and return an error to the caller (`take_photo: capture failed twice (N ms)`); never block forever on a device call.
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
- Firmware patches are tested from Python by reading the patch text: `files()`, `added()`, `removed()`, `hunk()` and `new_file()` helpers (`tests/test_perf_diag_patches.py`, `tests/test_focus_timer_firmware_patch.py`). They pin shape (which files a patch may touch) and safety rules, and skip with `pytest.mark.skipif` when `g++` is missing. `NOUS_GIRL_CHECKOUT` enables the "applies cleanly to pristine dj7" check.
- On-robot results are evidence from the serial log (read-only), quoted in `docs/nous-girl-firmware.md` with the image's `SHA256SUMS` hash.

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
- Hermes MCP tool server → `hermes-mcp/<name>/stackchan_<name>/{tools.py,server.py}` + `tests/` + `README.md`; `tools.py` is stdlib + `requests` only, `server.py` is the thin MCP wrapper.
- Robot firmware change → a new `deploy/robot/nous-girl-build/<feature>.patch`, a `--no-<feature>-patch` switch and its place in the apply order in `build.sh`, host tests in `host-tests/`, Python checks in `tests/test_<feature>_patch.py`, and a numbered section in `docs/nous-girl-firmware.md` (images, hashes, flash and rollback commands, what to check in the serial log).
- New robot MCP tool the server or dashboard calls → the tool in its `*.patch`, its schema in `docs/nous-girl-firmware-tools.json`, and an entry in `MCP_CALL_TOOLS` (+ `_MCP_CALL_REQUIRED` / `_MCP_CALL_RANGES`) in `custom-providers/xiaozhi-patches/device_command.py`; callers go through `/xiaozhi/admin/mcp-call`, which answers 409 when the robot does not advertise it (`is_advertised`). Exemplar: `self.camera.stream` (`camera-stream.patch`).
- Host-only Pi work the containers cannot do (hardware, root services) → a small script in `deploy/pi/` run by a user systemd unit that `install.sh` creates, exchanging files with the dashboard through a mounted `data/` subdirectory (`pi-health.sh` → `data/health/`).
- Built images → `~/stackchan-fw-build/out/<name>-runN/` via `collect.sh` (never overwritten); robot backups → `~/stackchan-robot-backup/<timestamp>/`.

## 8. Technology Decisions

- Python 3.10 target inside the xiaozhi image (`ruff target-version = "py310"`), even though hosts may run 3.13.
- ASR is sherpa-onnx SenseVoice int8 (no PyTorch, #135). TTS is Piper `piper-tts==1.8.0`. Pins live in `Dockerfile`.
- The xiaozhi base image is pinned by digest (`Dockerfile:2`).
- Streaming contract: an LLM provider's `response()` is a **sync generator of text deltas**, which xiaozhi pipes straight to TTS.
- Every response must start with a face emoji (see CLAUDE.md, Emotion/Expression Protocol).
- Firmware: Nous-Girl v3.6.7-dj7 (xiaozhi-esp32 2.5.0 base) built with ESP-IDF v6.1 at `~/esp/esp-idf-v6.1`, board `m5stack-core-s3`, 16 MB layout `nous-girl-16m_hg36`. `sdkconfig` and `dependencies.lock` must not change during a build (`build.sh` checks).
- Robot internal SRAM is the scarce resource (steady 55-65 KB free, boot dip to ~0.6 KB while the wake-word model loads); big buffers go to PSRAM (`MALLOC_CAP_SPIRAM`, task stacks in PSRAM).
- Hermes brain on the Pi: provider `deepseek`, model `deepseek-flash`; photos are described by DeepSeek from the MCP tool, not by xiaozhi.

## 9. Exemplar Files

| Task | Look at |
|---|---|
| LLM provider over HTTP | `custom-providers/openai_compat/openai_compat.py` |
| Pure parser + table tests | `custom-providers/pi_voice/voice_intents.py`, `tests/test_voice_intents.py` |
| Provider with turn serialisation + direct tool dispatch | `custom-providers/pi_voice/pi_voice.py` |
| Stubbing container imports in tests | `tests/test_openai_compat.py` |
| Local model provider | `custom-providers/asr/sensevoice_onnx.py` |
| Stdio MCP server (Hermes style) | `hermes-mcp/robot/stackchan_robot/tools.py` + `server.py` |
| Hermes voice provider (direct tools + streaming) | `custom-providers/hermes_voice/hermes_voice.py` |
| Firmware patch + host test + patch test | `focus-timer-overlay.patch`, `host-tests/test_hg_timer.cc`, `tests/test_focus_timer_firmware_patch.py` |
| Firmware build / flash | `deploy/robot/nous-girl-build/build.sh`, `deploy/robot/flash_firmware.py`, `docs/nous-girl-firmware.md` §11, §15 |
