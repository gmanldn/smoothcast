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
import json
import math
import statistics
import re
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
    "tests/test_portal_https_browser.py",
    "tests/test_media_servers_browser.py",
    "tests/test_karaoke_queue_browser.py",
    "tests/test_screen_captions_browser.py",
    "tests/test_screen_singing_browser.py",
    "tests/test_screen_sing_browser.py",
    "tests/test_screen_song_browser.py",
    "tests/test_screen_sound_browser.py",
    "tests/test_player_captions_browser.py",
    "tests/test_portal_update_reserve_9799.py",
    "tests/test_compact_video_audio_panes.py",
    "tests/test_portal_queue_browser.py",
    "tests/test_queue_matrix_links.py",
    "tests/test_portal_button_tags_browser.py",
    "tests/test_portal_guest_playback_browser.py",
    "tests/test_portal_refresh_browser.py",
    "tests/test_portal_screens_browser.py",
    "tests/test_portal_guest_upload_smoke.py",
    "tests/test_portal_live_poster.py",
    "tests/test_live_pane_contract.py",
    "tests/test_resume_timeline_browser.py",
    "tests/test_portal_live_external.py",
    "tests/test_portal_audio_tab_browser.py",
    "tests/test_portal_mix_projects_ui.py",
    "tests/test_add_queue_find_controls.py",
    "tests/test_live_link_box.py",
    "tests/test_portal_local_listening_6382.py",
    "tests/test_sender_companion.py",
    "tests/test_external_identify.py",
    "tests/test_portal_live_first_paint.py",
    "tests/test_portal_full_width.py",
    "tests/test_portal_receiver_chip_layout.py",
    "tests/test_portal_pane_ownership.py",
    "tests/test_local_dialogue_replay.py",
    "tests/test_portal_rich_identity.py",
    "tests/test_local_metadata_readiness.py",
    "tests/test_dialogue_ownership.py",
    "tests/test_local_control_layout.py",
    "tests/test_first_run_local_journey.py",
    "tests/test_local_control_churn.py",
    "tests/test_pwa_offline.py",
    "tests/test_web_journey_daemon.py",
    "tests/test_toast_focus.py",
    "tests/test_web_home_header.py",
    "tests/test_live_cast_add_compact.py",
    "tests/test_pane_brand_frames.py",
    "tests/test_guest_cast_now_confirm.py",
    "tests/test_web_controls_browser.py",
    "tests/test_album_browser.py",
    "tests/test_playlist_browser.py",
    "tests/test_library_recent_browser.py",
    "tests/test_show_episodes_browser.py",
    "tests/test_portal_blade_rail_browser.py",
    "tests/test_portal_local_preview_first_frame_4410.py",
    "tests/test_update_restart_now_9048.py",
    "tests/test_resume_timeline_marker.py",
    "tests/test_youtube_more_results_browser.py",
    "tests/test_youtube_captions_browser.py",
    "tests/test_find_broken_search_browser.py",
    "tests/test_find_movies_first_browser.py",
    "tests/test_portal_home_dialogs.py",
    "tests/test_portal_mute_state.py",
    "tests/test_donate.py",
)
BROWSER_SHARDS = 8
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



def timing_weights(raw: str) -> dict[str, float]:
    """Timing estimates only, never qualification evidence; malformed means no history."""
    try:
        if len(raw) > 16384:
            return {}
        data = json.loads(raw)
        if not isinstance(data, dict) or len(data) > 256:
            return {}
        return {key: float(value) for key, value in data.items()
                if re.fullmatch(r"test_[A-Za-z0-9_]+", key)
                and type(value) in (int, float) and math.isfinite(value)
                and 0 < value <= 86400}
    except (ValueError, TypeError, OverflowError, RecursionError):
        return {}


def shard_files(index: int, count: int = BROWSER_SHARDS) -> list[str]:
    """Deterministic longest-estimate-first packing; every file runs once."""
    files = gate_files()
    if not 1 <= index <= count <= len(files) or len(files) != len(set(files)):
        raise ValueError("invalid browser shard partition")
    history = timing_weights(os.environ.get("SMOOTHCAST_BROWSER_WEIGHTS", "{}"))
    known = {file: history[Path(file).stem] for file in files if Path(file).stem in history}
    if not known:
        return files[index - 1::count]
    fallback = statistics.median(known.values())
    weights = {file: known.get(file, fallback) for file in files}
    groups: list[list[str]] = [[] for _ in range(count)]
    loads = [0.0] * count
    for file in sorted(files, key=lambda f: (-weights[f], f)):
        slot = min(range(count), key=lambda i: (loads[i], i))
        groups[slot].append(file)
        loads[slot] += weights[file]
    # Keep within-shard execution order unchanged, including fixture locality.
    return [file for file in files if file in groups[index - 1]]


def export_timings(report: Path) -> str:
    """Export only fully passing module costs for scheduling, never as evidence."""
    try:
        from scripts.ci.junit_profile import profile
    except ImportError:
        from junit_profile import profile
    return json.dumps({module: round(seconds, 3)
                       for module, seconds, _count, red, skipped in profile(report)
                       if not red and not skipped and 0 < seconds <= 86400}, sort_keys=True,
                      separators=(",", ":"))


def merge_shards(directory: Path, output: Path, sha: str, attempt: str) -> Counts:
    """Join exactly the expected run-attempt artifacts; reject missing/duplicate cases.

    The matrix must also succeed: XML alone cannot excuse an interrupted job.
    Preserve the existing canonical artifact for strict qualification and closure.
    """
    try:
        from scripts.ci.junit_profile import MAX_XML, MAX_CASES
    except ImportError:
        from junit_profile import MAX_XML, MAX_CASES

    if not re.fullmatch(r"[0-9a-f]{40}", sha) or not attempt.isdecimal():
        raise ValueError("invalid browser evidence identity")
    expected = {f"browser-piece-{sha}.{attempt}.{i}" for i in range(1, BROWSER_SHARDS + 1)}
    if {p.name for p in directory.iterdir()} != expected:
        raise ValueError("missing or unexpected browser shard artifacts")
    combined = ET.Element("testsuites")
    all_cases: set[tuple[str, str]] = set()
    for index in range(1, BROWSER_SHARDS + 1):
        path = directory / f"browser-piece-{sha}.{attempt}.{index}" / "browser-journeys.xml"
        with path.open("rb") as stream:
            raw = stream.read(MAX_XML + 1)
        if len(raw) > MAX_XML or b"\0" in raw or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", raw, re.I):
            raise ValueError("unsafe browser JUnit")
        root = ET.fromstring(raw)
        counts = parse_junit(path)
        suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
        wanted = {Path(file).stem for file in shard_files(index)}
        seen: set[str] = set()
        cases = list(root.iter("testcase"))
        if len(cases) != counts.tests:
            raise ValueError("browser JUnit case count mismatch")
        for case in cases:
            classname, name = case.get("classname", ""), case.get("name", "")
            modules = wanted.intersection(classname.split("."))
            identity = (classname, name)
            if len(modules) != 1 or not name or identity in all_cases:
                raise ValueError("unexpected or duplicate browser case")
            seen.update(modules)
            all_cases.add(identity)
            if len(all_cases) > MAX_CASES:
                raise ValueError("browser JUnit case budget exceeded")
        if seen != wanted:
            raise ValueError("browser shard omitted a suite")
        for suite in suites:
            # Verify successful counters against actual case outcomes too.
            for key, tag in (("failures", "failure"), ("errors", "error"), ("skipped", "skipped")):
                if int(suite.attrib[key]) != sum(case.find(tag) is not None for case in suite.iter("testcase")):
                    raise ValueError("browser JUnit outcome mismatch")
            combined.append(suite)
    output.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(combined).write(output, encoding="utf-8", xml_declaration=True)
    return parse_junit(output)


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
    parser.add_argument("--shard", type=int, choices=range(1, BROWSER_SHARDS + 1),
                        help="run one partition of the hosted browser gate (not release sign-off)")
    parser.add_argument("--merge-shards", type=Path, help="merge exact-run hosted shard evidence")
    parser.add_argument("--export-timings", type=Path, help="write scheduling estimates from merged JUnit to stdout")
    parser.add_argument("selectors", nargs="*", help="narrow to these pytest node ids")
    args = parser.parse_args(argv)
    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        print("major-browser-smoke: refusing to run inside pytest", file=sys.stderr)
        return 2
    if args.export_timings is not None:
        if args.shard or args.selectors or args.merge_shards or args.junit:
            parser.error("export timings is a standalone read-only command")
        try:
            print(export_timings(args.export_timings))
        except (OSError, ValueError, ET.ParseError):
            print("{}")
        return 0
    if args.merge_shards is not None:
        if args.shard or args.selectors or args.junit is None:
            parser.error("merge requires --junit and no shard or selectors")
        try:
            sha, _label = source_identity()
            if sha != os.environ["GITHUB_SHA"] or tree_dirty():
                raise ValueError("browser evidence checkout mismatch")
            args.junit.unlink(missing_ok=True)
            counts = merge_shards(args.merge_shards, args.junit, sha, os.environ["GITHUB_RUN_ATTEMPT"])
            ok, detail = verdict(0, counts)
        except (OSError, KeyError, ValueError, ET.ParseError) as exc:
            print(f"browser merge FAIL: {exc}", file=sys.stderr)
            return 1
        print(f"browser merge {'PASS' if ok else 'FAIL'} sha={sha}: {detail}")
        return 0 if ok else 1
    if args.shard and args.selectors:
        parser.error("shard cannot be combined with selectors")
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
    targets = shard_files(args.shard) if args.shard else (args.selectors or gate_files())
    env = {key: value for key, value in os.environ.items() if key not in DISPLAY_KEYS}
    env[OPT_IN_ENV] = "1"
    env["PYTHONUNBUFFERED"] = "1"  # preserve live progress through CI pipes
    env.setdefault("PLAYWRIGHT_BROWSERS_PATH", browsers_path())
    profile = Path(tempfile.mkdtemp(prefix="major-browser-profile-"))
    for key in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        env[key] = str(profile / key.lower())
    # This one module spends minutes observing real polling intervals. Its
    # four cases own separate loopback rooms, browsers and per-worker homes.
    # Keep mixed shards and local/narrow runs serial; preserve every node ID.
    parallel = (["-n", "4", "--dist", "load"] if args.shard and targets == [
        "tests/test_major_browser_journeys_requests.py"] else [])
    command = [sys.executable, "-m", "pytest", "-vv", "-rA",
               "-p", "no:cacheprovider", f"--junitxml={junit}", *parallel, *targets]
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
    if args.shard:
        print(f"major-browser-smoke: SHARD {args.shard}/{BROWSER_SHARDS} OK sha={sha}: {detail}; not release sign-off")
        return 0
    print(f"major-browser-smoke: PASS sha={sha} version={label}: {detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
