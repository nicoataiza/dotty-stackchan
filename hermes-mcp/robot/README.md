# stackchan-robot (Hermes MCP server)

Allow-listed body tools for the standalone StackChan brain, built **only** on commands the unflashed robot reports (`docs/stock-firmware-tools.json`, firmware V1.6.2) and reached through xiaozhi's `/xiaozhi/admin/*` routes. AI-drafted (Claude Sonnet 5.5); human review pending.

## Supported and unsupported

| Candidate | Status | Manifest command / reason |
|---|---|---|
| `robot_lights(color, brightness 0-80, off)` | supported | `self.robot.set_led_color` via `POST /xiaozhi/admin/mcp-call`. The command takes 0-168 per channel and has no brightness argument, so brightness scales the colour's brightest channel (80 = 168). The onboard LED only, not room lights |
| `robot_look(yaw -90..90, pitch 3..85)` | supported | `self.robot.set_head_angles` via `POST /xiaozhi/admin/set-head-angles` (speed fixed at the "natural" 150). Both axes are required because the route cannot leave one unchanged. Clamped inside the firmware's own -128..128 / 0..90 |
| `robot_what_do_you_see(question <= 300 chars)` | supported | `self.camera.take_photo` via `POST /xiaozhi/admin/take-photo`, then DeepSeek (`deepseek-flash`, image input) describes the photo. At most one photo per 5 s |
| `robot_camera(on=true, minutes 1..10 =5)` | supported (nous-girl + `camera-stream.patch`) | `self.camera.stream` via `POST /xiaozhi/admin/mcp-call`. On: refused in Kid Mode (the sink's `/mcp/vision/stream/status` says so), then succeeds only once the first frame reaches the sink (`/mcp/vision/stream/latest`, within 8 s); the robot ends the conversation after the reply (`end_chat`). Off: tells the robot and closes the sink's upload. Watched on the dashboard's Camera card |
| `robot_face(emotion)` | **unsupported** | The stock manifest has no face or emotion command. No admin route sends an emotion frame on its own (`say`, `inject-text`, `play-asset` carry none); the face changes only from the leading emoji of a spoken reply, which Phase 5's provider guarantees. The SOUL snippet tells the model so |
| `robot_status()` | **unsupported** | `self.get_device_status` exists, but `mcp-call` is fire-and-forget: the device's reply is only written to xiaozhi's log and no admin route returns it, so a status tool could not report the values. Connectivity alone (`GET /xiaozhi/admin/devices`) is not a manifest command. Revisit if an admin route that returns device replies is added |

There is no pass-through: callers cannot name a device tool, and out-of-range values are clamped (unknown colours, non-numbers and missing arguments are refused). Tools return `{"ok", "say", "data"}` in Python (`tools.call`); the MCP server returns `{"ok", "say"}` to the model.

**`ok` means "delivered to the robot", not "executed".** The routes answer as soon as the frame is queued. A robot that is not in a session answers 503, which the tools speak as "not connected to my body" (`error: robot_offline`); a 4xx/5xx or a body without `ok: true` is `rejected` / `http_N` / `device_error`.

## Reusable LED call

`stackchan_robot.tools.set_led(red, green, blue, timeout_s=3.0)` (in `hermes-mcp/robot/stackchan_robot/tools.py`) sets the onboard LED, clamps each channel to 0..168 and never raises. Phase 7's tool-use indicator should call it (put `hermes-mcp/robot` on `sys.path`).

## Photo sink (open item)

The robot POSTs the JPEG to xiaozhi's `/mcp/vision/explain` (stock VLLM handler); nothing keeps it for us. `robot_what_do_you_see` therefore polls `DOTTY_VISION_LATEST_URL?since=<epoch>` until it answers 200: either image bytes (`image/jpeg` or `image/png`, at most 4 MB, described by DeepSeek and discarded, never logged or stored) or Dotty's `{"description": str}` JSON (used as is). 204/404 mean "nothing newer yet". Until something serves that URL the tool says "I can't see properly right now" (`vision_not_configured`) and takes no photo.

## Environment

| Variable | Default |
|---|---|
| `DOTTY_ADMIN_URL`, `DOTTY_ADMIN_TOKEN` | required (token sent as `X-Admin-Token`, never logged) |
| `DOTTY_VISION_LATEST_URL` | required for the photo tool |
| `DEEPSEEK_API_KEY` | required for the photo tool |
| `DEEPSEEK_BASE_URL`, `STACKCHAN_VISION_MODEL` | `https://api.deepseek.com/v1`, `deepseek-flash` |
| `STACKCHAN_PHOTO_TIMEOUT_S` | 25 (other tools 5 s) |

Secrets live in the profile `.env` (mode 600) and reach the server through `hermes-profile/mcp/robot.yaml`'s `env:`.

## Run and test

* Registered by `hermes-profile/mcp/robot.yaml` (server key `robot`); check with `hermes -p stackchan mcp test robot`. `install.sh` also appends `hermes-profile/soul/robot.md` to SOUL.
* `python hermes-mcp/robot/stackchan_robot/server.py --selftest` runs offline against a loopback fake.
* `pytest hermes-mcp/robot/tests` (part of `make test`). Real routes are checked on the Pi in Phase 7.
