"""Receive a Linux TCP/80 listener from a narrow root-owned capability helper."""
from __future__ import annotations

import array
import ipaddress
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import time

HELPER = Path("/usr/libexec/smoothcast/lan-bind-v2")
LEGACY_HELPER = Path("/usr/libexec/smoothcast/lan80-bind")
NODE_PORTS = range(666, 676)
LAN_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def trusted_helper(path: Path) -> bool:
    """Do not execute a helper or follow a directory link controlled by a user."""
    try:
        for parent in path.parents:
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                return False
        info = path.lstat()
        return (stat.S_ISREG(info.st_mode) and info.st_uid == 0
                and not info.st_mode & 0o6022 and bool(info.st_mode & 0o111))
    except OSError:
        return False


def receive_listener(channel: socket.socket, expected: tuple[str, int]) -> socket.socket | None:
    """Own every received FD immediately; reject malformed or wrong listeners."""
    descriptors = array.array("i")
    listener = None
    try:
        data, ancillary, flags, _ = channel.recvmsg(
            1, socket.CMSG_SPACE(8 * descriptors.itemsize), getattr(socket, "MSG_CMSG_CLOEXEC", 0))
        for level, kind, raw in ancillary:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                descriptors.frombytes(raw[:len(raw) - len(raw) % descriptors.itemsize])
        if (data != b"S" or flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC)
                or len(ancillary) != 1 or len(descriptors) != 1):
            return None
        fd = descriptors.pop()
        try:
            os.set_inheritable(fd, False)
            listener = socket.socket(fileno=fd)
        except (OSError, ValueError):
            os.close(fd)
            return None
        if (listener.family != socket.AF_INET or listener.getsockname() != expected
                or listener.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM
                or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)):
            return None
        result, listener = listener, None
        return result
    except (OSError, ValueError):
        return None
    finally:
        if listener is not None:
            listener.close()
        for fd in descriptors:
            os.close(fd)


def node_helper_available(bind_ip: str) -> bool:
    """Cheap eligibility probe, not proof that a privileged bind will succeed."""
    try:
        address = ipaddress.IPv4Address(bind_ip)
        return (sys.platform.startswith("linux")
                and any(address in network for network in LAN_NETS)
                and trusted_helper(HELPER))
    except (ValueError, TypeError):
        return False


def bind_private_port(bind_ip: str, port: int, *, timeout: float = 2.25) -> socket.socket | None:
    """Only the fixed LAN entry and node-port ABI; never elevate or bind arbitrary ports."""
    if not sys.platform.startswith("linux") or type(port) is not int or (port != 80 and port not in NODE_PORTS):
        return None
    if timeout <= 0:
        return None
    deadline = time.monotonic() + min(timeout, 2.25)
    try:
        address = ipaddress.IPv4Address(bind_ip)
        if not any(address in network for network in LAN_NETS):
            return None
        helper = HELPER
        if not trusted_helper(helper):
            if port != 80 or not trusted_helper(LEGACY_HELPER):
                return None
            helper = LEGACY_HELPER
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        with parent, child:
            args = [str(helper), str(address), str(child.fileno())]
            if helper == HELPER:
                args.append(str(port))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            result = subprocess.run(
                args, pass_fds=(child.fileno(),),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={"PATH": "/usr/bin:/bin"}, timeout=min(2.0, remaining), check=False,
            )
            if result.returncode != 0:
                return None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            parent.settimeout(min(0.25, remaining))
            return receive_listener(parent, (str(address), port))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def bind_private_port80(bind_ip: str) -> socket.socket | None:
    return bind_private_port(bind_ip, 80)
