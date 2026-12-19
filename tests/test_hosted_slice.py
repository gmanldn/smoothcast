"""Offline source identity checks; no network or product imports."""
import importlib.util
from pathlib import Path
import sys

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "hosted_slice", Path(__file__).resolve().parents[1] / "scripts" / "hosted_slice.py")
assert _SPEC is not None and _SPEC.loader is not None
slice_tool = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(slice_tool)


@pytest.fixture
def exported(tmp_path):
    root = tmp_path / "export"
    root.mkdir()
    (root / "src").mkdir()
    data = b"hello world\n"
    (root / "src" / "demo.py").write_bytes(data)
    manifest = {"commit": "a" * 40, "files": [
        {"path": "src/demo.py", "sha": "3b18e512dba79e4c8300dd08aeb37f8e728b8dad"}]}
    return root, manifest, data


def test_known_git_blob_and_clean_materialisation(exported):
    root, manifest, data = exported
    assert slice_tool.blob_sha(data) == manifest["files"][0]["sha"]
    (root / "not-listed").write_text("not copied")
    with slice_tool.materialise(root, manifest) as tree:
        assert (tree / "src/demo.py").read_bytes() == data
        assert not (tree / "not-listed").exists()
        assert tree != root
    assert not tree.exists()


@pytest.mark.parametrize("path", ["../escape", "/absolute", "src/../escape", "src\\escape", "C:/escape", "src//demo.py",
                                        "src/NUL.py", "src/COM1", "src/dir."])
def test_bad_paths_fail_before_yield(exported, path):
    root, manifest, _ = exported
    manifest["files"][0]["path"] = path
    with pytest.raises(ValueError, match="path"), slice_tool.materialise(root, manifest):
        pytest.fail("unverified tree yielded")


@pytest.mark.parametrize("fault", ["modified", "missing", "duplicate", "case", "bad-sha", "short-commit", "empty"])
def test_bad_manifest_or_export_refused(exported, fault):
    root, manifest, _ = exported
    entry = manifest["files"][0]
    if fault == "modified":
        (root / entry["path"]).write_bytes(b"changed")
    elif fault == "missing":
        (root / entry["path"]).unlink()
    elif fault == "duplicate":
        manifest["files"].append(dict(entry))
    elif fault == "case":
        manifest["files"].append(dict(entry, path="src/DEMO.py"))
    elif fault == "bad-sha":
        entry["sha"] = "bad"
    elif fault == "short-commit":
        manifest["commit"] = "abc"
    else:
        manifest["files"] = []
    with pytest.raises(ValueError), slice_tool.materialise(root, manifest):
        pytest.fail("unverified tree yielded")


def test_symlink_refused(exported):
    root, manifest, _ = exported
    source = root / "src/demo.py"
    real = root / "actual.py"
    source.rename(real)
    try:
        source.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable on this host")
    with pytest.raises(ValueError, match="symlink"), slice_tool.materialise(root, manifest):
        pytest.fail("symlink accepted")


def test_cleanup_after_caller_failure(exported):
    root, manifest, _ = exported
    with pytest.raises(RuntimeError), slice_tool.materialise(root, manifest) as tree:
        raise RuntimeError("simulated failed test")
    assert not tree.exists()


def test_directory_case_conflict_refused(exported):
    root, manifest, data = exported
    (root / "src/other.py").write_bytes(data)
    manifest["files"].append(dict(manifest["files"][0], path="SRC/other.py"))
    with pytest.raises(ValueError, match="case-conflicting"), slice_tool.materialise(root, manifest):
        pytest.fail("case conflict accepted")


# --- one explicitly selected offline command, with its evidence recorded -------------


def run_in_tree(exported, argv, **kwargs):
    root, manifest, _data = exported
    with slice_tool.materialise(root, manifest) as tree:
        return slice_tool.run(tree, manifest, argv, **kwargs)


def test_run_records_the_command_its_exit_and_the_verified_source(exported):
    root, manifest, _data = exported
    with slice_tool.materialise(root, manifest) as tree:
        evidence = slice_tool.run(
            tree, manifest, [sys.executable, "-c", "import os;print(os.getcwd());print('checked')"])
        assert tree.resolve() != root.resolve()
        assert evidence.exit_code == 0
        assert evidence.timed_out is False
        lines = evidence.stdout.splitlines()
        assert Path(lines[0]).resolve() == tree.resolve()
        assert lines[1] == "checked"
        assert evidence.stderr == ""
        assert evidence.argv[0] == sys.executable
        assert evidence.commit == manifest["commit"]
        assert evidence.files == (("src/demo.py", manifest["files"][0]["sha"]),)
        assert any("not commit membership" in line for line in evidence.limitations)


def test_a_failing_command_is_recorded_not_raised(exported):
    evidence = run_in_tree(exported, [sys.executable, "-c", "import sys;sys.exit(3)"])
    assert (evidence.exit_code, evidence.timed_out) == (3, False)


def test_a_timeout_is_bounded_and_recorded(exported):
    evidence = run_in_tree(exported, [sys.executable, "-c", "import time;time.sleep(30)"], timeout=1.0)
    assert evidence.timed_out is True
    assert evidence.exit_code != 0


def test_the_child_environment_is_an_allowlist(exported, monkeypatch):
    monkeypatch.setenv("SC_HOSTED_UNRELATED", "leaked")
    evidence = run_in_tree(
        exported,
        [sys.executable, "-c",
         "import os;print(os.environ.get('SC_HOSTED_UNRELATED'));"
         "print(os.environ.get('SC_HOSTED_DECLARED'))"],
        env={"SC_HOSTED_DECLARED": "declared"})
    assert evidence.stdout.splitlines() == ["None", "declared"]


def test_captured_output_is_bounded(exported):
    evidence = run_in_tree(exported, [sys.executable, "-c", "print('x'*200000)"])
    assert 0 < len(evidence.stdout) <= slice_tool.MAX_OUTPUT_BYTES
    assert set(evidence.stdout.strip()) == {"x"}


def test_declared_dependencies_stay_explicit(exported):
    evidence = run_in_tree(
        exported, [sys.executable, "-c", "pass"],
        dependencies=("definitely-not-a-real-program-xyz", "sh"))
    assert evidence.missing_dependencies == ("definitely-not-a-real-program-xyz",)


@pytest.mark.parametrize("argv", [[], "python3 -c pass", [sys.executable, "bad\0arg"],
                                  ["definitely-not-a-real-program-xyz"], ["/nonexistent/program"],
                                  [""]])
def test_an_invalid_or_absent_command_is_refused(exported, argv):
    with pytest.raises(ValueError):
        run_in_tree(exported, argv)


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), "soon", None])
def test_an_unusable_timeout_is_refused(exported, timeout):
    with pytest.raises(ValueError, match="timeout"):
        run_in_tree(exported, [sys.executable, "-c", "pass"], timeout=timeout)


def test_an_unverified_tree_is_refused(exported, tmp_path):
    root, manifest, _data = exported
    with pytest.raises(ValueError, match="tree"):
        slice_tool.run(tmp_path / "absent", manifest, [sys.executable, "-c", "pass"])


@pytest.mark.parametrize("bad", [{"K": 1}, {"": "v"}, {"K\0": "v"}, {"K=v": "v"}, ["K=v"]])
def test_an_invalid_environment_is_refused(exported, bad):
    with pytest.raises(ValueError):
        run_in_tree(exported, [sys.executable, "-c", "pass"], env=bad)
