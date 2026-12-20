"""A headless e2e sandbox never reaches the LAN, and never outlives its test (#3616).

Sandboxed daemons used to join the owner's real house mesh: the mesh follows the
host's stable LAN address about 10 s after start (UDP 47602, multicast
239.255.83.67) unless ``mesh_enabled`` is false. Membership of a multicast group
needs a UDP socket bound off loopback, so "every inet socket of every sandbox
process is bound to loopback" rules out LAN binds and group joins alike. Linux
only: it reads /proc.
"""
from __future__ import annotations

import ipaddress
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import headless_e2e as e2e  # noqa: E402
import headless_mesh  # noqa: E402
from fakecast.receiver import FakeCastReceiver  # noqa: E402

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not Path("/proc/net/tcp").exists(), reason="reads Linux /proc")]

# Past the window after which the mesh would follow a stable LAN address, plus ticks.
MESH_WINDOW = headless_mesh.STABLE_SECONDS + 4.0


def _address(hex_addr: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    raw = bytes.fromhex(hex_addr)
    if len(raw) == 4:
        return ipaddress.IPv4Address(raw[::-1])
    words = b"".join(raw[i:i + 4][::-1] for i in range(0, 16, 4))
    v6 = ipaddress.IPv6Address(words)
    return v6.ipv4_mapped or v6


def _inet_sockets() -> dict[str, tuple[str, str]]:
    """inode -> (protocol, local address:port) for every inet socket on the host."""
    found = {}
    for proto in ("tcp", "tcp6", "udp", "udp6"):
        path = Path("/proc/net") / proto
        if not path.exists():
            continue
        for line in path.read_text().splitlines()[1:]:
            fields = line.split()
            host, port = fields[1].split(":")
            found[fields[9]] = (proto, f"{_address(host)}:{int(port, 16)}")
    return found


def _sandbox_sockets(root: Path) -> dict[int, list[tuple[str, str]]]:
    """pid -> inet sockets held by each process running out of *root*."""
    inet = _inet_sockets()
    marker = os.fsencode(str(root))
    held: dict[int, list[tuple[str, str]]] = {}
    for entry in Path("/proc").glob("[0-9]*"):
        if int(entry.name) == os.getpid() or not e2e._owned_by(entry, marker):
            continue
        try:
            links = [os.readlink(fd) for fd in (entry / "fd").iterdir()]
        except OSError:
            continue
        inodes = [link[8:-1] for link in links if link.startswith("socket:[")]
        held[int(entry.name)] = [inet[i] for i in inodes if i in inet]
    return held


def test_a_sandbox_daemon_binds_only_loopback_and_joins_no_mesh_or_multicast():
    sandbox = e2e.Sandbox()
    proc = None
    with FakeCastReceiver() as receiver:
        try:
            proc = sandbox.start_service(receiver.port)
            assert e2e.wait_for_socket(sandbox, proc, timeout=90), e2e.describe_failure(
                sandbox, proc, receiver)
            time.sleep(MESH_WINDOW)  # the mesh would have followed the LAN address by now
            held = _sandbox_sockets(sandbox.root)
            sockets = [(pid, proto, local) for pid, rows in held.items() for proto, local in rows]
            # The probe sees the daemon: its portal listens on the sandbox's loopback port.
            assert any(local == f"127.0.0.1:{sandbox.portal_port}" for _, _, local in sockets), held
            off_loopback = [(pid, proto, local) for pid, proto, local in sockets
                            if not ipaddress.ip_address(local.rsplit(":", 1)[0]).is_loopback]
            assert off_loopback == [], f"sandbox reaches the LAN: {off_loopback}"
        finally:
            if proc is not None:
                e2e.stop_process(proc)
            sandbox.close()
    # The daemon's command line never names the sandbox: close must still find it.
    marker = os.fsencode(str(sandbox.root))
    survivors = [entry.name for entry in Path("/proc").glob("[0-9]*")
                 if int(entry.name) != os.getpid() and e2e._owned_by(entry, marker)]
    detail = {}
    for pid in survivors:
        try:
            detail[pid] = (Path("/proc") / pid / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            detail[pid] = "<exited while inspecting>"
    assert survivors == [], f"sandbox processes outlived close: {detail}"


def test_a_sandbox_is_reaped_when_its_test_process_dies_without_close(tmp_path):
    """The watchdog kills what the sandbox started even when ``close`` never runs."""
    script = tmp_path / "owner.py"
    script.write_text(
        "import sys, time\n"
        f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
        "import headless_e2e as e2e, subprocess\n"
        "box = e2e.Sandbox()\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'],\n"
        "                         cwd=box.root, start_new_session=True)\n"
        "print(box.root, child.pid, flush=True)\n"
        "time.sleep(120)\n", encoding="utf-8")
    owner = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True)
    try:
        root, child = owner.stdout.readline().split()
        owner.kill()  # as the OOM reaper or a CI timeout would: no finaliser runs
        owner.wait(10)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and (Path(root).exists() or Path(f"/proc/{child}").exists()):
            time.sleep(0.2)
        assert not Path(f"/proc/{child}").exists(), "the sandbox's child outlived its test"
        assert not Path(root).exists(), "the sandbox root outlived its test"
    finally:
        owner.kill()
        owner.wait(10)


def test_reap_waits_for_killed_processes_and_catches_late_forks(tmp_path):
    """SIGKILL is asynchronous: ``reap`` returns only once nothing owned is left."""
    root = tmp_path / "box"
    root.mkdir()
    child = subprocess.Popen(
        [sys.executable, "-c",
         "import os, subprocess, sys, time\n"
         "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
         "time.sleep(60)\n"], cwd=root, start_new_session=True)
    try:
        time.sleep(0.5)  # let it fork its own child, also running out of root
        killed = e2e.reap(root)
        assert child.pid in killed
        marker = os.fsencode(str(root))
        left = [entry.name for entry in Path("/proc").glob("[0-9]*")
                if int(entry.name) != os.getpid() and e2e._owned_by(entry, marker)
                and not e2e._gone(int(entry.name))]
        assert left == [], left
    finally:
        child.kill()
        child.wait(10)
