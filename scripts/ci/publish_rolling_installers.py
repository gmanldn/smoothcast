#!/usr/bin/env python3
"""Publish qualified rolling installers to an owner-made pre-release (#10361). OFF by default.

Nothing happens unless the owner sets the repository variable ROLLING_INSTALLERS_PUBLISH to
``enabled``; without it this exits before its first request. It also needs a pre-release the
owner created under the tag ``rolling-unsigned``: this never creates a tag or a release,
never touches any other release, and never signs.

Packages go up first under names that are never reused for other bytes. The live manifest is
the release description, replaced by one request, so a reader sees the whole old version or
the whole new one. Any failure before that request leaves the previous version live.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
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

SWITCH = "ROLLING_INSTALLERS_PUBLISH"
TAG = "rolling-unsigned"
START, END = "<!-- smoothcast-rolling-manifest -->", "<!-- /smoothcast-rolling-manifest -->"
KEEP_VERSIONS = 100  # four packages each; GitHub allows 1,000 files per release
LABELS = {"windows-x64": "Windows x64", "debian-13": "Debian 13",
          "ubuntu-26.04": "Ubuntu 26.04 LTS", "ubuntu-24.04": "Ubuntu 24.04 LTS"}
_ASSET = re.compile(r"(?:SmoothCast-(\d+\.\d+\.\d+)-x64\.msi"
                    r"|smoothcast_(\d+\.\d+\.\d+)_(?:debian|ubuntu)-[\d.]+_amd64\.deb)")


class GitHub:
    """The few release calls needed, all bound to the one owner-made pre-release."""

    def __init__(self, repo: str):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise ri.Refused(f"not a repository: {repo!r}")
        self.repo = repo

    def _gh(self, *args: str, body: str | None = None) -> str:
        done = subprocess.run(["gh", *args], input=body, capture_output=True, text=True,
                              timeout=600, check=False)
        if done.returncode:
            raise ri.Refused(f"GitHub refused {args[0]} {args[1]}: {done.stderr.strip()[-300:]}")
        return done.stdout

    def release(self) -> dict:
        return json.loads(self._gh("api", f"repos/{self.repo}/releases/tags/{TAG}"))

    def assets(self, release_id: int) -> list[dict]:
        rows = self._gh("api", "--paginate", "--jq", ".[] | {id, name, size, state, digest}",
                        f"repos/{self.repo}/releases/{release_id}/assets?per_page=100")
        return [json.loads(line) for line in rows.splitlines() if line.strip()]

    def upload(self, path: Path) -> None:
        self._gh("release", "upload", TAG, str(path), "--repo", self.repo)

    def delete_asset(self, asset_id: int) -> None:
        self._gh("api", "--method", "DELETE", f"repos/{self.repo}/releases/assets/{asset_id}")

    def set_body(self, release_id: int, text: str) -> None:
        self._gh("api", "--method", "PATCH", f"repos/{self.repo}/releases/{release_id}",
                 "--input", "-", body=json.dumps({"body": text}))


def checked_release(github: Any) -> dict:
    release = github.release()
    if (release.get("tag_name") != TAG or release.get("prerelease") is not True
            or release.get("draft") is not False
            or "unsigned" not in str(release.get("name", "")).lower()):
        raise ri.Refused(f"{TAG} must be a published pre-release whose title says unsigned")
    return release


def parse_body(text: str | None) -> dict | None:
    """The live manifest; None only when none was ever written."""
    text = (text or "").replace("\r\n", "\n")
    if START not in text and END not in text:
        return None
    match = re.search(re.escape(START) + r"\n```json\n(.*?)\n```\n" + re.escape(END), text, re.DOTALL)
    try:
        return ri.validate(json.loads(match.group(1)))  # type: ignore[union-attr]
    except (AttributeError, ValueError) as exc:
        raise ri.Refused(f"the live manifest is damaged; not replacing it: {exc}") from exc


def render(manifest: dict, repo: str) -> str:
    base = f"https://github.com/{repo}/releases/download/{TAG}"
    lines = ["**Unsigned test packages.** These are not a stable SmoothCast release, and your "
             "system may warn about them. They do not update themselves.", "",
             f"Version {manifest['version']}, from commit `{manifest['source_sha']}`, "
             f"qualified {manifest['qualified_at']} ([test run]({manifest['run_url']})).", ""]
    attempt = manifest["last_attempt"]
    if attempt["result"] == "failed":
        lines += [f"A newer build, {attempt['version']}, failed at {attempt['at']}. "
                  "The packages below are the last ones that passed.", ""]
    lines += ["| System | Download | Size | SHA-256 |", "| --- | --- | --- | --- |"]
    for target in ri.TARGETS:
        entry = manifest["targets"][target]
        lines.append(f"| {LABELS[target]} | [{entry['asset']}]({base}/{entry['asset']}) "
                     f"| {entry['size'] / 1_000_000:.0f} MB | `{entry['sha256']}` |")
    return "\n".join([*lines, "", START, "```json", json.dumps(manifest, indent=2, sort_keys=True),
                      "```", END, ""])


def _is(asset: dict, entry: dict) -> bool:
    return (asset.get("state") == "uploaded" and asset.get("size") == entry["size"]
            and asset.get("digest") == f"sha256:{entry['sha256']}")


def _upload_packages(github: Any, release_id: int, manifest: dict, artifacts: Path) -> None:
    """Put every package in place, reusing identical bytes and never replacing others."""
    present = {asset["name"]: asset for asset in github.assets(release_id)}
    for target, entry in manifest["targets"].items():
        asset = present.get(entry["asset"])
        if asset is not None and _is(asset, entry):
            continue
        if asset is not None and asset.get("state") == "uploaded":
            raise ri.Refused(f"{entry['asset']} is already published with other bytes")
        if asset is not None:  # an interrupted upload; nobody could download it
            github.delete_asset(asset["id"])
        source = ri.package_path(artifacts, target, manifest["version"], manifest["source_sha"])
        if ri.digest(source) != entry["sha256"]:
            raise ri.Refused(f"{target}: package no longer matches its manifest")
        with tempfile.TemporaryDirectory(prefix="sc-publish-") as folder:
            github.upload(Path(shutil.copyfile(source, Path(folder) / entry["asset"])))
    present = {asset["name"]: asset for asset in github.assets(release_id)}
    for target, entry in manifest["targets"].items():
        if not _is(present.get(entry["asset"], {}), entry):
            raise ri.Refused(f"{target}: the published file does not match the tested package")


def _replace_manifest(github: Any, before: dict, manifest: dict, repo: str) -> None:
    if checked_release(github).get("body") != before.get("body"):
        raise ri.Refused("the live manifest changed during this publication")
    github.set_body(before["id"], render(manifest, repo))
    if parse_body(github.release().get("body")) != manifest:
        raise ri.Refused("the live manifest did not read back as written")


def prune(github: Any, release_id: int, live_version: str) -> None:
    """Drop the oldest packages beyond the limit, never the live version or a newer one."""
    versions: dict[tuple[int, ...], list[int]] = {}
    for asset in github.assets(release_id):
        match = _ASSET.fullmatch(asset["name"])
        if match:
            versions.setdefault(ri.version_key(match.group(1) or match.group(2)), []).append(asset["id"])
    for version in sorted(versions, reverse=True)[KEEP_VERSIONS:]:
        if version < ri.version_key(live_version):
            for asset_id in versions[version]:
                github.delete_asset(asset_id)


def publish(github: Any, manifest: dict, artifacts: Path, repo: str) -> str:
    """Make this run live if it is newer; otherwise leave everything alone."""
    release = checked_release(github)
    current = parse_body(release.get("body"))
    selected = ri.advance(current, manifest)
    if selected is current:
        return f"kept {current['version']}; {manifest['version']} is not newer"  # type: ignore[index]
    manifest = selected
    _upload_packages(github, release["id"], manifest, artifacts)
    _replace_manifest(github, release, manifest, repo)
    prune(github, release["id"], manifest["version"])
    return f"published {manifest['version']}"


def record_failure(github: Any, *, version: str, sha: str, run_url: str, repo: str,
                   now: datetime) -> str:
    release = checked_release(github)
    current = parse_body(release.get("body"))
    if current is None:
        return "nothing published yet; no failure to show"
    updated = ri.note_failure(current, version=version, sha=sha, run_url=run_url, now=now)
    if updated is not current:
        _replace_manifest(github, release, updated, repo)
    return f"kept {current['version']}; {version} did not qualify"


def main(argv: list[str] | None = None) -> int:
    if os.environ.get(SWITCH) != "enabled":
        print(f"Publication is off. The owner turns it on with the repository variable {SWITCH}.")
        return 0
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--result", required=True, help="result of the qualify job")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    for name in ("--version", "--sha", "--run-url", "--repo"):
        parser.add_argument(name, required=True)
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    try:
        github = GitHub(args.repo)
        if args.result == "success":
            manifest = ri.admit(ri.load(args.manifest), version=args.version, sha=args.sha, now=now)
            print(publish(github, manifest, args.artifacts, args.repo))
        else:
            print(record_failure(github, version=args.version, sha=args.sha,
                                 run_url=args.run_url, repo=args.repo, now=now))
    except (ri.Refused, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
