#!/usr/bin/env python3
"""Opt-in Linux peer worker: rootless network namespace, deny-by-default nftables.

No host firewall changes or host port mappings. Only Ubuntu's packages start it
through a privileged helper (packaging/ubuntu/link_namespace.c). The trusted
namespace bootstrap is the only code with network-admin capability. The worker
starts only after the kernel installs the filter, in a nested user namespace
with no capabilities or ability to create further user namespaces.
"""
from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys

import link_sandbox_bwrap
from link_sandbox_bwrap import (ALTERNATIVES, ETC, SYSTEM_FOLDERS, StartUnknown, _venv_tool_mounts,
                                foreign_call, in_one_user_namespace, keep_apart, own_programs,
                                staging_folder, system_mounts)

# Conservative IPv4-only public unicast policy. IPv6 is entirely disabled here.
# Include transition, documentation, benchmarking, multicast and reserved ranges.
DENIED = (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
    "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
)
REQUIRED = ("bwrap", "unshare", "slirp4netns", "nft", "ip")
# Debian keeps nft here, outside an ordinary user's PATH; same folders as src/link_provision.py.
ADMIN_DIRS = ("/usr/sbin", "/sbin")
START_SECONDS = 10
BOOTSTRAP_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}  # under Ubuntu's helper; the worker has its own
DNS = "10.0.2.3"
RUNTIME = SYSTEM_FOLDERS
OWN_ARIA2C = "/opt/aria2c"  # where the worker sees our own copy; the real folder stays hidden
BOOTSTRAP = r"""
import ctypes, os, resource, signal, subprocess, sys
parent, ready, gate, nft, rules, *command = sys.argv[1:]
# Fence parent death even if the application hard-kills its launcher before
# bubblewrap starts. The trusted helper never runs with host network admin.
if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
    sys.exit(2)
if os.getppid() != int(parent):
    sys.exit(2)
# This trusted code is already in the new user and network namespaces.
os.write(int(ready), b"1")
os.close(int(ready))
if os.read(int(gate), 1) != b"1":
    sys.exit(2)
os.close(int(gate))
# Never execute the worker after an incomplete or rejected ruleset.
subprocess.run([nft, "-f", "-"], input=rules, text=True, check=True, timeout=8)
# Backstops only: link_acquisition stops a job on free space and on time (MAX_JOB_SECONDS).
resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 40, 1 << 40))
resource.setrlimit(resource.RLIMIT_CPU, (43200, 43200))
os.execv(command[0], command)
"""


def host_networks(rows):
    """Block directly connected networks even if their assigned IP is public."""
    if not isinstance(rows, list):
        raise ValueError("invalid interface inventory")
    networks = []
    for interface in rows:
        for addr in interface.get("addr_info", []):
            if addr.get("family") == "inet":
                networks.append(ipaddress.IPv4Network(
                    (addr["local"], addr["prefixlen"]), strict=False))
    if not networks:
        raise ValueError("no host IPv4 interface inventory")
    return networks


def firewall(networks, *, peers):
    denied = ", ".join(str(net) for net in ipaddress.collapse_addresses(
        [ipaddress.IPv4Network(value) for value in DENIED] + list(networks)))
    # The sole private-address exception is libslirp's synthetic DNS resolver,
    # on DNS ports only. The gateway and all other virtual addresses stay denied.
    # DNS answers never change the packet-level destination checks.
    allow = ('meta l4proto { tcp, udp }' if peers else 'tcp dport { 80, 443 }')
    return f"""table inet smoothcast_peer {{
  set denied4 {{ type ipv4_addr; flags interval; elements = {{ {denied} }} }}
  chain input {{
    type filter hook input priority 0; policy drop;
    iifname "tap0" meta nfproto ipv4 ct state established,related accept
  }}
  chain output {{
    type filter hook output priority 0; policy drop;
    oifname "tap0" ip daddr {DNS} udp dport 53 accept
    oifname "tap0" ip daddr {DNS} tcp dport 53 accept
    ip daddr @denied4 drop
    oifname "tap0" meta nfproto ipv4 {allow} accept
  }}
}}
"""


def library_links():
    return link_sandbox_bwrap.library_links(ALTERNATIVES, RUNTIME)


def worker_command(bwrap, argv, staging, resolver, own=None):
    """``resolver`` is a descriptor holding resolv.conf: Cancel kills this launcher, so no file may need removing.

    ``own`` holds the checked content of our own aria2c. bubblewrap copies it into the sandbox as a
    read-only file, so the worker sees neither its folder nor the file itself.
    """
    if own is not None:
        argv = [OWN_ARIA2C, *argv[1:]]
    exe = Path(argv[0])
    if not exe.is_absolute():
        raise ValueError("absolute executable required")
    # Qualification can be invoked by a venv interpreter; the probe is stdlib only.
    if exe == Path(sys.executable):
        exe = exe.resolve()
        argv = [str(exe), *argv[1:]]
    home = Path.home().resolve()
    if staging == home or staging in home.parents or staging in (Path("/tmp"), Path("/var/tmp")):
        raise ValueError("a private staging directory is required")
    if any(staging == Path(root) or staging.is_relative_to(root) for root in RUNTIME):
        raise ValueError("staging overlaps system runtime")
    command = [bwrap, "--unshare-user", "--disable-userns", "--cap-drop", "ALL",
               "--unshare-pid", "--unshare-ipc", "--unshare-uts",
               "--die-with-parent", "--new-session", "--clearenv",
               "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin",
               "--setenv", "HOME", "/tmp", "--setenv", "LANG", "C.UTF-8",
               "--dev", "/dev", "--proc", "/proc", "--size", "67108864", "--tmpfs", "/tmp",
               "--size", "16777216", "--tmpfs", "/run", "--dir", "/etc"]
    command += system_mounts((*RUNTIME, *ETC))
    command += ["--ro-bind-data", str(resolver), "/etc/resolv.conf", *library_links()]
    if own is not None:
        command += ["--perms", "0555", "--ro-bind-data", str(own), OWN_ARIA2C]
    elif not any(exe.is_relative_to(root) for root in RUNTIME):
        # Only the installed yt-dlp entry point and its reviewed venv dependency
        # roots may be mounted; never arbitrary user-selected executable folders.
        mounts = _venv_tool_mounts(exe, home)
        if not mounts:
            raise ValueError("executable is outside the approved runtime")
        command += ["--ro-bind", str(exe.parent), str(exe.parent), *mounts]
    command += ["--bind", str(staging), str(staging), "--chdir", str(staging), "--", *argv]
    return command


def _ready(fd):
    if not select.select([fd], [], [], START_SECONDS)[0] or not os.read(fd, 1):
        raise RuntimeError("peer namespace startup did not complete")


def _stop(process):
    if process is None:
        return
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait(timeout=5)


def sealed(content):
    """A descriptor with exactly this content, which nobody can change any more."""
    import fcntl  # not on Windows, where the tests read this file

    fd = os.memfd_create("aria2c", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    with os.fdopen(os.dup(fd), "wb") as handle:
        handle.write(content)
    os.lseek(fd, 0, os.SEEK_SET)
    fcntl.fcntl(fd, fcntl.F_ADD_SEALS,
                fcntl.F_SEAL_SEAL | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_WRITE)
    return fd


def run(argv, tools, staging, resolver, networks, own=None):
    command = worker_command(tools["bwrap"], argv, staging, resolver, own)
    # The generic qualification probe must exercise the same broad peer rules
    # as aria2c. Other engines retain public web ports only.
    exe = Path(argv[0])
    peers = exe.name == "aria2c" or exe.resolve() == Path(sys.executable).resolve()
    rules = firewall(networks, peers=peers)
    ready_r, ready_w = os.pipe()
    gate_r, gate_w = os.pipe()
    net_r, net_w = os.pipe()
    exit_r, exit_w = os.pipe()
    fds = {ready_r, ready_w, gate_r, gate_w, net_r, net_w, exit_r, exit_w}
    child = network = None

    def close(fd):
        if fd in fds:
            os.close(fd)
            fds.remove(fd)

    def stop(*_):
        raise InterruptedError("peer worker interrupted")

    old_term = signal.signal(signal.SIGTERM, stop)
    old_int = signal.signal(signal.SIGINT, stop)
    try:
        child = subprocess.Popen(
            [tools["unshare"], "--user", "--map-root-user", "--net", "--",
             str(Path(sys.executable).resolve()), "-I", "-S", "-c", BOOTSTRAP,  # standard library only
             str(os.getpid()), str(ready_w), str(gate_r), tools["nft"], rules, *command],
            pass_fds=(ready_w, gate_r, resolver, *(() if own is None else (own,))), start_new_session=True, stdin=subprocess.DEVNULL,
            env=BOOTSTRAP_ENV if in_one_user_namespace() else None)
        close(ready_w)
        close(gate_r)
        _ready(ready_r)
        close(ready_r)
        network = subprocess.Popen(
            [tools["slirp4netns"], "--configure", "--disable-host-loopback",
             "--enable-sandbox", "--enable-seccomp", "--mtu=1500",
             "--ready-fd=" + str(net_w), "--exit-fd=" + str(exit_r), str(child.pid), "tap0"],
            pass_fds=(net_w, exit_r), start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL)
        close(net_w)
        close(exit_r)
        _ready(net_r)
        close(net_r)
        os.write(gate_w, b"1")
        close(gate_w)
        # An app that is killed cannot stop its download. The reader of our output goes with it, so look at that.
        reader = select.poll()
        reader.register(1, 0)
        # A vanished network helper is a failure, not a successful worker run.
        while child.poll() is None:
            if reader.poll(0):
                raise RuntimeError("the app that started this worker is gone")
            if network.poll() is not None:
                raise RuntimeError("peer network helper exited")
            try:
                child.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                continue
        return child.returncode
    finally:
        for fd in tuple(fds):
            close(fd)
        try:
            _stop(child)
        finally:
            _stop(network)
            signal.signal(signal.SIGTERM, old_term)
            signal.signal(signal.SIGINT, old_int)


def main(argv):
    try:
        return launch(argv)
    except StartUnknown:
        print("Peer isolation refused: cannot tell how it was started", file=sys.stderr)
        return 2


def launch(argv):
    if (not argv or not sys.platform.startswith("linux")
            or (os.geteuid() == 0 and not in_one_user_namespace())):
        print("Peer isolation needs Linux and an unprivileged owner account.", file=sys.stderr)
        return 2
    own = {}
    if os.geteuid() != 0:  # never under the helper
        try:
            own, argv = own_programs(argv)
        except (OSError, ValueError):
            print("Peer isolation refused: a program of its own is missing or changed", file=sys.stderr)
            return 2
    try:
        staging, argv = staging_folder(argv, Path.home().resolve())
        keep_apart(own, staging)
    except (OSError, ValueError, RuntimeError):
        print("Peer isolation refused: start it in a private folder of your own", file=sys.stderr)
        return 2
    if foreign_call(argv):
        print("Peer isolation refused: not a call SmoothCast makes", file=sys.stderr)
        return 2
    search = os.pathsep.join((os.environ.get("PATH") or os.defpath, *ADMIN_DIRS))
    tools = {name: own[name][0] if name in own else shutil.which(name, path=search) for name in REQUIRED}
    if not all(tools.values()):
        print("Peer isolation missing: " + ", ".join(k for k, v in tools.items() if not v),
              file=sys.stderr)
        return 2
    try:
        rows = json.loads(subprocess.check_output(
            [tools["ip"], "-j", "address", "show"], timeout=5))
        networks = host_networks(rows)
        resolver, filled = os.pipe()
        os.write(filled, ("nameserver " + DNS + "\noptions timeout:2 attempts:2\n").encode("ascii"))
        os.close(filled)
        aria2c = sealed(own["aria2c"][1]) if "aria2c" in own and argv[0] == own["aria2c"][0] else None
        return run(argv, tools, staging, resolver, networks, aria2c)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        print("Peer isolation refused: " + type(exc).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
