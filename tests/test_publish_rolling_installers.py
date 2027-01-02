"""Rolling publication is off by default, atomic, and never touches other releases (#10361)."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

import pytest
import yaml

from scripts.ci import publish_rolling_installers as pub
from scripts.ci import rolling_installers as ri
from tests.test_rolling_installer_manifest import OTHER, RUN, SHA, run_artifacts

NOW = datetime(2026, 12, 29, 7, 0, tzinfo=timezone.utc)
REPO = "gmanldn/smoothcast"
WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/rolling-native-installers.yml"


class FakeGitHub:
    """One release in memory. ``fail`` names the call that breaks, once reached."""

    def __init__(self, **release):
        self.info = {"id": 7, "tag_name": pub.TAG, "prerelease": True, "draft": False,
                     "name": "Rolling unsigned test packages", "body": "Made by the owner.", **release}
        self.files, self.fail, self.calls, self.corrupt = {}, "", [], False

    def _call(self, name):
        self.calls.append(name)
        if self.fail == name:
            raise ri.Refused(f"{name} failed")

    def release(self):
        return dict(self.info)

    def assets(self, release_id):
        assert release_id == 7
        return [dict(item) for item in self.files.values()]

    def upload(self, path):
        self._call("upload")
        assert path.name not in self.files, "GitHub refuses a duplicate name"
        self.files[path.name] = {"id": len(self.calls) + 100, "name": path.name, "state": "uploaded",
                                 "size": path.stat().st_size,
                                 "digest": "sha256:" + ("0" * 64 if self.corrupt else ri.digest(path))}

    def delete_asset(self, asset_id):
        self._call("delete")
        self.files = {k: v for k, v in self.files.items() if v["id"] != asset_id}

    def set_body(self, release_id, text):
        self._call("set_body")
        self.info["body"] = text

    @property
    def live(self):
        return pub.parse_body(self.info["body"])


def run(tmp_path, version, sha=SHA):
    root = run_artifacts(tmp_path / f"{version}-{sha[:4]}", version, sha)
    return ri.collect(root, version=version, sha=sha, run_url=RUN, now=NOW), root


def publish(github, made):
    return pub.publish(github, *made, REPO)


@pytest.mark.parametrize("value", [None, "", "true", "1", "disabled", "ENABLED"])
def test_nothing_happens_unless_the_owner_switches_it_on(monkeypatch, capsys, value):
    monkeypatch.delenv(pub.SWITCH, raising=False)
    if value is not None:
        monkeypatch.setenv(pub.SWITCH, value)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("ran a command"))
    monkeypatch.setattr(pub, "GitHub", lambda *a: pytest.fail("contacted GitHub"))
    assert pub.main(["--result", "success"]) == 0
    assert "Publication is off" in capsys.readouterr().out


def test_workflow_publishes_only_behind_the_same_switch():
    config = yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert config["permissions"] == {"contents": "read"}
    job = config["jobs"]["publish"]
    assert f"vars.{pub.SWITCH} == 'enabled'" in job["if"]
    assert "github.ref == 'refs/heads/develop'" in job["if"]
    assert "||" not in job["if"]
    assert job["env"][pub.SWITCH] == "${{ vars.%s }}" % pub.SWITCH
    assert {name for name, item in config["jobs"].items() if "permissions" in item} == {"publish"}
    text = WORKFLOW.read_text(encoding="utf-8")
    for forbidden in ("gh release create", "git tag", "git push", "gh variable"):
        assert forbidden not in text


def test_first_publication_puts_every_package_and_a_readable_page_live(tmp_path):
    github, made = FakeGitHub(), run(tmp_path, "2.8.10")
    assert publish(github, made) == "published 2.8.10"
    assert github.live == made[0]
    assert set(github.files) == {entry["asset"] for entry in made[0]["targets"].values()}
    body = github.info["body"]
    assert "Unsigned test packages" in body and "not a stable SmoothCast release" in body
    for entry in made[0]["targets"].values():
        assert f"https://github.com/{REPO}/releases/download/{pub.TAG}/{entry['asset']}" in body
        assert entry["sha256"] in body


@pytest.mark.parametrize("fault", ["upload", "set_body", "corrupt"])
def test_any_failure_leaves_the_previous_version_live(tmp_path, fault):
    github, first = FakeGitHub(), run(tmp_path, "2.8.10")
    publish(github, first)
    body = github.info["body"]
    github.fail, github.corrupt = fault, fault == "corrupt"
    second = run(tmp_path, "2.8.11", OTHER)
    with pytest.raises(ri.Refused):
        publish(github, second)
    assert github.info["body"] == body
    assert {e["asset"] for e in first[0]["targets"].values()} <= set(github.files)


def test_the_next_run_finishes_an_interrupted_upload(tmp_path):
    github, made = FakeGitHub(), run(tmp_path, "2.8.10")
    name = made[0]["targets"]["debian-13"]["asset"]
    github.files[name] = {"id": 5, "name": name, "state": "starter", "size": 0, "digest": None}
    github.fail = "set_body"
    with pytest.raises(ri.Refused):
        publish(github, made)
    github.fail, github.calls = "", []
    assert publish(github, made) == "published 2.8.10"
    assert "upload" not in github.calls  # the identical packages are reused


def test_a_late_older_run_and_other_bytes_change_nothing(tmp_path):
    github = FakeGitHub()
    publish(github, run(tmp_path, "2.8.10"))
    before, files, github.calls = github.info["body"], dict(github.files), []
    assert publish(github, run(tmp_path, "2.8.9", OTHER)).startswith("kept 2.8.10")
    with pytest.raises(ri.Refused, match="already published"):
        publish(github, run(tmp_path, "2.8.10", OTHER))
    assert (github.info["body"], github.files, github.calls) == (before, files, [])


@pytest.mark.parametrize("release", [
    {"prerelease": False}, {"draft": True}, {"tag_name": "v2.9.0"}, {"name": "SmoothCast 2.9"}])
def test_only_the_owner_made_unsigned_prerelease_is_written(tmp_path, release):
    github = FakeGitHub(**release)
    with pytest.raises(ri.Refused, match="unsigned"):
        publish(github, run(tmp_path, "2.8.10"))
    assert github.calls == []


def test_a_damaged_live_manifest_is_not_overwritten(tmp_path):
    github = FakeGitHub(body=f"{pub.START}\n```json\n{{}}\n```\n{pub.END}")
    with pytest.raises(ri.Refused, match="damaged"):
        publish(github, run(tmp_path, "2.8.10"))
    assert github.calls == []


def test_a_failed_newer_build_is_shown_beside_the_last_good_packages(tmp_path):
    github = FakeGitHub()
    note = dict(version="2.8.12", sha=OTHER, run_url=RUN, repo=REPO, now=NOW)
    pub.record_failure(github, **note)
    assert github.calls == []  # nothing is live yet
    publish(github, run(tmp_path, "2.8.10"))
    pub.record_failure(github, **note)
    assert github.live["version"] == "2.8.10"
    assert "A newer build, 2.8.12, failed" in github.info["body"]


def test_only_old_versions_beyond_the_limit_are_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(pub, "KEEP_VERSIONS", 2)
    github = FakeGitHub()
    github.files["owner-notes.txt"] = {"id": 1, "name": "owner-notes.txt", "state": "uploaded",
                                       "size": 1, "digest": None}
    for patch in ("8", "9", "10"):
        publish(github, run(tmp_path, f"2.8.{patch}"))
    names = " ".join(github.files)
    assert "2.8.8" not in names and "owner-notes.txt" in names
    assert names.count("2.8.9") == names.count("2.8.10") == 4


def test_client_only_ever_names_the_rolling_release(tmp_path, monkeypatch):
    seen = []

    def fake(args, **kwargs):
        seen.append((args, kwargs.get("input")))
        return subprocess.CompletedProcess(args, 0, "{}", "")
    monkeypatch.setattr(subprocess, "run", fake)
    client = pub.GitHub(REPO)
    client.release()
    client.upload(tmp_path / "x.deb")
    client.set_body(7, "text")
    assert seen[0][0][-1] == f"repos/{REPO}/releases/tags/{pub.TAG}"
    assert seen[1][0][:4] == ["gh", "release", "upload", pub.TAG] and "--clobber" not in seen[1][0]
    assert json.loads(seen[2][1]) == {"body": "text"}  # never the tag, title or pre-release flag


def test_late_intermediate_publication_keeps_newer_failure_visible(tmp_path):
    github = FakeGitHub()
    publish(github, run(tmp_path, "2.8.10"))
    pub.record_failure(github, version="2.8.12", sha=OTHER, run_url=RUN, repo=REPO, now=NOW)
    failed = github.live["last_attempt"]
    intermediate = run(tmp_path, "2.8.11")
    assert publish(github, intermediate) == "published 2.8.11"
    assert github.live["version"] == "2.8.11"
    assert github.live["targets"] == intermediate[0]["targets"]
    assert github.live["last_attempt"] == failed
    assert "A newer build, 2.8.12, failed" in github.info["body"]
    assert publish(github, run(tmp_path, "2.8.12", OTHER)) == "published 2.8.12"
    assert github.live["last_attempt"]["result"] == "qualified"
    assert "A newer build" not in github.info["body"]


def test_publication_refuses_a_candidate_with_some_other_attempt(tmp_path):
    github, first = FakeGitHub(), run(tmp_path, "2.8.10")
    publish(github, first)
    manifest, root = run(tmp_path, "2.8.11")
    bad = ri.note_failure(manifest, version="2.8.12", sha=OTHER, run_url=RUN, now=NOW)
    before, files = github.info["body"], dict(github.files)
    github.calls.clear()
    with pytest.raises(ri.Refused, match="own qualified attempt"):
        publish(github, (bad, root))
    assert (github.info["body"], github.files, github.calls) == (before, files, [])
