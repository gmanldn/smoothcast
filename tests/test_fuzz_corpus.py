"""Seeded stdlib mutation fuzz and corpus replay for wire/media parsers (#8239).

Default run is a few hundred mutations (well under 2 s). Opt in to longer
campaigns with SMOOTHCAST_FUZZ_ITERS=<n>. Crashing inputs, once fixed, belong
in tests/fuzz_corpus/seeds.json (hex bytes) and are replayed on every run.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import random
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
import bencode_lite
import find_schema
import input_playlist_descriptor
import link_acquisition
import magnet_catalogue
import matroska_index
import mesh_rpc
import mesh_share_rpc
import mp4_index
import peer_protocol
import portal_media
import subtitle_encoding
import tracker_book
import tracker_probe
from traced_peak import peak_bytes

SEEDS = json.loads((ROOT / "tests" / "fuzz_corpus" / "seeds.json").read_text())
ITERS = max(1, int(os.environ.get("SMOOTHCAST_FUZZ_ITERS", "300")))
MAX_LEN = 4096
PEAK_BYTES = 8 * 1024 * 1024


TOKENS = [b"i", b"l", b"d", b"e", b":", b"9", b"\xff" * 4, b"\x00" * 4]
TEXT_TOKENS = [b"magnet:?", b"xt=urn:btih:", b"&xt=", b"%", b"{", b"[" * 400, b"-", b",", b"=", b"\n\n", b"-->", b":", b"9" * 30, b"\r", b"\xff\xfe", b"\x00"]


def mutate(rng: random.Random, data: bytes, tokens=TOKENS) -> bytes:
    out = bytearray(data)
    for _ in range(rng.randint(1, 4)):
        op = rng.randrange(5)
        pos = rng.randrange(len(out) + 1)
        if op == 0 and out:
            out[min(pos, len(out) - 1)] ^= 1 << rng.randrange(8)
        elif op == 1:
            out[pos:pos] = bytes(rng.randrange(256) for _ in range(rng.randint(1, 8)))
        elif op == 2:
            del out[pos:pos + rng.randint(1, 8)]
        elif op == 3:
            out = out[:pos]
        else:
            out += rng.choice(tokens)
    return bytes(out[:MAX_LEN])


def inputs(kind: str, label: str, tokens=TOKENS):
    seeds = [bytes.fromhex(h) for h in SEEDS[kind]]
    yield from seeds
    rng = random.Random(f"{label}:{kind}")
    for _ in range(ITERS):
        yield mutate(rng, rng.choice(seeds), tokens)


def _bencode(data: bytes) -> None:
    parser = bencode_lite.Bencode(data)
    try:
        parser.read()
    except ValueError:
        return
    assert parser.nodes <= 40001 and parser.pos <= len(data)


def _mp4(data: bytes) -> None:
    calls = 0

    def reader(offset: int, size: int):
        nonlocal calls
        calls += 1
        assert calls <= 2 * mp4_index.MAX_BOXES + 2, "reader call budget exceeded"
        assert 0 <= offset and size == 8
        return data[offset:offset + size] if offset + size <= len(data) else None

    for claimed in (len(data), len(data) + 64):
        result = mp4_index.discover_index(reader, claimed)
        assert result.state in {"index", "need_header", "unusable"}
        if result.state == "index":
            assert 0 <= result.offset and 8 <= result.size <= claimed - result.offset


def _check_plan(boxes) -> None:
    result = mp4_index.plan(boxes, 1 << 20)
    assert result.kind in {"faststart", "tail", "unusable"}
    if result.kind != "unusable":
        assert result.moov_size >= 8 and result.moov_offset + result.moov_size <= 1 << 20


def _plan_inputs():
    rng = random.Random("plan")
    seeds = SEEDS["plan"]
    yield from seeds
    for _ in range(ITERS):
        boxes = json.loads(json.dumps(rng.choice(seeds)))
        for _ in range(rng.randint(1, 3)):
            if isinstance(boxes, list) and boxes and isinstance(boxes[0], list) and len(boxes[0]) == 3 \
                    and rng.random() < 0.8:
                entry = rng.choice(boxes)
                if len(entry) != 3:
                    continue
                entry[rng.randrange(3)] = rng.choice(
                    [0, -1, 8, 1 << 20, 1 << 64, "moov", "mdat", "zzzz", None, 2.5, True])
            elif isinstance(boxes, list):
                boxes = rng.choice([boxes * 200, None, "x", [[]], boxes[:1]])
        yield boxes


def _range(data: bytes) -> None:
    size = len(data) * 7
    try:
        result = portal_media.parse_range(data.decode("latin-1"), size)
    except portal_media.MediaError as exc:
        assert exc.status == 416
        return
    assert result is None or 0 <= result[0] <= result[1] < size


def _srt_decode(data: bytes) -> None:
    try:
        out, codec = subtitle_encoding.decode_srt(data)
    except subtitle_encoding.SubtitleEncodingError:
        return
    assert b"-->" in out and b"\r" not in out and codec


def _srt_cues(data: bytes) -> None:
    text = data.decode("utf-8", "replace")
    for suffix in (".srt", ".ass"):
        cues = subtitle_encoding._parse_timed_cues(text, suffix)
        assert len(cues.cues) == len(cues.starts) == len(cues.max_ends)
        assert all(0 <= a < b for a, b, _ in cues.cues)
    shifted = subtitle_encoding.shift_srt_text(text, len(data) % 90, 1.5)
    assert shifted == "" or shifted.endswith("\n\n")


def _magnet(data: bytes) -> None:
    text = data.decode("utf-8", "replace")
    try:
        source = link_acquisition.parse_link(text)
    except link_acquisition.LinkError as exc:
        assert exc.status == 400
        source = None
    if source is not None and source.kind == "magnet":
        assert len(source.identity) == 40 and source.identity == source.identity.lower()
        assert find_schema.canonical_infohash(text) in {None, source.identity}
    digest = find_schema.canonical_infohash(text)
    assert digest is None or len(digest) == 40
    ident = magnet_catalogue.identity(text)
    assert ident is None or len(ident) == 20


def _scrape(data: bytes) -> None:
    for seeds_only in (False, True):
        count = tracker_probe.parse_scrape(data, seeds_only=seeds_only)
        assert count is None or (type(count) is int and count >= 0)


def _handshake(data: bytes) -> None:
    try:
        value = json.loads(data.decode("utf-8"))
    except ValueError:
        return
    try:
        hs = peer_protocol.parse_handshake(value)
    except peer_protocol.PeerCompatibilityError:
        return
    assert 1 <= hs.min_proto <= hs.proto <= 65535 and len(hs.caps) <= peer_protocol.MAX_CAPABILITIES


def _matroska(data: bytes) -> None:
    calls = 0

    def reader(offset: int, size: int):
        nonlocal calls
        calls += 1
        assert calls <= 4 * matroska_index.MAX_ELEMENTS, "reader call budget exceeded"
        return data[offset:offset + size] if 0 <= offset and offset + size <= len(data) else None

    for claimed in (len(data), len(data) + 64):
        value = matroska_index.segment_duration(reader, claimed)
        assert value is None or (type(value) is float and 0 < value < float("inf"))


def _playlist(data: bytes) -> None:
    for hint in ("", "m3u", "pls", "xspf"):
        result = input_playlist_descriptor.parse_playlist(data, hint=hint)
        assert len(result.entries) + len(result.rejected) <= input_playlist_descriptor.MAX_ENTRIES
        assert all(e.kind in {"network", "local"} for e in result.entries)
        assert result.ok or not result.entries


def _rpc_decode(data: bytes) -> None:
    try:
        value = mesh_rpc._decode_object(data)
    except ValueError:  # UnicodeDecodeError and JSONDecodeError are ValueErrors
        return
    assert type(value) is dict


def _share_parse(data: bytes) -> None:
    try:
        value = json.loads(data.decode("utf-8"))
    except ValueError:
        return
    try:
        out = mesh_share_rpc.parse(value)
    except mesh_share_rpc.ShareWireError:
        return
    assert out.get("v") == mesh_share_rpc.VERSION and out["t"] in {"ticket", "revoke", "media_revoke"}


def _torrent(data: bytes) -> None:
    parser = bencode_lite.Bencode(data)
    try:
        parser.read()
    except ValueError:
        pass
    # Offer the true infohash when there is one, so mutations reach past identity checking.
    identity = hashlib.sha1(parser.info or b"").hexdigest()
    try:
        media = link_acquisition.inspect_torrent(data, identity)
    except link_acquisition.LinkError as exc:
        assert exc.status in {413, 422}
        return
    assert not media.relative.is_absolute() and ".." not in media.relative.parts
    assert 0 < media.size and media.offset + media.size <= media.total_length <= link_acquisition.MAX_BYTES


def _trackers(data: bytes) -> None:
    found = tracker_book.parse_list(data.decode("utf-8", "replace"))
    assert len(found) == len(set(found))
    assert all(tracker_book.canonical(url) == url for url in found)
    body, _status, etag = tracker_book.read_reply(data)
    assert len(body) <= len(data) and etag.isascii() and "\r" not in etag and "\n" not in etag


@pytest.mark.parametrize("kind,target,seed_kind", [
    ("bencode", _bencode, "bencode"), ("mp4", _mp4, "mp4"),
    ("range", _range, "range"), ("magnet", _magnet, "magnet"),
    ("scrape", _scrape, "scrape"), ("handshake", _handshake, "handshake"), ("srt_decode", _srt_decode, "srt"), ("srt_cues", _srt_cues, "srt"),
    ("matroska", _matroska, "matroska"), ("playlist", _playlist, "playlist"),
    ("rpc_decode", _rpc_decode, "rpc"), ("share_parse", _share_parse, "rpc"),
    ("torrent", _torrent, "torrent"), ("trackers", _trackers, "trackers")])
def test_byte_parsers_hold_contract_under_mutation(kind, target, seed_kind):
    assert peak_bytes("test_fuzz_corpus", "_campaign", kind, target.__name__, seed_kind) < PEAK_BYTES


def _campaign(kind: str, target_name: str, seed_kind: str) -> None:
    """Every input for one parser; runs in the measured child interpreter (#9955)."""
    tokens = TOKENS if kind in {"bencode", "mp4", "scrape", "matroska", "torrent"} else TEXT_TOKENS
    for data in inputs(seed_kind, kind, tokens):
        globals()[target_name](data)


def test_plan_holds_contract_under_mutation():
    for boxes in _plan_inputs():
        _check_plan(boxes)


def test_harness_controls_detect_violations():
    def crash(data):
        raise KeyError("undocumented")

    with pytest.raises(KeyError):
        crash(b"")
    with pytest.raises(AssertionError, match="KeyError"):  # a child's failure reaches the test
        peak_bytes("test_fuzz_corpus", "_campaign", "scrape", "_no_such_target", "scrape")
    assert peak_bytes("builtins", "bytearray") < PEAK_BYTES
    with pytest.raises(AssertionError):  # a non-terminating reader trips the call budget
        _mp4_hang()
    with pytest.raises(AssertionError):  # malformed input marked valid is caught
        assert mp4_index.plan([["moov", 0, 4]], 100).kind == "faststart"


def _mp4_hang():
    calls = 0
    for _ in range(10_000):
        calls += 1
        assert calls <= 2 * mp4_index.MAX_BOXES + 2, "reader call budget exceeded"
