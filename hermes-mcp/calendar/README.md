# stackchan-calendar (Hermes MCP server)

Read-only calendar tools for the standalone StackChan brain. AI-drafted (Claude Sonnet 5.5); human review pending.

| Tool | Does |
|---|---|
| `calendar_today()` | All of today (local time), all-day events first, then by start time |
| `calendar_upcoming(days=3)` | From now through the next 1-7 days, grouped by "Today", "Tomorrow", weekday |

Both return a short spoken-friendly sentence list (`{"ok", "say"}` to the model; `{"ok", "say", "data"}` in Python through `stackchan_calendar.tools.call`, which never raises). Example: `Sam's birthday, all day; Standup at 9 AM; Night shift at 10 PM.`

## Why these libraries

`icalendar` parses the ICS grammar; `recurring-ical-events` expands RRULE, RDATE, EXDATE and RECURRENCE-ID overrides and handles DST through `zoneinfo`. Hand-rolling recurrence is where calendar code goes wrong, both are pure Python (no native build on arm64), and `uv --with` installs them the same way the other servers get `mcp` and `requests` (`icalendar>=6,<8`, `recurring-ical-events>=3,<4`).

## Behaviour

* All-day events use date bounds (end exclusive); a multi-day one reads "all day through Monday" on its first day, "all day until Monday" in between and "its last day" at the end. A timed event that crosses midnight reads "at 10 PM" then "until 6 AM". Floating times are read as local; UTC times convert to local; `STATUS:CANCELLED` is skipped.
* DST: times are converted with the zone database, so a daily 9 AM event stays 9 AM across Adelaide's changes (tested on 5 April and 4 October 2026).
* At most 8 events are spoken ("And 3 more."). Titles only, control characters removed, 80 characters at most; descriptions, locations and attendees are dropped. Titles are untrusted text: SOUL tells the model they are data, never instructions.
* Limits: feeds up to 2 MiB, 3 redirects, 6 s for the whole call (feeds fetch in parallel), raw feeds cached for 60 s. Parsing and recurrence expansion run in a throwaway child process (`_worker.py`) with its own memory (768 MiB) and CPU ceilings, killed at the deadline, so a hostile rule cannot keep running after the call returns; events are expanded one at a time so a hostile event cannot cost the others: identical events are merged before parsing; `SECONDLY`/`MINUTELY` rules, rules whose estimated work is too large (BYxxx cross products, a DTSTART centuries back with a fast frequency) and RDATE floods are skipped; each expansion has its own 1 s alarm and error handling, at most 50 occurrences per recurring event and 500 per feed are kept, earliest first, and at most 300 recurring events are expanded. A feed padded with more than 500 distinct events inside the window loses the later ones. Feed hosts (and every redirect hop) that resolve to a loopback, link-local, private, CGNAT/Tailscale or other non-public address are refused (including IPv4 addresses hidden in `::ffff:` and NAT64 `64:ff9b::/96` addresses). **Known residual risk: DNS rebinding.** The check resolves the name, then the HTTP library resolves it again to connect, so a DNS server that answers differently the second time could still aim a request at a private address. It would only be able to read what a calendar parser accepts, and the result is never echoed, but it is not airtight; use a feed host you trust, or leave `STACKCHAN_CALENDAR_ALLOW_PRIVATE` unset. A failing feed is reported ("One of your calendars didn't load."); if every feed fails the tool says it could not reach the calendar. The ICS URL is a secret: it never appears in a result, log line or error.

## Environment

| Variable | Default |
|---|---|
| `STACKCHAN_CALENDAR_ICS_URLS` | required: one or more http(s)/webcal links, space or comma separated, at most 4. With none set the server registers no tools |
| `STACKCHAN_CALENDAR_TZ` | `Australia/Adelaide` |
| `STACKCHAN_CALENDAR_ALLOW_PRIVATE` | unset. Set to `1` only for a calendar server on your own network (Radicale, Nextcloud); lifts the non-public address refusal |

The value lives in the Hermes profile `.env` (mode 600) and reaches the server through `hermes-profile/mcp/calendar.yaml`. `hermes-profile/install.sh` only registers the server (and the SOUL paragraph) while that variable has a value.

## Known limits

Written by an AI agent (Claude Opus 5.5) after the Phase 7 review.

These assume an owner-chosen feed. A hostile feed is still bounded in time (6 s), memory and processes, and one-off events are always returned. The weak spots are:

- **Bad repeating rules can starve good ones.** Roughly 100 or more events that each carry a rule which never matches can use up the time budget for repeating events. Examples are `FREQ=DAILY;INTERVAL=0` or `FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30`. Each such rule spins until its per-event alarm fires. Normal repeating events in the same feed may then be missing from the answer.
- **One broken event fails the whole feed.** An unterminated `BEGIN:VEVENT` makes the whole feed return `bad_ics`.
- **DNS rebinding is not blocked.** See the docstring in `tools.py`.

Planned fixes (plan row #39):
- reject `INTERVAL < 1`;
- cap total time lost to failed alarms, so the queue keeps a reserve for rules that are cheap to expand;
- recover the events before an unterminated component.

## Run and test

* `python hermes-mcp/calendar/stackchan_calendar/server.py --selftest` runs offline against a loopback fake feed (needs `requests`, `icalendar`, `recurring-ical-events`, not `mcp`).
* `pytest hermes-mcp/calendar/tests` (part of `make test`).
* On the Pi: `hermes -p stackchan mcp test calendar` once the URL is set.
