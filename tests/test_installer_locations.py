"""Zero-Python installer and safe location regression tests (no network/GUI/sudo)."""
from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import bootstrap
import install_location
import shortcuts


class InstallLocationTests(unittest.TestCase):
    def test_sensible_per_user_defaults(self):
        home = Path("/tmp/example home")
        env = {"LOCALAPPDATA": r"C:\Users\Example\AppData\Local"}
        self.assertEqual(install_location.default_directory("linux", home=home),
                         home / ".local" / "opt" / "smoothcast")
        self.assertEqual(install_location.default_directory("macos", home=home),
                         home / "Applications" / "smoothcast")
        self.assertIn("Programs", str(install_location.default_directory(
            "windows", home=home, env=env)))
        self.assertEqual(install_location.default_directory(
            "windows", home=home, env=env).name, "smoothcast")

    def test_destination_prompts_only_for_interactive_install(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            expected = home / "My Media Apps" / "SmoothCast"
            with mock.patch.object(install_location.sys.stdin, "isatty", return_value=True):
                actual = install_location.select_directory(
                    "linux", home=home, env={}, input_fn=lambda _prompt: str(expected))
                self.assertTrue(os.path.samefile(actual.parents[1], home))
                self.assertEqual((actual.parent.name, actual.name),
                                 (expected.parent.name, expected.name))
                unprompted = install_location.select_directory(
                    "linux", home=home, env={}, yes=True,
                    input_fn=lambda _: self.fail("--yes prompted"))
                self.assertTrue(os.path.samefile(unprompted.parents[2], home))
                self.assertEqual(unprompted.parts[-3:], (".local", "opt", "smoothcast"))
                checked = install_location.select_directory(
                    "linux", home=home, env={}, check=True,
                    input_fn=lambda _: self.fail("--check prompted"))
                self.assertEqual(checked, unprompted)

    def test_remember_location_uses_private_atomic_file(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            # env={} keeps the pointer under this temporary home. The inherited
            # XDG_CONFIG_HOME is the session-wide test home, and a pointer left
            # there to this soon-deleted directory turned every later launcher
            # routing test into a "registered installation missing" repair.
            env: dict[str, str] = {}
            chosen = home / "My apps" / "SmoothCast"
            install_location.remember_directory("linux", chosen, home=home, env=env)
            self.assertEqual(install_location.previous_directory("linux", home=home, env=env),
                             None)  # not a valid install yet
            self.assertEqual(install_location.saved_directory("linux", home=home, env=env),
                             chosen.resolve())
            (chosen / "setup").mkdir(parents=True)
            (chosen / "setup" / "bootstrap.py").write_text("# app\n")
            self.assertEqual(install_location.previous_directory("linux", home=home, env=env),
                             chosen.resolve())
            self.assertEqual(install_location.select_directory("linux", home=home, env=env,
                                                                yes=True),
                             chosen.resolve())

    def test_reject_overwriting_non_app_data(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / "checkout"
            source.mkdir()
            self.assertRaises(ValueError, install_location.validate_destination,
                              source, source)
            self.assertRaises(ValueError, install_location.validate_destination,
                              source, base)
            destination = base / "my unrelated files"
            destination.mkdir()
            (destination / "notes.txt").write_text("important")
            self.assertRaises(ValueError, install_location.validate_destination,
                              source, destination)
            self.assertEqual((destination / "notes.txt").read_text(), "important")

    def test_copy_to_location_with_spaces_ignores_developer_state(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / "source checkout"
            (source / "src").mkdir(parents=True)
            (source / "setup").mkdir()
            (source / ".git").mkdir()
            (source / "src" / "__pycache__").mkdir()
            (source / "src" / "module.py").write_text("x = 1\n")
            (source / "setup" / "bootstrap.py").write_text("# bootstrap\n")
            (source / "pyproject.toml").write_text('[project]\nname = "smoothcast"\n')
            (source / "smoothcast").write_text("# Compatibility entry point\nfrom sc import main\n")
            destination = base / "Installed apps" / "SmoothCast"
            with install_location.installed_sources(source, destination):
                self.assertFalse((destination / "smoothcast").exists())
                self.assertEqual((destination / "src" / "module.py").read_text(), "x = 1\n")
                self.assertFalse((destination / ".git").exists())
                self.assertFalse((destination / "src" / "__pycache__").exists())
            self.assertTrue((destination / "setup" / "bootstrap.py").exists())
            if os.name != "nt":
                self.assertEqual(destination.stat().st_mode & 0o077, 0)
            self.assertTrue((source / ".git").exists())

    def test_update_failure_restores_old_code_and_keeps_venv_and_user_files(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / "checkout"
            target = base / "installed"
            for folder in (source, target):
                (folder / "setup").mkdir(parents=True)
                (folder / "src").mkdir()
                (folder / "pyproject.toml").write_text('[project]\nname = "smoothcast"\n')
                (folder / "setup" / "bootstrap.py").write_text("# old\n")
            (source / "src" / "player.py").write_text("new\n")
            (target / "src" / "player.py").write_text("old\n")
            (target / ".venv").mkdir()
            (target / ".venv" / "important").write_text("preserve")
            (target / "my music.txt").write_text("preserve")
            legacy = target / "smoothcast"
            legacy.write_text("# Compatibility entry point\nfrom sc import main\n")
            with self.assertRaisesRegex(RuntimeError, "simulated failure"):
                with install_location.installed_sources(source, target):
                    self.assertEqual((target / "src" / "player.py").read_text(), "new\n")
                    self.assertFalse(legacy.exists())
                    raise RuntimeError("simulated failure")
            self.assertTrue(legacy.is_file())
            self.assertEqual((target / "src" / "player.py").read_text(), "old\n")
            self.assertEqual((target / ".venv" / "important").read_text(), "preserve")
            self.assertEqual((target / "my music.txt").read_text(), "preserve")

    def test_failed_fresh_install_removes_only_new_install(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "src"
            source.mkdir()
            (source / "setup").mkdir()
            (source / "setup" / "bootstrap.py").write_text("...")
            destination = Path(directory) / "new app"
            with self.assertRaises(RuntimeError):
                with install_location.installed_sources(source, destination):
                    raise RuntimeError("package installer failed")
            self.assertFalse(destination.exists())
            self.assertTrue(source.exists())

    def test_bootstrap_routes_to_selected_location_without_running_system_install(self):
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory) / "user apps" / "SmoothCast"
            with mock.patch.object(bootstrap.platform, "system", return_value="Linux"), \
                 mock.patch.object(install_location, "select_directory",
                                   return_value=dest), \
                 mock.patch.object(install_location, "validate_destination"), \
                 mock.patch.object(install_location, "installed_sources",
                                   return_value=nullcontext()), \
                 mock.patch.object(install_location, "remember_directory") as remember, \
                 mock.patch.object(bootstrap, "checked_run") as runner:
                result = bootstrap.main(["--target", "linux", "--yes"])
            self.assertEqual(result, 0)
            args = runner.call_args.args[0]
            self.assertEqual(args[0], sys.executable)
            self.assertEqual(args[1], str(dest / "setup" / "bootstrap.py"))
            self.assertIn("--in-place", args)
            self.assertEqual(args[args.index("--target") + 1], "linux")
            remember.assert_called_once()

    def test_registered_install_can_rebuild_a_missing_venv(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "setup").mkdir()
            (root / "setup" / "bootstrap.py").touch()
            (root / "pyproject.toml").write_text('name = "smoothcast"')
            self.assertFalse((root / ".venv").exists())
            with mock.patch.object(bootstrap, "ROOT", root), \
                 mock.patch.object(bootstrap, "VENV", root / ".venv"), \
                 mock.patch.object(bootstrap.platform, "system", return_value="Linux"), \
                 mock.patch.object(install_location, "select_directory", return_value=root), \
                 mock.patch.object(install_location, "previous_directory", return_value=root), \
                 mock.patch.object(install_location, "installed_sources") as copy, \
                 mock.patch.object(bootstrap, "install_linux", return_value=(Path(sys.executable), {})), \
                 mock.patch.object(bootstrap, "ensure_venv", return_value=root / ".venv/bin/python") as repair, \
                 mock.patch.object(bootstrap, "install_link_search_tools"), \
                 mock.patch.object(bootstrap.native_runtime, "save"):  # never sudo apt from pytest
                self.assertEqual(bootstrap.main(["--target", "linux", "--yes", "--no-shortcuts"]), 0)
                repair.assert_called_once()
                copy.assert_not_called()

    def test_readonly_check_never_copies_or_installs(self):
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory) / "nonexistent app"
            with mock.patch.object(bootstrap.platform, "system", return_value="Linux"), \
                 mock.patch.object(install_location, "select_directory",
                                   return_value=dest), \
                 mock.patch.object(install_location, "installed_sources") as copy, \
                 mock.patch.object(bootstrap, "checked_run") as runner:
                self.assertEqual(bootstrap.main(["--target", "linux", "--check"]), 1)
            copy.assert_not_called()
            runner.assert_not_called()


    def test_pinned_in_place_bootstrap_refuses_before_native_provisioning(self):
        import managed_retire

        for explicit in (True, False):
            for malformed in (True, False):
                with self.subTest(explicit=explicit, malformed=malformed), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    (root / "setup").mkdir()
                    (root / "setup/bootstrap.py").touch()
                    (root / "pyproject.toml").write_text('name = "smoothcast"', encoding="utf-8")
                    pins = root / managed_retire.PIN_DIRECTORY
                    pins.mkdir()
                    marker = pins / ("a" * 40)
                    marker.write_text("invalid" if malformed else "", encoding="utf-8")
                    args = ["--target", "linux", "--yes", "--no-shortcuts"]
                    if explicit:
                        args.append("--in-place")
                    with mock.patch.object(bootstrap, "ROOT", root), \
                         mock.patch.object(bootstrap, "VENV", root / ".venv"), \
                         mock.patch.object(bootstrap.platform, "system", return_value="Linux"), \
                         mock.patch.object(install_location, "select_directory", return_value=root), \
                         mock.patch.object(install_location, "previous_directory", return_value=root), \
                         mock.patch.object(bootstrap, "install_linux") as provision, \
                         mock.patch.object(bootstrap, "ensure_venv") as runtime:
                        self.assertEqual(bootstrap.main(args), 1)
                        provision.assert_not_called()
                        runtime.assert_not_called()
                    self.assertTrue(marker.is_file())

    def test_pinned_in_place_check_remains_read_only(self):
        import managed_retire

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pins = root / managed_retire.PIN_DIRECTORY
            pins.mkdir()
            marker = pins / ("a" * 40)
            marker.touch()
            with mock.patch.object(bootstrap, "ROOT", root), \
                 mock.patch.object(bootstrap, "VENV", root / ".venv"), \
                 mock.patch.object(bootstrap.platform, "system", return_value="Linux"), \
                 mock.patch.object(bootstrap, "install_linux", return_value=(Path(sys.executable), {})) as provision, \
                 mock.patch.object(bootstrap, "ensure_venv", return_value=root / ".venv/bin/python") as runtime, \
                 mock.patch.object(bootstrap, "initialize_install_state") as initialise, \
                 mock.patch.object(bootstrap, "reconcile_managed_reference") as reconcile, \
                 mock.patch.object(bootstrap.native_runtime, "save") as save, \
                 mock.patch.object(bootstrap.install_summary, "report"):
                self.assertEqual(bootstrap.main(["--target", "linux", "--in-place", "--check", "--no-shortcuts"]), 0)
                provision.assert_called_once_with(check=True)
                runtime.assert_called_once_with(Path(sys.executable), {}, check=True)
                initialise.assert_not_called()
                reconcile.assert_not_called()
                save.assert_not_called()
            self.assertTrue(marker.is_file())


    def test_bootstrap_owns_provisioning_lock_through_reconciliation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            seen = []

            def fenced(label, result):
                def run(*args, **kwargs):
                    with self.assertRaises(install_location.InstallBusy):
                        with install_location.bootstrap_runtime_lock(root):
                            self.fail("bootstrap released provisioning before " + label)
                    seen.append(label)
                    return result
                return run

            with mock.patch.object(bootstrap, "ROOT", root), \
                 mock.patch.object(bootstrap, "VENV", root / ".venv"), \
                 mock.patch.object(bootstrap.platform, "system", return_value="Linux"), \
                 mock.patch.object(bootstrap, "install_linux", side_effect=fenced("native", (Path(sys.executable), {}))), \
                 mock.patch.object(bootstrap, "ensure_venv", side_effect=fenced("runtime", root / ".venv/bin/python")), \
                 mock.patch.object(bootstrap, "install_link_search_tools"), \
                 mock.patch.object(bootstrap, "initialize_install_state", side_effect=fenced("state", None)), \
                 mock.patch.object(bootstrap, "reconcile_managed_reference", side_effect=fenced("reconcile", None)), \
                 mock.patch.object(bootstrap.native_runtime, "save", side_effect=fenced("manifest", None)), \
                 mock.patch.object(bootstrap.install_summary, "report"):
                # A legacy source-copy parent owns the runtime lock already.
                with install_location.playback_runtime_lock(root):
                    self.assertEqual(bootstrap.main(["--target", "linux", "--in-place", "--no-shortcuts"]), 0)
            self.assertEqual(seen, ["native", "runtime", "manifest", "state", "reconcile"])
            with install_location.playback_admission_lock(root):
                pass

    def test_busy_bootstrap_refuses_writes_but_not_read_only_check(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = ["--target", "linux", "--in-place", "--no-shortcuts"]
            with mock.patch.object(bootstrap, "ROOT", root), \
                 mock.patch.object(bootstrap, "VENV", root / ".venv"), \
                 mock.patch.object(bootstrap.platform, "system", return_value="Linux"), \
                 mock.patch.object(bootstrap, "install_linux", return_value=(Path(sys.executable), {})) as provision, \
                 mock.patch.object(bootstrap, "ensure_venv", return_value=root / ".venv/bin/python") as runtime, \
                 mock.patch.object(bootstrap.native_runtime, "save") as save, \
                 mock.patch.object(bootstrap.install_summary, "report"):
                with install_location.playback_admission_lock(root):
                    self.assertEqual(bootstrap.main(args), 1)
                    provision.assert_not_called()
                    runtime.assert_not_called()
                    self.assertEqual(bootstrap.main([*args, "--check"]), 0)
                    provision.assert_called_once_with(check=True)
                    runtime.assert_called_once_with(Path(sys.executable), {}, check=True)
                    save.assert_not_called()


    def test_registered_boot_service_refuses_direct_and_implicit_provisioning(self):
        for explicit in (True, False):
            for marker_bytes in (b"smoothcast-core-service-v1\n", b"malformed"):
                with self.subTest(explicit=explicit, marker=marker_bytes), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory).resolve()
                    (root / "setup").mkdir()
                    (root / "setup/bootstrap.py").touch()
                    (root / "pyproject.toml").write_text('name = "smoothcast"', encoding="utf-8")
                    marker = root / install_location.BOOT_SERVICE_MARKER
                    marker.write_bytes(marker_bytes)
                    args = ["--target", "linux", "--yes", "--no-shortcuts"]
                    if explicit:
                        args.append("--in-place")
                    with mock.patch.object(bootstrap, "ROOT", root), \
                         mock.patch.object(bootstrap, "VENV", root / ".venv"), \
                         mock.patch.object(bootstrap.platform, "system", return_value="Linux"), \
                         mock.patch.object(install_location, "select_directory", return_value=root), \
                         mock.patch.object(install_location, "previous_directory", return_value=root), \
                         mock.patch.object(bootstrap, "install_linux", return_value=(Path(sys.executable), {})) as provision, \
                         mock.patch.object(bootstrap, "install_link_search_tools"), \
                         mock.patch.object(bootstrap, "ensure_venv", return_value=root / ".venv/bin/python") as runtime, \
                         mock.patch.object(bootstrap, "initialize_install_state") as initialise, \
                         mock.patch.object(bootstrap, "reconcile_managed_reference") as reconcile, \
                         mock.patch.object(bootstrap.native_runtime, "save") as save, \
                         mock.patch.object(bootstrap.install_summary, "report"):
                        self.assertEqual(bootstrap.main(args), 1)
                        provision.assert_not_called()
                        runtime.assert_not_called()
                        self.assertEqual(bootstrap.main([*args, "--check"]), 0)
                        provision.assert_called_once_with(check=True)
                        runtime.assert_called_once_with(Path(sys.executable), {}, check=True)
                        initialise.assert_not_called()
                        reconcile.assert_not_called()
                        save.assert_not_called()
                    self.assertEqual(marker.read_bytes(), marker_bytes)
                    with install_location.bootstrap_runtime_lock(root):
                        pass


class VirginEntrypointTests(unittest.TestCase):
    def test_shell_scripts_are_bash_syntax_valid(self):
        if os.name == "nt":
            self.skipTest("Bash not normally available on Windows")
        for name in ("linuxsetup.sh", "macsetup.sh"):
            path = ROOT / "setup" / name
            result = subprocess.run(["bash", "-n", str(path)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_check_does_not_auto_install_when_python_override_is_invalid(self):
        if os.name == "nt":
            self.skipTest("Bash not normally available on Windows")
        for name in ("linuxsetup.sh", "macsetup.sh"):
            path = ROOT / "setup" / name
            env = dict(os.environ, PYTHON="/definitely/no/python")
            result = subprocess.run(["bash", str(path), "--check"],
                                    env=env, capture_output=True, text=True, timeout=20)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue("Python" in result.stderr or "PYTHON" in result.stderr)

    def test_windows_fallback_is_signature_and_digest_verified(self):
        script = (ROOT / "setup" / "windows_python.ps1").read_text(encoding="utf-8")
        batch = (ROOT / "setup" / "winsetup.bat").read_text(encoding="utf-8")
        self.assertIn("Get-FileHash", script)
        self.assertIn("Get-AuthenticodeSignature", script)
        self.assertIn("Python Software Foundation", script)
        self.assertIn("python-3.14.10-amd64.exe", script)
        self.assertIn("--check", script)
        self.assertIn("windows_python.ps1", batch)
        self.assertIn("bootstrap.py", batch)
        self.assertIn("--target windows", batch)

    def test_all_declared_runtime_packages_are_bootstrapped(self):
        import re
        project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("dependencies = [", project)
        section = project.split("dependencies = [", 1)[1].split("]", 1)[0]
        dependencies = re.findall('"([A-Za-z][^"]+)"', section)
        self.assertEqual(set(dependencies), set(bootstrap.PIP_PACKAGES))
        for name in ("psutil", "zeroconf", "segno", "dbus_fast", "smoothcast"):
            self.assertIn(name, bootstrap.PROJECT_DEPENDENCIES_CHECK)

    def test_project_runtime_version_ranges(self):
        import importlib.metadata
        import types
        cases = [
            ("5.8.0", "0.132.0", False),
            ("5.9.0", "0.131.9", False),
            ("5.9.0", "0.132.0", True),
            ("7.8.0", "0.200.1", True),
            ("8.0.0", "0.132.0", False),
            ("6.1.0", "1.0.0", False),
        ]
        modules = {name: types.ModuleType(name) for name in ('psutil', 'zeroconf', 'segno', 'dbus_fast')}
        for psutil, zeroconf, accepted in cases:
            versions = {'smoothcast': '3.2.0', 'psutil': psutil, 'zeroconf': zeroconf, 'segno': '1.6.1'}
            with self.subTest(psutil=psutil, zeroconf=zeroconf), \
                 mock.patch.dict(sys.modules, modules), \
                 mock.patch.object(importlib.metadata, 'version',
                                   side_effect=lambda name: versions[name]):
                with self.assertRaises(SystemExit) as result:
                    exec(compile(bootstrap.PROJECT_DEPENDENCIES_CHECK,
                                 '<runtime-check>', 'exec'), {})
                self.assertEqual(result.exception.code == 0, accepted)
    def test_mpris_dependency_is_linux_only_and_probe_matches(self):
        import importlib.metadata
        import types

        versions = {'smoothcast': '3.2.0', 'psutil': '5.9.0',
                    'zeroconf': '0.132.0', 'segno': '1.6.1'}
        modules = {name: types.ModuleType(name) for name in ('psutil', 'zeroconf', 'segno')}
        modules['dbus_fast'] = None
        self.assertIn("dbus-fast>=2,<6; sys_platform == 'linux'", bootstrap.PIP_PACKAGES)
        for platform_name in ("win32", "darwin", "linux"):
            with self.subTest(platform=platform_name), \
                 mock.patch.object(sys, 'platform', platform_name), \
                 mock.patch.dict(sys.modules, modules), \
                 mock.patch.object(importlib.metadata, 'version', side_effect=versions.__getitem__):
                if platform_name == "linux":
                    with self.assertRaises(ModuleNotFoundError):
                        exec(bootstrap.PROJECT_DEPENDENCIES_CHECK, {})
                else:
                    with self.assertRaises(SystemExit) as result:
                        exec(bootstrap.PROJECT_DEPENDENCIES_CHECK, {})
                    self.assertEqual(result.exception.code, 0)

    def test_windows_icon_is_actual_ico_container(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            # A minimal header is sufficient for this pure container test.
            png = (b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR"
                   + struct.pack(">II", 128, 128) + b"\x08\x06\0\0\0")
            source, icon = path / "app.png", path / "app.ico"
            source.write_bytes(png)
            shortcuts.write_windows_icon(source, icon)
            data = icon.read_bytes()
            self.assertEqual(struct.unpack("<HHH", data[:6]), (0, 1, 1))
            self.assertEqual(struct.unpack("<II", data[14:22]), (len(png), 22))
            self.assertEqual(data[22:], png)

    def test_ffmpeg_minimum_version_and_valid_newer_build(self):
        for release, expected in (("4.4.2", ["ffmpeg 4 (requires >=5.0)"]),
                                  ("5.1.7", []), ("n7.1", [])):
            with self.subTest(release=release):
                def probe(argv, **kwargs):
                    return subprocess.CompletedProcess(
                        argv, 0, stdout=(("ffmpeg version " + release + "\n").encode()
                                          if Path(argv[0]).name == "ffmpeg" else None))
                with mock.patch.object(bootstrap.shutil, "which",
                                       side_effect=lambda tool, path=None: "/fake/" + tool), \
                     mock.patch.object(bootstrap.subprocess, "run", side_effect=probe):
                    failures = bootstrap.check_tools()
                self.assertEqual(failures, expected)

    def test_macos_pinned_homebrew_constants_match_python_bootstrap(self):
        import re
        script = (ROOT / "setup" / "macsetup.sh").read_text(encoding="utf-8")
        commit = re.search(r'^BREW_COMMIT="([^"]+)"', script, re.M)
        digest = re.search(r'^BREW_SHA256="([^"]+)"', script, re.M)
        self.assertIsNotNone(commit)
        self.assertIsNotNone(digest)
        self.assertEqual(commit.group(1), bootstrap.HOMEBREW_INSTALL_COMMIT)
        self.assertEqual(digest.group(1), bootstrap.HOMEBREW_INSTALL_SHA256)

    def test_macos_script_removes_installer_temp_before_exec(self):
        # exec replaces the shell, so an EXIT trap never fires on the success path.
        script = (ROOT / "setup" / "macsetup.sh").read_text(encoding="utf-8")
        run = script.index('NONINTERACTIVE=1 /bin/bash "$temp/install.sh"')
        final = script.index('exec "$python"')
        between = script[run:final]
        self.assertIn('rm -rf "$temp"', between)
        self.assertIn("trap - EXIT", between)

    def test_terminal_symlink_install_destination_is_rejected(self):
        if os.name == "nt":
            self.skipTest("Creating directory symlinks may require Windows developer mode")
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            source = parent / "source"
            source.mkdir()
            target = parent / "data"
            target.mkdir()
            link = parent / "alias"
            link.symlink_to(target, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "symbolic link"):
                install_location.validate_destination(source, link)

    def test_native_shortcut_contains_icon_path(self):
        cmd = shortcuts.windows_shortcut_command(
            executable=Path("C:/Python/python.exe"),
            launcher=Path("C:/Users/O'Neil/SmoothCast/setup/launch.py"),
            destination=Path("C:/Users/O'Neil/Start Menu/SmoothCast.lnk"),
            working_dir=Path("C:/Users/O'Neil/SmoothCast"),
            icon=Path("C:/Users/O'Neil/SmoothCast/Icon.ico"),
        )
        self.assertIn("IconLocation", cmd)
        self.assertIn("O''Neil", cmd)


if __name__ == "__main__":
    unittest.main()
