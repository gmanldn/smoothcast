"""applied_identity receipt validation against a fake /proc and private cache."""
import json
import os

import pytest

import applied_identity as ai
import version

SHA = "a" * 40
SHA2 = "b" * 40
PID = 4242


@pytest.fixture
def proc(tmp_path, linux_receipt_metadata):
    root = tmp_path / "proc"
    (root / str(PID)).mkdir(parents=True)
    (root / "sys/kernel/random").mkdir(parents=True)
    (root / "sys/kernel/random/boot_id").write_text("boot-1\n")
    # field 22 (starttime) is index 19 after the closing paren
    fields = ["S"] + ["0"] * 18 + ["777"] + ["0"] * 5
    (root / str(PID) / "stat").write_text(f"{PID} (we ird) " + " ".join(fields))
    return root


@pytest.fixture
def cache(tmp_path):
    c = tmp_path / "cache"
    c.mkdir(mode=0o700)
    return c


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "install"
    r.mkdir()
    return r


def _rec(cache, root, proc, applied=SHA):
    return ai.record(cache, root=root, applied=applied, pid=PID, proc=proc)


def test_roundtrip_displays_applied_revision(cache, root, proc):
    assert _rec(cache, root, proc, SHA.upper())
    assert ai.displayed_revision(cache, root=root, pid=PID, proc=proc) == SHA
    if os.name == "posix":
        assert (cache / ai.RECEIPT).stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("applied", [None, "", "abc", "g" * 40, SHA + "0"])
def test_record_rejects_bad_revision(cache, root, proc, applied):
    assert not _rec(cache, root, proc, applied)
    assert not (cache / ai.RECEIPT).exists()


def test_record_without_birth_token_refused(cache, root, tmp_path):
    assert not ai.record(cache, root=root, applied=SHA, pid=1, proc=tmp_path / "nope")


def test_record_write_failure_returns_false(cache, root, proc, monkeypatch):
    import cache_privacy

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(cache_privacy, "write_private_json_atomic", boom)
    assert not _rec(cache, root, proc)


def test_no_cache_or_missing_receipt_falls_back_to_loaded(cache, root, proc):
    assert ai.displayed_revision() == version.RUNNING_REVISION
    assert ai.displayed_revision(cache, root=root, pid=PID, proc=proc) == version.RUNNING_REVISION


def _write(cache, data, mode=0o600):
    p = cache / ai.RECEIPT
    p.write_text(data if isinstance(data, str) else json.dumps(data))
    p.chmod(mode)
    return p


def _good(base, **over):
    d = {"pid": PID, "birth": "boot-1:777", "root": str(base.resolve()), "revision": SHA}
    d.update(over)
    return d


def _read(cache, root, proc, pid=PID):
    return ai._read(cache / ai.RECEIPT, pid, root, proc)


def test_valid_hand_written_receipt_accepted(cache, root, proc):
    _write(cache, _good(root))
    assert _read(cache, root, proc) == SHA


@pytest.mark.parametrize("over", [
    {"pid": PID + 1},
    {"birth": "boot-1:778"},
    {"birth": "other-boot:777"},
    {"root": "/somewhere/else"},
    {"revision": "zz"},
    {"revision": 12},
    {"revision": None},
])
def test_mismatched_receipt_fields_rejected(cache, root, proc, over):
    _write(cache, _good(root, **over))
    assert _read(cache, root, proc) is None


@pytest.mark.parametrize("content", ["not json", "[]", '"str"', "null", "\xff"])
def test_malformed_content_rejected(cache, root, proc, content):
    _write(cache, content)
    assert _read(cache, root, proc) is None


def test_group_or_world_accessible_rejected(cache, root, proc, linux_receipt_metadata):
    _write(cache, _good(root))
    assert _read(cache, root, proc) == SHA
    for mode in (0o640, 0o604, 0o660):
        _write(cache, _good(root), mode)
        linux_receipt_metadata(mode)
        assert _read(cache, root, proc) is None


def test_symlink_rejected(cache, root, proc, tmp_path):
    real = tmp_path / "real.json"
    real.write_text(json.dumps(_good(root)))
    real.chmod(0o600)
    (cache / ai.RECEIPT).symlink_to(real)
    assert _read(cache, root, proc) is None


def test_foreign_owner_rejected(cache, root, proc, monkeypatch):
    path = _write(cache, _good(root))
    assert _read(cache, root, proc) == SHA
    # Keep the valid birth token so this tests the receipt descriptor owner,
    # not the earlier /proc directory owner check.
    monkeypatch.setattr(version, "_linux_birth", lambda *a: "boot-1:777")
    monkeypatch.setattr(version, "_owner_uid", lambda: path.stat().st_uid + 1)
    assert _read(cache, root, proc) is None


def test_oversized_receipt_rejected(cache, root, proc):
    _write(cache, " " * 5000 + json.dumps(_good(root)))
    assert _read(cache, root, proc) is None


def test_dead_process_has_no_birth(cache, root, proc):
    _write(cache, _good(root))
    assert _read(cache, root, proc, pid=999999) is None


def test_displayed_label_uses_applied_else_loaded(cache, root, proc):
    assert ai.displayed_label() == version.build_label(version.RUNNING_REVISION)
    _rec(cache, root, proc, SHA2)
    label = ai.displayed_label(cache, root=root, pid=PID, proc=proc)
    assert label == version.build_label(SHA2)
    assert label.endswith("+g" + SHA2[:12])
