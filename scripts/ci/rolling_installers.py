#!/usr/bin/env python3
"""Latest-qualified manifest for the unsigned rolling native installers (#10361).

    rolling_installers.py collect --artifacts DIR --version V --sha SHA --run-url URL --out FILE
    rolling_installers.py admit --manifest FILE --version V --sha SHA

``collect`` turns the artifacts of one rolling run into a manifest, and refuses unless every
target has exactly one package whose bytes match its checksum and whose native lifecycle
evidence passed for the same version, commit and digest. ``advance`` decides whether that
manifest may replace the live one. ``admit`` is the release check: it fails closed when any
target is missing, stale or built from another commit. Nothing here signs or publishes.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

SCHEMA = "smoothcast-rolling-installers/1"
CHANNEL = "rolling-unsigned"
EVIDENCE = "candidate-evidence"  # one named commit; never replaces the rolling manifest
DEB_SCHEMA = "smoothcast-deb-lifecycle/1"
WINDOWS = "windows-x64"
DEB_TARGETS = ("debian-13", "ubuntu-26.04", "ubuntu-24.04")
TARGETS = (WINDOWS, *DEB_TARGETS)
DEB_STEPS = ("install", "headless", "upgrade", "settings_retained",
             "failed_upgrade_keeps_previous", "repair", "remove")
# Required of new evidence only: the live rolling manifest may predate it (#10484).
DEB_CAST = "cast"
MSI_STEPS = ("preflight", "payload_parity", "install", "repair", "uninstall")
MSI_UPGRADE_STEPS = ("install_fixture_a", "registered_version_a", "upgrade_to_fixture_b",
                     "registered_version_b", "downgrade_to_a_rejected", "uninstall_fixture_b")
MAX_AGE = timedelta(days=7)
MAX_JSON_BYTES = 256 * 1024
_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_SHA40, _SHA64 = re.compile(r"[0-9a-f]{40}"), re.compile(r"[0-9a-f]{64}")
_RUN_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/actions/runs/[0-9]+")
_KEYS = {"schema", "channel", "signed", "version", "source_sha", "qualified_at", "run_url",
         "targets", "last_attempt"}


class Refused(ValueError):
    """The evidence or manifest is incomplete, mismatched, stale or older."""


def version_key(value: object) -> tuple[int, ...]:
    match = _VERSION.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise Refused(f"not a MAJOR.MINOR.PATCH version: {value!r}")
    return tuple(map(int, match.groups()))


def _sha(value: object) -> str:
    if not isinstance(value, str) or not _SHA40.fullmatch(value):
        raise Refused(f"not a full commit SHA: {value!r}")
    return value


def _when(value: object) -> datetime:
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        raise Refused(f"not a timestamp: {value!r}") from None
    if stamp.tzinfo is None:
        raise Refused(f"timestamp has no timezone: {value!r}")
    return stamp


def stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def asset_name(target: str, version: str) -> str:
    """Published name. The three DEBs share a build filename, so theirs carries the target."""
    if target == WINDOWS:
        return f"SmoothCast-{version}-x64.msi"
    return f"smoothcast_{version}_{target}_amd64.deb"


def built_name(target: str, version: str) -> str:
    return asset_name(target, version) if target == WINDOWS else f"smoothcast_{version}_amd64.deb"


def artifact_dir(target: str, sha: str) -> str:
    return "smoothcast-windows" if target == WINDOWS else f"smoothcast-{target}-amd64-test-{sha}"


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            result.update(block)
    return result.hexdigest()


def load(path: Path) -> dict:
    """Read one bounded JSON object; anything else is refused."""
    try:
        if path.is_symlink() or path.stat().st_size > MAX_JSON_BYTES:
            raise Refused(f"unusable evidence file {path.name}")
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        if isinstance(exc, Refused):
            raise
        raise Refused(f"missing or unreadable evidence {path.name}") from exc
    if not isinstance(value, dict):
        raise Refused(f"{path.name} is not an object")
    return value


def _passed(steps: object, required: tuple[str, ...], label: str) -> None:
    seen = steps if isinstance(steps, dict) else {}
    missing = [name for name in required if seen.get(name) != "pass"]
    if missing:
        raise Refused(f"{label}: no pass recorded for {', '.join(missing)}")


def _bound(report: dict, label: str, **expected: object) -> None:
    for key, value in expected.items():
        if report.get(key) != value:
            raise Refused(f"{label}: {key} is {report.get(key)!r}, expected {value!r}")


def _package(folder: Path, target: str, version: str) -> tuple[Path, str]:
    name = built_name(target, version)
    found = sorted(path.name for path in folder.glob("*" + Path(name).suffix))
    package = folder / name
    if found != [name] or package.is_symlink():
        raise Refused(f"{target}: expected exactly {name}; found {found or 'nothing'}")
    try:
        recorded = (folder / f"{name}.sha256").read_text(encoding="utf-8").split()
    except (OSError, UnicodeError) as exc:
        raise Refused(f"{target}: missing checksum file") from exc
    actual = digest(package)
    if len(recorded) != 2 or recorded[0] != actual or recorded[1].lstrip("*") != name:
        raise Refused(f"{target}: checksum file does not match {name}")
    return package, actual


def _windows_evidence(artifacts: Path, version: str, sha: str, sha256: str) -> list[str]:
    smoke = load(artifacts / "windows-msi-lifecycle" / "windows-msi-test-results.json")
    _bound(smoke, "windows lifecycle", source_commit=sha, version=version, sha256=sha256, result="pass")
    _passed(smoke.get("steps"), MSI_STEPS, "windows lifecycle")
    adverse = load(artifacts / "windows-msi-adverse-evidence" / "windows-msi-adverse-results.json")
    _bound(adverse, "windows adverse", commit=sha, version=version, sha256=sha256, ok=True)
    # The upgrade pair are fixtures of the same payload, so only the commit and version bind.
    upgrade = load(artifacts / "windows-msi-upgrade-evidence" / "windows-msi-upgrade-results.json")
    _bound(upgrade, "windows upgrade", commit=sha, version=version, ok=True)
    rows = upgrade.get("steps")
    steps = {row.get("name"): row.get("status") for row in rows if isinstance(row, dict)} \
        if isinstance(rows, list) else {}
    _passed(steps, MSI_UPGRADE_STEPS, "windows upgrade")
    return [*MSI_STEPS, *MSI_UPGRADE_STEPS]


def _deb_evidence(folder: Path, target: str, version: str, sha: str, sha256: str) -> list[str]:
    report = load(folder / "deb-lifecycle.json")
    _bound(report, target, schema=DEB_SCHEMA, target=target, commit=sha, version=version,
           sha256=sha256, ok=True)
    steps = (*DEB_STEPS, DEB_CAST)
    _passed(report.get("steps"), steps, target)
    return list(steps)


def package_path(artifacts: Path, target: str, version: str, sha: str) -> Path:
    return artifacts / artifact_dir(target, sha) / built_name(target, version)


def collect(artifacts: Path, *, version: str, sha: str, run_url: str, now: datetime,
            channel: str = CHANNEL) -> dict:
    """Build the manifest for one run, or refuse it whole; never a partial set of targets."""
    version_key(version)
    _sha(sha)
    targets = {}
    for target in TARGETS:
        folder = artifacts / artifact_dir(target, sha)
        package, sha256 = _package(folder, target, version)
        lifecycle = (_windows_evidence(artifacts, version, sha, sha256) if target == WINDOWS
                     else _deb_evidence(folder, target, version, sha, sha256))
        targets[target] = {"asset": asset_name(target, version), "sha256": sha256,
                           "size": package.stat().st_size, "lifecycle": lifecycle}
    manifest = {"schema": SCHEMA, "channel": channel, "signed": False, "version": version,
                "source_sha": sha, "qualified_at": stamp(now), "run_url": run_url,
                "targets": targets,
                "last_attempt": {"version": version, "source_sha": sha, "result": "qualified",
                                 "at": stamp(now), "run_url": run_url}}
    return validate(manifest)


def validate(manifest: object) -> dict:
    """Return the manifest if it is complete and well formed."""
    if not isinstance(manifest, dict) or set(manifest) != _KEYS:
        raise Refused("manifest fields are not the expected set")
    _bound(manifest, "manifest", schema=SCHEMA)
    if manifest["channel"] not in (CHANNEL, EVIDENCE):
        raise Refused(f"unknown channel {manifest['channel']!r}")
    if manifest["signed"] is not False:
        raise Refused("rolling packages are unsigned; the manifest must say so")
    version = manifest["version"]
    version_key(version)
    _sha(manifest["source_sha"])
    _when(manifest["qualified_at"])
    if not isinstance(manifest["run_url"], str) or not _RUN_URL.fullmatch(manifest["run_url"]):
        raise Refused("manifest does not link its run")
    targets = manifest["targets"]
    if not isinstance(targets, dict) or set(targets) != set(TARGETS):
        raise Refused(f"manifest must cover exactly {', '.join(TARGETS)}")
    for target, entry in targets.items():
        if not isinstance(entry, dict):
            raise Refused(f"{target}: entry is not an object")
        _bound(entry, target, asset=asset_name(target, version))
        if not isinstance(entry.get("sha256"), str) or not _SHA64.fullmatch(entry["sha256"]):
            raise Refused(f"{target}: digest is not SHA-256")
        if type(entry.get("size")) is not int or entry["size"] <= 0:
            raise Refused(f"{target}: size is not positive")
        needed = {*MSI_STEPS, *MSI_UPGRADE_STEPS} if target == WINDOWS else set(DEB_STEPS)
        if target != WINDOWS and manifest["channel"] == EVIDENCE:
            needed.add(DEB_CAST)
        recorded = entry.get("lifecycle")
        if not isinstance(recorded, list) or not needed <= {str(name) for name in recorded}:
            raise Refused(f"{target}: lifecycle coverage is incomplete")
    attempt = manifest["last_attempt"]
    if not isinstance(attempt, dict) or attempt.get("result") not in ("qualified", "failed"):
        raise Refused("manifest does not record its last attempt")
    attempt_version = version_key(attempt.get("version"))
    _sha(attempt.get("source_sha"))
    _when(attempt.get("at"))
    if not isinstance(attempt.get("run_url"), str) or not _RUN_URL.fullmatch(attempt["run_url"]):
        raise Refused("last attempt does not link its run")
    if attempt["result"] == "qualified":
        _bound(attempt, "qualified attempt", version=version, source_sha=manifest["source_sha"],
               run_url=manifest["run_url"], at=manifest["qualified_at"])
    elif manifest["channel"] != CHANNEL or attempt_version <= version_key(version):
        raise Refused("failed attempt must be newer than the live rolling packages")
    return manifest


def advance(current: dict | None, candidate: dict) -> dict:
    """Return the manifest that should be live: newer replaces older, never the reverse."""
    for manifest in (candidate, current):
        if manifest is not None:
            _bound(validate(manifest), "rolling manifest", channel=CHANNEL)
    if candidate["last_attempt"]["result"] != "qualified":
        raise Refused("publication candidate must record its own qualified attempt")
    if current is None:
        return candidate
    old, new = version_key(current["version"]), version_key(candidate["version"])
    if new < old:
        return current
    if new == old:
        def identity(item: dict) -> tuple:
            return item["source_sha"], {t: e["sha256"] for t, e in item["targets"].items()}
        if identity(current) != identity(candidate):
            raise Refused(f"{candidate['version']} is already published from other bytes or commit")
        return current
    # Advance the qualified packages without hiding a later failed build.
    latest = current["last_attempt"]
    if latest["result"] == "failed" and version_key(latest["version"]) > version_key(candidate["last_attempt"]["version"]):
        return validate({**candidate, "last_attempt": dict(latest)})
    return candidate


def note_failure(current: dict, *, version: str, sha: str, run_url: str, now: datetime) -> dict:
    """Record a failed newer build while keeping every last good package."""
    validate(current)
    seen = max(version_key(current["version"]), version_key(current["last_attempt"]["version"]))
    if version_key(version) <= version_key(current["version"]) or version_key(version) < seen:
        return current
    return validate({**current, "last_attempt": {
        "version": version, "source_sha": _sha(sha), "result": "failed", "at": stamp(now),
        "run_url": run_url}})


def admit(manifest: object, *, version: str, sha: str, now: datetime,
          max_age: timedelta = MAX_AGE) -> dict:
    """Release check: all targets, this exact version and commit, recently qualified."""
    checked = validate(manifest)
    if checked["source_sha"] != _sha(sha) or checked["version"] != version:
        raise Refused(f"installers are {checked['version']} at {checked['source_sha'][:12]}, "
                      f"not the candidate {version} at {sha[:12]}")
    age = now - _when(checked["qualified_at"])
    if age < timedelta(minutes=-5) or age > max_age:
        raise Refused(f"installer evidence from {checked['qualified_at']} is not current")
    return checked


def write_atomic(path: Path, manifest: dict) -> None:
    """Readers see the old file or the new one, never part of either."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".installers-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("collect", help="build a manifest from one run's artifacts")
    make.add_argument("--artifacts", type=Path, required=True)
    make.add_argument("--run-url", required=True)
    make.add_argument("--channel", choices=(CHANNEL, EVIDENCE), default=CHANNEL)
    make.add_argument("--out", type=Path, required=True)
    check = commands.add_parser("admit", help="exit nonzero unless a candidate has all installers")
    check.add_argument("--manifest", type=Path, required=True)
    for command in (make, check):
        command.add_argument("--version", required=True)
        command.add_argument("--sha", required=True)
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    try:
        if args.command == "collect":
            write_atomic(args.out, collect(args.artifacts, version=args.version, sha=args.sha,
                                           run_url=args.run_url, now=now, channel=args.channel))
        else:
            admit(load(args.manifest), version=args.version, sha=args.sha, now=now)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print(f"{args.command}: {args.version} at {args.sha[:12]} has all {len(TARGETS)} installers")
    if args.command == "admit":  # quoted in docs/release_qualification.json
        print(f"rolling-installers: PASS sha={args.sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
