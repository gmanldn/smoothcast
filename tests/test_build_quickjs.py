"""Only the pinned QuickJS source is ever unpacked or compiled (#10703)."""
import hashlib
import io
import json
import subprocess

import pytest

from scripts.ci import build_quickjs


def test_the_pin_is_complete():
    lock = json.loads(build_quickjs.LOCK.read_text(encoding="utf-8"))
    assert lock["url"] == f"https://bellard.org/quickjs/quickjs-{lock['version']}.tar.xz" and lock["license"] == "MIT"
    assert len(lock["sha256"]) == 64 and lock["version"] >= "2025-04-26"  # what yt-dlp recommends


@pytest.mark.parametrize("served", [b"other bytes", b"good and more", b"goo", b""])
def test_another_archive_is_refused_before_it_is_opened(monkeypatch, tmp_path, served):
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps({"url": "https://example.invalid/q", "version": "1", "size": 4,
                                "sha256": hashlib.sha256(b"good").hexdigest()}), encoding="utf-8")
    monkeypatch.setattr(build_quickjs, "LOCK", lock)
    monkeypatch.setattr(build_quickjs.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(served))
    monkeypatch.setattr(build_quickjs.tarfile, "open", lambda *a: pytest.fail("opened"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("ran a program"))
    with pytest.raises(ValueError, match="not the pinned archive"):
        build_quickjs.build(tmp_path / "qjs", tmp_path / "licence")
    assert not (tmp_path / "qjs").exists()
