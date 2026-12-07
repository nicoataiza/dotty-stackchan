# stackchan-apps (Hermes MCP server)

Small apps that the phone (the dashboard's **Apps** tab) and the robot (voice, through Hermes) share. The first one is the **focus timer**: a countdown you start and stop from either. AI-drafted (Claude Sonnet 5.5); human review pending.

## Tools

| Tool | What it does |
|---|---|
| `focus_timer_start(minutes 1-180, label?)` | Start, or restart, a countdown. The label is optional (at most 40 characters) |
| `focus_timer_stop()` | Stop the running countdown, keeping the time left |
| `focus_timer_status()` | Whether it is running and how long is left, as a sentence to speak |
| `focus_timer_extend(minutes 1-180)` | Add minutes to the running countdown (at most 180 minutes left in total) |

Each returns `{"ok", "say"}` to the model. Bad input (0 or 500 minutes, a word instead of a number, a 100-character label) is refused with a sentence the robot can speak; nothing raises.

## One state, three readers

`stackchan_apps/focus_timer.py` owns the state: one JSON file, `STACKCHAN_FOCUS_TIMER_FILE`.

- Hermes' MCP server (this package) runs on the Pi host and reads `~/stackchan-repo/deploy/pi/data/state/focus-timer.json` (set in `hermes-profile/mcp/apps.yaml`).
- The dashboard container mounts the same directory at `/data/state` (`deploy/pi/compose.yml`) and reads `/data/state/focus-timer.json`.
- Both are uid 1000, so there is no permission puzzle, and no network or credential between them. The trust boundary is the directory's owner. (The alternative, Hermes calling the dashboard's API, would put the dashboard password into the Hermes profile and make voice control depend on the dashboard container being up.)

Every change takes an `flock` on `focus-timer.json.lock`, re-reads the file, applies the change and replaces the file atomically (temp file, fsync, rename). A tap on the phone and "stop the timer" at the same moment are applied one after the other; neither is lost, and a reader never sees half a file. The lock wait is bounded (5 s). A corrupt or hand-edited file reads as "no timer", never as a crash.

- The xiaozhi container (root) is a third writer, for the robot's own Settings > Focus timer page (`POST /xiaozhi/apps/focus-timer`, `custom-providers/xiaozhi-patches/robot_apps.py`). It mounts this package read-only and uses `FocusTimer(path, adopt_dir_owner=True)`: as root it `fchown`s the lock and the temp file to the state directory's owner (mode 600) before the replace, so uid 1000 can still lock and replace the file; a refused chown fails the write instead of leaving a root-owned file. See `docs/nous-girl-firmware.md` section 11.

The timer is wall-clock (`ends_at` is an epoch), so it survives a restart of the dashboard, xiaozhi or Hermes. A timer that ends while nothing is looking is finished the first time anyone reads it.

## When it ends

The **dashboard process** runs the expiry watcher (`bridge/pi_apps.py`), one asyncio task. It claims the finished timer with a state transition under the lock (`pending` to `claimed`), so exactly one claimer exists even with several processes or a restart; then it has the robot say "Your 25 minute focus timer is done." and records what happened (`spoken`, `robot_offline`, `stale`, `error`). The phone shows the same state: a chip in the header, "Time's up", and, where the browser allows it, three beeps and a vibration once per finished timer.

**Whether the robot can be told depends on it being in a conversation.** The robot's WebSocket to xiaozhi opens on the wake word and closes afterwards (`firmware main/application.cc`: `OpenAudioChannel` on wake, `CloseAudioChannel` at the end of a session), and xiaozhi cannot open it. With no connection `POST /xiaozhi/admin/say` answers 503, so there is no server-side way to make an idle robot speak or light its LED. The watcher records `robot_offline` and the phone says "The robot is asleep, so it could not say it". It does not retry: a retry would eventually talk over a conversation the person had just started. Ask Hermes "how long is left?" any time and it answers from the same state ("The timer finished, 5 minutes ago."). A timer that ended more than 10 minutes before anything noticed (the Pi was off) is recorded `stale` and not spoken.

## Environment

| Variable | |
|---|---|
| `STACKCHAN_FOCUS_TIMER_FILE` | required; the state file path |

No secrets.

## Run and test

```
pytest hermes-mcp/apps/tests            # state, tools, MCP server (100% line coverage)
pytest tests/test_dashboard_pi_apps.py  # the dashboard side
```
