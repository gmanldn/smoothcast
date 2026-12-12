"""An undeletable bad font dump must not break a cast (#5282)."""
import pathlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import font_attachments as fa  # noqa: E402

ATT = fa.FontAttachment(3, 0, "f.ttf", "font/ttf", ".ttf")


def _refuse_unlink(monkeypatch):
    real = pathlib.Path.unlink

    def unlink(self, *a, **k):
        if self.suffix == ".ttf":
            raise PermissionError(13, "Permission denied")
        return real(self, *a, **k)
    monkeypatch.setattr(pathlib.Path, "unlink", unlink)


def test_a_failed_dump_is_false_even_if_the_partial_cannot_be_removed(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError("ffmpeg vanished")
    monkeypatch.setattr(fa.subprocess, "run", boom)
    _refuse_unlink(monkeypatch)
    assert fa._extract_one(tmp_path / "in.mkv", ATT, tmp_path / "f.ttf") is False


def test_a_dump_that_is_not_a_font_is_false_even_if_it_cannot_be_removed(tmp_path, monkeypatch):
    dest = tmp_path / "f.ttf"

    def fake_run(*a, **k):
        dest.write_bytes(b"not a font at all")
        return type("R", (), {"returncode": 0})()
    monkeypatch.setattr(fa.subprocess, "run", fake_run)
    monkeypatch.setattr(fa.media_tools, "resolve_media_tool", lambda name: name)
    _refuse_unlink(monkeypatch)
    assert fa._extract_one(tmp_path / "in.mkv", ATT, dest) is False
