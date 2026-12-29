#!/usr/bin/env python3
"""Prove the MSI adds no firewall rule, service, scheduled task or autostart entry (#533).

Takes a snapshot of every system-wide hook an installer could leave behind (Windows
Defender Firewall rules, services, scheduled tasks, Run/RunOnce keys, Startup folders),
installs the exact MSI, snapshots again, uninstalls, and snapshots a third time. Any
difference between "before" and "installed", or "before" and "removed", fails. Windows
only; refuses any machine that is not disposable CI.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import smoke_windows_msi as smoke  # noqa: E402

SCHEMA = "smoothcast-windows-msi-footprint/1"
STEPS = ("baseline", "install_adds_no_system_hook", "start_menu_shortcut_resolves", "uninstall_restores_baseline")
CATEGORIES = ("firewall_rules", "services", "scheduled_tasks", "run_keys", "startup_files")

SNAPSHOT_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
function Names($items) { @($items | Where-Object { $_ } | ForEach-Object { [string]$_ } | Sort-Object -Unique) }
$run = foreach ($k in 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run',
                       'HKCU:\Software\Microsoft\Windows\CurrentVersion\RunOnce',
                       'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run',
                       'HKLM:\Software\Microsoft\Windows\CurrentVersion\RunOnce',
                       'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run') {
  if (Test-Path -LiteralPath $k) {
    $p = Get-ItemProperty -LiteralPath $k
    foreach ($n in $p.PSObject.Properties.Name) { if ($n -notmatch '^PS') { "$k|$n|$($p.$n)" } }
  }
}
$startup = foreach ($d in [Environment]::GetFolderPath('Startup'), [Environment]::GetFolderPath('CommonStartup')) {
  if ($d -and (Test-Path -LiteralPath $d)) { Get-ChildItem -LiteralPath $d -Force | ForEach-Object { $_.FullName } }
}
[ordered]@{
  firewall_rules  = Names (Get-NetFirewallRule | ForEach-Object { $_.Name + '|' + $_.DisplayName })
  services        = Names (Get-CimInstance Win32_Service | ForEach-Object { $_.Name + '|' + $_.PathName })
  scheduled_tasks = Names (Get-ScheduledTask | ForEach-Object { $_.TaskPath + $_.TaskName })
  run_keys        = Names $run
  startup_files   = Names $startup
} | ConvertTo-Json -Compress -Depth 4
"""


SHORTCUT_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$lnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'SmoothCast\SmoothCast.lnk'
$facts = [ordered]@{ exists = (Test-Path -LiteralPath $lnk); install = (Join-Path $env:LOCALAPPDATA 'Programs\smoothcast') }
if ($facts.exists) {
  $s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
  $facts.target = $s.TargetPath; $facts.workdir = $s.WorkingDirectory; $facts.icon = $s.IconLocation
  $facts.target_exists = (Test-Path -LiteralPath $s.TargetPath)
}
$facts | ConvertTo-Json -Compress
"""


class FootprintError(RuntimeError):
    pass


def check_shortcut(facts: dict) -> list[str]:
    """Problems with the installed Start Menu shortcut (empty list = correct). Pure."""
    if not facts.get("exists"):
        return ["Start Menu shortcut SmoothCast\\SmoothCast.lnk was not created"]
    install = str(facts.get("install", "")).rstrip("\\").lower()
    problems = []
    if str(facts.get("target", "")).lower() != install + "\\smoothcast.exe":
        problems.append(f"target is {facts.get('target')!r}, not the installed SmoothCast.exe")
    if not facts.get("target_exists"):
        problems.append("shortcut target does not exist")
    if str(facts.get("workdir", "")).rstrip("\\").lower() != install:
        problems.append(f"working directory is {facts.get('workdir')!r}, not the install folder")
    if ".ico" not in str(facts.get("icon", "")).lower():
        problems.append(f"icon is {facts.get('icon')!r}, not an .ico")
    return problems


def read_shortcut() -> dict:
    done = subprocess.run(["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", SHORTCUT_SCRIPT],
                          capture_output=True, text=True, timeout=120, check=False)
    if done.returncode:
        raise FootprintError(f"shortcut probe failed: {done.stderr.strip()[:300]}")
    return json.loads(done.stdout.strip().splitlines()[-1])


def parse_snapshot(text: str) -> dict[str, list[str]]:
    """Normalise the PowerShell JSON (a one-item list may arrive as a bare string)."""
    raw = json.loads(text.strip().splitlines()[-1])
    out: dict[str, list[str]] = {}
    for name in CATEGORIES:
        value = raw.get(name, [])
        items = [value] if isinstance(value, str) else list(value or [])
        out[name] = sorted({str(item) for item in items})
    return out


def diff_snapshots(before: dict[str, list[str]], after: dict[str, list[str]]) -> dict[str, dict[str, list[str]]]:
    """Per category, what appeared and what vanished; empty categories are omitted."""
    changes: dict[str, dict[str, list[str]]] = {}
    for name in CATEGORIES:
        old, new = set(before.get(name, [])), set(after.get(name, []))
        if old != new:
            changes[name] = {"added": sorted(new - old), "removed": sorted(old - new)}
    return changes


def mentions_product(snapshot: dict[str, list[str]]) -> list[str]:
    """Any entry that names SmoothCast, even if it was already present."""
    return [f"{name}: {item}" for name in CATEGORIES for item in snapshot.get(name, [])
            if "smoothcast" in item.lower()]


def take_snapshot() -> dict[str, list[str]]:
    done = subprocess.run(["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", SNAPSHOT_SCRIPT],
                          capture_output=True, text=True, timeout=300, check=False)
    if done.returncode:
        raise FootprintError(f"snapshot failed: {done.stderr.strip()[:300]}")
    return parse_snapshot(done.stdout)


def msiexec(switch: str, msi: Path, log: Path) -> int:
    return subprocess.run(["msiexec", switch, str(msi), "/qn", "/norestart", "/L*v", str(log)],
                          timeout=900, check=False).returncode


def run(directory: Path, report: Path, *, commit: str) -> dict:
    smoke.require_disposable(dict(os.environ), platform.system())
    steps: dict[str, dict] = {}
    msi, digest, version = smoke.candidate_from(directory)
    log_dir = report.parent / "msi-footprint-logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    def finish(name: str, status: str, detail: str) -> None:
        steps[name] = {"status": status, "detail": detail[:900]}
        ok = list(steps) == list(STEPS) and all(s["status"] == "pass" for s in steps.values())
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps({"schema": SCHEMA, "commit": commit, "version": version, "sha256": digest,
                                      "os_build": platform.version(), "steps": steps, "ok": ok},
                                     indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")

    try:
        before = take_snapshot()
        stale = mentions_product(before)
        if stale:
            raise FootprintError(f"runner already carries SmoothCast hooks: {stale[:3]}")
        finish("baseline", "pass", "; ".join(f"{n}={len(before[n])}" for n in CATEGORIES))
        code = msiexec("/i", msi, log_dir / "install.log")
        if code not in (0, 3010):
            raise FootprintError(f"install returned {code}")
        installed = take_snapshot()
        changes = diff_snapshots(before, installed)
        if changes or mentions_product(installed):
            raise FootprintError(f"install changed system hooks: {json.dumps(changes)[:600]}")
        finish("install_adds_no_system_hook", "pass", "no firewall rule, service, task, Run key or Startup file")
        facts = read_shortcut()
        problems = check_shortcut(facts)
        if problems:
            raise FootprintError("; ".join(problems) + f" | {json.dumps(facts)[:300]}")
        finish("start_menu_shortcut_resolves", "pass",
               f"target {facts['target']}, working directory and icon correct")
        code = msiexec("/x", msi, log_dir / "uninstall.log")
        if code not in (0, 3010):
            raise FootprintError(f"uninstall returned {code}")
        removed = take_snapshot()
        changes = diff_snapshots(before, removed)
        if changes:
            raise FootprintError(f"uninstall left a different footprint: {json.dumps(changes)[:600]}")
        finish("uninstall_restores_baseline", "pass", "system hooks identical to the baseline")
    except Exception as exc:  # noqa: BLE001 - evidence must survive any harness fault
        pending = next((n for n in STEPS if n not in steps), STEPS[-1])
        finish(pending, "fail", f"{type(exc).__name__}: {exc}")
    return json.loads(report.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = run(args.candidate_dir, args.report, commit=smoke.source_commit(os.environ, "local"))
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "steps": {"preflight": {"status": "fail", "detail": str(exc)[:600]}}}
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("ok", "steps")}, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
