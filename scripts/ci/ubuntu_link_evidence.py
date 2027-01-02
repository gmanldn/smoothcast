"""Release-only gate for native Ubuntu acquisition evidence (#10498).

Rolling installer diagnostics can still report known limitations; a release
candidate cannot. The installed worker must produce the positive steps and
swarm receipts below on both Ubuntu targets without changing AppArmor.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re

from scripts.ci import rolling_installers as ri
from scripts.ci.deb_link_worker import ENGINES
from swarm_cases import CASES, problems  # the folder is on the path since the line above

TARGETS = ("ubuntu-26.04", "ubuntu-24.04")
LIMIT = "kernel/apparmor_restrict_unprivileged_userns"
REQUIRED_STEPS = ("tools_come_with_the_package", "files_are_root_owned", "http_worker_qualified",
                  "peer_worker_qualified", "local_files_through_peer_worker",
                  "authorised_swarm_acquisition", *(f"swarm_{case}" for case in CASES), "unattended_downloads", "without_tools")


def _downloaded(swarm: object) -> bool:
    """The exact film came from our seeder into Up Next."""
    expected = swarm.get("expected_sha256") if isinstance(swarm, dict) else None
    return (isinstance(swarm, dict) and isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected) is not None
            and swarm.get("actual_sha256") == expected and swarm.get("queue_ready") is True
            and type(swarm.get("peer_payload_bytes")) is int and swarm["peer_payload_bytes"] > 0)


def require_target(report: dict, target: str, sha: str, digest: str) -> None:
    label = f"{target} link worker"
    ri._bound(report, label, schema="smoothcast-deb-link-worker/1", target=target,
              commit=sha, sha256=digest)
    kernel = report.get("kernel")
    if report.get("ok") is not True or not isinstance(kernel, dict) or kernel.get(LIMIT) != "1":
        raise ri.Refused(f"{label}: qualification failed or Ubuntu's namespace restriction is not enabled")
    steps = report.get("steps")
    ri._passed(steps, REQUIRED_STEPS, label)
    if any(value != "pass" or "refused_by_ubuntu" in name for name, value in steps.items()):
        raise ri.Refused(f"{label}: failed or refusal-only step")
    modes = report.get("link_check")
    for mode, engines in ENGINES.items():
        setup = modes.get(mode) if isinstance(modes, dict) else None
        if not isinstance(setup, dict) or type(setup.get("exit")) is not int \
                or setup["exit"] != 0 \
                or setup.get("isolation_verified") is not True:
            raise ri.Refused(f"{label}: {mode} not qualified")
        checks, through = setup.get("isolation_checks"), setup.get("engines_via_launcher")
        if not isinstance(checks, dict) or not checks or any(v != "pass" for v in checks.values()) \
                or (mode == "--setup-peer" and checks.get("peer_namespace_distinct") != "pass"):
            raise ri.Refused(f"{label}: {mode} missing or failed isolation checks")
        if not isinstance(through, dict) or any(through.get(engine) != "executable" for engine in engines):
            raise ri.Refused(f"{label}: {mode} required engine missing")
    if not _downloaded(report.get("swarm")):
        raise ri.Refused(f"{label}: no verified controlled-swarm queue completion")
    alone = report.get("unattended")
    downloads = alone.get("downloads") if isinstance(alone, dict) else None
    if not isinstance(downloads, list) or len(downloads) != 2 or not all(map(_downloaded, downloads)):
        raise ri.Refused(f"{label}: no download without setup, or none after a restart")
    cases = report.get("swarm_cases")
    for case in CASES:
        if wrong := problems(case, cases.get(case) if isinstance(cases, dict) else None):
            raise ri.Refused(f"{label}: interrupted download, {case}: wrong {', '.join(wrong)}")


def require_all(artifacts: Path, manifest: dict) -> None:
    sha = manifest["source_sha"]
    for target in TARGETS:
        report = ri.load(artifacts / f"link-worker-{target}-{sha}" / "deb-link-worker.json")
        require_target(report, target, sha, manifest["targets"][target]["sha256"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    args = parser.parse_args()
    try:
        manifest = ri.validate(ri.load(args.manifest))
        if manifest["channel"] != ri.EVIDENCE:
            raise ri.Refused("Ubuntu acquisition gate requires candidate evidence")
        require_all(args.artifacts, manifest)
    except ri.Refused as exc:
        parser.exit(1, f"Ubuntu acquisition refused: {exc}\n")
    print("Both Ubuntu installed link-worker receipts passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
