"""Test resource policies and launch arguments without running workloads."""

import importlib.machinery
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "script/.local/bin/guard-run"
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("guard_run", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
guard = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = guard
loader.exec_module(guard)
GIB = guard.GIB


def resources(cpus=24, ram=64, available=60, swap=4):
    return guard.Resources(
        cpus, cpus * 100, ram * GIB, available * GIB, swap * GIB, swap * GIB
    )


def limits(hardware=None, *arguments):
    return guard.calculate(
        hardware or resources(), guard.parser().parse_args(arguments)
    )


class PolicyTests(unittest.TestCase):
    def test_three_hardware_profiles(self):
        for cpus, ram, jobs, quota in (
            (8, 8, 2, 720),
            (20, 16, 4, 1800),
            (24, 64, 19, 2160),
        ):
            with self.subTest(cpus=cpus, ram=ram):
                result = limits(resources(cpus, ram, ram - 1))
                self.assertEqual(result["jobs"], jobs)
                self.assertEqual(result["cpu_quota"], quota)
                self.assertEqual(
                    result["memory_max"], min(ram * GIB * 75 // 100, (ram - 3) * GIB)
                )

    def test_available_memory_reduces_jobs(self):
        result = limits(resources(24, 64, 6))
        self.assertEqual(result["memory_max"], 4 * GIB)
        self.assertEqual(result["jobs"], 1)
        self.assertEqual(result["cpu_quota"], 2160)

    def test_low_available_memory_fails(self):
        with self.assertRaisesRegex(ValueError, "insufficient"):
            limits(resources(24, 64, 2))

    def test_no_swap(self):
        self.assertEqual(limits(resources(swap=0))["swap_max"], 0)

    def test_swap_cap_and_remaining_budget(self):
        self.assertEqual(limits(resources(swap=32))["swap_max"], 2 * GIB)
        hardware = guard.Resources(8, 800, 16 * GIB, 12 * GIB, 4 * GIB, 64 * guard.MIB)
        self.assertEqual(limits(hardware)["swap_max"], 64 * guard.MIB)

    def test_memory_override_recalculates_dependents(self):
        result = limits(None, "--memory-max", "10G", "--memory-per-job", "3G")
        self.assertEqual(result["memory_max"], 10 * GIB)
        self.assertEqual(result["memory_high"], 8 * GIB)
        self.assertEqual(result["jobs"], 2)

    def test_cpu_override_recalculates_jobs(self):
        self.assertEqual(limits(None, "--cpu-quota", "200%")["jobs"], 2)

    def test_explicit_jobs_and_existing_maintenance_flags(self):
        result = limits(
            None,
            "--jobs",
            "2",
            "--cpu-quota",
            "200%",
            "--memory-high",
            "2G",
            "--memory-max",
            "4G",
            "--swap-max",
            "512M",
        )
        self.assertEqual(result["jobs"], 2)
        self.assertEqual(result["memory_high"], 2 * GIB)
        self.assertEqual(result["swap_max"], 512 * guard.MIB)
        self.assertEqual(limits(None, "--jobs", "32")["jobs"], 32)

    def test_invalid_memory_relationship_and_zero_per_job(self):
        for arguments in (
            ("--memory-high", "5G", "--memory-max", "4G"),
            ("--memory-max", "0"),
            ("--memory-per-job", "0"),
        ):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                limits(None, *arguments)

    def test_binary_units(self):
        self.assertEqual(guard.size("1.5GiB"), 3 * GIB // 2)
        self.assertEqual(guard.size("512M"), 512 * guard.MIB)
        self.assertEqual(guard.size("1024"), 1024)

    def test_single_cpu_and_fractional_quota(self):
        self.assertEqual(limits(resources(1, 8, 7))["jobs"], 1)
        hardware = guard.Resources(8, 50, 8 * GIB, 7 * GIB, 0, 0)
        result = limits(hardware)
        self.assertEqual((result["cpu_quota"], result["jobs"]), (45, 1))


class CgroupTests(unittest.TestCase):
    def test_nested_limits_and_both_launch_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            parent = root / "user.slice"
            caller = parent / "session.scope"
            target = parent / "user.service/app.slice"
            caller.mkdir(parents=True)
            target.mkdir(parents=True)
            (parent / "memory.max").write_text(str(16 * GIB))
            (parent / "memory.current").write_text(str(6 * GIB))
            (parent / "cpu.max").write_text("800000 100000")
            (target / "memory.high").write_text(str(8 * GIB))
            (target / "memory.current").write_text(str(2 * GIB))
            (target / "cpu.max").write_text("250000 100000")
            (target / "memory.swap.max").write_text(str(GIB))
            (target / "memory.swap.current").write_text(str(GIB // 2))
            (caller / "memory.max").write_text("max")
            directories = guard.cgroup_directories(
                root,
                ["/user.slice/session.scope", "/user.slice/user.service/app.slice"],
            )
            self.assertEqual(directories.count(parent), 1)
            hardware = guard.apply_cgroup_limits(resources(), directories)
            self.assertEqual(
                (hardware.cpu_percent, hardware.total, hardware.available),
                (250, 8 * GIB, 6 * GIB),
            )
            result = limits(hardware)
            self.assertEqual((result["jobs"], result["cpu_quota"]), (1, 225))
            self.assertEqual(result["memory_max"], 4 * GIB)
            self.assertEqual(result["swap_max"], GIB // 2)

    def test_cgroup_path_cannot_escape_mount(self):
        with self.assertRaises(ValueError):
            guard.cgroup_directories(Path("/sys/fs/cgroup"), ["/../../etc"])


class LaunchTests(unittest.TestCase):
    def test_preserve_arguments_environment_and_working_directory_option(self):
        command = ["timeout", "120s", "bash", "-c", "printf '%s' 'a b; $HOME'"]
        assignments = ["CFLAGS=-O2 -pipe", "CARGO_BUILD_JOBS=3", "EMPTY="]
        argv = guard.command_argv(limits(), assignments, command)
        self.assertEqual(argv[-len(command) :], command)
        self.assertIn("--same-dir", argv)
        self.assertIn("--slice=app.slice", argv)
        self.assertIn("OOMPolicy=kill", argv)
        self.assertIn("CPUQuota=2160%", argv)
        self.assertIn("--setenv=CFLAGS=-O2 -pipe", argv)
        self.assertGreater(
            argv.index("--setenv=CARGO_BUILD_JOBS=3"),
            argv.index("--setenv=CARGO_BUILD_JOBS=19"),
        )

    def test_main_executes_exact_argv(self):
        with (
            patch.object(guard, "detect_resources", return_value=resources()),
            patch.object(guard.os, "geteuid", return_value=1000),
            patch.object(guard.shutil, "which", return_value="/usr/bin/systemd-run"),
            patch.object(guard.os, "execvp") as execute,
        ):
            guard.main(["--jobs", "3", "--", "A=a b", "printf", "%s", "x y"])
        argv = execute.call_args.args[1]
        self.assertIn("--setenv=A=a b", argv)
        self.assertIn("--setenv=MAKEFLAGS=-j3", argv)
        self.assertEqual(argv[-3:], ["printf", "%s", "x y"])

    def test_show_limits_does_not_launch_service(self):
        with (
            patch.object(guard, "detect_resources", return_value=resources()),
            patch.object(guard.os, "execvp") as execute,
            patch("builtins.print") as output,
        ):
            self.assertEqual(guard.main(["--jobs=3", "--show-limits"]), 0)
        execute.assert_not_called()
        self.assertIn(unittest.mock.call("--jobs: 3 [CLI]"), output.call_args_list)

    def test_usage_errors_before_detection(self):
        for arguments in (
            ["--", "ONLY=value"],
            ["--jobs", "0", "--", "true"],
            ["--show-limits", "--", "true"],
            ["--cpu-quota", "no", "--", "true"],
            ["--memory-max", "infinity", "--", "true"],
            ["--jobs", "2"],
        ):
            with (
                self.subTest(arguments=arguments),
                patch.object(guard, "detect_resources") as detect,
                patch("sys.stderr"),
                self.assertRaises(SystemExit) as error,
            ):
                guard.main(arguments)
            self.assertEqual(error.exception.code, 2)
            detect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
