"""Pi host readers (bridge/pi_host.py): DW-6.7 health card data and the recent-voice-turns log parser.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import pi_host  # noqa: E402
from bridge.pi_host import HostPaths  # noqa: E402

MEMINFO = "MemTotal:        4145856 kB\nMemFree:          100000 kB\nMemAvailable:    2621440 kB\nSwapTotal:       2097152 kB\nSwapFree:        2097152 kB\nBogus line\nHugePages_Total:       0\n"


@pytest.fixture
def host(tmp_path):
    (tmp_path / "thermal").write_text("69950\n")
    (tmp_path / "hwmon" / "hwmon0").mkdir(parents=True)
    (tmp_path / "hwmon" / "hwmon2").mkdir()
    (tmp_path / "hwmon" / "hwmon2" / "fan1_input").write_text("3200\n")
    (tmp_path / "meminfo").write_text(MEMINFO)
    (tmp_path / "throttled").write_text("throttled=0xe0000\n")
    paths = HostPaths(tmp_path / "thermal", tmp_path / "hwmon", tmp_path / "meminfo", tmp_path / "throttled")
    return paths


def test_DW_6_7_health_shows_temp_fan_throttle_ram_and_swap(host):
    now = host.throttled.stat().st_mtime + 5
    h = pi_host.health(host, now=lambda: now)
    assert h["cpu_temp_c"] == 69.95 and h["fan_rpm"] == 3200
    assert h["throttled"] == {"raw": "0xe0000", "now": [],
                              "since_boot": ["ARM frequency capped", "throttled", "soft temperature limit"]}
    assert h["ram"] == {"used_mb": (4145856 - 2621440) // 1024, "total_mb": 4145856 // 1024, "pct": 37}
    assert h["swap"] == {"used_mb": 0, "total_mb": 2048, "pct": 0}


@pytest.mark.parametrize("word, now, since", [
    (0x0, [], []),
    (0x1, ["under-voltage"], []),
    (0x50005, ["under-voltage", "throttled"], ["under-voltage", "throttled"]),
    (0xf000f, ["under-voltage", "ARM frequency capped", "throttled", "soft temperature limit"],
     ["under-voltage", "ARM frequency capped", "throttled", "soft temperature limit"]),
    (0x8, ["soft temperature limit"], []),
])
def test_decode_throttled_table(word, now, since):
    d = pi_host.decode_throttled(word)
    assert (d["now"], d["since_boot"], d["raw"]) == (now, since, f"0x{word:x}")


def test_fan_reading_zero_is_a_reading_and_absent_is_none(host):
    (host.hwmon / "hwmon2" / "fan1_input").write_text("0\n")
    assert pi_host.health(host)["fan_rpm"] == 0
    (host.hwmon / "hwmon2" / "fan1_input").unlink()
    assert pi_host.health(host)["fan_rpm"] is None
    (host.hwmon / "hwmon2" / "fan1_input").write_text("n/a")
    assert pi_host.health(host)["fan_rpm"] is None


def test_throttle_word_stale_missing_or_garbled_is_none(host):
    mtime = host.throttled.stat().st_mtime
    assert pi_host.health(host, now=lambda: mtime + pi_host.THROTTLE_STALE_S - 1)["throttled"] is not None  # below
    assert pi_host.health(host, now=lambda: mtime + pi_host.THROTTLE_STALE_S)["throttled"] is not None      # at
    assert pi_host.health(host, now=lambda: mtime + pi_host.THROTTLE_STALE_S + 1)["throttled"] is None      # above
    host.throttled.write_text("garbage")
    assert pi_host.health(host, now=lambda: mtime)["throttled"] is None
    host.throttled.unlink()
    assert pi_host.health(host)["throttled"] is None


def test_a_bare_hex_word_is_accepted(host):
    host.throttled.write_text("0x0")
    assert pi_host.health(host, now=lambda: host.throttled.stat().st_mtime)["throttled"]["raw"] == "0x0"


def test_everything_missing_degrades_to_none(tmp_path):
    gone = HostPaths(tmp_path / "a", tmp_path / "b", tmp_path / "c", tmp_path / "d")
    assert pi_host.health(gone) == {"cpu_temp_c": None, "fan_rpm": None, "throttled": None, "ram": None, "swap": None}


def test_default_paths_are_the_real_host_files():
    h = pi_host.health()  # runs against this machine's /sys and /proc; must not raise
    assert set(h) == {"cpu_temp_c", "fan_rpm", "throttled", "ram", "swap"}
    assert h["ram"] is None or h["ram"]["total_mb"] > 0


def test_no_swap_configured_reads_as_zero_not_missing(host):
    host.meminfo.write_text("MemTotal: 1000 kB\nMemAvailable: 500 kB\n")
    assert pi_host.health(host)["swap"] == {"used_mb": 0, "total_mb": 0, "pct": 0}
    host.meminfo.write_text("MemFree: 1 kB\n")
    assert pi_host.health(host)["ram"] is None and pi_host.health(host)["swap"] is None


def test_garbled_temperature_is_none(host):
    host.thermal.write_text("hot")
    assert pi_host.health(host)["cpu_temp_c"] is None


# --- recent turns ---------------------------------------------------------------------------
REAL = """\
2026-12-04 03:42:55,921 INFO [api-b5e18c157b5dacbf] agent.turn_context: conversation turn: session=api-b5e18c157b5dacbf model=deepseek-flash provider=deepseek platform=api_server history=0 msg='bench prompt'
2026-12-04 04:00:52,658 INFO [stackchan-f269c332-908e-4d17-bfc2-9c1aaf821a58] agent.turn_context: conversation turn: session=stackchan-f269c332-908e-4d17-bfc2-9c1aaf821a58 model=deepseek-flash provider=deepseek platform=api_server history=0 msg='what is two plus two'
2026-12-04 04:00:53,974 INFO [stackchan-f269c332-908e-4d17-bfc2-9c1aaf821a58] agent.conversation_loop: Turn ended: reason=text_response(finish_reason=stop) model=deepseek-flash api_calls=1/9223372036854775807 budget=1/9223372036854775807 tool_turns=0 last_msg_role=assistant response_len=32 session=stackchan-f269c332-908e-4d17-bfc2-9c1aaf821a58
2026-12-04 04:00:54,061 INFO gateway.run: response ready: platform=api_server chat=stackchan-f269c332-908e-4d17-bfc2-9c1aaf821a58 session=agent:main:api_server:dm:stackchan-f269c332-908e-4d17-bfc2-9c1aaf821a58 time=1.5s api_calls=1 response=32 chars
2026-12-04 04:05:00,000 INFO [stackchan-aaaaaaaa-0000] agent.turn_context: conversation turn: session=stackchan-aaaaaaaa-0000 model=m provider=p platform=api_server history=2 msg='it\\'s me, remember "tea"'
2026-12-04 04:05:02,000 INFO [stackchan-aaaaaaaa-0000] agent.conversation_loop: Turn ended: reason=text_response model=m api_calls=2/9 budget=2/9 tool_turns=1 last_msg_role=assistant response_len=12 session=stackchan-aaaaaaaa-0000
2026-12-04 04:05:02,100 INFO gateway.run: response ready: platform=api_server chat=stackchan-other-1 session=x time=9.9s api_calls=1 response=3 chars
not a log line at all
"""


def test_recent_turns_parses_robot_sessions_newest_first(tmp_path):
    (tmp_path / "agent.log").write_text(REAL, encoding="utf-8")
    turns = pi_host.recent_turns(tmp_path)
    assert turns == [
        {"ts": "2026-12-04 04:05:00", "session": "a-0000", "heard": 'it\'s me, remember "tea"', "tools": 1,
         "seconds": None, "reply_chars": 12},   # a "response ready" for another chat is not attributed
        {"ts": "2026-12-04 04:00:52", "session": "821a58", "heard": "what is two plus two", "tools": 0,
         "seconds": 1.5, "reply_chars": 32},
    ]  # the api-* bench session is skipped


def test_recent_turns_limit_and_missing_log(tmp_path):
    assert pi_host.recent_turns(tmp_path) == []
    (tmp_path / "agent.log").write_text(REAL, encoding="utf-8")
    assert [t["session"] for t in pi_host.recent_turns(tmp_path, limit=1)] == ["a-0000"]
    assert pi_host.recent_turns(tmp_path, limit=0) == []


def test_recent_turns_truncates_long_speech_and_reads_only_the_tail(tmp_path, monkeypatch):
    long = "x" * 500
    line = f"2026-12-04 04:00:52,658 INFO [stackchan-s1] agent.turn_context: conversation turn: session=stackchan-s1 model=m history=0 msg='{long}'\n"
    (tmp_path / "agent.log").write_text("old line\n" * 10 + line, encoding="utf-8")
    assert len(pi_host.recent_turns(tmp_path)[0]["heard"]) == pi_host.HEARD_MAX
    monkeypatch.setattr(pi_host, "TAIL_BYTES", len(line) + 3)  # the seek lands inside the earlier lines
    assert len(pi_host.recent_turns(tmp_path)) == 1


def test_recent_turns_tolerates_binary_junk(tmp_path):
    (tmp_path / "agent.log").write_bytes(b"\xff\xfe\x00garbage\n" + REAL.encode())
    assert len(pi_host.recent_turns(tmp_path)) == 2


def test_recent_turns_log_dir_that_is_a_file(tmp_path):
    f = tmp_path / "f"
    f.write_text("x")
    assert pi_host.recent_turns(f) == []
