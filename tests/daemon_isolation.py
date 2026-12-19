"""Keep a test-launched SmoothCast daemon off the real LAN (#2094, #3593).

A sandboxed daemon whose room is bound to loopback still follows a stable LAN address
into the house mesh (``headless_mesh.DaemonMesh.ensure``, intended for a room that fell
back to loopback). Without this, every test daemon joined the owner's real house mesh,
saw real receivers and advertised itself to the owner's app.

``isolate(sandbox)`` does two things for a ``headless_e2e.Sandbox``:

1. writes ``mesh_enabled: false`` into the sandbox's own config.json (the product's
   documented off switch), so no mesh is started at all;
2. installs a ``sitecustomize`` in the sandbox's import-blocker directory (first on the
   daemon's ``PYTHONPATH``). Its audit hook refuses (``PermissionError``) any socket
   ``bind``/``connect``/``sendto``/``sendmsg`` to an address that is not loopback: a LAN
   address, the wildcard and every multicast group (mesh beacon, SSDP, mDNS). AF_UNIX is
   untouched. Allowed besides loopback: a UDP ``connect`` (a route lookup that sends no
   packet, as ``lan_interfaces`` does to find the LAN IP) and the RFC 5737 documentation
   ranges (tests bind one to force a failure). Each refusal is appended to ``net-guard.log`` in the sandbox root so a test
   can assert none happened. ``SMOOTHCAST_TEST_ALLOW_LAN=1`` in the daemon's environment
   is the explicit opt-in for a test that really needs the LAN.
"""
from __future__ import annotations

import json
from pathlib import Path

GUARD_LOG = "net-guard.log"

_SITE = r'''
import ipaddress, os, socket, sys

_LOG = {log!r}
# RFC 5737 documentation ranges: never a real host, so a test may bind one to force a failure.
_DOCS = tuple(ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24"))


def _allowed(address):
    if not isinstance(address, tuple) or not address:
        return True                      # AF_UNIX path or abstract name
    host = address[0]
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return True
    if host in ("localhost",):
        return True
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False                     # a name we would have to resolve: not loopback by proof
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or any(ip in net for net in _DOCS)


def _caller():
    frame = sys._getframe(2)
    while frame is not None:
        name = frame.f_code.co_filename.replace(os.sep, "/")
        if "/src/" in name or "/setup/" in name:
            return f"{{name.rsplit('/', 2)[-2]}}/{{name.rsplit('/', 1)[-1]}}:{{frame.f_lineno}}"
        frame = frame.f_back
    return "?"


def _guard(event, args):
    if event not in ("socket.bind", "socket.connect", "socket.sendto", "socket.sendmsg"):
        return
    sock, address = args[0], (args[1] if len(args) > 1 else None)
    if event == "socket.connect" and getattr(sock, "type", None) == socket.SOCK_DGRAM:
        return                           # a UDP connect is a route lookup (LAN-IP probe): no packet
    if _allowed(address):
        return
    try:
        with open(_LOG, "a", encoding="utf-8") as sink:
            sink.write(f"{{os.getpid()}} {{event}} {{address!r}} from {{_caller()}}\n")
    except OSError:
        pass
    raise PermissionError(f"test daemon refused {{event}} to {{address!r}}: loopback only (#3593)")


if os.environ.get("SMOOTHCAST_TEST_ALLOW_LAN") != "1":
    sys.addaudithook(_guard)
'''


def isolate(sandbox, *, mesh: bool = False) -> Path:
    """Loopback-only sockets (and, unless *mesh*, the mesh off) for daemons started from
    *sandbox*; returns the guard log. ``mesh=True`` is for a test whose mesh is confined
    to loopback peers with multicast off (``test_headless_mesh_goodbye``)."""
    if not mesh:
        config = sandbox.root / "config" / "cast-control" / "config.json"
        data = json.loads(config.read_text(encoding="utf-8")) if config.exists() else {}
        data["mesh_enabled"] = False
        config.write_text(json.dumps(data), encoding="utf-8")
    log = sandbox.root / GUARD_LOG
    (sandbox.block / "sitecustomize.py").write_text(
        "from receiver_test_fence import install\ninstall()\n" + _SITE.format(log=str(log)), encoding="utf-8")
    return log


def refusals(log: Path) -> list[str]:
    """Every non-loopback socket operation the guard refused, for an exact assertion."""
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def guarded(sandbox, *, mesh: bool = False, tolerate: tuple[str, ...] = ()):
    """``isolate`` *sandbox* and make its ``close()`` fail the test if the daemon reached for
    the LAN: one wrapper at each ``Sandbox()`` call, enforced on every exit path.

    *tolerate* names ``src/<file>.py`` callers whose refusal a test expects; they are still
    refused (nothing reaches the LAN), only not reported."""
    log = isolate(sandbox, mesh=mesh)
    close = sandbox.close

    def checked_close() -> None:
        leaked = [line for line in refusals(log) if not any(f" from {name}:" in line for name in tolerate)]
        close()
        assert not leaked, f"a test daemon reached for the LAN (refused): {leaked[:5]}"
    sandbox.close = checked_close
    return sandbox
