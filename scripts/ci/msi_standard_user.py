#!/usr/bin/env python3
"""Install, run and remove the exact MSI as a real standard (non-admin) user (#532).

Creates a throwaway local account with a non-ASCII name and a fresh profile on a
disposable CI worker, runs ``msiexec`` as that account with no elevation, checks
the per-user payload, runs the installed CLI as that user, uninstalls, and
deletes the account. Windows only; refuses any machine that is not disposable CI.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import smoke_windows_msi as smoke  # noqa: E402

SCHEMA = "smoothcast-windows-msi-standard-user/1"
USER = "Zoë Ünï"          # non-ASCII, with a space; a local account name (<= 20 chars)
STEPS = ("account_is_standard", "install_as_standard_user", "installed_cli_runs_as_standard_user",
         "uninstall_as_standard_user")


class StandardUserError(RuntimeError):
    pass


def powershell(script: str, *, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=timeout, check=False)


def quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


PWSH = shutil.which("pwsh") or r"C:\Program Files\PowerShell\7\pwsh.exe"


def encoded(script: str) -> str:
    """``-EncodedCommand`` argument: no quoting layer between us and PowerShell."""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def task_script(password: str, exe: str, argument: str, timeout: int) -> str:
    """PowerShell run by the admin worker: run ``exe argument`` as the account in a real
    logon session (clean environment and profile), wait, print the process exit code.

    ``Start-Process -Credential`` is not used: the child inherits the runner's
    environment, so Windows resolves the account's folders to the runner's profile."""
    return (
        "$ErrorActionPreference = 'Stop'; $n = 'SmoothCastStd' + [guid]::NewGuid().ToString('N'); "
        f"$a = New-ScheduledTaskAction -Execute {quote(exe)} -Argument {quote(argument)}; "
        f"$u = $env:COMPUTERNAME + '\\' + {quote(USER)}; "
        f"Register-ScheduledTask -TaskName $n -Action $a -User $u -Password {quote(password)} "
        "-RunLevel Limited -Force | Out-Null; "
        "try { Start-ScheduledTask -TaskName $n; "
        f"$end = (Get-Date).AddSeconds({timeout}); $seen = $false; "
        "do { Start-Sleep -Milliseconds 400; $i = Get-ScheduledTaskInfo -TaskName $n; "
        "$s = (Get-ScheduledTask -TaskName $n).State; if ($s -eq 'Running') { $seen = $true }; "
        "$done = ($s -ne 'Running') -and ($seen -or $i.LastTaskResult -ne 267011) } "
        "until ($done -or (Get-Date) -gt $end); "
        "if (-not $done) { \"timeout state=$s lastresult=$($i.LastTaskResult)\"; exit 9 }; $i.LastTaskResult } "
        "finally { Unregister-ScheduledTask -TaskName $n -Confirm:$false -ErrorAction SilentlyContinue }")


def run_as_user(password: str, exe: str, args: list[str], *, timeout: int = 900) -> int:
    done = powershell(task_script(password, exe, subprocess.list2cmdline(args), timeout),
                      timeout=timeout + 120)
    last = (done.stdout.strip().splitlines() or [""])[-1]
    if done.returncode or not last.lstrip("-").isdigit():
        raise StandardUserError(f"could not run {Path(exe).name} as the standard user "
                                f"(pwsh exit {done.returncode}): "
                                f"{(done.stdout + ' ' + done.stderr).strip()[:400]}")
    return int(last)


def run_script_as_user(password: str, script: str, out: Path, *, timeout: int = 90) -> int:
    """Run PowerShell ``script`` as the account; its output is written to ``out`` as UTF-8."""
    wrapped = (f"$ErrorActionPreference = 'Stop'; & {{ {script} }} | "
               f"Out-File -LiteralPath {quote(str(out))} -Encoding utf8")
    return run_as_user(password, PWSH, ["-NoLogo", "-NoProfile", "-NonInteractive",
                                        "-EncodedCommand", encoded(wrapped)], timeout=timeout)


def text_of(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


def record(*, commit: str, version: str | None, sha256: str | None, os_build: str,
           steps: dict[str, dict]) -> dict:
    return {"schema": SCHEMA, "commit": commit, "version": version, "sha256": sha256,
            "os_build": os_build, "steps": steps, "account": USER,
            "ok": list(steps) == list(STEPS) and all(s["status"] == "pass" for s in steps.values())}


def run(directory: Path, report: Path, *, commit: str) -> dict:
    smoke.require_disposable(dict(os.environ), platform.system())
    steps: dict[str, dict] = {}
    msi, digest, version = smoke.candidate_from(directory)
    manifest = smoke._verified_payload_manifest(directory, version)
    # 14 characters is the longest `net user` accepts without an interactive prompt;
    # upper, lower, digit and symbol satisfy the complexity policy. Throwaway, never logged.
    password = "Sc!" + secrets.token_hex(5) + "Z"
    public = Path(os.environ.get("PUBLIC", r"C:\Users\Public"))
    work = Path(tempfile.mkdtemp(prefix="smoothcast-std-", dir=public))
    created = False

    def finish(name: str, status: str, detail: str) -> None:
        steps[name] = {"status": status, "detail": detail[:900]}
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(record(commit=commit, version=version, sha256=digest,
                                            os_build=platform.version(), steps=steps),
                                     indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")

    try:
        shutil.copy2(msi, work / msi.name)
        log_dir = report.parent / "msi-standard-user-logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        add = subprocess.run(["net", "user", USER, password, "/add", "/expires:never"],
                             capture_output=True, text=True, timeout=60, check=False)
        if add.returncode:
            raise StandardUserError(f"could not create the test account: {add.stdout.strip()[:200]}")
        created = True
        probe = work / "probe.txt"
        script = ("$w=[Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent();"
                  "'admin=' + $w.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) + [Environment]::NewLine;"
                  "'local=' + [Environment]::GetFolderPath('LocalApplicationData') + [Environment]::NewLine;"
                  "'user=' + [Environment]::UserName + [Environment]::NewLine")
        code = run_script_as_user(password, script, probe)
        facts = dict(line.split("=", 1) for line in text_of(probe).lstrip("\ufeff").splitlines()
                     if "=" in line)
        if code or facts.get("admin") != "False" or facts.get("user") != USER \
                or USER not in facts.get("local", ""):
            raise StandardUserError(f"account is not a clean standard user: {code} {facts}")
        install = Path(facts["local"]) / "Programs" / "SmoothCast"
        finish("account_is_standard", "pass",
               f"not an administrator; profile {facts['local']} holds the non-ASCII name")

        log = work / "install.log"
        code = run_as_user(password, "msiexec.exe",
                           ["/i", str(work / msi.name), "/qn", "/norestart", "/L*v", str(log)])
        shutil.copy2(log, log_dir / "install_as_standard_user.log") if log.exists() else None
        if code:
            raise StandardUserError(f"msiexec as the standard user returned {code}")
        smoke.check_installed_payload(install, manifest)
        finish("install_as_standard_user", "pass",
               f"exit 0 without elevation; payload byte-exact under {install}")

        cli = install / "SmoothCastCLI.exe"
        version_out = work / "version.txt"
        code = run_script_as_user(password, f"& {quote(str(cli))} --version; if ($LASTEXITCODE) "
                                  "{ exit $LASTEXITCODE }", version_out, timeout=120)
        if code or version not in text_of(version_out):
            raise StandardUserError(f"installed CLI as the standard user: exit {code}, "
                                    f"output {text_of(version_out).strip()[:120]!r}")
        finish("installed_cli_runs_as_standard_user", "pass", f"--version reported {version}")

        ulog = work / "uninstall.log"
        code = run_as_user(password, "msiexec.exe",
                           ["/x", str(work / msi.name), "/qn", "/norestart", "/L*v", str(ulog)])
        shutil.copy2(ulog, log_dir / "uninstall_as_standard_user.log") if ulog.exists() else None
        files = [p for p in install.rglob("*") if p.is_file()] if install.exists() else []
        if code or files:
            raise StandardUserError(f"uninstall as the standard user: exit {code}, "
                                    f"{len(files)} files left")
        finish("uninstall_as_standard_user", "pass", "exit 0; no application file left")
    except Exception as exc:  # noqa: BLE001 - evidence must survive any harness fault
        pending = next((n for n in STEPS if n not in steps), STEPS[-1])
        finish(pending, "fail", f"{type(exc).__name__}: {exc}")
    finally:
        if created:
            subprocess.run(["net", "user", USER, "/delete"], capture_output=True, timeout=60, check=False)
        shutil.rmtree(work, ignore_errors=True)
    return json.loads(report.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    commit = os.environ.get("GITHUB_SHA", "local")
    try:
        result = run(args.candidate_dir, args.report, commit=commit)
    except Exception as exc:  # noqa: BLE001
        result = record(commit=commit, version=None, sha256=None, os_build=platform.version(),
                        steps={"preflight": {"status": "fail", "detail": str(exc)[:600]}})
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("ok", "steps")}, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
