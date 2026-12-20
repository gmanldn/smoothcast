"""Focused boundary regression for bounded peer-library gzip decoding (#13).

The fix caps decompressed output, rejects malformed/truncated members and walks
concatenated members without exceeding the metadata budget. These tests pin that
contract at the boundaries; the module cap is monkeypatched small so no test
allocates the production 16 MiB. No GUI and no real receiver are involved.
"""
from __future__ import annotations

import gzip
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import mesh_library as ml


BUDGET = 64


@pytest.fixture
def budget(monkeypatch):
    """Shrink the decompressed cap so boundary cases stay tiny and fast."""
    monkeypatch.setattr(ml, "MAX_DECOMPRESSED_BODY", BUDGET)
    return BUDGET


def member(data: bytes) -> bytes:
    return gzip.compress(data)


def test_single_member_round_trips(budget):
    payload = b"m" * budget
    assert ml._decompress_gzip_bounded(member(payload)) == payload


def test_concatenated_members_are_joined_within_the_budget(budget):
    first, second = b"a" * 32, b"b" * 32
    assert ml._decompress_gzip_bounded(member(first) + member(second)) == first + second


def test_exact_boundary_is_accepted(budget):
    assert ml._decompress_gzip_bounded(member(b"x" * budget)) == b"x" * budget


def test_one_byte_over_the_boundary_fails_closed(budget):
    with pytest.raises(OSError, match="too large"):
        ml._decompress_gzip_bounded(member(b"x" * (budget + 1)))


def test_concatenated_members_cannot_exceed_the_budget(budget):
    half = member(b"y" * (budget // 2))
    with pytest.raises(OSError, match="too large"):
        ml._decompress_gzip_bounded(half + half + half)


def test_highly_compressible_payload_fails_closed_before_expansion(budget):
    with pytest.raises(OSError, match="too large"):
        ml._decompress_gzip_bounded(member(b"\0" * (budget * 1000)))


def test_malformed_stream_is_rejected(budget):
    with pytest.raises(OSError, match="invalid gzip response"):
        ml._decompress_gzip_bounded(b"this is not a gzip stream")


def test_truncated_stream_fails_closed(budget):
    with pytest.raises(OSError):
        ml._decompress_gzip_bounded(member(b"z" * budget)[:12])
