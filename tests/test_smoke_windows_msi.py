"""Portable lifecycle harness preflight tests; never run Windows Installer."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import smoke_windows_msi as smoke  # noqa: E402


class LifecyclePreflightTests(unittest.TestCase):
    def test_candidate_binds_filename_and_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            msi = root / "SmoothCast-2.1.0-x64.msi"
            msi.write_bytes(b"candidate")
            digest = hashlib.sha256(b"candidate").hexdigest()
            checksum = msi.with_name(msi.name + ".sha256")
            checksum.write_text(f"{digest}  {msi.name}\n", encoding="ascii")
            self.assertEqual(smoke.candidate_from(root), (msi.resolve(), digest, "2.1.0"))
            checksum.write_text(f"{digest}  wrong.msi\n", encoding="ascii")
            with self.assertRaises(smoke.InstallerError):
                smoke.candidate_from(root)

    def test_corrupt_candidate_writes_failure_evidence_before_installer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            msi = root / "SmoothCast-2.1.0-x64.msi"
            msi.write_bytes(b"corrupted candidate")
            checksum = msi.with_name(msi.name + ".sha256")
            checksum.write_text(f"{'0' * 64}  {msi.name}\n", encoding="ascii")
            report = root / "dist" / "windows-msi-test-results.json"
            with patch.object(smoke, "require_disposable") as guard, self.assertRaisesRegex(
                smoke.InstallerError, "SHA-256 mismatch"
            ):
                smoke.smoke(root, report)
            guard.assert_called_once()
            evidence = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(evidence["result"], "fail")
            self.assertEqual(evidence["steps"]["preflight"], "fail")
            self.assertIsNone(evidence["sha256"])

    def test_disposable_host_is_mandatory(self):
        env = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
               "RUNNER_OS": "Windows", "SMOOTHCAST_TEST_CONTEXT": "1"}
        smoke.require_disposable(env, "Windows")
        for key in env:
            with self.subTest(key=key), self.assertRaises(smoke.InstallerError):
                smoke.require_disposable({k: v for k, v in env.items() if k != key}, "Windows")
        with self.assertRaises(smoke.InstallerError):
            smoke.require_disposable(env, "Linux")

    def test_developer_environment_not_inherited(self):
        env = smoke.runtime_environment(
            {"PATH": "hostile", "PYTHONPATH": "hostile", "MSYSTEM": "UCRT64",
             "GI_TYPELIB_PATH": "hostile", "TEMP": "safe", "GITHUB_ACTIONS": "true",
             "RUNNER_ENVIRONMENT": "github-hosted"}, Path("/Windows"))
        # packaged_cast.py refuses to open the installed app without these two.
        self.assertEqual((env["GITHUB_ACTIONS"], env["RUNNER_ENVIRONMENT"]), ("true", "github-hosted"))
        self.assertEqual(env["TEMP"], "safe")
        for name in ("PYTHONPATH", "MSYSTEM", "GI_TYPELIB_PATH"):
            self.assertNotIn(name, env)
        self.assertNotIn("hostile", env["PATH"])

    def _candidate_with_payload(self, root: Path, files: dict[str, bytes], version="2.1.0"):
        entries = [{"path": path, "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest()}
                   for path, data in sorted(files.items())]
        manifest = {"schema": 1, "platform": "windows-x64", "version": version,
                    "files": entries}
        archive = root / "smoothcast-windows.zip"
        with zipfile.ZipFile(archive, "w") as package:
            package.writestr("SmoothCast/payload-manifest.json",
                             json.dumps(manifest).encode("utf-8"))
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        archive.with_name(archive.name + ".sha256").write_text(
            f"{digest}  {archive.name}\n", encoding="ascii"
        )
        return manifest

    def test_payload_manifest_is_read_only_from_checksummed_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            expected = self._candidate_with_payload(
                root, {"SmoothCast.exe": b"gui", "SmoothCastCLI.exe": b"cli"}
            )
            self.assertEqual(smoke._verified_payload_manifest(root, "2.1.0"), expected)
            with self.assertRaisesRegex(smoke.InstallerError, "version/platform"):
                smoke._verified_payload_manifest(root, "2.1.1")
            (root / "smoothcast-windows.zip.sha256").write_text(
                f"{'0' * 64}  smoothcast-windows.zip\n", encoding="ascii"
            )
            with self.assertRaisesRegex(smoke.InstallerError, "SHA-256 mismatch"):
                smoke._verified_payload_manifest(root, "2.1.0")

    def test_installed_payload_paths_sizes_and_bytes_match_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = {"SmoothCast.exe": b"gui", "SmoothCastCLI.exe": b"cli",
                     "_internal/gtk4.dll": b"gtk"}
            manifest = self._candidate_with_payload(root, files)
            install = root / "install"
            for relative, data in files.items():
                path = install / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            smoke.check_installed_payload(install, manifest)

            (install / "_internal" / "gtk4.dll").write_bytes(b"bad")
            with self.assertRaisesRegex(smoke.InstallerError, "bytes differ"):
                smoke.check_installed_payload(install, manifest)
            (install / "_internal" / "gtk4.dll").write_bytes(b"gtk")
            (install / "extra.dll").write_bytes(b"unexpected")
            with self.assertRaisesRegex(smoke.InstallerError, "paths differ"):
                smoke.check_installed_payload(install, manifest)

    def test_payload_manifest_rejects_unsafe_paths_and_bad_hashes(self):
        for path, digest in (("../escape.dll", "a" * 64),
                             ("folder\\escape.dll", "a" * 64),
                             ("CON.dll", "a" * 64),
                             ("safe.dll", "bad")):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self._candidate_with_payload(root, {path: b"x"})
                archive = root / "smoothcast-windows.zip"
                with zipfile.ZipFile(archive, "w") as package:
                    package.writestr("SmoothCast/payload-manifest.json", json.dumps({
                        "schema": 1, "platform": "windows-x64", "version": "2.1.0",
                        "files": [{"path": path, "size": 1, "sha256": digest}],
                    }))
                checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
                archive.with_name(archive.name + ".sha256").write_text(
                    f"{checksum}  {archive.name}\n", encoding="ascii"
                )
                with self.assertRaises(smoke.InstallerError):
                    smoke._verified_payload_manifest(root, "2.1.0")

    def _media_result(self, code, strict=True, ok=True, **problems):
        tools = {name: {"found": name not in problems, "ok": name not in problems,
                        **({"problem": problems[name]} if name in problems else {})}
                 for name in ("ffmpeg", "ffprobe", "ffplay")}
        return SimpleNamespace(returncode=code, stderr="", stdout=json.dumps(
            {"ok": ok, "media": {"strict": strict, "tools": tools}}))

    def test_installed_app_must_convert_with_its_own_ffmpeg(self):
        with tempfile.TemporaryDirectory() as folder:
            root, env = Path(folder), {"PATH": folder}
            def outcome(result):
                with patch.object(smoke.subprocess, "run", return_value=result):
                    return smoke.check_installed_media(root / "SmoothCastCLI.exe", env, root)
            self.assertTrue(outcome(self._media_result(0))["ok"])
            for bad in (self._media_result(1, ok=False), self._media_result(0, ok=False),
                        self._media_result(0, strict=False),
                        SimpleNamespace(returncode=0, stdout="not json", stderr="")):
                with self.assertRaises(smoke.InstallerError):
                    outcome(bad)
            with patch.object(smoke.shutil, "which", return_value="C:/other/ffmpeg.exe"), \
                    self.assertRaisesRegex(smoke.InstallerError, "another FFmpeg"):
                outcome(self._media_result(0))

    def test_installed_app_must_deliver_a_film(self):
        env = {"PATH": "x"}
        with patch.object(smoke.subprocess, "run", return_value=SimpleNamespace(
                returncode=0, stdout="", stderr="")) as run:
            smoke.check_installed_cast(Path("C:/app/SmoothCast.exe"), env, Path("."))
        self.assertTrue(run.call_args.args[0][1].endswith("packaged_cast.py"))
        self.assertIs(run.call_args.kwargs["env"], env)
        with patch.object(smoke.subprocess, "run", return_value=SimpleNamespace(
                returncode=1, stdout="", stderr="never offered the film")), \
                self.assertRaisesRegex(smoke.InstallerError, "never offered"):
            smoke.check_installed_cast(Path("C:/app/SmoothCast.exe"), env, Path("."))

    def test_a_missing_tool_must_be_named_even_with_another_on_path(self):
        for result, accepted in ((self._media_result(1, ok=False, ffprobe="missing"), True),
                                 (self._media_result(0), False),
                                 (self._media_result(1, ok=False), False),
                                 (self._media_result(1, ok=False, ffprobe="TimeoutExpired"), False)):
            with self.subTest(accepted=accepted), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                tool = root / "app" / "ffmpeg" / "ffprobe.exe"
                tool.parent.mkdir(parents=True)
                tool.write_bytes(b"MZ")
                with patch.object(smoke.subprocess, "run", return_value=result) as run:
                    if accepted:
                        smoke.check_missing_media_is_reported(root / "app" / "cli.exe", {"PATH": "x"}, root)
                    else:
                        with self.assertRaisesRegex(smoke.InstallerError, "not reported"):
                            smoke.check_missing_media_is_reported(root / "app" / "cli.exe", {"PATH": "x"}, root)
                decoy = Path(run.call_args.kwargs["env"]["PATH"].split(smoke.os.pathsep)[0])
                self.assertFalse(tool.exists())
                self.assertTrue((decoy / "ffprobe.exe").is_file())

    def test_installed_cli_version_must_match_exactly(self):
        expected = "SmoothCast v2.1.6"
        named = expected + "+g0123456789ab"
        for output in ("SmoothCast v2.1.60+g0123456789ab", "prefix " + named, named + " extra",
                       expected):  # a bundle that names no commit
            with self.subTest(output=output), patch.object(
                smoke.subprocess, "run", return_value=smoke.subprocess.CompletedProcess(
                    [], 0, stdout=output, stderr="")
            ), self.assertRaises(smoke.InstallerError):
                smoke.cli_check(Path("SmoothCastCLI.exe"), ["--version"], expected, {}, Path("."))
        with patch.object(smoke.subprocess, "run", return_value=smoke.subprocess.CompletedProcess(
            [], 0, stdout=named + "\n", stderr=""
        )):
            smoke.cli_check(Path("SmoothCastCLI.exe"), ["--version"], expected, {}, Path("."))

    def test_installed_legal_files_and_artwork_are_bound_to_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            (source / "packaging").mkdir(parents=True)
            icon = source / "src" / "smoothcast_assets" / "local.cast-control.png"
            icon.parent.mkdir(parents=True)
            icon.write_bytes(b"original artwork")
            (source / "LICENSE").write_bytes(b"original licence")
            (source / "packaging" / "SmoothCast-NOTICE.txt").write_bytes(b"original notice")
            cli = root / "installed" / "SmoothCastCLI.exe"
            legal = cli.parent / "_internal" / "legal"
            legal.mkdir(parents=True)
            (legal / "LICENSE").write_bytes(b"original licence")
            (legal / "SmoothCast-NOTICE.txt").write_bytes(b"original notice")
            expected = hashlib.sha256(b"original artwork").hexdigest()
            with patch.object(smoke, "cli_check") as check:
                smoke.check_installed_package(cli, "2.1.6", {}, root, source)
                self.assertEqual(check.call_count, 2)
                check.assert_any_call(cli, ["--version"], "SmoothCast v2.1.6", {}, root)
                check.assert_any_call(cli, ["--_smoothcast-package-check"], expected, {}, root)
            for filename in ("LICENSE", "SmoothCast-NOTICE.txt"):
                target = legal / filename
                original = target.read_bytes()
                for changed in (None, b"modified"):
                    with self.subTest(filename=filename, changed=changed), patch.object(
                        smoke, "cli_check"
                    ) as check:
                        if changed is None:
                            target.unlink()
                        else:
                            target.write_bytes(changed)
                        with self.assertRaisesRegex(smoke.InstallerError, filename):
                            smoke.check_installed_package(cli, "2.1.6", {}, root, source)
                        check.assert_not_called()
                        target.write_bytes(original)
