"""#7784 slice 1: upload creation validates a browser MP4 box map and keeps the plan."""
from test_portal_uploads import INDEXED_MP4, manager

import mp4_index

BOXES = [("ftyp", 0, 12), ("mdat", 12, 24), ("moov", 36, 8)]


def _plan(tmp_path, name, boxes, size=len(INDEXED_MP4)):
    uploads = manager(tmp_path)
    created = uploads.create("owner", name, size, "192.168.1.5", mp4_boxes=boxes)
    return uploads._uploads[created["id"]].index_plan


def test_tail_index_map_is_validated_and_kept(tmp_path):
    plan = _plan(tmp_path, "film.mp4", BOXES)
    assert plan.kind == "tail" and plan.needs_tail_fetch and plan.moov_offset == 36


def test_invalid_untiled_or_absent_map_is_unusable(tmp_path):
    assert _plan(tmp_path, "a.mp4", [("ftyp", 0, 12), ("moov", 40, 8)]) is mp4_index.UNUSABLE
    assert _plan(tmp_path, "b.mp4", None) is mp4_index.UNUSABLE
    assert _plan(tmp_path, "c.mp4", "junk") is mp4_index.UNUSABLE


def test_non_mp4_suffix_ignores_the_map(tmp_path):
    assert _plan(tmp_path, "film.mkv", BOXES) is mp4_index.UNUSABLE
