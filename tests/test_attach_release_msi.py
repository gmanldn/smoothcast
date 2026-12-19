import hashlib
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "attach_release_msi", Path(__file__).resolve().parents[1] / "scripts" / "ci" / "attach_release_msi.py")
assert SPEC is not None and SPEC.loader is not None
A = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(A)

BODY = b"not a real msi, only bytes"


def release(tmp_path, version="2.5.201", body=BODY, sidecar=True):
    name = f"SmoothCast-{version}-x64.msi"
    (tmp_path / name).write_bytes(body)
    if sidecar:
        (tmp_path / (name + ".sha256")).write_text(
            f"{hashlib.sha256(BODY).hexdigest()}  {name}\n", encoding="utf-8")
    return tmp_path


def test_matching_msi_and_checksum_are_returned_for_upload(tmp_path):
    files = A.verify(release(tmp_path), "v2.5.201")
    assert [path.name for path in files] == ["SmoothCast-2.5.201-x64.msi", "SmoothCast-2.5.201-x64.msi.sha256"]


@pytest.mark.parametrize("tag", ["2.5.201", "v2.5", "v2.5.201-rc1", "v2.5.202", "latest", ""])
def test_a_tag_that_is_malformed_or_names_another_version_is_refused(tmp_path, tag):
    with pytest.raises(A.AttachRefused):
        A.verify(release(tmp_path), tag)


def test_a_second_msi_or_a_missing_checksum_is_refused(tmp_path):
    release(tmp_path)
    (tmp_path / "SmoothCast-2.5.200-x64.msi").write_bytes(BODY)
    with pytest.raises(A.AttachRefused, match="exactly"):
        A.verify(tmp_path, "v2.5.201")
    with pytest.raises(A.AttachRefused, match="no MSI"):
        A.verify(tmp_path / "missing", "v2.5.201")
    bare = tmp_path / "bare"
    bare.mkdir()
    release(bare, sidecar=False)
    with pytest.raises(A.AttachRefused, match="missing checksum"):
        A.verify(bare, "v2.5.201")


def test_corrupted_bytes_or_a_checksum_naming_another_file_are_refused(tmp_path):
    with pytest.raises(A.AttachRefused, match="does not match"):
        A.verify(release(tmp_path, body=BODY + b"x"), "v2.5.201")
    other = tmp_path / "other"
    other.mkdir()
    release(other)
    (other / "SmoothCast-2.5.201-x64.msi.sha256").write_text(
        f"{hashlib.sha256(BODY).hexdigest()}  SmoothCast-9.9.9-x64.msi\n", encoding="utf-8")
    with pytest.raises(A.AttachRefused, match="does not name"):
        A.verify(other, "v2.5.201")


def test_cli_prints_the_files_on_success_and_exits_nonzero_on_refusal(tmp_path, capsys):
    assert A.main([str(release(tmp_path)), "v2.5.201"]) == 0
    assert capsys.readouterr().out.splitlines()[0].endswith("SmoothCast-2.5.201-x64.msi")
    assert A.main([str(tmp_path), "v1.0.0"]) == 1
    assert "refused" in capsys.readouterr().err
    assert A.main([]) == 2
