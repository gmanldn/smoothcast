"""Pure, GTK-free qualification state and evidence integrity regressions."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci" / "release_qualification.py"
spec = importlib.util.spec_from_file_location("release_qualification", SCRIPT)
qualification = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qualification)
SHA = "a" * 40
OTHER_SHA = "b" * 40
DATE = "2026-11-19T10:00:00Z"
URL = "https://github.com/gmanldn/smoothcast/actions/runs/123"


def manifest():
    return {"schema_version": 1, "releases": {}}


def add_release(data):
    qualification.init_release(data, "1.2.3", SHA)
    return data["releases"]["1.2.3"]


def passing(check, *, commit=SHA):
    entry = {"status": "pass", "evidence": URL,
             "checked_at": DATE, "commit": commit}
    if qualification.CHECKS[check][3]:
        entry.update(device_model="Chromecast 3", notes="Play, seek and stop verified")
    return entry


def test_no_release_record_is_not_qualified():
    state = qualification.summary(manifest(), "1.2.3")
    assert state["ready"] is False
    assert state["pending_required"] > 0
    assert "NOT QUALIFIED" in qualification.markdown(state)
    assert "not recorded" in qualification.markdown(state)


def test_init_requires_explicit_revision_and_never_clobbers_evidence():
    data = manifest()
    add_release(data)
    assert data["releases"]["1.2.3"]["checks"] == {}
    with pytest.raises(qualification.QualificationError, match="already exists"):
        qualification.init_release(data, "1.2.3", OTHER_SHA)
    with pytest.raises(qualification.QualificationError, match="40-char"):
        qualification.init_release(data, "1.2.4", "short")


def test_all_required_passes_qualify_but_optional_devices_remain_pending():
    data = manifest()
    release = add_release(data)
    release["checks"] = {k: passing(k) for k, v in qualification.CHECKS.items() if v[2]}
    state = qualification.summary(data, "1.2.3")
    assert state["ready"] is True
    assert state["statuses"]["dlna-lg"] == "pending"
    assert "QUALIFIED (required gates)" in qualification.markdown(state)
    assert "PENDING" in qualification.markdown(state)


def test_old_evidence_never_qualifies_current_commit():
    data = manifest()
    release = add_release(data)
    release["checks"] = {k: passing(k) for k, v in qualification.CHECKS.items() if v[2]}
    release["checks"]["portable-python-310"]["commit"] = OTHER_SHA
    qualification.validate_entry("1.2.3", release)
    state = qualification.summary(data, "1.2.3")
    assert not state["ready"]
    assert state["statuses"]["portable-python-310"] == "stale"
    assert "stale commit" in qualification.markdown(state)


def test_failed_optional_device_and_unresolved_known_failure_block_release():
    data = manifest()
    release = add_release(data)
    release["checks"] = {k: passing(k) for k, v in qualification.CHECKS.items() if v[2]}
    failed = passing("dlna-lg")
    failed.update(status="fail", device_model="LG OLED", notes="Seek timed out")
    release["checks"]["dlna-lg"] = failed
    state = qualification.summary(data, "1.2.3")
    assert state["blocked"] and not state["ready"]
    release["checks"].pop("dlna-lg")
    release["known_failures"] = [{"summary": "Regression in cast resume", "status": "open",
                                  "issue": "https://github.com/gmanldn/smoothcast/issues/70"}]
    state = qualification.summary(data, "1.2.3")
    assert state["blocked"] and not state["ready"]
    assert "Regression in cast resume" in qualification.markdown(state)


@pytest.mark.parametrize("change,error", [
    (lambda e: e["checks"].update(typo={"status": "pending"}), "unknown check"),
    (lambda e: e["checks"].update({"setup-linux": {"status": "pass"}}), "dated HTTPS"),
    (lambda e: e["checks"].update({"setup-linux": {"status": "unsupported", "notes": "skip"}}), "mandatory"),
    (lambda e: e["checks"].update({"roku": {"status": "unsupported"}}), "requires a reason"),
    (lambda e: e["checks"].update({"cast-chromecast": passing("setup-linux")}), "device model"),
    (lambda e: e.update(known_failures=[{"summary": "Oops", "status": "open", "issue": "file:///etc/passwd"}]), "HTTPS issue"),
])
def test_invalid_evidence_is_rejected(change, error):
    data = manifest()
    entry = add_release(data)
    change(entry)
    with pytest.raises(qualification.QualificationError, match=error):
        qualification.validate_entry("1.2.3", entry)


def test_manifest_duplicate_keys_are_not_silently_accepted(tmp_path):
    path = tmp_path / "qualification.json"
    path.write_text('{"schema_version":1,"releases":{},"releases":{}}')
    with pytest.raises(qualification.QualificationError, match="Duplicate JSON key"):
        qualification.load_manifest(path)


def test_headless_cli_init_and_strict_roundtrip(tmp_path, capsys):
    path = tmp_path / "qualification.json"
    path.write_text(json.dumps(manifest()))
    args = ["--manifest", str(path), "--release", "1.2.3"]
    assert qualification.main(args + ["--init", "--sha", SHA]) == 0
    assert qualification.main(args + ["--strict"]) == 1
    assert not qualification.summary(qualification.load_manifest(path), "1.2.3")["ready"]
    assert qualification.main(args + ["--init", "--sha", SHA]) == 2
    assert "already exists" in capsys.readouterr().err


def test_canonical_version_is_read_without_importing_gtk(tmp_path):
    version = tmp_path / "version.py"
    version.write_text('MAJOR = 1\nMINOR = 2\nPATCH = 3\nimport gi\nraise RuntimeError("must not execute")\n')
    assert qualification.canonical_version(version) == "1.2.3"
    assert qualification.canonical_version() == qualification.canonical_version(
        SCRIPT.parents[2] / "src" / "version.py")


def test_documented_manifest_is_valid_and_current_release_report_is_honest():
    data = qualification.load_manifest(SCRIPT.parents[2] / "docs" / "release_qualification.json")
    state = qualification.summary(data, qualification.canonical_version())
    assert state["ready"] is False


def test_report_output_does_not_overwrite_manifest(tmp_path, capsys):
    path = tmp_path / "data.json"
    original = json.dumps(manifest())
    path.write_text(original)
    assert qualification.main(["--manifest", str(path), "--release", "1.2.3", "--output", str(path)]) == 2
    assert path.read_text() == original
    assert "must not overwrite" in capsys.readouterr().err


def _all_gates(*, journeys=None):
    data = manifest()
    release = add_release(data)
    release["checks"] = {k: passing(k) for k, v in qualification.CHECKS.items() if v[2]}
    if journeys is not None:
        release["checks"]["browser-journeys"] = journeys
    return data


def _journeys_pass(commit=SHA, notes=None):
    return {"status": "pass", "evidence": URL, "checked_at": DATE, "commit": commit,
            "notes": notes if notes is not None else
            f"major-browser-smoke: PASS sha={commit} version=v1.2.3: 40 of 40 journeys passed"}


def test_browser_journeys_are_optional_unless_the_release_raises_major():
    state = qualification.summary(_all_gates(), "1.2.3", major_transition=False)
    assert state["ready"] is True and state["required"]["browser-journeys"] is False


def test_a_major_release_needs_a_clean_browser_journey_pass_for_its_commit():
    blocked = qualification.summary(_all_gates(), "1.2.3", major_transition=True)
    assert blocked["ready"] is False and blocked["pending_required"] == 1
    assert "| Web | Real-browser journeys (major_browser_smoke.py) | Yes | PENDING |" in \
        qualification.markdown(blocked)
    stale = qualification.summary(_all_gates(journeys=_journeys_pass(commit=OTHER_SHA)), "1.2.3",
                                  major_transition=True)
    assert stale["ready"] is False and stale["statuses"]["browser-journeys"] == "stale"
    ready = qualification.summary(_all_gates(journeys=_journeys_pass()), "1.2.3", major_transition=True)
    assert ready["ready"] is True


@pytest.mark.parametrize("notes", [
    "", "journeys looked fine",
    f"major-browser-smoke: UNQUALIFIED sha={SHA} version=v1.2.3: 40 of 40 journeys passed",
    f"major-browser-smoke: PASS sha={OTHER_SHA} version=v1.2.3",
])
def test_browser_journey_pass_must_quote_the_runners_clean_pass_line(notes):
    with pytest.raises(qualification.QualificationError, match="major-browser-smoke: PASS"):
        qualification.summary(_all_gates(journeys=_journeys_pass(notes=notes)), "1.2.3",
                              major_transition=True)


def test_major_transition_compares_against_main_and_fails_safe(monkeypatch):
    class Done:
        stdout = "MAJOR = 2\nMINOR = 5\nPATCH = 1\n"

    monkeypatch.setattr(qualification.subprocess, "run", lambda *a, **k: Done())
    assert qualification.major_transition("3.0.7") is True
    assert qualification.major_transition("2.6.0") is False

    def boom(*a, **k):
        raise OSError("no git")

    monkeypatch.setattr(qualification.subprocess, "run", boom)
    assert qualification.major_transition("2.6.0") is True


def _strict_27_record():
    data = manifest()
    qualification.init_release(data, "2.7.0", SHA)
    entry = data["releases"]["2.7.0"]
    entry["checks"] = {key: passing(key) for key in qualification.CHECKS
                       if qualification.is_required(key, False, "2.7.0")
                       and key != "browser-journeys"}
    entry["checks"]["browser-journeys"] = _journeys_pass(
        notes=f"major-browser-smoke: PASS sha={SHA} version=v2.7.0: 40 of 40 journeys passed")
    return data, entry


@pytest.mark.parametrize("gate", sorted(qualification.STRICT_27 - {"regression-macos"}))
def test_27_each_automated_gate_is_required_and_missing_or_stale_blocks(gate):
    data, entry = _strict_27_record()
    assert qualification.summary(data, "2.7.0")["ready"]
    evidence = entry["checks"].pop(gate)
    missing = qualification.summary(data, "2.7.0")
    assert missing["required"][gate] and not missing["ready"]
    evidence["commit"] = OTHER_SHA
    if gate == "browser-journeys":
        evidence["notes"] = f"major-browser-smoke: PASS sha={OTHER_SHA} version=v2.7.0: 40 of 40 journeys passed"
    entry["checks"][gate] = evidence
    stale = qualification.summary(data, "2.7.0")
    assert stale["statuses"][gate] == "stale" and not stale["ready"]


@pytest.mark.parametrize("gate", sorted(qualification.STRICT_27 - {"regression-macos"}))
def test_27_required_automated_gate_cannot_be_unsupported(gate):
    data, entry = _strict_27_record()
    entry["checks"][gate] = {"status": "unsupported", "notes": "not run"}
    with pytest.raises(qualification.QualificationError, match="mandatory"):
        qualification.summary(data, "2.7.0")


def test_27_missing_physical_hardware_is_not_a_release_blocker_but_known_failure_is():
    data, entry = _strict_27_record()
    state = qualification.summary(data, "2.7.0")
    assert state["ready"] and not state["required"]["cast-chromecast"]
    assert state["statuses"]["cast-chromecast"] == "pending"
    assert "Missing physical hardware evidence is not a release blocker" in qualification.markdown(state)
    entry["checks"]["cast-chromecast"] = dict(passing("cast-chromecast"), status="fail")
    assert not qualification.summary(data, "2.7.0")["ready"]


def test_27_policy_applies_to_27_patches_not_historical_release_records():
    assert qualification.is_required("browser-journeys", False, "2.7.1")
    assert not qualification.is_required("cast-chromecast", False, "2.7.1")
    assert not qualification.is_required("regression-linux", False, "2.6.999")
    assert qualification.is_required("cast-chromecast", False, "2.6.999")



def test_270_native_macos_deferred_status_not_claimed_pass_and_271_stays_advisory():
    data, entry = _strict_27_record()
    state = qualification.summary(data, "2.7.0")
    assert state["ready"] and not state["required"]["regression-macos"]
    assert state["statuses"]["regression-macos"] == "pending"
    entry["checks"]["regression-macos"] = dict(passing("regression-macos"), status="fail")
    state = qualification.summary(data, "2.7.0")
    assert state["ready"] and state["statuses"]["regression-macos"] == "fail"
    assert "native macOS qualification is advisory" in qualification.markdown(state)
    assert not qualification.is_required("regression-macos", False, "2.7.1")
    assert not qualification.is_required("regression-macos", True, "2.8.0")
    assert qualification.is_required("regression-linux", False, "2.7.1")
    assert qualification.is_required("regression-windows", False, "2.7.1")
    assert qualification.is_required("setup-macos", False, "2.7.0")
    assert qualification.is_required("wheel-macos", False, "2.7.0")


INSTALLERS = ("installer-windows-x64", "installer-debian-13",
              "installer-ubuntu-26.04", "installer-ubuntu-24.04")


def installer_release(release="2.9.0"):
    line = f"rolling-installers: PASS sha={SHA}"
    return {release: {"commit": SHA, "known_failures": [], "checks": {
        key: {**passing(key), **({"notes": line} if key in INSTALLERS else {})}
        for key in qualification.CHECKS if qualification.is_required(key, False, release)}}}


def test_all_four_installers_are_required_from_29():
    for key in INSTALLERS:
        assert not qualification.is_required(key, False, "2.8.9999")
        for release in ("2.9.0", "2.10.0", "3.0.0"):
            assert qualification.is_required(key, False, release)
    ready = qualification.summary({"releases": installer_release()}, "2.9.0")
    assert ready["ready"] is True


@pytest.mark.parametrize("key", INSTALLERS)
def test_a_missing_stale_failed_or_unproven_installer_blocks_29(key):
    def ready(change):
        releases = installer_release()
        checks = releases["2.9.0"]["checks"]
        checks[key] = {**checks[key], **change} if change else {}
        if not change:
            del checks[key]
        return qualification.summary({"releases": releases}, "2.9.0")["ready"]
    other = "b" * 40
    assert ready(None) is False
    assert ready({"status": "fail"}) is False
    assert ready({"commit": other, "notes": f"rolling-installers: PASS sha={other}"}) is False
    for unproven in ({"notes": ""}, {"status": "unsupported", "notes": "no machine"}):
        with pytest.raises(qualification.QualificationError):
            ready(unproven)
