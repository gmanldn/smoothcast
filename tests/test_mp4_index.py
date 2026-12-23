from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import mp4_index as mi  # noqa: E402

TAIL = [("ftyp", 0, 32), ("mdat", 32, 9000), ("moov", 9032, 968)]
FAST = [("ftyp", 0, 32), ("moov", 32, 968), ("mdat", 1000, 9000)]


def test_index_at_end_needs_a_tail_fetch():
    got = mi.plan(TAIL, 10000)
    assert got.kind == "tail" and got.needs_tail_fetch and (got.moov_offset, got.moov_size) == (9032, 968)


def test_faststart_needs_no_tail_fetch():
    got = mi.plan(FAST, 10000)
    assert got.kind == "faststart" and not got.needs_tail_fetch and got.mdat_offset == 1000


def test_anything_that_does_not_tile_the_file_is_unusable():
    bad = [
        TAIL[:2], [("ftyp", 0, 32), ("mdat", 40, 8960), ("moov", 9000, 1000)],      # gap
        [("ftyp", 0, 32), ("mdat", 32, 9500), ("moov", 9032, 968)],                 # overlap/overrun
        TAIL + [("moov", 10000, 8)], [("ftyp", 0, 32), ("moov", 32, 968), ("moov", 1000, 9000)],
        [("ftyp", 0, 32), ("mdat", 32, 9968), ("moov", 10000, 0)], [("abcd", 0, 10000)],
        [("ftyp", 0, 32), ("mdat", 32, 9000), ("moov", 9032, 968), ("free", 10000, 8)],
        "not a list", [], [["ftyp", 0]], [("ftyp", "0", 32)],
    ]
    for boxes in bad:
        assert mi.plan(boxes, 10000) is mi.UNUSABLE, boxes


def test_oversized_moov_or_bad_file_size_is_rejected():
    big = [("ftyp", 0, 32), ("mdat", 32, 100), ("moov", 132, mi.MAX_MOOV_BYTES + 1)]
    assert mi.plan(big, 132 + mi.MAX_MOOV_BYTES + 1) is mi.UNUSABLE
    assert mi.plan(TAIL, 0) is mi.UNUSABLE and mi.plan(TAIL, True) is mi.UNUSABLE


def _header(kind, size):
    return size.to_bytes(4, "big") + kind


def test_discovery_skips_unavailable_payload_to_index_outside_tail_window():
    mdat_size = 2_000_000_000
    moov_offset = 16 + mdat_size
    moov_size = 12 * 1024 * 1024
    file_size = moov_offset + moov_size + 20_000_000
    headers = {(0, 8): _header(b"ftyp", 16), (16, 8): _header(b"mdat", mdat_size)}
    calls = []

    def read(offset, size):
        calls.append((offset, size))
        return headers.get((offset, size))

    assert mi.discover_index(read, file_size) == mi.IndexDiscovery("need_header", moov_offset, 8)
    headers[(moov_offset, 8)] = _header(b"moov", moov_size)
    calls.clear()
    assert mi.discover_index(read, file_size) == mi.IndexDiscovery("index", moov_offset, moov_size)
    assert calls == [(0, 8), (16, 8), (moov_offset, 8)]


def test_discovery_handles_extended_sizes_and_fragment_initialisation():
    offset = 1 << 33
    headers = {(0, 8): _header(b"mdat", 1), (8, 8): offset.to_bytes(8, "big"),
               (offset, 8): _header(b"moov", 24)}
    assert mi.discover_index(lambda o, n: headers.get((o, n)), offset + 24) == mi.IndexDiscovery(
        "index", offset, 24)
    del headers[(8, 8)]
    assert mi.discover_index(lambda o, n: headers.get((o, n)), offset + 24) == mi.IndexDiscovery(
        "need_header", 8, 8)
    headers = {(0, 8): _header(b"ftyp", 16), (16, 8): _header(b"moov", 48)}
    assert mi.discover_index(lambda o, n: headers.get((o, n)), 1000) == mi.IndexDiscovery("index", 16, 48)


def test_discovery_rejects_invalid_or_oversized_boxes_and_bounds_header_work():
    for header in (_header(b"mdat", 7), _header(b"mdat", 101), _header(b"uuid", 8), b"bad"):
        assert mi.discover_index(lambda _o, _n, header=header: header, 100).state == "unusable"
    huge = mi.MAX_MOOV_BYTES + 1
    assert mi.discover_index(lambda _o, _n: _header(b"moov", huge), huge).state == "unusable"
    assert mi.discover_index(lambda _o, _n: _header(b"mdat", 0), 100).state == "unusable"
    calls = []

    def many(offset, size):
        calls.append((offset, size))
        return _header(b"free", 8)

    assert mi.discover_index(many, (mi.MAX_BOXES + 2) * 8).state == "unusable"
    assert len(calls) == mi.MAX_BOXES


def _box(kind, payload):
    return _header(kind, len(payload) + 8) + payload


def _movie_header(version, scale, ticks):
    import struct

    if version == 0:
        body = b"\0" * 12 + struct.pack(">II", scale, ticks) + b"\0" * 80
    else:
        body = b"\x01" + b"\0" * 19 + struct.pack(">IQ", scale, ticks) + b"\0" * 80
    return _box(b"mvhd", body)


def test_movie_duration_reads_only_headers_not_media_or_track_payload():
    moov = _box(b"moov", _movie_header(0, 1000, 123456) + _box(b"trak", b"x" * 500))
    offset = 2_000_000_000
    calls = []

    def read(pos, size):
        calls.append((pos, size))
        if (pos, size) == (0, 8):
            return _header(b"mdat", offset)
        if pos >= offset and pos + size <= offset + len(moov):
            return moov[pos - offset:pos - offset + size]
        return None

    assert mi.movie_duration(read, offset + len(moov)) == 123.456
    assert sum(size for _, size in calls) < 100
    assert all(pos == 0 or pos >= offset for pos, _ in calls)


def test_movie_duration_version_one_unknown_fragmented_and_missing():
    def duration(children):
        data = _box(b"moov", children)
        return mi.movie_duration(lambda p, n: data[p:p + n], len(data))

    assert duration(_movie_header(1, 1000, 2**33)) == 2**33 / 1000
    assert duration(_movie_header(0, 0, 100)) is None
    assert duration(_movie_header(0, 1000, 2**32 - 1)) is None
    assert duration(_movie_header(1, 1000, 2**64 - 1)) is None
    assert duration(_movie_header(0, 1000, 100) + _box(b"mvex", b"")) is None
    assert duration(_movie_header(0, 1000, 100) * 2) is None
    assert duration(_movie_header(0, 1000, 100) + b"bad") is None
    data = _box(b"moov", _movie_header(0, 1000, 100))
    assert mi.movie_duration(lambda p, n: data[p:p+n] if p < 16 else None, len(data)) is None
