"""Filesystem backend for the OpenCode session_tmp tool (Linux, stdlib only)."""

import contextlib
import datetime
import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import time
import uuid
from pathlib import Path

PREFIX = ".opencode-tmp-"
MANIFEST = PREFIX + "manifest.json"
LIFECYCLE = PREFIX + "lifecycle.json"
ARCHIVE = re.compile(r"backup-[0-9]{4,8}(?:-[0-9]{6})?")
NEW_ARCHIVE = re.compile(r"backup-[0-9]{8}-[0-9]{6}")
PLAN_LIMIT = 25
AUDIT_BYTES = 128 * 1024 * 1024
SOURCE_CLEAN_EXTENSIONS = {".md", ".txt", ".json", ".csv", ".png", ".jpg", ".jpeg", ".patch", ".diff", ".pdf"}
PROTECTED_CLEAN = re.compile(r"lock|singleton|session[-_]tmp", re.IGNORECASE)
ARCHIVE_OPS = {"ARCHIVE"}
CLEAN_OPS = {"CLEAN_SOURCE", "RETIRE_ACTIVE", "CLEAN_BOTH", "RECONCILE", "REACTIVATE"}
SESSION = re.compile(r"ses_[a-f0-9]{12}[a-zA-Z0-9]{14}")
HASH = re.compile(r"[a-f0-9]{64}")
LIMIT = 1024 * 1024
COPY_LIMIT = 32 * LIMIT
SAMPLE = 64 * 1024
DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOATIME
SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-[\w-]{16,}|gh[pousr]_[\w]{20,}|"
    r"AKIA[A-Z0-9]{16})\b|(?:api[_ -]?key|(?:access|refresh)[_ -]?token|"
    r"password|secret|authorization)\s*[\"']?\s*[:=]\s*\S+|\bBearer\s+[\w.+/-]{12,}",
    re.IGNORECASE,
)
PRIVATE = re.compile(r"(^|[._ -])(?:env|credentials?|secrets?|tokens?|auth|id_rsa|id_ed25519)(?:$|[._ -])", re.IGNORECASE)
CACHE = re.compile(r"^(?:__pycache__$|\.cache$|node-compile-cache(?:$|-)|tmux-\d+$|systemd-private-|hsperfdata_|ssh-[A-Za-z0-9]{10,}$|\.X11-unix$|\.ICE-unix$|\.XIM-unix$|\.font-unix$|\.Test-unix$)", re.IGNORECASE)
RUNTIME = re.compile(r"^(?:\.X\d+-lock|Singleton(?:Lock|Cookie|Socket))$", re.IGNORECASE)
PAGE = 12
DIR_LIMIT = 4096
DEPTH = 24


def digest(data):
    return hashlib.sha256(data).hexdigest()


def parts(path):
    if not isinstance(path, str) or len(os.fsencode(path)) > 1019:
        raise ValueError("invalid path")
    fields = path.split("/")
    if not all(
        f not in ("", ".", "..")
        and not f.startswith(PREFIX)
        and f.isprintable() and not any(c in f for c in "*?[]{}\\")
        for f in fields
    ):
        raise ValueError("invalid path")
    return fields


def source_parts(path):
    if not isinstance(path, str) or not path.startswith("/tmp/"):
        raise ValueError("outside /tmp")
    return parts(path[5:])


def exclusion(fields):
    if any(PRIVATE.search(f) for f in fields):
        return "potentially sensitive path"
    if any(CACHE.search(f) for f in fields):
        return "known runtime, private system area or cache"
    if RUNTIME.search(fields[-1]):
        return "lock or runtime marker"
    if len(fields) > DEPTH:
        return "depth limit"
    return None


def stamp(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as stream:
        for line in stream:
            if line.startswith("mnt_id:"):
                return line.split()[1]
    raise ValueError("mount identity unavailable")


def persistent(fd):
    mid = mount_id(fd)
    with open("/proc/self/mountinfo", encoding="ascii") as stream:
        for line in stream:
            left, right = line.split(" - ", 1)
            if left.split()[0] == mid:
                # Refuse virtual, volatile, network and unrecognized backing stores.
                if right.split()[0] in {"ext4", "ext3", "btrfs", "xfs", "f2fs", "zfs"}:
                    return
                break
    raise ValueError("backup root is not on a recognized persistent filesystem")


def trusted_dir(fd):
    s = os.fstat(fd)
    if s.st_uid != os.getuid() or s.st_mode & 0o022:
        raise ValueError("directory must be user-owned and not group/world writable")


@contextlib.contextmanager
def directory(root, fields, *, create=False):
    fd = os.dup(root)
    try:
        mid = mount_id(root)
        for name in fields:
            try:
                next_fd = os.open(name, DIR, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
                next_fd = os.open(name, DIR, dir_fd=fd)
            os.close(fd)
            fd = next_fd
            trusted_dir(fd)
            if mount_id(fd) != mid:
                raise ValueError("crossing a mount inside the root is not supported")
        yield fd
    finally:
        os.close(fd)


def read_file(parent, name, *, quiet=False, sample=False, limit=COPY_LIMIT, guard_open=False):
    before = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
            or before.st_nlink != 1 or before.st_mode & 0o022):
        raise ValueError("not a private-owner regular file (links and writable sharing rejected)")
    if not sample and before.st_size > limit:
        raise ValueError("file exceeds the copy limit")
    if quiet and time.time_ns() - before.st_ctime_ns < 2_000_000_000:
        raise ValueError("file is too recent for a stable snapshot; retry when quiet")
    if guard_open:
        reject_open(before)
    # Pin and validate the inode before opening for I/O. In particular a racing
    # substitution cannot cause us to open a device or block on a FIFO.
    pinned = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
    try:
        if stamp(before) != stamp(os.fstat(pinned)) or mount_id(pinned) != mount_id(parent):
            raise ValueError("file changed before read or is on a different mount")
        opened = os.open(f"/proc/self/fd/{pinned}", FILE & ~os.O_NOFOLLOW)
    finally:
        os.close(pinned)
    with os.fdopen(opened, "rb") as stream:
        if stamp(before) != stamp(os.fstat(stream.fileno())):
            raise ValueError("file changed before read")
        if mount_id(stream.fileno()) != mount_id(parent):
            raise ValueError("file is on a different mount")
        size = min(before.st_size, SAMPLE) if sample else before.st_size
        data = stream.read(size + 1)[:size] if sample else stream.read(size + 1)
        if (len(data) != size or stamp(before) != stamp(os.fstat(stream.fileno()))
                or stamp(before) != stamp(os.stat(name, dir_fd=parent, follow_symlinks=False))):
            raise ValueError("file changed during read")
    return data, before


def read_path(root, fields, **kwargs):
    if root is None:
        return None
    try:
        with directory(root, fields[:-1]) as parent:
            return read_file(parent, fields[-1], **kwargs)
    except FileNotFoundError:
        return None


def padded_name_exists(root, fields, padding):
    """Check literal alternatives without reading or following them."""
    if root is None:
        return False
    try:
        with directory(root, fields[:-1]) as parent:
            name = fields[-1]
            for count in range(1, padding + 1):
                try:
                    os.stat(name + " " * count, dir_fd=parent, follow_symlinks=False)
                    return True
                except FileNotFoundError:
                    continue
                except OSError as error:
                    if error.errno == errno.ENAMETOOLONG:
                        break
                    raise
    except FileNotFoundError:
        pass
    return False


def backup_status(snapshot, entry):
    if snapshot is None:
        return "missing recorded backup" if entry else "missing"
    if entry is None:
        return "untracked backup"
    data, _ = snapshot
    if len(data) == entry["size"] and digest(data) == entry["sha256"]:
        return "verified recorded backup"
    return "recorded backup integrity conflict"


def safe_text(fields, data, *, partial=False):
    if any(PRIVATE.search(f) for f in fields):
        raise ValueError("potentially sensitive path; skipped")
    if SECRET.search(data.decode("utf-8", errors="replace")):
        raise ValueError("potentially sensitive content; skipped")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        if not partial or exc.reason != "unexpected end of data":
            return None
        text = data[:exc.start].decode("utf-8")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
        return None
    return text


def manifest(root, name, session=None):
    item = read_path(root, [name], limit=LIMIT)
    if item is None:
        return None, None
    try:
        doc = json.loads(item[0])
        if (doc["version"] != (1 if session else 2) or (session and doc["session"] != session)
                or not isinstance(doc["files"], dict)):
            raise ValueError
        for path, info in doc["files"].items():
            parts(path)
            if (info["verified"] is not True or not HASH.fullmatch(info["sha256"])
                    or not isinstance(info["size"], int) or not 0 <= info["size"] <= COPY_LIMIT
                    or not isinstance(info["saved_at"], str)):
                raise ValueError
            if not session and (info["backup"] != path or not isinstance(info["kind"], str)):
                raise ValueError
        return doc, item[1]
    except (KeyError, TypeError, ValueError):
        raise ValueError("invalid manifest; skipped") from None


def legacy_names(root):
    if root is None:
        return []
    fd = os.open(".", DIR | os.O_NOATIME, dir_fd=root)
    names = []
    try:
        with os.scandir(fd) as items:
            for index, entry in enumerate(items):
                if index >= DIR_LIMIT:
                    raise ValueError("backup directory listing limit; legacy reservations cannot be verified")
                name = entry.name
                if name.startswith(PREFIX) and name.endswith(".json") and SESSION.fullmatch(name[len(PREFIX):-5]):
                    names.append(name)
                    if len(names) > 32:
                        raise ValueError("legacy manifest count exceeds safety limit")
        return sorted(names)
    finally:
        os.close(fd)


def legacy_claims(root, allowed):
    names = legacy_names(root)
    if names != allowed:
        raise ValueError("legacy manifests changed or were not authorized; retry inventory")
    claims = {}
    for name in names:
        doc, _ = manifest(root, name, name[len(PREFIX):-5])
        if doc is None:
            raise ValueError("legacy manifest disappeared during review")
        for path, entry in doc["files"].items():
            claims.setdefault(path, set()).add(entry["sha256"])
    return claims


def archive_names(root):
    if root is None:
        return []
    fd = os.open(".", DIR | os.O_NOATIME, dir_fd=root)
    try:
        with os.scandir(fd) as items:
            names = []
            for index, item in enumerate(items):
                if index >= DIR_LIMIT:
                    raise ValueError("backup directory listing limit; archives cannot be verified")
                if ARCHIVE.fullmatch(item.name):
                    names.append(item.name)
                    if len(names) > 32:
                        raise ValueError("archive count exceeds safety limit")
            return sorted(names)
    finally:
        os.close(fd)


def lifecycle(root, own):
    item = read_path(root, [LIFECYCLE], limit=LIMIT)
    if item is None:
        return {}, None
    try:
        doc = json.loads(item[0])
        if doc["version"] != 1 or not isinstance(doc["files"], dict):
            raise ValueError
        for rel, row in doc["files"].items():
            parts(rel)
            if (rel not in own or row["state"] not in {"ACTIVE", "ARCHIVED", "REMOVED"}
                    or not HASH.fullmatch(row["sha256"])):
                raise ValueError
            if row["state"] in {"ARCHIVED", "ACTIVE"} and not ARCHIVE.fullmatch(row["archive"]):
                raise ValueError
            if "pending_sha256" in row and (row["state"] != "ARCHIVED" or not HASH.fullmatch(row["pending_sha256"])):
                raise ValueError
            history = row.get("history", [])
            if not isinstance(history, list) or any(not HASH.fullmatch(ref["sha256"]) or
                                                    not ARCHIVE.fullmatch(ref["archive"]) for ref in history):
                raise ValueError
        return doc["files"], item[1]
    except (KeyError, TypeError, ValueError):
        raise ValueError("invalid lifecycle index; refusing to proceed") from None


class AuditBudgetExceeded(ValueError):
    pass


def snapshot(root, fields, budget=None):
    try:
        limit = COPY_LIMIT if budget is None else min(COPY_LIMIT, budget[0])
        try:
            item = read_path(root, fields, limit=limit)
        except ValueError as error:
            if limit < COPY_LIMIT and str(error) == "file exceeds the copy limit":
                raise AuditBudgetExceeded("audit byte limit reached; select fewer files") from None
            raise
        if item is None:
            return {"status": "missing"}
        data, st = item
        if budget is not None:
            budget[0] -= len(data)
        text = safe_text(fields, data)
        return {"status": "present", "sha256": digest(data), "size": len(data),
                "allocated": st.st_blocks * 512, "identity": list(stamp(st)),
                "kind": file_kind(data, text)}
    except AuditBudgetExceeded:
        raise
    except (OSError, ValueError) as error:
        return {"status": "unsafe", "reason": str(error)}


def matches(snap, entry):
    return (entry is not None and snap.get("sha256") == entry["sha256"]
            and snap.get("size") == entry["size"])


def review(src, bk, fields, own, states, names, claims, budget=None):
    rel = "/".join(fields)
    entry, state = own.get(rel), states.get(rel)
    reason = exclusion(fields)
    if ARCHIVE.fullmatch(fields[0]) or legacy_related(rel, claims):
        reason = "reserved archive or legacy path"
    if reason:
        return {"path": "/tmp/" + rel, "state": "UNKNOWN", "blocked": reason, "operations": []}
    budget = [AUDIT_BYTES] if budget is None else budget
    source, active = snapshot(src, fields, budget), snapshot(bk, fields, budget)
    copies = {name: copy for name in names if (copy := snapshot(bk, [name, *fields], budget))["status"] != "missing"}
    verified = [name for name, copy in copies.items() if matches(copy, entry)]
    healthy = matches(active, entry)
    problems = []
    ops = []
    if state and state["state"] != "ACTIVE":
        status = state["state"]
        pending = state.get("pending_sha256")
        if pending:
            problems.append("interrupted reactivation; ordinary save and restore remain blocked")
            if (entry["sha256"] in {state["sha256"], pending}
                    and copies.get(state["archive"], {}).get("sha256") == state["sha256"]
                    and source.get("sha256") == pending
                    and (active["status"] == "missing" or active.get("sha256") == pending)):
                ops.append("REACTIVATE")
        elif state["sha256"] != entry["sha256"]:
            problems.append("lifecycle and manifest hashes disagree")
        elif status == "ARCHIVED" and state["archive"] not in verified:
            problems.append("recorded archive is missing, unsafe, or corrupt")
        elif status == "ARCHIVED":
            if active["status"] != "missing":
                problems.append("active path still exists after a recorded retirement; review interrupted operation")
                if healthy:
                    ops.append("RETIRE_ACTIVE")
                    if matches(source, entry):
                        ops.append("REACTIVATE")
            elif matches(source, entry):
                ops.extend(["REACTIVATE", "CLEAN_SOURCE"])
            elif source["status"] == "present":
                problems.append("rediscovered source has different bytes; review both revisions before reactivation")
                ops.append("REACTIVATE")
    elif healthy:
        status = "ACTIVE"
        ops.append("ARCHIVE")
        if verified:
            ops.append("RETIRE_ACTIVE")
        if matches(source, entry):
            ops.append("CLEAN_SOURCE")
            if verified:
                ops.append("CLEAN_BOTH")
    elif entry:
        status = "MISSING"
        if active["status"] == "missing" and verified:
            ops.append("RECONCILE")
        problems.append("active copy is missing, unsafe, or does not match manifest")
    else:
        status = "UNKNOWN"
    if active["status"] == "unsafe" or source["status"] == "unsafe":
        problems.append("source or active path could not be safely inspected")
    if not source_clean_type(fields, source):
        ops = [op for op in ops if op not in {"CLEAN_SOURCE", "CLEAN_BOTH"}]
    if healthy and (active["kind"] == "ELF executable or object" or active["identity"][2] & 0o111
                    or any(f.startswith(".") or PROTECTED_CLEAN.search(f) for f in fields)):
        ops = [op for op in ops if op not in {"RETIRE_ACTIVE", "CLEAN_BOTH"}]
    return {"path": "/tmp/" + rel, "state": status, "recorded": state, "source": source,
            "active": active, "manifest": entry, "archives": copies, "verified_archives": verified,
            "operations": ops, "discrepancies": problems}


def source_clean_type(fields, source):
    # Source deletion is narrower than save/restore: omit scripts, executable
    # or opaque payloads, hidden infrastructure, locks, and manager files.
    return (source["status"] == "present" and not source["identity"][2] & 0o111
            and source["kind"] in {"text", "PNG image", "JPEG image", "PDF"}
            and Path(fields[-1]).suffix.lower() in SOURCE_CLEAN_EXTENSIONS
            and all(not f.startswith(".") and not PROTECTED_CLEAN.search(f) for f in fields))


def selected_plan(src, bk, req, own, states, names, claims):
    mode, selections = req.get("mode"), req.get("selections")
    allowed = ARCHIVE_OPS if mode == "backup" else CLEAN_OPS if mode == "clean" else set()
    if not isinstance(selections, list) or not 1 <= len(selections) <= PLAN_LIMIT:
        raise ValueError("select between 1 and 25 exact paths")
    rows = {}
    budget = [AUDIT_BYTES]
    task = req.get("task", "")
    if not isinstance(task, str) or len(task) > 120 or (task and not task.isprintable()):
        raise ValueError("invalid task label")
    for selection in selections:
        path, op = selection["path"], selection["operation"]
        fields = source_parts(path)
        if op not in allowed or path in rows:
            raise ValueError("duplicate path or invalid operation for plan")
        info = review(src, bk, fields, own, states, names, claims, budget)
        if op not in info["operations"]:
            raise ValueError(f"{path}: {op} is no longer eligible; review again")
        record = info["recorded"] or {}
        archive = record.get("archive") if record.get("state") == "ARCHIVED" else None
        if archive is None and info["verified_archives"]:
            archive = info["verified_archives"][0]
        rows[path] = {"operation": op, "archive": archive, **info}
    ordered = [rows[path] for path in sorted(rows)]
    plan = {"version": 1, "mode": mode, "task": task, "rows": ordered}
    plan_id = digest(json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode())
    return {**plan, "plan_id": plan_id,
            "new_archive_logical_bytes": sum(r["active"]["size"] for r in ordered if r["operation"] == "ARCHIVE" and not r["archive"]),
            "source_bytes": sum(r["source"]["allocated"] for r in ordered if r["operation"] in {"CLEAN_SOURCE", "CLEAN_BOTH"}),
            "active_bytes": sum(r["active"]["allocated"] for r in ordered if r["operation"] in {"RETIRE_ACTIVE", "CLEAN_BOTH"}),
            "persistent_net_bytes": sum(r["active"]["allocated"] for r in ordered if r["operation"] in {"RETIRE_ACTIVE", "CLEAN_BOTH"}),
            "requires_quiet_confirmation": any(r["operation"] in {"CLEAN_SOURCE", "CLEAN_BOTH"} for r in ordered)}


def checked(root, fields, expected, *, quiet=False):
    item = read_path(root, fields, quiet=quiet, guard_open=quiet)
    if item is None or list(stamp(item[1])) != expected["identity"] or digest(item[0]) != expected["sha256"]:
        raise ValueError("approved file identity or content changed")
    return item


def copy_checked(origin, fields, expected, target, dest, *, check_target=None):
    data, st = checked(origin, fields, expected)
    with directory(origin, fields[:-1]) as old, directory(target, dest[:-1], create=True) as parent:
        def check():
            if check_target is not None:
                check_target()
            still_directory(origin, fields[:-1], old)
            still_directory(target, dest[:-1], parent)
            still_at(old, fields[-1], st)

        publish(parent, dest[-1], data, source=st, check_source=check)


def unlink_checked(root, fields, expected, recovery_root, recovery_fields, recovery):
    with directory(root, fields[:-1]) as parent:
        _, st = checked(root, fields, expected, quiet=True)
        checked(recovery_root, recovery_fields, recovery)
        reject_open(st)
        still_directory(root, fields[:-1], parent)
        still_at(parent, fields[-1], st)
        os.unlink(fields[-1], dir_fd=parent)
        os.fsync(parent)


def apply_plan(src, bk, req, plan, states, state_meta, own, manifest_meta):
    approval = req.get("approval")
    if not isinstance(approval, str) or not HASH.fullmatch(approval) or approval != plan["plan_id"]:
        raise ValueError("missing or stale exact plan approval; no changes made")
    if plan["requires_quiet_confirmation"] and req.get("confirmed_idle") is not True:
        raise ValueError("explicit workflow-stopped confirmation required for source cleanup")
    archive = req.get("archive")
    if plan["mode"] == "backup" and (not isinstance(archive, str) or not NEW_ARCHIVE.fullmatch(archive)):
        raise ValueError("invalid new archive directory name")
    if bk is None:
        raise ValueError("missing backup root")

    # Preflight the entire selection before the first mutation. All manager
    # operations share the root lock; unrelated processes do not honor it.
    for row in plan["rows"]:
        fields = source_parts(row["path"])
        op = row["operation"]
        if op in {"CLEAN_SOURCE", "CLEAN_BOTH", "REACTIVATE"}:
            checked(src, fields, row["source"], quiet=True)
        if op in {"RETIRE_ACTIVE", "CLEAN_BOTH", "ARCHIVE"}:
            checked(bk, fields, row["active"], quiet=op != "ARCHIVE")
        if op == "REACTIVATE" and row["active"]["status"] == "present":
            checked(bk, fields, row["active"], quiet=True)
        if ref := row["archive"]:
            checked(bk, [ref, *fields], row["archives"][ref])

    with contextlib.ExitStack() as stack:
        archive_fd = None
        if plan["mode"] == "backup" and any(not row["archive"] for row in plan["rows"]):
            os.mkdir(archive, 0o700, dir_fd=bk)  # exclusive, even for an empty existing directory
            os.fsync(bk)
            archive_fd = stack.enter_context(directory(bk, [archive]))
        return apply_rows(src, bk, plan, states, state_meta, own, manifest_meta, archive, archive_fd)


def apply_rows(src, bk, plan, states, state_meta, own, manifest_meta, archive, archive_fd):
    completed = []

    def write_state(rel, state, sha, ref, pending=None):
        nonlocal state_meta
        old = states.get(rel, {})
        row = {"state": state, "sha256": sha, "archive": ref}
        previous = list(old.get("history", []))
        pair = {"sha256": old.get("sha256"), "archive": old.get("archive")}
        if pair["archive"] and pair != {"sha256": sha, "archive": ref} and pair not in previous:
            previous.append(pair)
        if previous:
            row["history"] = previous
        if pending is not None:
            row["pending_sha256"] = pending
        states[rel] = row
        data = (json.dumps({"version": 1, "files": states}, indent=2) + "\n").encode()
        if len(data) > LIMIT:
            raise ValueError("lifecycle index would exceed size limit")
        publish(bk, LIFECYCLE, data, replace=state_meta is not None, expected=state_meta)
        state_meta = os.stat(LIFECYCLE, dir_fd=bk, follow_symlinks=False)

    for idx, row in enumerate(plan["rows"]):
        path, op, ref = row["path"], row["operation"], row["archive"]
        fields = source_parts(path)
        rel = "/".join(fields)
        steps = []
        try:
            if op == "ARCHIVE":
                if ref:
                    steps.append("verified identical archive already exists")
                else:
                    def check_archive():
                        still_directory(bk, [archive], archive_fd)

                    check_archive()
                    copy_checked(bk, fields, row["active"], archive_fd, fields, check_target=check_archive)
                    ref = archive
                    steps.append("archived")
            else:
                sha = row["manifest"]["sha256"]
                if ref:
                    checked(bk, [ref, *fields], row["archives"][ref])
                if op in {"CLEAN_SOURCE", "CLEAN_BOTH"}:
                    recovery_fields, recovery = ([ref, *fields], row["archives"][ref]) if ref else (fields, row["active"])
                    unlink_checked(src, fields, row["source"], bk, recovery_fields, recovery)
                    steps.append("source removed")
                if op in {"RETIRE_ACTIVE", "CLEAN_BOTH", "RECONCILE"}:
                    # Publish restriction first: interruption cannot make an ordinary
                    # save/restore recreate or restore an intentionally retired path.
                    write_state(rel, "ARCHIVED", sha, ref)
                    steps.append("ARCHIVED recorded")
                    if op != "RECONCILE":
                        unlink_checked(bk, fields, row["active"], bk, [ref, *fields], row["archives"][ref])
                        steps.append("active copy removed")
                if op == "REACTIVATE":
                    historical = row["recorded"]["sha256"]
                    source = row["source"]
                    changed = source["sha256"] != historical
                    new_manifest = None
                    if changed and row["manifest"]["sha256"] != source["sha256"]:
                        own[rel] = {"backup": rel, "kind": source["kind"], "size": source["size"],
                                    "sha256": source["sha256"], "verified": True,
                                    "saved_at": datetime.datetime.now(datetime.UTC).isoformat()}
                        new_manifest = (json.dumps({"version": 2, "files": own}, indent=2) + "\n").encode()
                        if len(new_manifest) > LIMIT:
                            raise ValueError("manifest would exceed size limit")
                    if changed and not row["recorded"].get("pending_sha256"):
                        write_state(rel, "ARCHIVED", historical, ref, pending=source["sha256"])
                        steps.append("reactivation intent recorded")
                    if row["active"]["status"] == "present":
                        checked(src, fields, source, quiet=True)
                        checked(bk, fields, row["active"], quiet=True)
                    else:
                        copy_checked(src, fields, source, bk, fields)
                        steps.append("active bytes published")
                    if new_manifest is not None:
                        publish(bk, MANIFEST, new_manifest, replace=True, expected=manifest_meta)
                        manifest_meta = os.stat(MANIFEST, dir_fd=bk, follow_symlinks=False)
                        steps.append("new revision registered in manifest")
                    write_state(rel, "ACTIVE", historical, ref)
                    steps.append("reactivated")
        except (OSError, ValueError) as error:
            return {"result": "incomplete", "completed": completed, "failed": {"path": path, "steps": steps,
                    "reason": str(error)}, "not_attempted": [r["path"] for r in plan["rows"][idx + 1:]],
                    "archive": archive, "recovery": "run a fresh audit; do not replay an interrupted plan"}
        completed.append({"path": path, "operation": op, "archive": ref, "steps": steps})
    return {"result": "applied", "completed": completed}


def keywords(req):
    raw = req.get("keywords", [])
    if not isinstance(raw, list) or len(raw) > 10 or any(not isinstance(k, str) or not 3 <= len(k.strip()) <= 48 for k in raw):
        raise ValueError("invalid search keywords")
    return {k.casefold(): k for k in raw}


def page(rows, req):
    offset = req.get("offset", 0)
    if type(offset) is not int or not 0 <= offset <= len(rows):
        raise ValueError("invalid inventory offset")
    return rows[offset:offset + PAGE], offset + PAGE if offset + PAGE < len(rows) else None


def discovery(src, req):
    scope = req.get("scope", "/tmp")
    prefix = [] if scope == "/tmp" else source_parts(scope)
    if prefix and (reason := exclusion(prefix)):
        raise ValueError(reason)
    terms = keywords(req)
    entries, limited, atime = [], False, False
    with directory(src, prefix) as parent:
        initial = stamp(os.fstat(parent))
        revision = digest(repr((initial, terms)).encode())
        if req.get("offset", 0) and req.get("revision") != revision:
            raise ValueError("directory changed or cursor invalid; restart this directory")
        try:
            fd = os.open(".", DIR | os.O_NOATIME, dir_fd=parent)
        except PermissionError:
            if prefix:
                raise
            # Linux does not grant O_NOATIME on the root-owned public /tmp.
            fd = os.open(".", DIR, dir_fd=parent)
            atime = True
        try:
            with os.scandir(fd) as stream:
                for index, item in enumerate(stream):
                    if index >= DIR_LIMIT:
                        limited = True
                        break
                    rel = "/".join([*prefix, item.name])
                    row = {"path": "/tmp/" + rel, "kind": "excluded"}
                    try:
                        fields = parts(rel)
                        s = item.stat(follow_symlinks=False)
                        reason = exclusion(fields)
                        if not reason and not (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)):
                            reason = "symlink or special file"
                        if not reason and (s.st_uid != os.getuid() or s.st_mode & 0o022):
                            reason = "foreign owner or group/world writable"
                        if not reason and stat.S_ISREG(s.st_mode) and s.st_nlink != 1:
                            reason = "hard-linked file"
                        if reason:
                            row["reason"] = reason
                        elif stat.S_ISDIR(s.st_mode):
                            row["kind"] = "directory"
                        else:
                            row.update(kind="file", size=s.st_size, mtime_ns=s.st_mtime_ns)
                    except ValueError:
                        row["reason"] = "unsupported path"
                    except OSError:
                        row["reason"] = "inaccessible or changed during listing"
                    entries.append(row)
            if initial != stamp(os.fstat(parent)):
                raise ValueError("directory changed during listing; retry or report incomplete coverage")
        finally:
            os.close(fd)
    entries.sort(key=lambda row: (not any(k in row["path"].casefold() for k in terms), row["path"]))
    visible, next_offset = page(entries, req)
    return {"scope": scope, "entries": visible, "next_offset": next_offset, "revision": revision,
            "listed_bound": len(entries), "limited": limited, "directory_atime_may_change": atime}


def still_at(parent, name, expected):
    if stamp(os.stat(name, dir_fd=parent, follow_symlinks=False)) != stamp(expected):
        raise ValueError("destination or source changed during staging")


def still_directory(root, fields, held):
    with directory(root, fields) as current:
        a, b = os.fstat(current), os.fstat(held)
        if (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino):
            raise ValueError("parent directory changed during staging")


def reject_open(expected):
    # Detect observable open handles; this is not a lease against other tools.
    with os.scandir("/proc") as processes:
        for proc in processes:
            if not proc.name.isdecimal() or int(proc.name) == os.getpid():
                continue
            try:
                with os.scandir(f"{proc.path}/fd") as handles:
                    for fd in handles:
                        try:
                            info = fd.stat()
                        except (FileNotFoundError, PermissionError, ProcessLookupError):
                            continue
                        if (info.st_dev, info.st_ino) == (expected.st_dev, expected.st_ino):
                            raise ValueError("existing destination has an open process handle")
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue


def publish(parent, name, data, *, replace=False, source=None, expected=None, check_source=None):
    """Verify a private staged file, then publish atomically inside its parent."""
    temp = f"{PREFIX}stage-{uuid.uuid4().hex}"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            if source is not None:
                os.fchmod(stream.fileno(), 0o600 | (source.st_mode & 0o100))
                os.utime(stream.fileno(), ns=(source.st_mtime_ns, source.st_mtime_ns))
            os.fsync(stream.fileno())
        if digest(read_file(parent, temp)[0]) != digest(data):
            raise ValueError("stage verification failed")
        if expected is not None:
            reject_open(expected)
        if check_source is not None:
            check_source()
        if expected is not None:
            still_at(parent, name, expected)
        if replace:
            os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
        else:
            os.link(temp, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
    finally:
        # Remove only the private staging entry, never a source or backup path.
        try:
            os.unlink(temp, dir_fd=parent)
        except FileNotFoundError:
            pass
    if digest(read_file(parent, name)[0]) != digest(data):
        raise ValueError("published file verification failed")
    os.fsync(parent)


def file_kind(data, text):
    for magic, kind in ((b"%PDF-", "PDF"), (b"\x89PNG\r\n\x1a\n", "PNG image"),
                        (b"\xff\xd8\xff", "JPEG image"), (b"GIF8", "GIF image"),
                        (b"PK\x03\x04", "ZIP container"), (b"\x1f\x8b", "gzip stream"),
                        (b"\x7fELF", "ELF executable or object"), (b"SQLite format 3\0", "SQLite database"),
                        (b"\xfd7zXZ\x00", "XZ stream"), (b"PAR1", "possible Parquet data")):
        if data.startswith(magic):
            return kind
    if text is not None:
        return "script text" if text.startswith("#!") else "text"
    return "unknown binary"


def legacy_related(rel, claims):
    return any(p == rel or rel.startswith(p + "/") or p.startswith(rel + "/") for p in claims)


def handle(src, bk, req):
    action = req["action"]
    if action == "discover":
        return discovery(src, req)
    if action == "legacy_list":
        return {"names": legacy_names(bk), "archives": archive_names(bk) if req.get("include_archives") else []}
    doc, manifest_meta = manifest(bk, MANIFEST)
    own = {} if doc is None else doc["files"]
    claims = legacy_claims(bk, req.get("legacy", [])) if action != "inspect" else {}
    states, state_meta = lifecycle(bk, own)
    if action == "inventory":
        revision = digest(json.dumps([own, states, {p: sorted(h) for p, h in claims.items()}], sort_keys=True).encode())
        if req.get("offset", 0) and req.get("revision") != revision:
            raise ValueError("manifest changed or cursor invalid; restart inventory")
        visible, next_offset = page(sorted(own.keys() | claims.keys()), req)
        return {"manifest": doc is not None, "managed_count": len(own), "legacy_count": len(claims),
                "records": [{"path": "/tmp/" + p, "managed": p in own, "legacy": p in claims,
                             "lifecycle": states.get(p),
                             "legacy_hash_conflict": len(claims.get(p, set()) | ({own[p]["sha256"]} if p in own else set())) > 1}
                             for p in visible], "next_offset": next_offset, "revision": revision}

    if action in {"audit", "plan", "apply"}:
        names = archive_names(bk)
        if names != req.get("archives", []):
            raise ValueError("archive names changed or were not authorized; review again")
        if action == "audit":
            return review(src, bk, source_parts(req["path"]), own, states, names, claims)
        plan = selected_plan(src, bk, req, own, states, names, claims)
        if action == "apply":
            return apply_plan(src, bk, req, plan, states, state_meta, own, manifest_meta)
        return {**plan, "rows": [{"path": r["path"], "operation": r["operation"], "recovery_archive": r["archive"],
                                  "recovery_sha256": r["archives"].get(r["archive"], {}).get("sha256"),
                                  "source_sha256": r["source"].get("sha256"), "manifest_sha256": r["manifest"]["sha256"]}
                                 for r in plan["rows"]]}

    fields = source_parts(req["path"])
    if reason := exclusion(fields):
        raise ValueError(reason)
    rel = "/".join(fields)
    entry = own.get(rel)
    state = states.get(rel)
    if action in {"save", "restore"} and ARCHIVE.fullmatch(fields[0]):
        return {"result": "skipped", "reason": "archive namespaces are reserved"}
    if action in {"save", "restore"} and state and state["state"] != "ACTIVE":
        return {"result": "skipped", "reason": "lifecycle restricts ordinary save and restore; use /tmp clean to audit"}
    if action == "save" and any(row["state"] != "ACTIVE" and (rel.startswith(p + "/") or p.startswith(rel + "/"))
                                for p, row in states.items()):
        return {"result": "conflict", "reason": "path overlaps an archived or retired lifecycle reservation"}
    if action in {"save", "restore"} and legacy_related(rel, claims):
        return {"result": "conflict", "reason": "path overlaps a legacy backup reservation"}
    if action in {"save", "restore"} and (padding := req.get("approval_padding", 0)):
        if type(padding) is not int or not 1 <= padding <= 255:
            raise ValueError("invalid approval padding")
        if padded_name_exists(src, fields, padding) or padded_name_exists(bk, fields, padding):
            return {"result": "ambiguous approval", "reason": "a literal trailing-space name exists; use a JSON-quoted exact path"}
    if action == "restore":
        if entry is None:
            return {"result": "skipped", "reason": "no global verified entry"}
        backup_item = read_path(bk, fields)
        if backup_item is None:
            return {"result": "missing backup"}
        data, metadata = backup_item
        if len(data) != entry["size"] or digest(data) != entry["sha256"]:
            return {"result": "failed", "reason": "backup SHA-256 or size mismatch"}
        safe_text(fields, data)
        existing = read_path(src, fields)
        if existing is not None:
            existing_sha = digest(existing[0])
            if existing_sha == entry["sha256"]:
                return {"result": "unchanged"}
            if req.get("replace") != [entry["sha256"], existing_sha]:
                return {"result": "conflict", "reason": "existing destination differs and requires explicit replacement approval",
                        "backup_sha256": entry["sha256"], "destination_sha256": existing_sha}
            reject_open(existing[1])
            if time.time_ns() - existing[1].st_ctime_ns < 2_000_000_000:
                raise ValueError("existing destination is too recent for safe replacement")
        with directory(bk, fields[:-1]) as origin, directory(src, fields[:-1], create=True) as parent:
            def check():
                still_directory(bk, fields[:-1], origin)
                still_directory(src, fields[:-1], parent)
                still_at(origin, fields[-1], metadata)

            publish(parent, fields[-1], data, source=metadata, replace=existing is not None,
                    expected=existing[1] if existing else None,
                    check_source=check)
        return {"result": "restored", "replaced": existing is not None, "sha256": entry["sha256"]}

    if action == "inspect":
        return inspect(src, bk, fields, entry, req)

    source_item = read_path(src, fields, quiet=True, guard_open=True)
    if source_item is None:
        return {"result": "missing source"}
    data, original = source_item
    sha = digest(data)
    if sha != req.get("sha256"):
        return {"result": "skipped", "reason": "file differs from reviewed snapshot"}
    kind = file_kind(data, safe_text(fields, data))
    if (req.get("classification") != "KEEP" or kind == "unknown binary") and req.get("approved_keep") != sha:
        return {"result": "skipped", "reason": "uncertain or opaque file requires explicit KEEP approval"}
    current = read_path(bk, fields)
    if current is None and entry is not None:
        names = archive_names(bk)
        if names != req.get("archives", []):
            raise ValueError("archive names changed or were not authorized; review again")
        for name in names:
            # Any exact historical path is reason to review rather than silently recreate.
            if snapshot(bk, [name, *fields])["status"] != "missing":
                return {"result": "conflict", "reason": "possible historical retirement; reconcile with /tmp clean"}
    if current is not None:
        current_sha = digest(current[0])
        if entry is None and req.get("replace") != [sha, current_sha]:
            return {"result": "conflict", "reason": "untracked backup; no automatic adoption or replacement",
                    "source_sha256": sha, "destination_sha256": current_sha}
        if entry and entry["sha256"] == current_sha == sha:
            return {"result": "unchanged", "sha256": sha}
    if bk is None:
        # Do not create ~/tmp for a failed/ineligible request.
        return {"result": "needs backup root"}
    new = {**own, rel: {"backup": rel, "kind": kind, "size": len(data), "sha256": sha, "verified": True,
                        "saved_at": datetime.datetime.now(datetime.UTC).isoformat()}}
    encoded = (json.dumps({"version": 2, "files": new}, indent=2) + "\n").encode()
    if len(encoded) > LIMIT:
        raise ValueError("manifest would exceed size limit")
    with directory(src, fields[:-1]) as origin, directory(bk, fields[:-1], create=True) as parent:
        def check():
            still_directory(src, fields[:-1], origin)
            still_directory(bk, fields[:-1], parent)
            reject_open(original)
            still_at(origin, fields[-1], original)
            if manifest_meta is not None:
                still_at(bk, MANIFEST, manifest_meta)

        publish(parent, fields[-1], data, source=original, replace=current is not None,
                expected=current[1] if current else None,
                check_source=check)
    # A crash in this two-file commit window leaves the old manifest intact.
    # Restore fails its integrity check; a new save can repair a managed entry.
    publish(bk, MANIFEST, encoded, replace=doc is not None, expected=manifest_meta)
    return {"result": "saved", "replaced": current is not None, "sha256": sha}


def inspect(src, bk, fields, entry, req):
    rel = "/".join(fields)
    terms = keywords(req)
    # Sampling is independent of the copy budget. Never expose opaque content.
    sample = read_path(src, fields, sample=True)
    try:
        current = read_path(bk, fields)
        backup = backup_status(current, entry)
    except (OSError, ValueError) as error:
        current = None
        backup = f"unsafe or unexamined backup: {error}"
    if sample is None:
        return {"result": "missing source", "backup": backup}
    data, original = sample
    result = {"path": "/tmp/" + rel, "size": original.st_size, "mtime_ns": original.st_mtime_ns, "backup": backup,
              "path_matches": [v for k, v in terms.items() if k in rel.casefold()], "sample_bytes": len(data)}
    text = safe_text(fields, data, partial=len(data) < original.st_size)
    result["kind"] = file_kind(data, text)
    if original.st_size > COPY_LIMIT:
        result["copy_limit_exceeded"] = True
        result["sample_matches"] = [v for k, v in terms.items() if text is not None and k in text.casefold()]
        return result
    full, metadata = read_path(src, fields)
    if stamp(original) != stamp(metadata):
        raise ValueError("file changed during inspection")
    # Check beyond the preview before sending any text to the agent.
    safe_text(fields, full)
    sha = digest(full)
    if current is not None:
        current_sha = digest(current[0])
        result["backup_sha256"] = current_sha
        if entry and current_sha == entry["sha256"]:
            result["backup"] = "identical verified backup" if sha == current_sha else "source changed since verified backup"
    preview = text.encode()[:2200].decode(errors="ignore") if text is not None else None
    return {**result, "sha256": sha, "preview": preview, "preview_truncated": preview is not None and len(preview.encode()) < original.st_size,
            "sample_matches": [v for k, v in terms.items() if text is not None and k in text.casefold()]}


def execute(req, source=Path("/tmp"), home=None):
    action = req["action"]
    if action not in {"inventory", "discover", "legacy_list", "inspect", "save", "restore", "audit", "plan", "apply"}:
        raise ValueError("invalid operation")
    home = Path.home() if home is None else home
    if home.resolve(strict=True) != home or home == source or source in home.parents:
        raise ValueError("home must be canonical and outside the source root")
    with contextlib.ExitStack() as stack:
        src = os.open(source, DIR)
        stack.callback(os.close, src)
        if action == "discover":
            return discovery(src, req)
        if action in {"restore", "apply"}:
            root_meta = os.fstat(src)
            if root_meta.st_mode & 0o022 and not (root_meta.st_mode & stat.S_ISVTX and root_meta.st_uid in {0, os.getuid()}):
                raise ValueError("unsafe shared source root for restoration")
        home_fd = os.open(home, DIR)
        stack.callback(os.close, home_fd)
        trusted_dir(home_fd)
        persistent(home_fd)
        try:
            bk = stack.enter_context(directory(home_fd, ["tmp"]))
        except FileNotFoundError:
            bk = None
        if action == "save" and bk is None:
            result = handle(src, None, req)
            if result["result"] != "needs backup root":
                return result
            bk = stack.enter_context(directory(home_fd, ["tmp"], create=True))
        if bk is not None:
            persistent(bk)
            fcntl.flock(bk, fcntl.LOCK_EX if action in {"save", "restore", "apply"} else fcntl.LOCK_SH)
        return handle(src, bk, req)


if __name__ == "__main__":
    try:
        result = execute(json.load(sys.stdin))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        result = {"result": "conflict" if isinstance(exc, FileExistsError) else "failed", "reason": str(exc)}
    print(json.dumps(result))
