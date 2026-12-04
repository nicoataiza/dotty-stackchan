"""Throwaway child process: parse one ICS feed and expand the events inside one window.

Runs as ``python -I _worker.py <start-iso> <end-iso> <zone> <budget-s>`` with the ICS bytes on stdin
and prints one JSON object. It exists so that nothing a hostile feed can make the parser or the
recurrence expander do (endless expansion, huge memory) outlives a tool call: the parent kills it at
the deadline, and it carries its own memory and CPU ceilings.

One hostile event must never cost the others, so events are expanded one at a time:
  * dropped before expanding: duplicates, per-second/minute rules, rules whose estimated iteration
    count (periods since DTSTART x the BYxxx cross product) or output is too large, RDATE floods;
  * every expansion has its own wall-clock alarm and its own error handling (a ``MemoryError`` or a
    slow rule skips that one event);
  * the answer is cut by time in the window, never by input order.
Only raw SUMMARY text leaves here (truncated); the parent cleans titles. AI-drafted (Claude Sonnet 5.5);
human review pending.
"""
from __future__ import annotations

import json
import re
import resource
import signal
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

MEMORY_LIMIT = 768 * 1024 * 1024
CPU_LIMIT_S = 20                  # last-resort backstop; the per-event alarms normally fire first
MAX_OCCURRENCES = 500             # per feed, after expansion, earliest first
MAX_PER_EVENT = 50
MAX_RECURRING_GROUPS = 300
MAX_RDATES = 500
MAX_ITERATIONS = 300_000          # estimated expander iterations for one rule
MAX_EMITTED = 20_000              # estimated occurrences of one event inside the window
MIN_ALARM_S = 0.05
SIMPLE_CHUNK = 200
RAW_TITLE_MAX = 400
EVENT_ALARM_S = 1.0
# A rule that fires every second or minute has no place in a personal calendar.
RUNAWAY_FREQS = {"SECONDLY", "MINUTELY"}
PERIOD_S = {"YEARLY": 365 * 86400, "MONTHLY": 30 * 86400, "WEEKLY": 7 * 86400, "DAILY": 86400, "HOURLY": 3600}
IMPLICIT_DAYS = {"YEARLY": 53, "MONTHLY": 5}      # weekday occurrences a bare BYDAY adds per period
BY_KEYS = ("BYMONTH", "BYWEEKNO", "BYYEARDAY", "BYMONTHDAY", "BYDAY", "BYHOUR", "BYMINUTE", "BYSECOND")
DEDUPE_KEYS = ("SUMMARY", "DTSTART", "DTEND", "DURATION", "RRULE", "RDATE", "RECURRENCE-ID", "STATUS")


class _Slow(BaseException):
    """The per-event alarm fired (BaseException so no library ``except Exception`` swallows it)."""


class _alarm:
    def __init__(self, seconds: float) -> None:
        self.seconds = max(0.05, seconds)

    def __enter__(self) -> None:
        def fire(signum, frame):
            raise _Slow()
        self.old = signal.signal(signal.SIGALRM, fire)
        signal.setitimer(signal.ITIMER_REAL, self.seconds)

    def __exit__(self, *exc) -> bool:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, self.old)
        return False


def _as_list(value) -> list:
    return value if isinstance(value, list) else ([] if value is None else [value])


def _naive(value) -> datetime:
    moment = value if isinstance(value, datetime) else datetime.combine(value, datetime.min.time())
    return moment.replace(tzinfo=None)


def _runaway(comp) -> bool:
    return any(str(f).upper() in RUNAWAY_FREQS for rule in _as_list(comp.get("RRULE"))
               for f in rule.get("FREQ", []))


def _estimate(comp, window_start: datetime, window_end: datetime) -> tuple[float, float]:
    """``(iterations, emitted)``: a deliberately high guess of the expander's work for this event and of
    the occurrences it would produce inside the window. Anything unusual raises (the caller skips it).

    Per period of FREQ the expander builds a candidate set that is the cross product of the BYxxx
    lists, and BYDAY and BYMONTHDAY expand implicitly (every matching weekday of the year or month),
    so those are multiplied by how many days a period holds.
    """
    iterations = emitted = 0.0
    if sum(len(r.dts) for r in _as_list(comp.get("RDATE"))) > MAX_RDATES:
        return float("inf"), float("inf")
    rules = _as_list(comp.get("RRULE"))
    if not rules:
        return 1.0, 1.0
    since = max(0.0, (_naive(window_end) - _naive(comp.start)).total_seconds())
    span = max(1.0, (_naive(window_end) - _naive(window_start)).total_seconds())
    for rule in rules:
        # A missing FREQ or a non-numeric INTERVAL raises here; the caller then skips the event.
        freq = str(rule["FREQ"][0]).upper()
        step = PERIOD_S[freq] * max(1, int(rule.get("INTERVAL", [1])[0]))
        per_period = 1
        for key in BY_KEYS:
            per_period *= max(1, len(rule.get(key, [])))
        days = [str(d) for d in rule.get("BYDAY", [])]
        if days and freq in IMPLICIT_DAYS:
            # "2TU" and "-1FR" are one day per period; a bare weekday is every such day in the period
            # (narrowed to one month when BYMONTH is given, otherwise a whole year or month).
            bare = sum(1 for d in days if not d.lstrip("+-")[:1].isdigit())
            mult = 5 if freq == "MONTHLY" or rule.get("BYMONTH") else IMPLICIT_DAYS[freq]
            per_period *= (len(days) - bare + bare * mult) / len(days)
        if freq == "YEARLY" and rule.get("BYMONTHDAY") and not rule.get("BYMONTH"):
            per_period *= 12
        it = max(1.0, since / step) * per_period
        counts = rule.get("COUNT")
        if counts:
            it = min(it, 2 * int(counts[0]) + per_period)
        iterations += it
        emitted += max(1.0, span / step) * per_period
    return iterations, emitted


def _local(value, zone):
    if isinstance(value, datetime):
        return value.replace(tzinfo=zone) if value.tzinfo is None else value.astimezone(zone)
    return value


def _moment(value, zone) -> datetime:
    return value if isinstance(value, datetime) else datetime.combine(value, datetime.min.time(), tzinfo=zone)


def _expand(calendar_cls, recurring, comps, timezones, start, end, zone, cap) -> list[list]:
    """At most ``cap`` occurrences (earliest first) of ``comps`` inside the window."""
    cal = calendar_cls()
    for tz in timezones:
        cal.add_component(tz)
    for comp in comps:
        cal.add_component(comp)
    out = []
    for occ in recurring.of(cal, components=["VEVENT"]).between(start, end):
        if str(occ.get("STATUS", "")).upper() == "CANCELLED":
            continue
        first, last = _local(occ.start, zone), _local(occ.end, zone)
        out.append([str(occ.get("SUMMARY", ""))[:RAW_TITLE_MAX], first, last, not isinstance(first, datetime)])
    out.sort(key=lambda o: _moment(o[1], zone))
    return out[:cap]


def _fingerprint(comp) -> tuple:
    """What makes two events 'the same event' for de-duplication (the UID is deliberately left out)."""
    return tuple((k, b"|".join(p.to_ical() for p in _as_list(comp[k]))) for k in DEDUPE_KEYS if k in comp)


_EDGE = re.compile(rb"BEGIN:VEVENT|END:VEVENT")
_IDENTITY = re.compile(rb"^(UID|DTSTAMP|CREATED|LAST-MODIFIED|SEQUENCE)[;:][^\n]*\n?", re.M)


def _drop_duplicate_blocks(raw: bytes) -> bytes:
    """Remove VEVENT blocks identical to an earlier one (ignoring UID and time stamps) *before*
    parsing, so a feed padded with thousands of copies costs one parse, not thousands. One linear
    pass over the BEGIN/END markers; a BEGIN with no END before the next BEGIN is left alone."""
    seen: set[bytes] = set()
    pieces, last, open_at = [], 0, None
    for edge in _EDGE.finditer(raw):
        if edge.group() == b"BEGIN:VEVENT":
            open_at = edge.start()
        elif open_at is not None:
            key = _IDENTITY.sub(b"", raw[open_at:edge.end()].replace(b"\r", b""))
            if key in seen:
                pieces.append(raw[last:open_at])
                last = edge.end()
            else:
                seen.add(key)
            open_at = None
    pieces.append(raw[last:])
    return b"".join(pieces)


def run(raw: bytes, start: datetime, end: datetime, zone: ZoneInfo, budget_s: float) -> dict:
    """The occurrences in ``[start, end)``; never raises for hostile content."""
    import icalendar
    import recurring_ical_events

    t0 = time.monotonic()
    cal = icalendar.Calendar.from_ical(_drop_duplicate_blocks(raw))
    timezones = list(cal.walk("VTIMEZONE"))
    skipped = failed = 0
    seen: set = set()
    groups: dict = {}
    cost: dict[str, float] = {}
    for n, comp in enumerate(cal.walk("VEVENT")):
        key = _fingerprint(comp)
        if key in seen:
            continue
        seen.add(key)
        try:
            iterations, emitted = (0.0, 0.0) if _runaway(comp) else _estimate(comp, start, end)
            if _runaway(comp) or iterations > MAX_ITERATIONS or emitted > MAX_EMITTED:
                skipped += 1
                continue
        except Exception:  # noqa: BLE001 - an event we cannot even size is not worth expanding
            skipped += 1
            continue
        uid = str(comp.get("UID", f"?{n}"))
        groups.setdefault(uid, []).append(comp)
        cost[uid] = cost.get(uid, 0.0) + iterations

    def left(share: float) -> float:
        return budget_s * share - (time.monotonic() - t0)

    def attempt(comps, share, cap, groups_left=1) -> list[list]:
        """Expand ``comps``; its alarm is its fair share of what is left, so a few slow events cannot
        starve the ones queued behind them."""
        nonlocal failed
        remaining = left(share)
        if remaining <= 0:
            failed += 1
            return []
        try:
            with _alarm(max(MIN_ALARM_S, min(EVENT_ALARM_S, remaining / groups_left))):
                return _expand(icalendar.Calendar, recurring_ical_events, comps, timezones, start, end, zone, cap)
        except (_Slow, Exception):  # noqa: BLE001 - one event's failure (MemoryError, slow rule) costs only that event
            failed += 1
            return []

    simple, recurring = [], []
    for uid, comps in groups.items():
        plain = len(comps) == 1 and not any(k in comps[0] for k in ("RRULE", "RDATE", "RECURRENCE-ID"))
        (simple if plain else recurring).append((cost[uid], comps))
    # Simple events: drop the clearly-outside ones cheaply, then expand nearest-first in chunks.
    window_lo, window_hi = _naive(start) - timedelta(days=2), _naive(end) + timedelta(days=2)
    near: list[tuple[float, object]] = []
    for _, comps in simple:
        try:
            first, last = _naive(comps[0].start), _naive(comps[0].end)
            if first < window_hi and last > window_lo:
                near.append((abs((first - _naive(start)).total_seconds()), comps[0]))
        except Exception:  # noqa: BLE001 - unreadable dates would fail a whole chunk: leave it out
            skipped += 1
    near.sort(key=lambda pair: pair[0])
    found: list[list] = []
    for i in range(0, len(near), SIMPLE_CHUNK):
        found += attempt([c for _, c in near[i:i + SIMPLE_CHUNK]], 0.5, MAX_OCCURRENCES)
    recurring.sort(key=lambda pair: pair[0])                       # cheapest first
    queue = recurring[:MAX_RECURRING_GROUPS]
    for i, (_, comps) in enumerate(queue):
        found += attempt(comps, 0.9, MAX_PER_EVENT, len(queue) - i)
    skipped += max(0, len(recurring) - MAX_RECURRING_GROUPS)

    found.sort(key=lambda o: _moment(o[1], zone))
    events, seen_out = [], set()
    for title, first, last, all_day in found:
        ident = (title, first.isoformat(), last.isoformat())
        if ident in seen_out:
            continue
        seen_out.add(ident)
        events.append([title, first.isoformat(), last.isoformat(), all_day])
        if len(events) >= MAX_OCCURRENCES:
            break
    return {"events": events, "skipped": skipped, "failed": failed}


def main(argv: list[str]) -> int:
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_LIMIT_S, CPU_LIMIT_S + 1))
    result = run(sys.stdin.buffer.read(), datetime.fromisoformat(argv[1]), datetime.fromisoformat(argv[2]),
                 ZoneInfo(argv[3]), float(argv[4]))
    json.dump(result, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
