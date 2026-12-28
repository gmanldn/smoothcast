"""Explicitly authorised provisioning of the Linux port-80 listener helper.

The compiler never runs as root. Only fixed native install/capability operations
run with admin consent; the application and interpreter remain unprivileged.
"""
from __future__ import annotations

import os
from pathlib import Path
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile

HELPER = Path("/usr/libexec/smoothcast/lan-bind-v2")
CHOICE = ".smoothcast-lan-bind-v2-declined"
TOOLS_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"


def _root_owned(path: Path, *, directory: bool) -> bool:
    try:
        info = path.lstat()
        return (info.st_uid == 0 and not info.st_mode & 0o022
                and (stat.S_ISDIR(info.st_mode) if directory else
                     stat.S_ISREG(info.st_mode) and not info.st_mode & 0o6000))
    except OSError:
        return False


def _safe_ancestors(path: Path) -> bool:
    """Existing ancestors must be root-owned, real directories."""
    return all(not (parent.exists() or parent.is_symlink())
               or _root_owned(parent, directory=True) for parent in path.parents)


def _tool(name: str) -> str:
    path = shutil.which(name, path=TOOLS_PATH)
    if not path:
        raise RuntimeError(f"Required system tool is missing: {name}")
    real = Path(path).resolve()
    if not _safe_ancestors(real) or not _root_owned(real, directory=False):
        # sudo itself is normally setuid; it is handled separately below.
        raise RuntimeError(f"Untrusted system tool: {name}")
    return str(real)


def _admin(command: list[str]) -> None:
    if os.geteuid() != 0:
        sudo = Path("/usr/bin/sudo")
        info = sudo.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or not _safe_ancestors(sudo)):
            raise RuntimeError("Untrusted sudo executable")
        command = [str(sudo), "--", *command]
    subprocess.run(command, check=True, timeout=120)


def helper_status() -> str:
    """Read-only, fixed-path diagnostic; never execute the helper or elevate."""
    if not sys.platform.startswith("linux"):
        return "unsupported_platform"
    if not (HELPER.exists() or HELPER.is_symlink()):
        return "missing_helper"
    if not _safe_ancestors(HELPER) or not _root_owned(HELPER, directory=False):
        return "untrusted_helper"
    if not os.access(HELPER, os.X_OK):
        return "not_executable"
    try:
        getcap = _tool("getcap")
    except (OSError, RuntimeError):
        return "capability_tool_unavailable"
    try:
        result = subprocess.run([getcap, str(HELPER)], capture_output=True,
                                text=True, encoding="utf-8", errors="replace",
                                check=True, timeout=5)
        return ("ready" if result.stdout.strip() == f"{HELPER} cap_net_bind_service=ep"
                else "capability_mismatch")
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return "capability_check_failed"


def ready() -> bool:
    """Verify the fixed helper's owner, directory trust and exact capability."""
    return helper_status() == "ready"


def provision(source: Path) -> None:
    """Install once; never replace an existing unknown or incompatible binary."""
    if not sys.platform.startswith("linux"):
        raise RuntimeError("Linux port-80 provisioning is not available on this platform")
    if ready():
        return
    if HELPER.exists() or HELPER.is_symlink():
        raise RuntimeError("Existing port-80 helper is not verified; administrator review required")
    if not _safe_ancestors(HELPER):
        raise RuntimeError("Unsafe port-80 helper directory")
    compiler = _tool("cc")
    install, setcap, link, remove = (_tool(name) for name in ("install", "setcap", "ln", "rm"))
    getcap = _tool("getcap")
    with tempfile.TemporaryDirectory(prefix="smoothcast-lan80-") as temporary:
        binary = Path(temporary) / "lan80-bind"
        subprocess.run([compiler, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                        "-fstack-protector-strong", "-D_FORTIFY_SOURCE=2", "-fPIE", "-pie",
                        "-Wl,-z,relro,-z,now", "-o", str(binary), str(source)],
                       check=True, timeout=60, env={"PATH": TOOLS_PATH})
        _admin([install, "-d", "-o", "root", "-g", "root", "-m", "0755", str(HELPER.parent)])
        if not _safe_ancestors(HELPER) or not _root_owned(HELPER.parent, directory=True):
            raise RuntimeError("Helper directory is not protected")
        staged = HELPER.with_name(".lan80-" + secrets.token_hex(16))
        try:
            _admin([install, "-o", "root", "-g", "root", "-m", "0755", str(binary), str(staged)])
            if not _root_owned(staged, directory=False):
                raise RuntimeError("Staged helper is not protected")
            # Apply the sole capability only to the now root-owned binary.
            _admin([setcap, "cap_net_bind_service=ep", str(staged)])
            result = subprocess.run([getcap, str(staged)], capture_output=True, text=True,
                                    encoding="utf-8", errors="replace",
                                    check=True, timeout=5)
            if result.stdout.strip() != f"{staged} cap_net_bind_service=ep":
                raise RuntimeError("Staged helper capability is not verified")
            # Atomic no-clobber publication; a concurrent installer cannot be overwritten.
            _admin([link, "-T", str(staged), str(HELPER)])
        finally:
            _admin([remove, "-f", "--", str(staged)])
    if not ready():
        raise RuntimeError("Installed helper is not verified")


def offer(root: Path, *, interactive=None, ask=None, retry_declined=False) -> None:
    """Ask separately from persistent-node consent; never elevate unattended."""
    if (not sys.platform.startswith("linux") or (root / ".git").exists()
            or os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1"):
        return
    if interactive is None:
        interactive = bool(sys.stdin and sys.stdin.isatty())
    if not interactive or ready():
        return
    choice = root / CHOICE
    if choice.is_symlink() or (choice.exists() and not retry_declined):
        return
    if choice.exists():
        try:
            if not choice.is_file() or choice.stat().st_size > 32 or choice.read_text(encoding="utf-8").strip() != "declined":
                return
        except (OSError, ValueError):
            return
    ask = input if ask is None else ask
    print("SmoothCast: enable http://smoothcast.local/ and http://superquiz.local/ without typing a port? "
          "Linux requires administrator permission for a small fixed-function listener (TCP 80 and 666–675). "
          "The application stays unprivileged. Other users on this LAN can open the room.",
          file=sys.stderr, flush=True)
    try:
        answer = ask("Install the restricted LAN listener helper? [y/N] ").strip().lower()
    except EOFError:
        return
    if answer not in ("y", "yes"):
        if answer in ("", "n", "no"):
            try:
                with choice.open("x", encoding="utf-8") as handle:
                    handle.write("declined\n")
            except OSError:
                pass
        return
    try:
        provision(root / "setup" / "lan80_bind.c")
        print("SmoothCast: port-80 helper provisioned; portless LAN access still needs verification.",
              file=sys.stderr, flush=True)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"SmoothCast: port-80 provisioning failed ({exc}); use the displayed explicit room URL.",
              file=sys.stderr, flush=True)


if __name__ == "__main__":
    # Manual recovery after a declined offer. This still requires explicit consent.
    root = Path(__file__).resolve().parents[1]
    if sys.argv[1:] == ["--status"]:
        status = helper_status()
        print(f"SmoothCast LAN helper: {status}")
        if status == "capability_tool_unavailable":
            print("Install libcap2-bin on Debian/Ubuntu, then retry this read-only check.")
        raise SystemExit(0 if status == "ready" else 1)
    if sys.argv[1:] not in ([], ["--offer"]) or not (sys.stdin and sys.stdin.isatty()):
        raise SystemExit("Run this installed script interactively to authorise LAN listener provisioning.")
    offer(root, retry_declined=True)
    raise SystemExit(0 if ready() else 1)
