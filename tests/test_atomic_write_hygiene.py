"""Temp-file hygiene for the two atomic-write helpers (#6405).

Concurrent companion-extension writers must not share one scratch name, and a
failed scratch write must not leave debris behind.
"""
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import sender_companion_files as scf  # noqa: E402
import thumb_strip  # noqa: E402


def test_companion_write_scratch_names_are_not_shared(tmp_path, monkeypatch):
    """Two writers racing must never open the same scratch path."""
    data = {"a.js": b"new-a", "b.js": b"new-b"}
    monkeypatch.setattr(scf, "files", lambda: dict(data))
    opened, lock = [], threading.Lock()
    real = Path.write_bytes

    def spy(self, payload):
        with lock:
            opened.append(self.name)
        return real(self, payload)

    monkeypatch.setattr(Path, "write_bytes", spy)
    scf.write(tmp_path / "x")
    scf.write(tmp_path / "x")
    # Second call has identical bytes: nothing to rewrite. Change one and write twice.
    data["a.js"] = b"newer-a"
    scf.write(tmp_path / "x")
    names = [n for n in opened if n.startswith("a.js")]
    assert len(names) == len(set(names)) == 2, names


def test_companion_write_failed_scratch_leaves_no_debris(tmp_path, monkeypatch):
    monkeypatch.setattr(scf, "files", lambda: {"a.js": b"abc"})
    real = Path.write_bytes

    def partial(self, payload):
        real(self, payload[:1])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_bytes", partial)
    with pytest.raises(OSError):
        scf.write(tmp_path / "x")
    assert list((tmp_path / "x").iterdir()) == []


def test_companion_write_keeps_old_copy_when_write_fails(tmp_path, monkeypatch):
    folder = tmp_path / "x"
    monkeypatch.setattr(scf, "files", lambda: {"a.js": b"old"})
    scf.write(folder)
    monkeypatch.setattr(scf, "files", lambda: {"a.js": b"new"})
    monkeypatch.setattr(Path, "write_bytes", lambda self, p: (_ for _ in ()).throw(OSError(28, "full")))
    with pytest.raises(OSError):
        scf.write(folder)
    assert (folder / "a.js").read_bytes() == b"old"
    assert [p.name for p in folder.iterdir()] == ["a.js"]


def test_thumb_strip_disk_full_on_done_marker_leaves_no_temp_dir(tmp_path, monkeypatch):
    src = tmp_path / "v.mp4"
    src.write_bytes(b"x")
    root = tmp_path / "root"

    def fake_run(command, **kwargs):
        Path(command[-1].replace("t%04d.jpg", "t0001.jpg")).write_bytes(b"jpg")

    monkeypatch.setattr(thumb_strip.subprocess, "run", fake_run)
    monkeypatch.setattr(thumb_strip.media_tools, "resolve_media_tool", lambda name: name)
    real = Path.write_text

    def full(self, *a, **k):
        if self.name == "done":
            raise OSError(28, "No space left on device")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "write_text", full)
    assert thumb_strip.build_strip(src, 100.0, root) == []
    assert list((root / "thumbs").iterdir()) == []
