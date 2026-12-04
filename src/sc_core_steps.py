"""The windowless daemon's individual steps, kept GTK-free (#1232, #2007).

``sc_core_daemon.run`` composes these in order: build the owner and the local
API handler, claim the per-user singleton (refusing beside a GTK owner), then
tear everything down. Nothing here opens a receiver connection itself.
"""
from __future__ import annotations

import sys
from typing import Any

import daemon_launch
import headless_lifecycle
import headless_owner
import headless_state
import local_api
import local_api_transport
import mpris_service
import owner_arbitration
import sc_core


def make_ports(stop) -> sc_core.CorePorts:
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


def make_owner(receiver: str) -> headless_owner.HeadlessOwner:
    """The room owner, attached to ``receiver`` when one is named."""
    owner = headless_owner.HeadlessOwner(spawn=headless_owner.run_in_thread)
    if receiver:
        import cast_receiver_port  # engine imports stay out of a receiver-less daemon
        owner.attach(cast_receiver_port.CastReceiverPort(receiver))
    return owner


def publisher(checkpoint, hosted):
    """The local API's on_change: save the queue, then republish every hosted portal."""
    def publish() -> None:
        checkpoint.save()
        for portal_host in hosted:
            portal_host.publish()
    return publish


def claim(server: local_api_transport.LocalApiServer, path) -> bool:
    """Take the per-user core singleton; False (after saying why) when another owner has it."""
    try:
        # Take the per-user singleton lock before the coordinator (and its
        # liveness beat) starts, so a refused duplicate never runs one.
        server.start()
    except local_api_transport.AlreadyRunning:
        print("smoothcast core is already running for this user", file=sys.stderr)
        return False
    # The core lock is held, so a GTK app that starts now sees it and refuses;
    # one already running keeps the receivers and this daemon steps aside.
    if owner_arbitration.gtk_owns(path):
        server.close()
        print(f"smoothcast: {owner_arbitration.REFUSE_CORE}", file=sys.stderr)
        return False
    return True


def shutdown(owner, hosted, server, core, checkpoint) -> None:
    """Signal exit: stop a live cast and save the queue, then drop the endpoint and stop
    MPRIS, portals, receiver, API and core."""
    # lifecycle_core's ordered exit with reason='signal' (owner ruling: SIGTERM/SIGINT stop a
    # live cast cleanly without asking). It saves the queue while the portal (its upload
    # pins) is still up.
    headless_lifecycle.shutdown(owner, save_state=checkpoint.save, stop_core=core.stop)
    daemon_launch.clear_endpoint()
    mpris_service.stop()
    for portal_host in hosted:
        portal_host.close()
    port = getattr(owner, "_port", None)  # read before detach() drops it
    owner.detach()
    if port is not None and hasattr(port, "close"):
        port.close()
    server.close()
    core.stop()
