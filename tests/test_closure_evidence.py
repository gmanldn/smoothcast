import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
SPEC = importlib.util.spec_from_file_location(
    "closure_evidence", Path(__file__).resolve().parents[1] / "scripts" / "ci" / "closure_evidence.py")
assert SPEC is not None and SPEC.loader is not None
E = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(E)


def reports(*cases):
    return {platform: list(cases) for platform in E.PLATFORMS}


def test_exact_case_and_parameterized_cases():
    data = reports(("tests.test_core.Example", "test_one[a]", "passed"),
                   ("tests.test_core.Example", "test_one[b]", "passed"),
                   ("tests.test_core.Example", "test_other", "passed"))
    result = E.check(data, "tests/test_core.py::Example::test_one")
    assert result == "linux: 2 required cases passed; macos: 2 required cases passed; windows: 2 required cases passed"
    assert E.check(data, "'linux:tests/test_core.py::Example::test_one[a]'") == "linux: 1 required cases passed"


@pytest.mark.parametrize("status", ["failure", "error", "skipped"])
def test_required_red_or_skipped_case_never_counts(status):
    data = reports(("tests.test_core", "test_example", "passed"))
    data["windows"] = [("tests.test_core", "test_example", status)]
    with pytest.raises(E.EvidenceError, match="windows"):
        E.check(data, "tests/test_core.py::test_example")
    assert E.check(data, "linux:tests/test_core.py::test_example") == "linux: 1 required cases passed"


def test_missing_duplicate_and_unrelated_cases_refuse():
    data = reports(("tests.test_core_extra", "test_example", "passed"))
    with pytest.raises(E.EvidenceError, match="missing"):
        E.check(data, "tests/test_core.py")
    data = reports(*[("tests.test_core", "test_example", "passed")] * 2)
    with pytest.raises(E.EvidenceError, match="duplicate"):
        E.check(data, "tests/test_core.py")


def test_bounded_report_rejects_malformed_or_unsafe_xml(tmp_path):
    file = tmp_path / "regression-results.xml"
    file.write_text('<testsuites><testsuite><testcase classname="tests.test_core" name="test_example"/></testsuite></testsuites>', encoding="utf-8")
    assert E.load_report(file) == [("tests.test_core", "test_example", "passed")]
    for invalid in ("<testsuites>", "<!DOCTYPE x><testsuites/>", "<testsuites/>"):
        file.write_text(invalid, encoding="utf-8")
        with pytest.raises(E.EvidenceError):
            E.load_report(file)


def test_exact_run_downloads_each_platform_once():
    calls = []

    def download(args, **kwargs):
        calls.append(args)
        path = Path(args[args.index("--dir") + 1]) / "regression-results.xml"
        path.write_text('<testsuite><testcase classname="tests.test_core" name="test_example"/></testsuite>', encoding="utf-8")
        return SimpleNamespace(returncode=0)

    sha = "a" * 40
    result = E.fetch_reports("gmanldn/smoothcast", sha, 10, run=download)
    assert len(calls) == 3 and set(result) == set(E.PLATFORMS)
    for call, runner in zip(calls, E.PLATFORMS.values()):
        assert call[3] == "10"
        assert f"regressions-{sha}-{runner}" in call
    assert E.check(result, "tests/test_core.py::test_example").count("passed") == 3


@pytest.mark.parametrize("selector", ["", "../tests/a.py", "tests/a.py::", "tests/a.py; rm", "tests/a.py::foo\nnot-a-test"])
def test_invalid_selectors(selector):
    with pytest.raises(E.EvidenceError):
        E.selectors(selector)


def test_module_level_skip_is_kept_under_its_module_and_still_refuses_a_required_module(tmp_path):
    file = tmp_path / "regression-results.xml"
    file.write_text(
        '<testsuites><testsuite>'
        '<testcase classname="tests.test_core" name="test_example"/>'
        '<testcase classname="" name="tests.test_skipped_module"><skipped message="no display"/></testcase>'
        '</testsuite></testsuites>', encoding="utf-8")
    cases = E.load_report(file)
    assert ("tests.test_skipped_module", "<module>", "skipped") in cases
    assert ("tests.test_core", "test_example", "passed") in cases
    data = reports(*cases)
    assert E.check(data, "tests/test_core.py::test_example").startswith("linux: 1 required cases passed")
    with pytest.raises(E.EvidenceError):
        E.check(data, "tests/test_skipped_module.py")
    file.write_text('<testsuites><testsuite><testcase classname="" name=""/></testsuite></testsuites>',
                    encoding="utf-8")
    with pytest.raises(E.EvidenceError, match="no identity"):
        E.load_report(file)


def test_shared_archive_cache_reuses_only_digest_verified_evidence(tmp_path, monkeypatch):
    import hashlib
    import io
    import json
    import zipfile

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("regression-results.xml",
                         '<testsuite><testcase classname="tests.test_core" name="test_example"/></testsuite>')
    data = buffer.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    sha = "a" * 40
    entries = [{"name": f"regressions-{sha}-{runner}", "id": i + 1,
                "digest": f"sha256:{digest}", "expired": False, "size_in_bytes": len(data),
                "workflow_run": {"id": 10, "head_sha": sha}}
               for i, runner in enumerate(E.PLATFORMS.values())]
    downloads = []

    def run(args, **kwargs):
        if "/artifacts?" in args[2]:
            return SimpleNamespace(returncode=0, stdout=json.dumps(
                {"total_count": len(entries), "artifacts": entries}))
        downloads.append(args[2])
        kwargs["stdout"].write(data)
        return SimpleNamespace(returncode=0)

    for _ in range(2):
        result = E.fetch_reports("gmanldn/smoothcast", sha, 10, run=run, cache_dir=tmp_path)
        assert E.check(result, "tests/test_core.py::test_example").count("passed") == 3
    assert len(downloads) == 1  # identical archives share a digest
    (tmp_path / f"{digest}.zip").write_bytes(b"corrupt")
    E.fetch_reports("gmanldn/smoothcast", sha, 10, run=run, cache_dir=tmp_path)
    assert len(downloads) == 2
    entries[0]["expired"] = True
    with pytest.raises(E.EvidenceError, match="expired"):
        E.fetch_reports("gmanldn/smoothcast", sha, 10, run=run, cache_dir=tmp_path)
    assert len(downloads) == 2


# Opt-in browser journeys (#3595): the portable lanes always skip them, so their only
# evidence is the qualify-test browser-journeys job, checked when the receipt says linux:.
JOURNEY = "tests.test_major_browser_journeys_settings"


def test_a_skipped_case_is_named_as_skipped_and_never_a_pass():
    data = reports(("tests.test_core", "test_example", "skipped"))
    with pytest.raises(E.EvidenceError, match="skipped.*never a pass"):
        E.check(data, "tests/test_core.py::test_example")


def test_a_skipped_browser_journey_explains_the_linux_prefix_and_evidence_job():
    data = reports((JOURNEY, "test_one", "skipped"))
    with pytest.raises(E.EvidenceError) as info:
        E.check(data, "tests/test_major_browser_journeys_settings.py::test_one")
    text = str(info.value)
    assert "opt-in browser journey" in text and "SMOOTHCAST_BROWSER_SMOKE" in text
    assert "linux:tests/test_major_browser_journeys_settings.py::test_one" in text
    assert E.BROWSER_JOB in text


def test_linux_browser_journey_is_proved_only_by_the_browser_journeys_report():
    selector = "linux:tests/test_major_browser_journeys_settings.py::test_one"
    data = reports((JOURNEY, "test_one", "skipped"))  # the portable lane's skip is not consulted
    with pytest.raises(E.EvidenceError, match="no browser-journeys evidence"):
        E.check(data, selector)
    data[E.BROWSER] = None  # the artifact was looked for and is not there
    with pytest.raises(E.EvidenceError, match="no browser-journeys evidence"):
        E.check(data, selector)
    data[E.BROWSER] = [(JOURNEY, "test_one", "passed")]
    assert E.check(data, selector) == "linux: 1 required cases passed"
    for status in ("failure", "error", "skipped"):
        data[E.BROWSER] = [(JOURNEY, "test_one", status)]
        with pytest.raises(E.EvidenceError, match=status):
            E.check(data, selector)
    # A portable selector never reads the browser report, and the browser pass never masks it.
    data[E.BROWSER] = [(JOURNEY, "test_one", "passed"), ("tests.test_core", "test_example", "passed")]
    data["linux"] = [("tests.test_core", "test_example", "failure")]
    with pytest.raises(E.EvidenceError, match="linux"):
        E.check(data, "linux:tests/test_core.py::test_example")


def test_browser_report_is_fetched_once_and_only_when_a_journey_is_required():
    calls = []

    def download(args, **kwargs):
        calls.append(args)
        if args[:2] == ["gh", "api"]:
            return SimpleNamespace(returncode=0, stdout=json.dumps({
                "id": 10, "head_sha": "b" * 40, "head_branch": "develop",
                "path": ".github/workflows/qualify-test.yml", "run_attempt": 2}))
        if "--dir" in args:
            path = Path(args[args.index("--dir") + 1]) / E.BROWSER_XML
            path.with_name(E.BROWSER_IDENTITY).write_text(f"{'b' * 40} 10 2")
            path.write_text(f'<testsuite><testcase classname="{JOURNEY}" name="test_one"/></testsuite>',
                            encoding="utf-8")
        return SimpleNamespace(returncode=0)

    sha = "b" * 40
    data = reports(("tests.test_core", "test_example", "passed"))
    E.add_browser_report(data, "gmanldn/smoothcast", sha, 10, "tests/test_core.py", run=download)
    assert calls == [] and E.BROWSER not in data
    selector = "linux:tests/test_major_browser_journeys_settings.py::test_one"
    for _ in range(2):
        E.add_browser_report(data, "gmanldn/smoothcast", sha, 10, selector, run=download)
    assert len(calls) == 3 and f"browser-journeys-{sha}" in calls[1] and "10" in calls[1]
    assert E.check(data, selector) == "linux: 1 required cases passed"
    missing = reports()
    E.add_browser_report(missing, "gmanldn/smoothcast", sha, 10, selector,
                         run=lambda args, **kw: SimpleNamespace(returncode=1))
    assert missing[E.BROWSER] is None
    with pytest.raises(E.EvidenceError, match="no browser-journeys evidence"):
        E.check(missing, selector)



def test_snapshot_keeps_completed_lane_and_rejects_interrupted_or_partial_receipts():
    import json

    sha = "a" * 40
    rows = [{"name": f"Regressions / Regression suite ({runner})",
             "status": "completed", "conclusion": conclusion}
            for runner, conclusion in zip(E.PLATFORMS.values(), ("success", "timed_out", "failure"))]

    def run(args, **kwargs):
        if args[1] == "api":
            obj = ({"jobs": rows, "total_count": len(rows)} if "/jobs?" in args[2]
                   else {"id": 10, "head_sha": sha, "head_branch": "develop",
                         "path": ".github/workflows/qualify-test.yml", "event": "push", "run_attempt": 2})
            return SimpleNamespace(returncode=0, stdout=json.dumps(obj))
        dest = Path(args[args.index("--dir") + 1])
        assert dest.name != "macos"
        (dest / "regression-exit.txt").write_text("0" if dest.name == "linux" else "2")
        (dest / "regression-identity.txt").write_text(f"{sha} 10 2\n")
        (dest / "regression-results.xml").write_text(
            '<testsuite><testcase classname="tests.test_core" name="test_example"/></testsuite>')
        return SimpleNamespace(returncode=0)

    result = E.fetch_snapshot_reports("gmanldn/smoothcast", sha, 10, run=run)
    assert set(result) == {"linux", E.BROWSER}
    assert E.check(result, "linux:tests/test_core.py::test_example") == "linux: 1 required cases passed"
    with pytest.raises(E.EvidenceError, match="macos"):
        E.check(result, "tests/test_core.py::test_example")
    assert result[E.BROWSER] is None


@pytest.mark.parametrize("conclusion,exit_code,outcome,extra_native,attempt,accepted", [
    ("success", "0", "", False, 2, True),
    ("success", "1", "<failure/>", False, 2, False),
    ("success", "0", "<failure/>", False, 2, False),
    ("success", "0", "<error/>", False, 2, False),
    ("success", "0", "", False, 1, False),
    ("success", "0", "", True, 2, False),
    ("cancelled", "0", "", False, 2, False),
    ("failure", "0", "", False, 2, False),
    ("timed_out", "0", "", False, 2, False),
])
def test_snapshot_macos_advisory_requires_actual_positive_evidence(
        conclusion, exit_code, outcome, extra_native, attempt, accepted):
    sha = "a" * 40
    rows = [{"name": "Regressions / Native macOS advisory (2.7.0)",
             "status": "completed", "conclusion": conclusion}]
    if extra_native:
        rows.append({"name": "Regressions / Regression suite (macos-15)",
                     "status": "completed", "conclusion": "success"})
    meta = {"id": 10, "head_sha": sha, "head_branch": "develop",
            "path": ".github/workflows/qualify-test.yml", "event": "push",
            "run_attempt": 2}

    def run(args, **kwargs):
        if args[1] == "api":
            obj = {"jobs": rows, "total_count": len(rows)} if "/jobs?" in args[2] else meta
            return SimpleNamespace(returncode=0, stdout=json.dumps(obj))
        dest = Path(args[args.index("--dir") + 1])
        assert dest.name == "macos"
        (dest / "regression-exit.txt").write_text(exit_code)
        (dest / "regression-identity.txt").write_text(f"{sha} 10 {attempt}")
        (dest / "regression-results.xml").write_text(
            '<testsuite><testcase classname="tests.test_core" name="test_example">'
            + outcome + '</testcase><testcase classname="tests.test_core" name="test_skip">'
            '<skipped/></testcase></testsuite>')
        return SimpleNamespace(returncode=0)

    result = E.fetch_snapshot_reports("gmanldn/smoothcast", sha, 10, run=run)
    assert ("macos" in result) == accepted
    if accepted:
        assert E.check(result, "macos:tests/test_core.py::test_example") == "macos: 1 required cases passed"
        with pytest.raises(E.EvidenceError, match="skipped"):
            E.check(result, "macos:tests/test_core.py::test_skip")


@pytest.mark.parametrize("provenance", [None, "{sha} 10 1", "{sha} 11 2", "bad 10 2", "garbage"])
def test_snapshot_rejects_missing_or_stale_attempt_artifact(provenance):
    import json

    sha = "a" * 40
    meta = {"id": 10, "head_sha": sha, "head_branch": "develop", "run_attempt": 2,
            "path": ".github/workflows/qualify-test.yml", "event": "push"}
    rows = [{"name": f"Regressions / Regression suite ({E.PLATFORMS['linux']})",
             "status": "completed", "conclusion": "success"}]

    def run(args, **kwargs):
        if args[1] == "api":
            if "/jobs?" in args[2]:
                assert "/attempts/2/jobs?" in args[2]
                obj = {"jobs": rows, "total_count": len(rows)}
            else:
                obj = meta
            return SimpleNamespace(returncode=0, stdout=json.dumps(obj))
        dest = Path(args[args.index("--dir") + 1])
        (dest / "regression-exit.txt").write_text("0")
        (dest / "regression-results.xml").write_text(
            '<testsuite><testcase classname="tests.test_core" name="test_example"/></testsuite>')
        if provenance is not None:
            (dest / "regression-identity.txt").write_text(provenance.format(sha=sha))
        return SimpleNamespace(returncode=0)

    result = E.fetch_snapshot_reports("gmanldn/smoothcast", sha, 10, run=run)
    assert "linux" not in result


def test_snapshot_refuses_attempt_change_after_collecting_reports():
    import json

    sha = "a" * 40
    meta = {"id": 10, "head_sha": sha, "head_branch": "develop", "run_attempt": 2,
            "path": ".github/workflows/qualify-test.yml", "event": "push"}
    rows = [{"name": f"Regressions / Regression suite ({E.PLATFORMS['linux']})",
             "status": "completed", "conclusion": "success"}]

    def run(args, **kwargs):
        if args[1] == "api":
            obj = {"jobs": rows, "total_count": len(rows)} if "/jobs?" in args[2] else meta
            return SimpleNamespace(returncode=0, stdout=json.dumps(obj))
        dest = Path(args[args.index("--dir") + 1])
        (dest / "regression-exit.txt").write_text("0")
        (dest / "regression-identity.txt").write_text(f"{sha} 10 2")
        (dest / "regression-results.xml").write_text(
            '<testsuite><testcase classname="tests.test_core" name="test_example"/></testsuite>')
        meta["run_attempt"] = 3
        return SimpleNamespace(returncode=0)

    with pytest.raises(E.EvidenceError, match="attempt changed"):
        E.fetch_snapshot_reports("gmanldn/smoothcast", sha, 10, run=run)


@pytest.mark.parametrize("identity,attempts,pinned,passed", [
    ("{sha} 10 2", [2, 2], 2, True),
    ("{sha} 10 1", [2], 2, False),
    ("{sha} 11 2", [2], 2, False),
    (None, [2], 2, False),
    ("{sha} 10 2", [2, 3], 2, False),
    ("{sha} 10 3", [3], 2, False),
])
def test_browser_snapshot_requires_same_attempt(identity, attempts, pinned, passed):
    sha = "b" * 40
    current = iter(attempts)
    def transport(args, **kwargs):
        if args[:2] == ["gh", "api"]:
            return SimpleNamespace(returncode=0, stdout=json.dumps({
                "id": 10, "head_sha": sha, "head_branch": "develop",
                "path": ".github/workflows/qualify-test.yml", "run_attempt": next(current)}))
        destination = Path(args[args.index("--dir") + 1])
        (destination / E.BROWSER_XML).write_text(
            f'<testsuite><testcase classname="{JOURNEY}" name="test_one"/></testsuite>')
        if identity is not None:
            (destination / E.BROWSER_IDENTITY).write_text(identity.format(sha=sha))
        return SimpleNamespace(returncode=0)

    data = E.SnapshotReports(pinned, repository="gmanldn/smoothcast", sha=sha, run_id=10)
    selector = "linux:tests/test_major_browser_journeys_settings.py::test_one"
    E.add_browser_report(data, "gmanldn/smoothcast", sha, 10, selector, run=transport)
    if passed:
        assert E.check(data, selector) == "linux: 1 required cases passed"
    else:
        assert data[E.BROWSER] is None
        with pytest.raises(E.EvidenceError):
            E.check(data, selector)


@pytest.mark.parametrize("foreign", [{"repository": "other/project"}, {"sha": "a" * 40},
                                     {"run_id": 11}])
@pytest.mark.parametrize("cached", [False, True])
def test_browser_report_refuses_foreign_snapshot_even_when_cached(foreign, cached):
    identity = dict(repository="gmanldn/smoothcast", sha="b" * 40, run_id=10)
    data = E.SnapshotReports(2, **(identity | foreign))
    if cached:
        data[E.BROWSER] = [(JOURNEY, "test_one", "passed")]

    def no_transport(*args, **kwargs):
        pytest.fail("must reject foreign snapshot before API or cached report use")

    with pytest.raises(E.EvidenceError, match="mismatched snapshot report identity"):
        E.add_browser_report(data, **identity,
                             required="linux:tests/test_major_browser_journeys_settings.py::test_one",
                             run=no_transport)
