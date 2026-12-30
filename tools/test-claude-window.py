#!/usr/bin/env python3
"""Offline tests for claude-window: fake `claude`, fake systemd, fake clock."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).parents[1] / "claude-window/.local/bin/claude-window"

# Usage reads pop the next reply from usage.json (the last one repeats).
FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
root = Path(__file__).parents[1]
kind = "usage" if "/usage" in sys.argv else "request"
bad = [k for k in os.environ if k.startswith(("ANTHROPIC_", "CLAUDE"))]
with (root / "calls").open("a") as f:
    f.write(json.dumps({"kind": kind, "bad": bad, "cwd": os.listdir(".")}) + "\\n")
plan = json.loads((root / f"{kind}.json").read_text())
if kind == "usage":
    reply = plan.pop(0) if len(plan) > 1 else plan[0]
    (root / "usage.json").write_text(json.dumps(plan))
else:
    reply = plan
time.sleep(reply.get("sleep", 0))
print(reply["out"])
sys.exit(reply.get("code", 0))
"""
FAKE_SYSTEMD = """#!/bin/sh
echo "$(basename "$0") $*" >> "$(dirname "$0")/../systemd"
"""


def at(hour, minute=0, second=0, day=10):
    return datetime(2026, 12, day, hour, minute, second, tzinfo=MODULE.TZ).timestamp()


def load():
    loader = importlib.machinery.SourceFileLoader("claude_window", str(SCRIPT))
    module = importlib.util.module_from_spec(
        importlib.util.spec_from_loader(loader.name, loader)
    )
    loader.exec_module(module)
    return module


MODULE = load()


def usage(session, percent=0, week=50, week_reset=None):
    def iso(value):
        return (
            None
            if value is None
            else datetime.fromtimestamp(value, MODULE.TZ).isoformat()
        )

    rows = [
        {"kind": "session", "percent": percent, "resets_at": iso(session)},
        {
            "kind": "weekly_all",
            "percent": week,
            "resets_at": iso(week_reset or at(7, day=13)),
        },
    ]
    report = {"usage_report": {"rate_limits": {"limits": rows}}}
    return {"out": json.dumps({"type": "system"}) + "\n" + json.dumps(report)}


def reply(is_error=False, code=0, **extra):
    result = {"is_error": is_error, "result": "OK", "usage": {"output_tokens": 4}}
    return {"out": json.dumps(result), "code": code, **extra}


def bad_usage():
    """Replies that cannot be understood."""
    outputs = ["", "not json", "{}", json.dumps({"usage_report": {"rate_limits": None}})]
    partial = {"usage_report": {"rate_limits": {"limits": [{"kind": "session"}]}}}
    outputs.append(json.dumps(partial))
    return [{"out": x} for x in outputs] + [{**usage(None), "code": 1}]


class Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "bin").mkdir()
        fakes = {
            "claude": FAKE_CLAUDE,
            "systemctl": FAKE_SYSTEMD,
            "systemd-run": FAKE_SYSTEMD,
        }
        for name, text in fakes.items():
            path = self.root / "bin" / name
            path.write_text(text)
            path.chmod(0o755)
        saved = os.environ.copy()
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ["PATH"] = f"{self.root}/bin:/usr/bin"
        os.environ.update(
            ANTHROPIC_API_KEY="x", CLAUDE_CODE_USE_BEDROCK="1", CLAUDECODE="1"
        )

        self.now = at(12)
        self.m = load()
        self.m.STATE_DIR = self.root / "state"
        self.m.clock = lambda: self.now
        self.m.uptime = lambda: self.now - at(0) + self.behind
        self.behind = 0  # how far the wall clock was stepped back
        self.m.sleep = lambda seconds: setattr(self, "now", self.now + seconds)
        self.request(reply())

    def usage(self, *replies):
        (self.root / "usage.json").write_text(json.dumps(replies))

    def request(self, value):
        (self.root / "request.json").write_text(json.dumps(value))

    def run_at(self, now, command="run"):
        """Evaluate at a time and return the armed deadline."""
        self.now = now
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.code = self.m.main([command])
        armed = [
            x
            for x in (self.root / "systemd").read_text().splitlines()
            if "systemd-run" in x
        ]
        when = armed[-1].split("--on-calendar=")[1].split(" Asia/Taipei")[0]
        return datetime.fromisoformat(when).replace(tzinfo=self.m.TZ).timestamp()

    def calls(self, kind="request"):
        path = self.root / "calls"
        lines = path.read_text().splitlines() if path.exists() else []
        return [c for c in map(json.loads, lines) if c["kind"] == kind]

    def state(self):
        return json.loads((self.root / "state/state.json").read_text())

    def test_active_window(self):
        self.usage(usage(at(14, 10), 30))
        self.assertEqual(self.run_at(at(12)), at(14, 10, 30))
        self.assertEqual(self.calls(), [])

    def test_natural_reset_sends_and_confirms(self):
        for stale in (None, at(12)):  # null, or a reset that has passed
            with self.subTest(stale=stale):
                before = len(self.calls())
                self.usage(usage(stale), usage(at(17)))
                self.assertEqual(self.run_at(at(12, 0, 30)), at(17, 0, 30))
                self.assertEqual(len(self.calls()), before + 1)
                self.assertEqual(self.state()["last_request"]["status"], "confirmed")
                (self.root / "state/state.json").unlink()

    def test_environment_and_directory_are_clean(self):
        self.usage(usage(None), usage(at(17)))
        self.run_at(at(12))
        for call in self.calls() + self.calls("usage"):
            self.assertEqual((call["bad"], call["cwd"]), ([], []))

    def test_lagging_usage_is_read_again(self):
        self.usage(usage(None), usage(None), usage(at(17)))
        self.assertEqual(self.run_at(at(12)), at(17, 0, 30))
        self.assertEqual(self.state()["last_request"]["status"], "confirmed")

    def test_fixed_reset_at_zero_percent_is_active(self):
        self.usage(usage(at(17)))
        for now in (at(12), at(12, 1), at(13, 35), at(16, 35)):
            self.assertEqual(self.run_at(now), at(17, 0, 30))
        self.assertEqual(self.calls(), [])

    def test_sliding_reset_is_provisional(self):
        self.usage(usage(at(17)))
        self.assertEqual(self.run_at(at(12)), at(17, 0, 30))  # first sight
        self.usage(usage(at(18, 40)), usage(at(18, 40)))
        self.run_at(at(13, 35))
        self.assertEqual(len(self.calls()), 1)

    def test_early_reset_sends_at_the_next_evaluation(self):
        for early in (None, at(12)):
            with self.subTest(early=early):
                before = len(self.calls())
                self.usage(usage(at(14), 30))
                self.assertEqual(self.run_at(at(11)), at(14, 0, 30))
                self.usage(usage(early), usage(at(17, 40)))
                self.assertEqual(self.run_at(at(12, 35), "refresh"), at(17, 40, 30))
                self.assertEqual(len(self.calls()), before + 1)
                (self.root / "state/state.json").unlink()

    def test_window_that_the_user_started(self):
        self.usage(usage(at(14), 30))
        self.run_at(at(11))
        for percent in (1, 0):
            self.usage(usage(at(17), percent))
            self.assertEqual(self.run_at(at(12, 35)), at(17, 0, 30))
        self.assertEqual(self.calls(), [])

    def test_reset_margin(self):
        self.usage(usage(at(12)))
        self.assertEqual(self.run_at(at(12, 0, 10)), at(12, 0, 30))
        self.assertEqual(self.calls(), [])

    def test_hours(self):
        cases = [
            (at(5, 59, 50), 0, at(6)),
            (at(6), 1, None),
            (at(21, 9, 59), 1, None),
            (at(21, 10), 1, None),
            (at(22, 59, 59), 1, None),
            (at(23), 0, at(6, day=11)),
        ]
        for now, sent, due in cases:
            with self.subTest(now=self.m.fmt(now)):
                before = len(self.calls())
                self.usage(usage(None), usage(now + 18000))
                armed = self.run_at(now)
                self.assertEqual(len(self.calls()) - before, sent)
                if due:
                    self.assertEqual(armed, due)
                (self.root / "state/state.json").unlink()

    def test_reset_near_cutoff(self):
        cases = [
            (at(22, 59, 29), at(22, 59, 59)),
            (at(22, 59, 30), at(6, day=11)),
            (at(23), at(6, day=11)),
            (at(23, 40), at(6, day=11)),
        ]
        for reset, due in cases:
            self.usage(usage(reset, 5))
            self.assertEqual(self.run_at(at(20)), due, self.m.fmt(reset))
        self.assertEqual(self.calls(), [])

    def test_weekly_exhausted(self):
        self.usage(usage(None, week=100, week_reset=at(15)))
        self.assertEqual(self.run_at(at(12)), at(15, 0, 30))
        self.usage(usage(at(13), 9, week=101, week_reset=at(7, day=13)))
        self.assertEqual(self.run_at(at(12)), at(7, 0, 30, day=13))
        self.assertEqual(self.calls(), [])

    def test_unavailable_usage_before_the_known_window_ends(self):
        self.usage(usage(at(14), 30))
        self.run_at(at(11))
        for bad in bad_usage():
            with self.subTest(bad=bad):
                self.usage(bad)
                self.assertEqual(self.run_at(at(12)), at(14, 0, 30))
                self.assertIn("usage unavailable", self.state()["reason"])
        self.assertEqual(self.calls(), [])

    def test_unavailable_usage_after_it_ends_or_with_none_known(self):
        for known in (True, False):
            with self.subTest(known=known):
                before = len(self.calls())
                if known:
                    self.usage(usage(at(14), 30))
                    self.run_at(at(11))
                self.usage({"out": ""}, {"out": ""})
                self.assertEqual(self.run_at(at(14, 35)), at(19, 35, 30))
                self.assertEqual(len(self.calls()), before + 1)
                (self.root / "state/state.json").unlink()

    def test_usage_timeout(self):
        self.m.USAGE_TIMEOUT = 0.5
        self.usage({**usage(None), "sleep": 30})
        self.assertEqual(self.run_at(at(12)), at(17, 0, 30))
        self.assertEqual(len(self.calls()), 1)

    def test_failed_request_backs_off(self):
        for bad in (reply(is_error=True), reply(code=1), {"out": "garbage"}):
            with self.subTest(bad=bad):
                before = len(self.calls())
                self.request(bad)
                self.usage(usage(None))
                self.assertEqual(self.run_at(at(12)), at(12, 30))
                self.assertEqual(len(self.calls()), before + 1)
                self.assertEqual(self.state()["last_request"]["status"], "failed")
                (self.root / "state/state.json").unlink()

    def test_request_timeout_then_refresh_during_backoff(self):
        self.m.REQUEST_TIMEOUT = 0.5
        self.request(reply(sleep=30))
        self.usage(usage(None))
        self.assertEqual(self.run_at(at(12)), at(12, 30))
        self.assertIn("timed out", self.state()["last_request"]["detail"])
        self.assertEqual(self.run_at(at(12, 10), "refresh"), at(12, 30))
        self.assertEqual(len(self.calls()), 1)
        self.request(reply())
        self.run_at(at(12, 30))
        self.assertEqual(len(self.calls()), 2)

    def test_timed_out_request_that_opened_a_window(self):
        self.request(reply(is_error=True))
        self.usage(usage(None), usage(at(17), 1))
        self.assertEqual(self.run_at(at(12)), at(17, 0, 30))

    def test_unconfirmed_success_is_retried_after_thirty_minutes(self):
        self.usage(usage(None))
        self.assertEqual(self.run_at(at(12)), at(17, 0, 30))
        self.assertEqual(self.state()["last_request"]["status"], "unconfirmed")
        for minute in (1, 10, 29):
            self.assertEqual(self.run_at(at(12, minute), "refresh"), at(12, 30))
        self.assertEqual(len(self.calls()), 1)
        self.run_at(at(12, 35))
        self.assertEqual(len(self.calls()), 2)

    def test_usage_unavailable_after_success(self):
        self.usage(usage(None), {"out": ""})
        self.assertEqual(self.run_at(at(12)), at(17, 0, 30))
        self.assertEqual(self.run_at(at(12, 35)), at(17, 0, 30))
        self.assertEqual(len(self.calls()), 1)

    def test_unavailable_usage_keeps_a_weekly_limit(self):
        self.usage(usage(None, week=100, week_reset=at(15)))
        self.run_at(at(11))
        self.usage({"out": ""})
        self.assertEqual(self.run_at(at(12)), at(15, 0, 30))
        self.assertEqual(self.calls(), [])

    def test_return_to_six_the_next_day(self):
        self.usage(usage(None), usage(at(2, day=11)))
        self.assertEqual(self.run_at(at(21)), at(6, day=11))
        self.usage(usage(None), usage(at(11, day=11)))
        self.assertEqual(self.run_at(at(6, day=11)), at(11, 0, 30, day=11))
        self.assertEqual(len(self.calls()), 2)

    def test_refresh_respects_hours_and_weekly_limit(self):
        self.usage(usage(None))
        self.assertEqual(self.run_at(at(23), "refresh"), at(6, day=11))
        self.usage(usage(None, week=100, week_reset=at(15)))
        self.assertEqual(self.run_at(at(12), "refresh"), at(15, 0, 30))
        self.assertEqual(self.calls(), [])

    def test_concurrent_runs_send_once(self):
        self.request(reply(sleep=0.5))
        self.usage(usage(None), usage(at(17)))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            threads = [threading.Thread(target=self.m.run) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(output.getvalue().count("Another evaluation is running"), 3)

    def test_crash_during_request_leaves_a_backoff(self):
        def crash():
            raise KeyboardInterrupt

        self.usage(usage(None))
        self.now = at(12)
        self.m.send_request, original = crash, self.m.send_request
        with (
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.m.run()
        self.m.send_request = original
        self.assertEqual(self.run_at(at(12, 1)), at(12, 30))
        self.assertEqual(self.calls(), [])

    def test_internal_error_still_arms(self):
        self.usage(usage(None))
        self.m.decide = lambda *_: 1 / 0
        self.assertEqual(self.run_at(at(12)), at(12, 30))
        self.assertEqual(self.code, 1)

    def test_corrupt_state_backs_off(self):
        (self.root / "state").mkdir()
        (self.root / "state/state.json").write_text("{")
        self.usage(usage(None))
        self.assertEqual(self.run_at(at(12)), at(12, 30))
        self.assertEqual(self.calls(), [])

    def step(self, seconds):
        """Correct the clock; the uptime does not notice."""
        self.now += seconds
        self.behind -= seconds

    FAST = 8 * 3600

    def test_clock_fast_at_boot_then_corrected(self):
        self.usage(usage(None), usage(None))
        self.run_at(at(10, 4) + self.FAST)
        self.assertEqual(len(self.calls()), 1)
        self.usage(usage(at(15), 5))
        self.assertEqual(self.run_at(at(10, 35)), at(15, 0, 30))
        self.usage(usage(None), usage(at(20)))
        self.assertEqual(self.run_at(at(15, 0, 30)), at(20, 0, 30))
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(self.state()["last_request"]["at"], at(15, 0, 30))

    def test_clock_step_during_a_request(self):
        for error in (self.FAST, -self.FAST):
            for good in (True, False):
                with self.subTest(error=error, good=good):

                    def send(error=error, good=good):
                        self.now += 13
                        self.step(-error)
                        return good, "reply", {}

                    self.m.send_request, original = send, self.m.send_request
                    # 14:00 reads as 22:00 or 06:00, both within the sending hours.
                    self.usage(usage(None), usage(None))
                    due = self.run_at(at(14) + error)
                    self.m.send_request = original
                    request = self.state()["last_request"]
                    self.assertAlmostEqual(request["at"], at(14), delta=0.01)
                    self.assertEqual(
                        request["status"], "unconfirmed" if good else "failed"
                    )
                    self.assertEqual(due, at(19, 0, 30) if good else at(14, 30))
                    (self.root / "state/state.json").unlink()

    def test_future_attempt_never_blocks_not_even_when_reached(self):
        for now in (at(13), at(18, 3), at(18, 4), at(18, 20)):
            state = {"last_request": {"at": at(18, 4), "status": "failed"}}
            for earlier in (at(12), now):  # first seen while it was ahead
                send = self.m.decide(self.reading(None, earlier), state, earlier)[0]
                self.assertTrue(send, self.m.fmt(now))
            self.assertEqual(state["last_request"]["at"], at(18, 4))

    @staticmethod
    def reading(reset, read_at, percent=0):
        weekly = {"percent": 50, "resets_at": at(7, day=13)}
        session = {"percent": percent, "resets_at": reset}
        return {"read_at": read_at, "session": session, "weekly": weekly}

    def test_tolerance_and_normal_block(self):
        now = at(13)
        for ahead, send in ((-1799, 0), (-1800, 1), (0, 0), (60, 0), (61, 1)):
            state = {"last_request": {"at": now + ahead, "status": "failed"}}
            decision = self.m.decide(self.reading(None, now), state, now)
            self.assertEqual(decision[0], bool(send), ahead)

    def test_future_retry_time_and_window_end(self):
        now = at(13)
        for state in (
            {"not_before": now + self.FAST},
            {"window_end": now + self.m.WINDOW + self.FAST},
        ):
            self.assertTrue(self.m.decide(None, state, now)[0], state)
        self.assertFalse(self.m.decide(None, {"not_before": now + 1800}, now)[0])
        self.assertFalse(self.m.decide(None, {"window_end": now + 18000}, now)[0])

    def test_future_reading_time(self):
        """An older reading from a wrong clock never decides a new evaluation."""
        self.usage(usage(at(21), 0))
        self.run_at(at(8) + self.FAST)
        self.usage(usage(None), usage(at(13)))
        self.assertEqual(self.run_at(at(8, 35)), at(13, 0, 30))
        self.assertEqual(len(self.calls()), 1)

    def test_clock_slow_at_boot_then_corrected(self):
        self.usage(usage(None), usage(at(11)))
        self.run_at(at(6))
        self.usage(usage(None))
        self.assertEqual(self.run_at(at(11, 3) - self.FAST), at(6))
        self.usage(usage(None), usage(at(16)))
        self.assertEqual(self.run_at(at(11, 4)), at(16, 0, 30))
        self.assertEqual(len(self.calls()), 2)

    def test_status_calls_nothing(self):
        self.usage(usage(at(14), 3))
        self.run_at(at(12))
        before = len(self.calls("usage"))
        self.run_at(at(12), "status")
        self.assertEqual(len(self.calls("usage")), before)


if __name__ == "__main__":
    unittest.main()
