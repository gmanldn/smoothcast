import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
pytest.importorskip("PIL")
import visual_gallery as g  # noqa: E402

NAME = "web-360px-default"


def _png(path, rgb, w=16, h=8, poke=0):
    raw = bytearray(bytes(rgb) * (w * h))
    for i in range(poke):
        raw[i * 3:i * 3 + 3] = b"\x00\x00\x00"
    g.save_rgb(path, bytes(raw), w, h)


def test_identical_render_passes_and_unrendered_desktop_is_skipped(tmp_path):
    b, c = tmp_path / "b", tmp_path / "c"
    b.mkdir(), c.mkdir()
    _png(b / f"{NAME}.png", (90, 90, 90))
    _png(c / f"{NAME}.png", (90, 90, 90))
    assert g.check_dir(b, c, tmp_path / "d") == (True, [])


def test_regression_fails_and_writes_red_diff(tmp_path):
    b, c = tmp_path / "b", tmp_path / "c"
    b.mkdir(), c.mkdir()
    _png(b / f"{NAME}.png", (90, 90, 90))
    _png(c / f"{NAME}.png", (90, 90, 90), poke=40)
    ok, lines = g.check_dir(b, c, tmp_path / "d")
    assert not ok and NAME in lines[0]
    raw, w, h = g.load_rgb((tmp_path / "d" / f"{NAME}.diff.png").read_bytes())
    assert raw[:3] == b"\xff\x00\x00"


def test_missing_baseline_and_size_mismatch_fail(tmp_path):
    b, c = tmp_path / "b", tmp_path / "c"
    b.mkdir(), c.mkdir()
    _png(c / f"{NAME}.png", (1, 2, 3))
    assert not g.check_dir(b, c, tmp_path / "d")[0]
    _png(b / f"{NAME}.png", (1, 2, 3), w=8)
    ok, lines = g.check_dir(b, c, tmp_path / "d")
    assert not ok and "size mismatch" in lines[0]
