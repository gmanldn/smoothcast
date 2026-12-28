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


def test_identical_required_render_passes(tmp_path):
    b, c = tmp_path / "b", tmp_path / "c"
    b.mkdir(), c.mkdir()
    _png(b / f"{NAME}.png", (90, 90, 90))
    _png(c / f"{NAME}.png", (90, 90, 90))
    assert g.check_dir(b, c, tmp_path / "d", (NAME,)) == (True, [])


def test_regression_fails_and_writes_red_diff(tmp_path):
    b, c = tmp_path / "b", tmp_path / "c"
    b.mkdir(), c.mkdir()
    _png(b / f"{NAME}.png", (90, 90, 90))
    _png(c / f"{NAME}.png", (90, 90, 90), poke=40)
    ok, lines = g.check_dir(b, c, tmp_path / "d", (NAME,))
    assert not ok and NAME in lines[0]
    raw, w, h = g.load_rgb((tmp_path / "d" / f"{NAME}.diff.png").read_bytes())
    assert raw[:3] == b"\xff\x00\x00"


def test_missing_baseline_and_size_mismatch_fail(tmp_path):
    b, c = tmp_path / "b", tmp_path / "c"
    b.mkdir(), c.mkdir()
    _png(c / f"{NAME}.png", (1, 2, 3))
    assert not g.check_dir(b, c, tmp_path / "d", (NAME,))[0]
    _png(b / f"{NAME}.png", (1, 2, 3), w=8)
    ok, lines = g.check_dir(b, c, tmp_path / "d", (NAME,))
    assert not ok and "size mismatch" in lines[0]


def test_required_scenario_absent_on_both_sides_fails(tmp_path):
    b, c = tmp_path / "b", tmp_path / "c"
    b.mkdir(), c.mkdir()
    rules = g.contract()
    expected = len(rules["widths"]) * len(rules["themes"]) * len(rules["panes"]) + 12  # three reference sizes, two themes, two roles
    ok, lines = g.check_dir(b, c, tmp_path / "d")
    assert not ok and len(lines) == expected
    assert all("missing baseline and render" in line for line in lines)
    assert len(set(g.room_names())) == expected
    assert not g.check_dir(b, c, tmp_path / "d", ())[0]


def test_visual_contract_rejects_width_and_colour_regressions():
    rules = g.contract()
    pane = rules["panes"][0]
    nav = [{"href": "#" + p, "current": p == pane, "weight": 800, "size": 17,
            "height": 44, "border": 1, "style": "solid",
            "color": rules["themes"]["dark"]["active" if p == pane else "outline"]}
           for p in rules["panes"]]
    m = {"visible": [pane], "width": 1400, "content": 1400, "overflow": 0, "nav": nav}
    g.assert_layout(m, pane, "dark", rules)
    with pytest.raises(AssertionError):
        g.assert_layout({**m, "width": 760}, pane, "dark", rules)
    with pytest.raises(AssertionError):
        g.assert_layout({**m, "visible": [pane, rules["panes"][1]]}, pane, "dark", rules)
    nav[1]["color"] = "rgba(0, 0, 0, 0)"
    with pytest.raises(AssertionError):
        g.assert_layout(m, pane, "dark", rules)


def test_approved_pixel_baseline_cannot_be_disabled_by_deleting_images(tmp_path):
    assert not g.pixel_review_required(tmp_path, {"pixel_baseline_status": "pending_review"})
    assert g.pixel_review_required(tmp_path, {"pixel_baseline_status": "approved"})
    _png(tmp_path / "partial.png", (1, 2, 3))
    assert g.pixel_review_required(tmp_path, {"pixel_baseline_status": "pending_review"})
    with pytest.raises(ValueError):
        g.pixel_review_required(tmp_path, {"pixel_baseline_status": "unknown"})


def test_cli_refuses_to_overwrite_reviewed_images(tmp_path, monkeypatch):
    baseline = tmp_path / "approved"
    monkeypatch.setattr(g, "BASELINES", baseline)
    monkeypatch.setattr(g, "render_web", lambda out: pytest.fail("must refuse before render"))
    with pytest.raises(SystemExit) as exc:
        g.main(["--capture", "--out", str(baseline)])
    assert exc.value.code == 2


def test_frozen_upload_fixture_serves_real_portal_without_a_sweep_worker():
    from test_portal import PortalRig

    row = {"id": "visual-upload", "title": "Incoming clip", "stage": "receiving",
           "received": 5, "committed": 4, "size": 10,
           "media_kind": "video", "intent": "queue"}
    uploads = g._StaticUploads(row)
    rig = PortalRig(uploads=uploads)
    try:
        status, body, _ = rig.request("GET", "/")
        assert status == 200 and b"<!doctype html>" in body.lower()
        assert uploads.room_transfers() == [row]
    finally:
        rig.close()


@pytest.mark.unit
def test_repository_reviewed_baseline_integrity():
    g.verify_reviewed_baselines()


def test_comparison_checks_approval_before_render(tmp_path, monkeypatch):
    monkeypatch.setattr(g, "BASELINES", tmp_path / "approved")
    monkeypatch.setattr(g, "contract", lambda: {"pixel_baseline_status": "approved"})
    monkeypatch.setattr(g, "room_names", lambda: (NAME,))
    monkeypatch.setattr(g, "render_web", lambda out: pytest.fail("must reject before render"))
    with pytest.raises(ValueError, match="inventory mismatch"):
        g.main(["--out", str(tmp_path / "current")])
