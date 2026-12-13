"""Retained qualified .deb receipts and daily reconciliation decisions (#5166). Plain files only."""
import hashlib
import json

import pytest

from scripts.ci import deb_retention as dr

SHA = "a" * 40
NOW = 1_800_000_000


def retain(tmp_path, *, version="2.8.1", sha=SHA, body=b"deb-bytes", **over):
    folder = tmp_path / "ret"
    folder.mkdir(exist_ok=True)
    (folder / f"smoothcast_{version}_amd64.deb").write_bytes(body)
    receipt = {"schema": 1, "package": f"smoothcast_{version}_amd64.deb", "version": version,
               "architecture": "amd64", "sha256": hashlib.sha256(body).hexdigest(), "size": len(body),
               "source_sha": sha, "promoted_at": NOW - 100, "test_receipt": "b" * 64,
               "license_provenance": "NOTICE:1"}
    receipt.update(over)
    (folder / "receipt.json").write_text(json.dumps(receipt))
    return folder


def test_valid_unchanged_artifact_is_skipped(tmp_path):
    assert dr.reconcile(retain(tmp_path), source_sha=SHA, now=NOW) == ("keep", "valid and unchanged")


@pytest.mark.parametrize("breakage,reason", [
    (lambda f: (f / "smoothcast_2.8.1_amd64.deb").unlink(), "missing"),
    (lambda f: (f / "smoothcast_2.8.1_amd64.deb").write_bytes(b"tampered"), "digest"),
    (lambda f: (f / "receipt.json").write_text("{not json"), "receipt"),
    (lambda f: (f / "receipt.json").unlink(), "receipt"),
])
def test_missing_tampered_or_unreadable_artifacts_need_a_rebuild(tmp_path, breakage, reason):
    folder = retain(tmp_path)
    breakage(folder)
    action, why = dr.reconcile(folder, source_sha=SHA, now=NOW)
    assert action == "rebuild" and reason in why


@pytest.mark.parametrize("over,reason", [
    ({"architecture": "arm64"}, "architecture"),
    ({"version": "2.8"}, "version"),
    ({"source_sha": "c" * 40}, "source"),
    ({"promoted_at": NOW - 40 * 86400}, "expired"),
    ({"test_receipt": ""}, "test receipt"),
    ({"package": "../evil.deb"}, "package name"),
])
def test_receipt_mismatches_need_a_rebuild(tmp_path, over, reason):
    action, why = dr.reconcile(retain(tmp_path, **over), source_sha=SHA, now=NOW)
    assert action == "rebuild" and reason in why


def test_a_rebuild_decision_never_deletes_the_last_known_good(tmp_path):
    folder = retain(tmp_path, body=b"x")
    (folder / "receipt.json").write_text("{bad")
    dr.reconcile(folder, source_sha=SHA, now=NOW)
    assert (folder / "smoothcast_2.8.1_amd64.deb").read_bytes() == b"x"


def test_oversized_receipt_is_refused_not_slurped(tmp_path):
    folder = retain(tmp_path)
    (folder / "receipt.json").write_text(" " * (dr.MAX_RECEIPT_BYTES + 1))
    assert dr.reconcile(folder, source_sha=SHA, now=NOW)[0] == "rebuild"
