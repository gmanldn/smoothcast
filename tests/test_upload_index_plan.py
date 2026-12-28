"""#7784 slice 1: upload creation validates a browser MP4 box map and keeps the plan."""
from io import BytesIO

from test_portal_uploads import INDEXED_MP4, manager

import mp4_index
import portal_uploads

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


class _Channel:
    def __init__(self, serving):
        self.serving = serving

    def is_serving(self):
        return self.serving


def _tail_upload(tmp_path, clock, boxes=BOXES):
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    uploads._clock = lambda: clock[0]
    created = uploads.create("owner", "film.mp4", len(INDEXED_MP4), "192.168.1.5", mp4_boxes=boxes)
    return uploads, created["id"]


def _append(uploads, uid, start, end):
    return uploads.append("owner", uid, f"bytes {start}-{end - 1}/{len(INDEXED_MP4)}", end - start,
                          BytesIO(INDEXED_MP4[start:end]))


def test_tail_index_waits_for_the_channel_then_dispatches_before_completion(tmp_path):
    uploads, uid = _tail_upload(tmp_path, [1000.0])
    got = _append(uploads, uid, 0, 36)
    assert got["early_cast_state"] == "awaiting_index" and got["ready_to_cast"] is False
    uploads._uploads[uid].early_source.index = _Channel(False)
    assert _append(uploads, uid, 36, 40)["ready_to_cast"] is False
    uploads._uploads[uid].early_source.index = _Channel(True)
    got = _append(uploads, uid, 40, 42)
    assert got["ready_to_cast"] is True and got["early_cast_state"] == "requested"


def test_tail_index_without_a_channel_declines_after_the_window(tmp_path):
    clock = [1000.0]
    uploads, uid = _tail_upload(tmp_path, clock)
    assert _append(uploads, uid, 0, 36)["early_cast_state"] == "awaiting_index"
    clock[0] += portal_uploads.EARLY_CAST_INDEX_WAIT + 1
    got = _append(uploads, uid, 36, 40)
    assert got["early_cast_state"] == "declined" and got["ready_to_cast"] is False


def test_tail_index_declines_when_the_upload_completes_first(tmp_path):
    uploads, uid = _tail_upload(tmp_path, [1000.0])
    _append(uploads, uid, 0, 36)
    got = _append(uploads, uid, 36, 44)
    assert got["early_cast_state"] != "requested" and got["ready_to_cast"] is False


def test_tail_index_with_a_map_that_disagrees_with_the_bytes_declines(tmp_path):
    wrong = [("ftyp", 0, 12), ("free", 12, 8), ("mdat", 20, 16), ("moov", 36, 8)]
    uploads, uid = _tail_upload(tmp_path, [1000.0], wrong)
    assert _append(uploads, uid, 0, 36)["early_cast_state"] == "declined"


def test_tail_index_without_a_map_declines_as_before(tmp_path):
    uploads, uid = _tail_upload(tmp_path, [1000.0], None)
    assert _append(uploads, uid, 0, 36)["early_cast_state"] == "declined"
