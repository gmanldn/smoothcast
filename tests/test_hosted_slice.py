"""Offline source identity checks; no network or product imports."""
import importlib.util
from pathlib import Path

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
