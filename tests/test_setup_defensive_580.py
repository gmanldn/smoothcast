"""Defensive installer tests (Refs #580): offline, synthetic fixtures only."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import bootstrap
import install_location


class VenvRenameFailureTests(unittest.TestCase):
    def test_failed_move_aside_never_deletes_the_original_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            venv = Path(directory) / ".venv"
            venv.mkdir()
            (venv / "keep-me").write_text("original")
            real_rename = Path.rename

            def refuse(path, target):
                if path == venv:
                    raise PermissionError("synthetic rename refusal")
                return real_rename(path, target)

            with mock.patch.object(bootstrap, "VENV", venv), \
                 mock.patch.object(bootstrap, "venv_python", return_value=venv / "bin/python"), \
                 mock.patch.object(bootstrap, "works", return_value=False), \
                 mock.patch.object(Path, "rename", refuse):
                with self.assertRaises(PermissionError):
                    bootstrap.ensure_venv(Path(sys.executable), {})
            self.assertEqual((venv / "keep-me").read_text(), "original")


class Msys2MalformedPayloadTests(unittest.TestCase):
    def run_download(self, assets: bytes, checksum: bytes):
        def fake(request, timeout=None):
            url = getattr(request, "full_url", request)
            return io.BytesIO(assets if "api.github.com" in url else checksum)
        with mock.patch.object(bootstrap.urllib.request, "urlopen", side_effect=fake):
            return bootstrap.download_verified_msys2()

    def test_malformed_release_data_is_a_setup_error_not_a_traceback(self):
        name = "msys2-x86_64-20261118.exe"
        good = [{"tag_name": "2026-11-18", "assets": [
            {"name": name, "browser_download_url": "https://x/i"},
            {"name": name + ".sha256", "browser_download_url": "https://x/c"}]}]
        cases = {
            "empty checksum": (json.dumps(good).encode(), b"   \n"),
            "assets not a list of objects": (json.dumps([{"tag_name": "2026-11-18", "assets": [1, 2]}]).encode(), b""),
            "assets null": (json.dumps([{"tag_name": "2026-11-18", "assets": None}]).encode(), b""),
            "top level list": (b"[]", b""),
            "top level object": (b'{"message": "rate limited"}', b""),
            "releases not objects": (b"[1, 2]", b""),
            "non ascii checksum": (json.dumps(good).encode(), "é".encode()),
        }
        for label, (assets, checksum) in cases.items():
            with self.subTest(label), self.assertRaises(bootstrap.SetupError):
                self.run_download(assets, checksum)


class InstallPointerTests(unittest.TestCase):
    def test_corrupt_pointer_with_unknown_user_home_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            pointer = install_location.config_path("linux", home=home, env={})
            pointer.parent.mkdir(parents=True)
            for text in ("~no-such-user-580/app\n", "relative/app\n", "\x00bad\n", ""):
                pointer.write_text(text, encoding="utf-8")
                with self.subTest(text=text):
                    self.assertIsNone(
                        install_location.previous_directory("linux", home=home, env={}))

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_pointer_is_never_world_readable_even_with_permissive_umask(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            target = home / "app"
            target.mkdir()
            old = os.umask(0)
            try:
                install_location.remember_directory("linux", target, home=home, env={})
            finally:
                os.umask(old)
            pointer = install_location.config_path("linux", home=home, env={})
            self.assertEqual(stat.S_IMODE(pointer.stat().st_mode), 0o600)
            self.assertEqual(pointer.read_text().strip(), str(target.resolve()))
            self.assertEqual([p.name for p in pointer.parent.iterdir()], [pointer.name])

    @unittest.skipIf(os.name == "nt", "POSIX symlinks")
    def test_pointer_write_refuses_planted_symlink_temp_file(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            victim = home / "victim"
            victim.write_text("precious")
            pointer = install_location.config_path("linux", home=home, env={})
            pointer.parent.mkdir(parents=True)
            (pointer.parent / (pointer.name + f".{os.getpid()}.tmp")).symlink_to(victim)
            with self.assertRaises(OSError):
                install_location.remember_directory("linux", home, home=home, env={})
            self.assertEqual(victim.read_text(), "precious")


if __name__ == "__main__":
    unittest.main()
