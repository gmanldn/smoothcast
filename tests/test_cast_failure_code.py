"""Typed cast startup failure projection tests (#694)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cast_failure_code  # noqa: E402
import errors  # noqa: E402
from async_jobs import UserFacingError  # noqa: E402
from streamer import StreamError  # noqa: E402


def test_catalogued_encoder_failure_keeps_private_tail_and_reviewed_copy():
    original = errors.coded(
        StreamError("the encoder failed to produce a stream — ffmpeg was silent (large source?)"),
        "ffmpeg.encoder_stalled",
    )

    failure = cast_failure_code.user_facing(original)

    assert isinstance(failure, UserFacingError)
    assert failure.code == "ffmpeg.encoder_stalled"
    assert failure.user_message == errors.CATALOGUE["ffmpeg.encoder_stalled"].message
    assert "ffmpeg was silent" in str(failure)


def test_uncatalogued_stream_error_is_preserved():
    original = StreamError("raw startup failure")

    assert cast_failure_code.user_facing(original) is original
