# stackchan-voice (Hermes MCP server)

The seven Dotty voice tools for the standalone StackChan brain. AI-drafted (Claude Sonnet 5.5); human review pending.

| Tool | Args | Backend |
|---|---|---|
| `remember` | `fact` | Hermes memory `MEMORY.md` |
| `remember_person` | `name`, `fact` | `PEOPLE.md` beside it |
| `recall_person` | `name` | `PEOPLE.md` |
| `memory_lookup` | `query` | `MEMORY.md` + `USER.md` + approved `PEOPLE.md` |
| `think_hard` | `question` | DeepSeek direct, `reasoning_effort: high` |
| `play_song` | `name` | `GET /xiaozhi/admin/songs` -> `POST /xiaozhi/admin/play-asset` |
| `take_photo` | none | `POST /xiaozhi/admin/take-photo`, then the vision sink |

Every tool returns `{"ok": bool, "say": str, "data": dict}` (`say` is speakable; not-found and refusals are `ok: false`).

* `stackchan_voice/tools.py`: library, stdlib + `requests` only. `tools.call(tool, args, timeout_s=8.0)` never raises. Importable once `hermes-mcp/voice` is on `sys.path`.
* `stackchan_voice/server.py`: stdio MCP wrapper (FastMCP). `--selftest` runs offline against a loopback fake (`selftest.py`).
* Registered by `hermes-profile/mcp/voice.yaml` (server key `voice`, so Hermes names the tools `mcp_voice_<tool>`; the MCP server's own name is `stackchan-voice`). Check with `hermes -p stackchan mcp test voice`.

## How Hermes memory is reached (verified 2026-12-04, Hermes on the Pi)

Hermes's `memory` toolset is plain files in `<profile>/memories/`: `MEMORY.md` (agent notes, 2200-char budget) and `USER.md` (1375). Entries are joined by `"\n§\n"`. Writers take `flock` on `<file>.lock` and replace the file atomically; Hermes documents external writers (MCP bridges) as supported. `tools.py` follows the same protocol, so Hermes and this server can write one file safely. Hermes freezes the files into the system prompt at session start; a new session sees new entries. `PEOPLE.md` is ours: same format, never injected into the prompt, only read by `recall_person` / `memory_lookup`. Hermes has no memory API and none is needed.

**From inside the xiaozhi container (Phase 5): bind-mount, not HTTP.** Mount `~/.hermes/profiles/stackchan/memories` read-write into the container (for example at `/data/hermes-memories`) and set `STACKCHAN_MEMORY_DIR` to that path. The container's uid must be able to write the directory and create `*.lock` files (files are mode 600, owned by the Pi user, so run the container as that uid or `chown` the directory). The memory dir is the only shared state.

`MEMORY.md` is capped by Hermes at 2200 chars (about five 500-char facts; typical facts are far shorter). When full, `remember` answers "My memory is full" and `ok: false`. To raise it, set Hermes's `memory.memory_char_limit` in the profile config (not done in this phase).

## Environment (all configuration)

| Variable | Used by | Default |
|---|---|---|
| `STACKCHAN_MEMORY_DIR` | memory tools | `$HERMES_HOME/memories`, else `~/.hermes/profiles/stackchan/memories` |
| `STACKCHAN_MEMORY_CHAR_LIMIT` / `STACKCHAN_PEOPLE_CHAR_LIMIT` | memory tools | 2200 / 20000 |
| `STACKCHAN_REVIEW_NAMES` | `remember_person` | empty. Comma-separated names whose facts are held as `person_pending:` (stored, never read back) until a grown-up approves them by editing `PEOPLE.md` |
| `DEEPSEEK_API_KEY` | `think_hard` | required |
| `DEEPSEEK_BASE_URL`, `STACKCHAN_THINK_MODEL`, `STACKCHAN_THINK_EFFORT` | `think_hard` | `https://api.deepseek.com/v1`, `deepseek-flash`, `high` |
| `DOTTY_ADMIN_URL`, `DOTTY_ADMIN_TOKEN` | `play_song`, `take_photo` | required (`http://127.0.0.1:8003`-style, token sent as `X-Admin-Token`) |
| `DOTTY_VISION_LATEST_URL` | `take_photo` | unset. A GET URL returning `{"description": str}`; `?since=<epoch>` is appended (dotty-behaviour's `/api/vision/latest/<device>` shape). Unset: the photo is taken but the tool answers "I can't see it yet" |
| `STACKCHAN_PHOTO_QUESTION` | `take_photo` | short scene description |
| `STACKCHAN_THINK_TIMEOUT_S`, `STACKCHAN_PHOTO_TIMEOUT_S` | server only | 25, 20 (other tools 8 s) |

Secrets live in the profile `.env` (mode 600) and reach the server through `voice.yaml`'s `env:`; they are never logged. xiaozhi gets the same names via compose `env_file`.

## Rules the tools enforce on untrusted input

Control characters and `§` stripped, whitespace collapsed; fact at most 500 chars (oversized is refused, not truncated); a fact ending in `?` is refused; instruction-smuggling phrases are refused (memory enters the prompt); song names only match catalogue files without path parts; photos at most one per 5 s; song catalogue cached 60 s.

## Tests

`pytest hermes-mcp/voice/tests` (part of `make test`). The fake backend (`selftest.FakeBackend`) is a real loopback HTTP server. Real admin routes and vision are checked in Phase 6.
