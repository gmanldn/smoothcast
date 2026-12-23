"""Wine lifecycle guard tests; never start Wine or a real desktop from pytest."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import smoke_wine_msi as wine  # noqa: E402


class WineGuardTests(unittest.TestCase):
    def test_requires_hosted_linux_and_full_sha(self):
        env = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
               "RUNNER_OS": "Linux", "SMOOTHCAST_TEST_CONTEXT": "1",
               "DISPLAY": ":99", "GITHUB_SHA": "a" * 40}
        with patch.object(sys, "platform", "linux"):
            wine.require_hosted(env)
            for key in env:
                with self.subTest(key=key), self.assertRaises(wine.InstallerError):
                    wine.require_hosted({k: v for k, v in env.items() if k != key})

    def test_local_isolated_mode_refuses_missing_guards(self):
        env = {"SMOOTHCAST_WINE_LOCAL_ISOLATED": "1", "DISPLAY": ":99",
               "SMOOTHCAST_WINE_EXPECTED_SHA": "b" * 40}
        ok = dict(available_mb=lambda: 4096, which=lambda _n: "/usr/bin/bwrap")
        with patch.object(sys, "platform", "linux"):
            self.assertEqual(wine.require_local_isolated(env, **ok), "b" * 40)
            for key in env:
                with self.subTest(key=key), self.assertRaises(wine.InstallerError):
                    wine.require_local_isolated(
                        {k: v for k, v in env.items() if k != key}, **ok)
            with self.assertRaises(wine.InstallerError):
                wine.require_local_isolated(env, available_mb=lambda: 4096,
                                            which=lambda _n: None)
            with self.assertRaises(wine.InstallerError):
                wine.require_local_isolated(env, available_mb=lambda: 100,
                                            which=ok["which"])

    def test_bwrap_prefix_binds_only_root_and_report_dir_writable(self):
        prefix = wine.bwrap_prefix(Path("/r"), Path("/rep"))
        self.assertEqual(prefix[0], "bwrap")
        self.assertEqual(prefix[1:4], ["--ro-bind", "/", "/"])
        self.assertEqual([prefix[i + 1] for i, a in enumerate(prefix) if a == "--bind"],
                         [str(Path("/r")), str(Path("/rep"))])
        self.assertEqual(prefix[-1], "--")

    def test_local_run_wraps_commands_and_enforces_time_budget(self):
        done = Mock(returncode=0, stdout="ok\n", stderr="")
        try:
            wine._WRAP[:] = ["bwrap", "--"]
            wine._DEADLINE[:] = [time.monotonic() + 50]
            with patch.object(wine.subprocess, "run", return_value=done) as sub:
                self.assertEqual(wine.run(["wine", "--version"], {}, Path("/")), "ok")
            self.assertEqual(sub.call_args.args[0], ["bwrap", "--", "wine", "--version"])
            self.assertLessEqual(sub.call_args.kwargs["timeout"], 50)
            wine._DEADLINE[:] = [time.monotonic() - 1]
            with patch.object(wine.subprocess, "run") as sub, \
                    self.assertRaises(wine.InstallerError):
                wine.run(["wine"], {}, Path("/"))
            sub.assert_not_called()
        finally:
            wine._WRAP.clear()
            wine._DEADLINE.clear()

    def test_local_smoke_refusal_writes_unverified_report_without_wine(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(wine.subprocess, "run") as sub, \
                patch.dict(wine.os.environ, {}, clear=True):
            report = Path(temp) / "r" / "report.json"
            with self.assertRaises(wine.InstallerError):
                wine.smoke(Path(temp), report, local=True)
            data = json.loads(report.read_text())
            self.assertEqual(data["result"], "fail")
            self.assertIn("error", data)
            sub.assert_not_called()

    def test_rejects_nonzero_exit(self):
        with patch.object(wine.subprocess, "run") as call:
            call.return_value.returncode = 1
            call.return_value.stderr = "failed"
            with self.assertRaises(wine.InstallerError):
                wine.run(["wine", "msiexec"], {}, Path("."))

    def test_repair_uses_full_reinstall_from_the_exact_candidate(self):
        package = r"Z:\candidate\SmoothCast.msi"
        log = r"Z:\logs\repair.log"
        self.assertEqual(wine.repair_command(package, log), [
            "wine", "msiexec", "/i", package, "REINSTALL=ALL", "REINSTALLMODE=a",
            "/qn", "/norestart", "/L*v", log,
        ])

    def test_rejects_appdata_outside_prefix(self):
        with patch.object(wine, "run", side_effect=["C:\\Users\\x", "/outside"]):
            with self.assertRaises(wine.InstallerError):
                wine.appdata("APPDATA", {"WINEPREFIX": "/private/prefix"}, Path("."))

    def test_shutdown_accepts_already_stopped_server_after_wait_confirms_idle(self):
        kill = Mock(returncode=1, stdout="", stderr="")
        wait = Mock(returncode=0, stdout="", stderr="")
        with patch.object(wine.subprocess, "run", side_effect=[kill, wait]) as call:
            result = wine.stop_wine_server({"WINEPREFIX": "/tmp/prefix"}, Path("."))
        self.assertEqual(result, {"kill_returncode": 1, "wait_returncode": 0})
        self.assertEqual([entry.args[0] for entry in call.call_args_list],
                         [["wineserver", "-k"], ["wineserver", "-w"]])

    def test_shutdown_fails_when_wait_cannot_confirm_server_exit(self):
        kill = Mock(returncode=1, stdout="", stderr="")
        wait = Mock(returncode=1, stdout="", stderr="wait failed")
        with patch.object(wine.subprocess, "run", side_effect=[kill, wait]):
            with self.assertRaisesRegex(wine.InstallerError, "shutdown was not confirmed"):
                wine.stop_wine_server({"WINEPREFIX": "/tmp/prefix"}, Path("."))

    def test_cleanup_error_does_not_hide_install_error_and_is_recorded(self):
        kill = Mock(returncode=1, stdout="", stderr="")
        wait = Mock(returncode=1, stdout="", stderr="cleanup wait failed")

        def fail_after_prefix_starts(args, env, _cwd, _timeout=120):
            Path(env["WINEPREFIX"]).mkdir()
            raise wine.InstallerError("original CLI validation failure")

        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "wine-report.json"
            with (patch.object(wine, "require_hosted"),
                  patch.object(wine, "candidate_from",
                               return_value=(Path("candidate.msi"), "a" * 64, "2.3.0")),
                  patch.object(wine, "_verified_payload_manifest", return_value={}),
                  patch.object(wine, "wine_environment",
                               side_effect=lambda root, _parent: {"WINEPREFIX": str(root / "prefix")}),
                  patch.object(wine, "run", side_effect=fail_after_prefix_starts),
                  patch.object(wine.subprocess, "run", side_effect=[kill, wait]),
                  patch.dict(wine.os.environ, {"GITHUB_SHA": "a" * 40})):
                with self.assertRaisesRegex(wine.InstallerError, "original CLI validation failure"):
                    wine.smoke(Path(temp), report)
            evidence = json.loads(report.read_text("utf-8"))
        self.assertIn("original CLI validation failure", evidence["error"])
        self.assertIn("cleanup wait failed", evidence["cleanup_error"])
        self.assertEqual(evidence["steps"]["cleanup"], "fail")


if __name__ == "__main__":
    unittest.main()
