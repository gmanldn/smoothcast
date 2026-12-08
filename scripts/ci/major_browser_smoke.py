"""Run the MAJOR-release real-browser journeys and fail closed (#2354).

Owner policy: a MAJOR version is not signed off until headless Chromium has
driven the room page through real user journeys. This runner is the only
supported entry point. A missing Playwright or Chromium, zero collected
journeys, or any skipped journey is a failure, never a pass. It prints the
exact source SHA, version and executed counts, and writes JUnit for evidence.

    python3 scripts/ci/major_browser_smoke.py [--junit PATH] [pytest selectors...]

Requires ``pip install playwright`` and ``python3 -m playwright install chromium``.
Never runs inside pytest and never uses a desktop display.

Exit 0: PASS, sign-off evidence for this SHA. 1: FAIL. 2: refused to run.
3: journeys passed but the run cannot sign off (dirty tree, narrowed run or unknown SHA).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JOURNEYS = "tests/test_major_browser_journeys*.py"
# The existing real-browser suites join the gate whole: every case must pass, none may skip.
EXISTING_BROWSER_SUITES = (
    "tests/test_portal_queue_browser.py",
    "tests/test_portal_refresh_browser.py",
    "tests/test_portal_screens_browser.py",
    "tests/test_portal_guest_upload_smoke.py",
    "tests/test_portal_live_poster.py",
    "tests/test_live_pane_contract.py",
    "tests/test_portal_live_external.py",
    "tests/test_portal_live_first_paint.py",
    "tests/test_portal_full_width.py",
    "tests/test_portal_pane_ownership.py",
)
OPT_IN_ENV = "SMOOTHCAST_BROWSER_SMOKE"
DISPLAY_KEYS = ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS")


@dataclass(frozen=True)
class Counts:
    tests: int
    failures: int
    errors: int
    skipped: int

    @property
    def passed(self) -> int:
        return self.tests - self.failures - self.errors - self.skipped


def parse_junit(path: Path) -> Counts:
    """Sum every testsuite in a pytest JUnit report."""
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    if not suites or root.tag not in ("testsuite", "testsuites"):
        raise ValueError("invalid JUnit suite structure")
    total = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for suite in suites:
        counts = {key: int(suite.attrib[key]) for key in total}
        if (any(value < 0 for value in counts.values())
                or counts["failures"] + counts["errors"] + counts["skipped"] > counts["tests"]):
            raise ValueError("invalid JUnit counters")
        for key, value in counts.items():
            total[key] += value
    return Counts(**total)


def verdict(returncode: int, counts: Counts | None) -> tuple[bool, str]:
    """Pass only when journeys ran and every collected journey passed."""
    if counts is None:
        return False, f"no JUnit report (pytest exit {returncode})"
    if (min(counts.tests, counts.failures, counts.errors, counts.skipped) < 0
            or counts.passed < 0):
        return False, "invalid JUnit counters"
    if counts.tests == 0:
        return False, "no journeys were collected"
    if counts.skipped:
        return False, f"{counts.skipped} journey(s) skipped; a skip is not a pass"
    if counts.failures or counts.errors:
        return False, f"{counts.failures} failed, {counts.errors} errored"
    if returncode != 0:
        return False, f"pytest exited {returncode}"
    return True, f"{counts.passed} of {counts.tests} journeys passed"


def browser_ready() -> str | None:
    """Return why headless Chromium cannot start, or None when it can."""
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        return "Playwright is not installed (pip install playwright)"
    try:
        with sync_playwright() as playwright:
            playwright.chromium.launch(headless=True).close()
    except Error as exc:
        first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        return ("headless Chromium could not start (python3 -m playwright install chromium): "
                + first)
    return None


def gate_files() -> list[str]:
    """Journeys plus the existing browser suites, in a fixed order."""
    journeys = sorted(p.relative_to(ROOT).as_posix() for p in ROOT.glob(JOURNEYS))
    return journeys + list(EXISTING_BROWSER_SUITES)


def browsers_path() -> str:
    """Installed Playwright browsers, resolved before the profile is isolated."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Caches")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return str(Path(base) / "ms-playwright")


def unqualified_reasons(sha: str, selectors: list[str], dirty: bool) -> list[str]:
    """Why a green run still cannot sign off this exact SHA."""
    reasons = []
    if sha == "unknown":
        reasons.append("source SHA unknown")
    if dirty:
        reasons.append("working tree has uncommitted or untracked changes")
    if selectors:
        reasons.append("run was narrowed to selected journeys")
    return reasons


def tree_dirty() -> bool:
    result = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True,
                            text=True, check=False)
    return result.returncode != 0 or bool(result.stdout.strip())


def source_identity() -> tuple[str, str]:
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                         text=True, check=False).stdout.strip() or "unknown"
    sys.path.insert(0, str(ROOT / "src"))
    try:
        import version
        label = version.label()
    except Exception:  # noqa: BLE001 - identity is reported, never trusted for the verdict
        label = "unknown"
    return sha, label


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--junit", type=Path, help="JUnit output path (default: a temp file)")
    parser.add_argument("selectors", nargs="*", help="narrow to these pytest node ids")
    args = parser.parse_args(argv)
    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        print("major-browser-smoke: refusing to run inside pytest", file=sys.stderr)
        return 2
    sha, label = source_identity()
    dirty = tree_dirty()  # before the run, so files it writes cannot hide edits
    print(f"major-browser-smoke: source {sha} ({label}){' with local changes' if dirty else ''}")
    problem = browser_ready()
    if problem:
        print(f"major-browser-smoke: FAIL sha={sha} version={label}: {problem}")
        return 1
    junit = args.junit or Path(tempfile.mkdtemp(prefix="major-browser-")) / f"major-browser-{sha[:12]}.xml"
    try:
        junit.parent.mkdir(parents=True, exist_ok=True)
        # A report from a previous invocation is never evidence for this one.
        junit.unlink(missing_ok=True)
    except OSError:
        print("major-browser-smoke: FAIL: cannot initialise JUnit report", file=sys.stderr)
        return 1
    targets = args.selectors or gate_files()
    env = {key: value for key, value in os.environ.items() if key not in DISPLAY_KEYS}
    env[OPT_IN_ENV] = "1"
    env["PYTHONUNBUFFERED"] = "1"  # preserve live progress through CI pipes
    env.setdefault("PLAYWRIGHT_BROWSERS_PATH", browsers_path())
    profile = Path(tempfile.mkdtemp(prefix="major-browser-profile-"))
    for key in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        env[key] = str(profile / key.lower())
    command = [sys.executable, "-m", "pytest", "-vv", "-rA",
               "-p", "no:cacheprovider", f"--junitxml={junit}", *targets]
    returncode = subprocess.run(command, cwd=ROOT, env=env, check=False).returncode
    try:
        counts = parse_junit(junit) if junit.is_file() else None
    except (OSError, ET.ParseError, ValueError, KeyError):
        print("major-browser-smoke: FAIL: unreadable or malformed JUnit report", file=sys.stderr)
        return 1
    ok, detail = verdict(returncode, counts)
    print(f"major-browser-smoke: JUnit {junit}")
    if not ok:
        print(f"major-browser-smoke: FAIL sha={sha} version={label}: {detail}")
        return 1
    reasons = unqualified_reasons(sha, args.selectors, dirty)
    if reasons:
        print(f"major-browser-smoke: UNQUALIFIED sha={sha} version={label}: {detail}; "
              f"cannot sign off: {'; '.join(reasons)}")
        return 3
    print(f"major-browser-smoke: PASS sha={sha} version={label}: {detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
