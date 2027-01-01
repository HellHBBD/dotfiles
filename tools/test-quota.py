#!/usr/bin/env python3
"""Offline tests for quota: fake systemctl, fake Codex command, temporary home."""

import contextlib
import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo("Asia/Taipei")
sys.dont_write_bytecode = True
SCRIPT = Path(__file__).parents[1] / "quota/.local/bin/quota"
DAILY, ONE_SHOT, CLAUDE = (
    "claude-window-daily.timer",
    "claude-window.timer",
    "claude-window.service",
)
CODEX, PING = "opencode-window-scheduler.service", "codex-window-ping.service"

# Unit state is one JSON file per unit. Like the real one, `disable` deletes the
# link of a linked unit. Starting claude-window.service "evaluates" as told.
FAKE_SYSTEMCTL = """#!/usr/bin/env python3
import json, sys, time
from pathlib import Path
root = Path(__file__).parents[1]
args = sys.argv[2:]
with (root / "calls").open("a") as f:
    f.write(" ".join(args) + "\\n")
def get(u):
    p = root / "units" / u
    return json.loads(p.read_text()) if p.exists() else {"enabled": False, "active": False}
def put(u, **k):
    (root / "units" / u).write_text(json.dumps(get(u) | k))
def start(u):
    if u == "claude-window.service":
        plan = json.loads((root / "claude.json").read_text())
        time.sleep(plan.get("sleep", 0))
        if plan.get("fail"):
            sys.exit("evaluation failed")
        path = root / "home/.local/state/claude-window/state.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | {"evaluated_at": time.time()} | plan.get("state", {})))
        put("claude-window.timer", active=True)
    else:
        put(u, active=True)
        if u == "opencode-window-scheduler.service":
            (root / "run/opencode-window-scheduler/status.json").write_text('{"phase": "waiting"}')
verb, units = args[0], [a for a in args[1:] if a.endswith((".service", ".timer"))]
home = root / "home/.config/systemd/user"
for u in units:
    if verb == "show":
        s = get(u)
        print("UnitFileState=" + ("enabled" if s["enabled"] else "linked"))
        print("ActiveState=" + ("active" if s["active"] else "inactive"))
        print("NextElapseUSecRealtime=@%d" % s.get("next", 2000000000))
    elif verb == "enable":
        if not (home / u).exists():
            sys.exit("Unit does not exist")
        put(u, enabled=True)
        if "--now" in args:
            start(u)
    elif verb == "disable":
        if (home / u).is_symlink():
            (home / u).unlink()
        if get(u)["active"]:
            (root / "calls").open("a").write("FAILED: disabled while running\\n")
        put(u, enabled=False)
    elif verb == "start":
        start(u)
    elif verb == "stop":
        if u == "claude-window.timer" and not get(u)["active"]:
            sys.exit("Unit claude-window.timer not loaded.")
        put(u, active=False)
"""
FAKE_CODEX = """#!/usr/bin/env python3
import json, sys, time
from pathlib import Path
root = Path(__file__).parents[3]
with (root / "calls").open("a") as f:
    f.write("codex " + sys.argv[1] + "\\n")
plan = json.loads((root / "codex.json").read_text())
if sys.argv[1] == "refresh":
    time.sleep(plan.get("sleep", 0))
    if plan.get("fail"):
        sys.exit("Refresh failed: no scheduler")
error = plan.get("error")
state = Path(sys.argv[0]).parents[3] / f"codex-{sys.argv[1]}.json"
if state.exists():
    if sys.argv[1] == "refresh":
        for source, target in json.loads(state.read_text()).get("move", {}).items():
            Path(source).replace(target)
    print(state.read_text())
    sys.exit()
print(json.dumps({"scheduler": {"phase": "waiting", "decision": "active", "event": "refresh",
    "next_evaluation": "2033-05-18T00:00:30+08:00", "quota_error": error},
    "quota": {"last_success_at": "2026-12-26T08:00:00+08:00", "error": error,
    "five_hour": {"used_percent": 25, "reset": "2033-05-18T00:00:00+08:00"},
    "weekly": {"used_percent": 40, "reset": "2020-01-01T00:00:00+08:00"}}}))
"""


def load():
    loader = importlib.machinery.SourceFileLoader("quota", str(SCRIPT))
    module = importlib.util.module_from_spec(
        importlib.util.spec_from_loader("quota", loader)
    )
    sys.modules["quota"] = module  # dataclasses look their module up
    loader.exec_module(module)
    return module


class Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = root = Path(folder.name)
        self.m = load()
        self.m.HOME, self.m.RUNTIME, self.m.POLL = root / "home", root / "run", 0.02
        self.user = root / "home/.config/systemd/user"
        self.state = root / "home/.local/state/claude-window"
        for path in (
            "bin",
            "units",
            "run/opencode-window-scheduler",
            "home/.local/bin",
        ):
            (root / path).mkdir(parents=True)
        for path in (self.user, self.state):
            path.mkdir(parents=True)
        fakes = {
            "bin/systemctl": FAKE_SYSTEMCTL,
            "home/.local/bin/opencode-window-shadow": FAKE_CODEX,
        }
        for path, text in fakes.items():
            (root / path).write_text(text)
            (root / path).chmod(0o755)
        saved = os.environ["PATH"]
        self.addCleanup(os.environ.__setitem__, "PATH", saved)
        os.environ["PATH"] = f"{root}/bin:/usr/bin"

        (self.user / CODEX).write_text("")  # a regular file, as on the real machine
        for scheduler in self.m.SCHEDULERS.values():
            self.m.restore_links(scheduler.package, scheduler.links)
        self.saved = {
            "next_at": 2000000030,
            "reason": "window active",
            "evaluated_at": 1,
        }
        self.saved["usage"] = {
            "read_at": time.time() - 120,
            "session": {"percent": 2, "resets_at": 2000000000},
            "weekly": {"percent": 11, "resets_at": 2000000000},
        }
        self.saved["last_request"] = {"at": 1, "status": "unconfirmed"}
        (self.state / "state.json").write_text(json.dumps(self.saved))
        self.phase("waiting")
        self.plan("claude")
        self.plan("codex")
        for unit in (DAILY, CODEX):
            self.unit(unit, enabled=True, active=True)
        self.unit(ONE_SHOT, enabled=False, active=True)
        (root / "calls").write_text("")

    def plan(self, name, **values):
        (self.root / f"{name}.json").write_text(json.dumps(values))

    def phase(self, value):
        path = self.root / "run/opencode-window-scheduler/status.json"
        path.write_text(json.dumps({"phase": value}))

    def unit(self, name, **values):
        path = self.root / "units" / name
        if values:
            path.write_text(json.dumps(values))
        return json.loads(path.read_text())

    def calls(self):
        """Everything except reads of unit state."""
        lines = (self.root / "calls").read_text().splitlines()
        return [x for x in lines if not x.startswith(("show", "codex status"))]

    def quota(self, *arguments):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.code = self.m.main(list(arguments))
        return output.getvalue()

    def test_status_is_read_only(self):
        output = self.quota("--cached")
        self.assertEqual((self.code, self.calls()), (0, []))
        for text in (
            "98% left",
            "89% left",
            "75% left",
            "(passed)",
            "Synced 2m ago",
            "Waiting for reset",
        ):
            self.assertIn(text, output)
        self.assertEqual(self.quota("status", "--cached"), output)

    def test_status_without_any_state(self):
        (self.state / "state.json").unlink()
        self.assertIn("Never synced", self.quota("--cached", "claude"))
        self.assertEqual(self.code, 0)

    def test_refresh_both(self):
        output = self.quota("refresh", "--report")
        self.assertEqual(self.code, 0)
        self.assertEqual(
            output.count("OK    · Schedule unchanged · No request sent"), 2
        )
        self.assertCountEqual(self.calls(), [f"start {CLAUDE}", "codex refresh"])

    def test_refresh_reports_a_sent_request(self):
        self.plan(
            "claude",
            state={"last_request": {"at": time.time() + 60, "status": "confirmed"}},
        )
        self.assertIn("Request succeeded", self.quota("refresh", "claude", "--report"))

    def test_one_failure_does_not_stop_the_other(self):
        unavailable = {"state": {"reason": "usage unavailable: x"}}
        cases = [("claude", {"fail": 1}), ("claude", unavailable)]
        cases += [("codex", {"fail": 1}), ("codex", {"error": "x"})]
        for name, plan in cases:
            with self.subTest(name=name, plan=plan):
                self.plan("claude")
                self.plan("codex")
                self.plan(name, **plan)
                (self.state / "state.json").write_text(json.dumps(self.saved))
                output = self.quota("refresh", "--report")
                self.assertEqual(self.code, 1)
                self.assertEqual(output.count("ERROR"), 1)
                self.assertEqual(output.count("OK   "), 1)

    def test_one_timeout_does_not_stop_the_other(self):
        for name in ("claude", "codex"):
            with self.subTest(name=name):
                self.plan("claude")
                self.plan("codex")
                self.plan(name, sleep=5)
                type(self.m.SCHEDULERS[name]).timeout = 0.6
                output = self.quota("refresh", "--report")
                type(self.m.SCHEDULERS[name]).timeout = 30
                self.assertEqual(self.code, 1)
                self.assertIn("ERROR · Refresh timed out", output)
                self.assertEqual(output.count("OK   "), 1)

    def test_single_selection(self):
        self.assertNotIn("Codex", self.quota("refresh", "claude", "--report"))
        self.assertEqual(self.calls(), [f"start {CLAUDE}"])
        self.assertNotIn("Claude", self.quota("off", "codex"))
        self.assertTrue(self.unit(DAILY)["active"] and self.unit(ONE_SHOT)["active"])
        self.assertFalse(self.unit(CODEX)["active"])

    def test_refresh_skips_what_is_off(self):
        for name in ("claude", "codex"):
            with self.subTest(name=name):
                self.quota("off", name)
                (self.root / "calls").write_text("")
                output = self.quota("refresh", "--report")
                self.assertEqual(self.code, 0)
                self.assertIn("OFF   · Skipped", output)
                other = {"claude": "codex refresh", "codex": f"start {CLAUDE}"}[name]
                self.assertEqual(self.calls(), [other])
                self.quota("on", name)

    def test_refresh_leaves_a_partial_scheduler_alone(self):
        self.unit(CODEX, enabled=True, active=False)
        self.assertIn("quota on codex", self.quota("refresh", "codex", "--report"))
        self.assertEqual((self.code, self.calls()), (1, []))

    def test_off_and_on_repeat(self):
        links = {p: os.readlink(p) for p in self.user.rglob("*") if p.is_symlink()}
        for _ in range(2):
            self.quota("off")
            self.assertEqual(self.code, 0)
            for unit in (DAILY, ONE_SHOT, CODEX):
                self.assertFalse(self.unit(unit)["active"], unit)
                self.assertFalse(self.unit(unit)["enabled"], unit)
            self.assertIn("already off", self.quota("off"))
        for _ in range(2):
            self.quota("on")
            self.assertEqual(self.code, 0)
            for unit in (DAILY, CODEX):
                self.assertEqual(self.unit(unit), {"enabled": True, "active": True})
            self.assertTrue(self.unit(ONE_SHOT)["active"])
        self.assertEqual(self.quota("on").count("already on"), 2)
        self.assertEqual(self.calls().count(f"start {CLAUDE}"), 1)
        self.assertEqual({p: os.readlink(p) for p in links}, links)
        self.assertNotIn("FAILED: disabled while running", self.calls())
        self.assertEqual(
            json.loads((self.state / "state.json").read_text())["next_at"], 2000000030
        )

    def test_on_after_a_plain_systemctl_disable(self):
        self.unit(DAILY, enabled=False, active=False)
        self.unit(ONE_SHOT, enabled=False, active=False)
        (self.user / DAILY).unlink()
        self.quota("on", "claude")
        self.assertEqual((self.code, self.unit(DAILY)["enabled"]), (0, True))
        self.assertTrue((self.user / DAILY).resolve().is_file())

    def test_claude_off_during_a_request(self):
        """The evaluation finishes, and the timer it arms at the end is stopped."""
        self.unit(CLAUDE, enabled=False, active=True)
        with (self.state / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            thread = threading.Thread(target=self.quota, args=("off", "claude"))
            thread.start()
            time.sleep(0.5)
            self.assertTrue(thread.is_alive())
            self.unit(
                CLAUDE, enabled=False, active=False
            )  # the lock alone must hold it too
            time.sleep(0.3)
            self.assertTrue(thread.is_alive())
            self.unit(ONE_SHOT, enabled=False, active=True)
        thread.join()
        self.assertEqual(self.code, 0)
        self.assertFalse(self.unit(ONE_SHOT)["active"])
        self.assertNotIn(CLAUDE, " ".join(self.calls()))

    def test_codex_off_during_a_request(self):
        self.phase("request")
        self.unit(PING, enabled=False, active=True)
        thread = threading.Thread(target=self.quota, args=("off", "codex"))
        thread.start()
        time.sleep(0.4)
        self.phase("waiting")
        time.sleep(0.3)
        self.assertNotIn(f"stop {CODEX}", self.calls())
        self.unit(PING, enabled=False, active=False)
        thread.join()
        self.assertEqual((self.code, self.calls()[-1]), (0, f"disable {CODEX}"))
        self.assertIn(f"stop {CODEX}", self.calls())
        self.assertNotIn(f"stop {PING}", self.calls())

    def test_off_gives_up_without_interrupting(self):
        self.phase("request")
        type(self.m.SCHEDULERS["codex"]).timeout = 0.3
        self.assertIn("still running", self.quota("off", "codex"))
        self.assertEqual(self.code, 1)
        self.assertNotIn(f"stop {CODEX}", self.calls())

    def test_off_waits_for_a_running_refresh(self):
        self.plan("claude", sleep=0.6)
        thread = threading.Thread(target=self.m.refresh, args=(["claude"], True))
        with contextlib.redirect_stdout(io.StringIO()):
            thread.start()
            time.sleep(0.3)
            self.m.switch(["claude"], "off")
            thread.join()
        self.assertFalse(self.unit(ONE_SHOT)["active"])


def at(hour, minute=0, second=0, day=26, month=12, year=2026):
    return datetime(year, month, day, hour, minute, second, tzinfo=TAIPEI).timestamp()


def iso(moment):
    return datetime.fromtimestamp(moment, TAIPEI).isoformat() if moment else None


ARMED, WEEK_RESET = at(17, 20, 30), at(7, day=1, month=1, year=2027)
SENT, ANSWERED = at(8, 8, 32), at(8, 8, 42)


class Display(Tests):
    """Fixed clock, fixture state files, and the real command."""

    def setUp(self):
        super().setUp()
        self.now = at(12, 39)
        self.m.clock = lambda: self.now
        self.claude()
        self.codex()
        self.unit("quota-refresh.timer", enabled=True, active=True, next=at(13, 35))

    def claude(self, armed=ARMED, service=False, daily=True, **state):
        self.unit(ONE_SHOT, enabled=False, active=bool(armed), next=int(armed or 0))
        self.unit(DAILY, enabled=daily, active=daily, next=int(at(6, day=27)))
        self.unit(CLAUDE, enabled=False, active=service)
        request = {"at": at(12, 21, 6), "status": "confirmed"}
        value = {
            "usage": self.usage(at(12, 38), 9, at(17, 20)),
            "evaluated_at": at(12, 38),
            "reason": "window active",
            "last_request": request | {"hold_until": at(17, 20)},
            "not_before": 0,
        }
        (self.state / "state.json").write_text(json.dumps(value | state))

    @staticmethod
    def usage(read_at, used, reset, week=13, week_reset=WEEK_RESET):
        return {
            "read_at": read_at,
            "session": {"percent": used, "resets_at": reset},
            "weekly": {"percent": week, "resets_at": week_reset},
        }

    def codex(self, active=True, enabled=True, action="status", **values):
        self.unit(CODEX, enabled=enabled, active=active)
        scheduler = {
            "phase": "waiting",
            "event": "refresh",
            "decision": "active",
            "next_evaluation": iso(at(13, 9, 10)),
            "quota_error": None,
        }
        quota = {"last_success_at": iso(at(12, 36)), "error": None}
        quota["five_hour"] = {"used_percent": 11, "reset": iso(at(13, 8, 40))}
        week = at(8, 8, 40, day=2, month=1, year=2027)
        quota["weekly"] = {"used_percent": 2, "reset": iso(week)}
        for key, value in values.items():
            (scheduler if key in scheduler else quota)[key] = value
        reply = json.dumps({"scheduler": scheduler, "quota": quota})
        (self.root / f"codex-{action}.json").write_text(reply)

    def history(self, attempt=SENT, success=ANSWERED):
        path = self.root / "home/.cache/codex-ping-tests/adaptive-state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"last_attempt": attempt, "last_success": success}))

    def queried(self, *arguments):
        (self.root / "calls").write_text("")
        output = self.quota(*arguments)
        return output, sorted(self.calls())

    def test_live_and_cached(self):
        both = ["codex refresh", f"start {CLAUDE}"]
        for command in ((), ("status",), ("refresh",)):
            self.claude()
            self.assertEqual(self.queried(*command)[1], sorted(both), command)
        self.assertEqual(self.queried("claude")[1], [f"start {CLAUDE}"])
        self.assertEqual(self.queried("codex")[1], ["codex refresh"])
        before = (self.state / "state.json").read_text()
        for command in (("--cached",), ("status", "--cached"), ("--cached", "codex")):
            self.assertEqual(self.queried(*command)[1], [], command)
        self.assertEqual((self.state / "state.json").read_text(), before)

    def test_reuse_and_expiry(self):
        for age, again in ((0, False), (59, False), (60, True), (-5, True)):
            with self.subTest(age=age):
                self.claude(usage=self.usage(self.now - age, 9, at(17, 20)))
                self.codex(last_success_at=iso(self.now - age))
                expected = sorted(["codex refresh", f"start {CLAUDE}"]) if again else []
                self.assertEqual(self.queried()[1], expected)

    def test_failed_reading_is_never_reused(self):
        fresh = self.usage(self.now - 5, 9, at(17, 20))
        for reason in ("usage unavailable: x", "internal error: x"):
            self.claude(usage=fresh, reason=reason)
            self.assertIn(f"start {CLAUDE}", self.queried("claude")[1], reason)
        for values in (
            {"error": "x"},
            {"quota_error": "x"},
            {"decision": "quota_unavailable"},
        ):
            self.codex(last_success_at=iso(self.now - 5), **values)
            self.assertEqual(self.queried("codex")[1], ["codex refresh"], values)

    def test_times_from_a_wrong_clock(self):
        wrong = at(20, 4, 19)
        self.claude(
            usage=self.usage(wrong, 9, at(17, 20)),
            last_request={"at": wrong, "status": "unconfirmed"},
            reason="no active window; backing off",
        )
        self.codex(last_success_at=iso(wrong))
        self.history(wrong, at(12, 4, 32))
        for name in ("claude", "codex"):
            output = self.quota("--cached", name)
            self.assertIn("Sync time unknown · Stale", output)
            self.assertIn("Last     Time unknown", output)
            self.assertIn("Clock was wrong", output)
            self.assertNotIn("20:04:19", output)
        self.assertEqual(
            self.queried()[1], sorted(["codex refresh", f"start {CLAUDE}"])
        )
        # Rejected by the schedulers, it stays wrong when the time is reached.
        self.now = at(20, 30)
        self.claude(last_request={"at": wrong, "status": "failed", "wrong_clock": True})
        path = self.root / "home/.cache/opencode-window-shadow/production.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"ignored_attempt": wrong}))
        self.assertEqual(self.quota("--cached").count("Clock was wrong"), 2)
        path.write_text("{}")
        self.assertIn("Today 20:04:19", self.quota("--cached", "codex"))

    def test_clock_corrected_during_a_refresh(self):
        real = self.now
        self.now = real + 8 * 3600
        scheduler = self.m.SCHEDULERS["claude"]

        def evaluate():
            self.now = real + 13
            request = {"at": real + 13, "status": "confirmed"}
            self.claude(evaluated_at=real + 13, last_request=request)

        scheduler.evaluate = evaluate
        self.assertIn("Request succeeded", self.quota("claude"))

    def test_no_active_window_or_unavailable(self):
        def five(name):
            return self.quota("--cached", name).splitlines()[1]

        for reset in (None, at(12, 30)):
            self.claude(usage=self.usage(at(12, 38), 0, reset))
            self.assertEqual(five("claude"), "  5-hour   100% left  No active window")
        self.claude(usage={})
        self.assertIn("Unknown    resets Unavailable", five("claude"))
        self.codex(five_hour={"used_percent": 0, "reset": iso(at(12))})
        self.assertIn("No active window", five("codex"))
        self.codex(five_hour={}, last_success_at=None)
        self.assertIn("resets Unavailable", five("codex"))
        weekly = self.quota("--cached", "codex").splitlines()[2]
        self.assertNotIn("No active window", weekly)

    def test_provisional_resets_show_no_window(self):
        full = {"used_percent": 0, "reset": iso(at(17, 36, 30))}
        week = {"used_percent": 0, "reset": iso(at(12, 36, day=2, month=1, year=2027))}
        self.codex(five_hour=full, weekly=week, decision="request_unconfirmed")
        lines = self.quota("--cached", "codex").splitlines()
        self.assertEqual(lines[1], "  5-hour   100% left  No active window")
        self.assertEqual(lines[2], "  Weekly   100% left  No active window")
        self.assertTrue(lines[3].endswith("Window unconfirmed"))
        # A decision saved as active never outlives a provisional reading.
        self.codex(five_hour=full)
        self.assertTrue(self.next_line("codex").endswith("Window unconfirmed"))
        usage = self.usage(at(12, 38), 0, at(17, 40), 0, at(12, 38, day=2, month=1, year=2027))
        usage["session"]["provisional"] = True
        self.claude(usage=usage, reason="no active window; backing off")
        lines = self.quota("--cached", "claude").splitlines()
        self.assertEqual(lines[1:3], [
            "  5-hour   100% left  No active window",
            "  Weekly   100% left  No active window",
        ])

    def test_codex_reset_replaced_by_a_provisional_one(self):
        full = {"used_percent": 0, "reset": iso(at(17, 39))}
        week = {"used_percent": 0, "reset": iso(at(12, 39, day=2, month=1, year=2027))}
        output = self.refresh_codex(
            (self.now + 1, self.now + 9),
            event="request_succeeded",
            decision="request_unconfirmed",
            next_evaluation=iso(at(17, 39, 40)),
            last_success_at=iso(self.now),
            five_hour=full,
            weekly=week,
        )
        self.assertEqual(
            output[0], "Codex     OK    · Reset detected (5-hour, weekly) · Request succeeded"
        )
        self.assertTrue(output[-1].endswith("Window unconfirmed"), output)

    def test_repeated_quota_reuses_then_asks_the_scheduler_again(self):
        self.codex(last_success_at=iso(self.now - 30))
        self.claude(usage=self.usage(self.now - 30, 9, at(17, 20)))
        self.assertEqual(self.queried()[1], [])

    def test_quiet_unless_something_happened(self):
        output = self.quota()
        self.assertTrue(output.startswith("● Claude"), output)
        self.claude()
        report = self.quota("refresh", "--report")
        self.assertEqual(report.count("No request sent"), 2)
        self.assertEqual(self.quota("--report").count("No request sent"), 2)
        self.unit(CODEX, enabled=False, active=False)
        self.claude(usage=self.usage(self.now - 5, 9, at(17, 20)))
        self.assertTrue(self.quota().startswith("● Claude"))
        lines = self.quota("--report").splitlines()
        self.assertEqual(
            lines[0], "Claude    OK    · Reused reading from 5s ago · No request sent"
        )
        self.assertEqual(lines[1], "Codex     OFF   · Skipped")

    def test_one_service_fails(self):
        self.plan("codex", fail=1)
        output = self.quota()
        self.assertEqual(self.code, 1)
        self.assertTrue(output.startswith("Codex     ERROR · Refresh failed"), output)
        self.assertIn("Keeping last known quota", output)
        self.assertIn("▲ Codex    Enabled    Synced 3m ago · Stale", output)
        self.assertIn("● Claude", output)
        self.assertIn("89% left", output)

    def test_sending_hours(self):
        for moment, allowed in (
            (at(5, 59, 59), False),
            (at(6), True),
            (at(21, 10), True),
            (at(22, 59, 59), True),
            (at(23), False),
        ):
            self.assertEqual(self.m.is_open(moment), allowed, iso(moment))
        self.now = at(20)
        for reset, state in (
            (at(22, 59), "Waiting for reset"),
            (at(23), "Outside active hours"),
        ):
            self.claude(usage=self.usage(at(19, 59), 9, reset))
            self.assertTrue(self.next_line("claude").endswith(state), iso(reset))

    def next_line(self, name):
        lines = self.quota("--cached", name).splitlines()
        return next(line for line in lines if line.startswith("  Next"))

    def head(self, name):
        return self.quota("--cached", name).splitlines()[0]

    def test_whole_layout(self):
        self.history()
        self.assertEqual(self.quota("--cached"), EXPECTED)

    def test_alignment_with_other_widths(self):
        self.claude(armed=at(6, day=27), usage=self.usage(at(12, 38), 0, None))
        self.codex(active=False)
        self.history(0, 0)
        output = self.quota("--cached")
        rows = [x for x in output.splitlines() if x]
        self.assertEqual([len(x.splitlines()) for x in output.split("\n\n")], [5, 5, 1])
        self.assertEqual(len({x.index("Synced") for x in rows if "Synced" in x}), 1)
        self.assertEqual(len({x.index("resets") for x in rows if "resets" in x}), 1)
        states = ("Waiting", "Scheduler stopped", "Success")
        columns = {x.index(y) for x in rows for y in states if y in x}
        self.assertEqual(len(columns), 1)
        self.assertEqual(sum("(" in x for x in rows), 3)

    def test_claude_states(self):
        night, hold = at(23), {"at": at(12, 21), "status": "unconfirmed"}
        hold["hold_until"] = at(17, 21)
        weekly = self.usage(at(12, 38), 0, None, 100)
        none = self.usage(at(12, 38), 0, None)
        away = {"reason": "usage unavailable: x", "not_before": at(13, 9)}
        idle = "no active window; "
        cases = [
            ("Waiting for reset", {}),
            ("Waiting for reset", {"reason": "new window confirmed"}),
            ("Weekly exhausted", {"reason": "weekly limit reached", "usage": weekly}),
            (
                "Window unconfirmed",
                {"reason": idle + "request unconfirmed", "last_request": hold},
            ),
            (
                "Window unconfirmed",
                {"reason": "request unconfirmed; window not confirmed"},
            ),
            ("Retry pending", {"reason": idle + "backing off", "not_before": at(13)}),
            ("Retry pending", {"reason": "internal error: x", "not_before": at(13)}),
            # A failed reading: the longest block that the records still show.
            ("Window unconfirmed", away),
            ("Retry pending", away | {"usage": none}),
            ("Window unconfirmed", away | {"usage": none, "last_request": hold}),
            ("Weekly exhausted", away | {"usage": weekly}),
            ("Quota unavailable", away | {"usage": {}}),
            # The window ends at night, so the hours are what blocks the next request.
            ("Outside active hours", {"usage": self.usage(at(12, 38), 9, night)}),
            (
                "Requesting",
                {"service": True, "last_request": {"at": 1, "status": "started"}},
            ),
            ("Ready", {"service": True, "usage": self.usage(at(12), 9, at(12, 38))}),
            ("Scheduler stopped", {"armed": None, "daily": None}),
            ("Disabled", {"armed": None, "daily": False}),
            ("State unknown", {"reason": "something new"}),
        ]
        for expected, values in cases:
            with self.subTest(expected=expected, values=values):
                self.claude(**values)
                if "daily" in values:
                    enabled = values["daily"] is None
                    self.unit(DAILY, enabled=enabled, active=False)
                self.assertTrue(self.next_line("claude").endswith("   " + expected))

    def test_outside_hours_decision(self):
        self.now = at(23)
        self.claude(reason="no active window; outside sending hours")
        self.assertIn("Outside active hours", self.next_line("claude"))

    def test_codex_states(self):
        no_reading = {"last_success_at": None, "five_hour": {}, "weekly": {}}
        lost = {"decision": "quota_unavailable", "quota_error": "x", "error": "x"}
        lost["next_evaluation"] = iso(at(13, 11))
        full = {"used_percent": 100, "reset": iso(at(12, day=30))}
        cases = [
            ("Waiting for reset", {}),
            ("Waiting for reset", {"decision": "window_ending"}),
            ("Weekly exhausted", {"decision": "weekly_exhausted", "weekly": full}),
            ("Weekly reset", {"decision": "weekly_reset"}),
            ("Window unconfirmed", {"decision": "request_unconfirmed"}),
            ("State unknown", {"decision": "ambiguous_prior_window"}),
            ("Retry pending", {"decision": "request_backoff"}),
            ("Retry pending", lost),
            ("Weekly exhausted", lost | {"weekly": full}),
            ("Quota unavailable", lost | no_reading),
            ("Requesting", {"phase": "request", "decision": None}),
            ("Scheduler stopped", {"active": False}),
            ("Disabled", {"active": False, "enabled": False}),
            ("State unknown", {"decision": "something_new"}),
        ]
        for expected, values in cases:
            with self.subTest(expected=expected, values=values):
                self.codex(**values)
                self.assertTrue(self.next_line("codex").endswith("   " + expected))
        self.now = at(23)
        self.codex(decision="outside_active_hours")
        self.assertIn("Outside active hours", self.next_line("codex"))

    def test_deadline_is_only_reported(self):
        self.claude(next_at=at(15), armed=at(16))
        self.assertIn("Today 16:00:00", self.next_line("claude"))
        self.claude(next_at=at(15), armed=None)  # a lost timer: the daily one remains
        self.assertIn("Tomorrow 06:00:00", self.next_line("claude"))
        self.claude(next_at=at(15), armed=None, service=True)
        self.assertIn("Unavailable", self.next_line("claude"))
        self.codex(phase="evaluating", decision=None, next_evaluation=None)
        self.assertIn("Unavailable", self.next_line("codex"))
        self.codex(active=False)
        self.assertIn("Unavailable", self.next_line("codex"))

    def test_service_state(self):
        self.assertTrue(self.head("claude").startswith("● Claude   Enabled    Synced"))
        self.claude(armed=None)
        self.unit(DAILY, enabled=True, active=False)
        self.assertTrue(self.head("claude").startswith("✗ Claude   Enabled · Stopped"))
        self.unit(CLAUDE, enabled=False, active=True)  # evaluating
        self.assertTrue(self.head("claude").startswith("● Claude   Enabled  "))
        self.codex(active=False)
        self.assertTrue(self.head("codex").startswith("✗ Codex    Enabled · Stopped"))
        self.codex(active=False, enabled=False)
        self.assertTrue(self.head("codex").startswith("○ Codex    Disabled  "))
        self.codex(error="App Server timed out")
        self.assertTrue(self.head("codex").startswith("▲ Codex    Enabled  "))
        self.assertTrue(self.head("codex").endswith("ago · Stale"))

    def test_unreadable_status_keeps_five_lines(self):
        (self.root / "codex-status.json").write_text("garbage")
        output = self.quota("--cached")
        self.assertEqual(self.code, 1)
        self.assertIn("✗ Codex    Error", output)
        self.assertEqual([len(x.splitlines()) for x in output.split("\n\n")], [5, 5, 1])

    def test_stale(self):
        cases = [
            # (now, read at, session reset, stale)
            (at(14, 37), at(12, 38), at(17, 20), False),
            (at(14, 39), at(12, 38), at(17, 20), True),
            (at(17, 21), at(17), at(17, 20), False),  # the evaluation may still run
            (at(17, 27), at(17), at(17, 20), True),
            (at(23), at(20, 35), at(1, day=27), False),
            (at(5, 59, day=27), at(20, 35), at(1, day=27), False),
            (at(6, 5, day=27), at(20, 35), at(1, day=27), False),
            (at(6, 7, day=27), at(20, 35), at(1, day=27), True),
            (at(7, 59, day=27), at(20, 35), None, False),
            (at(8, 1, day=27), at(20, 35), None, True),
        ]
        for now, read_at, reset, stale in cases:
            with self.subTest(now=iso(now), reset=iso(reset)):
                self.now = now
                self.claude(usage=self.usage(read_at, 9, reset))
                self.assertEqual("Stale" in self.head("claude"), stale)

    def refresh_claude(self, **after):
        """Run a refresh whose evaluation records the given state."""
        state = {"evaluated_at": self.now, "usage": self.usage(self.now, 9, at(17, 20))}
        self.plan("claude", state=state | after)
        output = (
            self.quota("refresh", "claude", "--report").split("\n\n")[0].splitlines()
        )
        return [output[0], *(x.strip() for x in output[1:])]

    def test_claude_refresh(self):
        same = "Claude    OK    · Schedule unchanged · "
        self.assertEqual(self.refresh_claude(), [same + "No request sent"])
        self.assertEqual(self.code, 0)
        tokens = {"input_tokens": 2, "output_tokens": 4}
        tokens |= {"cache_creation_input_tokens": 640, "cache_read_input_tokens": 0}
        request = {"at": self.now, "status": "unconfirmed", "tokens": tokens}
        self.claude()  # an older reading again, so this one is queried
        self.assertEqual(
            self.refresh_claude(last_request=request),
            [
                same + "Request succeeded",
                "Tokens: 646 (2 input / 640 cache write / 4 output)",
            ],
        )
        self.claude()
        failed = self.refresh_claude(last_request={"at": self.now, "status": "failed"})
        self.assertEqual(failed, [same + "Request failed"])
        for unproven in (
            {"evaluated_at": at(12)},  # another evaluation held the lock
            {"last_request": {"at": self.now, "status": "started"}},
            {"last_request": {"at": at(12, 30), "status": "confirmed"}},
        ):
            with self.subTest(unproven=unproven):
                self.claude()
                output = self.refresh_claude(**unproven)
                self.assertEqual(output, [same + "Request status unknown"])

    def test_claude_reset_detected(self):
        self.claude(usage=self.usage(at(12), 9, at(12, 30)))
        self.assertIn("Reset detected (5-hour) ·", self.refresh_claude()[0])
        self.claude(usage=self.usage(at(12), 9, at(12, 30)))
        gone = self.usage(self.now, 0, None)
        self.assertIn("Reset detected (5-hour) ·", self.refresh_claude(usage=gone)[0])
        unsupported = [
            self.usage(at(12), 9, None),  # no earlier reset known
            self.usage(at(12), 9, at(17, 20)),  # the same window
        ]
        for before in unsupported:
            self.claude(usage=before)
            self.assertNotIn("Reset detected", self.refresh_claude()[0])
        # Gone, or replaced, before its recorded time.
        for after in (gone, None):
            self.claude(usage=self.usage(at(12), 9, at(16)))
            output = self.refresh_claude(**({"usage": after} if after else {}))
            self.assertIn("Reset detected (5-hour) ·", output[0])
        self.claude(usage=self.usage(at(12), 9, at(12, 30)))
        stuck = self.usage(self.now, 9, at(12, 30))  # the old reset is still reported
        self.assertNotIn("Reset detected", self.refresh_claude(usage=stuck)[0])

    def refresh_codex(self, history=None, **reply):
        """Run a refresh that replies, and leaves this status and history behind."""
        self.codex()
        self.history()
        saved = self.root / "codex-status.json"
        before = saved.read_text()
        self.codex(**reply)
        saved.rename(self.root / "later.json")
        saved.write_text(before)
        self.codex_reply = json.loads((self.root / "later.json").read_text())
        move = {str(self.root / "later.json"): str(saved)}
        if history:
            path = self.root / "home/.cache/codex-ping-tests/adaptive-state.json"
            old = path.read_text()
            self.history(*history)
            path.rename(self.root / "later-history.json")
            path.write_text(old)
            move[str(self.root / "later-history.json")] = str(path)
        value = self.codex_reply | {"move": move}
        (self.root / "codex-refresh.json").write_text(json.dumps(value))
        output = (
            self.quota("refresh", "codex", "--report").split("\n\n")[0].splitlines()
        )
        return [output[0], *(x.strip() for x in output[1:])]

    def test_codex_refresh(self):
        self.assertEqual(
            self.refresh_codex(last_success_at=iso(self.now)),
            ["Codex     OK    · Schedule unchanged · No request sent"],
        )
        lost = {"decision": "quota_unavailable", "next_evaluation": iso(at(13, 11))}
        lost |= {"quota_error": "App Server timed out", "error": "App Server timed out"}
        self.assertEqual(
            self.refresh_codex(**lost),
            [
                "Codex     ERROR · Quota query timed out",
                "Keeping last known quota",
                "Next: Today 13:09:10 → Today 13:11:00  Retry pending",
            ],
        )
        self.assertEqual(self.code, 1)

    def test_codex_refresh_that_sends(self):
        log = self.root / "home/.cache/codex-ping-tests/adaptive-20261226_123901.jsonl"
        log.parent.mkdir(parents=True)
        tokens = {"total": 673, "input": 668, "output": 5, "reasoning": 0}
        tokens["cache"] = {"read": 0, "write": 0}
        event = {"type": "step_finish", "part": {"tokens": tokens}}
        log.write_text("noise\n" + json.dumps(event) + "\n")
        sent = (self.now + 1, self.now + 9)
        output = self.refresh_codex(
            sent,
            event="request_succeeded",
            next_evaluation=iso(at(17, 39, 40)),
            last_success_at=iso(self.now),
        )
        self.assertEqual(output[0], "Codex     OK    · Request succeeded")
        self.assertEqual(output[1], "Tokens: 673 (668 input / 5 output)")
        self.assertIn("Today 13:09:10 → Today 17:39:40", output[2])
        for history, event in (
            ((self.now + 1, at(8)), "request_possibly_accepted"),
            (None, "request_succeeded"),  # the runner recorded nothing
            (sent, "refresh"),  # another evaluation sent it
        ):
            with self.subTest(event=event):
                output = self.refresh_codex(history, event=event)
                self.assertIn("Request status unknown", output[0])

    def test_codex_tokens_are_not_counted_twice(self):
        def step(total, fresh, output, read=0, write=0, reasoning=0):
            value = {"input": fresh, "output": output, "reasoning": reasoning}
            value["cache"] = {"read": read, "write": write}
            return self.m.codex_step(value | ({"total": total} if total else {}))

        def show(*arguments, **keywords):
            return self.m.show_tokens(step(*arguments, **keywords))

        separate = "673 (68 input / 600 cache read / 5 output)"
        self.assertEqual(show(673, 68, 5, read=600), separate)
        self.assertEqual(show(673, 668, 5, read=600), separate)  # input includes it
        self.assertEqual(show(None, 68, 5, read=600), separate)
        self.assertEqual(show(680, 668, 5, reasoning=7), "680 (668 input / 12 output)")
        self.assertEqual(show(673, 668, 5, reasoning=2), "673 (668 input / 5 output)")
        self.assertIsNone(step(999, 668, 5))
        self.assertEqual(self.m.show_tokens({}), "not reported")

    def test_color(self):
        class Terminal(io.StringIO):
            def isatty(self):
                return True

        def render(used):
            with contextlib.redirect_stdout(Terminal()):
                return self.m.show_left(used)

        os.environ.pop("NO_COLOR", None)
        os.environ["TERM"] = "xterm"
        self.addCleanup(os.environ.pop, "NO_COLOR", None)
        codes = {0: "32", 50: "32", 51: "33", 80: "33", 81: "31", 99: "31", 100: "1;31"}
        for used, code in codes.items():
            self.assertTrue(
                render(used).startswith(f"\x1b[{code}m{100 - used}% left\x1b")
            )
            visible = render(used).replace(f"\x1b[{code}m", "").replace("\x1b[0m", "")
            self.assertEqual(len(visible), 10)
        self.assertNotIn("\x1b", self.quota("--cached"))  # not a terminal
        for name, value in (("NO_COLOR", ""), ("TERM", "dumb")):
            saved = os.environ.get(name)
            os.environ[name] = value
            self.assertNotIn("\x1b", render(0))
            os.environ.pop(name)
            if saved:
                os.environ[name] = saved


# Display only adds to the shared fixtures; do not run the inherited tests twice.
for name in [x for x in vars(Tests) if x.startswith("test_")]:
    setattr(Display, name, None)

EXPECTED = """\
● Claude   Enabled    Synced 1m ago
  5-hour   91% left   resets Today 17:20:00   (4h 41m)
  Weekly   87% left   resets Jan 01 07:00:00  (5d 18h)
  Next     Today 17:20:30   Waiting for reset
  Last     Today 12:21:06   Success · Confirmed

● Codex    Enabled    Synced 3m ago
  5-hour   89% left   resets Today 13:08:40   (29m)
  Weekly   98% left   resets Jan 02 08:08:40  (6d 19h)
  Next     Today 13:09:10   Waiting for reset
  Last     Today 08:08:32   Success

Hourly refresh  Enabled    Next Today 13:35:00
"""


if __name__ == "__main__":
    unittest.main()
