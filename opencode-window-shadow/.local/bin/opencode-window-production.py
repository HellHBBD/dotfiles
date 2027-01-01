"""Production quota policy and serialized timerfd/refresh event loop."""

import errno
import fcntl
import json
import math
import os
import runpy
import select
import socket
import subprocess
import time
from datetime import datetime, timedelta, time as walltime
from pathlib import Path
from zoneinfo import ZoneInfo


BIN = Path(__file__).resolve().parent
QUOTA = runpy.run_path(str(BIN / "opencode-window-shadow"))
CACHE = QUOTA["CACHE"]
RUNTIME = Path(f"/run/user/{os.getuid()}/opencode-window-scheduler")
ADAPTIVE = Path.home() / ".cache/codex-ping-tests/adaptive-state.json"
SCHEDULER = "opencode-window-scheduler.service"
PING = "codex-window-ping.service"
OBSERVE = QUOTA["SERVICE"]
clock, elapsed, write = (QUOTA[k] for k in ("clock", "elapsed", "write_json"))
TZ = ZoneInfo("Asia/Taipei")
RETRY = 1800
BUFFER = QUOTA["BUFFER"]
WINDOW = 300 * 60
WEEK = 7 * 86400
PERMIT_TTL = 20
# An unused window whose reset is this close to a full one has not started.
PROVISIONAL = 60
# A saved time further ahead than this was written while the clock was wrong.
FUTURE = 60


def read(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def read_history():
    history = read(ADAPTIVE)
    for key in ("last_attempt", "last_success"):
        value = history.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise RuntimeError("Missing or invalid adaptive request history")
    return history


def fmt(epoch):
    return datetime.fromtimestamp(epoch, TZ).isoformat(timespec="seconds") if epoch else None


def active_due(epoch):
    local = datetime.fromtimestamp(epoch, TZ)
    start = datetime.combine(local.date(), walltime(6), TZ)
    end = start.replace(hour=23, minute=0)
    if local < start:
        return start.timestamp()
    if local >= end:
        return (start + timedelta(days=1)).timestamp()
    return epoch


def opening_after(epoch):
    opening = datetime.fromtimestamp(epoch, TZ).replace(hour=6, minute=0, second=0, microsecond=0)
    if opening.timestamp() <= epoch:
        opening += timedelta(days=1)
    return opening.timestamp()


def remaining(mark, now, seconds):
    if not mark:
        return 0
    if mark["boot"] == now["boot"] and mark["uptime"] <= now["uptime"]:
        age = now["uptime"] - mark["uptime"]
    else:
        age = max(0, now["at"] - mark["at"])
    return max(0, seconds - age)


def not_started(window, read_at, length=WINDOW):
    return window["used"] == 0 and abs(window["reset"] - read_at - length) <= PROVISIONAL


def weekly_window(week, read_at):
    """Return "started", "not_started" or "unknown"."""
    if not week:
        return "unknown"
    if not_started(week, read_at, WEEK):
        return "not_started"
    return "started" if week["reset"] > read_at else "unknown"


def weekly_start_due(state, weekly, at):
    """Record what a reading shows; return whether a request should start the week.

    A request that succeeded is not repeated for the same reset. Only a reading of
    the started window, or the end of that week, makes another one possible.
    """
    if weekly == "not_started":
        state["weekly_unstarted"] = True
    else:
        state.pop("weekly_unstarted", None)
    sent = state.get("weekly_sent", 0)
    if weekly == "started" or not at - WEEK < sent <= at + FUTURE:
        state.pop("weekly_sent", None)
    return weekly == "not_started" and "weekly_sent" not in state


def correlate(snapshot, history):
    start, end = history.get("last_attempt", 0), history.get("last_success", 0)
    origin = snapshot["five_hour"]["reset"] - WINDOW
    return 0 < start <= end <= snapshot["at"] and start - 5 <= origin <= end + 5


def attempt_times(state, history, now):
    """Return the last (attempt, success), 0 for a time that a wrong clock left ahead.

    A rejected attempt stays rejected when the real time catches up with it.
    """
    limit = now["at"] + FUTURE
    if state.get("attempt") and state["attempt"]["at"] > limit:
        del state["attempt"]
    sent, success = history.get("last_attempt", 0), history.get("last_success", 0)
    if sent > limit:
        state["ignored_attempt"] = sent
    if sent == state.get("ignored_attempt"):
        sent = 0
    else:
        state.pop("ignored_attempt", None)
    return sent, success if success <= limit else 0


def policy(state, history, record, now):
    """Return (decision, next evaluation, earliest request).

    A request is due unless a window is known to be active: an early reset must be
    noticed, and an unnecessary request is harmless. A weekly window that has not
    started needs one too, even while a five-hour window is active.
    """
    at = now["at"]
    sent, success = attempt_times(state, history, now)
    mark = state.get("attempt")
    if mark and mark["boot"] != now["boot"]:
        age = max(0, at - mark["at"])
        state["attempt"] = mark | {"boot": now["boot"], "uptime": now["uptime"] - age}
    for key in ("retry", "fence", "zero_since"):
        state.pop(key, None)  # holds that older versions saved
    wait = max(remaining(state.get("attempt"), now, RETRY),
               min(RETRY, max(0, sent + RETRY - at)) if sent else 0)

    weekly_check = weekly_kind = None

    def later(kind, target, earliest=None):
        if weekly_check and active_due(weekly_check) < active_due(max(target, at + 1)):
            kind, target, earliest = weekly_kind, weekly_check, active_due(weekly_check)
        return kind, min(active_due(max(target, at + 1)), opening_after(at)), earliest

    snap = record.get("last_success")
    age, stale = elapsed(snap, now) if snap else (None, True)
    readable = not (record.get("error") or stale or age >= PERMIT_TTL)
    blocked = state.get("weekly_block", 0)
    week = snap.get("weekly") if snap else None
    if readable and week:
        if week["used"] >= 100 and week["reset"] > at:
            state["weekly_block"] = blocked = week["reset"]
        elif blocked > at:
            blocked = 0  # the weekly limit was reset early
    if at < blocked:
        return later("weekly_exhausted", blocked + BUFFER)
    if blocked and at < blocked + BUFFER:
        return later("weekly_reset_buffer", blocked + BUFFER)
    state.pop("weekly_block", None)

    weekly = weekly_window(week, snap["at"]) if snap else "unknown"
    start_week = weekly_start_due(state, weekly if readable else "unknown", at)
    if start_week and wait:
        weekly_check = at + wait
        weekly_kind = "request_backoff" if success < sent else "weekly_reset"
    elif weekly == "started" and week["reset"] + BUFFER > at:
        weekly_check, weekly_kind = max(week["reset"] + BUFFER, at + wait), "weekly_reset"

    if readable:
        five = snap["five_hour"]
        reset = five["reset"]
        if reset > at and not not_started(five, snap["at"]):
            state["established"] = reset
            if start_week and not wait and active_due(at) == at:
                return "eligible", at, at
            return later("active", reset + BUFFER, active_due(reset + BUFFER))
        if reset <= at < reset + BUFFER:
            return later("window_ending", reset + BUFFER, active_due(reset + BUFFER))
        state.pop("established", None)  # not started, whatever was expected before
    else:
        end = state.get("established", 0)
        if end > at + WINDOW + FUTURE:  # no window ends that late: a wrong clock
            state.pop("established")
            end = 0
        if end and at < end + BUFFER:
            return later("quota_unavailable", end + BUFFER)
    if wait:
        # The reading right after a request cannot yet tell its window from none.
        if readable and success >= sent > 0 and 0 <= at - success <= PROVISIONAL:
            state["established"] = sent + WINDOW
            fallback = sent + WINDOW + BUFFER
            return later("request_unconfirmed", fallback, active_due(fallback))
        kind = "request_backoff" if readable else "quota_unavailable"
        return later(kind, at + wait, active_due(at + wait))
    if active_due(at) != at:
        return "outside_active_hours", active_due(at), active_due(at)
    return "eligible", at, at


def systemctl(*args, timeout=25):
    try:
        return subprocess.run(["systemctl", "--user", *args], timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        return 124


def observe():
    start = clock()
    rc = systemctl("start", OBSERVE)
    record = QUOTA["load"](CACHE)
    if rc or record.get("attempt", {}).get("at", 0) < start["at"]:
        record = record | {"error": "Quota observer failed or did not return a new result"}
    return record


def consume_permit(history, now):
    """Called with the runner's original adaptive.lock held."""
    permit_path = RUNTIME / "request.json"
    permit = read(permit_path)
    permit_path.unlink(missing_ok=True)
    if not permit:
        return False
    age, stale = elapsed(permit["issued"], now)
    return (not stale and age < PERMIT_TTL and active_due(now["at"]) == now["at"]
            and history == permit["history"])


def status():
    return read(RUNTIME / "status.json") or {"phase": "stopped", "next_evaluation": None}


def refresh():
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(195)  # May wait behind one already-running request.
        try:
            client.connect(str(RUNTIME / "refresh.sock"))
        except (FileNotFoundError, ConnectionRefusedError):
            # Never route through a scheduler start, including when disabled.
            if systemctl("is-active", "--quiet", SCHEDULER) == 0:
                raise RuntimeError("Scheduler is starting; retry refresh") from None
            return {"phase": "stopped", "next_evaluation": None,
                    "quota_error": observe().get("error")}
        with client.makefile("rb") as reply:
            line = reply.readline(8192)
        if not line:
            raise RuntimeError("Scheduler stopped before acknowledging refresh")
        return json.loads(line)


class Wakeup:
    def __init__(self, listener):
        self.listener = listener
        self.fd = os.timerfd_create(time.CLOCK_REALTIME, flags=os.TFD_NONBLOCK | os.TFD_CLOEXEC)

    def arm(self, deadline):
        os.timerfd_settime(self.fd, flags=os.TFD_TIMER_ABSTIME | os.TFD_TIMER_CANCEL_ON_SET,
                           initial=deadline, interval=0)

    def wait(self):
        ready, _, _ = select.select([self.fd, self.listener], [], [])
        if self.listener in ready:
            client, _ = self.listener.accept()
            client.settimeout(1)
            return "refresh", client
        try:
            os.read(self.fd, 8)
        except OSError as exc:
            if exc.errno != errno.ECANCELED:
                raise
            return "clock_change", None
        return "deadline", None


def run_request(state, history, persist, now, start=systemctl):
    # Save before exposing a permit. A crash cannot erase an uncertain attempt.
    state["attempt"] = now
    persist()
    path = RUNTIME / "request.json"
    write(path, {"issued": now, "history": history})
    try:
        rc = start("start", PING, timeout=150)
    finally:
        path.unlink(missing_ok=True)
    # The clock may have been corrected meanwhile; the uptime was not.
    done = clock()
    state["attempt"] = now | {"at": done["at"] - (done["uptime"] - now["uptime"])}
    after = read_history()
    if (rc == 0 and after["last_attempt"] != history["last_attempt"]
            and after["last_success"] >= after["last_attempt"]
            and after["last_success"] != history["last_success"]):
        # A request that only started the week leaves the five-hour window as it is.
        if state.get("established", 0) <= now["at"]:
            state["established"] = after["last_attempt"] + WINDOW
        if state.pop("weekly_unstarted", False):
            state["weekly_sent"] = after["last_attempt"]
        return "succeeded"
    return "possibly_accepted"


def serve():
    path = CACHE / "production.json"
    CACHE.mkdir(mode=0o700, exist_ok=True)
    with (CACHE / "scheduler.lock").open("a") as lock, socket.socket(socket.AF_UNIX) as listener:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sock = RUNTIME / "refresh.sock"
        sock.unlink(missing_ok=True)
        (RUNTIME / "request.json").unlink(missing_ok=True)
        listener.bind(str(sock))
        listener.listen(8)
        wake = Wakeup(listener)
        state = read(path)
        generation = 0
        event, client = "startup", None
        try:
            while True:
                generation += 1
                view = {"phase": "evaluating", "event": event, "generation": generation,
                        "next_evaluation": None, "earliest_inference": None}
                write(RUNTIME / "status.json", view)
                history = read_history()
                record = observe()
                now = clock()
                kind, due, earliest = policy(state, history, record, now)
                if kind == "eligible":
                    write(RUNTIME / "status.json", view | {"phase": "request"})
                    print(f"REQUEST: {fmt(now['at'])} eligible transition")
                    outcome = run_request(state, history, lambda: write(path, state), now)
                    write(path, state)
                    print(f"OUTCOME: {outcome}")
                    event = "request_" + outcome
                    continue
                write(path, state)
                wake.arm(due)
                wait = remaining(state.get("attempt"), now, RETRY)
                view |= {"phase": "waiting", "decision": kind, "next_evaluation": fmt(due),
                         "earliest_inference": fmt(earliest), "quota_error": record.get("error"),
                         "request_retry_not_before": fmt(now["at"] + wait) if wait else None}
                write(RUNTIME / "status.json", view)
                print(f"NEXT: {fmt(due)} ({kind}, {event})")
                if state.get("weekly_unstarted") and state.get("weekly_sent"):
                    print("WEEKLY: start not confirmed yet; not repeating the request"
                          f" sent at {fmt(state['weekly_sent'])}")
                if client:
                    with client:
                        try:
                            client.sendall(json.dumps(view).encode() + b"\n")
                        except OSError:
                            pass
                    client = None
                event, client = wake.wait()
        finally:
            if client:
                client.close()
            os.close(wake.fd)
