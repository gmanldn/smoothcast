"""The Debian release entry point requires explicit reviewed metadata."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_release as br  # noqa: E402


class DebianReleaseEntryPointTests(unittest.TestCase):
    def test_debian_mode_requires_dependency_audit_and_maintainer(self):
        with mock.patch.object(br, "check_environment") as check:
            self.assertEqual(br.main(["--debian"]), 1)
        check.assert_not_called()

    def test_debian_metadata_requires_debian_mode(self):
        with mock.patch.object(br, "check_environment") as check:
            self.assertEqual(br.main(["--debian-dependencies", "libc6"]), 1)
        check.assert_not_called()

    def test_debian_mode_cannot_be_a_check_only_request(self):
        with mock.patch.object(br, "check_environment") as check:
            self.assertEqual(br.main(["--check", "--debian"]), 1)
        check.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "native Debian package path is Linux-only")
    def test_package_build_uses_clean_head_and_canonical_version(self):
        revision = "a" * 40
        package = ROOT / "dist" / f"smoothcast_{br.CANONICAL_VERSION}_amd64.deb"
        with (
            mock.patch.object(br.subprocess, "run", side_effect=[
                subprocess.CompletedProcess([], 0, stdout=revision + "\n"),
                subprocess.CompletedProcess([], 0),
            ]),
            mock.patch.object(br, "build") as build,
            mock.patch("ci.build_debian_deb.build", return_value=package) as assemble,
        ):
            actual = br.build_debian_package(
                dependencies="libc6 (>= 2.34), zlib1g",
                maintainer="SmoothCast <maintainer@example.org>",
                copyright_notice=ROOT / "LICENSE", output=ROOT / "dist",
            )
        build.assert_called_once_with()
        self.assertEqual(actual, package)
        self.assertEqual(assemble.call_args.args[0], ROOT / "dist" / "SmoothCast")
        self.assertEqual(assemble.call_args.kwargs["version"], br.CANONICAL_VERSION)
        self.assertEqual(assemble.call_args.kwargs["source_sha"], revision)
        self.assertEqual(assemble.call_args.kwargs["dependencies"], "libc6 (>= 2.34), zlib1g")


if __name__ == "__main__":
    unittest.main()
