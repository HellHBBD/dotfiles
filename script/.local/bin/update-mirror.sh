#!/usr/bin/env bash
set -euo pipefail

usage() {
    printf '%s\n' \
        'Usage: update-mirror.sh [--rate] [--dry-run] [--timeout SECONDS]' \
        'Default: rank recent Asian HTTPS mirrors by official score, Taiwan first.' \
        '--rate: test up to 10 candidates sequentially; keep only successful tests, fastest first.' \
        '--dry-run: print the candidate without sudo, backups, or installation.' \
        'Install 2 to 8 mirrors atomically, with a backup of the previous list.' \
        'Default generation timeout: 60s (score), 360s (rate).'
}

fail() {
    printf 'update-mirror.sh: %s\n' "$*" >&2
    exit 2
}

mode=score
time_limit=
dry_run=0
while (($#)); do
    case "$1" in
    --rate)
        mode=rate
        shift
        ;;
    --dry-run)
        dry_run=1
        shift
        ;;
    --timeout)
        [[ "${2-}" =~ ^[1-9][0-9]*$ ]] || fail "$1 requires a positive integer"
        time_limit="$2"
        shift 2
        ;;
    --help | -h)
        usage
        exit 0
        ;;
    *) fail "unknown argument: $1" ;;
    esac
done
if [[ -z "$time_limit" ]]; then
    if [[ "$mode" == rate ]]; then time_limit=360; else time_limit=60; fi
fi

((EUID != 0)) || fail 'run as a regular user; elevation is requested only for installation'
for dependency in guard-run timeout /usr/bin/python3 mktemp; do
    command -v "$dependency" >/dev/null 2>&1 || fail "missing dependency: $dependency"
done
if ((dry_run == 0)); then
    command -v sudo >/dev/null 2>&1 || fail 'missing dependency: sudo'
fi

candidate=$(mktemp "${TMPDIR:-/tmp}/update-mirror.XXXXXXXX")
trap 'rm -f -- "$candidate"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

# Generate without root. Use Reflector's API to preserve country metadata
# and exclude unsuccessful measurements in optional rate mode.
guard-run --jobs 1 --cpu-quota 100% --memory-high 256M --memory-max 512M -- \
    timeout --signal=TERM --kill-after=10s "${time_limit}s" \
    /usr/bin/python3 -I - "$candidate" "$mode" <<'PY'
import logging
import math
from pathlib import Path
import sys
from urllib.parse import urlsplit

try:
    import Reflector
except ImportError:
    sys.exit("update-mirror.sh: install reflector for this system Python first")

logging.basicConfig(level=logging.WARNING)
mode = sys.argv[2]
arguments = [
    "--country", "Taiwan,Japan,South Korea,Singapore",
    "--protocol", "https", "--age", "12", "--completion-percent", "100",
    "--latest", "20", "--connection-timeout", "10", "--download-timeout", "20",
    "--sort", "score",
]


def is_taiwan(mirror):
    return str(mirror.get("country_code", "")).upper() == "TW" or mirror.get("country") == "Taiwan"


def valid_url(url):
    if not isinstance(url, str) or not url.endswith("/") or "$" in url:
        return False
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        return False
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and bool(parsed.hostname)
            and parsed.username is None and parsed.password is None
            and not parsed.query and not parsed.fragment)


def select_with_fallback(items, limit):
    # Keep Taiwan first in score order, while reserving up to two places
    # for other countries when suitable alternatives exist.
    local = [m for m in items if is_taiwan(m)]
    foreign = [m for m in items if not is_taiwan(m)]
    local_count = min(len(local), limit - min(2, len(foreign)))
    return local[:local_count] + foreign[:limit - local_count]


try:
    options = Reflector.parse_args(arguments)
    status, candidates = Reflector.process_options(options)
    usable = []
    seen = set()
    for mirror in candidates:
        url = mirror["url"]
        score = mirror.get("score")
        if (not isinstance(score, (int, float)) or not math.isfinite(score)
                or score < 0 or not valid_url(url) or url in seen):
            continue
        seen.add(url)
        usable.append(mirror)
    usable.sort(key=lambda m: m["score"])
    total = len(usable)
    if mode == "rate":
        pool = select_with_fallback(usable, 10)
        if pool:
            rates = Reflector.rate(pool, n_threads=0, connection_timeout=10, download_timeout=20)
            usable = [m for m in pool if math.isfinite(rates.get(m["url"], 0))
                      and rates.get(m["url"], 0) > 0]
            usable.sort(key=lambda m: rates[m["url"]], reverse=True)
        else:
            usable = []
        tested = len(pool)
        passed = len(usable)
        usable = usable[:8]
        summary = f"Rate: {passed}/{tested} candidates passed speed tests"
    else:
        usable = select_with_fallback(usable, 8)
        summary = f"Score: {total} eligible candidates (no local speed test)"
    if len(usable) < 2:
        sys.exit("update-mirror.sh: fewer than two usable mirrors; current mirrorlist preserved")
    # Reflector's header describes the filtering step; add our final policy.
    output = status.get_mirrorlist(usable, cmd=arguments)
    if not output:
        sys.exit("update-mirror.sh: empty candidate; current mirrorlist preserved")
    policy = ("successful speed tests, fastest first" if mode == "rate"
              else "official score, Taiwan first, regional fallbacks")
    output = f"# update-mirror.sh: {policy}.\n" + output
    Path(sys.argv[1]).write_text(output, encoding="utf-8")
    print(f"{summary}; selected {len(usable)} HTTPS mirrors.", file=sys.stderr)
except KeyboardInterrupt:
    sys.exit(130)
except (OSError, ValueError, KeyError, TypeError, AttributeError, Reflector.MirrorStatusError) as error:
    sys.exit(f"update-mirror.sh: generation failed; current mirrorlist preserved: {error}")
PY

if ((dry_run)); then
    cat -- "$candidate"
    exit 0
fi

# Open candidate as the invoking user, not root. The privileged code reads
# only a bounded snapshot from stdin, validates it, and atomically installs it.
sudo /usr/bin/python3 -I -c "$(
    cat <<'PY'
from datetime import datetime
import os
from pathlib import Path
import re
import signal
import stat
import sys
import tempfile
from urllib.parse import urlsplit


target = Path("/etc/pacman.d/mirrorlist")
staging = None
backup_partial = None
backup = None


def terminate(signum, _frame):
    sys.exit(128 + signum)


def write_snapshot(data, prefix, metadata):
    fd, name = tempfile.mkstemp(prefix=prefix, dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            if metadata is not None:
                os.fchown(out.fileno(), metadata.st_uid, metadata.st_gid)
            os.fchmod(out.fileno(), stat.S_IMODE(metadata.st_mode) if metadata else 0o644)
            os.fsync(out.fileno())
        return name
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


signal.signal(signal.SIGTERM, terminate)
signal.signal(signal.SIGHUP, terminate)
try:
    data = sys.stdin.buffer.read(262145)
    if not data or len(data) > 262144:
        raise ValueError("candidate is empty or too large")
    servers = set()
    for line in data.decode("utf-8").splitlines():
        if any(ord(c) < 32 or ord(c) == 127 for c in line):
            raise ValueError("candidate contains control characters")
        if not line or line.startswith("#"):
            continue
        if not re.fullmatch(r"Server = https://[^\s]+/\$repo/os/\$arch", line):
            raise ValueError("unexpected mirrorlist directive")
        url = line.removeprefix("Server = ")
        base = url.removesuffix("$repo/os/$arch")
        parsed = urlsplit(base)
        if (not parsed.hostname or parsed.username is not None or parsed.password is not None
                or "$" in base or parsed.query or parsed.fragment or url in servers):
            raise ValueError("invalid or duplicate mirror URL")
        servers.add(url)
    if not 2 <= len(servers) <= 8:
        raise ValueError("expected 2 to 8 validated HTTPS mirrors")

    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        existing = None
    else:
        with os.fdopen(fd, "rb") as source:
            existing = os.fstat(source.fileno())
            if not stat.S_ISREG(existing.st_mode):
                raise ValueError("destination must be a regular file, not a symlink")
            old_data = source.read(1048577)
        if len(old_data) > 1048576:
            raise ValueError("existing mirrorlist is unexpectedly large")
        if old_data == data:
            print(f"Unchanged: {target}")
            sys.exit(0)

    staging = write_snapshot(data, ".mirrorlist-", existing)
    if existing is not None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_partial = write_snapshot(old_data, f"mirrorlist.bak-{stamp}-", existing)
        backup = backup_partial
        backup_partial = None
        print(f"Backup: {backup}", flush=True)
    os.replace(staging, target)
    staging = None
    print(f"Updated {target} with {len(servers)} HTTPS mirrors.")
except KeyboardInterrupt:
    sys.exit(130)
except (OSError, UnicodeError, ValueError) as error:
    sys.exit(f"update-mirror.sh: installation failed: {error}")
finally:
    for name in (staging, backup_partial):
        if name is not None:
            Path(name).unlink(missing_ok=True)
PY
)" <"$candidate"
