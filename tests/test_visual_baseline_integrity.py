"""Ring1: approved visual evidence cannot silently drift or disappear."""
import hashlib
import json
from pathlib import Path

import pytest

from scripts import visual_baseline_integrity as guard

pytestmark = pytest.mark.unit
NAMES = ("web-host", "web-guest")


@pytest.fixture
def approved(tmp_path):
    files = {f"{name}.png": name.encode() for name in NAMES}
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    record = {"schema": 1, "owner_approval": "review record", "candidate_sha": "a" * 40,
              "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}}
    (tmp_path / guard.MANIFEST).write_text(json.dumps(record), encoding="utf-8")
    return tmp_path, record


def test_empty_pending_review_is_explicitly_allowed(tmp_path):
    guard.verify(tmp_path, "pending_review", NAMES)


def test_complete_approved_inventory_passes(approved):
    guard.verify(approved[0], "approved", NAMES)


@pytest.mark.parametrize("change", ["delete", "replace", "extra", "symlink", "manifest", "manifest_symlink", "downgrade", "new_scenario", "empty_scenarios"])
def test_evidence_drift_fails_closed(approved, change, monkeypatch):
    root, _ = approved
    path = root / "web-host.png"
    status, names = "approved", NAMES
    if change == "delete":
        path.unlink()
    elif change == "replace":
        path.write_bytes(b"unreviewed")
    elif change == "extra":
        (root / "extra.png").write_bytes(b"extra")
    elif change == "symlink":
        monkeypatch.setattr(Path, "is_symlink", lambda candidate: candidate == path)
    elif change == "manifest":
        (root / guard.MANIFEST).unlink()
    elif change == "manifest_symlink":
        manifest = root / guard.MANIFEST
        monkeypatch.setattr(Path, "is_symlink", lambda candidate: candidate == manifest)
    elif change == "downgrade":
        status = "pending_review"
    elif change == "new_scenario":
        names += ("new",)
    else:
        names = ()
    with pytest.raises(ValueError):
        guard.verify(root, status, names)


@pytest.mark.parametrize("field,value", [("schema", 2), ("owner_approval", " "), ("candidate_sha", "short"), ("sha256", {}), ("sha256", {"web-host.png": "bad", "web-guest.png": "bad"})])
def test_invalid_approval_metadata_is_rejected(approved, field, value):
    root, record = approved
    record[field] = value
    (root / guard.MANIFEST).write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError):
        guard.verify(root, "approved", NAMES)


def test_pending_with_only_manifest_or_only_png_is_rejected(tmp_path):
    for filename in (guard.MANIFEST, "web-host.png"):
        path = tmp_path / filename
        path.write_bytes(b"partial")
        with pytest.raises(ValueError):
            guard.verify(tmp_path, "pending_review", NAMES)
        path.unlink()


def test_unknown_status_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        guard.verify(tmp_path, "unknown", NAMES)
