"""SmoothCast's own FFmpeg is built only from listed, checksummed sources (#10494)."""
import hashlib
from pathlib import Path
import re
import sys

import pytest

BUILD = Path(__file__).resolve().parents[1] / "packaging" / "ffmpeg-build"
sys.path.insert(0, str(BUILD))
import fetch  # noqa: E402

SCRIPT = (BUILD / "build-windows.sh").read_text(encoding="utf-8")


def test_every_source_is_pinned_and_says_why_it_is_there():
    listed = fetch.sources()
    assert len({item["name"] for item in listed}) == len(listed)
    for item in listed:
        assert item["url"].startswith("https://") and re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
        assert item["size"] > 0 and item["license"] and item["used_for"] and item["version"]
        assert item["license_file"], f"{item['name']}: its licence must ship with the programs"


def test_the_script_builds_exactly_the_listed_sources():
    assert set(re.findall(r"unpack ([a-z0-9-]+)$", SCRIPT, re.M)) == {item["name"] for item in fetch.sources()}
    assert "mktemp" not in SCRIPT, "a random folder name ends up in the programs"
    for word in ("curl", "wget", "git clone", "--enable-nonfree"):
        assert word not in SCRIPT


def test_a_changed_or_longer_download_is_refused(tmp_path, monkeypatch):
    good = b"source"
    item = {"name": "x", "version": "1", "file": "x.tar", "url": "https://example.org/x.tar",
            "sha256": hashlib.sha256(good).hexdigest(), "size": len(good)}
    monkeypatch.setattr(fetch, "sources", lambda: [item])
    for bad in (b"Source", good + b"x", b""):
        monkeypatch.setattr(fetch, "download", lambda _source, data=bad: data)
        with pytest.raises(fetch.Refused):
            fetch.fetch(tmp_path)
        assert not (tmp_path / "x.tar").exists()
    monkeypatch.setattr(fetch, "download", lambda _source: good)
    fetch.fetch(tmp_path)
    assert (tmp_path / "x.tar").read_bytes() == good
