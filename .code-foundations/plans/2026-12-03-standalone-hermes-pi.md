# Plan: Standalone Hermes StackChan on one Raspberry Pi 5
**Created:** 2026-12-03
**Status:** in-progress
**Started:** 2026-12-04 00:02
**Current Phase:** 8
**Complexity:** complex
**Review cadence:** 2
**Check-ins:** checkpoints
---
## Context
Research: `~/projects/stackchan/.code-foundations/research/2026-12-03-standalone-agentic-stackchan.md` (Phase 0 results, §4).

**Problem:** the StackChan has no standalone brain. Dotty's voice stack depends on a `dotty-pi` agent and a separate llama-swap GPU host. We want everything on one Raspberry Pi 5 (4 GB) with Hermes as the brain. Phase 0 showed it fits in memory (2.6 GB free at peak), but voice is too slow: 3.19 s median from end of speech to first audio on DeepSeek direct with `low` reasoning, against a 2.5 s target.

**Success criteria**
1. A StackChan Hermes profile with only the tools the robot needs, and a much smaller prompt than 11.1k tokens per turn.
2. The benchmark (unique prompts) shows < 2.5 s median and < 4 s p95 to first audio, < 3 GB steady RAM, no swap, no throttling. If not, stop and report.
3. `HermesVoiceLLM`: explicit phrasings go straight to their tool, everything else streams from Hermes. Keeps the leading-emoji face rule and the switchable output filter (Kid Mode off by default).
4. The 7 voice tools work through one Hermes MCP server, with remember and recall on Hermes memory.
5. A robot-tools MCP server controls whatever the stock firmware supports (face/state, LEDs, head, photo → remote vision).
6. The Pi deployment is reproducible: compose for the voice server, a systemd user service for Hermes, health checks and restart on failure.
7. The real robot (stock M5 firmware, not flashed), pointed at the Pi, holds a multi-turn conversation, remembers a fact across sessions, and obeys a robot-tool command.

## Constraints
- One Pi 5 with 4 GB (`<PI_USER>@<PI_HOST>`). No Proxmox, no RTX 3090, no local LLM, no PyTorch at runtime.
- Hermes is the only agent runtime. Model: DeepSeek API direct, Hermes provider `deepseek`, model `deepseek-flash`, reasoning `low`. Never switch to another model without asking the owner.
- **Never flash the robot.** It runs stock M5 firmware and is only pointed at the Pi (OTA/WebSocket URL).
- Secrets live only in `.env` files on the Pi (mode 600), never in git, logs or chat. The repo uses placeholders.
- Branch `feat/standalone-hermes` on `nicoataiza/dotty-stackchan`. Follow `docs/code-standards.md` and the `AI_TRANSPARENCY.md` rules (Co-Authored-By trailer, AI-drafted docs marked). Never merge to `main` unattended.
- Reuse `custom-providers/pi_voice/voice_intents.py` unchanged.
- Memory goes into Hermes's own memory; `brain.db` is not carried over.
- Kid Mode is off by default. The blocked-words output filter stays switchable and fails closed when its state is unreadable.
- Steps that need sudo on the Pi, or a human at the robot, are handed to the owner as exact commands. Don't guess them.

## Chosen Approach
**A: thin Hermes provider + deterministic router + Hermes MCP tool servers.** xiaozhi (Dotty's patched server) → `HermesVoiceLLM` runs `voice_intents.py` first; on a match it calls the tool directly, otherwise it streams from Hermes's OpenAI-compatible API. Voice tools and robot tools are Hermes stdio MCP servers that reach the robot through Dotty's `/xiaozhi/admin/*` routes. Phase 2 starts with stock `OpenAICompat` → Hermes (approach B) to measure first. **Fallback:** if Phase 1 or Phase 6 can't meet the latency gate, stop and report. Approach C (xiaozhi runs the loop, Hermes as a tool) is the documented next option, and choosing it is the owner's decision.

## Rejected Approaches
- **B, stock `OpenAICompat` only:** kept as Phase 2's interim step, but on its own it risks missed explicit tool calls ("remember that…") and has no direct-dispatch path.
- **C, xiaozhi loop with Hermes as a tool:** fastest, but Hermes would no longer be the brain, which breaks the owner's constraint.

---
## Implementation Phases

### Phase 1: StackChan Hermes profile + latency gate
**Skills:** code-foundations:performance-optimization, code-foundations:cc-defensive-programming
**Model:** sonnet
**Gate:** Standard
**Depends on:** none | **Unlocks:** Phase 2, Phase 3
**File scope:** `hermes-profile/stackchan/**`, `hermes-profile/install.sh`, `scripts/pi-bench/**`, `docs/pi-bench/**`, `Makefile`, `pyproject.toml`
**Security-sensitive:** yes -- creates the profile's API-server key and reads provider keys on the Pi
**Rollback:** stop the `stackchan` gateway; restart `hermes gateway run` on the default profile (current DeepSeek direct config); the originals are backed up as `~/stack-test/config.yaml.orig` and `config.yaml.openrouter`.

**Goal:** Create a reproducible `stackchan` Hermes profile with a short SOUL, allow-listed toolsets only and DeepSeek direct `low`. Measure how much prompt size and latency drop against the default profile. Prepare the test wiring for the new code dirs.

**Scope:**
- IN: profile template (SOUL.md with the emoji-first face rule, config overlay, `.env.example` with names only) plus an idempotent `hermes-profile/install.sh` that creates or updates the profile on the Pi and merges every `hermes-profile/mcp/*.yaml` into the profile's `mcp_servers` and appends every `hermes-profile/soul/*.md` to SOUL.md between idempotent markers. Benchmark scripts move into the repo (`voice_bench.py` with 40 unique prompts, `ttft.py`, `Dockerfile.bench`), along with short 1–3 s ASR clips and a per-turn prompt-token readout. `make test` and coverage source extended to `hermes-mcp/` and `custom-providers/hermes_voice/`, tolerant of missing dirs.
- OUT: MCP servers (Phases 3 and 4); the xiaozhi deploy (Phase 2).

**Constraints:** the default Hermes profile config stays untouched. The API server binds 127.0.0.1 only, and consumers reach it via host networking (Phase 2).
**Edge cases:** Hermes CLI flags may differ from the docs, so discover them with `--help`. A rerun when the profile exists must be idempotent. A DeepSeek 401/429 is reported, never retried endlessly. Cache hits (identical repeated reply text) are flagged and excluded.

**Produces:** profile `stackchan` (`~/.hermes/profiles/stackchan/`) serving `POST http://127.0.0.1:8650/v1/chat/completions` (model `hermes-agent`, `Authorization: Bearer $API_SERVER_KEY` from that profile's `.env`); `hermes-profile/install.sh`; overlay convention `hermes-profile/mcp/<name>.yaml` → `mcp_servers.<name>`; `scripts/pi-bench/voice_bench.py` (env `TURNS`, `VAD_SILENCE_S`, `PROMPTS_FILE`; prints median/p95/max per stage and peak RSS); `docs/pi-bench/<date>-profile.md`.

**Done when:**
- [ ] DW-1.1: on the Pi, `stackchan` reports provider `deepseek`, model `deepseek-flash` and a `low` reasoning override.
- [ ] DW-1.2: the profile's enabled toolsets equal the allow-list in `hermes-profile/stackchan/` (printed by the install script), and per-turn prompt tokens are reported below the 11,107 baseline.
- [ ] DW-1.3: the benchmark (40 unique prompts, short clips, cache hits excluded) records the median, p95 and max to first audio, plus peak RSS, in the dated report.
- [ ] DW-1.4: the report states go (median projected < 2.5 s with clause-level TTS) or no-go, with the stage breakdown. On no-go, build stops and asks the owner.
- [ ] DW-1.5: `git grep` finds no key values, and every `.env` under `~/.hermes` on the Pi is mode 600.
- [ ] DW-1.6: running `install.sh` twice leaves the profile config unchanged (diff empty).

**Difficulty:** MEDIUM
**Uncertainty:** how far a toolset allow-list shrinks Hermes's fixed prompt.

### Phase 2: Pi voice server + stock-robot hookup
**Skills:** code-foundations:cc-defensive-programming, code-foundations:performance-optimization
**Model:** sonnet
**Gate:** Standard
**Depends on:** Phase 1 | **Unlocks:** Phase 4, Phase 5, Phase 6
**File scope:** `deploy/pi/**`, `custom-providers/piper_local/**`, `custom-providers/xiaozhi-patches/**`, `tests/test_piper_clause*.py`, `docs/stock-firmware-tools.json`, `docs/standalone-pi.md`, `docs/pi-bench/**`
**Security-sensitive:** yes -- admin-route token, LAN-exposed ports, secrets in env files
**Rollback:** the owner records the robot's original server/OTA URL before changing it and restores it through the stock settings. `docker compose down` plus `systemctl --user disable --now hermes-gateway-stackchan` removes the deploy.

**Goal:** Run Dotty's xiaozhi server on the Pi with SenseVoice ONNX, Piper starting at the first clause and stock `OpenAICompat` → Hermes. Run Hermes as a systemd user service. Point the unflashed robot at the Pi and capture what the stock firmware exposes.

**Scope:**
- IN: `deploy/pi/compose.yml` (arm64, Dotty's pinned image plus only the needed layers, `network_mode: host` so it can reach Hermes on 127.0.0.1, health check, `restart: unless-stopped`); a Pi `.config.yaml` overlay (SenseVoiceOnnx int8 at 2 threads, LocalPiper, Silero VAD, OpenAICompat → Hermes, admin token from env); a systemd user unit for the gateway on `stackchan`, plus a linger step handed to the owner; clause-level first chunk in `piper_local`, where the first chunk ends at the first `, ; : —` once it has ≥ 3 words, and later chunks stay per sentence; owner steps for pointing the stock robot at the Pi; a device tool capture through `/xiaozhi/admin/mcp-call` into the manifest; a benchmark run.
- OUT: flashing; `dotty-pi`, `dotty-behaviour` and `bridge.py` (off); the new provider (Phase 5).

**Edge cases:** the stock firmware rejects the custom OTA URL, so stop and report (never flash). The device WebSocket closes between sessions. Missing admin token, so routes fail closed. A Pi reboot. `play_song` needs fluidsynth and the soundfont, so record the image cost.

**Produces:** a voice loop at `ws://<PI_IP>:8000/xiaozhi/v1/` with OTA at `http://<PI_IP>:8003/xiaozhi/ota/`; admin routes `http://<PI_IP>:8003/xiaozhi/admin/*`, which are LAN-reachable and require header `X-Admin-Token: $DOTTY_ADMIN_TOKEN` (in `deploy/pi/.env`, mode 600); `docs/stock-firmware-tools.json` = `[{"name", "description", "inputSchema"}]` reported by the device; `docs/pi-bench/<date>-openaicompat.md` (the baseline for Phase 5).

**Done when:**
- [ ] DW-2.1: after a Pi reboot, the voice server's health check and Hermes `/health` both return 200 within 2 minutes, with no manual steps.
- [ ] DW-2.2: the stock robot connects to the Pi and completes one spoken exchange answered by Hermes (gateway log shows the turn).
- [ ] DW-2.3: `docs/stock-firmware-tools.json` lists the device's tools as captured from the robot.
- [ ] DW-2.4: unit tests show that the first Piper chunk ends at the first clause boundary at ≥ 3 words, and fall back to sentence chunking otherwise.
- [ ] DW-2.5: `/xiaozhi/admin/*` returns 401 with no token or a wrong token.
- [ ] DW-2.6: steady RAM < 3 GB, swap 0, with the voice server and Hermes idle for 10 minutes.
- [ ] DW-2.7: a benchmark run with `OpenAICompat` → `stackchan` is recorded (median/p95/max) in `docs/pi-bench/`.

**Difficulty:** HIGH
**Uncertainty:** whether the stock firmware allows a custom server without flashing, and which device tools it exposes.

### Phase 3: Voice-tools MCP server
**Skills:** code-foundations:aposd-designing-deep-modules, code-foundations:cc-defensive-programming
**Model:** sonnet
**Gate:** Standard
**Depends on:** Phase 1 | **Unlocks:** Phase 5
**File scope:** `hermes-mcp/voice/**`, `hermes-profile/mcp/voice.yaml`
**Security-sensitive:** yes -- tool arguments come from untrusted speech and model output

**Goal:** Port Dotty's 7 voice tools (`dotty-pi-ext/src/tools/*.ts`) into a Python tool library plus a thin stdio MCP wrapper, registered in `stackchan`, with remember and recall on Hermes memory.

**Scope:**
- IN: package `hermes-mcp/voice/stackchan_voice/` with `tools.py` (dependency-light: stdlib + `requests`, no `mcp`) and `server.py` (MCP wrapper, `uv run --with 'mcp>=1.2,<2'`, Nous-Girl style); the 7 tools: remember family and `memory_lookup` on Hermes memory, `think_hard` = DeepSeek direct at higher reasoning with a timeout, `play_song` = `/xiaozhi/admin/songs` → `play-asset`, `take_photo` = `/xiaozhi/admin/take-photo` → remote vision; `--selftest`; overlay `hermes-profile/mcp/voice.yaml`. Admin routes are exercised **against fakes only** here (their contract comes from Dotty's existing `http_server.py`). Real-route checks happen in Phase 6.
- OUT: robot-control tools; `brain.db`.

**Constraints:** tool and argument names match Dotty's TS tools exactly. Secrets plumbing: `voice.yaml`'s `env:` references the `stackchan` profile `.env` (`DOTTY_ADMIN_URL`, `DOTTY_ADMIN_TOKEN`, `DEEPSEEK_API_KEY`); the xiaozhi container gets the same names through compose `env_file` (Phase 5). Every file stays mode 600. When the memory assumption is verified, record how memory is reached from inside the xiaozhi container (mount or HTTP) in the README, because Phase 5 depends on it.
**Edge cases:** an empty fact, an oversized one (cap 500 chars) or one phrased as a question. Unknown person or song gives a friendly "not found". `think_hard` timeout. Admin unreachable or 401. Photo rate limit of 1 per 5 s.

**Produces:**
- MCP server `stackchan-voice`, with tools `remember(fact: str)`, `remember_person(name: str, fact: str)`, `recall_person(name: str)`, `memory_lookup(query: str)`, `think_hard(question: str)`, `play_song(name: str)` and `take_photo()`.
- Every tool returns `{"ok": bool, "say": str, "data": dict}`.
- Python API `stackchan_voice.tools.call(tool: str, args: dict, timeout_s: float = 8.0) -> dict`, with the same shape. It's importable once `hermes-mcp/voice` is on `sys.path`, and is configured only by env (`DOTTY_ADMIN_URL`, `DOTTY_ADMIN_TOKEN`, `DEEPSEEK_API_KEY`, plus memory settings listed in its README).

**Done when:**
- [ ] DW-3.1: `hermes -p stackchan mcp test stackchan-voice` lists all 7 tools with the schemas above.
- [ ] DW-3.2: a fact stored with `remember` in one Hermes session is returned by `memory_lookup` in a new session (on the Pi).
- [ ] DW-3.3: unit tests cover every tool against fake admin and memory backends, including not-found, timeout, 401, oversized-fact, question-fact and rate-limit paths.
- [ ] DW-3.4: `--selftest` passes offline on the Pi.
- [ ] DW-3.5: `stackchan_voice.tools` imports with no `mcp` package installed (test asserts it).

**Difficulty:** MEDIUM
**Uncertainty:** how an MCP server reads and writes Hermes memory (Assumptions).

### Phase 4: Robot-tools MCP server
**Skills:** code-foundations:cc-defensive-programming, code-foundations:aposd-designing-deep-modules
**Model:** sonnet
**Gate:** Standard
**Depends on:** Phase 2 | **Unlocks:** Phase 6
**File scope:** `hermes-mcp/robot/**`, `hermes-profile/mcp/robot.yaml`, `hermes-profile/soul/robot.md`
**Security-sensitive:** yes -- the LLM drives physical actuators and the camera

**Goal:** Give Hermes an allow-listed set of robot tools, built only on commands in `docs/stock-firmware-tools.json`, reached through Dotty's admin routes.

**Scope:**
- IN: candidates `robot_face`, `robot_lights`, `robot_look`, `robot_what_do_you_see`, `robot_status`. Each one is included only if the manifest supports it; otherwise it's listed as unsupported. SOUL snippet `hermes-profile/soul/robot.md`, which `install.sh` appends.
- OUT: dances, music modes, radio, memes; any generic pass-through.

**Constraints:** shaped like Nous-Girl's `stackchan_mcp.py` (clamps, refusals, no pass-through), but calls Dotty's `/xiaozhi/admin/*` routes, not the hg bridge.
**Edge cases:** out-of-range values are clamped. Robot offline. A manifest tool fails on the device. Photo rate limit.

**Produces:**
- MCP server `stackchan-robot`, a subset of:
  - `robot_face(emotion: Literal[smile, laugh, sad, surprise, thinking, angry, neutral, love, sleepy])`
  - `robot_lights(color: str | None, brightness: int 0–80, off: bool)`
  - `robot_look(yaw: int −90..90, pitch: int 3..85)`
  - `robot_what_do_you_see(question: str ≤ 300)`
  - `robot_status()`
- Each tool returns `{"ok": bool, "say": str}`.
- The supported/unsupported table is in `hermes-mcp/robot/README.md`.

**Done when:**
- [ ] DW-4.1: every included tool maps to a manifest command, and every excluded candidate is listed with a reason.
- [ ] DW-4.2: unit tests cover clamping (below/at/above), unknown-value refusal, offline robot, device-side failure and rate limit, against a fake admin route.
- [ ] DW-4.3: `hermes -p stackchan mcp test stackchan-robot` lists exactly the included tools.

**Difficulty:** MEDIUM
**Uncertainty:** the stock firmware may expose few robot commands.

### Phase 5: `HermesVoiceLLM` provider
**Skills:** code-foundations:aposd-designing-deep-modules, code-foundations:cc-defensive-programming, code-foundations:cc-control-flow-quality
**Model:** sonnet
**Gate:** Standard
**Depends on:** Phase 2, Phase 3 | **Unlocks:** Phase 6
**File scope:** `custom-providers/hermes_voice/**`, `deploy/pi/**`, `docs/pi-bench/**`
**Security-sensitive:** yes -- untrusted speech input reaches tool dispatch

**Goal:** Add a thin xiaozhi LLM provider. It strips the room-view marker and runs `voice_intents.match_voice_intent`. On a match it calls `stackchan_voice.tools.call` directly; otherwise it streams from Hermes. It keeps Dotty's face, serialisation and filter guarantees.

**Scope:**
- IN: `custom-providers/hermes_voice/` (provider, README, tests). Imports `voice_intents.py` from the mounted `pi_voice/` dir and `stackchan_voice.tools` from the mounted `hermes-mcp/voice/` dir. Compose gets read-only mounts for both plus `PYTHONPATH`. Also: per-session turn serialisation (newer turn supersedes); `enforce_face_stream`; the switchable output filter (Kid Mode off by default, fail closed on an unreadable state file); one Hermes conversation per device; selection in the Pi overlay; a benchmark run.
- OUT: removing `pi_voice`; dashboard changes.

**Constraints:** Hermes is reached only over its HTTP API (no Hermes code imported in-process). `voice_intents.py` stays byte-identical.
**Edge cases:** Hermes down or slow. Tool failure, which is never claimed as success. Barge-in or abort mid-stream. Empty ASR text. `[ROOM_VIEW]` prefix. Superseded turn.

**Produces:** `class LLMProvider(LLMProviderBase)` in `custom-providers/hermes_voice/hermes_voice.py`, with `response(self, session_id, dialogue, **kwargs) -> Iterator[str]`. It's selected by `selected_module.LLM: HermesVoiceLLM`, with config `LLM.HermesVoiceLLM.{type: hermes_voice, base_url, api_key_env, timeout_s, kid_mode_default: false}`.

**Done when:**
- [ ] DW-5.1: every `ROUTED` case from `test_voice_intents.py` triggers exactly one direct `tools.call` (fake), and non-routed and negated/question text streams from a fake Hermes.
- [ ] DW-5.2: the first delta starts with a face emoji on the normal, tool, fallback and empty-input paths.
- [ ] DW-5.3: Hermes connection refused, timeout or HTTP 500 → a spoken fallback within `timeout_s`; a failed tool → an honest failure line.
- [ ] DW-5.4: filter tests: off by default; on blocks the configured words; an unreadable state file → on (fail closed).
- [ ] DW-5.5: `make check` passes with coverage including `custom-providers/hermes_voice` and `hermes-mcp`.
- [ ] DW-5.6: `git diff --exit-code origin/main -- custom-providers/pi_voice/voice_intents.py` is clean.
- [ ] DW-5.7: a Pi benchmark with `HermesVoiceLLM` shows a median no more than 0.1 s worse than the DW-2.7 baseline, recorded in `docs/pi-bench/`.

**Difficulty:** MEDIUM
**Uncertainty:** low; the patterns exist in `pi_voice.py` and `openai_compat.py`.

### Phase 6: Dotty dashboard on the Pi (with Hermes memory management)
**Skills:** code-foundations:cc-defensive-programming, code-foundations:aposd-designing-deep-modules
**Model:** sonnet
**Gate:** Standard
**Security-sensitive:** yes -- LAN-exposed web UI, login, writes to the robot's memory, admin token use
**Depends on:** Phase 4, Phase 5 | **Unlocks:** Phase 8
**File scope:** `bridge.py`, `bridge/**`, `deploy/pi/**`, `tests/test_dashboard_pi*.py`, `tests/test_hermes_memory_admin*.py`, `docs/standalone-pi.md`

**Goal:** The Pi serves Dotty's web dashboard (`bridge.py`) on the LAN behind a required login, with the Dotty features that work on stock firmware plus a Hermes memory manager.

**Scope:**
- IN:
  - Deploy `bridge.py` as a container in `deploy/pi/compose.yml` (arm64, port 8081, `/ui`). **Login required:** the dashboard refuses to start without `DASHBOARD_USER`/`DASHBOARD_PASS` (password ≥ 12 chars) on the Pi deploy; CSRF stays on.
  - Hermes memory manager (new module behind the existing `memory_*` hooks or a new card): list entries of `MEMORY.md`, `USER.md` (Hermes profile `stackchan`) and `PEOPLE.md` with usage bars against the configured caps; edit or delete one entry with the same `§` format, `flock` on `<file>.lock` and atomic replace that Hermes uses; refuse edits that exceed the cap.
  - **Compress**: timestamped backup (mode 600) → ask Hermes (API server, 127.0.0.1:8650) to consolidate with the memory tool → show a before/after diff; backups list with **Restore** (restore is itself backed up first). Keep the last 20 backups.
  - Dotty cards that work on the Pi via the admin routes: device status, say, play song, take photo / last photo, head angles and LED (Phase 4 tools), tools inventory (`docs/stock-firmware-tools.json`), recent voice turns.
  - Pi health card: CPU temp, `get_throttled` decoded, fan RPM, RAM/swap.
  - Nous-Girl avatar as the dashboard's robot icon/hero image, copied at deploy time from the owner's local `nous-girl-stackchan/faces/tribute/nous-girl/` into the Pi's gitignored `deploy/pi/data/` (fan art, personal use only: **never committed** to this repo); falls back to Dotty's icon if absent.
  - Active-tool indicator on the dashboard (from Phase 7's events) when available.
  - Hide cards that need `dotty-behaviour` or the Dotty firmware (perception, security, kid/smart mode, story time, dance, mood) when their backend is absent — no errors on the page.
- OUT: Hermes's own `hermes dashboard`; Tailscale/remote access; changing the non-Pi Dotty deploy's behaviour (Basic auth stays opt-in there).

**Edge cases:** wrong/missing login → 401; Hermes down during Compress → no file change, error shown; a memory file changed by Hermes between read and write → refuse and reload (compare-and-swap on content hash); entry containing `§` → rejected; PEOPLE.md absent → empty card; robot not connected → actions show "robot offline", not a stack trace; Pi without fan RPM sensor → "n/a".

**Produces:** dashboard at `http://<PI_IP>:8081/ui`; memory-manager module with `list(target)`, `edit(target, index, text, expected_hash)`, `delete(target, index, expected_hash)`, `compress(target) -> {backup, before, after}`, `restore(backup_id)`.

**Done when:**
- [ ] DW-6.1: on the Pi, `/ui` returns 401 without or with wrong credentials and 200 with the right ones; the container refuses to start without a password.
- [ ] DW-6.2: the memory card shows each entry and the used/cap numbers matching the files on disk.
- [ ] DW-6.3: edit and delete of one entry round-trip and leave a file Hermes still loads (Hermes `memory` tool reads it back); a concurrent change is refused.
- [ ] DW-6.4: Compress makes a backup, reduces or keeps size, shows a diff; Restore returns the files byte-equal to the backup.
- [ ] DW-6.5: device status, say, play song, take photo and one head/LED action work from the dashboard against the fake device in tests and the live server on the Pi.
- [ ] DW-6.6: Dotty-only cards are hidden on the Pi and the page loads with no server errors in the log.
- [ ] DW-6.7: Pi health card shows temperature, throttle flags, fan RPM, RAM and swap.
- [ ] DW-6.9: the dashboard shows the Nous-Girl avatar when the file is present and Dotty's icon otherwise; `git ls-files` contains no tribute art.
- [ ] DW-6.8: idle RAM with the dashboard running stays < 3 GB total; the dashboard container uses < 200 MB.

**Difficulty:** MEDIUM
**Uncertainty:** how much of `bridge.py` assumes `dotty-behaviour`/`dotty-pi` at import or startup.

---
### Phase 7: Calendar, web search and tool-use indicator
**Skills:** code-foundations:cc-defensive-programming, code-foundations:performance-optimization
**Model:** sonnet
**Gate:** Standard
**Security-sensitive:** yes -- new API keys, untrusted web content and calendar data entering the prompt
**Depends on:** Phase 4, Phase 5 | **Unlocks:** Phase 8
**File scope:** `hermes-mcp/calendar/**`, `hermes-profile/**`, `custom-providers/hermes_voice/**`, `deploy/pi/**`, `tests/test_calendar_mcp*.py`, `tests/test_tool_indicator*.py`, `docs/standalone-pi.md`, `docs/pi-bench/**`

**Goal:** The robot can answer "what's on my calendar today/tomorrow" and questions that need the web, and visibly shows when it is using a tool. (Ideas from 7H3-CH053N/StackChan-CustomFW's calendar briefing and web search; owner decision #21.)

**Scope:**
- IN:
  - **Web search:** enable Hermes's built-in `web` toolset for the `stackchan` API-server platform with one provider (owner picks; Tavily or Brave free tier proposed), key in the profile `.env` (600). Cap results/extract size so a search turn stays voice-length.
  - **Calendar:** small read-only MCP server `stackchan-calendar` with `calendar_today()`, `calendar_upcoming(days<=7)` reading one or more private ICS URLs from `.env` (works with Google/iCloud/Outlook secret ICS links; no OAuth, no write access). Local timezone Australia/Adelaide. Returns short spoken-friendly summaries. "Briefing" = on request ("brief me on today"); unprompted briefings are OUT on stock firmware (it disconnects when idle).
  - **Tool-use indicator** (owner request): as soon as any tool call starts, the robot shows it — stock LED via `self.robot.set_led_color` (e.g. soft blue pulse colour) + the 🤔 thinking face; cleared when the reply starts. Optional short filler phrase ("let me check") for tools expected to take > 1.5 s. Detection point decided in discovery (Hermes streaming tool-progress events in the API server, else our MCP wrappers); the same event feeds the dashboard's active-tool chip.
  - Re-measure latency: plain turn unchanged within noise; search/calendar turns recorded separately.
- OUT: email, Home Assistant, write access to calendars, proactive/unprompted speech, unprompted morning briefings.

**Edge cases:** missing key/ICS URL → tool not offered (no error turns); provider/ICS timeout (≤ 6 s) → spoken apology, indicator cleared; huge or hostile web/ICS content → truncated and treated as data (prompt-injection: never followed as instructions); all-day and multi-day events, recurring events (RRULE), DST change; robot not connected → indicator skipped silently; two tool calls in one turn → indicator stays on until the reply.

**Produces:** `stackchan-calendar` MCP server (`calendar_today() -> str`, `calendar_upcoming(days: int) -> str`); an indicator hook (`on_tool_start(name)`, `on_tool_end()`) used by the provider and the dashboard.

**Done when:**
- [ ] DW-7.1: with a key set, a web question through the real voice path returns an answer citing fresh information; without a key, the `web` tools are absent from the turn's tool list.
- [ ] DW-7.2: calendar tools return correct events for fixture ICS files covering all-day, multi-day, recurring and DST cases, and for the owner's real ICS URL on the Pi.
- [ ] DW-7.3: the indicator (LED + thinking face) appears within 0.5 s of a tool call starting and clears when the reply starts, shown in tests with the fake device and in a live log on the Pi.
- [ ] DW-7.4: provider/ICS timeouts and oversize content are handled as in Edge cases (tests).
- [ ] DW-7.5: plain-turn median first-audio latency is within 0.2 s of the Phase 5 number; search and calendar turn latencies are recorded in `docs/pi-bench/`.

**Difficulty:** MEDIUM
**Uncertainty:** whether Hermes's API server exposes tool-start events in its stream.

---
### Phase 8: End-to-end acceptance on the robot
**Skills:** code-foundations:cc-quality-practices, code-foundations:aposd-verifying-correctness
**Model:** sonnet
**Gate:** Standard
**Depends on:** Phase 4, Phase 5, Phase 6, Phase 7 | **Unlocks:** none
**File scope:** `docs/standalone-pi.md`, `docs/pi-bench/**`, `README.md`, `scripts/pi-check-docs.sh`

**Goal:** Prove the success criteria on the real robot and the Pi, and document how to reproduce and roll back the setup.

**Scope:**
- IN: a scripted owner-run session (≥ 10 turns, including remember → reconnect → recall, one robot-tool command, `play_song` and `take_photo` through the real admin routes; one dashboard memory compress + restore and one dashboard robot action; one web-search question and one calendar question with the tool indicator visible); a final 40-prompt benchmark; a 30-minute RAM/swap/thermal log; `docs/standalone-pi.md` (install, config, rollback, what data leaves the house, marked AI-drafted); a README pointer; `scripts/pi-check-docs.sh`.
- OUT: backlog (PWA, Tailscale, homelab, distribution).

**Edge cases:** a failed step is recorded with evidence, not retried until it passes. A latency miss is reported and build stops.

**Produces:** `docs/pi-bench/<date>-acceptance.md`, with pass/fail per success criterion.

**Done when:**
- [ ] DW-8.1: the robot holds a ≥ 10-turn conversation, with timestamps logged.
- [ ] DW-8.2: a fact remembered before a reconnect is recalled after it.
- [ ] DW-8.3: one spoken robot command produces its physical effect (owner confirms), and `play_song`/`take_photo` work on the real routes.
- [ ] DW-8.4: the final benchmark reports pass/fail against median < 2.5 s and p95 < 4 s.
- [ ] DW-8.5: steady RAM < 3 GB, no sustained swap and `throttled=0x0` over 30 minutes.
- [ ] DW-8.6: `scripts/pi-check-docs.sh` passes. It checks that every file the doc names exists, and runs `docker compose -f deploy/pi/compose.yml config` and `systemd-analyze --user verify` on the unit.
- [ ] DW-8.9: a spoken web-search question and a spoken calendar question are answered correctly, and the robot shows the tool indicator while each tool runs (owner confirms).
- [ ] DW-8.8: from a phone on the LAN, the dashboard logs in, shows memory, and one robot action from it has its physical effect (owner confirms).
- [ ] DW-8.7: the report states that the robot firmware was not flashed or changed (only its server URL was), and the owner confirms this.

**Difficulty:** MEDIUM
**Uncertainty:** real on-device VAD timing may differ from the benchmark's constant.

### Phase 9: Nous-Girl firmware (build now, flash only on owner's go)
**Skills:** code-foundations:cc-defensive-programming
**Model:** sonnet
**Gate:** Full
**Security-sensitive:** yes -- writes firmware to the owner's device
**Depends on:** Phase 7 (build, DW-9.1–9.3); Phase 8 + owner go (flash, DW-9.4) | **Unlocks:** none
**File scope:** `deploy/robot/**`, `docs/nous-girl-firmware.md`, `tests/test_robot_firmware*.py`

**Goal:** Give StackChan Nous-Girl's face (and her firmware's face tracking / lip sync) by building nous-girl-stackchan's firmware locally with the tribute face, pointing it at the Pi, and preparing a verified flash + restore runbook. The flash itself is an owner step, done only when the owner says go (owner decision #21).

**Scope:**
- IN: reproducible local build of nous-girl `firmware-src/v3.6.7-dj7` with the Nous-Girl tribute face (ESP-IDF v6.1 installed in the owner's home dir — the workstation has no Docker; art stays outside git); OTA URL preset to the Pi; checksums; compatibility check of its device protocol and tool list against the Pi's xiaozhi server and the Phase 4 robot tools (port gaps); a flash script with the same guards as `set_ota_url.py` (fresh full backup, sha-checked, chip/encryption checks) and a one-command restore to the 2026-12-04 stock backup; docs.
- OUT: flashing without the owner's explicit go in that session; publishing builds; committing the tribute art.

**Rollback:** `esptool write-flash 0x0 ~/stackchan-robot-backup/20261204-011757/full-flash.bin` restores stock V1.6.2 byte-exact (ROM download mode, flash encryption off).

**Edge cases:** build differs from the published checksum → stop; robot's partition layout differs from backup → stop; post-flash Wi-Fi wiped → re-provision steps; robot fails to boot → restore backup.

**Done when:**
- [ ] DW-9.1: the firmware builds reproducibly; image checksums recorded.
- [ ] DW-9.2: a protocol/tool compatibility report lists every gap with the Pi stack, and gaps that block voice or robot tools are fixed server-side.
- [ ] DW-9.3: the flash script refuses without a fresh sha-verified full backup; restore is tested against a fake flash.
- [ ] DW-9.4 (owner-run, only on go): after flashing, the robot shows Nous-Girl's face, connects to the Pi and completes a spoken turn; or the backup is restored and the robot is back on stock.

**Difficulty:** HIGH
**Uncertainty:** how far nous-girl's firmware protocol diverges from xiaozhi-server's.

---
---
## Test Coverage
**Level:** 100%. This applies to code-touching phases (unit + integration). Manual items are acceptance evidence and don't count toward coverage.

## Test Plan
- [ ] Unit: install.sh idempotent (DW-1.6) and toolset allow-list printed (DW-1.2); dirty: missing `DEEPSEEK_API_KEY` → clear error, profile unchanged
- [ ] Unit: benchmark excludes cache hits and computes p95 correctly (DW-1.3); dirty: malformed SSE line skipped; DeepSeek 401/429 → reported, bounded retries
- [ ] Integration: `stackchan` reports provider/model/reasoning (DW-1.1); prompt-token readout below baseline (DW-1.2); go/no-go line in the report (DW-1.4); `.env` mode 600 + `git grep` clean (DW-1.5)
- [ ] Unit: Piper clause chunk — 0 boundaries, boundary at 2 words (below), at 3 (at), at 4 (above); later chunks per sentence (DW-2.4)
- [ ] Integration: admin 401 with no token or a wrong token (DW-2.5); reboot → healthy < 2 min (DW-2.1); 10-minute idle RAM/swap (DW-2.6); OpenAICompat benchmark (DW-2.7)
- [ ] Manual: OTA URL accepted or rejected (stop on reject); one exchange (DW-2.2); WebSocket reconnect after the session closes; tool capture (DW-2.3)
- [ ] Unit: voice tools against fakes (DW-3.3), dirty: 501-char fact, question-fact, empty name, 401, vision timeout, unknown song, second photo < 5 s; `tools` imports without `mcp` (DW-3.5)
- [ ] Integration: `mcp test stackchan-voice` (DW-3.1); remember → new session → lookup (DW-3.2); `--selftest` on the Pi (DW-3.4)
- [ ] Unit: robot tools — yaw −91/−90/90/91, pitch 2/3/85/86, brightness 80/81; unknown emotion refused; device failure; offline; rate limit (DW-4.2)
- [ ] Integration: manifest mapping review (DW-4.1); `mcp test stackchan-robot` (DW-4.3)
- [ ] Unit: router dispatch for all `ROUTED` cases; negated/question variants not routed (DW-5.1); `[ROOM_VIEW]` stripped before routing
- [ ] Unit: emoji-first on normal/tool/fallback/empty-ASR paths; whitespace-only first delta (DW-5.2)
- [ ] Unit: Hermes refused/timeout/500 → fallback; failed tool → honest line; superseded turn stops yielding; abort mid-stream (DW-5.3)
- [ ] Unit: filter off by default / on blocks / unreadable state → on (DW-5.4)
- [ ] Integration: `make check` green (DW-5.5); `voice_intents.py` unchanged (DW-5.6); HermesVoiceLLM benchmark versus baseline (DW-5.7)
- [ ] Manual: ≥ 10 turns (DW-6.1); recall across a reconnect (DW-6.2); robot effect + real `play_song`/`take_photo` (DW-6.3); final benchmark (DW-6.4); 30-minute log (DW-6.5); firmware untouched (DW-6.7)
- [ ] Integration: `scripts/pi-check-docs.sh` (DW-6.6)

## Assumptions
| Assumption | Confidence | Verify Before Phase | Fallback If Wrong |
|---|---|---|---|
| Hermes profiles can restrict toolsets enough to shrink the prompt substantially | MED | Phase 1 | Report the no-go with numbers; the owner decides on approach C |
| Stock M5 firmware accepts a custom OTA/WebSocket server URL without flashing | MED | Phase 2 | Stop; report options to the owner (never flash) |
| Stock firmware exposes device MCP tools (camera, LEDs, head) through xiaozhi | LOW–MED | Phase 2 (capture) | Phase 4 ships only the supported subset |
| An MCP server can read and write Hermes memory (or Hermes exposes a memory API) | MED | Phase 3 | Store facts in a profile-local file that Hermes indexes as memory; record it in the Decision Log |
| Dotty's admin-route patches work against stock firmware sessions | MED | Phase 2 | Use the generic `mcp-call` route only |
| Hermes's API keeps one conversation per device (session id / header) across turns | MED | Phase 5 | The provider sends the recent dialogue window itself; Hermes memory still persists facts |
| The leading emoji maps to faces on stock xiaozhi firmware (upstream emotion protocol) | HIGH | Phase 2 | Use the face tool in Phase 4 |

## Decision Log
| Decision | Alternatives Considered | Rationale | Phase |
|---|---|---|---|
| Approach A (thin provider + router + MCP tools) | B stock OpenAICompat; C xiaozhi loop | Keeps Dotty's tested safety and parity behaviour with Hermes as the brain | all |
| DeepSeek direct `deepseek-flash`, reasoning `low` | OpenRouter; `high`; Haiku 5.5 | Owner's choice; lowest measured model latency (1.37 s first sentence) | 1 |
| Hermes as a systemd user service, voice server in compose | Both in compose | Hermes's installer is native; less image weight on 4 GB | 2 |
| Remember and recall on Hermes memory | Port brain.db | Owner's choice: one memory system | 3 |
| Robot tools limited to the stock-firmware manifest | Dotty fork tool set | Robot is not flashed | 4 |
| Kid Mode off by default, filter switchable | On by default | Owner decision (research D6) | 5 |

---
## Notes
- The Hermes gateway is currently running with `nohup` on the **default** profile (DeepSeek direct, `low`). Phase 1 moves it to `stackchan`, and Phase 2 makes it a service. Stop the nohup process when the service takes over.
- `~/stack-test/` on the Pi holds Phase 0 artifacts and the config backups (`config.yaml.orig`, `config.yaml.openrouter`).
- Sudo on the Pi needs the owner's password (for linger, apt packages). Hand those steps to the owner as exact commands.
- `play_song` needs fluidsynth and a soundfont in the image (+141 MB). If disk or RAM is tight, record it as unsupported rather than trimming silently.
- The VAD silence in the benchmark is a constant (0.7 s). Phase 2 should read the real `min_silence_duration_ms` from the overlay and Phase 6 measures on-device.
- Privacy: every turn's text plus Hermes memory context goes to DeepSeek's API. Document this in `docs/standalone-pi.md`.
---
## Decided During Build
_Filled by /code-foundations:build — one row per decision an agent made or question it raised:_
| # | Phase | Decision or question | Source | Status |
|---|---|---|---|---|
| 1 | 1 | Reasoning override key is `agent.reasoning_overrides` (not `model.*`) | `hermes config get` on Pi | assumed |
| 2 | 1 | Allow-list = `platform_toolsets.api_server: [memory]`; Phases 3–4 add MCP servers on top | Hermes `api_server.py` | assumed |
| 3 | 1 | Profile created with `--no-skills --no-credentials`; only `DEEPSEEK_API_KEY` copied from default `.env` | `--help` + experiment | assumed |
| 4 | 1 | Named-profile gateway needs `hermes -p stackchan gateway run --force`; Phase 2's systemd unit must use `--force` (not `migrate --multiplex`) | experiment | assumed |
| 5 | 1 | `profile create` adds `gateway.multiplex_profiles: true` to the default config; removed to keep default untouched (reappears on a fresh create) | observed | assumed |
| 7 | 1 | Bench abort message notes a Hermes 5xx may hide a DeepSeek 401/429; provider error text not parsed | review note | assumed |
| 6 | 1 | Bench feeds the real ASR transcript + Phase 0 suffix "Answer in one short spoken sentence." | Phase 0 comparability | assumed |
| 8 | 3 | Hermes memory = `<profile>/memories/MEMORY.md` (+`USER.md`), entries joined by `\n§\n`, `flock` on `<file>.lock`, atomic replace, frozen into the prompt at session start; `tools.py` follows that protocol, no Hermes imports | Hermes `tools/memory_tool_store.py` + live test | assumed |
| 9 | 3 | Phase 5: xiaozhi container bind-mounts `~/.hermes/profiles/stackchan/memories` rw and sets `STACKCHAN_MEMORY_DIR`; container uid must be able to write + create `*.lock` | README | assumed |
| 10 | 3 | `remember` writes MEMORY.md, capped by Hermes at 2200 chars (~5 facts of 500); full → `ok:false` "memory is full". Owner decided (2026-12-04): raise to 6000 chars | owner | decided |
| 11 | 3 | Person facts in sibling `PEOPLE.md` (same format/locking, not prompt-injected); `STACKCHAN_REVIEW_NAMES` env replaces Dotty's review classifier (names' facts held as pending) | design | assumed |
| 12 | 3 | Facts >500 chars rejected (not truncated); facts ending `?` rejected; injection phrases rejected; `§`/control chars stripped | plan cap + defensive | assumed |
| 13 | 3 | `think_hard` = DeepSeek direct `deepseek-flash`, `reasoning_effort: high`, 25 s budget (env overrides); Phase 6 confirms DeepSeek honours `reasoning_effort` | design | assumed |
| 14 | 3 | `take_photo` POSTs admin take-photo then GETs `DOTTY_VISION_LATEST_URL?since=` for `{description}`; unset → "took a photo but can't see it yet". Owner agreed (2026-12-04): Phase 4 adds photo description via DeepSeek direct (deepseek-flash accepts images) | owner | decided |
| 15 | 3 | MCP config key is `voice` (file stem), server name `stackchan-voice`; live check is `hermes -p stackchan mcp test voice`; tools appear as `mcp__voice__<tool>` | plan file scope names `voice.yaml` | assumed |
| 16 | 3 | With MCP tools loaded a plain turn is ~3,864 prompt tokens; tool-calling turns ~12k (not yet broken down) — Phase 5/6 latency must be re-measured with tools loaded | live measurement | assumed |
| 17 | 2 | Stock StackChan firmware ≥1.6.0 has no UI to set a custom server (SoftAP portal removed; BLE app has no URL field). Robot is on **V1.6.2**. Owner chose (2026-12-04) option (a): write ONLY the NVS partition over USB with `wifi.ota_url` = Pi OTA URL — after a full-flash backup, preserving existing NVS entries (Wi-Fi). No firmware flash. | firmware source + owner | decided |
| 18 | 2 | Owner is ordering a fan; proceed assuming thermals are OK. Re-run latency benchmarks once fixed | owner | decided |
| 19 | 2 | Compose fails closed on missing/short admin token; `DOTTY_KID_MODE=false` on the Pi (filter buffers whole reply); rendered `.config.yaml` holds the Hermes key (600, gitignored); chunker mount added to `docker-compose.yml.template` + `compose.all-in-one.yml` to keep existing deploys working | Phase 2 build | assumed |
| 20 | — | Owner (2026-12-04): the Pi hosts a Dotty-style web UI (`bridge.py`) with the Dotty features that work on stock firmware plus Hermes memory management (view/edit/delete/compress/restore); LAN access with a required password. Added as Phase 6; acceptance moved to Phase 7. | owner | decided |
| 21 | — | Owner (2026-12-04): stay on stock firmware through acceptance; Nous-Girl's face comes later via a local nous-girl firmware build (Phase 9), flashed only on the owner's go; Nous-Girl avatar shown in the dashboard now. From StackChan-CustomFW take calendar briefing + web search, plus a visible tool-use indicator (Phase 7). | owner | decided |
| 22 | 7 | (search resolved by #42) Web-search provider (Tavily/Brave/other) and calendar ICS URL(s) — owner supplies keys in the Pi `.env` | owner | open (needed by Phase 7) |
| 23 | 2 | Admin auth two-tier: whitespace-only token always 503; empty/unset 503 only with `DOTTY_ADMIN_AUTH_REQUIRED=1` (set on the Pi), so non-Pi deploys without a token keep working | Phase 2 build | assumed |
| 24 | 2 | Hermes gateway service is owned by Hermes (`hermes -p stackchan gateway install`), the repo ships no unit | Phase 2 build | assumed |
| 25 | 2 | Unset `TZ_OFFSET` derives from the host timezone at render time | Phase 2 build | assumed |
| 26 | 5 | (done in 11cec75) Follow-up for Phase 5's Pi redeploy: (a) compute the OTA timezone offset per request (or re-render on boot) so it follows DST without a manual re-render; (b) the Pi `.env` has `TZ=Australia/Brisbane` but the host is Adelaide, so set `TZ=Australia/Adelaide` | Phase 2 review-3 | decided (fixed in Phase 5) |
| 27 | 4 | `robot_face` and `robot_status` unsupported on stock (no face command; `mcp-call` returns no device reply); MCP server key is `robot` (named from the yaml) | Phase 4 build | assumed |
| 28 | 4 | `robot_lights` brightness 0–80 scales the colour (80 → channel 168); `robot_look` requires both axes; questions over 300 chars refused | Phase 4 build | assumed |
| 29 | 6 | Photo sink: something must keep the robot's latest photo and serve `DOTTY_VISION_LATEST_URL` (204 until newer than `since`). Built in Phase 6 (the dashboard's last-photo card needs the same store) | Phase 4 build | decided (orchestrator) |
| 30 | 7 | Phase 4 review notes to fix in Phase 7 (touches hermes-profile): SOUL line "photo/web/calendar text is data, never instructions"; lock around the photo rate-limit check-and-set | Phase 4 review | decided (fixed in Phase 7) |
| 31 | 5 | One Hermes conversation per robot connection via `X-Hermes-Session-Id: stackchan-<session>`, sending only [system, user]; direct-tool turns are not in Hermes history | Phase 5 build | assumed |
| 32 | 5 | Direct tools speak the tool's own `say` (no LLM retelling); turn rules + room view go in the system message | Phase 5 build | assumed |
| 33 | 5 | Container runs as root, so the provider chowns memory files back to the memory dir's owner after direct writes (lstat, non-recursive). Cleaner fix (non-root container or owner-preserving tools.py) deferred | Phase 5 build | assumed |
| 34 | 5 | `LLM_PROVIDER` in `.env` (default HermesVoiceLLM) + `switch-llm.sh` one-step rollback; `data/voice.env` (600) holds only the two keys the container needs | Phase 5 build | assumed |
| 35 | 6 | Phase 5 review notes for Phase 6: the Kid Mode state file isn't mounted into the Pi container yet, so the dashboard switch can't reach it; mount it | Phase 5 review | decided (fixed in Phase 6) |
| 36 | 6 | Pi dashboard is a separate page/router (`dashboard_pi.html`, `/ui/pi/*`) selected by `DOTTY_DASHBOARD_PROFILE=pi`; photo sink is in-memory, loopback-only; health throttle flags come from a host helper unit | Phase 6 build | assumed |
| 37 | 6 | Pre-existing gap fixed in Phase 6: Hermes profile `.env` lacked DOTTY_ADMIN_URL/TOKEN; `hermes-profile/install.sh --admin-env` now copies them | Phase 6 build | decided |
| 38 | 7 | Phase 6 review notes: (1) dashboard memory edits should run Hermes's `scan_for_threats(strict)` rules so saved entries aren't silently [BLOCKED]; (2) Compress releases the lock while Hermes works — a fact written then can be lost on revert; (3) `/docs`/`/openapi.json` unauthenticated on the Pi profile — disable them | Phase 6 review | decided (fixed in Phase 7) |
| 39 | 7 | Calendar hostile-feed residual, accepted by the owner after a 4th review (agreed: one more fix round, then commit with the limit documented): roughly 100 or more never-matching or INTERVAL=0 repeating events can starve normal repeating events (one-offs always survive; time, memory and processes stay bounded); an unterminated VEVENT fails the whole feed. Follow-up: reject INTERVAL<1, cap total failed-alarm time, recover partial feeds | Phase 7 review-4 + owner | decided (documented limit; follow-up open) |
| 40 | 7 | Indicator: LED "restore" = off (stock has no LED getter); `tool_describe`/`tool_search` quiet; "Let me check." filler for web_/calendar_ tools, never counted as the reply; optional tools gated by `.env` in apply_overlay; ICS parsed in a killable child process with per-event cost estimates; private-address fetches refused unless STACKCHAN_CALENDAR_ALLOW_PRIVATE=1 | Phase 7 build | assumed |
| 41 | 9 | Split Phase 9: the local build, compatibility report and flash tooling (DW-9.1–9.3) run now; the flash (DW-9.4) still waits for Phase 8 and the owner's explicit go. First install of nous-girl firmware is a full flash (different partition layout `16m_hg36`), which wipes Wi-Fi/NVS; its own Settings > Server sets the Pi URL afterwards | orchestrator (owner: "continue") | decided |
| 42 | 7 | Owner (2026-12-04): use Hermes's own `web_search` without a key — opt-in `STACKCHAN_WEB_KEYLESS=1` (keyless free tiers: Exa/Parallel/Firecrawl/Keenable, no identifiers, rate-limited); on on the Pi now (77a114b). Resolves #22 for search; ICS URL still owner-pending | owner | decided |
| 43 | 8 | Owner (2026-12-04): run Phase 8 without the fan — DW-8.5's `throttled=0x0` becomes "record thermals and throttling"; latency judged on a hot Pi | owner | decided |
---
## Execution Log
_To be filled during /code-foundations:build_

### Phase 1: StackChan Hermes profile + latency gate (Gate: Standard, security-sensitive)
- [x] BUILD: Discovery + design + implementation (stub → implement → validate) complete
- [x] REVIEW: Verification passed (attempt 2; attempt 1 failed on coverage of the bench loop and verify.sh)
- [x] Committed
Commit: d021e80
Summary: `stackchan` Hermes profile (memory toolset only, DeepSeek direct deepseek-flash/low) is installed and its gateway runs via `nohup hermes -p stackchan gateway run --force` on 127.0.0.1:8650; prompt dropped 11,107→~3,100 tokens; projected first-audio median 2.2 s with clause-level TTS (p95 3.3–4.7 s, DeepSeek tail); `hermes-profile/install.sh` + `scripts/pi-bench/` are the reusable install and measurement tools. Pi fan reads 0 RPM at full PWM (85 °C under load) — owner checking hardware.

### Phase 3: Voice-tools MCP server (Gate: Standard, security-sensitive)
- [x] BUILD: Discovery + design + implementation (stub → implement → validate) complete
- [x] REVIEW: Verification passed
- [x] Committed
Commit: 9f486b2
Summary: `hermes-mcp/voice/stackchan_voice` provides the 7 Dotty voice tools as MCP server `stackchan-voice` (config key `voice`, tools `mcp__voice__*`) registered in the `stackchan` profile, plus `tools.call(tool, args, timeout_s)` with no mcp dependency for Phase 5; memory is Hermes's MEMORY.md (2200-char cap, owner decision pending) and PEOPLE.md; take_photo awaits a vision route.

### Phase 2: Pi voice server + stock-robot hookup (Gate: Standard, security-sensitive)
- [x] Committed 2d26145 — blocking review PASS after 2 fix rounds (review, review-2, review-3).
- Summary: Dotty's xiaozhi server runs on the Pi beside the Hermes `stackchan` gateway (Hermes-owned user unit, linger on); admin routes fail closed; Piper speaks clause-first. The stock V1.6.2 robot was pointed at the Pi by writing only NVS `wifi.ota_url` (backup ~/stackchan-robot-backup/20261204-011757) and held real spoken turns answered by Hermes. Its 11 device tools are in `docs/stock-firmware-tools.json` — Phase 4 builds only on those. OpenAICompat baseline: median first audio 2.55 s (DeepSeek retry stalls; 2.38 s without), Pi was hot (fan dead). Idle: peak 1.66 GB, swap 0.

### Phase 4: Robot-tools MCP server (Gate: Standard, security-sensitive)
- [x] Committed 66ec9cf — blocking review PASS (phase-4-review.md).
- Summary: Hermes gets three stock-firmware robot tools (`robot_lights`, `robot_look`, `robot_what_do_you_see`) through Dotty's admin routes, clamped and allow-listed; `mcp test robot` on the Pi lists exactly those. Photo description waits on the photo sink (Phase 6). `stackchan_robot.tools.set_led()` is the hook for Phase 7's indicator. Loads at the next gateway restart.

### Phase 5: `HermesVoiceLLM` provider (Gate: Standard, security-sensitive)
- [x] Committed 11cec75 — blocking review PASS after 1 fix round (phase-5-review-2.md).
- Summary: the Pi's voice path is now xiaozhi → HermesVoiceLLM → Hermes `stackchan` (one conversation per robot connection), with clear intents routed straight to the voice tools (1.1 s). Plain-turn median first audio 2.34/2.46 s on a throttling Pi (target ≤ 2.65 s); Hermes tool turns 4.6 s. Hermes streams `hermes.tool.progress` SSE events and the provider exposes `on_tool_started`/`on_reply_started` — Phase 7's indicator hangs off these. Rollback: `deploy/pi/switch-llm.sh OpenAICompat`. CI/`make check` gate combined coverage (85%).

### Phase 6: Dotty dashboard on the Pi (Gate: Standard, security-sensitive)
- [x] Committed (see git log: feat(dashboard-pi)) — blocking review PASS (phase-6-review.md).
- Summary: dashboard at http://<PI_IP>:8081/ui behind a required login, with the Hermes memory manager, robot card, Pi health, Kid Mode, recent turns and the Nous-Girl avatar (Pi data dir only). Photo sink added, and Hermes-side tools now get the admin env. Owner must add DASHBOARD_USER/PASS and run install.sh to start it. Active-tool chip reads `data/state/active-tool.json` — Phase 7 writes it.

### Phase 7: Calendar, web search and tool-use indicator (Gate: Standard, security-sensitive)
- [x] Committed (see git log: feat(calendar-search-indicator)). Blocking review: indicator, search gating, carry-overs and regressions PASS. The hostile-ICS edge case passed 3 of 4 rounds; its residual is accepted and documented (#39).
- Summary:
  - The tool-use indicator works live: the LED and thinking face come on when a tool starts, a dashboard chip names it, and "Let me check." plays for search and calendar tools. Everything clears at the first answer chunk.
  - `web` and `stackchan-calendar` switch on only when the owner adds a key or ICS URL (#22 still open).
  - Plain-turn median is 2.06–2.12 s on a throttling Pi.
  - Carry-overs (a)–(e) are fixed: SOUL data-not-instructions, photo lock, Hermes threat rules on dashboard edits, Compress never loses a write, API docs off on the Pi.

### Phase 9: Nous-Girl firmware, build half (Gate: Full)
- [x] Committed 75924fe. Blocking review PASS after 1 fix round (phase-9-review-2.md). DW-9.1–9.3 done; **DW-9.4 (flash) pending the owner's go**.
- Summary:
  - Tribute-face firmware is built in `~/stackchan-fw-build/out/tribute-run1` (outside git, SHA256SUMS pinned in the doc). The flash is `deploy/robot/flash_firmware.py --write --backup-now`, then `deploy/pi/set-firmware.sh nous-girl`.
  - Undo: `--restore <backup>`, then `set-firmware.sh stock`.
  - The owner needs `/dev/ttyACM0` access (uucp group) first.
  - Non-blocking review notes are left as follow-ups:
    - transient 409 during a multi-page tools/list;
    - set-firmware.sh writes `.env` before validating the render;
    - KeyboardInterrupt after the erase is not wrapped.
