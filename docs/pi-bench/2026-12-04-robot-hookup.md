<!-- AI-drafted (Claude Opus 5.5), evidence collected by the orchestrator agent; reviewed by the owner. -->
# Stock robot hookup evidence: DW-2.2 and DW-2.3 (2026-12-04)

The robot is a stock M5Stack StackChan on firmware **V1.6.2**. It was not flashed. Only one NVS key, `wifi.ota_url`, was written, using `deploy/robot/set_ota_url.py`:
- The backup was taken first.
- The write was verified byte-for-byte.
- The undo command is `set_ota_url.py --restore <backup-dir>`.

## Why the container log no longer shows these lines

At 01:24 ACDT (`StartedAt 2026-12-03T14:54:21Z`), the xiaozhi container was recreated for the Phase 2 OTA and toggle-gate fixes. That recreate wiped its earlier log.

The lines below were captured by the orchestrator from `docker logs xiaozhi-esp32-server` during the session. The container clock is UTC+10, the host clock is ACDT (UTC+10:30), and the robot's IP, its MAC and the owner's name are replaced with placeholders.

```
00:50:46 [ota_handler] OTA请求设备ID: <ROBOT_MAC>                 # robot's boot-time OTA check
00:51:04 [connection] <ROBOT_IP> conn - Headers: {… 'device-id': '<ROBOT_MAC>', …}
00:51:06 [textMessageProcessor] 收到hello消息：{"type":"hello","version":1,"features":{"mcp":true,…}
00:51:07 [device_mcp] 客户端设备支持的工具数量: 11                  # 11 device tools listed
00:51:08 [asr.base] 识别文本: What's your name.
00:51:12 [sendAudioHandle] 发送第一段语音: I'm StackChan, a little desk robot
00:51:22 [asr.base] 识别文本: Call me <NAME>.
00:51:25 [sendAudioHandle] 发送音频消息: … Nice to meet you / <NAME> / I'll remember that name for next time
00:51:35 [asr.base] 识别文本: What's the weather tomorrow?
```

## Evidence that still persists on the Pi (Hermes, host time ACDT)

`~/.hermes/profiles/stackchan/logs/agent.log`:

```
01:21:10 agent.turn_context: conversation turn: session=api-1796cb6b28fbdad5 model=deepseek-flash provider=deepseek platform=api_server history=0 msg="what's your name …
01:21:22 agent.turn_context: conversation turn: session=api-b39e04f4aa49fc3d … history=2 msg='Call me <NAME>. …
01:21:35 agent.turn_context: conversation turn: session=api-b39e04f4aa49fc3d … history=4 msg="What's the weather to…
```

`~/.hermes/profiles/stackchan/logs/gateway.log` shows `inbound message` / `response ready` pairs at 01:21:09 → 01:21:12 (3.6 s) and at 01:21:22 → 01:21:25 (3.0 s).

`memories/USER.md` gained `User's name is <NAME>` from the spoken turn.

## DW-2.3: tool capture

`docs/stock-firmware-tools.json` was captured from the real robot's `tools/list` reply. Steps:
1. The orchestrator ran `python3 deploy/pi/capture_tools.py --out /tmp/stock-firmware-tools.json --probe deploy/pi/.env` on the Pi right after the session above.
2. The command printed `wrote 11 tools …` and `admin mcp-call probe: {"ok": true, "tool": "self.get_device_status", …}`.
3. The file was copied into the repo unchanged.

The robot listed these 11 tools:
- `self.audio_speaker.set_volume`
- `self.camera.take_photo`
- `self.get_device_status`
- `self.robot.create_reminder`
- `self.robot.get_head_angles`
- `self.robot.get_reminders`
- `self.robot.set_head_angles`
- `self.robot.set_led_color`
- `self.robot.stop_reminder`
- `self.screen.set_brightness`
- `self.screen.set_theme`

They match `mcp_server.AddTool` in m5stack/StackChan V1.6.2 `firmware/main/hal/hal_mcp.cpp`, plus the xiaozhi base tools. The fake device lists only 2 tools, so it cannot be the source of this file.
