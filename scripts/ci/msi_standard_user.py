#!/usr/bin/env python3
"""Install, run and remove the exact MSI as a real standard (non-admin) user (#532).

Creates a throwaway local account with a non-ASCII name and a fresh profile on a
disposable CI worker, runs ``msiexec`` as that account with no elevation, checks
the per-user payload, runs the installed CLI as that user, uninstalls, and
deletes the account. Windows only; refuses any machine that is not disposable CI.
"""
from __future__ import annotations

import argparse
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


LOCAL_ACCOUNT = quote(".\\" + USER)
PUBLIC = os.environ.get("PUBLIC") or r"C:\Users\Public"
# Bare name on purpose: a credentialed launch of a full path containing spaces
# ("C:\\Program Files\\PowerShell\\7\\pwsh.exe") fails with "The parameter is incorrect".
PWSH = "pwsh"


def throwaway_password() -> str:
    """A 14-character password that fits `net user` without a prompt (<= 14) and meets the
    upper/lower/digit/symbol complexity policy. Throwaway; never logged."""
    return "Sc!" + secrets.token_hex(5) + "Z"


def launch_script(password: str, exe: str, args: list[str], timeout: int) -> str:
    """PowerShell run by the admin worker: start ``exe args`` as the account with its
    profile loaded, wait, and print the process exit code (-1 on timeout)."""
    argument = ",".join(quote(a) for a in args)
    return (
        f"$pw = ConvertTo-SecureString {quote(password)} -AsPlainText -Force; "
        "$cred = New-Object System.Management.Automation.PSCredential("
        f"{LOCAL_ACCOUNT}, $pw); "
        f"$o = Join-Path {quote(PUBLIC)} ('std-' + [guid]::NewGuid().ToString('N')); "
        f"$p = Start-Process -FilePath {quote(exe)} -ArgumentList @({argument}) -Credential $cred "
        f"-LoadUserProfile -WorkingDirectory {quote(PUBLIC)} "
        "-RedirectStandardOutput ($o + '.out') -RedirectStandardError ($o + '.err') -PassThru; "
        f"$r = if ($p.WaitForExit({timeout * 1000})) {{ $p.ExitCode }} else {{ $p.Kill(); -1 }}; "
        "Remove-Item ($o + '.out'), ($o + '.err') -ErrorAction SilentlyContinue; $r")


def run_as_user(password: str, exe: str, args: list[str], *, timeout: int = 900) -> int:
    done = powershell(launch_script(password, exe, args, timeout), timeout=timeout + 120)
    last = (done.stdout.strip().splitlines() or [""])[-1]
    if done.returncode or not last.lstrip("-").isdigit() or last == "-1":
        raise StandardUserError(f"could not run {Path(exe).name} as the standard user "
                                f"(pwsh exit {done.returncode}, result {last!r}): "
                                f"{(done.stdout + ' ' + done.stderr).strip()[:400]}")
    return int(last)


def profile_environment(profile: str) -> str:
    """PowerShell that points the per-user variables at the account's own profile.

    ``Start-Process -Credential`` leaves the child with the runner's environment,
    so without this Windows resolves the account's folders to the runner's profile."""
    return ("$env:USERPROFILE = " + quote(profile) + "; "
            "$env:LOCALAPPDATA = " + quote(profile + "\\AppData\\Local") + "; "
            "$env:APPDATA = " + quote(profile + "\\AppData\\Roaming") + "; "
            "$env:TEMP = " + quote(profile + "\\AppData\\Local\\Temp") + "; $env:TMP = $env:TEMP; ")


def run_script_as_user(password: str, script: str, out: Path | None, *, profile: str = "",
                       timeout: int = 90) -> int:
    """Run PowerShell ``script`` as the account; its output goes to ``out`` as UTF-8.

    The account's exit code is ``$LASTEXITCODE`` after ``script`` (no ``exit`` inside it,
    which would end PowerShell before ``Out-File`` flushes). ``profile`` pins the environment."""
    body = (profile_environment(profile) if profile else "") + script
    sink = f" | Out-File -LiteralPath {quote(str(out))} -Encoding utf8" if out else ""
    path = Path(PUBLIC) / f"std-{secrets.token_hex(8)}.ps1"
    problem = path.with_suffix(".problem.txt")
    wrapped = (f"$ErrorActionPreference = 'Stop'; try {{ & {{ {body} }}{sink} }} catch {{ "
               f"($_ | Out-String) | Out-File -LiteralPath {quote(str(problem))} -Encoding utf8; "
               "exit 99 }; exit $LASTEXITCODE")
    # A script file, not -Command/-EncodedCommand: CreateProcessWithLogonW rejects a command
    # line over 1,024 characters with "The parameter is incorrect" (native evidence).
    path.write_text(wrapped, encoding="utf-8-sig")
    try:
        code = run_as_user(password, PWSH, ["-NoLogo", "-NoProfile", "-NonInteractive",
                                            "-ExecutionPolicy", "Bypass", "-File", str(path)],
                           timeout=timeout)
        if code and problem.exists():
            raise StandardUserError(f"script failed as the standard user: "
                                    f"{problem.read_text(encoding='utf-8-sig', errors='replace').strip()[:500]}")
        return code
    finally:
        path.unlink(missing_ok=True)
        problem.unlink(missing_ok=True)


def profile_of_account() -> str:
    """The account's profile folder as Windows records it (exists after a first launch)."""
    script = ("$sid = (New-Object Security.Principal.NTAccount($env:COMPUTERNAME, "
              f"{quote(USER)})).Translate([Security.Principal.SecurityIdentifier]).Value; "
              "(Get-CimInstance Win32_UserProfile -Filter \"SID='$sid'\").LocalPath")
    done = powershell(script, timeout=60)
    path = (done.stdout.strip().splitlines() or [""])[-1]
    if done.returncode or not path:
        raise StandardUserError(f"no profile recorded for the standard user: {done.stderr.strip()[:200]}")
    return path


POLICY_KEY = r"HKLM\SOFTWARE\Policies\Microsoft\Windows\Installer"


def set_installer_policy(value: str) -> str:
    """Set the machine DisableMSI policy to ``value`` ("" removes it); returns the previous one."""
    query = subprocess.run(["reg", "query", POLICY_KEY, "/v", "DisableMSI"],
                           capture_output=True, text=True, timeout=30, check=False)
    previous = ""
    if query.returncode == 0:
        previous = (query.stdout.split()[-1:] or [""])[0]
        previous = str(int(previous, 16)) if previous.lower().startswith("0x") else previous
    args = (["reg", "add", POLICY_KEY, "/v", "DisableMSI", "/t", "REG_DWORD", "/d", value, "/f"]
            if value != "" else ["reg", "delete", POLICY_KEY, "/v", "DisableMSI", "/f"])
    done = subprocess.run(args, capture_output=True, text=True, timeout=30, check=False)
    if done.returncode and value != "":
        raise StandardUserError(f"could not set the Windows Installer policy: {done.stdout.strip()[:200]}")
    return previous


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
    password = throwaway_password()
    work = Path(tempfile.mkdtemp(prefix="smoothcast-std-", dir=PUBLIC))
    created = False
    policy_was: str | None = None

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
        # The hosted Windows Server image ships DisableMsi=1 ("managed apps only"), which
        # rejects any unmanaged MSI from a standard user with 1625 (native evidence). Windows
        # 10/11 client SKUs default to 0, so this disposable runner is set to the client default.
        policy_was = set_installer_policy("0")
        # The work folder was made by the runner administrator; the standard user needs
        # to read the MSI and write its logs and probe output there (native evidence:
        # "Access to the path ... probe.txt is denied").
        grant = subprocess.run(["icacls", str(work), "/grant", f"{USER}:(OI)(CI)M", "/T", "/Q"],
                               capture_output=True, text=True, timeout=60, check=False)
        if grant.returncode:
            raise StandardUserError(f"could not grant the work folder: {grant.stdout.strip()[:200]}")
        # First launch creates the profile; Windows then says where it put it.
        if run_script_as_user(password, "$null", None, timeout=180):
            raise StandardUserError("the new account could not start a process")
        profile = profile_of_account()
        probe = work / "probe.txt"
        script = ("$w=[Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent();"
                  "'admin=' + $w.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator);"
                  "'user=' + [Environment]::UserName;"
                  "'local=' + [Environment]::GetFolderPath('LocalApplicationData')")
        code = run_script_as_user(password, script, probe, profile=profile)
        facts = dict(line.split("=", 1) for line in text_of(probe).lstrip("\ufeff").splitlines()
                     if "=" in line)
        if (code or facts.get("admin") != "False" or facts.get("user") != USER
                or not facts.get("local", "").startswith(profile) or USER not in profile):
            raise StandardUserError(f"account is not a clean standard user: {code} {facts} {profile!r}")
        install = Path(profile) / "AppData" / "Local" / "Programs" / "smoothcast"
        finish("account_is_standard", "pass",
               f"not an administrator; profile {profile} carries the non-ASCII name")

        def msiexec(switch: str, log: Path) -> int:
            parts = ", ".join(quote(a) for a in (switch, str(work / msi.name), "/qn", "/norestart",
                                                "/L*v", str(log)))
            return run_script_as_user(
                password, "$p = Start-Process -FilePath msiexec.exe -ArgumentList @(" + parts
                + ") -Wait -PassThru; $global:LASTEXITCODE = $p.ExitCode", None, profile=profile,
                timeout=900)

        log = work / "install.log"
        code = msiexec("/i", log)
        if log.exists():
            shutil.copy2(log, log_dir / "install_as_standard_user.log")
        if code:
            raise StandardUserError(f"msiexec as the standard user returned {code}")
        smoke.check_installed_payload(install, manifest)
        finish("install_as_standard_user", "pass",
               f"exit 0 without elevation; payload byte-exact under {install}")

        cli = install / "SmoothCastCLI.exe"
        version_out = work / "version.txt"
        code = run_script_as_user(password, f"& {quote(str(cli))} --version",
                                  version_out, profile=profile, timeout=120)
        if code or version not in text_of(version_out):
            raise StandardUserError(f"installed CLI as the standard user: exit {code}, "
                                    f"output {text_of(version_out).strip()[:120]!r}")
        finish("installed_cli_runs_as_standard_user", "pass", f"--version reported {version}")

        ulog = work / "uninstall.log"
        code = msiexec("/x", ulog)
        if ulog.exists():
            shutil.copy2(ulog, log_dir / "uninstall_as_standard_user.log")
        files = [p for p in install.rglob("*") if p.is_file()] if install.exists() else []
        if code or files:
            raise StandardUserError(f"uninstall as the standard user: exit {code}, "
                                    f"{len(files)} files left")
        finish("uninstall_as_standard_user", "pass", "exit 0; no application file left")
    except Exception as exc:  # noqa: BLE001 - evidence must survive any harness fault
        pending = next((n for n in STEPS if n not in steps), STEPS[-1])
        finish(pending, "fail", f"{type(exc).__name__}: {exc}")
    finally:
        if policy_was is not None:
            set_installer_policy(policy_was)
        if created:
            subprocess.run(["net", "user", USER, "/delete"], capture_output=True, timeout=60, check=False)
        shutil.rmtree(work, ignore_errors=True)
    return json.loads(report.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    commit = smoke.source_commit(os.environ, "local")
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
