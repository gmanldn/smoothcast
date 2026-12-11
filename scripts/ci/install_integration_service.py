#!/usr/bin/env python3
"""Install a persistent, isolated Linux user integration coordinator (#2075).

Run once on a trusted development host with Git 2.38+, gh authenticated with
repository write access, and systemd --user available. No credentials are
copied or embedded. The existing distributed lease arbitrates multiple hosts.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

REMOTE = "https://github.com/gmanldn/smoothcast"
REPO = "gmanldn/smoothcast"
LABEL = "sc-integration-ready"
SERVICE = "smoothcast-integration.service"
ROOT = Path.home() / ".local/share/smoothcast-integration"
CLONE = ROOT / "repo"
UNIT = """[Unit]
Description=SmoothCast serial integration coordinator
After=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 -u "%h/.local/share/smoothcast-integration/launch.py" --run
Restart=always
RestartSec=60
Environment=GH_PROMPT_DISABLED=1
Environment=GIT_TERMINAL_PROMPT=0
TimeoutStopSec=60
StandardOutput=journal
StandardError=journal
NoNewPrivileges=true
UMask=0077

[Install]
WantedBy=default.target
"""


def run(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(args, cwd=cwd, text=True, capture_output=True,
                            timeout=300, check=False)
    if result.returncode:
        raise RuntimeError(f"{args[0]} {args[1]} failed (exit {result.returncode})")
    return result.stdout.strip()


def check_tools() -> None:
    if sys.platform != "linux" or os.getuid() == 0:
        raise RuntimeError("run as an ordinary Linux user, not root")
    if not all(shutil.which(x) for x in ("git", "gh", "systemctl", "loginctl")):
        raise RuntimeError("git, gh, systemctl and loginctl must be installed")
    version = re.search(r"(\d+)\.(\d+)", run("git", "--version"))
    if not version or tuple(map(int, version.groups())) < (2, 38):
        raise RuntimeError("Git 2.38 or newer is required")
    check_github_access()


def check_github_access() -> None:
    """Check the active credential, not stale secondary gh accounts."""
    try:
        login = run("gh", "api", "--hostname", "github.com", "user", "--jq", ".login")
    except RuntimeError:
        raise RuntimeError("GitHub API authentication unavailable; check gh login in the "
                           "systemd user environment (desktop keyring may be locked)") from None
    if not login or login == "null":
        raise RuntimeError("GitHub API returned no authenticated identity")
    try:
        push = run("gh", "api", "--hostname", "github.com", f"repos/{REPO}",
                   "--jq", ".permissions.push")
    except RuntimeError:
        raise RuntimeError("GitHub repository access unavailable; check network and "
                           "active account permissions") from None
    if push != "true":
        raise RuntimeError("Active GitHub account lacks repository push permission")


def ensure_boot() -> None:
    """Keep the user manager running before login, without elevating the installer."""
    uid = str(os.getuid())
    query = ("loginctl", "show-user", uid, "--property=Linger", "--value")
    if run(*query) == "yes":
        return
    try:
        run("loginctl", "--no-ask-password", "enable-linger", uid)
        if run(*query) == "yes":
            return
    except RuntimeError:
        pass
    raise RuntimeError('Boot startup requires lingering; run sudo loginctl enable-linger "$USER" '
                       "as the service owner, then rerun this installer")


def ensure_label() -> None:
    def exists() -> bool:
        rows = json.loads(run("gh", "label", "list", "--repo", REPO,
                              "--search", LABEL, "--json", "name", "--limit", "100"))
        return any(row.get("name") == LABEL for row in rows)

    if not exists():
        try:
            run("gh", "label", "create", LABEL, "--repo", REPO,
                "--description", "Explicit handoff to the serial integration worker",
                "--color", "1D76DB")
        except RuntimeError:
            if not exists():
                raise


def check_clone() -> None:
    if CLONE.is_symlink() or not (CLONE / ".git").is_dir():
        raise RuntimeError("dedicated coordinator clone missing or invalid")
    if run("git", "remote", "get-url", "origin", cwd=CLONE) not in (REMOTE, REMOTE + ".git"):
        raise RuntimeError("coordinator origin is not canonical SmoothCast")
    if run("git", "status", "--porcelain", "--untracked-files=all", cwd=CLONE):
        raise RuntimeError("coordinator clone is dirty; preserve it and repair manually")


def atomic_text(path: Path, text: str) -> None:
    import tempfile
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".smoothcast-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def install() -> None:
    check_tools()
    run("systemctl", "--user", "show-environment")
    ensure_boot()
    ensure_label()
    ROOT.mkdir(parents=True, exist_ok=True)
    if not CLONE.exists():
        run("git", "clone", "--single-branch", "--branch", "develop",
            REMOTE, str(CLONE))
    check_clone()
    # Override credential helpers only in this dedicated clone. gh retrieves
    # the existing user's credential; no plaintext token is written here.
    run("git", "config", "--local", "--replace-all", "credential.helper", "", cwd=CLONE)
    run("git", "config", "--local", "--add", "credential.helper",
        "!gh auth git-credential", cwd=CLONE)
    atomic_text(ROOT / "launch.py", Path(__file__).read_text(encoding="utf-8"))
    atomic_text(Path.home() / ".config/systemd/user" / SERVICE, UNIT)
    run("systemctl", "--user", "daemon-reload")
    run("systemctl", "--user", "enable", SERVICE)
    # Enable --now alone does not reload a running launcher on reinstall.
    run("systemctl", "--user", "restart", SERVICE)
    run("systemctl", "--user", "is-enabled", SERVICE)
    print("Coordinator enabled at boot; logs: journalctl --user -u " + SERVICE + " -f")
    print("Verify service health after reboot; enabled does not imply authenticated.")
    print("If authentication fails at boot, check GitHub access via systemd-run --user; "
          "an interactive shell may use different credentials.")
    print("To refresh the trusted coordinator after updates: systemctl --user restart " + SERVICE)


def launch() -> None:
    os.environ["GH_PROMPT_DISABLED"] = "1"
    os.environ["GIT_TERMINAL_PROMPT"] = "0"
    check_tools()
    check_clone()
    run("git", "fetch", "--no-tags", "origin",
        "+refs/heads/develop:refs/remotes/origin/develop", cwd=CLONE)
    run("git", "-c", "core.hooksPath=/dev/null", "checkout", "--detach",
        "origin/develop", cwd=CLONE)
    check_clone()
    os.chdir(CLONE)
    os.environ["SC_INTEGRATION_SERVICE_REFRESH"] = "1"
    os.execv(sys.executable, [sys.executable, "-B", "scripts/ci/integration_queue.py",
                             "--apply", "--watch"])


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--run"]:
            launch()
        elif not sys.argv[1:]:
            install()
        else:
            raise RuntimeError("usage: install_integration_service.py [--run]")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Coordinator refused: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
