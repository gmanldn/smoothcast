#!/usr/bin/env python3
"""Put the tested DEB packages and checksums on an owner-made draft release (#10361).

    attach_release_installers.py source --tag vX.Y.Z
    attach_release_installers.py debs --tag vX.Y.Z --sha SHA --out DIR
    attach_release_installers.py upload --tag vX.Y.Z --sha SHA --files DIR
    attach_release_installers.py check --tag vX.Y.Z

``source`` prints the tagged commit, and refuses unless main already contains it. ``debs``
fetches the Debian and Ubuntu packages that native-installer-candidate.yml built and tested from
that exact commit, and refuses a missing, expired, altered or foreign one. ``upload`` adds
files to the draft without replacing any, and ``check`` (read-only) names every missing file.
Nothing here creates a tag or release, publishes, signs, or changes main.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.ci import rolling_installers as ri
from scripts.ci import ubuntu_link_evidence as link_evidence

REPO = "gmanldn/smoothcast"
EVIDENCE_WORKFLOW = "native-installer-candidate.yml"
# promote.py already required evidence under 7 days old. The owner may update main later than
# that, so here the limit is how long GitHub keeps the DEB files themselves.
MAX_AGE = timedelta(days=30)
# The last one is the source code of the FFmpeg inside the macOS app, which its licence asks for.
ARCHIVES = ("smoothcast-linux.tar.gz", "smoothcast-darwin.tar.gz", "smoothcast-macos.dmg",
            "smoothcast-macos-ffmpeg-source.tar.gz")
_FIELDS = ("Package", "Version", "Architecture", "Source-Sha", "Build-Target")


def tag_version(tag: str) -> str:
    if not tag.startswith("v"):
        raise ri.Refused(f"not a release tag: {tag!r}")
    ri.version_key(tag[1:])
    return tag[1:]


def expected_files(version: str) -> list[str]:
    """Every file a complete release carries. Python files share the one SHA256SUMS."""
    native = [*(ri.asset_name(target, version) for target in ri.TARGETS), *ARCHIVES]
    return sorted([f"smoothcast-{version}-py3-none-any.whl", f"smoothcast-{version}.tar.gz",
                   "SHA256SUMS", *native, *(f"{name}.sha256" for name in native)])


def _run(*args: str) -> str:
    done = subprocess.run(args, capture_output=True, text=True, timeout=900, check=False)
    if done.returncode:
        raise ri.Refused(f"{' '.join(args[:3])} failed: {done.stderr.strip()[-300:]}")
    return done.stdout


def git(*args: str) -> str:
    return _run("git", *args).strip()


def tagged_commit(tag: str, *, read: Any = git) -> str:
    """The commit the remote tag names now, which origin/main must already contain."""
    tag_version(tag)
    read("fetch", "--no-tags", "origin", "refs/tags/" + tag)
    sha = read("rev-parse", "--verify", "FETCH_HEAD^{commit}")
    read("fetch", "--no-tags", "origin", "refs/heads/main:refs/remotes/origin/main")
    try:
        read("merge-base", "--is-ancestor", sha, "refs/remotes/origin/main")
    except ri.Refused:
        raise ri.Refused(f"main does not contain {tag} ({sha}). The owner updates main first; "
                         "see docs/RELEASE_FLOW.md") from None
    return sha


class GitHub:
    """The few calls needed. Only ``upload`` and ``delete_asset`` write, and only to a draft."""

    def __init__(self, repo: str):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise ri.Refused(f"not a repository: {repo!r}")
        self.repo = repo

    def runs(self) -> list[dict]:
        path = (f"repos/{self.repo}/actions/workflows/{EVIDENCE_WORKFLOW}/runs"
                "?branch=develop&event=workflow_dispatch&per_page=100")
        return json.loads(_run("gh", "api", path))["workflow_runs"]

    def download(self, run_id: int, name: str, folder: Path) -> None:
        _run("gh", "run", "download", str(run_id), "--repo", self.repo, "--name", name,
             "--dir", str(folder))

    def releases(self) -> list[dict]:  # the only listing that includes drafts
        return json.loads(_run("gh", "api", f"repos/{self.repo}/releases?per_page=100"))

    def upload(self, tag: str, path: Path) -> None:
        _run("gh", "release", "upload", tag, str(path), "--repo", self.repo)

    def delete_asset(self, asset_id: int) -> None:
        _run("gh", "api", "--method", "DELETE", f"repos/{self.repo}/releases/assets/{asset_id}")


def tested_run(runs: list[dict], sha: str) -> dict:
    """The newest installer run for this commit; an older pass never outvotes it."""
    mine = [run for run in runs if run.get("display_title") == f"Native installers for {sha}"]
    again = (f"start a new one: gh workflow run {EVIDENCE_WORKFLOW} --ref develop "
             f"-f source_sha={sha}")
    if not mine:
        raise ri.Refused(f"no installer run has tested {sha}; {again}")
    run = max(mine, key=lambda row: row["id"])
    wanted = {"path": f".github/workflows/{EVIDENCE_WORKFLOW}", "event": "workflow_dispatch",
              "head_branch": "develop", "run_attempt": 1, "status": "completed",
              "conclusion": "success"}
    wrong = [f"{key}={run.get(key)!r}" for key, value in wanted.items() if run.get(key) != value]
    if wrong:
        raise ri.Refused(f"installer run {run['id']} does not count ({', '.join(wrong)}); {again}")
    return run


def deb_fields(package: Path) -> dict[str, str]:
    rows = _run("dpkg-deb", "-f", str(package), *_FIELDS).splitlines()
    return dict(row.split(": ", 1) for row in rows if ": " in row)


def verified_debs(artifacts: Path, *, version: str, sha: str, run_url: str, now: datetime,
                  fields: Any = deb_fields) -> dict[str, Path]:
    """Map each release name to its package, or refuse all three."""
    manifest = ri.admit(ri.load(artifacts / f"installer-evidence-{sha}" / "installer-evidence.json"),
                        version=version, sha=sha, now=now, max_age=MAX_AGE)
    if manifest["channel"] != ri.EVIDENCE or manifest["run_url"] != run_url:
        raise ri.Refused("the installer evidence belongs to another run")
    files = {}
    for target in ri.DEB_TARGETS:
        folder = artifacts / ri.artifact_dir(target, sha)
        package, sha256 = ri._package(folder, target, version)
        ri._deb_evidence(folder, target, version, sha, sha256)
        entry = manifest["targets"][target]
        if (sha256, package.stat().st_size) != (entry["sha256"], entry["size"]):
            raise ri.Refused(f"{target}: package is not the one the installer run tested")
        wanted = dict(zip(_FIELDS, ("smoothcast", version, "amd64", sha, target)))
        if (found := fields(package)) != wanted:
            raise ri.Refused(f"{target}: package describes itself as {found}")
        files[entry["asset"]] = package
    link_evidence.require_all(artifacts, manifest)
    return files


def fetch_debs(github: Any, *, tag: str, sha: str, out: Path, now: datetime,
               fields: Any = deb_fields) -> list[Path]:
    version = tag_version(tag)
    run = tested_run(github.runs(), ri._sha(sha))
    names = [f"installer-evidence-{sha}", *(ri.artifact_dir(t, sha) for t in ri.DEB_TARGETS),
             *(f"link-worker-{t}-{sha}" for t in link_evidence.TARGETS)]
    written = []
    with tempfile.TemporaryDirectory(prefix="sc-release-debs-") as scratch:
        for name in names:
            github.download(run["id"], name, Path(scratch) / name)
        files = verified_debs(Path(scratch), version=version, sha=sha, run_url=run["html_url"],
                              now=now, fields=fields)
        out.mkdir(parents=True, exist_ok=True)
        for name, package in files.items():
            shutil.copyfile(package, out / name)
            # The build's own checksum file names the target-less build filename.
            (out / f"{name}.sha256").write_text(f"{ri.digest(package)}  {name}\n", encoding="utf-8")
            written += [out / name, out / f"{name}.sha256"]
    return written


def draft(github: Any, tag: str) -> dict:
    found = [row for row in github.releases() if row.get("tag_name") == tag]
    if len(found) != 1:
        raise ri.Refused(f"expected one release for {tag}, found {len(found)}")
    if found[0].get("draft") is not True:
        raise ri.Refused(f"{tag} is already published; it is not changed")
    return found[0]


def missing_files(release: dict, version: str) -> list[str]:
    done = {row["name"] for row in release["assets"]
            if row.get("state") == "uploaded" and row.get("size")}
    return [name for name in expected_files(version) if name not in done]


def upload(github: Any, *, tag: str, files: list[Path]) -> None:
    """Add each file once. Identical files are kept; different bytes are refused, not replaced."""
    version = tag_version(tag)
    wanted = {path.name: path for path in files}
    native = {name for name in expected_files(version)
              if not name.startswith(f"smoothcast-{version}") and name != "SHA256SUMS"}
    if set(wanted) != native or len(wanted) != len(files):
        raise ri.Refused(f"files to attach differ from the expected set: {sorted(set(wanted) ^ native)}")
    for path in wanted.values():
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ri.Refused(f"unusable attachment {path.name}")
    for name, path in wanted.items():
        if name.endswith(".sha256"):
            package = wanted[name.removesuffix(".sha256")]
            if path.stat().st_size > 4096:
                raise ri.Refused(f"oversized checksum: {name}")
            try:
                checksum = path.read_text(encoding="ascii").split()
            except UnicodeError as exc:
                raise ri.Refused(f"unreadable checksum: {name}") from exc
            if len(checksum) != 2 or checksum[0] != ri.digest(package) or checksum[1] not in (package.name, "*" + package.name):
                raise ri.Refused(f"checksum does not match {package.name}")

    def same(row: dict, path: Path) -> bool:
        return (row.get("state") == "uploaded" and row.get("size") == path.stat().st_size
                and row.get("digest") == f"sha256:{ri.digest(path)}")

    present = {row["name"]: row for row in draft(github, tag)["assets"]}
    todo, unfinished = [], []
    for name, path in wanted.items():
        row = present.get(name)
        if row is not None and same(row, path):
            continue
        if row is not None and row.get("state") == "uploaded":
            raise ri.Refused(f"the draft already has {name} with other bytes. Re-run the failed "
                             "job of the run that added it, or delete the draft and start again")
        if row is not None:
            unfinished.append(row["id"])
        todo.append(path)
    for asset_id in unfinished:  # interrupted uploads, never downloadable
        github.delete_asset(asset_id)
    for path in todo:
        github.upload(tag, path)
    release = draft(github, tag)
    present = {row["name"]: row for row in release["assets"]}
    wrong = [name for name, path in wanted.items() if not same(present.get(name, {}), path)]
    if wrong or (wrong := missing_files(release, version)):
        raise ri.Refused(f"the draft is incomplete or altered: {', '.join(wrong)}")


def check(github: Any, tag: str) -> list[str]:
    release = draft(github, tag)
    if missing := missing_files(release, tag_version(tag)):
        raise ri.Refused(f"the {tag} draft is missing: {', '.join(missing)}")
    if "unsigned" not in (release.get("body") or "").lower():
        raise ri.Refused(f"the {tag} text does not say that the packages are unsigned")
    return expected_files(tag_version(tag))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("source", "debs", "upload", "check"):
        command = commands.add_parser(name)
        command.add_argument("--tag", required=True)
        if name in ("debs", "upload"):
            command.add_argument("--sha", required=True)
        if name == "debs":
            command.add_argument("--out", type=Path, required=True)
        if name == "upload":
            command.add_argument("--files", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        github = GitHub(os.environ.get("GITHUB_REPOSITORY", REPO))
        if args.command == "source":
            print(f"sha={tagged_commit(args.tag)}")
        elif args.command == "debs":
            for path in fetch_debs(github, tag=args.tag, sha=args.sha, out=args.out,
                                   now=datetime.now(timezone.utc)):
                print(path)
        elif args.command == "upload":
            if tagged_commit(args.tag) != args.sha:
                raise ri.Refused(f"{args.tag} moved during the build")
            upload(github, tag=args.tag, files=sorted(args.files.iterdir()))
            print(f"the {args.tag} draft has every expected file")
        else:
            print("\n".join(check(github, args.tag)))
    except (ri.Refused, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
