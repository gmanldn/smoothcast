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
    try:
        root = ET.parse(report).getroot()
    except (OSError, ET.ParseError) as exc:
        raise RuntimeError("watchdog JUnit missing or malformed") from exc
    cases = list(root.iter("testcase"))
    hung = [c for c in cases if c.get("name") == "test_a_hang"]
    passed = [c for c in cases if c.get("name") == "test_z_survives"]
    if (root.tag not in ("testsuite", "testsuites")
            or len(cases) != 2 or len(hung) != 1 or len(passed) != 1
            or hung[0].get("classname") != "test_watchdog"
            or passed[0].get("classname") != "test_watchdog"
            or hung[0].find("skipped") is not None
            or not any(hung[0].find(tag) is not None for tag in ("error", "failure"))
            or any(passed[0].find(tag) is not None for tag in ("error", "failure", "skipped"))):
        raise RuntimeError("watchdog did not retain an attributed failure and independent pass")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="sc-native-watchdog-") as scratch:
        # On macOS TMPDIR may be under /var while the physical cwd is
        # /private/var. xdist and pytest must agree on the test's nodeid.
        root = Path(scratch).resolve(strict=True)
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
             f"--rootdir={root}", "-n", "1", "--max-worker-restart=2", "--timeout=2",
             "--timeout-method=thread", f"--junitxml={report}", str(root / "test_watchdog.py")],
            cwd=root, env=env, timeout=45, check=False,
        )
        verify(report, result.returncode)
        print("Native watchdog: timed-out test failed; independent test completed.")


if __name__ == "__main__":
    main()
