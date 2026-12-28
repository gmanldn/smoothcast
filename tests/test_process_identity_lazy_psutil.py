"""psutil is loaded on first identity check, not at daemon import (#5648)."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def test_daemon_entry_does_not_load_psutil():
    script = ("import sys\n"
              "import sc_core_daemon, process_identity\n"
              "assert 'psutil' not in sys.modules, 'psutil loaded at daemon import'\n")
    result = subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT / "src",
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_first_identity_check_loads_psutil_and_still_works():
    script = ("import os, sys\n"
              "import process_identity as pi\n"
              "assert 'psutil' not in sys.modules\n"
              "found = pi.snapshot(os.getppid())\n"
              "assert found is None or found.pid == os.getppid()\n"
              "try:\n    import psutil\nexcept ImportError:\n    sys.exit(0)\n"
              "assert 'psutil' in sys.modules\n")
    result = subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT / "src",
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_the_module_level_seam_still_substitutes_psutil():
    sys.path.insert(0, str(ROOT / "src"))
    import process_identity as pi
    with mock.patch.object(pi, "psutil", None):
        assert pi.snapshot(12345) is None   # fails closed without psutil
        assert pi._psutil() is None
    fake = mock.Mock()
    with mock.patch.object(pi, "psutil", fake):
        assert pi._psutil() is fake
