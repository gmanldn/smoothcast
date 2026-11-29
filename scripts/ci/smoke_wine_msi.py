"""Exercise the actual Windows MSI in a disposable Wine prefix; no GUI or receivers."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from msi_install_contract import InstallerError, verify_candidate
from smoke_windows_msi import (
    ROOT, _verified_payload_manifest, candidate_from, check_installed_payload,
)
from verify_frozen_artifact import check_project_legal


def require_hosted(env: dict[str, str]) -> None:
    required = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                "RUNNER_OS": "Linux", "SMOOTHCAST_TEST_CONTEXT": "1"}
    if (sys.platform != "linux" or any(env.get(k) != v for k, v in required.items())
            or not env.get("DISPLAY", "").startswith(":")
            or not re.fullmatch(r"[0-9a-f]{40}", env.get("GITHUB_SHA", ""))):
        raise InstallerError("Wine test requires isolated hosted Linux with Xvfb and exact SHA")


def wine_environment(root: Path, parent: dict[str, str]) -> dict[str, str]:
    home = root / "home"
    home.mkdir()
    env = {k: parent[k] for k in ("PATH", "DISPLAY", "XAUTHORITY", "LANG")
           if k in parent}
    env.update(HOME=str(home), WINEPREFIX=str(root / "prefix"), WINEARCH="win64",
               XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"),
               XDG_CACHE_HOME=str(home / ".cache"), WINEDLLOVERRIDES="mscoree,mshtml=",
               WINEDEBUG="-all", SMOOTHCAST_TEST_CONTEXT="1")
    return env


def run(args: list[str], env: dict[str, str], cwd: Path, timeout: int = 120) -> str:
    result = subprocess.run(args, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, errors="replace",
                            timeout=timeout, check=False)
    if result.returncode:
        raise InstallerError(f"{args[:2]} failed ({result.returncode}): "
                             f"{(result.stderr or result.stdout)[-1500:]}")
    return result.stdout.strip()


def windows_path(path: Path, env: dict[str, str], cwd: Path) -> str:
    result = run(["winepath", "-w", str(path.resolve())], env, cwd)
    if not re.fullmatch(r"[A-Za-z]:\\[^\r\n]+", result):
        raise InstallerError("Wine path translation failed")
    return result


def appdata(name: str, env: dict[str, str], cwd: Path) -> Path:
    value = run(["wine", "cmd", "/d", "/c", f"echo %{name}%"], env, cwd)
    result = Path(run(["winepath", "-u", value], env, cwd)).resolve()
    if not result.is_relative_to(Path(env["WINEPREFIX"]).resolve()):
        raise InstallerError("Wine application data escaped the disposable prefix")
    return result


def smoke(directory: Path, report: Path) -> None:
    steps: dict[str, str] = {}
    evidence = {"source_commit": os.environ.get("GITHUB_SHA"), "target": "Wine / hosted Linux",
                "steps": steps, "result": "fail", "physical_gui_cast": "untested"}
    report.parent.mkdir(parents=True, exist_ok=True)
    try:
        require_hosted(dict(os.environ))
        msi, digest, version = candidate_from(directory)
        manifest = _verified_payload_manifest(directory, version)
        evidence.update(version=version, sha256=digest)
        steps["preflight"] = "pass"
        with tempfile.TemporaryDirectory(prefix="smoothcast-wine-") as temp:
            root = Path(temp)
            env = wine_environment(root, dict(os.environ))
            try:
                evidence["wine_version"] = run(["wine", "--version"], env, root)
                run(["wineboot", "-u"], env, root)
                run(["wine", "reg", "add", r"HKCU\Software\Wine", "/v", "Version",
                     "/t", "REG_SZ", "/d", "win10", "/f"], env, root)
                install = appdata("LOCALAPPDATA", env, root) / "Programs" / "SmoothCast"
                shortcut = (appdata("APPDATA", env, root) / "Microsoft" / "Windows" /
                            "Start Menu" / "Programs" / "SmoothCast" / "SmoothCast.lnk")
                cli = install / "SmoothCastCLI.exe"
                gui = install / "SmoothCast.exe"
                if install.exists() or shortcut.exists():
                    raise InstallerError("Wine prefix is not clean")
                icon = ROOT / "src" / "smoothcast_assets" / "local.cast-control.png"
                icon_hash = hashlib.sha256(icon.read_bytes()).hexdigest()
                for step, flag in (("install", "/i"), ("repair", "/fa"),
                                   ("uninstall", "/x"), ("reinstall", "/i"),
                                   ("final_uninstall", "/x")):
                    steps[step] = "fail"
                    verify_candidate(msi, digest)
                    log = report.parent / f"wine-{step}.log"
                    run(["wine", "msiexec", flag, windows_path(msi, env, root),
                         "/qn", "/norestart", "/L*v", windows_path(log, env, root)],
                        env, root, timeout=300)
                    if flag == "/x":
                        if cli.exists() or gui.exists() or shortcut.exists():
                            raise InstallerError("Wine uninstall left executable or shortcut")
                    else:
                        if not all(p.is_file() for p in (cli, gui, shortcut)):
                            raise InstallerError("Wine install missing executable or shortcut")
                        check_installed_payload(install, manifest)
                        check_project_legal(cli)
                        executable = windows_path(cli, env, root)
                        for args, expected in ((["--version"], "SmoothCast v" + version),
                                               (["--_smoothcast-package-check"], icon_hash)):
                            if run(["wine", executable, *args], env, root) != expected:
                                raise InstallerError(f"Wine CLI {args[0]} output mismatch")
                        if step == "install":
                            cli.unlink()
                    steps[step] = "pass"
            finally:
                if Path(env["WINEPREFIX"]).exists():
                    run(["wineserver", "-k"], env, root, timeout=30)
                    run(["wineserver", "-w"], env, root, timeout=30)
        evidence["result"] = "pass"
    finally:
        report.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    try:
        smoke(args.candidate_dir.resolve(), args.report.resolve())
    except (InstallerError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Wine MSI lifecycle failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
