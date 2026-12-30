#!/usr/bin/env python3
"""Unified per-monitor brightness control for Hyprland keybinds and SwayNC.

Supports internal panels via brightnessctl and external DDC/CI monitors via
ddcutil without hardcoding monitor models, connectors, or I2C bus numbers.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

INTERNAL_CONNECTOR_RE = re.compile(r"^(eDP|LVDS|DSI)(-\d+)?$")
DRM_CONNECTOR_RE = re.compile(r"^card\d+-(.+)$")
BUS_RE = re.compile(r"/dev/i2c-(\d+)")
VCP_BRIEF_RE = re.compile(r"^VCP\s+10\s+C\s+(\d+)\s+(\d+)\s*$", re.IGNORECASE)

BACKLIGHT_ROOT = Path("/sys/class/backlight")
DRM_ROOT = Path("/sys/class/drm")
DDC_TIMEOUT = 5.0
HYPR_TIMEOUT = 2.0
NOTIFY_COOLDOWN = 5.0


def runtime_dir() -> Path:
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        path = Path(xdg) / "display-brightness"
    else:
        path = Path(tempfile.gettempdir()) / f"display-brightness-{os.getuid()}"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def target_path() -> Path:
    return runtime_dir() / "target.json"


def hw_lock_path() -> Path:
    return runtime_dir() / "hw.lock"


def adjust_lock_path() -> Path:
    return runtime_dir() / "adjust.lock"


def adjust_worker_lock_path() -> Path:
    return runtime_dir() / "adjust-worker.lock"


def adjust_state_path() -> Path:
    return runtime_dir() / "adjust.json"


def notify_stamp_path() -> Path:
    return runtime_dir() / "notify.stamp"


def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def run_cmd(cmd: list[str], timeout: float = DDC_TIMEOUT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def notify_error(message: str) -> None:
    stamp_file = notify_stamp_path()
    now = time.monotonic()
    try:
        last = float(stamp_file.read_text(encoding="utf-8").strip())
        if 0 <= now - last < NOTIFY_COOLDOWN:
            return
    except (OSError, ValueError):
        pass
    try:
        stamp_file.write_text(f"{now:.3f}\n", encoding="utf-8")
    except OSError:
        pass
    try:
        run_cmd(
            [
                "notify-send",
                "-a",
                "display-brightness",
                "-i",
                "display-brightness-symbolic",
                "-t",
                "3000",
                "無法調整螢幕亮度",
                message,
            ],
            timeout=2.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def show_osd(monitor_name: str | None, percent: int) -> None:
    cmd = [
        "swayosd-client",
        "--custom-icon",
        "display-brightness-symbolic",
        "--custom-progress",
        f"{percent / 100.0:.2f}",
        "--custom-progress-text",
        f"{percent}%",
    ]
    if monitor_name:
        cmd.extend(["--monitor", monitor_name])
    try:
        run_cmd(cmd, timeout=2.0)
    except (OSError, subprocess.TimeoutExpired):
        pass


def get_monitors() -> list[dict[str, Any]]:
    try:
        res = run_cmd(["hyprctl", "-j", "monitors"], timeout=HYPR_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"無法查詢 Hyprland 螢幕資訊：{exc}") from exc
    if res.returncode != 0:
        raise RuntimeError("hyprctl -j monitors 執行失敗")
    try:
        data = json.loads(res.stdout)
    except ValueError as exc:
        raise RuntimeError("Hyprland 螢幕資訊格式無效") from exc
    if not isinstance(data, list):
        raise RuntimeError("Hyprland 螢幕資訊格式無效")
    return [m for m in data if isinstance(m, dict) and not m.get("disabled", False)]


def get_focused_monitor(monitors: list[dict[str, Any]]) -> dict[str, Any] | None:
    for mon in monitors:
        if mon.get("focused"):
            return mon
    if len(monitors) == 1:
        return monitors[0]
    return None


def norm(value: Any) -> str:
    return str(value or "").strip().casefold()


def is_internal_connector(name: str) -> bool:
    return bool(INTERNAL_CONNECTOR_RE.fullmatch(name))


def resolve_backlight(monitor: dict[str, Any], backlight_root: Path = BACKLIGHT_ROOT) -> dict[str, Any]:
    name = str(monitor.get("name") or "")
    try:
        entries = sorted(p for p in backlight_root.iterdir() if p.is_dir())
    except OSError:
        entries = []
    if not entries:
        return {"backend": "unavailable", "reason": f"螢幕 {name} 找不到內建背光裝置"}
    if len(entries) == 1:
        return {"backend": "backlight", "device": entries[0].name}

    matches: list[Path] = []
    needle = f"-{name}"
    for entry in entries:
        try:
            resolved = str((entry / "device").resolve())
        except OSError:
            continue
        parts = Path(resolved).parts
        if any(part.endswith(needle) and DRM_CONNECTOR_RE.fullmatch(part) for part in parts):
            matches.append(entry)
    if len(matches) == 1:
        return {"backend": "backlight", "device": matches[0].name}
    return {"backend": "unavailable", "reason": f"有多個背光裝置，無法確定 {name} 對應的裝置"}


def parse_ddc_detect(text: str) -> list[dict[str, Any]]:
    displays: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def flush() -> None:
        if current and current.get("bus") is not None:
            displays.append(current)

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.match(r"^Display\s+\d+\b", line):
            flush()
            current = {
                "bus": None,
                "drm_connector": "",
                "mfg": "",
                "model": "",
                "serial": "",
                "edid_id": "",
            }
            continue
        if current is None:
            continue
        if line.startswith("I2C bus:"):
            match = BUS_RE.search(line)
            if match:
                current["bus"] = int(match.group(1))
        elif line.startswith("DRM connector:") or line.startswith("DRM_connector:"):
            current["drm_connector"] = line.split(":", 1)[1].strip()
        elif line.startswith("Monitor:"):
            value = line.split(":", 1)[1].strip()
            current["edid_id"] = value
            parts = value.split(":", 2)
            if len(parts) == 3:
                current["mfg"], current["model"], current["serial"] = (p.strip() for p in parts)
        elif line.startswith("Mfg id:"):
            current["mfg"] = line.split(":", 1)[1].strip().split()[0]
        elif line.startswith("Model:"):
            current["model"] = line.split(":", 1)[1].strip()
        elif line.startswith("Serial number:"):
            current["serial"] = line.split(":", 1)[1].strip()

    flush()
    return displays


def ddc_detect() -> tuple[list[dict[str, Any]], str | None]:
    try:
        res = run_cmd(["ddcutil", "--brief", "detect"], timeout=DDC_TIMEOUT)
    except FileNotFoundError:
        return [], "未安裝 ddcutil"
    except (OSError, subprocess.TimeoutExpired):
        return [], "ddcutil 偵測逾時或無法執行"
    if res.returncode != 0:
        return [], "ddcutil 偵測失敗（請確認 DDC/CI 與 /dev/i2c 權限）"
    return parse_ddc_detect(res.stdout), None


def edid_sha256(drm_connector: str, drm_root: Path = DRM_ROOT) -> str | None:
    if not drm_connector:
        return None
    edid_file = drm_root / drm_connector / "edid"
    try:
        raw = edid_file.read_bytes()
    except OSError:
        return None
    if not raw:
        return None
    return hashlib.sha256(raw).hexdigest()


def drm_status(drm_connector: str, drm_root: Path = DRM_ROOT) -> str | None:
    if not drm_connector:
        return None
    try:
        return (drm_root / drm_connector / "status").read_text(encoding="utf-8").strip()
    except OSError:
        return None


def match_ddc_display(monitor: dict[str, Any], displays: list[dict[str, Any]]) -> dict[str, Any]:
    name = str(monitor.get("name") or "")
    mon_model = norm(monitor.get("model"))
    mon_serial = norm(monitor.get("serial"))

    conn_matches = []
    for disp in displays:
        drm = str(disp.get("drm_connector") or "")
        m = DRM_CONNECTOR_RE.fullmatch(drm)
        if m and m.group(1) == name:
            conn_matches.append(disp)

    if len(conn_matches) > 1:
        return {"backend": "unavailable", "reason": f"偵測到多筆 {name} 的 DDC/CI 裝置，無法確定目標"}

    if len(conn_matches) == 1:
        disp = conn_matches[0]
        d_model = norm(disp.get("model"))
        d_serial = norm(disp.get("serial"))
        if mon_model and d_model and mon_model != d_model:
            return {"backend": "unavailable", "reason": f"螢幕 {name} 的型號與 DDC/CI 偵測結果不一致"}
        if mon_serial and d_serial and mon_serial != d_serial:
            return {"backend": "unavailable", "reason": f"螢幕 {name} 的序號與 DDC/CI 偵測結果不一致"}
        edid_id = disp.get("edid_id") or f"{disp.get('mfg', '')}:{disp.get('model', '')}:{disp.get('serial', '')}"
        return {
            "backend": "ddc",
            "bus": disp["bus"],
            "drm_connector": disp.get("drm_connector", ""),
            "edid_id": edid_id,
            "edid_sha256": edid_sha256(disp.get("drm_connector", "")),
        }

    # Fallback when DRM connector metadata is absent: match by exact non-empty serial (+ model if known).
    if mon_serial:
        serial_matches = []
        for disp in displays:
            d_serial = norm(disp.get("serial"))
            d_model = norm(disp.get("model"))
            if d_serial == mon_serial and (not mon_model or not d_model or d_model == mon_model):
                serial_matches.append(disp)
        if len(serial_matches) == 1:
            disp = serial_matches[0]
            edid_id = disp.get("edid_id") or f"{disp.get('mfg', '')}:{disp.get('model', '')}:{disp.get('serial', '')}"
            return {
                "backend": "ddc",
                "bus": disp["bus"],
                "drm_connector": disp.get("drm_connector", ""),
                "edid_id": edid_id,
                "edid_sha256": edid_sha256(disp.get("drm_connector", "")),
            }
        if len(serial_matches) > 1:
            return {"backend": "unavailable", "reason": f"多台螢幕符合 {name} 的序號，無法安全寫入"}

    return {"backend": "unavailable", "reason": f"螢幕 {name} 未支援 DDC/CI 或無法確定對應顯示器"}


def resolve_target(monitor: dict[str, Any]) -> dict[str, Any]:
    base = {
        "monitor": str(monitor.get("name") or ""),
        "description": str(monitor.get("description") or ""),
        "make": str(monitor.get("make") or ""),
        "model": str(monitor.get("model") or ""),
        "serial": str(monitor.get("serial") or ""),
        "timestamp": time.time(),
    }
    if is_internal_connector(base["monitor"]):
        resolved = resolve_backlight(monitor)
        return base | resolved

    displays, err = ddc_detect()
    if err:
        return base | {"backend": "unavailable", "reason": err}
    return base | match_ddc_display(monitor, displays)


def parse_vcp_brief(text: str) -> tuple[int, int] | None:
    for raw_line in text.splitlines():
        m = VCP_BRIEF_RE.match(raw_line.strip())
        if m:
            cur, maximum = int(m.group(1)), int(m.group(2))
            if maximum > 0:
                return cur, maximum
    return None


def read_brightness(target: dict[str, Any], backlight_root: Path = BACKLIGHT_ROOT) -> tuple[int | None, int | None, str | None]:
    backend = target.get("backend")
    if backend == "backlight":
        device = str(target.get("device") or "")
        dev_dir = backlight_root / device
        try:
            cur = int((dev_dir / "brightness").read_text(encoding="utf-8").strip())
            maximum = int((dev_dir / "max_brightness").read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None, None, f"無法讀取背光裝置 {device}"
        if maximum <= 0:
            return None, None, f"背光裝置 {device} 的最大值無效"
        pct = max(0, min(100, round(cur * 100 / maximum)))
        return pct, maximum, None

    if backend == "ddc":
        bus = target.get("bus")
        if not isinstance(bus, int):
            return None, None, "DDC/CI 匯流排資訊無效"
        try:
            res = run_cmd(["ddcutil", "--bus", str(bus), "--brief", "getvcp", "10"], timeout=DDC_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            return None, None, "讀取 DDC/CI 亮度逾時或失敗"
        if res.returncode != 0:
            return None, None, "無法透過 DDC/CI 讀取目前亮度"
        parsed = parse_vcp_brief(res.stdout)
        if not parsed:
            return None, None, "DDC/CI 亮度回應格式無效"
        cur, maximum = parsed
        pct = max(0, min(100, round(cur * 100 / maximum)))
        return pct, maximum, None

    return None, None, str(target.get("reason") or "此螢幕無法調整硬體亮度")


def write_brightness(target: dict[str, Any], percent: int, max_value: int | None = None) -> str | None:
    pct = max(0, min(100, int(percent)))
    backend = target.get("backend")
    if backend == "backlight":
        # 0% can switch an internal panel's backlight off entirely.
        pct = max(1, pct)
        device = str(target.get("device") or "")
        try:
            res = run_cmd(
                ["brightnessctl", "--device", device, "--quiet", "set", f"{pct}%"],
                timeout=DDC_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return f"調整背光裝置 {device} 失敗"
        return None if res.returncode == 0 else f"brightnessctl 設定失敗（{device}）"

    if backend == "ddc":
        bus = target.get("bus")
        if not isinstance(bus, int):
            return "DDC/CI 匯流排資訊無效"
        maximum = max_value if isinstance(max_value, int) and max_value > 0 else 100
        raw = max(0, min(maximum, round(pct * maximum / 100)))
        try:
            res = run_cmd(
                ["ddcutil", "--bus", str(bus), "setvcp", "10", str(raw)],
                timeout=DDC_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return "寫入 DDC/CI 亮度逾時或失敗"
        return None if res.returncode == 0 else "ddcutil 設定亮度失敗"

    return str(target.get("reason") or "此螢幕無法調整硬體亮度")


def validate_locked_target(pinned: dict[str, Any], monitors: list[dict[str, Any]]) -> str | None:
    if pinned.get("backend") not in ("backlight", "ddc"):
        return str(pinned.get("reason") or "目前面板目標螢幕無法調整亮度")

    name = str(pinned.get("monitor") or "")
    matches = [m for m in monitors if str(m.get("name") or "") == name]
    if len(matches) != 1:
        return f"原目標螢幕 {name} 已中斷連線，請重新開啟通知中心"
    mon = matches[0]
    if norm(mon.get("model")) != norm(pinned.get("model")) or norm(mon.get("serial")) != norm(pinned.get("serial")):
        return f"螢幕 {name} 已更換，請重新開啟通知中心"

    if pinned["backend"] == "backlight":
        device = str(pinned.get("device") or "")
        if not device or not (BACKLIGHT_ROOT / device).is_dir():
            return f"背光裝置 {device} 已不可用"
        return None

    drm = str(pinned.get("drm_connector") or "")
    pinned_hash = pinned.get("edid_sha256")
    if drm:
        st = drm_status(drm)
        if st is not None and st != "connected":
            return f"螢幕 {name} 已中斷連線，請重新開啟通知中心"
        if pinned_hash:
            current_hash = edid_sha256(drm)
            if current_hash != pinned_hash:
                return f"螢幕 {name} 的識別資料已變更，請重新開啟通知中心"
            return None

    # Fallback validation when EDID hash is unavailable.
    displays, err = ddc_detect()
    if err:
        return err
    current = match_ddc_display(mon, displays)
    if current.get("backend") != "ddc" or current.get("bus") != pinned.get("bus") or current.get("edid_id") != pinned.get("edid_id"):
        return f"螢幕 {name} 對應的 DDC/CI 裝置已變更，請重新開啟通知中心"
    return None


def parse_percent(raw: str) -> int:
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("亮度數值無效") from exc
    if not math.isfinite(value):
        raise ValueError("亮度數值無效")
    return max(0, min(100, int(round(value))))


def parse_delta(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("亮度調整幅度無效") from exc
    if value == 0 or abs(value) > 100:
        raise ValueError("亮度調整幅度無效")
    return value


def cmd_get(lock: bool) -> int:
    try:
        monitors = get_monitors()
    except RuntimeError as exc:
        if lock:
            write_json_atomic(target_path(), {"backend": "unavailable", "reason": str(exc), "timestamp": time.time()})
        print("nan")
        return 1

    focused = get_focused_monitor(monitors)
    if not focused:
        reason = "找不到目前聚焦的螢幕"
        if lock:
            write_json_atomic(target_path(), {"backend": "unavailable", "reason": reason, "timestamp": time.time()})
        print("nan")
        return 1

    with hw_lock_path().open("a+") as hw_lock:
        fcntl.flock(hw_lock, fcntl.LOCK_EX)
        target = resolve_target(focused)
        if target.get("backend") == "unavailable":
            if lock:
                write_json_atomic(target_path(), target)
            print("nan")
            return 1

        pct, max_value, err = read_brightness(target)
        if err is not None or pct is None:
            if lock:
                target = target | {"backend": "unavailable", "reason": err or "無法讀取目前亮度"}
                write_json_atomic(target_path(), target)
            print("nan")
            return 1

        if lock:
            target = target | {"max_value": max_value, "last_value": pct}
            write_json_atomic(target_path(), target)
        print(pct)
        return 0


def cmd_set(raw_value: str, locked: bool, osd: bool) -> int:
    try:
        pct = parse_percent(raw_value)
    except ValueError as exc:
        notify_error(str(exc))
        return 1

    try:
        monitors = get_monitors()
    except RuntimeError as exc:
        notify_error(str(exc))
        return 1

    with hw_lock_path().open("a+") as hw_lock:
        fcntl.flock(hw_lock, fcntl.LOCK_EX)
        if locked:
            pinned = read_json(target_path())
            if not pinned:
                notify_error("尚未鎖定目標螢幕，請重新開啟通知中心")
                return 1
            reason = validate_locked_target(pinned, monitors)
            if reason:
                notify_error(reason)
                return 1
            target = pinned
            max_value = pinned.get("max_value")
        else:
            focused = get_focused_monitor(monitors)
            if not focused:
                notify_error("找不到目前聚焦的螢幕")
                return 1
            target = resolve_target(focused)
            if target.get("backend") == "unavailable":
                notify_error(str(target.get("reason") or "此螢幕無法調整亮度"))
                return 1
            if target["backend"] == "ddc":
                _, max_value, err = read_brightness(target)
                if err:
                    notify_error(err)
                    return 1
            else:
                max_value = None

        err = write_brightness(target, pct, max_value if isinstance(max_value, int) else None)
        if err:
            notify_error(err)
            return 1

        if locked:
            pinned_update = target | {"last_value": pct, "timestamp": time.time()}
            write_json_atomic(target_path(), pinned_update)
        if osd:
            show_osd(target.get("monitor"), pct)
        return 0


def cmd_adjust(raw_delta: str) -> int:
    try:
        delta = parse_delta(raw_delta)
    except ValueError as exc:
        notify_error(str(exc))
        return 1

    try:
        monitors = get_monitors()
    except RuntimeError as exc:
        notify_error(str(exc))
        return 1

    focused = get_focused_monitor(monitors)
    if not focused:
        notify_error("找不到目前聚焦的螢幕")
        return 1
    monitor_name = str(focused.get("name") or "")

    state_file = adjust_state_path()
    # Acquire adjust.lock first to serialize enqueue + worker handoff with zero lost deltas.
    worker_lock = adjust_worker_lock_path().open("a+")
    with adjust_lock_path().open("a+") as adj_lock:
        fcntl.flock(adj_lock, fcntl.LOCK_EX)
        state = read_json(state_file) or {}
        if state.get("monitor") == monitor_name and time.monotonic() - float(state.get("ts", 0)) < 2.0:
            pending = int(state.get("delta", 0)) + delta
        else:
            pending = delta
        write_json_atomic(state_file, {"monitor": monitor_name, "delta": pending, "ts": time.monotonic()})
        try:
            fcntl.flock(worker_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            worker_lock.close()
            return 0

    try:
        with hw_lock_path().open("a+") as hw_lock:
            fcntl.flock(hw_lock, fcntl.LOCK_EX)
            target = resolve_target(focused)
            if target.get("backend") == "unavailable":
                with adjust_lock_path().open("a+") as adj_lock:
                    fcntl.flock(adj_lock, fcntl.LOCK_EX)
                    write_json_atomic(state_file, {"monitor": monitor_name, "delta": 0, "ts": time.monotonic()})
                    fcntl.flock(worker_lock, fcntl.LOCK_UN)
                notify_error(str(target.get("reason") or "此螢幕無法調整亮度"))
                return 1

            cur, max_value, err = read_brightness(target)
            if err is not None or cur is None:
                with adjust_lock_path().open("a+") as adj_lock:
                    fcntl.flock(adj_lock, fcntl.LOCK_EX)
                    write_json_atomic(state_file, {"monitor": monitor_name, "delta": 0, "ts": time.monotonic()})
                    fcntl.flock(worker_lock, fcntl.LOCK_UN)
                notify_error(err or "無法讀取目前亮度")
                return 1

            while True:
                with adjust_lock_path().open("a+") as adj_lock:
                    fcntl.flock(adj_lock, fcntl.LOCK_EX)
                    state = read_json(state_file) or {}
                    step = int(state.get("delta", 0)) if state.get("monitor") == monitor_name else 0
                    if step == 0:
                        fcntl.flock(worker_lock, fcntl.LOCK_UN)
                        return 0
                    write_json_atomic(state_file, {"monitor": monitor_name, "delta": 0, "ts": time.monotonic()})

                nxt = max(0, min(100, cur + step))
                if nxt == cur:
                    show_osd(monitor_name, cur)
                    continue
                err = write_brightness(target, nxt, max_value)
                if err:
                    with adjust_lock_path().open("a+") as adj_lock:
                        fcntl.flock(adj_lock, fcntl.LOCK_EX)
                        write_json_atomic(state_file, {"monitor": monitor_name, "delta": 0, "ts": time.monotonic()})
                        fcntl.flock(worker_lock, fcntl.LOCK_UN)
                    notify_error(err)
                    return 1
                cur = nxt
                show_osd(monitor_name, cur)
                # Keep SwayNC's pinned record fresh if it points at the same monitor.
                pinned = read_json(target_path())
                if pinned and pinned.get("monitor") == monitor_name and pinned.get("backend") == target.get("backend"):
                    write_json_atomic(target_path(), pinned | {"last_value": cur, "timestamp": time.time()})
    finally:
        worker_lock.close()


def cmd_status() -> int:
    try:
        monitors = get_monitors()
    except RuntimeError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2))
        return 1

    focused = get_focused_monitor(monitors)
    if not focused:
        print(json.dumps({"error": "找不到目前聚焦的螢幕"}, ensure_ascii=False, indent=2))
        return 1

    with hw_lock_path().open("a+") as hw_lock:
        fcntl.flock(hw_lock, fcntl.LOCK_EX)
        target = resolve_target(focused)
        if target.get("backend") != "unavailable":
            pct, max_value, err = read_brightness(target)
            target["brightness_percent"] = pct
            target["max_value"] = max_value
            if err:
                target["read_error"] = err
        print(json.dumps(target, ensure_ascii=False, indent=2))
    return 0 if target.get("backend") != "unavailable" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Per-monitor brightness control for Hyprland and SwayNC")
    sub = parser.add_subparsers(dest="command", required=True)

    p_get = sub.add_parser("get", help="Print current brightness percentage (or nan on error)")
    p_get.add_argument("--lock", action="store_true", help="Pin the focused monitor as the slider target")

    p_set = sub.add_parser("set", help="Set brightness percentage (0-100)")
    p_set.add_argument("value", help="Target percentage")
    p_set.add_argument("--locked", action="store_true", help="Use the pinned target from get --lock")
    p_set.add_argument("--osd", action="store_true", help="Show SwayOSD progress indicator")

    p_adj = sub.add_parser("adjust", help="Adjust focused monitor brightness by a relative delta")
    p_adj.add_argument("delta", help="Signed percentage delta, e.g. +5 or -5")

    sub.add_parser("status", help="Show resolved target and brightness as JSON")

    args = parser.parse_args(argv)
    if args.command == "get":
        return cmd_get(args.lock)
    if args.command == "set":
        return cmd_set(args.value, args.locked, args.osd)
    if args.command == "adjust":
        return cmd_adjust(args.delta)
    if args.command == "status":
        return cmd_status()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
