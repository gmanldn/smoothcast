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
from typing import Any

import daemon_launch
import local_api
import mpris_service
import portal
import headless_owner
import headless_portal
import headless_state
import local_api_transport
import owner_arbitration
import sc_core

MAX_SOCKET_PATH = owner_arbitration.MAX_SOCKET_PATH
ALREADY_RUNNING = 3  # exit status when another live core owns this user's socket


socket_path = owner_arbitration.socket_path


def make_ports(stop: threading.Event) -> sc_core.CorePorts:
    return sc_core.CorePorts(
        closing=stop.is_set,
        ensure_mesh=lambda address: None,
        mesh_summary=lambda: {},
        cast_summary=lambda: {},
    )


def make_handler(core: sc_core.ScCore, owner: headless_owner.HeadlessOwner | None = None,
                 on_change=None, checkpoint: headless_state.QueueCheckpoint | None = None):
    owner = owner if owner is not None else headless_owner.HeadlessOwner()

    def handle(command: str, args: dict) -> Any:
        if command == "status":
            room = owner.snapshot()
            if checkpoint is not None and checkpoint.offer:
                room["checkpoint"] = checkpoint.offer  # what the restart recovered
            return {**core.snapshot(), "room": room}
        if command in local_api.COMMANDS:
            reply = owner.handle(command, args)
            if on_change is not None:
                on_change()  # the portal's published status follows every operation
            return reply
        return {"accepted": False, "reason": "unknown_command", "command": "unknown"}
    return handle


def run(path: Path | None = None, stop: threading.Event | None = None) -> int:
    stop = stop or threading.Event()
    core = sc_core.ScCore(ports=make_ports(stop))
    receiver = os.environ.get("SMOOTHCAST_RECEIVER", "").strip()
    owner = headless_owner.HeadlessOwner(spawn=headless_owner.run_in_thread)
    if receiver:
        import cast_receiver_port  # engine imports stay out of a receiver-less daemon
        owner.attach(cast_receiver_port.CastReceiverPort(receiver))
    checkpoint = headless_state.QueueCheckpoint(owner)
    hosted: list[headless_portal.HostedPortal] = []  # filled once the portal is up

    def publish() -> None:
        checkpoint.save()
        for portal_host in hosted:
            portal_host.publish()

    path = path or socket_path()
    server = local_api_transport.LocalApiServer(
        path, make_handler(core, owner, publish, checkpoint))
    try:
        # Take the per-user singleton lock before the coordinator (and its
        # liveness beat) starts, so a refused duplicate never runs one.
        server.start()
    except local_api_transport.AlreadyRunning:
        print("smoothcast core is already running for this user", file=sys.stderr)
        return ALREADY_RUNNING
    # The core lock is held, so a GTK app that starts now sees it and refuses;
    # one already running keeps the receivers and this daemon steps aside.
    if owner_arbitration.gtk_owns(path):
        server.close()
        print(f"smoothcast: {owner_arbitration.REFUSE_CORE}", file=sys.stderr)
        return ALREADY_RUNNING
    try:
        checkpoint.restore()  # only the owner reads the queue a previous run saved
        try:
            portal_host = headless_portal.serve(owner, os.environ)
            if portal_host is not None:
                hosted.append(portal_host)
                checkpoint.bind_portal(portal_host.host)
                portal_host.persist_port()
                headless_portal.start_mpris(portal_host)
                daemon_launch.write_endpoint(
                    portal_host.url, portal_host.pin if portal_host.pin_required else None)
        except (OSError, ValueError, portal.PortalError) as exc:
            print(f"smoothcast core could not host the portal: {exc}", file=sys.stderr)
            return 1
        core.start()
        daemon_launch.publish_build_identity()
        stop.wait()
    finally:
        checkpoint.save()  # before the portal closes: its uploads confirm their pins
        daemon_launch.clear_endpoint()
        mpris_service.stop()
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
