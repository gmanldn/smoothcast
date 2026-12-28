import math
import struct

import pytest

from matroska_index import segment_duration


def vint(n, width=1):
    return (n | (1 << (7 * width))).to_bytes(width, "big")


def element(kind, payload):
    return bytes.fromhex(kind) + vint(len(payload), 2) + payload


def header(doctype=b"matroska"):
    return element("1a45dfa3", element("4282", doctype))


def info(ticks=123456, scale=None, width=8):
    payload = element("4489", struct.pack(">d" if width == 8 else ">f", ticks))
    if scale is not None:
        payload += element("2ad7b1", scale.to_bytes(4, "big"))
    return element("1549a966", payload)


def duration(data):
    return segment_duration(lambda pos, size: data[pos:pos + size], len(data))


def test_default_and_custom_segment_clock():
    assert duration(header() + element("18538067", info())) == 123.456
    assert duration(header(b"webm") + element("18538067", info(1000, 250000, 4))) == 0.25
    assert duration(header() + bytes.fromhex("18538067ff") + info()) == 123.456


def test_seekhead_finds_info_beyond_undownloaded_media():
    def seek(target, offset):
        entry = element("53ab", bytes.fromhex(target)) + element("53ac", offset.to_bytes(8, "big"))
        return element("114d9b74", element("4dbb", entry))

    offset = 1_000_000_000
    prefix = header() + bytes.fromhex("18538067ff")
    beginning = prefix + seek("1549a966", offset)
    tail = info(90000)
    start = len(prefix) + offset
    reads = []

    def read(pos, size):
        reads.append((pos, size))
        if pos + size <= len(beginning):
            return beginning[pos:pos + size]
        if start <= pos and pos + size <= start + len(tail):
            return tail[pos - start:pos - start + size]
        return None

    assert segment_duration(read, start + len(tail)) == 90
    assert sum(size for _, size in reads) < 200
    assert all(pos + size <= len(beginning) or pos >= start for pos, size in reads)


@pytest.mark.parametrize("ticks", [0, -1, math.nan, math.inf])
def test_invalid_duration_is_unknown(ticks):
    assert duration(header() + element("18538067", info(ticks))) is None


def test_missing_duration_invalid_header_and_truncated_info():
    assert duration(header() + element("18538067", element("1549a966", b""))) is None
    assert duration(header(b"other") + element("18538067", info())) is None
    assert duration(header() + element("18538067", info(scale=0))) is None
    assert duration((header() + element("18538067", info()))[:-1]) is None
    assert duration(header() + bytes.fromhex("18538067ff1f43b675ff") + info()) is None
    assert duration(header() + element("18538067", element("1549a966",
                    element("4489", b"123") + element("4489", struct.pack(">d", 1000))))) is None


def test_seek_target_must_be_in_segment_and_match_element():
    def seek(offset):
        return element("114d9b74", element("4dbb",
                       element("53ab", bytes.fromhex("1549a966"))
                       + element("53ac", offset.to_bytes(4, "big"))))

    assert duration(header() + element("18538067", seek(100000) + info())) is None
    assert duration(header() + element("18538067", seek(0) + info())) is None


def test_element_budget_and_missing_reads():
    data = header() + element("18538067", element("ec", b"") * 300 + info())
    assert duration(data) is None
    data = header() + element("18538067", info())
    assert segment_duration(lambda p, n: data[p:p+n] if p < 10 else None, len(data)) is None
