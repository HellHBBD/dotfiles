import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SHADOW = runpy.run_path(str(ROOT / "opencode-window-shadow/.local/bin/opencode-window-shadow"))
PRODUCTION = runpy.run_path(str(SHADOW["SCHEDULER"]))
ERROR = SHADOW["ObservationError"]
TZ = timezone(timedelta(hours=8))


def ts(hour, minute=0, second=0, day=17):
    return int(datetime(2026, 12, day, hour, minute, second, tzinfo=TZ).timestamp())


def clock(at=ts(17), uptime=1000, boot="a"):
    return {"at": at, "uptime": uptime, "boot": boot}


def response(reset=ts(20), short=51, week=8, weekly_reset=ts(15, day=24)):
    # Weekly deliberately first: order is not a contract.
    return {"rateLimitsByLimitId": {"codex": {
        "limitId": "codex", "planType": "plus",
        "primary": {"usedPercent": week, "windowDurationMins": 10080, "resetsAt": weekly_reset},
        "secondary": {"usedPercent": short, "windowDurationMins": 300, "resetsAt": reset},
    }}}


def decide(result, now=None, observed=None, retry=0):
    observed = observed or clock()
    current = observed | SHADOW["parse_limits"](result, observed["at"])
    return SHADOW["decide"]({"last_success": current}, now or observed,
                            lambda t: PRODUCTION["next_due"](t, {}), retry)


class DecisionTests(unittest.TestCase):
    def test_active_and_retry(self):
        self.assertEqual(decide(response())[:2], ("active", ts(20, 0, 30)))
        self.assertEqual(decide(response(), retry=ts(20, 30))[:2], ("active", ts(20, 30)))

    def test_expired_or_missed(self):
        self.assertEqual(decide(response(reset=ts(16)))[:2], ("ambiguous", None))
        self.assertEqual(decide(response(), now=clock(ts(21), 15400))[:2], ("ambiguous", None))
        self.assertEqual(decide(response(weekly_reset=ts(16)))[:2], ("ambiguous", None))

    def test_zero_with_future_reset(self):
        self.assertEqual(decide(response(short=0))[:2], ("ambiguous", None))

    def test_voucher_or_external_activity_replaces_snapshot(self):
        parse = SHADOW["parse_limits"]
        old = parse(response(reset=ts(19)), ts(17))
        latest = response(reset=ts(20, 58, 57), weekly_reset=ts(14, day=24))
        self.assertEqual(SHADOW["reset_changes"](old, parse(latest, ts(17))), ["five_hour", "weekly"])
        self.assertEqual(decide(latest)[:2], ("active", ts(20, 59, 27)))

    def test_weekly_exhausted_and_weekly_reset_before_short_reset(self):
        self.assertEqual(decide(response(short=0, week=100))[:2],
                         ("weekly_exhausted", ts(15, 0, 30, day=24)))
        self.assertEqual(decide(response(week=100, weekly_reset=ts(19)))[:2],
                         ("weekly_exhausted", ts(20, 0, 30)))
        self.assertEqual(decide(response(week=100, weekly_reset=ts(16)))[:2], ("ambiguous", None))

    def test_before_active_hours_and_exclusive_end(self):
        observed = clock(ts(4))
        self.assertEqual(decide(response(reset=ts(5), weekly_reset=ts(3, day=24)),
                                observed=observed)[:2], ("active", ts(6)))
        late = clock(ts(20))
        self.assertEqual(decide(response(reset=ts(22, 59, 29)), observed=late)[:2], ("active", ts(22, 59, 59)))
        for reset in (ts(22, 59, 30), ts(23), ts(23, 40)):
            self.assertEqual(decide(response(reset=reset), observed=late)[:2], ("active", ts(6, day=18)))

    def test_scheduler_sending_hours(self):
        for at in (ts(6), ts(21, 10), ts(22, 59, 59)):
            self.assertEqual(PRODUCTION["next_due"](at, {}), at)
        self.assertEqual(PRODUCTION["next_due"](ts(5, 59, 59), {}), ts(6))
        self.assertEqual(PRODUCTION["next_due"](ts(23), {}), ts(6, day=18))

    def test_reboot_and_forward_backward_clock_changes(self):
        self.assertEqual(decide(response(), now=clock(boot="b"))[:2], ("unavailable", None))
        self.assertEqual(decide(response(), observed=clock(boot="b"))[:2], ("active", ts(20, 0, 30)))
        for now in (clock(ts(18), 1001), clock(ts(16), 1001)):
            decision, proposal, rationale = decide(response(), now=now)
            self.assertEqual((decision, proposal), ("unavailable", None))
            self.assertIn("Clock changed", rationale)


class ParserTests(unittest.TestCase):
    def test_supported_forms_and_disagreement(self):
        result = response()
        result["rateLimits"] = response()["rateLimitsByLimitId"]["codex"]
        parser = SHADOW["parse_limits"]
        self.assertEqual(parser(result, ts(17)), parser({"rateLimits": result["rateLimits"]}, ts(17)))
        result["rateLimits"]["secondary"]["usedPercent"] = 0
        with self.assertRaisesRegex(ERROR, "disagree"):
            parser(result, ts(17))

    def test_missing_or_malformed_fields(self):
        for key, value in [("resetsAt", None), ("resetsAt", ts(20) * 1000),
                           ("usedPercent", True), ("usedPercent", 101), ("usedPercent", float("nan")),
                           ("windowDurationMins", 10080), ("windowDurationMins", "300")]:
            with self.subTest(key=key, value=value), self.assertRaises(ERROR):
                result = response()
                result["rateLimitsByLimitId"]["codex"]["secondary"][key] = value
                SHADOW["parse_limits"](result, ts(17))
        with self.assertRaises(ERROR):
            SHADOW["parse_limits"]({}, ts(17))

    def test_unexpected_bucket_and_plan(self):
        for update in ({"planType": "pro"}, {"limitId": "other"}):
            with self.subTest(update=update), self.assertRaises(ERROR):
                result = response()
                result["rateLimitsByLimitId"]["codex"].update(update)
                SHADOW["parse_limits"](result, ts(17))
        for keys in ({"other"}, {"codex", "other"}):
            with self.subTest(keys=keys), self.assertRaises(ERROR):
                SHADOW["parse_limits"]({"rateLimitsByLimitId": dict.fromkeys(keys)}, ts(17))


SERVER = """
import json, os, sys
def read(method):
    item = json.loads(input())
    assert item['method'] == method
    return item
def reply(item, result):
    print(json.dumps({'id': item['id'], 'result': result}), flush=True)
assert not any(k in os.environ for k in ('OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENCODE_API_KEY'))
msg = read('initialize')
print('{"method":"test/notification"}', flush=True)
reply(msg, {})
assert 'id' not in read('initialized')
msg = read('account/read')
assert msg['params'] == {'refreshToken': False}
reply(msg, {'account': {'type': sys.argv[1], 'planType': 'plus'}})
if sys.argv[1] != 'chatgpt':
    # No quota RPC should be sent under a different authentication mode.
    if sys.stdin.readline():
        print('unexpected method', flush=True)
    sys.exit()
msg = read('account/rateLimits/read')
reply(msg, json.loads(sys.argv[2]))
assert not sys.stdin.readline()
"""


class TransportTests(unittest.TestCase):
    def test_protocol_and_auth(self):
        with patch.dict(os.environ, dict.fromkeys(("OPENAI_API_KEY", "CODEX_API_KEY", "OPENCODE_API_KEY"), "fake")):
            cmd = (sys.executable, "-Bc", SERVER)
            self.assertEqual(SHADOW["query"](cmd + ("chatgpt", json.dumps(response())), 2), response())
            with self.assertRaisesRegex(ERROR, "ChatGPT Plus"):
                SHADOW["query"](cmd + ("apiKey", "{}"), 2)

    def test_timeout_and_bad_responses(self):
        for program, message, timeout in [
            ("import time; time.sleep(30)", "timed out", 0.2),
            ("raise SystemExit(7)", "closed before replying", 2),
            ("print('{bad')", "Invalid App Server JSON", 2),
            ("print('{\"id\":true,\"result\":{}}')", "invalid response", 2),
            ("print('{\"id\":1,\"error\":{\"message\":\"SECRET\"}}')", "RPC failed", 2),
            ("print('x' * 70000)", "exceeded limit", 2),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ERROR, message) as err:
                SHADOW["query"]((sys.executable, "-Bc", program), timeout)
            self.assertNotIn("SECRET", str(err.exception))


class IsolationTests(unittest.TestCase):
    def test_success_then_failure_preserves_fixture_production_state(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode", prefix="window-shadow-test-") as tmp:
            directory = Path(tmp)
            state = directory / "adaptive-state.json"
            local_state = {"last_success": ts(16, 1, 25), "last_attempt": ts(16, 1, 19)}
            original = json.dumps(local_state).encode()
            state.write_bytes(original)
            mtime = state.stat().st_mtime_ns
            prod = PRODUCTION | {"read_state": lambda: json.loads(state.read_bytes())}
            observe = SHADOW["observe"]
            with patch.object(runpy, "run_path", return_value=prod):
                good = observe(directory, response, clock)
                self.assertEqual(good["proposed_next"], "2026-12-17T20:00:30+08:00")
                def failure():
                    raise ERROR("App Server timed out")
                bad = observe(directory, failure, lambda: clock(ts(17, 1), 1060))
                self.assertEqual(bad["production_next"], good["production_next"])
                self.assertEqual(bad["production_next"], "2026-12-17T21:01:55+08:00")
                self.assertEqual(bad["last_success_age_seconds"], 60)
                self.assertEqual((bad["decision"], bad["proposed_next"]), ("unavailable", None))
            self.assertEqual(state.read_bytes(), original)
            self.assertEqual(state.stat().st_mtime_ns, mtime)

    def test_original_production_self_test(self):
        out = subprocess.check_output([sys.executable, "-B", str(SHADOW["SCHEDULER"]), "--self-test"],
                                      timeout=5, text=True)
        self.assertIn("PASS: All 5", out)


if __name__ == "__main__":
    unittest.main()
