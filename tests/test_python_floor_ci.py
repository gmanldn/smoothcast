"""Prove the Python floor runs full portable tests without starting GTK."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PortableMatrixTests(unittest.TestCase):
    def test_published_floor_and_primary_python_run_all_pytest(self):
        workflow = (ROOT / ".github/workflows/verify.yml").read_text("utf-8")
        portable = workflow.split("  portable-tests:", 1)[1].split(
            "  media-integration:", 1
        )[0]
        self.assertIn(
            "python-version: ${{ fromJSON(inputs.skip_native_suite && '[\"3.10\"]' || "
            "needs.scope.outputs.candidate == 'true' && '[\"3.10\"]' || "
            "'[\"3.10\", \"3.13\"]') }}", portable)
        self.assertIn("python-version: ${{ matrix.python-version }}", portable)
        self.assertIn("run: python -m pytest -q tests", portable)
        self.assertIn("run: python -m compileall -q src scripts setup tests", portable)
        # The full portable suite executes the real isolated Ruff delta check.
        # Match the dedicated Verify lint job's approved pin.
        import re

        pin = re.search(r"python -m pip install 'ruff==([^']+)'", workflow)
        self.assertIsNotNone(pin)
        install = portable.split("- name: Install portable test dependencies", 1)[1].split(
            "\n\n", 1)[0]
        self.assertIn(f"'ruff=={pin.group(1)}'", install)
        self.assertIn("fail-fast: false", portable)
        self.assertIn("SMOOTHCAST_TEST_CONTEXT: '1'", workflow)
        self.assertNotIn("test_gui_isolated.py", portable)
        native = workflow.split("\n  candidate-native:\n", 1)[1].split(
            "\n  browser-shards:", 1)[0]
        self.assertIn("if: needs.scope.outputs.candidate == 'true'", native)
        self.assertIn("os: [ubuntu-24.04, macos-15, windows-2025]", native)
        self.assertIn("python-version: '3.13'", native)
        self.assertIn("ref: ${{ needs.scope.outputs.revision }}", native)
        self.assertIn('python -m pytest -q tests "${coverage_args[@]}"', native)
        self.assertIn("--cov-fail-under=38", native)
        self.assertIn('--include="src/settings_catalog.py" --fail-under=97', native)
        self.assertIn("continue-on-error: ${{ matrix.os == 'macos-15' && "
                      "needs.scope.outputs.macos_advisory == 'true' }}", native)
        self.assertEqual(native.count("continue-on-error:"), 1)

    def test_setup_unittest_is_distinct_and_gtk_smoke_opt_in(self):
        workflow = (ROOT / ".github/workflows/verify.yml").read_text("utf-8")
        setup = workflow.split("  setup-contract:", 1)[1]
        self.assertIn("unittest discover -s tests -p", setup)
        self.assertIn("test_setup_bootstrap.py", setup)
        guide = (ROOT / "README.md").read_text("utf-8")
        self.assertIn("Python **3.10**", guide)
        self.assertIn("Python **3.13**", guide)
        self.assertIn("python3 scripts/test_gui_isolated.py", guide)
        self.assertIn("never uses the desktop's", guide)


if __name__ == "__main__":
    unittest.main()
