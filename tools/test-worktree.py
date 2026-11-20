"""Exercise worktree provisioning with temporary Git repos and mocked UI/AI tools."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "script/.local/bin/worktree.sh"
MOCK = """import json, os, sys
from pathlib import Path
name = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ["WORKTREE_TEST_CALLS"], "a") as stream:
    stream.write(json.dumps({"name": name, "args": args,
        "path": os.environ["PATH"],
        "sandbox_env": sorted(k for k in os.environ if k.startswith("WORKTREE_SANDBOX_"))}) + "\\n")
if name == "herdr":
    if "/".join(args[:2]) == os.environ.get("WORKTREE_TEST_FAIL"):
        sys.exit(1)
    if args[:2] == ["worktree", "open"]:
        print(json.dumps({"result": {
            "workspace": {"workspace_id": "workspace-test"},
            "root_pane": {"pane_id": "pane-test"}}}))
elif name == "opencode":
    print(json.dumps({"sessionID": "session-test"}))
"""


class WorktreeProvisioningTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="worktree-test-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.repo = self.root / "repository"
        self.data = self.root / "data"
        self.calls_path = self.root / "calls.jsonl"
        self.bin = self.root / "bin"
        self.mock_bin = self.root / "mock-bin"
        for path in (
            self.bin,
            self.mock_bin,
            self.root / "home",
            self.root / "hooks",
            self.root / "tmp",
        ):
            path.mkdir(parents=True)
        self.helper = self.bin / "worktree.sh"
        shutil.copy2(SOURCE, self.helper)
        for path in (
            self.mock_bin / "herdr",
            self.mock_bin / "opencode",
            self.mock_bin / "bwrap",
        ):
            path.write_text(f"#!{sys.executable}\n" + MOCK)
            path.chmod(0o755)
        self.env = dict(
            os.environ,
            HOME=str(self.root / "home"),
            XDG_DATA_HOME=str(self.data),
            TMPDIR=str(self.root / "tmp"),
            PATH=str(self.mock_bin) + os.pathsep + os.environ["PATH"],
            WORKTREE_TEST_CALLS=str(self.calls_path),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_COUNT="4",
        )
        for index, (key, value) in enumerate(
            (
                ("user.name", "Worktree Test"),
                ("user.email", "worktree-test@example.invalid"),
                ("core.fsmonitor", "false"),
                ("core.hooksPath", str(self.root / "hooks")),
            )
        ):
            self.env[f"GIT_CONFIG_KEY_{index}"] = key
            self.env[f"GIT_CONFIG_VALUE_{index}"] = value
        for key in (
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            "WORKTREE_TEST_FAIL",
        ):
            self.env.pop(key, None)
        self.git(
            "-c",
            "init.defaultBranch=main",
            "init",
            "--quiet",
            f"--template={self.root / 'hooks'}",
            str(self.repo),
        )
        self.git(
            "-C",
            str(self.repo),
            "commit",
            "--no-gpg-sign",
            "--allow-empty",
            "-qm",
            "Base",
        )

    def git(self, *args):
        return subprocess.run(
            ["/usr/bin/git", *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )

    def invoke(self, *options, dry_run=False, expected_code=0):
        command = ["bash", str(self.helper), "--repo", str(self.repo), "--json"]
        if dry_run:
            command.append("--dry-run")
        command.extend(["add", "feature/test", *options])
        result = subprocess.run(
            command,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(
            result.returncode, expected_code, result.stderr + result.stdout
        )
        return json.loads(result.stdout)

    def calls(self, name=None):
        calls = (
            [json.loads(line) for line in self.calls_path.read_text().splitlines()]
            if self.calls_path.exists()
            else []
        )
        return [call for call in calls if name is None or call["name"] == name]

    def assert_herdr_only(self, result):
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["herdr_workspace"], "workspace-test")
        self.assertNotIn("session", result)
        self.assertNotIn("session_id", result)
        self.assertNotIn("log", result)
        self.assertTrue(Path(result["worktree"]).is_dir())
        self.assertEqual(self.calls("opencode"), [])
        self.assertEqual(self.calls("bwrap"), [])
        calls = self.calls("herdr")
        self.assertEqual(
            [call["args"][:2] for call in calls],
            [["worktree", "open"]],
        )
        self.assertFalse((self.data / "worktrees/repository/.opencode").exists())
        args = calls[0]["args"]
        self.assertEqual(args[args.index("--path") + 1], result["worktree"])

    def test_default_opens_herdr_without_opencode(self):
        self.assert_herdr_only(self.invoke("--title", "Test task"))
        args = self.calls("herdr")[0]["args"]
        self.assertEqual(args[args.index("--label") + 1], "Test task")

    def test_explicit_herdr_only_overrides_session(self):
        self.assert_herdr_only(self.invoke("--session", "--herdr-only"))

    def test_detach_does_not_start_a_default_session(self):
        self.assert_herdr_only(self.invoke("--detach"))

    def test_no_session_preserves_git_only_behavior(self):
        result = self.invoke("--no-session")
        self.assertEqual(result["status"], "OK")
        self.assertTrue(Path(result["worktree"]).is_dir())
        self.assertNotIn("herdr_workspace", result)
        self.assertNotIn("session", result)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.data / "worktrees/repository/.opencode").exists())

    def test_explicit_session_still_initializes_and_launches(self):
        result = self.invoke("--session")
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["session_id"], "session-test")
        requests = self.calls("opencode")
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["args"][:2], ["run", "--pure"])
        args = requests[0]["args"]
        self.assertEqual(args[args.index("--dir") + 1], result["worktree"])
        self.assertEqual(self.calls("bwrap"), [])
        self.assertEqual(requests[0]["path"], self.env["PATH"])
        self.assertEqual(requests[0]["sandbox_env"], [])
        self.assertFalse((self.data / "worktrees/repository/.opencode").exists())
        start = self.calls("herdr")[-1]["args"]
        self.assertEqual(start[:2], ["agent", "start"])
        self.assertIn("session-test", start)

    def test_dry_runs_match_all_three_modes_without_side_effects(self):
        for options, herdr, session in (
            ((), True, False),
            (("--herdr-only",), True, False),
            (("--session",), True, True),
            (("--no-session",), False, False),
        ):
            with self.subTest(options=options):
                result = self.invoke(*options, dry_run=True)
                self.assertEqual(result["status"], "DRY_RUN")
                operations = "\n".join(result["operations"])
                self.assertEqual("herdr worktree open" in operations, herdr)
                self.assertNotIn("sandbox", operations)
                self.assertEqual("opencode run" in operations, session)
                self.assertEqual("herdr agent start" in operations, session)
                self.assertEqual("session" in result, session)
                self.assertEqual("herdr_workspace_title" in result, herdr)
                self.assertFalse(Path(result["worktree"]).exists())
                self.assertFalse(self.data.exists())
                self.assertEqual(self.calls(), [])

    def test_herdr_failure_preserves_worktree_without_starting_opencode(self):
        self.env["WORKTREE_TEST_FAIL"] = "worktree/open"
        result = self.invoke(expected_code=5)
        self.assertEqual(result["status"], "WORKTREE_CREATED_HERDR_FAILED")
        self.assertNotIn("herdr_workspace", result)
        self.assertTrue(Path(result["worktree"]).is_dir())
        self.assertEqual(self.calls("opencode"), [])
        self.assertEqual(len(self.calls("herdr")), 1)

    def test_merge_delete_preserves_session_runtime(self):
        result = self.invoke()
        runtime = self.data / "worktrees/repository/.opencode/feature/test"
        database = runtime / "data/opencode/opencode.db"
        database.parent.mkdir(parents=True)
        database.write_bytes(b"existing conversation history")
        self.git(
            "-C",
            result["worktree"],
            "commit",
            "--no-gpg-sign",
            "--allow-empty",
            "-qm",
            "Feature",
        )
        merged = subprocess.run(
            [
                "bash",
                str(self.helper),
                "--repo",
                str(self.repo),
                "--json",
                "--yes",
                "merge",
                "feature/test",
                "--target",
                "main",
                "--delete",
            ],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(merged.returncode, 0, merged.stderr + merged.stdout)
        self.assertFalse(Path(result["worktree"]).exists())
        self.assertEqual(database.read_bytes(), b"existing conversation history")

    def merge(self, *options):
        return subprocess.run(
            [
                "bash",
                str(self.helper),
                "--repo",
                str(self.repo),
                "--json",
                "merge",
                "feature/test",
                *options,
            ],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def test_merge_delete_still_requires_confirmation(self):
        added = self.invoke("--no-session")
        result = self.merge("--delete")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["status"], "CONFIRMATION_REQUIRED")
        self.assertTrue(Path(added["worktree"]).is_dir())

    def test_merge_conflict_preserves_state_and_unrelated_changes(self):
        added = self.invoke("--no-session")
        source = Path(added["worktree"])
        for checkout, contents in ((source, "feature\n"), (self.repo, "main\n")):
            (checkout / "conflict.txt").write_text(contents)
            self.git("-C", str(checkout), "add", "--", "conflict.txt")
            self.git(
                "-C", str(checkout), "commit", "--no-gpg-sign", "-qm", contents.strip()
            )
        (self.repo / "unrelated.txt").write_text("preserve this local work\n")
        result = self.merge("--keep")
        self.assertEqual(result.returncode, 6)
        self.assertEqual(json.loads(result.stdout)["status"], "MERGE_CONFLICT")
        self.git("-C", str(self.repo), "rev-parse", "--verify", "MERGE_HEAD")
        self.assertEqual(
            (self.repo / "unrelated.txt").read_text(), "preserve this local work\n"
        )
        self.assertTrue(source.is_dir())


if __name__ == "__main__":
    unittest.main()
