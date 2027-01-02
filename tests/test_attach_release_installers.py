"""The draft release carries the tested DEBs, all of its files, and nothing else (#10361)."""
from datetime import datetime, timedelta, timezone
import hashlib
import itertools
from pathlib import Path
import subprocess

import pytest
import yaml

from scripts.ci import attach_release_installers as attach
from scripts.ci import release_artifacts
from scripts.ci import rolling_installers as ri
from tests.test_rolling_installer_manifest import OTHER, SHA, run_artifacts, write
from tests.test_ubuntu_link_evidence import receipt

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
NOW = datetime(2026, 12, 29, 7, 0, tzinfo=timezone.utc)
VERSION, TAG = "2.9.0", "v2.9.0"
RUN_URL = "https://github.com/gmanldn/smoothcast/actions/runs/42"


def installer_run(sha=SHA, **changes):
    return {"id": 42, "display_title": f"Native installers for {sha}", "event": "workflow_dispatch",
            "path": ".github/workflows/native-installer-candidate.yml", "head_branch": "develop",
            "run_attempt": 1, "status": "completed", "conclusion": "success", "html_url": RUN_URL,
            **changes}


class FakeGitHub:
    """One hosted installer run and one draft release, in memory."""

    def __init__(self, artifacts):
        self.artifacts, self.rows, self.calls = artifacts, [installer_run()], []
        self.ids = itertools.count(100)
        self.release = {"id": 7, "tag_name": TAG, "draft": True, "body": "Unsigned.", "assets": [
            self.asset(name, 5, "sha256:" + "1" * 64)
            for name in ("SHA256SUMS", "smoothcast-2.9.0.tar.gz", "smoothcast-2.9.0-py3-none-any.whl")]}
        self.fail_after, self.corrupt = None, False

    def asset(self, name, size, digest, state="uploaded"):
        return {"id": next(self.ids), "name": name, "size": size, "digest": digest,
                "state": state}

    def runs(self):
        return self.rows

    def download(self, run_id, name, folder):
        assert run_id == 42
        if not (self.artifacts / name).is_dir():
            raise ri.Refused("no valid artifacts found to download")
        folder.mkdir()
        for path in (self.artifacts / name).iterdir():
            (folder / path.name).write_bytes(path.read_bytes())

    def releases(self):
        other = {"id": 6, "tag_name": "v2.8.0", "draft": False, "body": "", "assets": []}
        return [other, *([self.release] if self.release else [])]

    def upload(self, tag, path):
        assert tag == TAG and path.name not in {row["name"] for row in self.release["assets"]}
        if self.fail_after is not None and len(self.calls) >= self.fail_after:
            raise ri.Refused("upload failed")
        self.calls.append(path.name)
        digest = "0" * 64 if self.corrupt else ri.digest(path)
        self.release["assets"].append(self.asset(path.name, path.stat().st_size, f"sha256:{digest}"))

    def delete_asset(self, asset_id):
        self.release["assets"] = [r for r in self.release["assets"] if r["id"] != asset_id]


def described(package):
    """What dpkg-deb would report for a fixture package, whose bytes name its origin."""
    target, version, sha = package.read_bytes().decode().split()
    return {"Package": "smoothcast", "Version": version, "Architecture": "amd64",
            "Source-Sha": sha, "Build-Target": target}


@pytest.fixture
def github(tmp_path):
    root = run_artifacts(tmp_path / "run", VERSION)
    write(root / f"installer-evidence-{SHA}" / "installer-evidence.json",
          ri.collect(root, version=VERSION, sha=SHA, run_url=RUN_URL, now=NOW, channel=ri.EVIDENCE))
    for target in ("ubuntu-24.04", "ubuntu-26.04"):
        digest = ri.digest(ri.package_path(root, target, VERSION, SHA))
        write(root / f"link-worker-{target}-{SHA}" / "deb-link-worker.json",
              {**receipt(target), "commit": SHA, "sha256": digest})
    return FakeGitHub(root)


def fetch(github, tmp_path, **changes):
    options = {"tag": TAG, "sha": SHA, "out": tmp_path / "native", "now": NOW, "fields": described,
               **changes}
    return attach.fetch_debs(github, **options)


@pytest.fixture
def files(github, tmp_path):
    """Everything the workflow has ready when it starts uploading."""
    ready = fetch(github, tmp_path)
    for name in ("SmoothCast-2.9.0-x64.msi", *attach.ARCHIVES):
        package = tmp_path / "native" / name
        package.write_bytes(package.name.encode())
        checksum = package.with_name(f"{name}.sha256")
        checksum.write_text(f"{ri.digest(package)}  {name}\n", encoding="ascii")
        ready.extend((package, checksum))
    return ready


def test_three_debs_get_names_and_checksum_files_that_state_their_target(github, tmp_path):
    names = [path.name for path in fetch(github, tmp_path)]
    debs = [f"smoothcast_2.9.0_{target}_amd64.deb"
            for target in ("debian-13", "ubuntu-26.04", "ubuntu-24.04")]
    assert sorted(names) == sorted([*debs, *(f"{name}.sha256" for name in debs)])
    for name in debs:
        package = tmp_path / "native" / name
        assert name.split("_")[2].encode() in package.read_bytes()
        digest = hashlib.sha256(package.read_bytes()).hexdigest()
        assert package.with_name(f"{name}.sha256").read_text() == f"{digest}  {name}\n"


@pytest.mark.parametrize("change", [
    {"conclusion": "failure"}, {"status": "in_progress", "conclusion": None}, {"run_attempt": 2},
    {"head_branch": "main"}, {"event": "push"}, {"path": ".github/workflows/other.yml"}])
def test_only_a_first_green_develop_dispatch_counts(github, tmp_path, change):
    github.rows = [installer_run(**change)]
    with pytest.raises(ri.Refused, match="does not count.*native-installer-candidate.yml"):
        fetch(github, tmp_path)
    assert not (tmp_path / "native").exists()


def test_a_newer_failed_run_is_not_outvoted_and_another_commit_is_not_used(github):
    newer = installer_run(id=43, conclusion="failure")
    with pytest.raises(ri.Refused, match="run 43 does not count"):
        attach.tested_run([installer_run(), newer], SHA)
    with pytest.raises(ri.Refused, match="no installer run has tested"):
        attach.tested_run([installer_run(OTHER)], SHA)


@pytest.mark.parametrize("name", [f"installer-evidence-{SHA}", *(
    ri.artifact_dir(target, SHA) for target in ri.DEB_TARGETS)])
def test_one_expired_artifact_refuses_all_three(github, tmp_path, name):
    (github.artifacts / name).rename(github.artifacts / "expired")
    with pytest.raises(ri.Refused, match="no valid artifacts"):
        fetch(github, tmp_path)
    assert not (tmp_path / "native").exists()


@pytest.mark.parametrize("target", ri.DEB_TARGETS)
def test_altered_bytes_are_refused_even_with_a_matching_checksum_file(github, tmp_path, target):
    package = ri.package_path(github.artifacts, target, VERSION, SHA)
    package.write_bytes(b"other bytes")
    with pytest.raises(ri.Refused, match="checksum"):
        fetch(github, tmp_path)
    digest = ri.digest(package)
    package.with_name(f"{package.name}.sha256").write_text(f"{digest}  {package.name}\n")
    with pytest.raises(ri.Refused, match="sha256"):
        fetch(github, tmp_path)
    report = ri.load(package.parent / "deb-lifecycle.json")
    write(package.parent / "deb-lifecycle.json", {**report, "sha256": digest})
    with pytest.raises(ri.Refused, match="not the one the installer run tested"):
        fetch(github, tmp_path)


def test_evidence_must_be_for_this_run_version_and_package_metadata(github, tmp_path):
    github.rows = [installer_run(html_url=RUN_URL + "0")]
    with pytest.raises(ri.Refused, match="another run"):
        fetch(github, tmp_path)
    github.rows = [installer_run()]
    with pytest.raises(ri.Refused, match="not the candidate 2.9.1"):
        fetch(github, tmp_path, tag="v2.9.1")
    with pytest.raises(ri.Refused, match="describes itself"):
        fetch(github, tmp_path, fields=lambda p: {**described(p), "Build-Target": "ubuntu-24.04"})


def test_evidence_is_accepted_for_as_long_as_the_packages_are_kept(github, tmp_path):
    assert len(fetch(github, tmp_path, now=NOW + timedelta(days=29))) == 6
    with pytest.raises(ri.Refused, match="not current"):
        fetch(github, tmp_path, now=NOW + timedelta(days=31))
    for name in ("debian-test-deb.yml", "ubuntu-test-deb.yml"):
        assert f"retention-days: {attach.MAX_AGE.days}" in (WORKFLOWS / name).read_text("utf-8")


def test_upload_completes_the_draft_and_repeating_it_changes_nothing(github, files):
    with pytest.raises(ri.Refused, match="missing: SmoothCast-2.9.0-x64.msi"):
        attach.check(github, TAG)
    attach.upload(github, tag=TAG, files=files)
    assert attach.check(github, TAG) == sorted(row["name"] for row in github.release["assets"])
    assert len(attach.expected_files(VERSION)) == 19
    before = list(github.calls)
    attach.upload(github, tag=TAG, files=files)
    assert github.calls == before


def test_an_interrupted_upload_can_be_finished(github, files):
    github.fail_after = 3
    with pytest.raises(ri.Refused, match="upload failed"):
        attach.upload(github, tag=TAG, files=files)
    github.fail_after = None
    github.release["assets"].append(github.asset(files[-1].name, 1, None, state="starter"))
    attach.upload(github, tag=TAG, files=files)
    assert len(github.release["assets"]) == 19


def test_nothing_is_uploaded_to_a_published_absent_ambiguous_or_conflicting_release(github, files):
    draft = github.release
    for release, reason in (({**draft, "draft": False}, "already published"), (None, "found 0"),
                            ({**draft, "tag_name": "v2.8.0"}, "found 0")):
        github.release = release
        with pytest.raises(ri.Refused, match=reason):
            attach.upload(github, tag=TAG, files=files)
    two = FakeGitHub(github.artifacts)
    two.releases = lambda: [draft, draft]
    with pytest.raises(ri.Refused, match="found 2"):
        attach.upload(two, tag=TAG, files=files)
    github.release = draft
    draft["assets"].append(github.asset(files[-1].name, 1, "sha256:" + "2" * 64))
    with pytest.raises(ri.Refused, match="other bytes"):
        attach.upload(github, tag=TAG, files=files)
    draft["assets"].pop()
    with pytest.raises(ri.Refused, match="differ from the expected set"):
        attach.upload(github, tag=TAG, files=files[1:])
    assert github.calls == []


def test_upload_reads_back_what_github_stored(github, files):
    github.corrupt = True
    with pytest.raises(ri.Refused, match="incomplete or altered"):
        attach.upload(github, tag=TAG, files=files)


def test_check_needs_the_python_files_and_the_unsigned_statement(github, files):
    attach.upload(github, tag=TAG, files=files)
    github.release["body"] = "SmoothCast 2.9"
    with pytest.raises(ri.Refused, match="unsigned"):
        attach.check(github, TAG)
    github.release["assets"] = [r for r in github.release["assets"] if r["name"] != "SHA256SUMS"]
    with pytest.raises(ri.Refused, match="missing: SHA256SUMS"):
        attach.check(github, TAG)


@pytest.mark.parametrize("tag", ["2.9.0", "v2.9", "v2.9.0-rc1", "--upload-pack=x", ""])
def test_a_malformed_tag_is_refused_before_git_runs(tag):
    with pytest.raises(ri.Refused):
        attach.tagged_commit(tag, read=lambda *a: pytest.fail("ran git"))


def test_the_tagged_commit_must_already_be_on_main(tmp_path, monkeypatch, capsys):
    def git(folder, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                              cwd=folder, check=True, capture_output=True, text=True).stdout.strip()

    origin, clone = tmp_path / "origin", tmp_path / "clone"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    git(origin, "commit", "-q", "--allow-empty", "-m", "base")
    git(origin, "checkout", "-q", "-b", "candidate")
    git(origin, "commit", "-q", "--allow-empty", "-m", "release")
    git(origin, "tag", "-a", TAG, "-m", "release")
    tagged = git(origin, "rev-parse", "HEAD")
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    monkeypatch.chdir(clone)
    assert attach.main(["source", "--tag", TAG]) == 1
    assert "main does not contain v2.9.0" in capsys.readouterr().err
    git(origin, "checkout", "-q", "main")
    git(origin, "merge", "-q", "--no-ff", "-m", "release", "candidate")
    assert attach.main(["source", "--tag", TAG]) == 0
    assert capsys.readouterr().out == f"sha={tagged}\n"  # the commit, not the tag object
    assert attach.main(["source", "--tag", "v2.9.1"]) == 1


def test_workflow_requires_main_first_and_can_be_retried_for_an_existing_tag():
    config = yaml.load((WORKFLOWS / "package-release.yml").read_text("utf-8"), Loader=yaml.BaseLoader)
    assert config["on"]["push"] == {"tags": ["v*"]}
    assert config["on"]["workflow_dispatch"]["inputs"]["tag"]["required"] == "true"
    assert config["env"]["TAG"] == "${{ inputs.tag || github.ref_name }}"
    assert config["permissions"] == {"contents": "read"}
    jobs = config["jobs"]
    assert set(jobs) == {"source", "package", "attach-installers"}
    assert all("if" not in job for job in jobs.values())
    assert "attach_release_installers.py source" in jobs["source"]["steps"][-1]["run"]
    assert jobs["package"]["needs"] == "source"
    assert jobs["package"]["with"] == {"source_sha": "${{ needs.source.outputs.sha }}"}
    job = jobs["attach-installers"]
    assert set(job["needs"]) == {"source", "package"}
    assert job["permissions"] == {"actions": "read", "contents": "write"}
    script = "\n".join(step.get("run", "") for step in job["steps"])
    order = [script.index(part) for part in (
        'sha256sum -c "$name.sha256"', "attach_release_msi.py msi",
        "attach_release_installers.py debs", "attach_release_installers.py upload")]
    assert order == sorted(order), "every file is verified before the first upload"
    for step in [s for j in jobs.values() for s in j.get("steps", [])]:
        run = step.get("run", "")
        assert "${{" not in run
        for forbidden in ("release create", "release edit", "--draft=false", "--clobber", "git push"):
            assert forbidden not in run


def test_owner_steps_and_release_text_cover_every_file():
    flow = (ROOT / "docs/RELEASE_FLOW.md").read_text("utf-8")
    steps = flow.split("to a published release\n", 1)[1].split("\n## ", 1)[0]
    for name in attach.expected_files(VERSION):
        assert name.endswith(".sha256") or f"`{name}`" in steps, name
    order = [steps.index(part) for part in (
        "into `develop`", "--base main", "is-ancestor", "release.yml --ref main", "package-release.yml --ref develop",
        "attach_release_installers.py check", "sha256sum -c", "then publish it")]
    assert order == sorted(order)
    notes = (ROOT / "docs/release/v2.9-notes.md").read_text("utf-8")
    assert "unsigned" in notes
    for target in ri.TARGETS:
        assert ri.asset_name(target, VERSION).split("2.9.0", 1)[1] in notes
    assert "unsigned" in release_artifacts.notes(TAG, subjects=["one"])


@pytest.mark.parametrize("fault", ["digest", "name", "missing", "oversized", "nonascii", "duplicate", "empty"])
def test_attachment_preflight_refuses_bad_local_pairs_before_any_write(github, files, fault):
    package = next(path for path in files if path.suffix == ".msi")
    checksum = package.with_name(package.name + ".sha256")
    if fault == "digest":
        checksum.write_text(f"{'0' * 64}  {package.name}\n")
    elif fault == "name":
        checksum.write_text(f"{ri.digest(package)}  wrong.msi\n")
    elif fault == "missing":
        checksum.unlink()
    elif fault == "oversized":
        checksum.write_bytes(b"x" * 4097)
    elif fault == "nonascii":
        checksum.write_bytes(b"\xff")
    elif fault == "duplicate":
        files = [*files, package]
    elif fault == "empty":
        package.write_bytes(b"")
    before = list(github.release["assets"])
    with pytest.raises(ri.Refused):
        attach.upload(github, tag=TAG, files=files)
    assert github.calls == []
    assert github.release["assets"] == before


@pytest.mark.parametrize("fault", ["empty", "symlink", "directory"])
def test_an_unusable_package_is_refused_before_github_is_asked(github, files, tmp_path, monkeypatch, fault):
    """Its checksum is right (a directory has none), so only the check of the file itself can refuse it."""
    package = next(path for path in files if path.suffix == ".msi")
    if fault == "empty":
        package.write_bytes(b"")
        package.with_name(package.name + ".sha256").write_text(f"{ri.digest(package)}  {package.name}\n")
    elif fault == "symlink":
        package.symlink_to(package.rename(tmp_path / "elsewhere.msi"))
    else:
        package.unlink()
        package.mkdir()
        (package / "inside.msi").write_bytes(b"x")  # some file systems give an empty directory size 0
    for call in ("runs", "download", "releases", "upload", "delete_asset"):
        monkeypatch.setattr(github, call, lambda *_, call=call: pytest.fail(f"asked GitHub: {call}"))
    with pytest.raises(ri.Refused, match=f"unusable attachment {package.name}"):
        attach.upload(github, tag=TAG, files=files)


def test_binary_checksum_marker_is_supported(github, files):
    package = next(path for path in files if path.suffix == ".msi")
    package.with_name(package.name + ".sha256").write_text(f"{ri.digest(package)} *{package.name}\n")
    attach.upload(github, tag=TAG, files=files)
    assert not attach.missing_files(github.release, VERSION)

@pytest.mark.parametrize("target", ["ubuntu-24.04", "ubuntu-26.04"])
def test_expired_ubuntu_acquisition_receipt_refuses_every_attachment(github, tmp_path, target):
    (github.artifacts / f"link-worker-{target}-{SHA}").rename(github.artifacts / "expired-worker")
    with pytest.raises(ri.Refused, match="no valid artifacts"):
        fetch(github, tmp_path)
    assert not (tmp_path / "native").exists()


@pytest.mark.parametrize("target", ["ubuntu-24.04", "ubuntu-26.04"])
@pytest.mark.parametrize("change", [
    {"steps": {"peer_worker_refused_by_ubuntu": "pass"}},
    {"sha256": "0" * 64},
    {"commit": OTHER},
    {"swarm": {}},
    {"kernel": {"kernel/apparmor_restrict_unprivileged_userns": "0"}},
])
def test_invalid_ubuntu_acquisition_receipt_refuses_every_attachment(github, tmp_path, target, change):
    path = github.artifacts / f"link-worker-{target}-{SHA}" / "deb-link-worker.json"
    write(path, {**ri.load(path), **change})
    with pytest.raises(ri.Refused):
        fetch(github, tmp_path)
    assert not (tmp_path / "native").exists()
