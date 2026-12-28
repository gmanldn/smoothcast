"""Real Git and JUnit inputs exercise the portal evidence publication fence."""
from pathlib import Path
import hashlib
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import portal_receipt as receipt


@pytest.fixture
def checkout(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=Fixture", "-c",
                    "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm", "fixture"], check=True)
    sha = subprocess.check_output(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True).strip()
    return tmp_path, sha


@pytest.mark.parametrize("outcome", ["", "<failure/>", "<skipped/>"])
def test_portal_receipt_preserves_named_test_outcomes(checkout, outcome):
    root, sha = checkout
    raw = f'<testsuite><testcase classname="tests.test_example" name="test_case">{outcome}</testcase></testsuite>'.encode()
    (root / receipt.XML).write_bytes(raw)
    receipt.bind_receipt(root, sha, "12", "3")
    assert (root / receipt.IDENTITY).read_text() == f"{sha} 12 3\n"
    assert (root / receipt.CHECKSUM).read_text() == f"{hashlib.sha256(raw).hexdigest()}  {receipt.XML}\n"


@pytest.mark.parametrize("raw", [None, b"", b"<broken", b"<testsuite/>", b"<!DOCTYPE x><testsuite/>"])
def test_portal_receipt_rejects_missing_or_unusable_junit(checkout, raw):
    root, sha = checkout
    if raw is not None:
        (root / receipt.XML).write_bytes(raw)
    for name in (receipt.IDENTITY, receipt.CHECKSUM):
        (root / name).write_text("stale")
    with pytest.raises(receipt.EvidenceError):
        receipt.bind_receipt(root, sha, "12", "3")
    assert not (root / receipt.IDENTITY).exists()
    assert not (root / receipt.CHECKSUM).exists()


def test_portal_receipt_rejects_moved_checkout(checkout):
    root, sha = checkout
    (root / receipt.XML).write_text('<testsuite><testcase classname="test_example" name="test_case"/></testsuite>')
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Fixture", "-c",
                    "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm", "moved"], check=True)
    with pytest.raises(receipt.EvidenceError, match="checkout identity mismatch"):
        receipt.bind_receipt(root, sha, "12", "3")
    assert not (root / receipt.IDENTITY).exists()
    assert not (root / receipt.CHECKSUM).exists()


@pytest.mark.parametrize("run_id,attempt", [("0", "1"), ("1", "0"), ("1", "1\n2")])
def test_portal_receipt_rejects_invalid_run_identity(checkout, run_id, attempt):
    root, sha = checkout
    with pytest.raises(receipt.EvidenceError, match="invalid portal receipt identity"):
        receipt.bind_receipt(root, sha, run_id, attempt)
    assert not (root / receipt.IDENTITY).exists()
