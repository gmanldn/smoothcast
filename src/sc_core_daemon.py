"""Windowless sc-core daemon: coordinator plus authenticated local API (#1232). GTK-free.

Runs ``ScCore`` without a window and serves ``status`` on a private Unix socket.
Playback commands go to ``headless_owner.HeadlessOwner``; they are refused
honestly until a ``ReceiverPort`` is attached. This module never opens a
receiver connection itself, so it cannot become a second owner.
"""
from __future__ import annotations

import os
import signal
import sys
import threading
from pathlib import Path
from collections.abc import Mapping
from typing import Any

import local_api
import portal
import headless_owner
import headless_portal
import local_api_transport
import sc_core

MAX_SOCKET_PATH = 100
ALREADY_RUNNING = 3  # exit status when another live core owns this user's socket


def socket_path(env: Mapping[str, str] | None = None) -> Path:
    source: Mapping[str, str] = os.environ if env is None else env
    fallback = Path(f"/tmp/smoothcast-{os.getuid()}") / "smoothcast" / "core.sock"
    runtime = source.get("XDG_RUNTIME_DIR")
    path = Path(runtime) / "smoothcast" / "core.sock" if runtime else fallback
    # AF_UNIX paths are limited (~104 bytes on macOS, 108 on Linux): a long
    # XDG_RUNTIME_DIR made bind() raise, so fall back to the private /tmp dir.
    return path if len(os.fsencode(path)) <= MAX_SOCKET_PATH else fallback


def make_ports(stop: threading.Event) -> sc_core.CorePorts:
    return sc_core.CorePorts(
        closing=stop.is_set,
        ensure_mesh=lambda address: None,
        mesh_summary=lambda: {},
        cast_summary=lambda: {},
    )


def make_handler(core: sc_core.ScCore, owner: headless_owner.HeadlessOwner | None = None,
                 on_change=None):
    owner = owner if owner is not None else headless_owner.HeadlessOwner()

    def handle(command: str, args: dict) -> Any:
        if command == "status":
            return {**core.snapshot(), "room": owner.snapshot()}
        if command in local_api.COMMANDS:
            reply = owner.handle(command, args)
            if on_change is not None:
                on_change()  # the portal's published status follows every operation
            return reply
        return {"accepted": False, "reason": "unknown_command", "command": "unknown"}
    return handle


def start_mpris(portal_host: headless_portal.HostedPortal) -> object | None:
    """Publish MPRIS2 over the portal's status and owner path; None when unavailable.

    Commands take the portal's own serialized owner scheduler, so media keys and
    the web room cannot race. ``mpris_service.start`` logs once and returns None
    without dbus-fast or a session bus; any fault here is non-fatal.
    """
    import mpris_service  # deferred: pulls asyncio, which must not delay the socket

    host = portal_host.host
    send = host.dispatch(portal_host.scheduler)
    try:
        return mpris_service.start(mpris_service.Ports(
            state=mpris_service.StatusState(lambda: host._portal_status.read()),
            commands=mpris_service.PortalCommands(send)))
    except Exception as exc:  # noqa: BLE001 - media keys are optional, never block the daemon
        print(f"smoothcast core: MPRIS unavailable: {type(exc).__name__}", file=sys.stderr)
        return None


def run(path: Path | None = None, stop: threading.Event | None = None) -> int:
    stop = stop or threading.Event()
    core = sc_core.ScCore(ports=make_ports(stop))
    receiver = os.environ.get("SMOOTHCAST_RECEIVER", "").strip()
    owner = headless_owner.HeadlessOwner(spawn=headless_owner.run_in_thread)
    if receiver:
        import cast_receiver_port  # engine imports stay out of a receiver-less daemon
        owner.attach(cast_receiver_port.CastReceiverPort(receiver))
    hosted: list[headless_portal.HostedPortal] = []  # filled once the portal is up

    def publish() -> None:
        for portal_host in hosted:
            portal_host.publish()

    server = local_api_transport.LocalApiServer(
        path or socket_path(), make_handler(core, owner, publish))
    try:
        # Take the per-user singleton lock before the coordinator (and its
        # liveness beat) starts, so a refused duplicate never runs one.
        server.start()
    except local_api_transport.AlreadyRunning:
        print("smoothcast core is already running for this user", file=sys.stderr)
        return ALREADY_RUNNING
    try:
        try:
            portal_host = headless_portal.serve(owner, os.environ)
            if portal_host is not None:
                hosted.append(portal_host)
        except (OSError, ValueError, portal.PortalError) as exc:
            print(f"smoothcast core could not host the portal: {exc}", file=sys.stderr)
            return 1
        for portal_host in hosted:
            start_mpris(portal_host)
        core.start()
        stop.wait()
    finally:
        if "mpris_service" in sys.modules:
            sys.modules["mpris_service"].stop()
        for portal_host in hosted:
            portal_host.close()
        owner.detach()
        port = getattr(owner, "_port", None)
        if port is not None and hasattr(port, "close"):
            port.close()
        server.close()
        core.stop()
    return 0


def main() -> int:
    stop = threading.Event()
    for name in ("SIGINT", "SIGTERM"):
        signal.signal(getattr(signal, name), lambda *_: stop.set())
    return run(stop=stop)


if __name__ == "__main__":
    sys.exit(main())
