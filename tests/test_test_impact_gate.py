"""Granite declaration preflight: no network or candidate-code execution."""
import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import test_impact_gate as gate

BASE, HEAD = "a" * 40, "b" * 40
PATH = "src/player.py"
TEST = "tests/test_player.py"


def declaration(paths=None):
    checks = {kind: {"disposition": "not_applicable", "rationale": "Outside this slice"}
              for kind in gate.KINDS}
    checks["regression"] = {"disposition": "added", "rationale": "Protect source identity",
                            "tests": [TEST + "::test_source_identity"],
                            "evidence": {"status": "passed", "sha": HEAD,
                                         "command": "pytest " + TEST, "environment": "Linux",
                                         "passed": 1, "failed": 0, "skipped": 0}}
    return {"schema": 1, "base": BASE, "head": HEAD, "preserved": "Receiver ownership",
            "impact": [{"paths": paths or [PATH], "behaviour": "Fence local media",
                        "checks": checks}], "retired_tests": {}}


def validate(d, changes=None, files=(TEST,)):
    return gate.validate(d, base=BASE, head=HEAD, changes=changes or {PATH: "M"},
                         exists=lambda p: p in files)


def test_exact_declaration_and_explicit_unverified():
    d = declaration()
    assert validate(d) == []
    d["impact"][0]["checks"]["regression"]["evidence"] = {
        "status": "unverified", "reason": "Native checkout unavailable"}
    assert validate(d) == ["regression"]


@pytest.mark.parametrize("field,value", [("schema", True), ("schema", 2), ("head", "c" * 40),
                                           ("base", "c" * 40), ("preserved", " "), ("impact", [])])
def test_invalid_envelope(field, value):
    d = declaration()
    d[field] = value
    with pytest.raises(gate.Invalid):
        validate(d)


@pytest.mark.parametrize("change", [
    lambda r: r.update(paths=[PATH, PATH]),
    lambda r: r.update(paths=["src/unrelated.py"]),
    lambda r: r.update(behaviour=""),
    lambda r: r["checks"].pop("mutation"),
    lambda r: r["checks"]["regression"].update(tests=[]),
    lambda r: r["checks"]["regression"].update(tests=[TEST]),
    lambda r: r["checks"]["regression"].update(tests=["tests/missing.py::test_foo"]),
    lambda r: r["checks"]["regression"].update(disposition=[]),
    lambda r: r["checks"]["regression"]["evidence"].update(sha=BASE),
    lambda r: r["checks"]["regression"]["evidence"].update(status="skipped"),
    lambda r: r["checks"]["regression"]["evidence"].update(command=""),
    lambda r: r["checks"]["regression"]["evidence"].update(passed=0),
    lambda r: r["checks"]["regression"]["evidence"].update(passed=True),
    lambda r: r["checks"]["regression"]["evidence"].update(failed=1),
    lambda r: r["checks"]["regression"]["evidence"].update(skipped=1),
    lambda r: r["checks"]["unit"].update(evidence={"status": "passed"}),
])
def test_invalid_impact(change):
    d = declaration()
    change(d["impact"][0])
    with pytest.raises(gate.Invalid):
        validate(d)


def test_full_diff_and_no_duplicate_rows():
    d = declaration()
    with pytest.raises(gate.Invalid, match="omits"):
        validate(d, {PATH: "M", "src/other.py": "A"})
    d["impact"].append(copy.deepcopy(d["impact"][0]))
    with pytest.raises(gate.Invalid, match="duplicate"):
        validate(d)


def test_prose_exemption_is_narrow_and_requires_rationale():
    d = declaration(["docs/README.md"])
    d["impact"][0]["checks"]["regression"] = {"disposition": "not_applicable", "rationale": "Prose only"}
    assert validate(d, {"docs/README.md": "M"}) == []
    for path in [PATH, ".github/workflows/test.yml", "tests/test_player.py", "setup.py"]:
        d["impact"][0]["paths"] = [path]
        with pytest.raises(gate.Invalid, match="unit or regression"):
            validate(d, {path: "M"})


def test_deleted_test_files_require_existing_replacements():
    old = "tests/test_old.py"
    d = declaration([PATH, old])
    changes = {PATH: "M", old: "D"}
    with pytest.raises(gate.Invalid, match="retirement"):
        validate(d, changes)
    d["retired_tests"][old] = {"reason": "Equivalent stronger source fence", "replacements": [old]}
    with pytest.raises(gate.Invalid, match="replacement"):
        validate(d, changes)
    d["retired_tests"][old]["replacements"] = [TEST]
    assert validate(d, changes) == []


@pytest.mark.parametrize("raw", [b'{"schema":1,"schema":1}', b"not json", b"\xff", b" " * (gate.LIMIT + 1)])
def test_parser_rejects_ambiguous_or_excessive_input(raw):
    with pytest.raises(gate.Invalid):
        gate.parse(raw)


def test_actual_git_preflight_never_executes_candidate(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Test")
    for name in (PATH, TEST, "tests/test_retired.py"):
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("raise RuntimeError('must not execute candidate code')\n", encoding="utf-8")
    try:
        (tmp_path / "tests/test_link.py").symlink_to("test_player.py")
    except OSError:
        pass  # Windows may not grant symlink creation to the test process.
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (tmp_path / PATH).write_text("raise RuntimeError('not executed')\n", encoding="utf-8")
    (tmp_path / "tests/test_retired.py").unlink()
    (tmp_path / "src/with space.py").write_text("pass\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "change")
    head = git("rev-parse", "HEAD")
    changes = gate.changed_paths(tmp_path, base, head)
    assert changes == {PATH: "M", "src/with space.py": "A", "tests/test_retired.py": "D"}
    assert gate.test_files(tmp_path, head) == {TEST}
    with pytest.raises(gate.Invalid, match="no changed paths"):
        gate.changed_paths(tmp_path, head, head)
    d = declaration(list(changes))
    d.update(base=base, head=head)
    d["impact"][0]["checks"]["regression"]["evidence"] = {"status": "unverified", "reason": "Audit only"}
    d["retired_tests"] = {"tests/test_retired.py": {"reason": "Replaced", "replacements": [TEST]}}
    command = [sys.executable, str(Path(gate.__file__).resolve()), "--root", str(tmp_path),
               "--base", base, "--head", head]
    good = subprocess.run(command, input=json.dumps(d), text=True, capture_output=True, timeout=20)
    assert good.returncode == 0 and "UNVERIFIED" in good.stdout
    assert "REVIEW-TEST-SELECTOR-MISSING" in good.stdout
    d["head"] = HEAD
    bad = subprocess.run(command, input=json.dumps(d), text=True, capture_output=True, timeout=20)
    assert bad.returncode == 1 and "exact base/source SHA" in bad.stderr


def test_node_review_reports_removed_scope_replacement_and_parameter_change(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    path = tmp_path / TEST
    path.parent.mkdir(parents=True)
    path.write_text(
        "class TestPlayer:\n"
        " def test_old(self): assert True\n"
        " @pytest.mark.parametrize('kind', ['cast', 'dlna'])\n"
        " def test_profile(self, kind): assert kind\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    path.write_text(
        "class TestPlayer:\n"
        " @pytest.mark.xfail\n"
        " def test_new(self): assert True\n"
        " @pytest.mark.parametrize('kind', ['cast'])\n"
        " def test_profile(self, kind): assert kind\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "rename and narrow parameter cases")
    head = git("rev-parse", "HEAD")
    changes = gate.changed_paths(tmp_path, base, head)
    files = gate.test_files(tmp_path, head)
    declaration = {
        "impact": [{"checks": {"regression": {"tests": [
            TEST + "::TestPlayer::test_new", TEST + "::TestPlayer::test_profile[cast]"]}}}],
        "retired_test_nodes": {
            TEST + "::TestPlayer::test_old": {
                "reason": "The renamed scope preserves the same protocol contract",
                "replacements": [TEST + "::TestPlayer::test_new"]}}
    }

    messages = gate.node_review(tmp_path, base, head, changes, declaration, files)

    assert any("NODE-RETIREMENT-DECLARED" in message and "manual review required" in message
               for message in messages)
    assert any("PARAMETER-ID-UNVERIFIED" in message for message in messages)
    assert any("PARAMETERIZATION-CHANGED" in message for message in messages)
    assert any("test-disabled" in message for message in messages)
    assert not any("NODE-REPLACEMENT-MISSING" in message for message in messages)

    declaration["retired_test_nodes"] = {}
    messages = gate.node_review(tmp_path, base, head, changes, declaration, files)
    assert any("NODE-REMOVED" in message and "add reason and replacement" in message
               for message in messages)


def test_node_review_reports_missing_selector_and_renamed_replacement(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    path = tmp_path / TEST
    path.parent.mkdir(parents=True)
    path.write_text("def test_old(): assert True\n", encoding="utf-8")
    ratchet = tmp_path / "tests/test_complexity_budget.py"
    ratchet.write_text("def test_floor(): assert True\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    path.write_text("def test_new(): assert True\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "rename test")
    head = git("rev-parse", "HEAD")
    changes = gate.changed_paths(tmp_path, base, head)
    ratchet.write_text("# Reviewed ratchet edit\ndef test_floor(): assert True\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "touch ratchet")
    head = git("rev-parse", "HEAD")
    changes = gate.changed_paths(tmp_path, base, head)
    files = gate.test_files(tmp_path, head)
    declaration = {
        "impact": [{"checks": {"regression": {"tests": [TEST + "::test_missing"]}}}],
        "retired_test_nodes": {TEST + "::test_old": {
            "reason": "Renamed", "replacements": [TEST + "::test_absent"]}}
    }

    messages = gate.node_review(tmp_path, base, head, changes, declaration, files)

    assert any("SELECTOR-MISSING" in message for message in messages)
    assert any("NODE-REPLACEMENT-MISSING" in message for message in messages)
    assert any("RATCHET-TOUCHED" in message for message in messages)
