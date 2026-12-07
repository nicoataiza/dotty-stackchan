"""The focus-timer state: transitions, bounds, atomic/concurrent writes, and expiry that fires once.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import json
import multiprocessing
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

APPS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APPS_DIR))

from stackchan_apps import focus_timer as ft  # noqa: E402


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / "state" / "focus-timer.json"  # the directory does not exist yet
        self.clock = Clock()
        self.timer = ft.FocusTimer(self.path, self.clock)

    def stored(self) -> dict:
        return json.loads(self.path.read_text())

    def refused(self, code: str, fn, *args, **kwargs) -> ft.TimerError:
        with self.assertRaises(ft.TimerError) as cm:
            fn(*args, **kwargs)
        self.assertEqual(cm.exception.code, code)
        self.assertTrue(cm.exception.say)
        return cm.exception


class TestTransitions(Base):
    def test_fresh_timer_is_idle_and_writes_nothing(self):
        v = self.timer.status()
        self.assertEqual((v["state"], v["remaining_s"], v["announce"]), ("idle", 0, "none"))
        self.assertFalse(self.path.exists())

    def test_start_runs_and_counts_down(self):
        v = self.timer.start(25, "essay", "phone")
        self.assertEqual((v["state"], v["duration_s"], v["label"], v["source"]), ("running", 1500, "essay", "phone"))
        self.assertFalse(v["replaced"])
        self.clock.now += 600
        v = self.timer.status()
        self.assertEqual((v["state"], v["remaining_s"]), ("running", 900))

    def test_remaining_rounds_up_so_zero_means_over(self):
        self.timer.start(1)
        self.clock.now += 59.2
        self.assertEqual(self.timer.status()["remaining_s"], 1)

    def test_stop_keeps_the_time_left(self):
        self.timer.start(10)
        self.clock.now += 120
        v = self.timer.stop("voice")
        self.assertEqual((v["state"], v["remaining_s"], v["changed"], v["source"]), ("stopped", 480, True, "voice"))
        self.clock.now += 9999
        self.assertEqual(self.timer.status()["remaining_s"], 480)  # a stopped timer does not run down

    def test_stop_with_nothing_running_changes_nothing(self):
        v = self.timer.stop()
        self.assertEqual((v["state"], v["changed"]), ("idle", False))
        self.assertFalse(self.path.exists())
        self.timer.start(5)
        self.timer.stop()
        rev = self.stored()["rev"]
        self.assertFalse(self.timer.stop()["changed"])
        self.assertEqual(self.stored()["rev"], rev)

    def test_start_while_running_replaces(self):
        self.timer.start(25, "a")
        v = self.timer.start(5, "b")
        self.assertTrue(v["replaced"])
        self.assertEqual((v["duration_s"], v["label"]), (300, "b"))

    def test_start_after_stop_or_finish_is_a_fresh_timer(self):
        self.timer.start(1, "x")
        self.clock.now += 61
        self.assertEqual(self.timer.status()["state"], "finished")
        v = self.timer.start(2)
        self.assertEqual((v["state"], v["label"], v["announce"], v["finished_at"], v["replaced"]),
                         ("running", "", "none", 0.0, False))

    def test_reaching_the_end_finishes_it_once_and_persists(self):
        self.timer.start(1)
        self.clock.now += 60
        v = self.timer.status()
        self.assertEqual((v["state"], v["remaining_s"], v["announce"]), ("finished", 0, "pending"))
        self.assertEqual(v["finished_at"], 1_000_060.0)
        self.assertEqual(self.stored()["state"], "finished")
        rev = self.stored()["rev"]
        self.clock.now += 500
        self.timer.status()
        self.assertEqual(self.stored()["rev"], rev)  # reading a finished timer writes nothing

    def test_stop_just_after_the_end_does_not_resurrect_it(self):
        self.timer.start(1)
        self.clock.now += 61
        v = self.timer.stop()
        self.assertEqual((v["state"], v["changed"]), ("finished", False))

    def test_extend_adds_time_to_the_running_timer(self):
        self.timer.start(5)
        self.clock.now += 60
        v = self.timer.extend(5, "phone")
        self.assertEqual((v["remaining_s"], v["duration_s"]), (540, 600))
        self.clock.now += 540
        self.assertEqual(self.timer.status()["state"], "finished")

    def test_extend_needs_a_running_timer(self):
        self.refused("not_running", self.timer.extend, 5)
        self.timer.start(5)
        self.timer.stop()
        self.refused("not_running", self.timer.extend, 5)

    def test_extend_cannot_pass_the_ceiling_but_a_refusal_keeps_the_state(self):
        self.timer.start(178)
        self.refused("minutes_out_of_range", self.timer.extend, 5)
        self.assertEqual(self.timer.extend(2)["remaining_s"], 180 * 60)
        self.assertEqual(self.timer.status()["state"], "running")

    def test_refusal_after_expiry_still_saves_the_finish(self):
        self.timer.start(1)
        self.clock.now += 70
        self.refused("not_running", self.timer.extend, 5)
        self.assertEqual(self.stored()["state"], "finished")

    def test_revision_increases_with_every_change(self):
        revs = []
        for step in (lambda: self.timer.start(5), lambda: self.timer.extend(1), self.timer.stop):
            step()
            revs.append(self.stored()["rev"])
        self.assertEqual(revs, [1, 2, 3])


class TestLongTimersStayValid(Base):
    def test_extending_past_180_total_minutes_survives_a_reload_and_expires_once(self):
        self.timer.start(175)
        self.clock.now += 600
        self.timer.extend(5)
        self.clock.now += 300
        v = self.timer.extend(5)
        self.assertEqual(v["state"], "running")
        self.assertLessEqual(v["duration_s"], ft.MAX_MINUTES * 60)
        self.assertGreaterEqual(v["duration_s"], v["remaining_s"])
        reborn = ft.FocusTimer(self.path, self.clock)  # reload from disk
        r = reborn.status()
        self.assertEqual((r["state"], r["remaining_s"]), ("running", v["remaining_s"]))
        self.assertIsNone(reborn.claim_expiry())
        self.clock.now += v["remaining_s"] + 1
        self.assertEqual(reborn.claim_expiry()["state"], "finished")
        self.assertIsNone(reborn.claim_expiry())
        self.assertIsNone(ft.FocusTimer(self.path, self.clock).claim_expiry())

    def test_start_180_wait_then_extend_100(self):
        self.timer.start(180)
        self.clock.now += 100 * 60
        v = self.timer.extend(100)
        self.assertEqual((v["state"], v["duration_s"]), ("running", 180 * 60))
        self.assertEqual(ft.FocusTimer(self.path, self.clock).status()["state"], "running")

    def test_random_sequences_never_write_a_record_the_reader_rejects(self):
        import random
        for seed in range(30):
            rng = random.Random(seed)
            path = self.dir / f"seq{seed}.json"
            clock, timer = Clock(), None
            timer = ft.FocusTimer(path, clock)
            for _ in range(60):
                clock.now += rng.choice((0, 1, 59, 300, 3600, 3 * 3600))
                op = rng.choice(("start", "extend", "extend", "stop", "status", "claim"))
                try:
                    if op == "start":
                        timer.start(rng.randint(1, 180), rng.choice(("", "x")), "phone")
                    elif op == "extend":
                        timer.extend(rng.randint(1, 180), "voice")
                    elif op == "stop":
                        timer.stop()
                    elif op == "claim":
                        got = timer.claim_expiry()
                        if got:
                            timer.record_announce(got["finished_at"], "spoken")
                    else:
                        timer.status()
                except ft.TimerError:
                    pass
                if path.exists():
                    saved = json.loads(path.read_text())
                    self.assertEqual(ft._coerce(saved), saved, (seed, op))

    def test_a_claim_left_by_a_crashed_watcher_goes_stale(self):
        self.timer.start(1)
        self.clock.now += 61
        self.assertIsNotNone(self.timer.claim_expiry())  # claimed, then the claimer "crashes"
        self.assertEqual(self.timer.status()["announce"], "claimed")
        self.clock.now += ft.STALE_ANNOUNCE_S + 1
        self.assertEqual(self.timer.status()["announce"], "stale")


class TestBounds(Base):
    def test_minutes_accepted_forms(self):
        for given, want in ((1, 1), (180, 180), (25.0, 25), ("25", 25), (" 7 ", 7)):
            self.assertEqual(ft.parse_minutes(given), want, given)

    def test_minutes_out_of_range(self):
        for bad in (0, -5, 181, 100000, "0", "181"):
            self.refused("minutes_out_of_range", ft.parse_minutes, bad)

    def test_minutes_not_a_whole_number(self):
        for bad in (None, True, 2.5, float("nan"), float("inf"), "abc", "", "1e3", "-3", [5], {"n": 1}, "9" * 7):
            self.refused("bad_minutes", ft.parse_minutes, bad)

    def test_a_bad_start_leaves_no_trace(self):
        self.refused("minutes_out_of_range", self.timer.start, 500)
        self.refused("bad_minutes", self.timer.start, "soon")
        self.assertFalse(self.path.exists())

    def test_label_is_cleaned(self):
        self.assertEqual(ft.clean_label(None), "")
        self.assertEqual(ft.clean_label("  deep \n\t work\x00\x07 "), "deep work")
        self.assertEqual(ft.clean_label("x" * ft.LABEL_MAX), "x" * ft.LABEL_MAX)

    def test_label_refused(self):
        self.refused("label_too_long", ft.clean_label, "x" * (ft.LABEL_MAX + 1))
        self.refused("bad_label", ft.clean_label, 5)


class TestStoredFileIsNotTrusted(Base):
    def put(self, text: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(text)

    def test_garbage_means_idle_and_the_next_start_repairs_it(self):
        for text in ("", "not json", "[]", '{"state": "exploding"}', '{"state": "running", "ends_at": "soon"}',
                     '{"state": "running", "duration_s": 99999999, "ends_at": 5}',
                     '{"state": "running", "duration_s": 60, "ends_at": 0}',
                     '{"state": "running", "duration_s": 60, "ends_at": NaN}',
                     '{"state": "finished", "duration_s": 60, "announce": "banana"}',
                     '{"state": "stopped", "duration_s": 60, "label": %s}' % json.dumps("x" * 99),
                     '{"state": "stopped", "duration_s": 60, "ends_at": true}'):
            self.put(text)
            self.assertEqual(self.timer.status()["state"], "idle", text)
        self.assertEqual(self.timer.start(3)["state"], "running")
        self.assertEqual(self.stored()["state"], "running")

    def test_revision_survives_a_corrupt_record(self):
        self.put('{"state": "bogus", "rev": 41}')
        self.assertEqual(self.timer.start(3)["rev"], 42)
        self.put('{"state": "bogus", "rev": "x"}')
        self.assertEqual(self.timer.status()["rev"], 0)

    def test_a_valid_file_from_another_process_is_read(self):
        self.put(json.dumps({"state": "running", "duration_s": 600, "started_at": 1_000_000.0,
                             "ends_at": 1_000_600.0, "label": "ext", "rev": 7}))
        v = self.timer.status()
        self.assertEqual((v["state"], v["remaining_s"], v["label"], v["rev"]), ("running", 600, "ext", 7))

    def test_unreadable_file_is_idle(self):
        self.path.parent.mkdir(parents=True)
        self.path.mkdir()  # a directory where the file should be: read raises OSError
        self.assertEqual(self.timer.status()["state"], "idle")


class TestStorage(Base):
    def test_save_is_atomic_and_leaves_no_temp_files(self):
        self.timer.start(5)
        self.assertEqual([p.name for p in sorted(self.path.parent.iterdir())],
                         ["focus-timer.json", "focus-timer.json.lock"])

    def test_a_failed_write_keeps_the_old_state_and_cleans_up(self):
        self.timer.start(5)
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            self.refused("storage", self.timer.stop)
        self.assertEqual(self.stored()["state"], "running")
        self.assertEqual([p.name for p in self.path.parent.iterdir() if p.name.endswith(".tmp")], [])

    def test_unusable_state_directory_is_a_spoken_refusal(self):
        blocked = ft.FocusTimer(self.dir / "file" / "x.json", self.clock)
        (self.dir / "file").write_text("a file, not a directory")
        self.refused("storage", blocked.status)

    def test_a_lock_that_never_frees_gives_up(self):
        self.timer.start(5)
        with mock.patch.object(ft, "LOCK_WAIT_S", 0.05):
            with self.timer._locked():
                self.refused("busy", ft.FocusTimer(self.path, self.clock).status)

    # --- a root writer over the host user's state directory (the xiaozhi container) ---------------------
    def adopting(self):
        return ft.FocusTimer(self.path, self.clock, adopt_dir_owner=True)

    def test_a_root_writer_hands_the_lock_and_the_state_file_to_the_directory_owner(self):
        self.path.parent.mkdir(parents=True)
        owner = self.path.parent.stat()
        calls = []
        with mock.patch.object(ft.os, "geteuid", return_value=0), \
             mock.patch.object(ft.os, "fchown", side_effect=lambda fd, uid, gid: calls.append((fd, uid, gid))):
            self.adopting().start(5, source="robot")
        # one fchown for the lock descriptor, one for the temp file that becomes the state file; both to the dir's owner
        self.assertEqual([(uid, gid) for _, uid, gid in calls], [(owner.st_uid, owner.st_gid)] * 2)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.with_name(self.path.name + ".lock").stat().st_mode & 0o777, 0o600)

    def test_an_existing_loose_lock_is_tightened_to_0600_when_adopting_as_root(self):
        self.path.parent.mkdir(parents=True)
        lock = self.path.with_name(self.path.name + ".lock")
        lock.write_text("")
        lock.chmod(0o644)                      # how an older install left it
        with mock.patch.object(ft.os, "geteuid", return_value=0), mock.patch.object(ft.os, "fchown"):
            self.adopting().status()
        self.assertEqual(lock.stat().st_mode & 0o777, 0o600)

    def test_no_chown_when_not_root_or_when_not_asked_or_when_the_directory_is_roots(self):
        self.path.parent.mkdir(parents=True)
        with mock.patch.object(ft.os, "fchown") as chown:
            with mock.patch.object(ft.os, "geteuid", return_value=1000):
                self.adopting().start(5)                                  # not root
            with mock.patch.object(ft.os, "geteuid", return_value=0):
                ft.FocusTimer(self.path, self.clock).start(5)             # root, but not asked to adopt
            real_stat = os.stat
            rootish = lambda p, *a, **k: os.stat_result((0o40755, 0, 0, 1, 0, 0, 0, 0, 0, 0)) if str(p) == str(self.path.parent) else real_stat(p, *a, **k)  # noqa: E731
            with mock.patch.object(ft.os, "geteuid", return_value=0), mock.patch("os.stat", side_effect=rootish):
                self.adopting().start(5)                                  # the directory is root's own
        chown.assert_not_called()

    def test_a_chown_that_is_refused_is_a_storage_refusal_not_a_root_owned_file(self):
        self.path.parent.mkdir(parents=True)
        with mock.patch.object(ft.os, "geteuid", return_value=0), \
             mock.patch.object(ft.os, "fchown", side_effect=PermissionError("no CAP_CHOWN")):
            self.refused("storage", self.adopting().start, 5)
        self.assertFalse(self.path.exists())
        self.assertEqual([p.name for p in self.path.parent.iterdir() if p.name.endswith(".tmp")], [])

    def test_a_chown_that_fails_on_the_temp_file_leaves_no_temp_file_behind(self):
        self.path.parent.mkdir(parents=True)
        seen = []

        def chown(fd, uid, gid):
            seen.append(fd)
            if len(seen) == 2:                 # the lock went fine; the state file's turn fails
                raise PermissionError("no CAP_CHOWN")
        with mock.patch.object(ft.os, "geteuid", return_value=0), mock.patch.object(ft.os, "fchown", side_effect=chown):
            self.refused("storage", self.adopting().start, 5)
        self.assertEqual([p.name for p in self.path.parent.iterdir() if p.name.endswith(".tmp")], [])

    def test_the_lock_is_never_followed_through_a_symlink(self):
        self.path.parent.mkdir(parents=True)
        target = self.dir / "elsewhere"
        target.write_text("keep")
        self.path.with_name(self.path.name + ".lock").symlink_to(target)
        self.refused("storage", self.timer.start, 5)
        self.assertEqual(target.read_text(), "keep")

    def test_a_new_lock_file_is_private(self):
        self.timer.start(5)
        self.assertEqual(self.path.with_name(self.path.name + ".lock").stat().st_mode & 0o777, 0o600)

    def test_from_env(self):
        self.refused("not_configured", ft.FocusTimer.from_env, {})
        self.refused("not_configured", ft.FocusTimer.from_env, {ft.ENV_FILE: "  "})
        self.assertEqual(ft.FocusTimer.from_env({ft.ENV_FILE: str(self.path)}).path, self.path)
        with mock.patch.dict(os.environ, {ft.ENV_FILE: str(self.path)}):
            self.assertEqual(ft.FocusTimer.from_env().path, self.path)

    def test_default_clock_is_wall_time(self):
        before = ft.time.time()
        self.assertGreaterEqual(ft.FocusTimer(self.path).start(1)["started_at"], before)


def _extend_many(path: str, count: int) -> None:  # runs in a child process
    timer = ft.FocusTimer(path)
    for _ in range(count):
        timer.extend(1, "proc")


class TestConcurrency(Base):
    def test_phone_and_voice_threads_lose_no_update(self):
        self.timer.start(60)
        errors: list[Exception] = []

        def hammer(source: str) -> None:
            mine = ft.FocusTimer(self.path, self.clock)
            try:
                for _ in range(10):
                    mine.extend(1, source)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=hammer, args=(s,)) for s in ("phone", "voice") * 4]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.timer.status()["duration_s"], (60 + 80) * 60)

    def test_separate_processes_serialise_on_the_lock(self):
        self.timer = ft.FocusTimer(self.path)  # the children use the wall clock, so must the parent
        self.timer.start(60)
        ctx = multiprocessing.get_context("fork")
        procs = [ctx.Process(target=_extend_many, args=(str(self.path), 8)) for _ in range(4)]
        for p in procs:
            p.start()
        for p in procs:
            p.join(30)
            self.assertEqual(p.exitcode, 0)
        self.assertEqual(self.timer.status()["duration_s"], (60 + 32) * 60)

    def test_readers_never_see_a_torn_file_while_writers_race(self):
        stop = threading.Event()
        bad: list[object] = []

        def reader() -> None:
            while not stop.is_set():
                try:
                    raw = self.path.read_text()
                except FileNotFoundError:
                    continue
                try:
                    json.loads(raw)
                except ValueError:
                    bad.append(raw)

        watcher = threading.Thread(target=reader)
        watcher.start()
        for i in range(40):
            self.timer.start(1 + i % 5)
            self.timer.stop()
        stop.set()
        watcher.join()
        self.assertEqual(bad, [])

    def test_start_and_stop_racing_leave_one_consistent_state(self):
        def worker(i: int) -> None:
            mine = ft.FocusTimer(self.path, self.clock)
            (mine.start if i % 2 else lambda *_: mine.stop())(5 + i)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        v = self.timer.status()
        self.assertIn(v["state"], ("running", "stopped"))
        self.assertEqual(v["rev"], self.stored()["rev"])


class TestExpiryFiresOnce(Base):
    def test_nothing_to_claim_while_running_or_idle(self):
        self.assertIsNone(self.timer.claim_expiry())
        self.timer.start(5)
        self.assertIsNone(self.timer.claim_expiry())
        self.timer.stop()
        self.assertIsNone(self.timer.claim_expiry())

    def test_claimed_exactly_once(self):
        self.timer.start(1, "x")
        self.clock.now += 61
        first = self.timer.claim_expiry()
        self.assertEqual((first["state"], first["announce"], first["label"]), ("finished", "claimed", "x"))
        self.assertIsNone(self.timer.claim_expiry())
        self.assertIsNone(self.timer.claim_expiry())

    def test_ten_threads_race_for_one_claim(self):
        self.timer.start(1)
        self.clock.now += 61
        wins: list[dict] = []
        gate = threading.Barrier(10)

        def claim() -> None:
            mine = ft.FocusTimer(self.path, self.clock)
            gate.wait()
            got = mine.claim_expiry()
            if got:
                wins.append(got)

        threads = [threading.Thread(target=claim) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(wins), 1)

    def test_a_reader_that_settles_first_does_not_steal_the_claim(self):
        self.timer.start(1)
        self.clock.now += 61
        self.assertEqual(self.timer.status()["announce"], "pending")  # the phone poll got there first
        self.assertIsNotNone(self.timer.claim_expiry())  # the watcher still gets its one claim

    def test_restart_does_not_fire_again(self):
        self.timer.start(1)
        self.clock.now += 61
        self.assertIsNotNone(self.timer.claim_expiry())
        reborn = ft.FocusTimer(self.path, self.clock)  # a new process, same file
        self.assertIsNone(reborn.claim_expiry())
        reborn.record_announce(self.stored()["finished_at"], "spoken")
        self.assertIsNone(ft.FocusTimer(self.path, self.clock).claim_expiry())

    def test_a_timer_that_ended_while_everything_was_down_fires_once_afterwards(self):
        self.timer.start(1)  # then the process dies
        self.clock.now += 3600
        reborn = ft.FocusTimer(self.path, self.clock)
        got = reborn.claim_expiry()
        self.assertEqual(got["state"], "finished")
        self.assertEqual(got["now"] - got["finished_at"], 3600 - 60)  # lateness is visible to the caller
        self.assertIsNone(reborn.claim_expiry())

    def test_record_announce_stores_the_outcome(self):
        self.timer.start(1)
        self.clock.now += 61
        got = self.timer.claim_expiry()
        self.timer.record_announce(got["finished_at"], "robot_offline")
        self.assertEqual(self.timer.status()["announce"], "robot_offline")

    def test_record_announce_for_a_replaced_timer_is_ignored(self):
        self.timer.start(1)
        self.clock.now += 61
        old = self.timer.claim_expiry()
        self.timer.start(10)
        self.timer.record_announce(old["finished_at"], "spoken")
        v = self.timer.status()
        self.assertEqual((v["state"], v["announce"]), ("running", "none"))

    def test_record_announce_rejects_unknown_outcomes(self):
        with self.assertRaises(ValueError):
            self.timer.record_announce(1.0, "banana")

    def test_each_new_timer_gets_its_own_single_claim(self):
        for _ in range(3):
            self.timer.start(1)
            self.clock.now += 61
            self.assertIsNotNone(self.timer.claim_expiry())
            self.assertIsNone(self.timer.claim_expiry())


if __name__ == "__main__":
    unittest.main()
