from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ci import closure_evidence as E, selective_receipt as R  # noqa: E402


IDENTITY = dict(repository="gmanldn/smoothcast", issue=42, source="a" * 40, snapshot="b" * 40, acceptance="c" * 64,
                run_id=123, attempt=2, required="linux:tests/test_core.py::test_one")
PASS = ("tests.test_core", "test_one", "passed")
OTHER = ("tests.test_other", "test_other", "failure")


def snapshot(values, attempt=2, *, repository=IDENTITY["repository"],
             sha=IDENTITY["snapshot"], run_id=IDENTITY["run_id"]):
    result = E.SnapshotReports(attempt, repository=repository, sha=sha, run_id=run_id)
    result.update(values)
    return result


def test_canonical_owner_receipt_roundtrips_and_revalidates():
    reports = snapshot({"linux": [PASS, OTHER]})
    receipt = R.make(**IDENTITY, reports=reports)
    comment = {"author_association": "OWNER", "body": "Verified\n" + R.marker(receipt)}
    assert R.read(comment) == receipt
    R.revalidate(receipt, **IDENTITY, reports=snapshot({"linux": [OTHER, PASS]}))
    assert set(receipt["reports"]) == {"linux"}
    with pytest.raises(E.EvidenceError, match="mismatched"):
        R.revalidate(receipt, **IDENTITY, reports=snapshot({"linux": [PASS]}))


@pytest.mark.parametrize("change", [{"issue": 43}, {"source": "d" * 40},
                                      {"snapshot": "e" * 40}, {"acceptance": "f" * 64},
                                      {"run_id": 124}, {"required": "linux:tests/test_core.py"}])
def test_stale_identity_cannot_be_reused(change):
    reports = snapshot({"linux": [PASS]})
    receipt = R.make(**IDENTITY, reports=reports)
    with pytest.raises(E.EvidenceError, match="mismatched"):
        R.revalidate(receipt, **(IDENTITY | change), reports=reports)


@pytest.mark.parametrize("status", ["failure", "error", "skipped"])
def test_red_or_skipped_named_case_cannot_generate_receipt(status):
    with pytest.raises(E.EvidenceError):
        R.make(**IDENTITY, reports=snapshot({"linux": [(*PASS[:2], status)]}))


def test_missing_required_platform_cannot_generate_receipt():
    with pytest.raises(E.EvidenceError, match="macos"):
        R.make(**(IDENTITY | {"required": "tests/test_core.py"}), reports=snapshot({"linux": [PASS]}))


def test_untrusted_duplicate_and_corrupt_markers_refuse():
    text = R.marker(R.make(**IDENTITY, reports=snapshot({"linux": [PASS]})))
    for comment in ({"author_association": "CONTRIBUTOR", "body": text},
                    {"author_association": "OWNER", "body": text + "\n" + text},
                    {"author_association": "OWNER", "body": "<!-- sc-acceptance-evidence v2 xx -->"}):
        with pytest.raises(E.EvidenceError):
            R.read(comment)


def test_browser_selector_fingerprints_only_browser_report():
    journey = "tests.test_major_browser_journeys_settings"
    identity = IDENTITY | {"required": "linux:tests/test_major_browser_journeys_settings.py::test_one"}
    reports = snapshot({E.BROWSER: [(journey, "test_one", "passed")], "linux": [PASS]})
    receipt = R.make(**identity, reports=reports)
    assert set(receipt["reports"]) == {E.BROWSER}
    with pytest.raises(E.EvidenceError):
        R.revalidate(receipt, **identity, reports=snapshot({"linux": [(journey, "test_one", "passed")]}))


def test_identical_reports_on_new_attempt_are_not_interchangeable():
    old = R.make(**IDENTITY, reports=snapshot({"linux": [PASS]}))
    with pytest.raises(E.EvidenceError, match="mismatched"):
        R.revalidate(old, **(IDENTITY | {"attempt": 3}),
                     reports=snapshot({"linux": [PASS]}, 3))


@pytest.mark.parametrize("attempt", [None, 0, True, 3])
def test_unpinned_or_invalid_attempt_cannot_generate_receipt(attempt):
    with pytest.raises(E.EvidenceError, match="attempt"):
        R.make(**(IDENTITY | {"attempt": attempt}), reports=snapshot({"linux": [PASS]}))


def test_untyped_report_and_legacy_marker_are_not_selective_authority():
    with pytest.raises(E.EvidenceError, match="attempt"):
        R.make(**IDENTITY, reports={"linux": [PASS]})
    current = R.marker(R.make(**IDENTITY, reports=snapshot({"linux": [PASS]})))
    with pytest.raises(E.EvidenceError):
        R.read({"author_association": "OWNER", "body": current.replace("v2 ", "v1 ")})


@pytest.mark.parametrize("foreign", [{"repository": "other/project"}, {"sha": "e" * 40},
                                     {"run_id": 124}])
def test_same_attempt_foreign_reports_cannot_mint_receipt(foreign):
    reports = snapshot({"linux": [PASS]}, **foreign)
    with pytest.raises(E.EvidenceError, match="mismatched snapshot report identity"):
        R.make(**IDENTITY, reports=reports)
    good = R.make(**IDENTITY, reports=snapshot({"linux": [PASS]}))
    with pytest.raises(E.EvidenceError, match="mismatched snapshot report identity"):
        R.revalidate(good, **IDENTITY, reports=reports)
