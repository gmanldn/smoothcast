"""Atomic APT publication with last-known-good retention (#5167). Plain files; no apt or keys."""
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import os

import pytest

from scripts.ci import apt_publish
from scripts.ci.apt_admission import AdmissionError

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)


def staged(tmp_path, name, version, when=NOW):
    root = tmp_path / name
    (root / "dists/test").mkdir(parents=True)
    (root / "dists/test/Release").write_text(
        f"Suite: test\nDate: {format_datetime(when, usegmt=True)}\n"
        f"Valid-Until: {format_datetime(when + timedelta(days=7), usegmt=True)}\n")
    (root / "dists/test/Packages").write_text(f"Package: smoothcast\nVersion: {version}\n")
    return root


def live_version(live):
    return (live / "current/dists/test/Packages").read_text().split("Version: ")[1].strip()


def test_publish_switches_atomically_and_keeps_last_known_good(tmp_path):
    live = tmp_path / "live"
    for i, v in enumerate(("2.8.1", "2.8.2", "2.8.3", "2.8.4")):
        when = NOW + timedelta(hours=i)
        apt_publish.publish(staged(tmp_path, f"s{i}", v, when), live, "test", now=when, keep=2)
        assert live_version(live) == v
    kept = sorted(p.name for p in (live / "releases").iterdir())
    assert len(kept) == 2                                      # current plus one last known good
    assert os.path.realpath(live / "current").endswith(kept[-1])


def test_rejected_candidate_leaves_current_untouched(tmp_path):
    live = tmp_path / "live"
    apt_publish.publish(staged(tmp_path, "a", "2.8.2"), live, "test", now=NOW)
    before = os.path.realpath(live / "current")
    with pytest.raises(AdmissionError, match="downgrade"):
        later = NOW + timedelta(hours=1)
        apt_publish.publish(staged(tmp_path, "b", "2.8.1", later), live, "test", now=later)
    assert os.path.realpath(live / "current") == before
    assert len(list((live / "releases").iterdir())) == 1       # no partial tree left behind


def test_interrupted_publish_never_exposes_a_partial_tree(tmp_path, monkeypatch):
    live = tmp_path / "live"
    apt_publish.publish(staged(tmp_path, "a", "2.8.1"), live, "test", now=NOW)
    before = os.path.realpath(live / "current")
    later = NOW + timedelta(hours=1)
    real_replace = os.replace

    def crash(src, dst):
        if str(dst).endswith("current"):
            raise OSError("power cut")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", crash)
    with pytest.raises(OSError):
        apt_publish.publish(staged(tmp_path, "b", "2.8.2", later), live, "test", now=later)
    monkeypatch.undo()
    assert os.path.realpath(live / "current") == before and live_version(live) == "2.8.1"
    assert [p.name for p in live.iterdir() if p.name.startswith(".")] == []   # temp link cleaned
    apt_publish.publish(staged(tmp_path, "c", "2.8.2", later), live, "test", now=later)   # recovers
    assert live_version(live) == "2.8.2"
