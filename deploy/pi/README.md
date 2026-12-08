# deploy/pi

Dotty's xiaozhi voice server on the Raspberry Pi, with Hermes (the `stackchan` profile, run by its own systemd user unit) as the brain. AI-drafted (Claude Sonnet 5.5); human review pending.

`./install.sh` renders the config, installs the gateway unit if missing, and runs `docker compose up -d --build`. `python3 verify.py` checks health, admin auth and memory.

WiFi helper: `install.sh` creates the user unit `stackchan-pi-wifi` (`wifi-helper.sh`), which the dashboard's Add WiFi card uses to save networks in NetworkManager. The owner installs the polkit rule once: `sudo install -m 644 deploy/pi/wifi-polkit.rules /etc/polkit-1/rules.d/50-stackchan-wifi.rules`. See `docs/travelling.md`.

## Voice brain: HermesVoiceLLM, with a one-step rollback

`selected_module.LLM` is `HermesVoiceLLM` (`custom-providers/hermes_voice/`): explicit tool phrasings go straight to `stackchan_voice.tools.call`, everything else streams from Hermes. To go back to the stock `OpenAICompat` provider (also Hermes, no router or direct tools):

```bash
cd ~/stackchan-repo/deploy/pi && ./switch-llm.sh OpenAICompat     # and ./switch-llm.sh HermesVoiceLLM to return
```

It sets `LLM_PROVIDER` in `.env`, re-renders `data/.config.yaml`, saves the current server log to `~/stackchan-evidence/`, and recreates the container (the rendered config is a single-file bind mount, so a plain restart would not pick it up). Hermes is not touched.

## What the container gets

| Mount / env | Why |
|---|---|
| `custom-providers/hermes_voice` -> `core/providers/llm/hermes_voice` | the provider |
| `custom-providers/pi_voice` -> `/opt/stackchan/pi_voice` (ro), `PYTHONPATH` | `voice_intents.py`, the deterministic router (unchanged) |
| `hermes-mcp/voice` -> `/opt/stackchan/voice` (ro), `PYTHONPATH` | `stackchan_voice.tools.call` for direct tool calls |
| `~/.hermes/profiles/stackchan/memories` -> `/data/hermes-memories` (rw), `STACKCHAN_MEMORY_DIR`, `STACKCHAN_MEMORY_CHAR_LIMIT=6000` | the direct `remember` path writes the same files Hermes reads (`§` format, `flock`) |
| `data/voice.env` (mode 600, rendered) | `API_SERVER_KEY` and `DEEPSEEK_API_KEY` only; the rest of the Hermes profile `.env` stays out of the container |

The container runs as root; the provider hands files it writes in the memory dir back to the directory's owner so Hermes can still read and lock them.

## Time zone

Set `TZ` in `.env` to the room's IANA zone (`Australia/Adelaide`; `render_config.py` rejects unknown names). With `TZ_OFFSET` unset the config says `timezone_offset: auto` and the OTA handler computes the offset from the container's `TZ` on every request, so a DST change needs no re-render.

## Benchmark

`bench_openai_compat.py` (stock provider) and `bench_hermes_voice.py` (`BENCH_SET=plain|direct|tool`) drive the real provider with ASR and Piper timing; results are in `docs/pi-bench/`.
