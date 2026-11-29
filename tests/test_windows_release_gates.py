import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import verify_windows_release_gates as g  # noqa: E402

SHA = "a" * 64
GOOD = {
    "candidate": {"version": "1.2.3", "msi_sha256": SHA, "commit": "b" * 40, "signed": True},
    "tag": "v1.2.3", "source_version": "1.2.3", "msi_product_version": "1.2.3", "main_commit": "b" * 40,
    "signature": {"status": "valid", "publisher": "Example Publisher", "timestamped": True},
    "approved_publisher": "Example Publisher", "sha256sums_for": SHA,
    "lifecycle_ci": {"result": "PASS", "msi_sha256": SHA},
    "qualification": {"result": "PASS", "msi_sha256": SHA},
    "licences": {"ffmpeg_approved": True, "project_licence_approved": True, "wix_policy_reviewed": True},
    "notices": list(g.NOTICES),
    "owner_decision": {"decision": "GO", "tag": "v1.2.3", "msi_sha256": SHA},
    "critical_regressions": [],
}


def mutated(fn):
    ev = copy.deepcopy(GOOD)
    fn(ev)
    return ev


def test_complete_fixture_passes_and_lists_assets():
    assert g.check(GOOD) == []
    assert g.dry_run(GOOD)[0] == "SmoothCast-1.2.3-x64.msi"


@pytest.mark.parametrize("change", [
    lambda e: e.update(tag="v1.2.4"),
    lambda e: e.update(source_version="1.2.2"),
    lambda e: e.update(main_commit="c" * 40),
    lambda e: e["candidate"].update(signed=False),
    lambda e: e["signature"].update(timestamped=False),
    lambda e: e["signature"].update(publisher="Someone Else"),
    lambda e: e.update(sha256sums_for="d" * 64),
    lambda e: e["lifecycle_ci"].update(msi_sha256="d" * 64),
    lambda e: e["qualification"].update(result="BLOCKED"),
    lambda e: e["qualification"].pop("msi_sha256"),
    lambda e: e["licences"].update(ffmpeg_approved=False),
    lambda e: e["notices"].pop(),
    lambda e: e["owner_decision"].update(decision="NO-GO"),
    lambda e: e["owner_decision"].update(msi_sha256="d" * 64),
    lambda e: e.update(critical_regressions=["#1"]),
    lambda e: e["candidate"].update(msi_sha256="short"),
])
def test_any_broken_input_blocks_publication(change):
    assert g.check(mutated(change))


def test_empty_evidence_is_refused():
    assert g.check({})
