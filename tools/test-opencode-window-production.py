import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import runpy
import socket
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "opencode-window-shadow/.local/bin/opencode-window-production.py"
SPEC = importlib.util.spec_from_loader("quota_policy", importlib.machinery.SourceFileLoader("quota_policy", str(SOURCE)))
P = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(P)
RUNNER = Path(os.environ.get("RUNNER") or Path.home() / ".local/bin/opencode-window-ping-adaptive")


def ts(hour, minute=0, second=0, day=17, year=2026):
    return datetime(year, 12, day, hour, minute, second, tzinfo=P.TZ).timestamp()


def stamp(at=None, uptime=81000, boot="a"):
    return {"at": ts(13) if at is None else at, "uptime": uptime, "boot": boot}


def snapshot(now, used=0, reset=None, weekly=14, weekly_reset=None):
    return {"last_success": now | {"five_hour": {"used": used, "reset": reset or now["at"] + P.WINDOW},
                                  "weekly": {"used": weekly, "reset": weekly_reset or ts(16, day=24)}}}


class PolicyTests(unittest.TestCase):
    def test_nonzero_and_continuous_zero(self):
        state, now = {}, stamp()
        reset = ts(15)
        for usage in (9, 0):
            self.assertEqual(P.policy(state, {}, snapshot(now, usage, reset), now),
                             ("active", reset + 30, reset + 30))
        self.assertEqual(state["established"], reset)

    def test_success_correlates_at_zero_and_remains_stable(self):
        state, now = {}, stamp(ts(21, 4, 40))
        history = {"last_attempt": ts(21, 1, 55), "last_success": ts(21, 2, 3)}
        reset = ts(2, 2, 3, day=18)
        for used in (0, 5):
            self.assertEqual(P.policy(state, history, snapshot(now, used, reset), now),
                             ("active", ts(6, day=18), ts(6, day=18)))
        self.assertEqual(state["established"], reset)

    def test_provisional_reset_beats_an_expected_longer_window(self):
        state, now = {"established": ts(17)}, stamp()
        for offset in (-60, 0, 60):
            record = snapshot(now, reset=now["at"] + P.WINDOW + offset)
            self.assertEqual(P.policy(dict(state), {}, record, now), ("eligible", now["at"], now["at"]))
        for offset in (-61, 61):
            record = snapshot(now, reset=now["at"] + P.WINDOW + offset)
            self.assertEqual(P.policy(dict(state), {}, record, now)[0], "active")
        record = snapshot(now, 1, now["at"] + P.WINDOW)
        self.assertEqual(P.policy(dict(state), {}, record, now)[0], "active")

    def test_natural_and_early_reset(self):
        for old in (ts(12, 59), ts(16)):  # passed, or replaced before its time
            now = stamp()
            self.assertEqual(P.policy({"established": old}, {}, snapshot(now), now)[0], "eligible", old)
        now = stamp(ts(13, 0, 10))
        self.assertEqual(P.policy({}, {}, snapshot(now, 0, ts(13)), now)[:2], ("window_ending", ts(13, 0, 30)))

    def test_window_that_the_user_started(self):
        state, now = {"established": ts(14)}, stamp()
        self.assertEqual(P.policy(state, {}, snapshot(now, 0, ts(17)), now),
                         ("active", ts(17, 0, 30), ts(17, 0, 30)))
        self.assertEqual(state["established"], ts(17))

    def test_voucher_with_nonzero_usage_moves_deadline(self):
        state, now = {"established": ts(17)}, stamp()
        self.assertEqual(P.policy(state, {}, snapshot(now, 51, ts(16)), now),
                         ("active", ts(16, 0, 30), ts(16, 0, 30)))
        self.assertEqual(state["established"], ts(16))

    def test_weekly_exhaustion_and_shorter_boundary(self):
        now = stamp()
        record = snapshot(now, 20, ts(15), weekly=100, weekly_reset=ts(14))
        state = {}
        self.assertEqual(P.policy(state, {}, record, now), ("weekly_exhausted", ts(14, 0, 30), None))
        just_reset = stamp(ts(14, 0, 5), uptime=84605)
        self.assertEqual(P.policy(state, {}, snapshot(just_reset, 20, ts(15)), just_reset),
                         ("weekly_reset_buffer", ts(14, 0, 30), None))
        record["last_success"]["weekly"]["reset"] = ts(12)  # its reset has passed
        self.assertEqual(P.policy({}, {}, record, now)[0], "active")

    def test_weekly_limit_holds_while_unreadable_and_clears_early(self):
        now = stamp()
        state = {}
        P.policy(state, {}, snapshot(now, weekly=100), now)
        self.assertEqual(P.policy(state, {}, {}, now)[0], "weekly_exhausted")
        self.assertEqual(P.policy(state, {}, snapshot(now, weekly=0), now)[0], "eligible")

    def test_no_second_request_within_thirty_minutes(self):
        state = {"attempt": stamp(), "established": ts(12), "fence": stamp(), "zero_since": stamp()}
        history = {"last_attempt": ts(13), "last_success": ts(12)}  # it failed
        for minute in (0, 15, 29):
            now = stamp(ts(13, minute), uptime=81000 + 60 * minute)
            self.assertEqual(P.policy(state, history, snapshot(now), now)[:2], ("request_backoff", ts(13, 30)))
        self.assertEqual(set(state), {"attempt"})  # older holds are dropped
        now = stamp(ts(13, 30), uptime=82800)
        self.assertEqual(P.policy(state, history, snapshot(now), now)[0], "eligible")
        # A runner attempt that no mark records counts as well.
        now = stamp(ts(13, 10), uptime=81600)
        self.assertEqual(P.policy({}, history, snapshot(now), now)[0], "request_backoff")

    def test_unconfirmed_success_falls_back_to_five_hours(self):
        history = {"last_attempt": ts(13), "last_success": ts(13, 0, 8)}
        now = stamp(ts(13, 0, 10), uptime=81010)
        state = {"attempt": stamp()}
        self.assertEqual(P.policy(state, history, snapshot(now), now)[:2], ("request_unconfirmed", ts(18, 0, 30)))
        self.assertEqual(state["established"], ts(18))
        # Later a provisional reading means it did not start: retry at 30 minutes.
        later = stamp(ts(13, 10), uptime=81600)
        self.assertEqual(P.policy(state, history, snapshot(later), later)[:2], ("request_backoff", ts(13, 30)))

    def test_unreadable_quota(self):
        now = stamp()
        unreadable = [{}, snapshot(now) | {"error": "bad bucket"}, snapshot(stamp(ts(12), 77400)),
                      snapshot(stamp(boot="previous"))]
        for record in unreadable:
            # Before the known window ends: wait. After it, or with none known: send.
            self.assertEqual(P.policy({"established": ts(14)}, {}, record, now),
                             ("quota_unavailable", ts(14, 0, 30), None))
            for state in ({"established": ts(12, 59)}, {}):
                self.assertEqual(P.policy(state, {}, record, now)[0], "eligible")

    def test_retry_survives_reboot_and_clock_steps(self):
        state = {"attempt": stamp()}
        now = stamp(ts(13, 5), uptime=30, boot="b")
        self.assertEqual(P.policy(state, {}, snapshot(now), now)[1], ts(13, 30))
        forward = stamp(ts(15), uptime=120, boot="b")
        self.assertEqual(P.policy(state, {}, snapshot(forward), forward),
                         ("request_backoff", ts(15, 23, 30), ts(15, 23, 30)))

    def test_daily_boundary_and_expired_weekly_data(self):
        for at, opening in [(ts(5, 59, 59), ts(6)), (ts(23), ts(6, day=18))]:
            now = stamp(at)
            self.assertEqual(P.policy({"established": at - 100}, {}, snapshot(now), now),
                             ("outside_active_hours", opening, opening))
        for at in (ts(6), ts(21, 10), ts(22, 59, 59)):
            now = stamp(at)
            self.assertEqual(P.policy({"established": at - 100}, {}, snapshot(now), now)[0], "eligible")

    def test_reset_at_or_after_cutoff_waits_for_morning(self):
        for reset in (ts(22, 59, 30), ts(23), ts(23, 40)):
            now = stamp(ts(20))
            self.assertEqual(P.policy({}, {}, snapshot(now, 5, reset), now)[1], ts(6, day=18))

    @unittest.skipUnless(RUNNER.exists(), "request runner not installed")
    def test_request_runner_sending_hours(self):
        def run_at(hour, minute, second=0):
            class Fixed(datetime):
                @classmethod
                def now(cls, tz=None):
                    return datetime(2026, 12, 17, hour, minute, second, tzinfo=tz)

            with tempfile.TemporaryDirectory() as tmp:
                runner = runpy.run_path(str(RUNNER))
                scope = runner["main"].__globals__
                # Stop right after the hours check: a held permit is never there.
                library = Path(tmp) / ".local/bin/opencode-window-production.py"
                library.parent.mkdir(parents=True)
                library.write_text("clock = lambda: {}\nconsume_permit = lambda *a: False\n")
                state = Path(tmp) / "state.json"
                state.write_text("{}")
                scope.update(datetime=Fixed, HOME=Path(tmp), CACHE=Path(tmp), STATE=state)
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(runner["main"](), 0)
                return out.getvalue().strip()

        for allowed in ((6, 0), (21, 10), (22, 59, 59)):
            self.assertIn("permit", run_at(*allowed), allowed)
        for blocked in ((5, 59, 59), (23, 0)):
            self.assertIn("Outside active hours", run_at(*blocked), blocked)


FAST = 8 * 3600


class WrongClockTests(unittest.TestCase):
    """`real` is the true time; the uptime never steps."""

    def now(self, real, error=0, boot="a"):
        return stamp(real + error, uptime=real - ts(0), boot=boot)

    def decide(self, state, history, now, *args, **kwargs):
        return P.policy(state, history, snapshot(now, *args, **kwargs), now)

    def test_replay_of_2026_12_30(self):
        def day(hour, minute, second=0):
            return ts(hour, minute, second, day=30)

        wrong = day(18, 4, 19)
        # As saved: the 12:17 reboot had restarted the age of the mark.
        state = {"attempt": stamp(wrong, uptime=17.9, boot="b"), "established": day(15, 4, 30)}
        history = {"last_attempt": wrong + 0.1, "last_success": day(10, 4, 32)}
        sent = []
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, patch.object(P, "RUNTIME", Path(tmp)), \
                patch.object(P, "ADAPTIVE", Path(tmp) / "adaptive.json"):
            for at, reset in ((day(14, 35, 2), day(15, 4, 30)), (day(15, 5, 2), None),
                              (day(15, 35, 3), day(20, 5, 4)), (day(16, 35, 2), day(20, 5, 4))):
                now = stamp(at, uptime=at - day(12, 17), boot="b")
                if self.decide(state, history, now, 0, reset, weekly_reset=day(23, 0))[0] != "eligible":
                    continue
                sent.append(at)

                def start(*args, **kwargs):
                    P.write(P.ADAPTIVE, {"last_attempt": at + 1, "last_success": at + 8})
                    return 0

                with patch.object(P, "clock", return_value=now):
                    self.assertEqual(P.run_request(state, history, lambda: None, now, start), "succeeded")
                history = P.read_history()
        self.assertEqual(sent, [day(15, 5, 2)])
        self.assertNotIn("ignored_attempt", state)

    def test_clock_fast_at_boot_then_corrected(self):
        # Sent and answered while the clock was still wrong; corrected afterwards.
        start = ts(10, 4, 19)
        state = {"attempt": self.now(start, FAST)}
        history = {"last_attempt": start + FAST, "last_success": start + FAST + 8}
        reset = start + P.WINDOW
        now = self.now(ts(10, 9))
        self.assertEqual(self.decide(state, history, now, 0, reset)[:2], ("active", reset + 30))
        now = self.now(reset + 31)
        self.assertEqual(self.decide(state, history, now)[0], "eligible")

    def test_future_attempt_never_blocks_not_even_when_reached(self):
        for boot in ("a", "b"):
            state = {"attempt": stamp(ts(18, 4), uptime=1)}
            history = {"last_attempt": ts(18, 4), "last_success": ts(10, 4)}
            for hour, minute in ((13, 0), (18, 3), (18, 4), (18, 20)):
                now = stamp(ts(hour, minute), uptime=100, boot=boot)
                self.assertEqual(self.decide(state, history, now)[0], "eligible", (boot, hour, minute))
        self.assertEqual(history, {"last_attempt": ts(18, 4), "last_success": ts(10, 4)})

    def test_tolerance_and_normal_block(self):
        now = stamp()
        for ahead, kind in ((-1799, "request_backoff"), (-1800, "eligible"), (0, "request_backoff"),
                            (60, "request_backoff"), (61, "eligible")):
            history = {"last_attempt": now["at"] + ahead, "last_success": 0}
            self.assertEqual(self.decide({}, history, now)[0], kind, ahead)

    def test_future_reading_is_not_fresh(self):
        now = stamp()
        record = snapshot(stamp(ts(21), uptime=now["uptime"] - 5), 9, ts(17))
        self.assertEqual(P.policy({"established": ts(14)}, {}, record, now)[0], "quota_unavailable")
        self.assertEqual(P.policy({}, {}, record, now)[0], "eligible")

    def test_unreadable_quota_ignores_an_impossible_window_end(self):
        state = {"established": ts(13) + P.WINDOW + FAST}
        self.assertEqual(P.policy(state, {}, {}, stamp())[0], "eligible")
        self.assertEqual(state, {})

    def test_clock_slow_at_boot_then_corrected(self):
        history = {"last_attempt": ts(6), "last_success": ts(6, 0, 8)}
        state = {"attempt": stamp(ts(6), uptime=1, boot="old")}
        now = self.now(ts(11, 3), -FAST)
        self.assertEqual(self.decide(state, history, now)[0], "outside_active_hours")
        now = self.now(ts(11, 4))
        self.assertEqual(self.decide(state, history, now)[0], "eligible")
        # Sent on a slow clock at 07:00 for 15:00: thirty real minutes still count.
        state = {"attempt": self.now(ts(15), -FAST)}
        history = {"last_attempt": ts(7), "last_success": ts(7, 0, 8)}
        for minute, kind in ((10, "request_backoff"), (30, "eligible")):
            now = self.now(ts(15, minute))
            self.assertEqual(self.decide(state, history, now)[0], kind)

    def test_clock_step_during_a_request(self):
        for error in (FAST, -FAST):
            began = self.now(ts(15), error)
            finished = self.now(ts(15, 0, 13))
            state = {}
            history = {"last_attempt": ts(9), "last_success": ts(9)}
            with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, patch.object(P, "RUNTIME", Path(tmp)), \
                    patch.object(P, "ADAPTIVE", Path(tmp) / "adaptive.json"), \
                    patch.object(P, "clock", return_value=finished):

                def start(*args, **kwargs):
                    P.write(P.ADAPTIVE, {"last_attempt": ts(15), "last_success": ts(15, 0, 13)})
                    return 0

                self.assertEqual(P.run_request(state, history, lambda: None, began, start), "succeeded")
                self.assertEqual((state["attempt"]["at"], state["established"]), (ts(15), ts(20)))
                after = P.read_history()
            self.assertEqual(self.decide(state, after, finished)[:2], ("request_unconfirmed", ts(20, 0, 30)))

    @unittest.skipUnless(RUNNER.exists(), "request runner not installed")
    def test_runner_environment_and_a_time_valid_after_a_step(self):
        environments, before = [], dict(os.environ)
        steps = {"type": "step_finish", "part": {"tokens": {"input": 9, "output": 1}}}
        reply = json.dumps(steps) + "\n" + json.dumps({"type": "text", "part": {"text": "OK"}})
        for error in (FAST, 0, -FAST):
            for outcome in ("ok", "failed", "timeout"):
                clock = {"real": ts(15), "error": error}

                def run(*args, **kwargs):
                    environments.append(kwargs["env"])
                    clock.update(real=ts(15, 0, 13), error=0)
                    if outcome == "timeout":
                        raise subprocess.TimeoutExpired("opencode", 90)
                    return SimpleNamespace(returncode=int(outcome == "failed"), stdout=reply)

                fake = SimpleNamespace(CLOCK_BOOTTIME=7, time=lambda: clock["real"] + clock["error"],
                                       clock_gettime=lambda _: clock["real"] - ts(0))

                class Fixed(datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return datetime(2026, 12, 17, 15, tzinfo=tz)

                with tempfile.TemporaryDirectory() as tmp:
                    home = Path(tmp)
                    runner = runpy.run_path(str(RUNNER))
                    library = home / ".local/bin/opencode-window-production.py"
                    library.parent.mkdir(parents=True)
                    library.write_text(
                        "import json\nclock = lambda: {}\nconsume_permit = lambda *a: True\n"
                        "active_due = lambda at: at\nwrite = lambda path, value: path.write_text(json.dumps(value))\n")
                    auth = home / ".local/share/opencode/auth.json"
                    auth.parent.mkdir(parents=True)
                    auth.write_text('{"openai": {"type": "oauth"}}')
                    state = home / "state.json"
                    state.write_text(json.dumps({"last_attempt": 1, "last_success": 2}))
                    process = SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired)
                    runner["main"].__globals__.update(datetime=Fixed, HOME=home, CACHE=home, STATE=state,
                                                      time=fake, subprocess=process)
                    with contextlib.redirect_stdout(io.StringIO()):
                        code = runner["main"]()
                    saved = json.loads(state.read_text())
                with self.subTest(error=error, outcome=outcome):
                    success = ts(15, 0, 13) if outcome == "ok" else 2
                    self.assertEqual((code, saved), (int(outcome != "ok"),
                                                     {"last_attempt": ts(15), "last_success": success}))
        # Only the OpenCode process is told to ignore the Claude Code files.
        self.assertEqual({env.get("OPENCODE_DISABLE_CLAUDE_CODE") for env in environments}, {"1"})
        self.assertEqual(dict(os.environ), before)
        added = {"OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR", "OPENCODE_DISABLE_CLAUDE_CODE"}
        for env in environments:
            self.assertLessEqual({key for key in env if env[key] != before.get(key)}, added)


class IntegrationTests(unittest.TestCase):
    def test_replay_of_2026_12_28(self):
        def day(hour, minute, second=0):
            return ts(hour, minute, second, day=28)

        state = {"established": day(11, 0, 10)}
        history = {"last_attempt": day(6, 0, 3), "last_success": day(6, 0, 10)}
        clock = {"now": None}
        sent, deadlines = [], []
        weekly = day(8, 35) + 7 * 86400

        def evaluate(at, reset, used_week):
            now = clock["now"] = stamp(at, uptime=at - day(0, 0))
            record = snapshot(now, 0, reset, weekly=used_week, weekly_reset=weekly)
            kind, due, _ = P.policy(state, history, record, now)
            if kind == "eligible":
                sent.append(at)

                def start(*args, **kwargs):
                    P.write(P.ADAPTIVE, {"last_attempt": at + 1, "last_success": at + 8})
                    return 0

                self.assertEqual(P.run_request(state, history, lambda: None, now, start), "succeeded")
                history.update(P.read_history())
                after = stamp(at + 10, uptime=at + 10 - day(0, 0))
                kind, due, _ = P.policy(state, history, snapshot(after, weekly=0), after)
            deadlines.append((kind, due))

        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, patch.object(P, "RUNTIME", Path(tmp)), \
                patch.object(P, "ADAPTIVE", Path(tmp) / "adaptive.json"), \
                patch.object(P, "clock", side_effect=lambda: clock["now"]):
            evaluate(day(7, 35, 2), day(11, 0, 10), 48)
            evaluate(day(8, 35, 2), day(13, 35, 2), 0)
            # Once the request opened a window its reset stays put.
            for hour, minute, second in ((9, 35, 2), (10, 35, 3), (11, 35, 2)):
                evaluate(day(hour, minute, second), day(13, 35, 12), 0)
        self.assertEqual(sent, [day(8, 35, 2)])
        self.assertEqual(deadlines[0], ("active", day(11, 0, 40)))
        self.assertEqual(deadlines[1], ("request_unconfirmed", day(13, 35, 33)))
        self.assertEqual(deadlines[2:], [("active", day(13, 35, 42))] * 3)

    def test_permit_is_single_use_and_bound_to_preflight_state(self):
        now = stamp()
        history = {"last_attempt": ts(12)}
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, patch.object(P, "RUNTIME", Path(tmp)):
            path = Path(tmp) / "request.json"
            def issue():
                P.write(path, {"issued": now, "history": history})
            issue()
            self.assertTrue(P.consume_permit(history, now))
            self.assertFalse(P.consume_permit(history, now))
            issue()
            self.assertFalse(P.consume_permit({}, now))
            issue()
            self.assertFalse(P.consume_permit(history, stamp(ts(13, 0, 20), 81020)))
            issue()
            self.assertFalse(P.consume_permit(history, stamp(boot="other")))

    def test_dispatch_fence_written_before_launch_and_timeout_persists_backoff(self):
        now = stamp()
        state, recorded = {}, []
        history = {"last_attempt": ts(10), "last_success": ts(10)}
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, patch.object(P, "RUNTIME", Path(tmp)), \
                patch.object(P, "ADAPTIVE", Path(tmp) / "adaptive.json"), patch.object(P, "clock", return_value=now):
            P.write(P.ADAPTIVE, history)
            def timed_out(*args, **kwargs):
                self.assertEqual(args, ("start", P.PING))
                self.assertEqual(recorded[0]["attempt"], now)
                self.assertTrue(P.consume_permit(history, now))
                return 124
            self.assertEqual(P.run_request(state, history, lambda: recorded.append(dict(state)),
                                           now, timed_out), "possibly_accepted")
            self.assertEqual(state, {"attempt": now})
            self.assertFalse((Path(tmp) / "request.json").exists())

    def test_socket_refresh_rearms_real_timerfd_to_changed_deadline(self):
        # Actual timerfd + refresh socket, with fake quota and wall snapshots far
        # in the future so a real timer event cannot race the test.
        now = stamp(ts(13, year=2030))
        first, second = ts(17, year=2030), ts(15, year=2030)
        records = iter([snapshot(now, 10, t, weekly_reset=ts(16, day=24, year=2030)) for t in (first, second)])
        armed, errors = [], []
        ready = threading.Event()
        class CapturedWakeup(P.Wakeup):
            def arm(self, deadline):
                super().arm(deadline)
                armed.append((deadline, os.timerfd_gettime(self.fd)[0]))
                ready.set()
            def wait(self):
                if len(armed) == 2:
                    raise EOFError
                return super().wait()
        def serve():
            try:
                P.serve()
            except EOFError:
                pass
            except Exception as exc:
                errors.append(exc)
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            path = Path(tmp)
            P.write(path / "adaptive.json", {"last_success": ts(10, year=2030), "last_attempt": 0})
            with patch.multiple(P, RUNTIME=path, CACHE=path, ADAPTIVE=path / "adaptive.json", Wakeup=CapturedWakeup,
                                observe=lambda: next(records), clock=lambda: now):
                server = threading.Thread(target=serve, daemon=True)
                server.start()
                self.assertTrue(ready.wait(3), errors)
                result = P.refresh()
                server.join(3)
                self.assertFalse(server.is_alive())
                self.assertFalse(errors)
                self.assertEqual(result["event"], "refresh")
                self.assertEqual(result["generation"], 2)
                self.assertEqual(result["next_evaluation"], P.fmt(second + 30))
                self.assertEqual([a[0] for a in armed], [first + 30, second + 30])
                self.assertAlmostEqual(armed[0][1] - armed[1][1], 7200, delta=1)

    def test_stopped_refresh_never_starts_scheduler(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, patch.object(P, "RUNTIME", Path(tmp)), \
                patch.object(P, "systemctl", return_value=3) as ctl, patch.object(P, "observe", return_value={}) as obs:
            self.assertEqual(P.refresh()["phase"], "stopped")
            ctl.assert_called_once_with("is-active", "--quiet", P.SCHEDULER)
            obs.assert_called_once_with()

    def test_refresh_queued_during_request_runs_after_post_request_observation(self):
        now = stamp(ts(13, year=2030))
        entered, release = threading.Event(), threading.Event()
        events = []
        due = ts(16, year=2030)
        weekly = ts(16, day=24, year=2030)

        def observe():
            events.append("quota")
            if len(events) == 1:
                return snapshot(now, weekly_reset=weekly)  # provisional
            return snapshot(now, 9, due, weekly_reset=weekly)

        def request(state, history, persist, at):
            events.append("request")
            entered.set()
            if not release.wait(3):
                raise RuntimeError("test did not release mocked request")
            events.append("completed")
            return "succeeded"

        class W(P.Wakeup):
            def wait(self):
                if events.count("quota") == 3:
                    raise EOFError
                return super().wait()

        def serve():
            try:
                P.serve()
            except EOFError:
                pass

        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            path = Path(tmp)
            P.write(path / "adaptive.json", {"last_success": 0, "last_attempt": 0})
            P.write(path / "production.json", {"established": now["at"] - 40})
            with patch.multiple(P, RUNTIME=path, CACHE=path, ADAPTIVE=path / "adaptive.json", Wakeup=W,
                                observe=observe, clock=lambda: now, run_request=request):
                thread = threading.Thread(target=serve, daemon=True)
                thread.start()
                try:
                    self.assertTrue(entered.wait(3))
                    with socket.socket(socket.AF_UNIX) as client:
                        client.settimeout(3)
                        client.connect(str(path / "refresh.sock"))
                        self.assertEqual(P.status()["phase"], "request")
                        self.assertEqual(events, ["quota", "request"])
                        release.set()
                        with client.makefile("r") as reply:
                            self.assertIn('"event": "refresh"', reply.readline())
                finally:
                    release.set()
                    thread.join(3)
                self.assertFalse(thread.is_alive())
                self.assertEqual(events, ["quota", "request", "completed", "quota", "quota"])


if __name__ == "__main__":
    unittest.main()
