"""One hostile event must never cost the others: worker-level tests (in process, so coverage sees them)
plus end-to-end runs through the tool with a "Dentist" event next to every hostile rule.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

CAL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CAL_DIR))

from stackchan_calendar import _worker, tools  # noqa: E402
from stackchan_calendar.selftest import ADELAIDE, NOW, FakeFeed, calendar, fake_environment, vevent  # noqa: E402

DENTIST = vevent("dentist", "Dentist", "DTSTART;TZID=Australia/Adelaide:20260404T140000", "DURATION:PT1H")
START = datetime(2026, 4, 4, 0, 0, tzinfo=ADELAIDE)
END = START + timedelta(days=7)


def hostile(rule_lines, start="DTSTART;TZID=Australia/Adelaide:20200101T090000", uid="boom"):
    return vevent(uid, "Boom", start, "DURATION:PT1M", *rule_lines)


def nums(n):
    return ",".join(str(i) for i in range(n))


CASES = {
    "yearly_by_cross_product": hostile(["RRULE:FREQ=YEARLY;BYMONTH=1,2,3,4,5,6,7,8,9,10,11,12;BYMONTHDAY=" + nums(28).replace("0,", "1,", 1)
                                        + ";BYHOUR=" + nums(24) + ";BYMINUTE=" + nums(60) + ";BYSECOND=" + nums(60)]),
    "hourly_wide_bysecond": hostile(["RRULE:FREQ=HOURLY;BYSECOND=" + nums(60)]),
    "hourly_from_year_one": hostile(["RRULE:FREQ=HOURLY"], start="DTSTART:00010101T000000Z"),
    "yearly_byyearday": hostile(["RRULE:FREQ=YEARLY;BYYEARDAY=" + ",".join(str(i) for i in range(1, 366))
                                 + ";BYHOUR=" + nums(24) + ";BYMINUTE=" + nums(60)]),
    "secondly": hostile(["RRULE:FREQ=SECONDLY"]),
    "huge_count": hostile(["RRULE:FREQ=DAILY;COUNT=999999999"]),
    "rdate_flood": hostile(["RDATE;VALUE=DATE-TIME:" + ",".join(
        (datetime(2026, 4, 1) + timedelta(minutes=i)).strftime("%Y%m%dT%H%M%SZ") for i in range(3000))]),
}


def dentist_in(result):
    return [e for e in result["events"] if e[0] == "Dentist"]


@pytest.mark.parametrize("name", sorted(CASES))
def test_worker_returns_the_normal_event_next_to_a_hostile_one(name):
    started = time.monotonic()
    result = _worker.run(calendar(CASES[name], DENTIST), START, END, ADELAIDE, 4.0)
    assert time.monotonic() - started < 4.0
    assert len(dentist_in(result)) == 1


def test_twenty_thousand_duplicate_events_do_not_push_the_normal_one_out():
    dup = vevent("same", "Spam", "DTSTART;TZID=Australia/Adelaide:20260404T090000", "DURATION:PT30M")
    raw = calendar(*([dup] * 20000), DENTIST)
    result = _worker.run(raw, START, END, ADELAIDE, 4.0)
    assert len(dentist_in(result)) == 1 and sum(e[0] == "Spam" for e in result["events"]) == 1


def test_many_distinct_one_off_events_are_cut_by_time_not_input_order():
    spam = [vevent(f"s{i}", f"Spam {i}", f"DTSTART;TZID=Australia/Adelaide:2026040{5 + i % 2}T090000", "DURATION:PT30M")
            for i in range(800)]
    result = _worker.run(calendar(*spam, DENTIST), START, END, ADELAIDE, 6.0)
    assert len(result["events"]) <= _worker.MAX_OCCURRENCES
    assert len(dentist_in(result)) == 1           # today's event sorts before the flood on later days


@pytest.mark.parametrize("name", sorted(CASES))
def test_end_to_end_the_dentist_is_still_spoken(name):
    feed = FakeFeed()
    try:
        feed.bodies["/a.ics"] = calendar(CASES[name], DENTIST)
        with fake_environment(feed):
            started = time.monotonic()
            res = tools.call("calendar_upcoming", {"days": 7}, timeout_s=6.0, now=NOW)
            assert time.monotonic() - started < 6.0
    finally:
        feed.close()
    assert res["ok"] is True and "Dentist at 2 PM" in res["say"]


def test_a_memory_error_in_one_event_costs_only_that_event(monkeypatch):
    real = _worker._expand

    def flaky(cal_cls, rec, comps, *rest):
        if any(str(c.get("SUMMARY")) == "Boom" for c in comps):
            raise MemoryError
        return real(cal_cls, rec, comps, *rest)

    monkeypatch.setattr(_worker, "_expand", flaky)
    result = _worker.run(calendar(hostile(["RRULE:FREQ=DAILY"]), DENTIST), START, END, ADELAIDE, 4.0)
    assert len(dentist_in(result)) == 1 and result["failed"] == 1


def test_a_slow_event_is_interrupted_by_its_alarm_and_the_rest_survive(monkeypatch):
    real = _worker._expand

    def slow(cal_cls, rec, comps, *rest):
        if any(str(c.get("SUMMARY")) == "Boom" for c in comps):
            time.sleep(5)
        return real(cal_cls, rec, comps, *rest)

    monkeypatch.setattr(_worker, "_expand", slow)
    monkeypatch.setattr(_worker, "EVENT_ALARM_S", 0.2)
    started = time.monotonic()
    result = _worker.run(calendar(hostile(["RRULE:FREQ=DAILY"]), DENTIST), START, END, ADELAIDE, 4.0)
    assert time.monotonic() - started < 2.0
    assert len(dentist_in(result)) == 1 and result["failed"] == 1


def test_an_exhausted_budget_returns_what_it_has_instead_of_failing():
    result = _worker.run(calendar(DENTIST), START, END, ADELAIDE, 0.0)
    assert result["events"] == [] and result["failed"] >= 1


def test_the_alarm_restores_the_previous_handler():
    import signal
    before = signal.getsignal(signal.SIGALRM)
    with _worker._alarm(5):
        pass
    assert signal.getsignal(signal.SIGALRM) is before


def test_events_without_a_usable_start_are_skipped_not_fatal():
    no_start = "\r\n".join(["BEGIN:VEVENT", "UID:x", "DTSTAMP:20260101T000000Z", "SUMMARY:Nowhere", "END:VEVENT"])
    no_start_rule = "\r\n".join(["BEGIN:VEVENT", "UID:y", "DTSTAMP:20260101T000000Z", "SUMMARY:Nowhere2",
                                 "RRULE:FREQ=DAILY", "END:VEVENT"])
    result = _worker.run(calendar(no_start, no_start_rule, DENTIST), START, END, ADELAIDE, 4.0)
    assert len(dentist_in(result)) == 1 and result["skipped"] == 2 and result["failed"] == 0


def test_count_and_interval_keep_a_cheap_rule_cheap():
    old = "DTSTART;TZID=Australia/Adelaide:19900101T090000"
    ok = hostile(["RRULE:FREQ=DAILY;COUNT=5"], start=old, uid="a")
    sparse = hostile(["RRULE:FREQ=HOURLY;INTERVAL=1000"], start=old, uid="b")
    result = _worker.run(calendar(ok, sparse, DENTIST), START, END, ADELAIDE, 4.0)
    assert result["skipped"] == 0 and len(dentist_in(result)) == 1


def test_a_bad_interval_is_skipped_and_the_others_survive():
    bad = hostile(["RRULE:FREQ=DAILY;INTERVAL=0"], uid="z")
    result = _worker.run(calendar(bad, DENTIST), START, END, ADELAIDE, 4.0)
    assert len(dentist_in(result)) == 1


def test_too_many_recurring_groups_are_capped():
    many = [hostile(["RRULE:FREQ=WEEKLY"], uid=f"w{i}").replace("Boom", f"Boom {i}")
            for i in range(_worker.MAX_RECURRING_GROUPS + 5)]
    result = _worker.run(calendar(*many, DENTIST), START, END, ADELAIDE, 20.0)
    assert result["skipped"] >= 5 and len(dentist_in(result)) == 1


def test_main_runs_as_a_script_and_prints_json(tmp_path):
    import json
    import subprocess
    out = subprocess.run([sys.executable, "-I", str(CAL_DIR / "stackchan_calendar" / "_worker.py"),
                          START.isoformat(), END.isoformat(), "Australia/Adelaide", "4"],
                         input=calendar(DENTIST), capture_output=True, timeout=30)
    assert out.returncode == 0 and json.loads(out.stdout)["events"][0][0] == "Dentist"


def test_main_applies_its_limits_in_a_child_only(monkeypatch):
    calls = []
    monkeypatch.setattr(_worker.resource, "setrlimit", lambda which, limits: calls.append((which, limits)))
    monkeypatch.setattr(_worker.sys, "stdin", type("S", (), {"buffer": type("B", (), {"read": lambda self: calendar(DENTIST)})()})())
    assert _worker.main(["w", START.isoformat(), END.isoformat(), "Australia/Adelaide", "4"]) == 0
    assert len(calls) == 2


# ---- NAT64 and IPv4-mapped addresses -----------------------------------------------------------------

@pytest.mark.parametrize("address", ["64:ff9b::7f00:1", "64:ff9b::c0a8:101", "64:ff9b::a9fe:a9fe", "::ffff:127.0.0.1",
                                     "::ffff:10.0.0.1"])
def test_ipv4_inside_an_ipv6_address_is_judged_as_ipv4(monkeypatch, address):
    monkeypatch.delenv("STACKCHAN_CALENDAR_ALLOW_PRIVATE", raising=False)
    monkeypatch.setattr(tools, "_resolve", lambda host, port: [address])
    with pytest.raises(tools._ToolError) as err:
        tools._check_public("https://calendar.example/x.ics")
    assert err.value.data["error"] == "private_address"


def test_nat64_with_a_public_ipv4_is_allowed(monkeypatch):
    monkeypatch.delenv("STACKCHAN_CALENDAR_ALLOW_PRIVATE", raising=False)
    monkeypatch.setattr(tools, "_resolve", lambda host, port: ["64:ff9b::808:808", "2001:4860:4860::8888"])
    tools._check_public("https://calendar.example/x.ics")


def test_events_differing_only_in_unrelated_text_are_still_one_event():
    twin = vevent("t1", "Dentist", "DTSTART;TZID=Australia/Adelaide:20260404T140000", "DURATION:PT1H", "DESCRIPTION:other copy")
    result = _worker.run(calendar(DENTIST, twin), START, END, ADELAIDE, 4.0)
    assert len(dentist_in(result)) == 1


def test_all_day_cancelled_and_vtimezone_inputs_are_handled():
    vtz = "\r\n".join(["BEGIN:VTIMEZONE", "TZID:Australia/Adelaide", "BEGIN:STANDARD", "DTSTART:19700101T000000",
                       "TZOFFSETFROM:+0930", "TZOFFSETTO:+0930", "END:STANDARD", "END:VTIMEZONE"])
    allday = vevent("ad", "Holiday", "DTSTART;VALUE=DATE:20260405", "DTEND;VALUE=DATE:20260406")
    cancelled = vevent("c", "Gone", "DTSTART;TZID=Australia/Adelaide:20260404T150000", "DURATION:PT1H", "STATUS:CANCELLED")
    result = _worker.run(calendar(vtz, allday, cancelled, DENTIST), START, END, ADELAIDE, 4.0)
    titles = [e[0] for e in result["events"]]
    assert "Holiday" in titles and "Dentist" in titles and "Gone" not in titles
    assert [e for e in result["events"] if e[0] == "Holiday"][0][3] is True


@pytest.mark.parametrize("rule", ["RRULE:FREQ=DAILY;INTERVAL=abc", "RRULE:FREQ=BOGUS", "RRULE:FREQ=DAILY;COUNT=oops"])
def test_garbage_rules_do_not_take_the_feed_down(rule):
    result = _worker.run(calendar(hostile([rule]), DENTIST), START, END, ADELAIDE, 4.0)
    assert len(dentist_in(result)) == 1


def test_the_same_occurrence_from_two_differently_written_events_is_listed_once():
    again = vevent("d2", "Dentist", "DTSTART;TZID=Australia/Adelaide:20260404T140000", "DURATION:PT1H", "RRULE:FREQ=DAILY;COUNT=1")
    result = _worker.run(calendar(DENTIST, again), START, END, ADELAIDE, 4.0)
    assert len(dentist_in(result)) == 1


# ---- fairness: expensive-but-plausible rules must not starve the normal ones ------------------------------

def slow_rule(i):
    """Yearly since 1900 with BYDAY x BYHOUR x BYMINUTE: looks affordable without the implicit weekday expansion."""
    return hostile(["RRULE:FREQ=YEARLY;BYDAY=MO,TU,WE,TH,FR,SA,SU;BYHOUR=" + nums(24) + ";BYMINUTE="
                    + ",".join(str(i % 50 + j) for j in range(10))],
                   start="DTSTART:19000101T000000Z", uid=f"slow{i}").replace("Boom", f"Boom {i}")


STANDUP = vevent("wk", "Weekly standup", "DTSTART;TZID=Australia/Adelaide:20260105T100000", "DURATION:PT1H",
                 "RRULE:FREQ=WEEKLY;BYDAY=SA")


@pytest.mark.parametrize("n", [1, 5, 10, 60])
def test_n_expensive_rules_before_normal_ones_do_not_starve_them(n):
    raw = calendar(*[slow_rule(i) for i in range(n)], STANDUP, DENTIST)
    started = time.monotonic()
    result = _worker.run(raw, START, END, ADELAIDE, 5.0)
    assert time.monotonic() - started < 5.0
    titles = [e[0] for e in result["events"]]
    assert "Dentist" in titles and titles.count("Weekly standup") == 1       # Saturday 4 April


@pytest.mark.parametrize("n", [1, 10, 60])
def test_the_same_through_the_tool(n):
    feed = FakeFeed()
    try:
        feed.bodies["/a.ics"] = calendar(*[slow_rule(i) for i in range(n)], STANDUP, DENTIST)
        with fake_environment(feed):
            res = tools.call("calendar_upcoming", {"days": 7}, timeout_s=6.0, now=NOW)
    finally:
        feed.close()
    assert res["ok"] and "Dentist at 2 PM" in res["say"] and "Weekly standup at 10 AM" in res["say"]


def test_the_implicit_weekday_expansion_is_in_the_estimate():
    import icalendar
    cal = icalendar.Calendar.from_ical(calendar(slow_rule(0)))
    iterations, _ = _worker._estimate(next(iter(cal.walk("VEVENT"))), START, END)
    assert iterations > _worker.MAX_ITERATIONS


@pytest.mark.parametrize("rule,start", [
    ("RRULE:FREQ=DAILY", "19900101T090000"),
    ("RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", "19900101T090000"),
    ("RRULE:FREQ=MONTHLY;BYDAY=2TU", "19900101T090000"),
    ("RRULE:FREQ=MONTHLY;BYDAY=-1FR", "19900101T090000"),
    ("RRULE:FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR", "19900101T090000"),
    ("RRULE:FREQ=YEARLY", "19500101T090000"),
    ("RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU", "19500101T090000"),
    ("RRULE:FREQ=YEARLY;BYMONTH=4;BYMONTHDAY=4", "19500101T090000"),
    ("RRULE:FREQ=YEARLY;BYMONTHDAY=4", "19500101T090000"),
])
def test_ordinary_long_running_rules_are_kept(rule, start):
    import icalendar
    event = vevent("ok", "Keep", f"DTSTART;TZID=Australia/Adelaide:{start}", "DURATION:PT1H", rule)
    comp = next(iter(icalendar.Calendar.from_ical(calendar(event)).walk("VEVENT")))
    iterations, emitted = _worker._estimate(comp, START, END)
    assert iterations <= _worker.MAX_ITERATIONS and emitted <= _worker.MAX_EMITTED
    result = _worker.run(calendar(event, DENTIST), START, END, ADELAIDE, 4.0)
    assert result["skipped"] == 0 and len(dentist_in(result)) == 1


def test_many_unterminated_begin_markers_are_handled_in_linear_time():
    junk = b"BEGIN:VEVENT\r\nSUMMARY:x\r\n" * 60000
    started = time.monotonic()
    out = _worker._drop_duplicate_blocks(junk + calendar(DENTIST))
    assert time.monotonic() - started < 1.0 and b"Dentist" in out


def test_an_unterminated_begin_followed_by_a_real_block_keeps_the_real_block():
    raw = b"BEGIN:VEVENT\r\nSUMMARY:dangling\r\n" + calendar(DENTIST)
    assert b"Dentist" in _worker._drop_duplicate_blocks(raw)


@pytest.mark.parametrize("n", [5, 10, 60])
def test_even_if_the_estimate_is_fooled_fair_slices_keep_the_normal_rules_alive(monkeypatch, n):
    """The estimate says every rule is cheap (all equal, so file order decides); the slow ones really are slow."""
    monkeypatch.setattr(_worker, "_estimate", lambda comp, a, b: (1.0, 1.0))
    raw = calendar(*[slow_rule(i) for i in range(n)], STANDUP, DENTIST)
    started = time.monotonic()
    result = _worker.run(raw, START, END, ADELAIDE, 5.0)
    assert time.monotonic() - started < 5.5
    titles = [e[0] for e in result["events"]]
    assert "Dentist" in titles and titles.count("Weekly standup") == 1
    assert result["failed"] >= 1
