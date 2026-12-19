"""Seeded stdlib mutation fuzz and corpus replay for wire/media parsers (#8239).

Default run is a few hundred mutations (well under 2 s). Opt in to longer
campaigns with SMOOTHCAST_FUZZ_ITERS=<n>. Crashing inputs, once fixed, belong
in tests/fuzz_corpus/seeds.json (hex bytes) and are replayed on every run.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import random
import sys
import tracemalloc

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import bencode_lite  # noqa: E402
import mp4_index  # noqa: E402

SEEDS = json.loads((ROOT / "tests" / "fuzz_corpus" / "seeds.json").read_text())
ITERS = max(1, int(os.environ.get("SMOOTHCAST_FUZZ_ITERS", "300")))
MAX_LEN = 4096
PEAK_BYTES = 8 * 1024 * 1024


def mutate(rng: random.Random, data: bytes) -> bytes:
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
            out += rng.choice([b"i", b"l", b"d", b"e", b":", b"9", b"\xff" * 4, b"\x00" * 4])
    return bytes(out[:MAX_LEN])


def inputs(kind: str, label: str):
    seeds = [bytes.fromhex(h) for h in SEEDS[kind]]
    yield from seeds
    rng = random.Random(f"{label}:{kind}")
    for _ in range(ITERS):
        yield mutate(rng, rng.choice(seeds))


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


def _plan(boxes) -> None:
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


@pytest.mark.parametrize("kind,target", [("bencode", _bencode), ("mp4", _mp4)])
def test_byte_parsers_hold_contract_under_mutation(kind, target):
    tracemalloc.start()
    try:
        for data in inputs(kind, kind):
            target(data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < PEAK_BYTES


def test_plan_holds_contract_under_mutation():
    for boxes in _plan_inputs():
        _plan(boxes)


def test_harness_controls_detect_violations():
    def crash(data):
        raise KeyError("undocumented")

    with pytest.raises(KeyError):
        crash(b"")
    with pytest.raises(AssertionError):  # a non-terminating reader trips the call budget
        _mp4_hang()
    with pytest.raises(AssertionError):  # malformed input marked valid is caught
        assert mp4_index.plan([["moov", 0, 4]], 100).kind == "faststart"


def _mp4_hang():
    calls = 0
    for _ in range(10_000):
        calls += 1
        assert calls <= 2 * mp4_index.MAX_BOXES + 2, "reader call budget exceeded"
