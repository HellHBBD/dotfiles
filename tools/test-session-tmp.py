import importlib.util
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "opencode/.config/opencode/scripts/session-tmp.py"
SPEC = importlib.util.spec_from_file_location("session_tmp", SOURCE)
TMP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TMP)
A = "ses_" + "a" * 26
B = "ses_" + "b" * 26
REL = "nested/report.md"


class SessionTmpTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir="/tmp/opencode")
        self.addCleanup(scratch.cleanup)
        base = Path(scratch.name)
        self.source, self.home = base / "source", base / "home"
        self.source.mkdir()
        self.home.mkdir()
        self.backup = self.home / "tmp"
        self.report = self.source / REL
        self.report.parent.mkdir()
        self.report.write_text("Retain this analysis.\n")
        self.sha = TMP.digest(self.report.read_bytes())
        # Avoid sleeps; the quiet-age rule itself is tested without this clock.
        self.clock = patch.object(TMP.time, "time_ns", return_value=self.report.stat().st_ctime_ns + 10**12)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        # /tmp is volatile on this host. Keep fixtures there while exercising
        # real file operations; test production persistence separately.
        persistence = patch.object(TMP, "persistent")
        persistence.start()
        self.addCleanup(persistence.stop)

    def run_op(self, action, session=A, rel=REL, **extras):
        request = {"action": action, "session": session, "path": "/tmp/" + rel, **extras}
        return TMP.execute(request, self.source, self.home)

    def save(self, session=A, **extras):
        return self.run_op("save", session, **{"classification": "KEEP", "sha256": self.sha, **extras})

    def change_source(self, data):
        self.report.write_bytes(data)
        self.sha = TMP.digest(data)

    def plan(self, mode, operation, *more, **extras):
        selections = [{"operation": operation, "path": "/tmp/" + REL}, *more]
        req = {"mode": mode, "task": "Nested report task", "selections": selections,
               "archives": sorted(p.name for p in self.backup.glob("backup-*")), **extras}
        return req, self.run_op("plan", **req)

    def apply(self, req, plan, **extras):
        return self.run_op("apply", **{**req, "approval": plan["plan_id"], **extras})

    def archive(self):
        req, plan = self.plan("backup", "ARCHIVE")
        name = "backup-20261123-130000"
        self.assertEqual("applied", self.apply(req, plan, archive=name)["result"])
        return self.backup / name / REL

    def test_task_archive_nested_paths_is_independent_and_skips_identical(self):
        self.save()
        second = self.source / "nested/second.json"
        second.write_text("{}")
        self.run_op("save", rel="nested/second.json", classification="KEEP", sha256=TMP.digest(b"{}"))
        req, plan = self.plan("backup", "ARCHIVE", {"operation": "ARCHIVE", "path": "/tmp/nested/second.json"})
        self.assertEqual("Nested report task", plan["task"])
        self.assertEqual(2, len(plan["rows"]))
        self.assertFalse((self.backup / TMP.LIFECYCLE).exists())
        name = "backup-20261123-130000"
        result = self.apply(req, plan, archive=name)
        self.assertEqual("applied", result["result"])
        archived = self.backup / name / REL
        active = self.backup / REL
        self.assertEqual(archived.read_bytes(), active.read_bytes())
        self.assertNotEqual(archived.stat().st_ino, active.stat().st_ino)
        self.assertEqual(active.read_bytes(), self.report.read_bytes())
        self.assertEqual((self.backup / name / "nested/second.json").read_text(), "{}")
        req, plan = self.plan("backup", "ARCHIVE")
        self.assertIn("identical", self.apply(req, plan, archive=name)["completed"][0]["steps"][0])
        archived.write_text("different archived data")
        req, plan = self.plan("backup", "ARCHIVE")
        with self.assertRaises(FileExistsError):
            self.apply(req, plan, archive=name)
        self.assertEqual(archived.read_text(), "different archived data")
        self.assertEqual(self.save()["result"], "unchanged")

    def test_interrupted_archive_is_recoverable_and_active_corruption_blocks_plan(self):
        self.save()
        req, plan = self.plan("backup", "ARCHIVE")
        name = "backup-20261123-130000"
        with patch.object(TMP, "publish", side_effect=OSError("injected write failure")):
            self.assertEqual(self.apply(req, plan, archive=name)["result"], "incomplete")
        self.assertTrue(self.report.exists())
        self.assertTrue((self.backup / REL).exists())
        req, plan = self.plan("backup", "ARCHIVE")
        self.assertEqual(self.apply(req, plan, archive="backup-20261123-130001")["result"], "applied")
        (self.backup / REL).write_text("bad bytes")
        with self.assertRaisesRegex(ValueError, "no longer eligible"):
            self.plan("backup", "ARCHIVE")

    def test_audit_and_plan_read_only_and_cleanup_requires_exact_approval(self):
        self.save()
        backup = self.backup / REL
        manifest = self.backup / TMP.MANIFEST
        before = tuple(p.stat() for p in (self.report, backup, manifest, self.backup))
        review = self.run_op("audit")
        self.assertEqual(review["state"], "ACTIVE")
        req, plan = self.plan("clean", "CLEAN_SOURCE")
        self.assertEqual(plan["source_bytes"], self.report.stat().st_blocks * 512)
        self.assertEqual(plan["persistent_net_bytes"], 0)
        for a, b in zip(before, (p.stat() for p in (self.report, backup, manifest, self.backup)), strict=True):
            self.assertEqual(a, b)
        with self.assertRaisesRegex(ValueError, "missing or stale"):
            self.apply(req, plan, approval=None)
        with self.assertRaisesRegex(ValueError, "workflow-stopped"):
            self.apply(req, plan)
        # Same bytes in a new inode are stale as well.
        data = self.report.read_bytes()
        self.report.unlink()
        self.report.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "missing or stale"):
            self.apply(req, plan, confirmed_idle=True)
        req, plan = self.plan("clean", "CLEAN_SOURCE")
        self.assertEqual(self.apply(req, plan, confirmed_idle=True)["result"], "applied")
        self.assertFalse(self.report.exists())
        self.assertEqual(backup.read_bytes(), data)
        self.assertFalse((self.backup / TMP.LIFECYCLE).exists())

    def test_changed_recovery_or_open_target_aborts_entire_cleanup(self):
        self.save()
        second = self.source / "nested/second.json"
        second.write_text("{}")
        self.run_op("save", rel="nested/second.json", classification="KEEP", sha256=TMP.digest(b"{}"))
        req, plan = self.plan("clean", "CLEAN_SOURCE", {"operation": "CLEAN_SOURCE", "path": "/tmp/nested/second.json"})
        # Inject an observable open-handle failure for the second selected file.
        def reject(st):
            if st.st_ino == second.stat().st_ino:
                raise ValueError("open process handle")

        with patch.object(TMP, "reject_open", side_effect=reject), self.assertRaisesRegex(ValueError, "open process handle"):
            self.apply(req, plan, confirmed_idle=True)
        self.assertTrue(self.report.exists())
        second.write_text("changed during review")
        with self.assertRaisesRegex(ValueError, "no longer eligible"):
            self.apply(req, plan, confirmed_idle=True)
        self.assertTrue(self.report.exists())

    def test_retirement_reconciliation_and_reactivation(self):
        self.save()
        archived = self.archive()
        req, plan = self.plan("clean", "RETIRE_ACTIVE")
        self.assertEqual(self.apply(req, plan)["result"], "applied")
        self.assertFalse((self.backup / REL).exists())
        self.assertTrue(self.report.exists())
        self.assertEqual(self.save()["result"], "skipped")
        self.assertEqual(self.run_op("restore")["result"], "skipped")
        self.assertEqual(self.run_op("save", rel=REL + "/child.txt")["result"], "conflict")
        self.assertEqual(self.run_op("audit", archives=[archived.parents[1].name])["state"], "ARCHIVED")
        req, plan = self.plan("clean", "REACTIVATE")
        self.assertEqual(self.apply(req, plan)["result"], "applied")
        self.assertEqual(self.save()["result"], "unchanged")
        (self.backup / REL).unlink()
        names = [archived.parents[1].name]
        self.assertEqual(self.save(archives=names)["result"], "conflict")
        req, plan = self.plan("clean", "RECONCILE")
        self.assertEqual(self.apply(req, plan)["result"], "applied")
        self.change_source(b"new review revision")
        self.assertEqual(self.save()["result"], "skipped")
        old_archive = archived.read_bytes()
        req, plan = self.plan("clean", "REACTIVATE")
        self.assertEqual(self.apply(req, plan)["result"], "applied")
        self.assertEqual(self.save()["result"], "unchanged")
        self.assertEqual(archived.read_bytes(), old_archive)

    def test_combined_cleanup_preserves_archive_and_rejects_stale_recovery(self):
        self.save()
        archived = self.archive()
        names = [archived.parents[1].name]
        req, plan = self.plan("clean", "CLEAN_BOTH")
        original = archived.read_bytes()
        archived.write_text("corrupt")
        with self.assertRaisesRegex(ValueError, "no longer eligible"):
            self.apply(req, plan, confirmed_idle=True)
        self.assertTrue(self.report.exists())
        archived.write_bytes(original)
        req, plan = self.plan("clean", "CLEAN_BOTH")
        self.assertEqual(self.apply(req, plan, confirmed_idle=True)["result"], "applied")
        self.assertFalse(self.report.exists())
        self.assertFalse((self.backup / REL).exists())
        self.assertEqual(archived.read_bytes(), original)
        archived.unlink()
        review = self.run_op("audit", archives=names)
        self.assertEqual(review["state"], "ARCHIVED")
        self.assertIn("missing", review["discrepancies"][0])
        self.assertEqual(self.run_op("restore")["result"], "skipped")

    def test_interrupted_retirement_remains_restricted_and_can_finish(self):
        self.save()
        self.archive()
        req, plan = self.plan("clean", "RETIRE_ACTIVE")
        with patch.object(TMP, "unlink_checked", side_effect=OSError("injected interruption")):
            result = self.apply(req, plan)
        self.assertEqual(result["failed"]["steps"], ["ARCHIVED recorded"])
        self.assertTrue((self.backup / REL).exists())
        self.assertEqual(self.run_op("restore")["result"], "skipped")
        req, plan = self.plan("clean", "RETIRE_ACTIVE")
        self.assertEqual(self.apply(req, plan)["result"], "applied")
        self.assertFalse((self.backup / REL).exists())

    def test_interrupted_reactivation_after_manifest_publication_stays_restricted(self):
        self.save()
        archived = self.archive()
        req, plan = self.plan("clean", "RETIRE_ACTIVE")
        self.apply(req, plan)
        self.change_source(b"New revision after retirement.\n")
        req, plan = self.plan("clean", "REACTIVATE")
        publish = TMP.publish

        def interrupted(parent, name, data, **kwargs):
            if name == TMP.LIFECYCLE and b'"ACTIVE"' in data:
                raise OSError("injected after manifest update")
            return publish(parent, name, data, **kwargs)

        with patch.object(TMP, "publish", side_effect=interrupted):
            result = self.apply(req, plan)
        self.assertIn("new revision registered in manifest", result["failed"]["steps"])
        self.assertEqual(self.save()["result"], "skipped")
        self.assertEqual(self.run_op("restore")["result"], "skipped")
        req, plan = self.plan("clean", "REACTIVATE")
        self.assertEqual(self.apply(req, plan)["result"], "applied")
        self.assertEqual(self.save()["result"], "unchanged")
        self.assertEqual(archived.read_text(), "Retain this analysis.\n")

    def test_concurrent_retirement_approvals_cannot_both_apply(self):
        self.save()
        self.archive()
        req, plan = self.plan("clean", "RETIRE_ACTIVE")

        def attempt():
            try:
                return self.apply(req, plan)["result"]
            except ValueError:
                return "refused"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: attempt(), range(2)))
        self.assertCountEqual(results, ["applied", "refused"])
        self.assertEqual(self.save()["result"], "skipped")

    def test_reserved_archives_and_ambiguous_files_are_ineligible(self):
        self.save()
        archived = self.archive()
        reserved = str(archived.relative_to(self.backup))
        self.assertEqual(self.run_op("restore", rel=reserved)["result"], "skipped")
        self.assertEqual(self.run_op("save", rel=reserved)["result"], "skipped")
        self.report.unlink()
        self.report.symlink_to(archived)
        review = self.run_op("audit", archives=[archived.parents[1].name])
        self.assertEqual(review["source"]["status"], "unsafe")
        self.assertNotIn("CLEAN_SOURCE", review["operations"])
        self.assertEqual(self.run_op("audit", rel="other", archives=[archived.parents[1].name])["operations"], [])

    def test_status_does_not_create_or_change_files_or_atime(self):
        before = self.report.stat()
        self.assertFalse(self.run_op("inventory")["manifest"])
        info = self.run_op("inspect")
        self.assertEqual(info["sha256"], self.sha)
        self.assertEqual(info["backup"], "missing")
        self.assertFalse(self.backup.exists())
        self.assertEqual(before, self.report.stat())
        self.assertEqual(before.st_atime_ns, self.report.stat().st_atime_ns)

    def test_save_and_restore_preserve_paths_and_are_idempotent(self):
        before = self.report.stat()
        self.assertEqual(self.save()["result"], "saved")
        self.assertEqual(before, self.report.stat())
        backup = self.backup / REL
        self.assertEqual(backup.read_bytes(), self.report.read_bytes())
        self.assertEqual(backup.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(self.save()["result"], "unchanged")
        self.report.unlink()
        self.report.parent.rmdir()
        self.assertEqual(self.run_op("restore", B)["result"], "restored")
        self.assertEqual(self.report.read_bytes(), backup.read_bytes())
        self.assertEqual(self.run_op("restore")["result"], "unchanged")
        self.report.write_text("different")
        self.assertEqual(self.run_op("restore")["result"], "conflict")
        self.assertEqual(self.report.read_text(), "different")

    def test_untracked_backup_is_never_adopted_or_replaced(self):
        old = self.backup / REL
        old.parent.mkdir(parents=True)
        old.write_bytes(self.report.read_bytes())
        self.assertEqual(self.save()["result"], "conflict")
        self.assertFalse(self.run_op("inventory")["manifest"])
        old.write_text("valuable older data")
        self.assertEqual(self.save()["result"], "conflict")
        self.assertEqual(old.read_text(), "valuable older data")
        self.assertEqual(self.save(replace=[self.sha, "0" * 64])["result"], "conflict")
        self.assertTrue(self.save(replace=[self.sha, TMP.digest(b"valuable older data")])["replaced"])

    def test_concurrent_saves_across_sessions_keep_both_records(self):
        second = self.source / "second"
        second.write_text("second report")
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(self.save, A)
            b = pool.submit(self.run_op, "save", B, "second", classification="KEEP", sha256=TMP.digest(b"second report"))
        self.assertEqual([a.result()["result"], b.result()["result"]], ["saved", "saved"])
        self.assertEqual(self.run_op("inventory", B)["managed_count"], 2)

    def test_restore_checks_integrity_and_missing_backup(self):
        self.save()
        path = self.backup / REL
        path.write_text("corrupt data")
        self.report.unlink()
        self.assertEqual(self.run_op("restore")["result"], "failed")
        self.assertFalse(self.report.exists())
        path.unlink()
        self.assertEqual(self.run_op("restore")["result"], "missing backup")

    def test_replace_managed_backup_updates_manifest_and_preserves_source(self):
        self.save()
        destination = self.backup / REL
        destination.write_text("independently changed backup")
        self.change_source(b"second revision")
        source_before = self.report.stat()
        self.assertTrue(self.save()["replaced"])
        self.assertEqual(self.report.stat(), source_before)
        self.assertEqual(destination.read_bytes(), b"second revision")
        self.change_source(b"third revision")
        self.assertTrue(self.save()["replaced"])
        manifest = TMP.json.loads((self.backup / TMP.MANIFEST).read_text())
        self.assertEqual(manifest["files"][REL]["sha256"], self.sha)
        self.assertEqual(self.save()["result"], "unchanged")
        self.assertEqual(self.save(B)["result"], "unchanged")

    def test_replace_restore_requires_exact_approval_and_preserves_backup(self):
        self.save()
        backup = self.backup / REL
        manifest = self.backup / TMP.MANIFEST
        before = (backup.read_bytes(), manifest.read_bytes())
        self.change_source(b"local working changes")
        self.assertEqual(self.run_op("restore", replace=[TMP.digest(before[0]), "0" * 64])["result"], "conflict")
        self.assertEqual(self.run_op("restore")["result"], "conflict")
        self.assertTrue(self.run_op("restore", B, replace=[TMP.digest(before[0]), self.sha])["replaced"])
        self.assertEqual(self.report.read_bytes(), before[0])
        self.assertEqual((backup.read_bytes(), manifest.read_bytes()), before)

    def test_restoring_rejects_an_open_target(self):
        original = self.save()["sha256"]
        self.change_source(b"edited")
        # Hold an actual handle in another process (the inspector skips itself).
        import subprocess

        with self.report.open("rb") as stream, subprocess.Popen(
            ["sleep", "10"], pass_fds=(stream.fileno(),)
        ) as process:
            try:
                with self.assertRaisesRegex(ValueError, "open process handle"):
                    self.run_op("restore", replace=[original, self.sha])
                with self.assertRaisesRegex(ValueError, "open process handle"):
                    self.save()
            finally:
                process.terminate()
        self.assertEqual(self.report.read_bytes(), b"edited")

    def test_bounded_discovery_is_case_insensitive_and_read_only(self):
        search = {"scope": "/tmp", "keywords": ["EXPERIMENT42", "calibration"]}
        (self.source / "experiment42-report.md").write_text("report")
        (self.source / "output.json").write_bytes(b"CALIBRATION\n" + b"x" * (2 * TMP.LIMIT))
        (self.source / "later.txt").write_bytes(b"x" * TMP.SAMPLE + b"experiment42")
        (self.source / ".experiment42-env").write_text("experiment42")
        (self.source / "experiment42-run").mkdir()
        (self.source / "node-compile-cache").mkdir()
        (self.source / "experiment42-link").symlink_to(self.source / "output.json")
        (self.source / ".hidden").mkdir()
        (self.source / ".hidden" / "data").write_text("not a keyword")
        (self.source / "Pipfile.lock").write_text("project dependency record")
        (self.source / "unreadable").mkdir(mode=0)
        if os.getuid() != 0:
            with self.assertRaises(PermissionError):
                self.run_op("discover", scope="/tmp/unreadable")
        before = {p.name: p.stat(follow_symlinks=False).st_atime_ns for p in self.source.iterdir()}
        listing = self.run_op("discover", **search)
        self.assertFalse(listing["limited"])
        entries = {e["path"]: e["kind"] for e in listing["entries"]}
        self.assertEqual(entries["/tmp/.hidden"], "directory")
        self.assertEqual(entries["/tmp/experiment42-link"], "excluded")
        self.assertEqual(entries["/tmp/node-compile-cache"], "excluded")
        self.assertEqual(entries["/tmp/Pipfile.lock"], "file")
        self.assertEqual(self.run_op("discover", scope="/tmp/.hidden")["entries"][0]["path"], "/tmp/.hidden/data")
        inspected = self.run_op("inspect", B, "output.json", keywords=search["keywords"])
        self.assertEqual(inspected["sample_matches"], ["calibration"])
        self.assertEqual(inspected["sample_bytes"], TMP.SAMPLE)
        self.assertEqual(self.run_op("inspect", rel="later.txt", keywords=search["keywords"])["sample_matches"], [])
        with self.assertRaisesRegex(ValueError, "cache"):
            self.run_op("discover", **{**search, "scope": "/tmp/node-compile-cache"})
        self.assertEqual(before, {p.name: p.stat(follow_symlinks=False).st_atime_ns for p in self.source.iterdir()})
        self.assertFalse(self.backup.exists())

    def test_over_budget_file_is_reported_with_bounded_content_matching(self):
        self.report.write_bytes(b"CALIBRATION\n" + b"x" * (2 * TMP.SAMPLE))
        with (patch.object(TMP, "COPY_LIMIT", TMP.SAMPLE),
              patch.object(TMP, "safe_text", wraps=TMP.safe_text) as inspected):
            info = self.run_op("inspect", keywords=["calibration"])
        self.assertEqual(len(inspected.call_args.args[1]), TMP.SAMPLE)
        self.assertTrue(info["copy_limit_exceeded"])
        self.assertEqual(info["sample_matches"], ["calibration"])
        self.assertNotIn("sha256", info)
        self.assertNotIn("preview", info)
        self.assertFalse(self.backup.exists())

    def test_binary_and_uncertain_artifact_approval(self):
        binary = b"\x89PNG\r\n\x1a\n\0" + b"x" * (2 * TMP.LIMIT)
        self.change_source(binary)
        self.assertEqual(self.run_op("inspect")["kind"], "PNG image")
        self.assertEqual(self.save(classification="UNCERTAIN")["result"], "skipped")
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.save()["result"], "saved")
        self.report.unlink()
        self.assertEqual(self.run_op("restore")["sha256"], self.sha)
        self.assertEqual(self.report.read_bytes(), binary)
        self.change_source(b"\0unknown binary")
        self.assertEqual(self.save()["result"], "skipped")
        self.assertEqual(self.save(classification="UNCERTAIN", approved_keep=self.sha)["result"], "saved")

    def test_invalid_paths_and_unsafe_files(self):
        with self.assertRaises(ValueError):
            self.run_op("inspect", rel="../report.md")
        self.report.unlink()
        self.report.symlink_to("/etc/passwd")
        with self.assertRaises(ValueError):
            self.save()
        self.report.unlink()
        os.mkfifo(self.report)
        with self.assertRaises(ValueError):
            self.save()
        self.report.unlink()
        self.report.parent.rmdir()
        self.report.parent.symlink_to(self.home)
        with self.assertRaises(OSError):
            self.save()

    def test_missing_stale_and_sensitive_sources(self):
        self.assertEqual(self.run_op("restore")["result"], "skipped")
        self.assertEqual(self.save(sha256="0" * 64)["result"], "skipped")
        self.report.write_text("password = example-fixture-value")
        with self.assertRaisesRegex(ValueError, "sensitive"):
            self.run_op("inspect")
        with self.assertRaisesRegex(ValueError, "sensitive"):
            self.save(sha256=TMP.digest(b"password = example-fixture-value"))
        self.report.unlink()
        self.assertEqual(self.save()["result"], "missing source")

    def test_failed_manifest_publication_never_registers_or_adopts_copy(self):
        publish = TMP.publish

        def fail_manifest(parent, name, data, **options):
            if name == TMP.MANIFEST:
                raise OSError("simulated interruption before manifest publication")
            return publish(parent, name, data, **options)

        with (patch.object(TMP, "publish", side_effect=fail_manifest),
              self.assertRaisesRegex(OSError, "simulated interruption")):
            self.save()
        self.assertTrue((self.backup / REL).exists())
        self.assertFalse(self.run_op("inventory")["manifest"])
        self.assertEqual(self.run_op("restore")["result"], "skipped")
        self.assertEqual(self.save()["result"], "conflict")
        self.assertFalse(self.run_op("inventory")["manifest"])

    def test_inventory_paginates_without_writing(self):
        paths = {f"/tmp/nested/{i}.txt" for i in range(TMP.PAGE + 4)}
        for p in paths:
            (self.source / p[5:]).touch()
        first = self.run_op("discover", scope="/tmp/nested")
        second = self.run_op("discover", scope="/tmp/nested", offset=first["next_offset"], revision=first["revision"])
        self.assertEqual({entry["path"] for entry in first["entries"] + second["entries"]}, paths | {"/tmp/" + REL})
        self.assertIsNone(second["next_offset"])
        with patch.object(TMP, "DIR_LIMIT", 4):
            clipped = self.run_op("discover", scope="/tmp/nested")
        self.assertTrue(clipped["limited"])
        self.assertEqual(clipped["listed_bound"], 4)
        (self.source / "nested/changed").touch()
        with self.assertRaisesRegex(ValueError, "directory changed"):
            self.run_op("discover", scope="/tmp/nested", offset=first["next_offset"], revision=first["revision"])
        self.assertFalse(self.backup.exists())

    def test_legacy_conflicts_are_reported_and_untouched(self):
        (self.backup / REL).parent.mkdir(parents=True)
        (self.backup / REL).write_bytes(b"historical copy")
        names = [f"{TMP.PREFIX}{x}.json" for x in [A, B]]
        for session, name in zip([A, B], names, strict=True):
            doc = {"version": 1, "session": session, "files": {REL: {"verified": True, "size": 15,
                   "sha256": TMP.digest(session.encode()), "saved_at": "fixture"}}}
            (self.backup / name).write_text(TMP.json.dumps(doc))
        before = [(self.backup / name).read_bytes() for name in names]
        self.assertTrue(self.run_op("inventory", legacy=names)["records"][0]["legacy_hash_conflict"])
        self.assertEqual(self.save(legacy=names, replace=[self.sha, TMP.digest(b"historical copy")])["result"], "conflict")
        self.assertEqual(self.run_op("restore", legacy=names)["result"], "conflict")
        self.assertEqual((self.backup / REL).read_bytes(), b"historical copy")
        self.assertEqual([(self.backup / name).read_bytes() for name in names], before)
        other = self.source / "new"
        other.write_bytes(b"new report")
        self.assertEqual(self.run_op("save", rel="new", legacy=names, classification="KEEP",
                                    sha256=TMP.digest(other.read_bytes()))["result"], "saved")

    def test_changed_source_during_staging_leaves_old_backup_and_manifest(self):
        self.save()
        backup = self.backup / REL
        manifest = self.backup / TMP.MANIFEST
        before = (backup.read_bytes(), manifest.read_bytes())
        self.change_source(b"new revision")
        publish = TMP.publish

        def modify_source(parent, name, data, **options):
            self.report.write_bytes(b"changed while saving")
            return publish(parent, name, data, **options)

        with (
            patch.object(TMP, "publish", side_effect=modify_source),
            self.assertRaisesRegex(ValueError, "changed during staging"),
        ):
            self.save()
        self.assertEqual((backup.read_bytes(), manifest.read_bytes()), before)

    def test_interrupted_overwrite_fails_closed_and_can_be_retried(self):
        self.save()
        manifest = self.backup / TMP.MANIFEST
        before = manifest.read_bytes()
        self.change_source(b"new revision")
        publish = TMP.publish

        def fail_manifest(parent, name, data, **options):
            if name == TMP.MANIFEST:
                raise OSError("interrupted")
            return publish(parent, name, data, **options)

        with (
            patch.object(TMP, "publish", side_effect=fail_manifest),
            self.assertRaisesRegex(OSError, "interrupted"),
        ):
            self.save()
        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual(self.run_op("restore")["result"], "failed")
        self.assertEqual(self.save()["result"], "saved")


if __name__ == "__main__":
    unittest.main(verbosity=2)
