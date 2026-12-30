"""The rolling installer manifest is complete, monotonic and fails closed (#10361)."""
from datetime import datetime, timedelta, timezone
import hashlib
import json

import pytest

from scripts.ci import rolling_installers as ri

NOW = datetime(2026, 12, 29, 7, 0, tzinfo=timezone.utc)
SHA, OTHER = "a" * 40, "b" * 40
RUN = "https://github.com/gmanldn/smoothcast/actions/runs/1"


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def run_artifacts(root, version="2.8.10", sha=SHA):
    """Lay out one run's artifacts as the hosted jobs upload them."""
    for target in ri.TARGETS:
        package = ri.package_path(root, target, version, sha)
        package.parent.mkdir(parents=True)
        package.write_bytes(f"{target} {version} {sha}".encode())
        digest = hashlib.sha256(package.read_bytes()).hexdigest()
        (package.parent / f"{package.name}.sha256").write_text(f"{digest}  {package.name}\n")
        if target != ri.WINDOWS:
            write(package.parent / "deb-lifecycle.json", {
                "schema": ri.DEB_SCHEMA, "target": target, "commit": sha, "version": version,
                "sha256": digest, "ok": True, "steps": dict.fromkeys((*ri.DEB_STEPS, ri.DEB_CAST), "pass")})
            continue
        write(root / "windows-msi-lifecycle/windows-msi-test-results.json", {
            "source_commit": sha, "version": version, "sha256": digest, "result": "pass",
            "steps": dict.fromkeys(ri.MSI_STEPS, "pass")})
        write(root / "windows-msi-adverse-evidence/windows-msi-adverse-results.json", {
            "commit": sha, "version": version, "sha256": digest, "ok": True})
        write(root / "windows-msi-upgrade-evidence/windows-msi-upgrade-results.json", {
            "commit": sha, "version": version, "ok": True,
            "steps": [{"name": name, "status": "pass"} for name in ri.MSI_UPGRADE_STEPS]})
    return root


def collected(root, version="2.8.10", sha=SHA):
    run_artifacts(root, version, sha)
    return ri.collect(root, version=version, sha=sha, run_url=RUN, now=NOW)


def test_complete_run_yields_every_target_with_distinct_names(tmp_path):
    manifest = collected(tmp_path)
    assert set(manifest["targets"]) == {"windows-x64", "debian-13", "ubuntu-26.04", "ubuntu-24.04"}
    assert len({entry["asset"] for entry in manifest["targets"].values()}) == 4
    assert manifest["signed"] is False
    for target, entry in manifest["targets"].items():
        package = ri.package_path(tmp_path, target, "2.8.10", SHA)
        assert entry["size"] == package.stat().st_size
        assert entry["sha256"] == hashlib.sha256(package.read_bytes()).hexdigest()


@pytest.mark.parametrize("target", ri.TARGETS)
def test_missing_or_altered_package_refuses_the_whole_run(tmp_path, target):
    run_artifacts(tmp_path)
    package = ri.package_path(tmp_path, target, "2.8.10", SHA)
    package.write_bytes(b"other bytes")
    with pytest.raises(ri.Refused, match="checksum"):
        ri.collect(tmp_path, version="2.8.10", sha=SHA, run_url=RUN, now=NOW)
    package.unlink()
    with pytest.raises(ri.Refused, match="expected exactly"):
        ri.collect(tmp_path, version="2.8.10", sha=SHA, run_url=RUN, now=NOW)


@pytest.mark.parametrize("field, value", [
    ("commit", OTHER), ("version", "2.8.9"), ("sha256", "0" * 64), ("target", "ubuntu-24.04"),
    ("ok", False)])
def test_deb_evidence_must_bind_the_same_package(tmp_path, field, value):
    run_artifacts(tmp_path)
    path = ri.package_path(tmp_path, "debian-13", "2.8.10", SHA).parent / "deb-lifecycle.json"
    write(path, {**json.loads(path.read_text()), field: value})
    with pytest.raises(ri.Refused, match=field):
        ri.collect(tmp_path, version="2.8.10", sha=SHA, run_url=RUN, now=NOW)


@pytest.mark.parametrize("step", (*ri.DEB_STEPS, ri.DEB_CAST))
def test_each_deb_lifecycle_step_is_mandatory(tmp_path, step):
    run_artifacts(tmp_path)
    path = ri.package_path(tmp_path, "ubuntu-26.04", "2.8.10", SHA).parent / "deb-lifecycle.json"
    report = json.loads(path.read_text())
    del report["steps"][step]
    write(path, report)
    with pytest.raises(ri.Refused, match=step):
        ri.collect(tmp_path, version="2.8.10", sha=SHA, run_url=RUN, now=NOW)


@pytest.mark.parametrize("step", ri.MSI_UPGRADE_STEPS)
def test_each_msi_upgrade_step_is_mandatory(tmp_path, step):
    run_artifacts(tmp_path)
    path = tmp_path / "windows-msi-upgrade-evidence/windows-msi-upgrade-results.json"
    report = json.loads(path.read_text())
    next(row for row in report["steps"] if row["name"] == step)["status"] = "fail"
    write(path, report)
    with pytest.raises(ri.Refused, match=step):
        ri.collect(tmp_path, version="2.8.10", sha=SHA, run_url=RUN, now=NOW)


def test_release_evidence_needs_a_real_cast_but_the_live_manifest_may_predate_it(tmp_path):
    live = collected(tmp_path / "live")
    for target in ri.DEB_TARGETS:
        live["targets"][target]["lifecycle"].remove(ri.DEB_CAST)
    newer = collected(tmp_path / "new", "2.8.11")
    assert ri.advance(live, newer) is newer
    with pytest.raises(ri.Refused, match="coverage is incomplete"):
        ri.validate({**live, "channel": ri.EVIDENCE})


def test_newer_replaces_older_and_a_late_older_run_does_not_regress(tmp_path):
    old = collected(tmp_path / "old", "2.8.9", OTHER)
    new = collected(tmp_path / "new", "2.8.10")
    assert ri.advance(None, old) is old
    assert ri.advance(old, new) is new  # 10 > 9 numerically, not as text
    assert ri.advance(new, old) is new
    assert ri.advance(new, dict(new)) is new


def test_same_version_from_another_commit_is_refused(tmp_path):
    live = collected(tmp_path / "live")
    with pytest.raises(ri.Refused, match="already published"):
        ri.advance(live, collected(tmp_path / "other", sha=OTHER))


def test_evidence_for_one_named_commit_never_becomes_the_rolling_manifest(tmp_path):
    live = collected(tmp_path / "live")
    run_artifacts(tmp_path / "named", "2.9.0", OTHER)
    named = ri.collect(tmp_path / "named", version="2.9.0", sha=OTHER, run_url=RUN, now=NOW,
                       channel=ri.EVIDENCE)
    assert ri.admit(named, version="2.9.0", sha=OTHER, now=NOW) is named
    for current, candidate in ((live, named), (None, named), (named, live)):
        with pytest.raises(ri.Refused, match="channel"):
            ri.advance(current, candidate)


def test_failed_build_is_visible_and_keeps_the_last_good_packages(tmp_path):
    live = collected(tmp_path)
    failed = ri.note_failure(live, version="2.8.12", sha=OTHER, run_url=RUN, now=NOW)
    assert failed["targets"] == live["targets"] and failed["version"] == "2.8.10"
    assert failed["last_attempt"]["result"] == "failed"
    assert failed["last_attempt"]["version"] == "2.8.12"
    for late in ("2.8.10", "2.8.11"):
        assert ri.note_failure(failed, version=late, sha=OTHER, run_url=RUN, now=NOW) is failed


def test_admission_needs_the_exact_current_candidate(tmp_path):
    live = collected(tmp_path)
    assert ri.admit(live, version="2.8.10", sha=SHA, now=NOW + timedelta(days=1)) is live
    for changed in ({"sha": OTHER}, {"version": "2.9.0"}, {"now": NOW + timedelta(days=8)},
                    {"now": NOW - timedelta(days=1)}):
        with pytest.raises(ri.Refused):
            ri.admit(live, **{"version": "2.8.10", "sha": SHA, "now": NOW, **changed})


@pytest.mark.parametrize("target", ri.TARGETS)
def test_admission_refuses_a_missing_target_or_thin_evidence(tmp_path, target):
    live = collected(tmp_path)
    fewer = {**live, "targets": {k: v for k, v in live["targets"].items() if k != target}}
    thin = {**live, "targets": {**live["targets"],
                                target: {**live["targets"][target], "lifecycle": ["install"]}}}
    for bad in (fewer, thin, None, {}):
        with pytest.raises(ri.Refused):
            ri.admit(bad, version="2.8.10", sha=SHA, now=NOW)


def test_cli_leaves_the_previous_manifest_when_a_run_is_refused(tmp_path, capsys):
    out = tmp_path / "latest.json"
    good, bad = run_artifacts(tmp_path / "good"), run_artifacts(tmp_path / "bad", "2.8.11", OTHER)
    ri.package_path(bad, "debian-13", "2.8.11", OTHER).unlink()

    def collect(root, version, sha):
        return ri.main(["collect", "--artifacts", str(root), "--version", version, "--sha", sha,
                        "--run-url", RUN, "--out", str(out)])
    assert collect(good, "2.8.10", SHA) == 0
    before = out.read_bytes()
    assert collect(bad, "2.8.11", OTHER) == 1
    assert out.read_bytes() == before
    assert [path.name for path in tmp_path.glob(".installers-*")] == []
    assert ri.main(["admit", "--manifest", str(out), "--version", "2.8.10", "--sha", SHA]) == 0
    assert f"rolling-installers: PASS sha={SHA}" in capsys.readouterr().out
    assert ri.main(["admit", "--manifest", str(tmp_path / "absent"), "--version", "2.8.10",
                    "--sha", SHA]) == 1


def test_intermediate_success_preserves_newer_failed_attempt(tmp_path):
    live = collected(tmp_path / "live", "2.8.10")
    failed = ri.note_failure(live, version="2.8.12", sha=OTHER, run_url=RUN, now=NOW)
    intermediate = collected(tmp_path / "intermediate", "2.8.11")
    selected = ri.advance(failed, intermediate)
    assert selected["version"] == "2.8.11"
    assert selected["targets"] == intermediate["targets"]
    assert selected["last_attempt"] == failed["last_attempt"]
    assert intermediate["last_attempt"]["result"] == "qualified"  # candidate not mutated
    assert ri.advance(selected, intermediate) is selected
    recovered = collected(tmp_path / "recovered", "2.8.12", OTHER)
    assert ri.advance(selected, recovered) is recovered
    assert recovered["last_attempt"]["result"] == "qualified"


@pytest.mark.parametrize("field, value", [
    ("version", "2.8.11"), ("source_sha", OTHER),
    ("run_url", "https://github.com/gmanldn/smoothcast/actions/runs/2"),
    ("at", "2026-12-29T07:01:00Z"), ("run_url", None),
    ("run_url", "https://example.invalid/run"), ("result", []),
])
def test_qualified_attempt_must_describe_the_same_run(tmp_path, field, value):
    manifest = collected(tmp_path)
    bad = {**manifest, "last_attempt": {**manifest["last_attempt"], field: value}}
    with pytest.raises(ri.Refused):
        ri.admit(bad, version=manifest["version"], sha=SHA, now=NOW)


@pytest.mark.parametrize("version", ["2.8.9", "2.8.10"])
def test_failure_cannot_describe_a_live_or_older_version(tmp_path, version):
    manifest = collected(tmp_path)
    bad = {**manifest, "last_attempt": {**manifest["last_attempt"],
                                       "version": version, "result": "failed"}}
    with pytest.raises(ri.Refused, match="newer"):
        ri.validate(bad)


def test_newer_failure_is_valid_live_state_but_not_fresh_evidence(tmp_path):
    live = collected(tmp_path)
    failed = ri.note_failure(live, version="2.8.11", sha=OTHER, run_url=RUN, now=NOW)
    assert ri.validate(failed) is failed
    assert ri.admit(failed, version=live["version"], sha=SHA, now=NOW) is failed
    with pytest.raises(ri.Refused, match="newer than the live rolling"):
        ri.validate({**failed, "channel": ri.EVIDENCE})
    for current in (None, live):
        with pytest.raises(ri.Refused, match="own qualified attempt"):
            ri.advance(current, failed)
