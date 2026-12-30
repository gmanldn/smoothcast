"""The hosted check of a package's link worker: order, evidence and honest failure (#9905)."""
import json
from pathlib import Path
import subprocess

import pytest
import yaml

from scripts.ci import deb_link_worker as worker

ROOT = Path(__file__).resolve().parents[1]
GOOD = {"isolation_verified": True, "isolation_checks": {"loopback_denied": "pass", "peer_namespace_distinct": "pass"},
        "engines_via_launcher": dict.fromkeys(("aria2c", "curl", "ffprobe"), "executable"),
        "setup_launcher": "/home/x/link-sandbox"}


def fake(tmp_path, *, qualified=GOOD, repair="install aria2"):
    calls, state = [], {"recommends": True}

    def run(args, env=None):
        calls.append(args)
        out, code = "", 0
        if "apt-get" in args and "install" in args:
            state["recommends"] = "--no-install-recommends" not in args
        elif args[0] == "dpkg-deb":
            out = "aria2, python3 (>= 3.10)\n"
        elif args[0] == "dpkg-query":
            out = "install ok installed" if state["recommends"] else "unknown ok not-installed"
        elif args[0] == worker.APP:
            out = json.dumps(qualified if state["recommends"] else {"repair": repair})
            code = 0 if state["recommends"] else 1
        elif args[0] == "sh":
            out = "tone.wav 1.000000"
        return subprocess.CompletedProcess(args, code, out, "")
    (tmp_path / "work").mkdir()
    check = worker.LinkWorker(tmp_path / "x.deb", tmp_path / "work", run=run)
    check.files_are_root_owned = lambda: None
    return check, calls


def test_a_good_package_passes_every_step(tmp_path):
    check, calls = fake(tmp_path)
    report = check.execute()
    assert report["ok"], report["details"]
    assert tuple(report["steps"]) == worker.STEPS
    installs = [call for call in calls if "apt-get" in call and "install" in call]
    assert ["--no-install-recommends" in call for call in installs] == [False, True]


@pytest.mark.parametrize("change, detail", [
    ({"isolation_verified": False, "isolation_detail": "launcher did not run the probe"}, "launcher did not run"),
    ({"isolation_checks": {"loopback_denied": "pass", "peer_namespace_distinct": "FAIL"}}, "peer_namespace_distinct"),
    ({"engines_via_launcher": {"aria2c": "launcher_refused", "curl": "executable", "ffprobe": "executable"}}, "aria2c"),
    ({"isolation_checks": {"loopback_denied": "pass"}}, "without the peer checks"),
])
def test_anything_less_than_a_full_qualification_fails_and_is_recorded(tmp_path, change, detail):
    check, _ = fake(tmp_path, qualified={**GOOD, **change})
    report = check.execute()
    assert not report["ok"] and report["steps"]["peer_worker_qualified"] == "fail"
    assert detail in report["details"]["peer_worker_qualified"]
    assert report["steps"]["recommends_by_default"] == "pass"  # earlier evidence is kept


def test_being_told_to_reinstall_fails(tmp_path):
    check, _ = fake(tmp_path, repair="a file is missing; reinstall SmoothCast")
    assert check.execute()["steps"]["without_recommends"] == "fail"


@pytest.mark.parametrize("name", ["debian", "ubuntu"])
def test_every_deb_lane_checks_the_worker_without_softening_a_failure(name):
    text = (ROOT / f".github/workflows/{name}-test-deb.yml").read_text(encoding="utf-8")
    job = yaml.safe_load(text)["jobs"]["link-worker"]
    assert job["needs"] == name and "continue-on-error" not in json.dumps(job)
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    assert "deb_link_worker.py" in commands and "|| true" not in commands
    # Ubuntu users have Ubuntu's own restriction, so that lane must keep it.
    assert ("apparmor_restrict" in commands) is (name == "debian")


def test_the_fixture_torrent_names_no_tracker_or_seed():
    data = worker.fixture_torrent("a.wav", b"x")
    assert data.startswith(b"d4:infod6:lengthi1e4:name5:a.wav") and data.endswith(b"7:privatei1eee")
    assert b"announce" not in data and b"url-list" not in data


def test_missing_recommends_fail_but_later_steps_still_report(tmp_path):
    check, calls = fake(tmp_path)
    real = check.installed
    check.installed = lambda name: name != "aria2" and real(name)
    report = check.execute()
    assert report["steps"]["recommends_by_default"] == "fail" and "aria2" in report["details"]["recommends_by_default"]
    assert any(call[-2:] == ["-y", "aria2"] for call in calls) and "apt" in report["refusals"]
    assert report["steps"]["peer_worker_qualified"] == "pass" and not report["ok"]
