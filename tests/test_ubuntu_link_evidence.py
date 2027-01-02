"""Candidate evidence must distinguish working Ubuntu torrents from a known refusal."""
import json
from pathlib import Path

import pytest
import yaml

from scripts.ci import ubuntu_link_evidence as gate
from scripts.ci.rolling_installers import Refused
from tests.test_swarm_cases import proved

SHA, DIGEST = "a" * 40, "b" * 64


def receipt(target):
    def setup(engines):
        return {"exit": 0, "isolation_verified": True,
                "isolation_checks": {"loopback_denied": "pass", "peer_namespace_distinct": "pass"},
                "engines_via_launcher": dict.fromkeys(engines, "executable")}

    return {"schema": "smoothcast-deb-link-worker/1", "target": target, "commit": SHA,
            "sha256": DIGEST, "ok": True, "kernel": {gate.LIMIT: "1"},
            "steps": dict.fromkeys(gate.REQUIRED_STEPS, "pass"),
            "link_check": {mode: setup(engines) for mode, engines in gate.ENGINES.items()},
            "swarm": {"expected_sha256": DIGEST, "actual_sha256": DIGEST,
                      "queue_ready": True, "peer_payload_bytes": 4096},
            "unattended": {"downloads": [{"expected_sha256": DIGEST, "actual_sha256": DIGEST, "queue_ready": True,
                                          "peer_payload_bytes": 9}] * 2},
            "swarm_cases": {case: proved(case) for case in gate.CASES}}


@pytest.mark.parametrize("target", gate.TARGETS)
def test_positive_qualification_bound_to_package(target):
    assert gate.require_target(receipt(target), target, SHA, DIGEST) is None


def test_the_packages_ytdlp_is_required_wherever_its_launcher_needs_no_helper():
    """Retain the original policy check, now both Ubuntu launchers qualify yt-dlp."""
    modes = ("--setup-http", "--setup-peer")
    assert set(gate.ENGINES) == set(modes)
    assert all("yt-dlp" in gate.ENGINES[mode] for mode in modes)
    # The original no-helper case must still fail without positive engine evidence.
    report = receipt("ubuntu-26.04")
    del report["link_check"]["--setup-http"]["engines_via_launcher"]["yt-dlp"]
    with pytest.raises(Refused, match="engine missing"):
        gate.require_target(report, "ubuntu-26.04", SHA, DIGEST)


@pytest.mark.parametrize("target", gate.TARGETS)
@pytest.mark.parametrize("mode", ["--setup-http", "--setup-peer"])
def test_the_packages_ytdlp_is_required_through_every_launcher(target, mode):
    report = receipt(target)
    del report["link_check"][mode]["engines_via_launcher"]["yt-dlp"]
    with pytest.raises(Refused, match="engine missing"):
        gate.require_target(report, target, SHA, DIGEST)


@pytest.mark.parametrize("target", gate.TARGETS)
@pytest.mark.parametrize("change", [
    {"steps": {"peer_worker_refused_by_ubuntu": "pass"}},
    {"commit": "c" * 40}, {"sha256": "c" * 64}, {"target": "debian-13"},
    {"kernel": {gate.LIMIT: "0"}}, {"ok": False}, {"ok": 1},
    {"link_check": {}}, {"swarm": {}}, {"unattended": {}}, {"unattended": {"downloads": []}},
])
def test_missing_or_wrong_evidence_refused(target, change):
    with pytest.raises(Refused):
        gate.require_target({**receipt(target), **change}, target, SHA, DIGEST)


@pytest.mark.parametrize("field,value", [
    ("expected_sha256", "c" * 64), ("actual_sha256", ""),
    ("queue_ready", False), ("peer_payload_bytes", 0), ("peer_payload_bytes", True),
])
def test_swarm_requires_verified_peer_bytes_and_queue_completion(field, value):
    report = receipt(gate.TARGETS[0])
    report["swarm"][field] = value
    with pytest.raises(Refused):
        gate.require_target(report, gate.TARGETS[0], SHA, DIGEST)


def without(source, key):
    return {name: value for name, value in source.items() if name != key}


@pytest.mark.parametrize("target", gate.TARGETS)
def test_a_receipt_from_before_the_interrupted_downloads_is_refused(target):
    old = without(receipt(target), "swarm_cases")
    with pytest.raises(Refused, match="interrupted download, cancel"):
        gate.require_target(old, target, SHA, DIGEST)
    old["steps"] = {name: value for name, value in old["steps"].items()
                    if name not in {f"swarm_{case}" for case in gate.CASES}}
    with pytest.raises(Refused):
        gate.require_target(old, target, SHA, DIGEST)


@pytest.mark.parametrize("case", gate.CASES)
def test_every_interrupted_download_is_required_by_step_and_by_facts(case):
    good = receipt(gate.TARGETS[0])
    for steps in (without(good["steps"], f"swarm_{case}"),
                  *({**good["steps"], f"swarm_{case}": said} for said in ("fail", "skipped", "refused", None))):
        with pytest.raises(Refused):
            gate.require_target({**good, "steps": steps}, gate.TARGETS[0], SHA, DIGEST)
    facts = good["swarm_cases"]
    for cases in (without(facts, case), {**facts, case: "skipped"}, {**facts, case: {}},
                  {**facts, case: {**facts[case], "processes_left": ["aria2c 7"]}}):
        with pytest.raises(Refused, match=f"interrupted download, {case}: wrong"):
            gate.require_target({**good, "swarm_cases": cases}, gate.TARGETS[0], SHA, DIGEST)


@pytest.mark.parametrize("field,value", [
    ("exit", 1), ("exit", False), ("isolation_verified", False),
    ("isolation_checks", {"loopback_denied": "pass"}),
    ("engines_via_launcher", {"aria2c": "launcher_refused", "curl": "executable", "ffprobe": "executable"}),
])
def test_peer_setup_cannot_be_a_refusal(field, value):
    report = receipt(gate.TARGETS[0])
    report["link_check"]["--setup-peer"][field] = value
    with pytest.raises(Refused):
        gate.require_target(report, gate.TARGETS[0], SHA, DIGEST)


def test_requires_both_exact_artifact_reports(tmp_path):
    manifest = {"source_sha": SHA, "targets": {t: {"sha256": DIGEST} for t in gate.TARGETS}}
    for target in gate.TARGETS:
        folder = tmp_path / f"link-worker-{target}-{SHA}"
        folder.mkdir()
        (folder / "deb-link-worker.json").write_text(json.dumps(receipt(target)), encoding="utf-8")
    gate.require_all(tmp_path, manifest)
    (tmp_path / f"link-worker-{gate.TARGETS[1]}-{SHA}" / "deb-link-worker.json").unlink()
    with pytest.raises(Refused):
        gate.require_all(tmp_path, manifest)


def test_candidate_workflow_checks_before_uploading_manifest():
    root = Path(__file__).resolve().parents[1]
    workflow = yaml.load((root / ".github/workflows/native-installer-candidate.yml").read_text(
        encoding="utf-8"), Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["qualify"]["steps"]
    download = next(step for step in steps if "actions/download-artifact@" in step.get("uses", ""))
    assert "link-worker-ubuntu-*" in download["with"]["pattern"]
    gate_at = next(i for i, step in enumerate(steps) if "scripts.ci.ubuntu_link_evidence" in step.get("run", ""))
    upload_at = next(i for i, step in enumerate(steps) if "actions/upload-artifact@" in step.get("uses", ""))
    assert gate_at < upload_at
    assert not {"if", "continue-on-error"} & steps[gate_at].keys()


YTDLP_ONLY = {"tools": {"aria2c": "executable", "curl": "executable", "ffprobe": "executable", "yt-dlp": "missing"},
              "qualification_saved": True}


@pytest.mark.parametrize("target", gate.TARGETS)
def test_candidate_gate_accepts_search_setup_missing_only_ytdlp(target):
    """That was accepted while the packages left yt-dlp out (#10659). They carry it now (#10696)."""
    report = receipt(target)
    report["link_check"]["--setup-http"].update(YTDLP_ONLY, exit=1)
    with pytest.raises(Refused):
        gate.require_target(report, target, SHA, DIGEST)
    report["link_check"]["--setup-http"].update(exit=0)
    report["link_check"]["--setup-peer"].update(YTDLP_ONLY, exit=1)
    with pytest.raises(Refused):
        gate.require_target(report, target, SHA, DIGEST)


@pytest.mark.parametrize("change", [{"exit": 7}, {"exit": True}, *[
    {"tools": {**YTDLP_ONLY["tools"], "curl": "missing"}}, {"tools": {**YTDLP_ONLY["tools"], "yt-dlp": "probe_failed"}},
    {"tools": {"yt-dlp": "missing"}}, {"tools": None}, {"qualification_saved": False}, {"isolation_verified": False}]])
def test_candidate_gate_excuses_no_other_search_failure(change):
    report = receipt(gate.TARGETS[0])
    report["link_check"]["--setup-http"].update({**YTDLP_ONLY, "exit": 1, **change})
    with pytest.raises(Refused):
        gate.require_target(report, gate.TARGETS[0], SHA, DIGEST)
