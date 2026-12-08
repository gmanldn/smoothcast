"""Native CI smoke: a hung xdist worker must fail its test, not its siblings."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


def verify(report: Path, exit_code: int) -> None:
    """Require ordinary failure, attributed timeout, and a surviving pass."""
    if exit_code != 1:
        raise RuntimeError(f"watchdog probe returned {exit_code}, expected test failure (1)")
    cases = list(ET.parse(report).getroot().iter("testcase"))
    hung = [c for c in cases if "test_a_hang" in c.get("name", "")]
    passed = [c for c in cases if "test_z_survives" in c.get("name", "")]
    if (len(hung) != 1 or not any(hung[0].find(tag) is not None for tag in ("error", "failure"))
            or len(passed) != 1
            or any(passed[0].find(tag) is not None for tag in ("error", "failure", "skipped"))):
        raise RuntimeError("watchdog did not retain an attributed failure and independent pass")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="sc-native-watchdog-") as scratch:
        root = Path(scratch)
        (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (root / "test_watchdog.py").write_text(
            "import time\n\ndef test_a_hang():\n    time.sleep(60)\n"
            "\ndef test_z_survives():\n    assert 2 + 2 == 4\n", encoding="utf-8")
        report = root / "watchdog.xml"
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("PYTEST_")}
        # Thread mode intentionally terminates the hung worker even on Windows;
        # xdist must report that test as failed and finish the surviving case.
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-c", str(root / "pytest.ini"),
             "-n", "1", "--max-worker-restart=2", "--timeout=2",
             "--timeout-method=thread", f"--junitxml={report}", "test_watchdog.py"],
            cwd=root, env=env, timeout=45, check=False,
        )
        verify(report, result.returncode)
        print("Native watchdog: timed-out test failed; independent test completed.")


if __name__ == "__main__":
    main()
