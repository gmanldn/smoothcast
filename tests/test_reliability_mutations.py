"""The reliability mutation verdict must fail closed on incomplete evidence."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import reliability_mutations as rm  # noqa: E402


def test_mutation_requires_exact_unique_anchor_and_valid_python():
    mutation = rm.Mutation("example", "src/a.py", "return 1", "return 2", "test")
    assert rm.mutated("def f():\n    return 1\n", mutation) == "def f():\n    return 2\n"
    with pytest.raises(ValueError):
        rm.mutated("x = 1", mutation)
    with pytest.raises(ValueError):
        rm.mutated("def f():\n    return 1\n    return 1\n", mutation)
    with pytest.raises(SyntaxError):
        rm.mutated("def f():\n    return 1\n",
                   rm.Mutation("bad", "a.py", "return 1", "return (", "test"))


@pytest.mark.parametrize("xml,expected", [
    ("<testcase classname='t' name='x'/>", "passed"),
    ("<testcase classname='t' name='x'><failure message='assert False'/></testcase>", "assertion"),
    ("<testcase classname='t' name='x'><failure message='TypeError: crash'/></testcase>", "invalid"),
    ("<testcase classname='t' name='x'><error message='setup failed'/></testcase>", "invalid"),
    ("<testcase classname='t' name='x'><skipped/></testcase>", "invalid"),
    ("<testcase classname='t' name='x'><failure message='assert False'/><error/></testcase>", "invalid"),
])
def test_report_distinguishes_assertions_from_infrastructure_failure(tmp_path, xml, expected):
    report = tmp_path / "junit.xml"
    report.write_text("<testsuite>" + xml + "</testsuite>", encoding="utf-8")
    assert rm.evidence(report) == {("t", "x"): expected}


def test_empty_and_duplicate_reports_are_refused(tmp_path):
    report = tmp_path / "junit.xml"
    for xml in ("<testsuite/>",
                "<testsuite><testcase classname='t' name='x'/><testcase classname='t' name='x'/></testsuite>"):
        report.write_text(xml, encoding="utf-8")
        with pytest.raises(ValueError):
            rm.evidence(report)


def test_mutation_verdict_requires_same_green_baseline_and_assertion():
    passed = {("t", "x"): "passed", ("t", "y"): "passed"}
    failed = {**passed, ("t", "y"): "assertion"}
    assert rm.verdict(0, passed, 1, failed) == "killed"
    assert rm.verdict(0, passed, 0, passed) == "survived"
    assert rm.verdict(1, failed, 1, failed) == "invalid"
    assert rm.verdict(0, passed, 2, failed) == "invalid"
    assert rm.verdict(0, passed, 1, {("t", "x"): "assertion"}) == "invalid"
    assert rm.verdict(0, passed, 1, {**failed, ("t", "x"): "invalid"}) == "invalid"
    assert rm.verdict(0, passed, 0, failed) == "invalid"
    assert rm.verdict(0, passed, 1, passed) == "invalid"

@pytest.mark.parametrize("name,path,selector", [
    ("mesh-idle-overpoll", "src/mesh_acquisition_activity.py",
     "tests/test_mesh_acquisition_activity.py::test_confirmed_idle_peers_halve_status_rpc_traffic"),
    ("mesh-digest-rehash", "src/mesh_state.py",
     "tests/test_mesh_state.py::test_digest_hash_cost_is_once_per_unchanged_state"),
    ("mesh-digest-stale", "src/mesh_state.py",
     "tests/test_mesh_state.py::test_digest_hash_cache_tracks_authoritative_state_mutations"),
])
def test_mesh_performance_mutations_are_independently_selectable(name, path, selector):
    selected, = rm.select_mutations([name])
    assert selected.name == name
    assert selected.path == path
    assert selected.test == selector
    assert selected.before != selected.after


def test_receiver_cleanup_mutation_targets_the_no_remote_stop_contract():
    selected, = rm.select_mutations(["cast-cleanup-sends-remote-stop"])
    assert selected.path == "src/cast_receiver_port.py"
    assert selected.test == (
        "tests/test_cast_receiver_port_switch.py::test_failed_initial_start_retires_candidate_without_remote_stop")
    source = (Path(__file__).resolve().parents[1] / selected.path).read_text(encoding="utf-8")
    assert source.count(selected.before) == 1
    assert rm.mutated(source, selected) != source


@pytest.mark.parametrize("source,expected_code,expected_verdict", [
    ("def test_selected():\n    assert True\n", 0, "survived"),
    ("def test_selected():\n    assert False\n", 1, "killed"),
    ("@pytest.mark.xfail\ndef test_selected():\n    assert True\n", 3, "invalid"),
    ("@pytest.mark.xfail(strict=False)\ndef test_selected():\n    assert True\n", 3, "invalid"),
    ("@pytest.mark.xfail(strict=True)\ndef test_selected():\n    assert True\n", 1, "invalid"),
    ("@pytest.mark.xfail\ndef test_selected():\n    assert False\n", 0, "invalid"),
    ('@pytest.mark.xfail(False, reason="inactive")\ndef test_selected():\n    assert True\n', 0, "survived"),
    ("def test_selected(request):\n"
     "    request.node.add_marker(pytest.mark.xfail(strict=False))\n    assert True\n", 3, "invalid"),
    ('@pytest.mark.parametrize("n", [1, pytest.param(2, marks=pytest.mark.xfail(strict=False))])\n'
     "def test_selected(n):\n    assert n > 0\n", 3, "invalid"),
])
def test_real_pytest_evidence_rejects_unexpected_xfail_passes(tmp_path, monkeypatch,
                                                             source, expected_code, expected_verdict):
    # Only synthetic tests in a fresh tree; no product runtime or receivers.
    runner_dir = tmp_path / "scripts" / "ci"
    runner_dir.mkdir(parents=True)
    runner = Path(rm.__file__).with_name("mutation_pytest.py")
    (runner_dir / runner.name).write_bytes(runner.read_bytes())
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_sample.py").write_text("import pytest\n" + source, encoding="utf-8")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    code, evidence = rm._pytest(tmp_path, "tests/test_sample.py::test_selected",
                                tmp_path / "report.xml")
    assert code == expected_code
    baseline = dict.fromkeys(evidence, "passed")
    assert rm.verdict(0, baseline, code, evidence) == expected_verdict
    if expected_verdict == "invalid":
        assert rm.verdict(code, evidence, 1, dict.fromkeys(evidence, "assertion")) == "invalid"


@pytest.mark.parametrize("name", ["screen-odd-dimensions", "screen-width-cap"])
def test_screen_geometry_mutations_target_the_decoded_output_contract(name):
    mutation, = rm.select_mutations([name])
    assert mutation.path == "src/portal_media.py"
    assert mutation.test == (
        "tests/test_screen_transcode_output.py::test_fragmented_mp4_decodes_odd_and_even_sources")
    source = (Path(__file__).resolve().parents[1] / mutation.path).read_text(encoding="utf-8")
    assert source.count(mutation.before) == 1
    assert rm.mutated(source, mutation) != source


@pytest.mark.parametrize("name,path,selector", [
    ("developer-enrollment-root-identity", "scripts/publish_telemetry.py",
     "tests/test_publish_telemetry.py::test_enrollment_is_not_inherited_by_a_different_root_or_account"),
    ("developer-enrollment-marker-required", "src/developer_command_telemetry.py",
     "tests/test_publish_telemetry.py::test_enrollment_survives_clean_reinstall_and_managed_generations"),
])
def test_developer_enrollment_mutations_target_install_identity_and_consent(name, path, selector):
    mutation, = rm.select_mutations([name])
    assert mutation.path == path
    assert mutation.test == selector
    source = (Path(__file__).resolve().parents[1] / mutation.path).read_text(encoding="utf-8")
    assert source.count(mutation.before) == 1
    assert rm.mutated(source, mutation) != source


def test_permit_wait_is_spent_before_the_case_timeout_starts(tmp_path, monkeypatch):
    events = []

    class Permit:
        def __enter__(self):
            events.append("acquired")

        def __exit__(self, *_exc):
            events.append("released")

    def run(*_args, env, **_kwargs):
        events.append(("run", env.get(rm.pytest_permit.HELD)))
        return rm.subprocess.CompletedProcess([], 0)

    monkeypatch.setattr(rm.pytest_permit, "skip_reason", lambda: None)
    monkeypatch.setattr(rm.process_budget, "acquire", lambda *_a, **_k: Permit())
    monkeypatch.setattr(rm.subprocess, "run", run)
    monkeypatch.setattr(rm, "evidence", lambda *_a: {})

    rm._pytest(tmp_path, "tests/test_sample.py::test_selected", tmp_path / "junit.xml")

    assert events == ["acquired", ("run", "1"), "released"]
