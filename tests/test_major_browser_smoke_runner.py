"""The MAJOR-release browser gate fails closed (#2354): skips and gaps are never a pass."""
from __future__ import annotations

import importlib.util
import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "smoothcast_major_browser_smoke", ROOT / "scripts" / "ci" / "major_browser_smoke.py")
smoke = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = smoke  # dataclasses resolve their module
SPEC.loader.exec_module(smoke)


def _junit(tmp_path, *, tests, failures=0, errors=0, skipped=0, nested=True):
    suite = (f'<testsuite name="pytest" tests="{tests}" failures="{failures}" '
             f'errors="{errors}" skipped="{skipped}"></testsuite>')
    path = tmp_path / "report.xml"
    path.write_text(f"<testsuites>{suite}</testsuites>" if nested else suite, encoding="utf-8")
    return smoke.parse_junit(path)


@pytest.mark.parametrize("nested", [True, False])
def test_all_journeys_passing_is_the_only_pass(tmp_path, nested):
    counts = _junit(tmp_path, tests=6, nested=nested)
    assert counts.passed == 6
    assert smoke.verdict(0, counts) == (True, "6 of 6 journeys passed")


@pytest.mark.parametrize("kwargs, returncode, reason", [
    ({"tests": 6, "skipped": 6}, 0, "6 journey(s) skipped"),
    ({"tests": 6, "skipped": 1}, 0, "1 journey(s) skipped"),
    ({"tests": 0}, 5, "no journeys were collected"),
    ({"tests": 6, "failures": 1}, 1, "1 failed, 0 errored"),
    ({"tests": 6, "errors": 2}, 1, "0 failed, 2 errored"),
    ({"tests": 6}, 2, "pytest exited 2"),
])
def test_skips_empty_runs_and_failures_never_pass(tmp_path, kwargs, returncode, reason):
    ok, detail = smoke.verdict(returncode, _junit(tmp_path, **kwargs))
    assert not ok and reason in detail


def test_a_missing_report_fails():
    assert smoke.verdict(0, None) == (False, "no JUnit report (pytest exit 0)")


def test_a_missing_browser_fails_before_pytest_runs(monkeypatch, capsys):
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setattr(smoke, "browser_ready", lambda: "Playwright is not installed")
    ran = []
    monkeypatch.setattr(smoke.subprocess, "run", lambda *a, **k: ran.append(a) or
                        type("R", (), {"stdout": "abc123\n", "returncode": 0})())
    assert smoke.main([]) == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "Playwright is not installed" in out
    assert all(cmd[0][0] == "git" for cmd in ran), "pytest must not start"


def test_refuses_to_nest_inside_pytest(monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", "1")
    assert smoke.main([]) == 2


def test_journey_files_exist_and_every_journey_is_gated():
    files = sorted(ROOT.glob(smoke.JOURNEYS))
    assert files, "the MAJOR gate has no journey files"
    for path in files:
        module = importlib.import_module(path.stem)
        marks = {mark.name: mark for mark in module.pytestmark}
        assert {"e2e", "major_browser", "skipif"} <= set(marks), path.name
        assert "SMOOTHCAST_BROWSER_SMOKE" in marks["skipif"].kwargs["reason"], path.name


def test_the_gate_runs_the_existing_browser_suites_too():
    files = smoke.gate_files()
    assert files[0].startswith("tests/test_major_browser_journeys")
    for suite in smoke.EXISTING_BROWSER_SUITES:
        assert suite in files and (ROOT / suite).is_file(), suite


def playwright_driven(source):
    """Recognise explicit Playwright imports and literal pytest.importorskip calls."""
    nodes = list(ast.walk(ast.parse(source)))
    pytest_names, require_names = set(), set()
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split('.')[0] == 'playwright':
                    return True
                if alias.name == 'pytest':
                    pytest_names.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            if (node.module or '').split('.')[0] == 'playwright':
                return True
            if node.module == 'pytest':
                require_names.update(alias.asname or alias.name for alias in node.names
                                     if alias.name == 'importorskip')
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Name) and func.id in require_names
                or isinstance(func, ast.Attribute) and func.attr == 'importorskip'
                and isinstance(func.value, ast.Name) and func.value.id in pytest_names):
            continue
        arg = node.args[0] if node.args else next(
            (kw.value for kw in node.keywords if kw.arg == 'modname'), None)
        if (isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                and arg.value.split('.')[0] == 'playwright'):
            return True
    return False


def browser_suite_paths(root):
    return {path.relative_to(root).as_posix() for path in root.glob("tests/test_*.py")
            if playwright_driven(path.read_text(encoding="utf-8"))}


def test_every_playwright_suite_is_in_the_major_gate():
    """A new real-browser test file cannot silently stay outside the MAJOR gate."""
    driving = browser_suite_paths(ROOT)
    assert driving, "no Playwright-driven suites found; the scan is broken"
    missing = driving - set(smoke.gate_files())
    assert not missing, f"add to EXISTING_BROWSER_SUITES: {sorted(missing)}"


@pytest.mark.parametrize("source,expected", [
    ("import playwright", True),
    ("from playwright.sync_api import sync_playwright", True),
    ("import os, playwright.sync_api as pw", True),
    ('import pytest\npytest.importorskip("playwright.sync_api")', True),
    ('import pytest as pt\npt.importorskip(\n    "playwright.async_api"\n)', True),
    ('from pytest import importorskip as require\nrequire("playwright")', True),
    ('import pytest\npytest.importorskip(modname="playwright.sync_api")', True),
    ('# import playwright\n"""from playwright import example"""', False),
    ('"""\nimport playwright\n"""', False),
    ('import pytest\npytest.importorskip("playwright_fake")', False),
    ('from .playwright import helper', False),
    ('import pytest\npytest.importorskip("other")', False),
])
def test_playwright_inventory_recognises_real_import_forms(source, expected):
    assert playwright_driven(source) is expected


def test_importorskip_suite_cannot_escape_inventory(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_direct.py").write_text("import playwright", encoding="utf-8")
    (tests / "test_optional.py").write_text(
        'import pytest\npytest.importorskip("playwright.sync_api")', encoding="utf-8")
    (tests / "test_unrelated.py").write_text("import json", encoding="utf-8")
    gated = {"tests/test_direct.py"}
    assert browser_suite_paths(tmp_path) - gated == {"tests/test_optional.py"}
    assert browser_suite_paths(tmp_path) - (gated | {"tests/test_optional.py"}) == set()


class _Run:
    """Stub subprocess.run: git identity, git status, then a pytest that writes JUnit."""

    def __init__(self, *, dirty=False, tests=6, skipped=0):
        self.dirty, self.tests, self.skipped, self.pytest_env = dirty, tests, skipped, None

    def __call__(self, command, **kwargs):
        if command[:2] == ["git", "rev-parse"]:
            out = "0123456789abcdef0123456789abcdef01234567\n"
        elif command[:2] == ["git", "status"]:
            out = " M src/portal.py\n" if self.dirty else ""
        else:
            self.pytest_env = kwargs["env"]
            self.pytest_command = command
            junit = Path(next(a for a in command if a.startswith("--junitxml="))[len("--junitxml="):])
            junit.write_text(f'<testsuite tests="{self.tests}" failures="0" errors="0" '
                             f'skipped="{self.skipped}"/>', encoding="utf-8")
            out = ""
        return type("Done", (), {"stdout": out, "returncode": 0})()


def _main(monkeypatch, tmp_path, run, argv=()):
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setattr(smoke, "browser_ready", lambda: None)
    monkeypatch.setattr(smoke.subprocess, "run", run)
    return smoke.main(["--junit", str(tmp_path / "r.xml"), *argv])


def test_a_clean_full_run_is_sign_off_evidence(monkeypatch, tmp_path, capsys):
    run = _Run()
    assert _main(monkeypatch, tmp_path, run) == 0
    assert "PASS sha=0123456789abcdef0123456789abcdef01234567" in capsys.readouterr().out
    assert run.pytest_env["SMOOTHCAST_BROWSER_SMOKE"] == "1"
    assert "DISPLAY" not in run.pytest_env and "WAYLAND_DISPLAY" not in run.pytest_env
    assert run.pytest_env["PLAYWRIGHT_BROWSERS_PATH"]
    assert "major-browser-profile-" in run.pytest_env["XDG_CONFIG_HOME"]


@pytest.mark.parametrize("run, argv, reason", [
    (_Run(dirty=True), (), "uncommitted or untracked changes"),
    (_Run(), ("tests/test_major_browser_journeys.py::test_x",), "narrowed to selected journeys"),
])
def test_green_runs_that_cannot_sign_off_exit_three(monkeypatch, tmp_path, capsys, run, argv, reason):
    assert _main(monkeypatch, tmp_path, run, argv) == 3
    out = capsys.readouterr().out
    assert "UNQUALIFIED" in out and reason in out and " PASS " not in out


def test_skipped_journeys_fail_even_when_pytest_exits_zero(monkeypatch, tmp_path, capsys):
    assert _main(monkeypatch, tmp_path, _Run(skipped=6)) == 1
    assert "FAIL" in capsys.readouterr().out


def test_unknown_sha_cannot_sign_off():
    assert smoke.unqualified_reasons("unknown", [], False) == ["source SHA unknown"]
    assert smoke.unqualified_reasons("abc", [], False) == []


@pytest.mark.parametrize("history", ["{}", '{"test_local_dialogue_replay":90,"test_portal_rich_identity":30}'])
def test_local_playback_browser_suites_are_sharded_exactly_once(monkeypatch, history):
    """Exercise all new browser coverage, including the importorskip-based suite."""
    monkeypatch.setenv("SMOOTHCAST_BROWSER_WEIGHTS", history)
    files = [file for i in range(1, smoke.BROWSER_SHARDS + 1)
             for file in smoke.shard_files(i)]
    for suite in ("tests/test_local_dialogue_replay.py",
                  "tests/test_portal_rich_identity.py",
                  "tests/test_local_metadata_readiness.py",
                  "tests/test_dialogue_ownership.py",
                  "tests/test_local_control_layout.py",
                  "tests/test_first_run_local_journey.py",
                  "tests/test_local_control_churn.py",
                  "tests/test_pwa_offline.py",
                  "tests/test_web_journey_daemon.py"):
        assert (ROOT / suite).is_file()
        assert files.count(suite) == 1, suite


def test_external_live_suite_is_in_the_gate():
    assert "tests/test_portal_live_external.py" in smoke.gate_files()


@pytest.mark.parametrize("report", [
    '<testsuites/>',
    '<not-junit><testsuite tests="1" failures="0" errors="0" skipped="0"/></not-junit>',
    '<testsuite tests="1" failures="-1" errors="0" skipped="0"/>',
    '<testsuite tests="1" failures="1" errors="1" skipped="0"/>',
    '<testsuite tests="1" failures="0" errors="0"/>',
    '<testsuite tests="one" failures="0" errors="0" skipped="0"/>',
    '<testsuite',
])
def test_bad_report_cannot_sign_off(monkeypatch, tmp_path, capsys, report):
    class BadReport(_Run):
        def __call__(self, command, **kwargs):
            result = super().__call__(command, **kwargs)
            if command[0] != "git":
                (tmp_path / "r.xml").write_text(report, encoding="utf-8")
            return result

    assert _main(monkeypatch, tmp_path, BadReport()) == 1
    out = capsys.readouterr()
    assert "FAIL" in out.err and "malformed JUnit" in out.err
    assert " PASS " not in out.out


def test_stale_report_is_removed_before_pytest(monkeypatch, tmp_path, capsys):
    old = tmp_path / "r.xml"
    old.write_text('<testsuite tests="5" failures="0" errors="0" skipped="0"/>',
                   encoding="utf-8")

    class NoReport(_Run):
        def __call__(self, command, **kwargs):
            if command[0] == "git":
                return super().__call__(command, **kwargs)
            assert not old.exists()
            return type("Done", (), {"returncode": 0})()

    assert _main(monkeypatch, tmp_path, NoReport()) == 1
    assert "no JUnit report" in capsys.readouterr().out


def test_invalid_counters_fail_even_without_xml():
    assert not smoke.verdict(0, smoke.Counts(1, -1, 0, 0))[0]
    assert not smoke.verdict(0, smoke.Counts(1, 0, 2, 0))[0]


def test_shards_partition_every_gate_file_exactly_once():
    files = smoke.gate_files()
    shards = [smoke.shard_files(i) for i in range(1, smoke.BROWSER_SHARDS + 1)]
    assert sorted(file for shard in shards for file in shard) == sorted(files)
    assert all(shards)
    assert max(map(len, shards)) - min(map(len, shards)) <= 1
    with pytest.raises(ValueError):
        smoke.shard_files(0)


def test_shard_success_is_not_release_sign_off(monkeypatch, tmp_path, capsys):
    assert _main(monkeypatch, tmp_path, _Run(), ("--shard", "1")) == 0
    out = capsys.readouterr().out
    assert f"SHARD 1/{smoke.BROWSER_SHARDS} OK" in out and "not release sign-off" in out and " PASS " not in out


def _shard_evidence(tmp_path, monkeypatch):
    import xml.etree.ElementTree as ET

    files = [f"tests/test_example_{i}.py" for i in range(9)]
    monkeypatch.setattr(smoke, "gate_files", lambda: files)
    sha = "a" * 40
    root = tmp_path / "pieces"
    root.mkdir()
    for i in range(1, smoke.BROWSER_SHARDS + 1):
        shard = smoke.shard_files(i)
        folder = root / f"browser-piece-{sha}.2.{i}"
        folder.mkdir()
        suite = ET.Element("testsuite", tests=str(len(shard)), failures="0", errors="0", skipped="0")
        for file in shard:
            ET.SubElement(suite, "testcase", classname=Path(file).stem, name="test_case")
        ET.ElementTree(suite).write(folder / "browser-journeys.xml")
    return root, sha


def test_merge_exact_shards_preserves_every_case(tmp_path, monkeypatch):
    root, sha = _shard_evidence(tmp_path, monkeypatch)
    output = tmp_path / "combined.xml"
    assert smoke.merge_shards(root, output, sha, "2") == smoke.Counts(9, 0, 0, 0)
    assert smoke.verdict(0, smoke.parse_junit(output))[0]


@pytest.mark.parametrize("defect", ["missing", "wrong-attempt", "duplicate", "omitted", "false-green", "empty"])
def test_merge_refuses_incomplete_or_inconsistent_evidence(tmp_path, monkeypatch, defect):
    import xml.etree.ElementTree as ET
    import shutil

    root, sha = _shard_evidence(tmp_path, monkeypatch)
    folder = root / f"browser-piece-{sha}.2.1"
    report = folder / "browser-journeys.xml"
    if defect == "missing":
        shutil.rmtree(folder)
    elif defect == "wrong-attempt":
        folder.rename(root / f"browser-piece-{sha}.1.1")
    else:
        suite = ET.parse(report).getroot()
        cases = list(suite)
        if defect == "duplicate":
            suite.append(cases[0])
            suite.set("tests", str(len(suite)))
        elif defect == "omitted":
            suite.remove(cases[0])
            suite.set("tests", str(len(suite)))
        elif defect == "false-green":
            ET.SubElement(cases[0], "failure")
        else:
            suite.clear()
        ET.ElementTree(suite).write(report)
    with pytest.raises((ValueError, KeyError)):
        smoke.merge_shards(root, tmp_path / "combined.xml", sha, "2")


def test_merge_preserves_red_evidence_and_refuses_signoff(tmp_path, monkeypatch):
    import xml.etree.ElementTree as ET

    root, sha = _shard_evidence(tmp_path, monkeypatch)
    report = root / f"browser-piece-{sha}.2.1" / "browser-journeys.xml"
    suite = ET.parse(report).getroot()
    ET.SubElement(suite[0], "skipped")
    suite.set("skipped", "1")
    ET.ElementTree(suite).write(report)
    output = tmp_path / "combined.xml"
    counts = smoke.merge_shards(root, output, sha, "2")
    assert counts == smoke.Counts(9, 0, 0, 1)
    assert not smoke.verdict(0, counts)[0]


def test_weighted_browser_shards_balance_longest_files_first(monkeypatch):
    import json

    files = [f"tests/test_example_{i}.py" for i in range(8)]
    costs = dict(zip(files, [90, 80, 70, 60, 60, 50, 40, 30]))
    monkeypatch.setattr(smoke, "gate_files", lambda: files)
    monkeypatch.delenv("SMOOTHCAST_BROWSER_WEIGHTS", raising=False)
    unweighted = [sum(costs[file] for file in smoke.shard_files(i, count=4)) for i in range(1, 5)]
    monkeypatch.setenv("SMOOTHCAST_BROWSER_WEIGHTS",
                       json.dumps({Path(file).stem: value for file, value in costs.items()}))
    groups = [smoke.shard_files(i, count=4) for i in range(1, 5)]
    assert sorted(file for group in groups for file in group) == sorted(files)
    assert max(sum(costs[file] for file in group) for group in groups) < max(unweighted)
    assert groups == [smoke.shard_files(i, count=4) for i in range(1, 5)]


def test_timing_history_is_optional_and_bounded(monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_BROWSER_WEIGHTS", '{"test_missing":100,"test_bad":NaN}')
    assert smoke.shard_files(1) == smoke.gate_files()[::smoke.BROWSER_SHARDS]
    assert smoke.timing_weights('{"test_a":1.5,"test_b":-1,"test_c":true,"test_d":1e99}') == {"test_a":1.5}
    assert smoke.timing_weights("invalid") == {}
    assert smoke.timing_weights(" " * 16385) == {}


def test_timing_export_uses_only_fully_passing_modules(tmp_path):
    import json

    report = tmp_path / "combined.xml"
    report.write_text('<testsuite tests="5" failures="1" errors="1" skipped="1">'
                      '<testcase classname="tests.test_green" name="test_ok" time="12.5"/>'
                      '<testcase classname="tests.test_red" name="test_bad" time="0.1"><failure/></testcase>'
                      '<testcase classname="tests.test_skip" name="test_skip" time="0"><skipped/></testcase>'
                      '<testcase classname="tests.test_mixed" name="test_ok" time="2"/>'
                      '<testcase classname="tests.test_mixed" name="test_bad" time="0.5"><error/></testcase>'
                      '</testsuite>', encoding="utf-8")
    assert json.loads(smoke.export_timings(report)) == {"test_green": 12.5}


@pytest.mark.parametrize("targets, argv, parallel", [
    (["tests/test_major_browser_journeys_requests.py"], ["--shard", "1"], True),
    (["tests/test_major_browser_journeys_requests.py", "tests/test_portal_queue_browser.py"],
     ["--shard", "1"], False),
    (["tests/test_portal_queue_browser.py"], ["--shard", "1"], False),
    (["tests/test_major_browser_journeys_requests.py"], [], False),
])
def test_only_isolated_request_budget_shard_runs_in_parallel(monkeypatch, tmp_path,
                                                              targets, argv, parallel):
    monkeypatch.setattr(smoke, "shard_files", lambda _index: targets)
    monkeypatch.setattr(smoke, "gate_files", lambda: targets)
    run = _Run()
    assert _main(monkeypatch, tmp_path, run, argv) == 0
    command = run.pytest_command
    assert command[-len(targets):] == targets
    if parallel:
        assert command[-len(targets) - 4:-len(targets)] == ["-n", "4", "--dist", "load"]
    else:
        assert "-n" not in command and "--dist" not in command
