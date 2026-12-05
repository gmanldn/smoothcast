"""Index and marker writers publish through store.replace_bytes (#4105, #701).

Kill-before-rename: a failure just before the rename leaves the previous file intact
and no temp file behind; successful writes keep the exact previous on-disk format.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import browser_single_open  # noqa: E402
import media_index  # noqa: E402
import still_index  # noqa: E402
import store  # noqa: E402

JPEG = b"\xff\xd8" + b"x" * 20 + b"\xff\xd9"


def _die_before_rename(monkeypatch):
    def boom(src, dst):
        raise OSError("killed before rename")
    monkeypatch.setattr(store, "_replace", boom)


def test_still_put_is_atomic_and_keeps_format(tmp_path, monkeypatch):
    index = still_index.StillStore(tmp_path)
    assert index.put("qh:a", 10, JPEG)
    target = next(tmp_path.rglob("10000.jpg"))
    assert target.read_bytes() == JPEG
    newer = b"\xff\xd8" + b"y" * 20 + b"\xff\xd9"
    _die_before_rename(monkeypatch)
    assert index.put("qh:a", 10, newer) is False
    assert target.read_bytes() == JPEG
    assert sorted(p.name for p in target.parent.iterdir() if p.is_file()) == [target.name]


def test_media_put_is_atomic_and_keeps_format(tmp_path, monkeypatch):
    index = media_index.MediaIndexStore(tmp_path)
    old = media_index.MediaSummary(10.0, 1.0, 11.0, 0, ((0.0, 5.0, "x"),))
    assert index.put("qh:a", old)
    target = index._file("qh:a")
    assert target.read_text("utf-8") == json.dumps(old.to_json())
    _die_before_rename(monkeypatch)
    assert index.put("qh:a", media_index.MediaSummary(99.0, 0.0, 99.0)) is False
    assert target.read_text("utf-8") == json.dumps(old.to_json())
    assert [p.name for p in tmp_path.iterdir()] == [target.name]


def test_browser_marker_is_atomic_and_keeps_format(tmp_path, monkeypatch):
    marker = tmp_path / "state" / "browser-open.json"
    opened = []
    guard = browser_single_open.single_open(lambda url: opened.append(url) or True, marker=marker,
                                            clock=lambda: 1000.0, env={})
    assert guard("http://x/") is True
    assert marker.read_text("utf-8") == json.dumps({"at": 1000.0, "url": "http://x/"})
    _die_before_rename(monkeypatch)
    later = browser_single_open.single_open(lambda url: opened.append(url) or True, marker=marker,
                                            clock=lambda: 5000.0, env={})
    assert later("http://y/") is True          # a failed marker write never blocks the launch
    assert json.loads(marker.read_text("utf-8")) == {"at": 1000.0, "url": "http://x/"}
    assert [p.name for p in marker.parent.iterdir()] == [marker.name]
