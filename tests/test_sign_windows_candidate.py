import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import sign_windows_candidate as s  # noqa: E402
import windows_payload  # noqa: E402

OK = dict(zip(s.REQUIRED_APPROVALS, ["p", "c", "t", "m", "w"]))


def test_unsigned_build_has_no_signing_or_publish_steps():
    steps = s.plan()
    assert not any(x.startswith("sign-") for x in steps)
    assert "retain-candidate" not in steps


def test_signed_plan_orders_pe_manifest_msi_hash():
    steps = s.plan(signed=True, approvals=OK, git_ref="refs/heads/main", fork_or_pr=False)
    s.check_order(steps)
    assert steps.index("sign-owned-pe") < steps.index("write-manifest") < steps.index("build-msi")
    assert steps.index("sign-msi") < steps.index("write-sha256")


@pytest.mark.parametrize("kw", [
    dict(fork_or_pr=True),
    dict(fork_or_pr=False, git_ref="refs/heads/develop"),
    dict(fork_or_pr=False, git_ref="refs/heads/main", approvals={}),
])
def test_signing_fails_closed(kw):
    kw.setdefault("approvals", OK)
    kw.setdefault("git_ref", "refs/heads/main")
    with pytest.raises(s.SigningRefused):
        s.plan(signed=True, **kw)


def test_one_missing_approval_blocks():
    bad = dict(OK, wix_licence_review=" ")
    with pytest.raises(s.SigningRefused, match="wix_licence_review"):
        s.plan(signed=True, approvals=bad, git_ref="refs/tags/v1.2.3", fork_or_pr=False)


@pytest.mark.parametrize("steps", [
    ["write-manifest", "sign-owned-pe", "build-msi"],
    ["sign-owned-pe", "write-manifest", "build-msi", "write-sha256", "sign-msi"],
    ["sign-owned-pe", "build-msi"],
])
def test_wrong_order_is_rejected(steps):
    with pytest.raises(s.SigningRefused):
        s.check_order(steps)


def test_pe_changed_after_manifest_is_stale(tmp_path):
    (tmp_path / "SmoothCast.exe").write_bytes(b"unsigned")
    windows_payload.write_manifest(tmp_path, "1.2.3")
    assert s.stale_manifest(tmp_path, "1.2.3") == []
    (tmp_path / "SmoothCast.exe").write_bytes(b"unsigned+signature")
    assert s.stale_manifest(tmp_path, "1.2.3") == ["SmoothCast.exe"]
