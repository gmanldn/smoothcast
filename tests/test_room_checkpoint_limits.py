"""Headless regressions for damaged and oversized room checkpoints."""
import json
import os
import sys

import pytest

import room_checkpoint as rc


def test_deep_json_is_reported_without_escaping_recovery(tmp_path):
    path = tmp_path / "room.json"
    depth = 10_000
    path.write_text("[" * depth + "]" * depth, encoding="utf-8")
    assert rc.load_checkpoint(path).error == "Checkpoint could not be read"


def test_integer_conversion_limit_is_reported(tmp_path):
    limit = getattr(sys, "get_int_max_str_digits", lambda: 0)()
    if not limit:
        pytest.skip("Python integer conversion limit is not enabled")
    path = tmp_path / "room.json"
    path.write_text('{"schema_version": ' + "9" * (limit + 1) + '}', encoding="utf-8")
    assert rc.load_checkpoint(path).error == "Checkpoint could not be read"


def test_escaped_unicode_size_limit_preserves_previous_checkpoint(tmp_path, monkeypatch):
    path = tmp_path / "room.json"
    rc.write_checkpoint(path, [])
    old = path.read_bytes()
    item = str(tmp_path / ("\U0001f600" * 40 + ".mkv"))
    (tmp_path / ("\U0001f600" * 40 + ".mkv")).write_bytes(b"media")
    # Measure what the writer really emits (it pretty-prints), not a compact re-encoding.
    scratch = tmp_path / "measure.json"
    rc.write_checkpoint(scratch, [item])
    encoded_size = len(scratch.read_bytes())
    monkeypatch.setattr(rc, "MAX_CHECKPOINT_BYTES", encoded_size - 1)
    with pytest.raises(ValueError, match="supported limit"):
        rc.write_checkpoint(path, [item])
    assert path.read_bytes() == old
    monkeypatch.setattr(rc, "MAX_CHECKPOINT_BYTES", encoded_size)
    rc.write_checkpoint(path, [item])
    assert len(path.read_bytes()) == encoded_size
    assert rc.load_checkpoint(path).items == (item,)


def test_writer_consumes_at_most_limit_plus_one(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "MAX_ITEMS", 2)

    def items():
        for _ in range(3):
            yield str(tmp_path / "film.mkv")
        pytest.fail("writer consumed beyond its item limit")

    with pytest.raises(ValueError, match="checkpoint limit"):
        rc.write_checkpoint(tmp_path / "room.json", items())


def test_every_truncated_checkpoint_is_reported_not_partially_restored(tmp_path):
    media = tmp_path / "a.mp3"
    media.write_bytes(b"x")
    path = tmp_path / "room.json"
    rc.write_checkpoint(path, [str(media)])
    raw = path.read_bytes()
    cut = tmp_path / "cut.json"
    for size in range(len(raw) - 1):  # the final byte is only a trailing newline/brace slack
        cut.write_bytes(raw[:size])
        result = rc.load_checkpoint(cut)
        assert result.items == () or result.error is None and size >= len(raw.rstrip())


def test_malformed_display_names_are_ignored(tmp_path):
    media = tmp_path / "a.mp3"
    media.write_bytes(b"x")
    path = tmp_path / "room.json"
    path.write_text(json.dumps({"schema_version": 1, "items": [str(media)],
                                "display_names": {str(media): ["not", "text"]}}))
    result = rc.load_checkpoint(path)
    assert result.items == (str(media),) and result.display_names == ()


def test_failed_atomic_replace_keeps_previous_checkpoint(tmp_path, monkeypatch):
    path = tmp_path / "room.json"
    rc.write_checkpoint(path, [])
    old = path.read_bytes()
    monkeypatch.setattr(os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
    with pytest.raises(OSError):
        rc.write_checkpoint(path, [str(tmp_path / "b.mp3")])
    monkeypatch.undo()
    assert path.read_bytes() == old
    assert rc.load_checkpoint(path).error is None
