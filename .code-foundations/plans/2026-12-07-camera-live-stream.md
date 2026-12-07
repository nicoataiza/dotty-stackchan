# Plan: camera live stream (Jenny firmware + Pi + dashboard)
**Created:** 2026-12-07
**Status:** in progress
**Complexity:** complex
**Check-ins:** quiet
<!-- AI-drafted (Claude Opus 5.5); human review pending. -->
---
## Context
The owner wants to see the robot's camera live in the Pi dashboard (behind its password), started by voice
("Hey Jenny, turn on the camera") or from the dashboard, without keeping a conversation (Pi/LLM) busy.
Design agreed 2026-12-06 (memory `github-publish-and-stream`):

- 320x240 JPEG frames, ~5-10 fps, only while armed; auto-stop after 5 min (default).
- After arming by voice she says one line, ends the conversation and goes to standby; she stays
  wakeable ("Hey Jenny, stop the camera").
- A "being watched" cue (LED).
- Refused in Kid Mode; refused unless microWakeWord is the active wake engine and internal RAM has a margin.

## Chosen approach: the robot pushes, the Pi serves
The robot opens ONE chunked HTTP POST (`multipart/x-mixed-replace`) to the Pi's xiaozhi HTTP server
(`/mcp/vision/stream`, same device token as photo uploads) and writes one JPEG part per frame. The sink keeps
only the newest frame in memory (never on disk). The dashboard reads it over loopback and serves MJPEG at
`/ui/pi/camera.mjpeg`, behind the dashboard login.

**Rejected: an MJPEG server on the robot.** It would be an unauthenticated listening port on the LAN, which
bypasses the dashboard password, and it costs an httpd task + sockets in internal RAM.

## Pieces
1. **Pi sink** (`custom-providers/xiaozhi-patches/vision_sink.py`): `StreamStore` (newest frame, sequence
   number, armed-at, frames, last-frame time); POST `/mcp/vision/stream` (device token, Device-Id match,
   per-frame cap, refused while Kid Mode is on, one uploader at a time); loopback GET
   `/mcp/vision/stream/latest?after=<seq>` (204 until a newer frame) and `/mcp/vision/stream/status`.
   POST `/mcp/vision/stream/stop` (loopback): the open upload is answered and closed, so the robot stops.
2. **Admin allowlist** (`device_command.py`): `self.camera.stream` `{on: bool, seconds: int 10..600, end_chat: bool}`.
3. **Robot tool** `robot_camera` (`hermes-mcp/robot`): on/off; Kid Mode refusal; arms via mcp-call, then waits
   up to ~6 s for the first frame (the admin route is fire-and-forget, so the first frame is the proof);
   off = mcp-call `on:false` + sink stop. nous-girl profile only (stock: refused).
4. **Voice shortcut** (`voice_intents.py` + `hermes_voice.py`): anchored "turn on/start the camera (stream)",
   "stop/turn off the camera" -> direct `robot_camera` (no Hermes round trip).
5. **Firmware** (`deploy/robot/nous-girl-build/camera-stream.patch`, after `pmic-i2c.patch`, `--no-stream-patch`):
   - `hg_stream_logic.h` (pure, host-tested): arm/refuse decision (engine, RAM margin, camera setting),
     deadline, frame pacing, end-chat flag expiry.
   - `EspVideo::StreamFrameJpeg`: newest frame -> JPEG (q50), no screen preview, follow-faces paused for the
     stream's duration (PhotoScope held by the stream task).
   - stream task (PSRAM stack): connect, write parts, stop on deadline / `on:false` / upload error / RAM drop.
     LED red (manual override) while streaming, `auto` after.
   - `self.camera.stream` MCP tool; `end_chat:true` makes the next TTS stop go idle (close the channel)
     instead of listening (expires after 60 s).
   - the AFE engine publishes its active wake engine name for the gate.
6. **Dashboard** (`bridge/pi_dashboard.py` + template): Camera card (start/stop, live `<img>`), MJPEG endpoint.
7. **Docs**: `docs/nous-girl-firmware-tools.json` entry, standalone-pi docs section, firmware build README.

## Done when
- [x] Python tests for sink, allowlist, tool, intents, dashboard pass (`uv run pytest`).
- [x] Host test of `hg_stream_logic.h` passes under ASan/UBSan; patch applies in `build.sh` order.
- [x] `build.sh` builds `jenny-stream-run1` cleanly (fresh work dir). App partition 4.96% free (0x44ce0): just under the 5% bar, flagged to the owner.
- [ ] On-robot test (owner's go to flash): voice arm/stop, dashboard arm/stop, auto-stop, Kid Mode refusal,
      wake word still works while streaming, fps + internal RAM low point logged.

## Constraints
Every flash needs the owner's explicit go in that session (`flash_firmware.py --update --backup-now`).
Firmware changes only as patches applied to pristine dj7. Conventions: `docs/code-standards.md`.
