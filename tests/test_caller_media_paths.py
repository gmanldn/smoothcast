"""Caller-relative media loading contracts without a display or a running service.

The GTK app's forwarded command line (``CastControlApp.do_command_line``) was deleted at
the cutover (#2007): the launcher resolves media against the caller's cwd before it
hands them to the daemon.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import launch


class CallerMediaPathTests(unittest.TestCase):
    def test_argument_translation_precedes_launcher_chdir(self):
        with tempfile.TemporaryDirectory() as folder:
            # macOS temp roots can be symlinks (for example /var -> /private/var).
            base = Path(folder).resolve()
            caller, checkout = base / "caller", base / "checkout"
            caller.mkdir()
            checkout.mkdir()
            (caller / "film.mkv").write_text("correct")
            (checkout / "film.mkv").write_text("wrong")
            observed = {}

            def start_service(media, *, python, root, env):
                observed["args"] = media
                observed["cwd_at_exec"] = os.getcwd()
                observed["child_cwd"] = root  # daemon_launch starts the service in root
                return 0

            with mock.patch.object(launch, "ROOT", checkout), \
                 mock.patch.object(launch, "python_path", return_value=Path("/venv/python")), \
                 mock.patch.object(launch, "runtime_environment", return_value={}), \
                 mock.patch.object(launch, "managed_target", return_value=None), \
                 mock.patch.object(launch.daemon_default, "run",
                                   side_effect=start_service), \
                 mock.patch.object(launch.os, "chdir") as chdir, \
                 mock.patch.object(launch, "ensure_single_instance", return_value=None), \
                 mock.patch.object(launch.Path, "cwd", return_value=caller), \
                 mock.patch.dict(os.environ, {"SMOOTHCAST_TEST_CONTEXT": "0"}):
                launch.main(["film.mkv"])
            self.assertEqual(observed["args"][-1], str((caller / "film.mkv").resolve()))
            self.assertEqual(observed["child_cwd"], checkout)
            chdir.assert_not_called()
            self.assertNotEqual(observed["args"][-1], str((checkout / "film.mkv").resolve()))

    def test_missing_caller_media_must_not_fall_back_to_checkout_decoy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            caller, checkout = root / "caller", root / "checkout"
            caller.mkdir()
            checkout.mkdir()
            (checkout / "missing.mkv").touch()
            result = launch.media_arguments_from_caller(
                ["missing.mkv"], caller,
            )
            self.assertEqual(result, [str(caller / "missing.mkv")])

    def test_action_option_and_uri_are_preserved(self):
        cwd = Path(tempfile.gettempdir()).resolve() / "another directory"
        args = ["--action", "stop", "file:///tmp/test.mkv", "--whatever", "film.mp4"]
        got = launch.media_arguments_from_caller(args, cwd)
        self.assertEqual(got[:4], args[:4])
        self.assertEqual(got[-1], str((cwd / "film.mp4").resolve()))


if __name__ == "__main__":
    unittest.main()
