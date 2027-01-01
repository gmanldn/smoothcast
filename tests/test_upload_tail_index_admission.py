"""#7784 slice 3: an index-at-end MP4 is admitted for early cast only with a validated box map."""
from io import BytesIO

from test_portal_uploads import FASTSTART_MP4, INDEXED_MP4, manager

BOXES = [("ftyp", 0, 12), ("mdat", 12, 24), ("moov", 36, 8)]
HEAD = INDEXED_MP4[:36]


def _first_chunk(tmp_path, boxes):
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    created = uploads.create("owner", "film.mp4", len(INDEXED_MP4), "192.168.1.5", mp4_boxes=boxes)
    result = uploads.append("owner", created["id"], f"bytes 0-{len(HEAD) - 1}/{len(INDEXED_MP4)}",
                            len(HEAD), BytesIO(HEAD))
    return uploads, created["id"], result


def test_valid_tail_map_admits_before_the_index_arrives(tmp_path):
    uploads, uid, result = _first_chunk(tmp_path, BOXES)
    # The map is admitted, but dispatch holds until the uploader's range channel serves.
    assert result["ready_to_cast"] is False and result["early_cast_state"] == "awaiting_index"
    uploads._uploads[uid].early_source.index = type("Serving", (), {"is_serving": lambda self: True})()
    result = uploads.append("owner", uid, "bytes 36-39/44", 4, BytesIO(INDEXED_MP4[36:40]))
    assert result["ready_to_cast"] is True and result["tail_index"] is True
    assert result["early_cast_reason"] == "tail_index_admitted"
    assert uploads._uploads[uid].early_source.index_bounds == (36, 44)


def test_missing_or_invalid_map_keeps_waiting_for_the_whole_file(tmp_path):
    for boxes in (None, [("ftyp", 0, 12), ("moov", 40, 8)]):
        _uploads, _uid, result = _first_chunk(tmp_path, boxes)
        assert result["ready_to_cast"] is False and result["tail_index"] is False
        assert result["early_cast_state"] == "declined"


def test_decline_reasons_are_fixed_codes(tmp_path):
    _u, _uid, result = _first_chunk(tmp_path, None)
    assert result["early_cast_reason"] == "map_invalid"
    now = [100.0]
    uploads = manager(tmp_path / "w", early_cast_min_bytes=1)
    uploads._clock = lambda: now[0]
    created = uploads.create("owner", "film.mp4", len(INDEXED_MP4), "192.168.1.5", mp4_boxes=BOXES)
    uploads.append("owner", created["id"], f"bytes 0-{len(HEAD) - 1}/{len(INDEXED_MP4)}", len(HEAD), BytesIO(HEAD))
    now[0] += 60
    result = uploads.append("owner", created["id"], "bytes 36-39/44", 4, BytesIO(INDEXED_MP4[36:40]))
    assert result["early_cast_state"] == "declined" and result["early_cast_reason"] == "no_range_session"


def test_every_early_cast_state_carries_a_fixed_reason_code(tmp_path):
    from portal_uploads import EARLY_CAST_REASONS
    _u, _uid, awaiting = _first_chunk(tmp_path, BOXES)
    assert awaiting["early_cast_state"] == "awaiting_index"
    assert awaiting["early_cast_reason"] == "awaiting_range_channel"
    uploads = manager(tmp_path / "r", early_cast_min_bytes=1)
    created = uploads.create("owner", "film.mp4", len(FASTSTART_MP4), "192.168.1.5")
    uploads.append("owner", created["id"], f"bytes 0-{len(FASTSTART_MP4) - 2}/{len(FASTSTART_MP4)}",
                   len(FASTSTART_MP4) - 1, BytesIO(FASTSTART_MP4[:-1]))
    up = uploads._uploads[created["id"]]
    assert (up.early_cast, up.early_cast_reason) == ("requested", "front_index_ready")
    uploads.mark_early_cast(created["id"], accepted=False)
    assert (up.early_cast, up.early_cast_reason) == ("declined", "receiver_declined")
    up.early_cast_reason = "film.mp4"  # never exported unless in the closed vocabulary
    assert uploads.status("owner", created["id"])["early_cast_reason"] == ""
    assert all(r.replace("_", "").isalpha() for r in EARLY_CAST_REASONS)

def test_tail_index_dispatch_rechecks_sustainable_rate(tmp_path, monkeypatch):
    import early_cast_policy

    decisions = iter([early_cast_policy.Decision(True, "ok"),
                      early_cast_policy.Decision(False, "too_slow"),
                      early_cast_policy.Decision(True, "ok")])
    calls = []

    def decide(received, size, rate, **kwargs):
        calls.append((received, size, rate))
        return next(decisions)

    monkeypatch.setattr(early_cast_policy, "decide", decide)
    uploads = manager(tmp_path)
    created = uploads.create("owner", "film.mp4", len(INDEXED_MP4), "192.168.1.5", mp4_boxes=BOXES)
    uid = created["id"]
    try:
        first = uploads.append("owner", uid, "bytes 0-35/44", 36, BytesIO(HEAD))
        assert first["early_cast_state"] == "awaiting_index"
        uploads._uploads[uid].early_source.index = type("Serving", (), {"is_serving": lambda self: True})()
        waiting = uploads.append("owner", uid, "bytes 36-37/44", 2, BytesIO(INDEXED_MP4[36:38]))
        assert not waiting["ready_to_cast"] and waiting["early_cast_state"] == "awaiting_index"
        assert waiting["early_cast_reason"] == "too_slow"
        assert uploads.status("owner", uid)["early_cast_reason"] == "too_slow"
        ready = uploads.append("owner", uid, "bytes 38-39/44", 2, BytesIO(INDEXED_MP4[38:40]))
        assert ready["ready_to_cast"] and ready["tail_index"]
        assert ready["early_cast_reason"] == "tail_index_admitted"
        assert [received for received, _, _ in calls] == [36, 38, 40]
    finally:
        uploads.close()


def test_serving_tail_channel_does_not_expire_while_waiting_for_buffer(tmp_path, monkeypatch):
    import early_cast_policy

    uploads, uid, _ = _first_chunk(tmp_path, BOXES)
    up = uploads._uploads[uid]
    try:
        up.early_source.index = type("Serving", (), {"is_serving": lambda self: True})()
        uploads._early_cast_min_bytes = early_cast_policy.FLOOR_BYTES
        now = up.index_wait_started + 60
        uploads._clock = lambda: now
        monkeypatch.setattr(early_cast_policy, "decide",
                            lambda *a, **k: early_cast_policy.Decision(False, "too_slow"))
        result = uploads.append("owner", uid, "bytes 36-39/44", 4, BytesIO(INDEXED_MP4[36:40]))
        assert result["early_cast_state"] == "awaiting_index"
        assert result["early_cast_reason"] == "too_slow" and not result["ready_to_cast"]
    finally:
        uploads.close()
