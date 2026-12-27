"""Permanent receiver-control fence for test processes, including child interpreters.

Unlike a per-test socket monkeypatch, audit events cover connect_ex, saved
socket method references, collection and late background workers. This is
defence in depth, not an OS network namespace or a hostile-code sandbox.
"""
from __future__ import annotations

# Every test child runs this at interpreter start, so only builtins are imported
# here; a ``-O`` child compiles anything else from source on a cold cache.
import _socket
import os
import sys

TYPE_CHECKING = False
if TYPE_CHECKING:
    from pathlib import Path

_INSTALLED = False


def _loopback(host):
    if host == "localhost":
        return True
    if not isinstance(host, str):
        return False
    import ipaddress
    try:
        address = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback


def _native_catt(executable, argv):
    def basename(value):
        return os.fsdecode(value).replace("\\", "/").rsplit("/", 1)[-1].casefold()
    names = {"catt", "catt.exe", "catt-script.py"}
    if executable is not None and basename(executable) in names:
        return True
    if not isinstance(argv, (list, tuple)):
        return False
    words = [os.fsdecode(arg) for arg in argv if isinstance(arg, (str, bytes, os.PathLike))]
    return bool(words and (basename(words[0]) in names
                or (len(words) > 1 and basename(words[1]) in names)
                or "--_smoothcast-catt" in words
                or any(a == "-m" and b in {"catt", "catt.cli"} for a, b in zip(words, words[1:]))))


def _hosted_catt_contract():
    # The existing native catt contract is restricted to hosted CI, never an
    # ordinary workstation test run. It deliberately discovers a loopback fake.
    return (os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("SMOOTHCAST_RUN_CATT_CONTRACT") == "1")


def guard(event, args):
    if event == "socket.connect":
        sock, address = args[:2]
        if (sock.family in (_socket.AF_INET, _socket.AF_INET6)
                and sock.type & _socket.SOCK_STREAM
                and isinstance(address, tuple) and not _loopback(address[0])):
            raise PermissionError("hermetic test guard: real receiver/network TCP connection refused")
    elif event == "subprocess.Popen":
        executable, argv = args[:2]
        if _native_catt(executable, argv) and not _hosted_catt_contract():
            raise PermissionError("hermetic test guard: native catt refused; use a loopback fake")


def install():
    global _INSTALLED
    if not _INSTALLED:
        sys.addaudithook(guard)
        _INSTALLED = True


def install_child(directory: Path):
    """Prepare a private sitecustomize before launching a Python test child."""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "receiver_test_fence.py"
    with open(__file__, "rb") as source:
        target.write_bytes(source.read())
    site = directory / "sitecustomize.py"
    site.write_text("from receiver_test_fence import install\ninstall()\n", encoding="utf-8")
