"""A full disk mid-backup must not leave a torn .bak that blocks the real backup (#693)."""
import errno
import shutil
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import config_control

ORIGINAL = b'{"quality": "high", "padding": "' + b"x" * 4096 + b'"}'


def enospc_after_half(real):
    state = {"failed": False}

    def copyfileobj(src, dst, length=0):
        if not state["failed"]:
            state["failed"] = True
            dst.write(src.read(len(ORIGINAL) // 2))
            dst.flush()
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(src, dst, length) if length else real(src, dst)
    return copyfileobj


def test_enospc_mid_backup_leaves_no_torn_backup_and_a_retry_succeeds(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_bytes(ORIGINAL)
    monkeypatch.setattr(shutil, "_USE_CP_SENDFILE", False, raising=False)  # force the copyfileobj path
    monkeypatch.setattr(shutil, "_HAS_FCOPYFILE", False, raising=False)  # macOS: skip the fcopyfile fast path too
    monkeypatch.setattr(shutil, "copyfileobj", enospc_after_half(shutil.copyfileobj))
    assert config_control._backup(cfg, "schema1") is False
    target = tmp_path / "config.json.schema1.bak"
    assert not target.exists(), "a partial copy must not be left as the backup"
    assert not [p for p in tmp_path.iterdir() if p.name not in ("config.json",)], "no stray temp file"
    assert cfg.read_bytes() == ORIGINAL
    assert config_control._backup(cfg, "schema1") is True
    assert target.read_bytes() == ORIGINAL


def test_existing_backup_is_never_replaced(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_bytes(ORIGINAL)
    target = tmp_path / "config.json.corrupt.bak"
    target.write_bytes(b"older")
    assert config_control._backup(cfg, "corrupt") is False
    assert target.read_bytes() == b"older"
    assert config_control._backup(cfg, "corrupt2") is True
