<!-- AI-drafted (Claude Opus 5.5); human review pending. See AI_TRANSPARENCY.md. -->

# StackChan on a Raspberry Pi 5 ("Jenny")

A self-hosted voice companion for the M5Stack **StackChan** robot, with everything server-side on **one Raspberry Pi 5**: speech-to-text, text-to-speech, the voice server, the brain's agent loop and a phone dashboard. The only thing that leaves the Pi is the LLM call (DeepSeek, through the [Hermes](https://github.com/NousResearch/hermes-agent) agent).

It is built to travel: the robot finds the Pi by name (`stackchan-pi.local`) on whatever WiFi they share, and the dashboard is reached from a phone over Tailscale, so a new venue needs no robot config.

> **Status:** a personal hobby setup, built with heavy AI assistance ([AI_TRANSPARENCY.md](./AI_TRANSPARENCY.md)). It runs end to end on one Pi and one robot; nobody has tried it on other hardware yet. Forked from [Dotty](https://github.com/BrettKinny/dotty-stackchan) (see [About Dotty](#about-dotty-the-upstream-project) below).

## What runs where

```
StackChan robot (ESP32-S3, "Hey Jenny" firmware)
   │  WiFi: OTA http://stackchan-pi.local:8003   voice ws://stackchan-pi.local:8000
   ▼
Raspberry Pi 5  (hostname stackchan-pi)
   ├─ xiaozhi-esp32-server (Docker)   VAD Silero · ASR SenseVoice int8 · TTS Piper (en_GB cori)
   │     └─ HermesVoiceLLM ──► Hermes `stackchan` profile (systemd user service, 127.0.0.1:8650) ──► DeepSeek API
   └─ dashboard (Docker, 127.0.0.1:8081) ──► tailscale serve ──► https://<pi>.<tailnet>.ts.net/ui on your phone
```

| Piece | Where | Notes |
|---|---|---|
| Voice server | Pi, Docker `xiaozhi-esp32-server` | ports 8000 (WebSocket) and 8003 (OTA + token-gated admin) |
| Brain | Pi, Hermes `stackchan` profile | user unit `hermes-gateway-stackchan`; memory, web search, calendar, Anki tools |
| Dashboard | Pi, Docker `stackchan-dashboard` | login required; Tailscale HTTPS only |
| Robot firmware | StackChan | Nous-Girl dj7 + this repo's patches ("Hey Jenny", focus timer, flashcards, camera stream, Add WiFi, status reports) |

## What you need

- **Raspberry Pi 5** (4 GB is enough; about 1.7 GB used with a session warm), 64-bit Raspberry Pi OS, a good SD card or SSD.
- **The official 27 W USB-C power supply** and **active cooling** (fan + heatsink). The Pi runs ~70-78 °C during speech work.
- **M5Stack StackChan** (CoreS3 + servo kit) and a **USB-C data cable** for the one-time robot setup.
- A **DeepSeek API key**.
- **Tailscale** on the Pi and on the phone or laptop you open the dashboard from.
- A workstation (Linux or macOS) with `git`, `uv` and `rsync`, for building and flashing the robot.

## Setup guide

Commands run on the **workstation** unless marked **(Pi)**. Steps marked **sudo** are yours to run in your own terminal on the Pi.

### 1. Prepare the Pi

1. Flash 64-bit Raspberry Pi OS, enable SSH, join your home WiFi, then set the name the robot will look for (**sudo**):
   ```bash
   sudo hostnamectl set-hostname stackchan-pi        # avahi then answers to stackchan-pi.local
   ```
   Don't keep `raspberrypi`: on a name clash avahi renames it and the robot can lose it.
2. Install Docker with compose v2, `python3-yaml`, and Tailscale (`tailscale up`) **(Pi)**.
3. Let your user services run at boot (**sudo**): `sudo loginctl enable-linger "$USER"`.

### 2. Install the brain (Hermes)

1. Install the Hermes agent CLI so `hermes` is on the Pi's `PATH` (`~/.local/bin/hermes`).
2. Put your key in the default Hermes profile **(Pi)**: add `DEEPSEEK_API_KEY=<your key>` to `~/.hermes/.env` (mode 600).
3. Copy the repo over and create the `stackchan` profile:
   ```bash
   rsync -a --exclude .git ./ <PI_USER>@stackchan-pi.local:stackchan-repo/
   ssh <PI_USER>@stackchan-pi.local 'cd ~/stackchan-repo && hermes-profile/install.sh'
   ```
   It copies only the DeepSeek key into the new profile and never prints secrets.

### 3. Models

```bash
make fetch-models          # downloads SenseVoice (int8 ONNX) and the Piper voice into ./models
ssh <PI_USER>@stackchan-pi.local 'mkdir -p ~/stackchan-models/sv ~/stackchan-models/piper'
rsync -a models/SenseVoiceSmall-onnx/{model.int8.onnx,tokens.txt} <PI_USER>@stackchan-pi.local:stackchan-models/sv/
rsync -a models/piper/en_GB-cori-medium.onnx* <PI_USER>@stackchan-pi.local:stackchan-models/piper/
```

### 4. Start the voice server and dashboard (Pi)

```bash
cd ~/stackchan-repo/deploy/pi
./install.sh                 # creates .env (admin token, apps secret), renders the config, installs the Hermes
                             # gateway unit, builds and starts the containers (~6 min first time), runs verify.py
```

Then edit `deploy/pi/.env`:

- `TZ=<your IANA zone>` (for example `Australia/Adelaide`); leave `PI_IP` empty so it defaults to `stackchan-pi.local`.
- `DASHBOARD_USER=<name>` and `DASHBOARD_PASS=<12+ characters, used nowhere else>`.
- `STACKCHAN_FIRMWARE=nous-girl` once the robot runs the Jenny firmware (step 6); switch it with `./set-firmware.sh nous-girl`, not by hand.

Run `./install.sh` again after editing. Check with `python3 verify.py`; a test turn without the robot:
`docker exec -i xiaozhi-esp32-server python - --text "Tell me a fun fact." < fake_device.py`.

### 5. Dashboard on your phone (Tailscale only)

1. In the Tailscale admin console turn on **MagicDNS** and **HTTPS certificates**.
2. **(Pi, sudo once)** `sudo tailscale set --operator=$USER`, then `tailscale serve --bg --https=443 http://127.0.0.1:8081`.
3. On a phone signed in to your tailnet, open `https://<pi>.<tailnet>.ts.net/ui` (the name is `Self.DNSName` in `tailscale status --json`) and sign in.

The System tab shows Pi health (temperature, fan, RAM, throttling) and, with the Jenny firmware, robot health (RAM, WiFi signal, chip temperature).

### 6. The robot

Two paths. Both start with a **full flash backup** and can be rolled back.

- **Stock firmware, no flash:** write only the server address into the robot's settings over USB:
  ```bash
  TOOL="uv run --with esptool --with esp-idf-nvs-partition-gen deploy/robot/set_ota_url.py"
  $TOOL                                                         # read-only check + full backup
  $TOOL --plan  http://stackchan-pi.local:8003/xiaozhi/ota/     # dry run
  $TOOL --write http://stackchan-pi.local:8003/xiaozhi/ota/ --confirm-backup ~/stackchan-robot-backup/<timestamp>/full-flash.bin
  ```
- **Jenny firmware (recommended: "Hey Jenny", focus timer, flashcards, live camera, Add WiFi, status reports, mDNS cache):** build the images from a [nous-girl-stackchan](https://github.com/dax8it/nous-girl-stackchan) checkout with [`deploy/robot/nous-girl-build/build.sh`](./deploy/robot/nous-girl-build/README.md) and `collect.sh`, then do the no-erase update, which keeps her WiFi and settings:
  ```bash
  uv run --with esptool deploy/robot/flash_firmware.py --plan --images <image dir>
  uv run --with esptool deploy/robot/flash_firmware.py --update --backup-now --images <image dir> \
    --expect-sums-sha256 <sha256 of the image set's SHA256SUMS>
  # rollback: uv run --with esptool deploy/robot/flash_firmware.py --restore ~/stackchan-robot-backup/<timestamp>
  ```
  Image sets, checksums and per-patch notes: [docs/nous-girl-firmware.md](./docs/nous-girl-firmware.md). The Jenny firmware still needs the server address from the stock path above if the robot doesn't have it yet.

Say **"Hey Jenny"**. On the Pi, `docker logs -f xiaozhi-esp32-server` shows her OTA request, the WebSocket connect, and each turn.

### 7. Ready to travel

1. **(Pi, sudo once)** allow the dashboard to add WiFi:
   `sudo install -m 644 deploy/pi/wifi-polkit.rules /etc/polkit-1/rules.d/50-stackchan-wifi.rules`
2. Dashboard > Robot > **Add WiFi**: save your phone hotspot with the **phone hotspot** box ticked. Both the Pi and the robot store it; the Pi uses it only when no other saved network is in range.
3. At a venue, turn the hotspot on and both join it with no input. Or add the venue's WiFi from the dashboard before you leave.

The robot is **2.4 GHz only** (on an iPhone turn on *Maximise Compatibility*), and the network name must match **exactly**: an iPhone's default name uses a curly apostrophe, so rename the phone without one. Full guide, recovery steps and networks that won't work: [docs/travelling.md](./docs/travelling.md).

## Tuning and day-to-day

- **Thinking filler:** if the brain hasn't started answering 600 ms after you stop talking, she says a short pre-rendered "Hmm..." or "Let me think..." so the pause doesn't feel dead. Config `TTS.LocalPiper.filler` (`enabled`, `delay_ms`, `phrases`); see [docs/standalone-pi.md](./docs/standalone-pi.md#thinking-filler).
- **Where the time goes:** speech-to-text ~0.16 s and one Piper sentence ~0.42 s on the Pi; the DeepSeek first reply takes 1.5-2 s and is most of each turn's wait. Measure your own Pi with `docker exec -i xiaozhi-esp32-server python3 - --runs 15 < scripts/bench_voice_pi.py`.
- **Overclocking (optional, small gain):** `arm_freq=2600` with `over_voltage_delta=25000` in `/boot/firmware/config.txt` was stable and ~7% faster at speech work. 2800 MHz hung under load on the test Pi even with the official supply. It needs good cooling: a 5-minute all-core load reached 84 °C and throttled. Back up `config.txt` first.
- **Switch the brain back to the stock provider:** `deploy/pi/switch-llm.sh OpenAICompat` (and `HermesVoiceLLM` to return).
- **Logs:** `docker logs -f xiaozhi-esp32-server` (voice), `~/.hermes/profiles/stackchan/logs/gateway.log` (brain).
- **Updating the Pi:** `rsync` the repo again, then `cd ~/stackchan-repo/deploy/pi && docker compose up -d` (recreate, so new mounts apply).

## Documentation

| Doc | What |
|---|---|
| [docs/standalone-pi.md](./docs/standalone-pi.md) | The Pi deploy in full: files, security, verify, dashboard cards, web search, calendar, Anki, reboot behaviour |
| [docs/travelling.md](./docs/travelling.md) | Using it at any WiFi: hotspot anchor, Add WiFi, recovery, name collisions |
| [docs/nous-girl-firmware.md](./docs/nous-girl-firmware.md) | Robot firmware: build record, every patch, flash and rollback runbooks |
| [deploy/pi/README.md](./deploy/pi/README.md) | The deploy directory: mounts, rollback switch, time zone |
| [docs/pi-bench/](./docs/pi-bench/) | Latency and resource measurements |

## About Dotty (the upstream project)

<p align="center">
  <img src="bridge/assets/dotty-hero.svg" alt="Dotty mascot" width="200">
</p>

This fork builds on [BrettKinny/dotty-stackchan](https://github.com/BrettKinny/dotty-stackchan). Everything below describes the upstream Dotty stack (a Docker host with the `dotty-pi` agent, `dotty-behaviour` and the dashboard), which this fork still carries. For the standalone Pi setup, use the guide above.

**Your self-hosted [StackChan](https://github.com/m5stack/StackChan) robot assistant: kid-minded by default, hackable by design, private by architecture.**

> **Status:** a hobby project with one maintainer, built with heavy AI assistance ([AI_TRANSPARENCY.md](./AI_TRANSPARENCY.md)). It runs end to end on the maintainer's own robot and server, but nobody has verified it on anyone else's hardware yet, and config can still change between releases. Known problems are in the [issue tracker](https://github.com/BrettKinny/dotty-stackchan/issues); bug reports and "this didn't work for me" issues are welcome.

Dotty is a fully self-hosted voice stack for the M5Stack StackChan desktop robot. Open-source firmware runs on the robot, [xiaozhi-esp32-server](https://github.com/xinnan-tech/xiaozhi-esp32-server) handles voice I/O, and a local **pi** coding agent is the brain. ASR, TTS and session state all run on your own hardware. The LLM is pluggable. The shipped default runs a small, fast model for plain conversation and hands hard questions to a more capable one, with [llama-swap](./docs/cookbook/llama-swap-concurrent-models.md) as the recommended local backend. [Ollama](./docs/cookbook/run-fully-local.md) is the simpler single-binary option, or you can point it at OpenRouter or any OpenAI-compatible API if you'd rather use the cloud.

Out of the box, Dotty runs in **Kid Mode**. The persona and the Kid Mode rules in pi's system prompt steer replies toward age-appropriate topics, and a blocked-words filter replaces a matching LLM reply before it is spoken. The filter is a backstop that can be bypassed, not a safety guarantee or a substitute for supervision. Turn Kid Mode off for a general-purpose assistant.

### Why I built this

I didn't want a camera and microphone running in my house unless I could host the whole stack myself and understand how every part of it works. Off-the-shelf voice assistants fail on both counts. Your audio leaves the house, the model is a black box, and you're stuck trusting a vendor's privacy policy for as long as you use it.

Dotty is my attempt at one that passes. Every component runs on hardware I own, and every piece is documented and can be swapped out. The only thing that can leave my network is an LLM call I've chosen to send out, and a config change swaps even that for a local model. It's also meant to be fun: a friendly desktop robot for the kids, and a hobby project I can keep building on.

### AI transparency

**Yes, Dotty is built with AI assistance, and I'm open about it.** Coding agents help me write the code, draft the docs and triage issues. That's a deliberate choice, not something I'm hiding. The rule: **anything an AI agent authors is acknowledged as such** (model-named `Co-Authored-By:` trailers, AI-assisted PR notes, marked AI-drafted docs), with a human reviewing and accountable for everything that lands.

Full policy: [`AI_TRANSPARENCY.md`](./AI_TRANSPARENCY.md).

### Features

- **Kid Mode (on by default):** age-appropriate replies through the persona and the Kid Mode rules in pi's system prompt, backed by a blocked-words filter on every LLM voice reply ([#157](https://github.com/BrettKinny/dotty-stackchan/issues/157)). If the filter itself fails, the reply is replaced rather than spoken. Speech the server pushes directly (the proactive greeter, admin `say`) does not pass through the filter. It can still be bypassed and is not a substitute for supervision. See [`docs/kid-mode.md`](./docs/kid-mode.md).
- **Local ASR:** FunASR SenseVoiceSmall by default, with no cloud transcription. WhisperLocal is picked automatically on GPU hosts and handles kids' voices better; SenseVoiceOnnx is a lighter option for low-RAM hosts.
- **Local or cloud TTS:** Piper (offline) or EdgeTTS (cloud), switched with a config change.
- **Streaming replies:** the voice provider streams the model's reply into TTS sentence by sentence, so Dotty starts talking before the whole answer is written.
- **Face expressions:** every reply starts with an emoji that the firmware turns into a face (smile, laugh, sad, surprise, thinking, angry, love, sleepy, neutral). The server makes sure each reply leads with exactly one face the firmware supports.
- **Voice tools:** mid-conversation, the pi agent can remember things and people and look them up later, pass a hard question to a bigger model, take a photo and describe it, and play a song.
- **States, toggles and LEDs:** six states (`idle / talk / story_time / security / sleep / dance`) plus two independent toggles (`kid_mode`, `smart_mode`), all owned by the firmware StateManager and shown on the 12-pixel LED ring. See [`docs/modes.md`](./docs/modes.md).
- **Privacy sleep:** in `sleep`, the firmware turns off face detection, voice processing and wake-word detection. Only a head touch or an explicit dashboard state change wakes it, not a face or a voice. This stops the normal camera and microphone paths; it is not a hardware power cut.
- **Vision:** the robot's camera can take a photo for a vision model to describe. The default is a cloud API (OpenRouter); to keep frames on your LAN, see [Keeping vision and audio on the LAN](./docs/brain.md#keeping-vision-and-audio-on-the-lan).
- **Calendar context:** optional calendar integration adds upcoming events to the conversation.
- **Hackable:** every seam can be swapped: LLM, TTS, ASR, agent framework. Fork it, rip out what you don't want, wire in your own.

### States, Toggles & LEDs

Behaviour is **one of six states** (`idle / talk / story_time / security / sleep / dance`) plus two independent toggles (`kid_mode`, `smart_mode`), all owned by the firmware StateManager. Voice phrases, camera events and dashboard controls all go through it. Bench checks are tracked in [#38](https://github.com/BrettKinny/dotty-stackchan/issues/38).

> Note: `firmware/` is a release pointer, not the active development checkout. The pinned build (`fw-v1.3.5`, `c074907`) includes the StateManager, but later fixes may only be on the active fork, so check your actual revision. See "Firmware iteration" in [`CLAUDE.md`](./CLAUDE.md) and the submodule note in [`docs/modes.md`](./docs/modes.md).

The 12-pixel LED ring shows the current state at a glance. **Left ring pixels 0-5 are the state arc.** All six show the state colour, matching the dashboard's state buttons:

|   | State |
|---|---|
| ⚫ | `idle`: ambient awareness; ring off. Default. |
| 🟢 | `talk`: in a conversation. |
| 🟠 | `story_time`: a long-running interactive story. |
| ⚪ | `security`: watching the room (1 Hz white flash). |
| 🔵 | `sleep`: privacy sleep (see Features). Wake by head touch or a dashboard state change. |
| 🟣 | `dance`: rainbow sweep and choreography. |

On the right ring, **pixel 6 (top) is the face light**: yellow when a face is detected, green once it has been recognised. **Pixels 8 and 9 are the toggle lights** for kid_mode (salmon pink) and smart_mode (orange), and **pixel 11 (bottom) lights red while it's your turn to speak**. Pixels 7 and 10 are reserved and stay off. Seeing a face moves Dotty from `idle` to `talk`; recognising who it is runs alongside and feeds the conversation.

> Older firmware from before the StateManager (the historical `35f701a` pin) uses pixels 6 and 11 differently: 6 is a green microphone light and 11 a red camera light. The pinned and current firmware use the layout above.

Full state list, colour palette, transition diagram and how each state is implemented: [`docs/modes.md`](./docs/modes.md).

### Web dashboard (locally hosted)

The dashboard is served at `http://<XIAOZHI_HOST>:8081/ui`. It shows host status, the Kid Mode and Smart Mode toggles, a state switcher, a perception card (face and identity), emoji presets, and a live log of turns, perception events and errors. Light and dark themes follow the system setting. It runs as a small FastAPI service (`bridge.py`) on your own hardware, and no external service sees your data.

<p align="center">
  <img src="docs/assets/dashboard-light.png" alt="Dotty dashboard, light theme" width="48%">
  &nbsp;
  <img src="docs/assets/dashboard-dark.png" alt="Dotty dashboard, dark theme" width="48%">
</p>

### Reference deployment

- **Hardware:** M5Stack StackChan (CoreS3 + servo kit), running firmware built from the [`BrettKinny/StackChan`](https://github.com/BrettKinny/StackChan) fork of `m5stack/StackChan`.
- **Brain:** a **pi** coding agent in the `dotty-pi` container. It runs `qwen3.5:4b` on local [llama-swap](./docs/cookbook/llama-swap-concurrent-models.md) for the conversation and passes hard questions to `qwen3.6:27b-think` (also on llama-swap) through its `think_hard` tool. xiaozhi-server's `PiVoiceLLM` provider hands each voice turn to the agent. See [`docs/brain.md`](./docs/brain.md).
- **Voice I/O:** xiaozhi-esp32-server in Docker (any Linux Docker host).

### What runs where

| Component | Host | Notes |
|---|---|---|
| StackChan (device) | ESP32-S3 on the desk | Firmware from the `BrettKinny/StackChan` fork (see `SETUP.md`) |
| xiaozhi-esp32-server | server (`<XIAOZHI_HOST>`) | Docker: voice I/O, ports 8000 and 8003 |
| dotty-pi | server (`<XIAOZHI_HOST>`) | Docker: the pi agent, Dotty's brain |
| dotty-behaviour | server (`<XIAOZHI_HOST>`) | Docker, FastAPI: perception, ambient behaviour, vision, greeter; port 8090 |
| dashboard service | server (`<XIAOZHI_HOST>`) | Docker, FastAPI: the admin dashboard (`bridge.py`); port 8081 |
| Admin workstation | any LAN box | Development and `ssh` only |

### Get it running

The stack is the robot plus four server-side pieces: xiaozhi-server (voice I/O), `dotty-pi` (the pi agent brain), `dotty-behaviour` (perception, ambient behaviour and the greeter) and the admin dashboard. All four run as Docker containers on one host, next to a local model backend ([llama-swap](./docs/cookbook/llama-swap-concurrent-models.md), or [Ollama](./docs/cookbook/run-fully-local.md) for the simpler single-binary option).

Then:

- [`docs/quickstart.md`](./docs/quickstart.md): the 15-minute happy path from flashing to a first conversation, with the placeholder table, deployment layout, endpoints, reboot survival and common ops snippets.
- [`docs/troubleshooting.md`](./docs/troubleshooting.md): look up a symptom to find common (and obscure) failures.

### Support

Questions, bugs, or "this didn't work for me": [open a GitHub issue](https://github.com/BrettKinny/dotty-stackchan/issues). That's the best way to reach me. Occasional updates also go up on [r/stackchan](https://www.reddit.com/r/stackchan/).

### Deeper reference

For what the stack *is* underneath (hardware specs, protocol docs, model facts, and features we aren't using), see [`docs/`](./docs/README.md):

- [docs/architecture.md](./docs/architecture.md): end-to-end data flow, topology, deployment files, admin surface, perception bus, threat model.
- [docs/hardware.md](./docs/hardware.md): the M5Stack StackChan body, firmware lineage and on-device MCP tool catalogue.
- [docs/voice-pipeline.md](./docs/voice-pipeline.md): xiaozhi-esp32-server internals, FunASR/SenseVoice, VAD, TTS.
- [docs/brain.md](./docs/brain.md): the model matrix, the pi agent runtime, and how voice turns reach it.
- [docs/protocols.md](./docs/protocols.md): Xiaozhi WS framing, MCP over WS, pi RPC, the dashboard HTTP API, the emotion channel.
- [docs/modes.md](./docs/modes.md): states, the LED contract and the transition diagram, with what has shipped and what is planned.
- [docs/latent-capabilities.md](./docs/latent-capabilities.md): features upstream supports that we aren't using yet.
- [docs/references.md](./docs/references.md): upstream URLs, model cards, licences.

### References

- xiaozhi-esp32-server: https://github.com/xinnan-tech/xiaozhi-esp32-server
- xiaozhi-esp32 firmware (upstream): https://github.com/78/xiaozhi-esp32
- StackChan (hardware + open firmware): https://github.com/m5stack/StackChan
- Emotion protocol: https://xiaozhi.dev/en/docs/development/emotion/
