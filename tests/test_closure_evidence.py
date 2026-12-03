import importlib.util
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
    import sys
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
