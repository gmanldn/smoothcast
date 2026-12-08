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
import time
from pathlib import Path

import boot_telemetry
import daemon_launch
import daemon_service
import daemon_telemetry
import portal
import headless_portal
import headless_state
import local_api_transport
import network_recovery
import owner_arbitration
import sc_core
import sc_core_steps
import shutdown_plan

MAX_SOCKET_PATH = owner_arbitration.MAX_SOCKET_PATH
ALREADY_RUNNING = 3  # exit status when another live core owns this user's socket


socket_path = owner_arbitration.socket_path
make_ports = sc_core_steps.make_ports
make_handler = sc_core_steps.make_handler


def run(path: Path | None = None, stop: threading.Event | None = None,
        timer: boot_telemetry.BootTimer | None = None) -> int:
    stop = stop or threading.Event()
    timer = timer or boot_telemetry.BootTimer()  # ms since process start (#3765)
    receiver = os.environ.get("SMOOTHCAST_RECEIVER", "").strip()
    owner = sc_core_steps.make_owner()
    receiver_port = sc_core_steps.make_receiver(receiver)
    checkpoint = sc_core_steps.ProfileCheckpoint(headless_state.QueueCheckpoint(owner))
    hosted: list[headless_portal.HostedPortal] = []  # filled once the portal is up
    core = sc_core.ScCore(ports=make_ports(stop, hosted))  # each tick keeps the room's mesh alive
    publish = sc_core_steps.publisher(checkpoint, hosted)
    owner.on_change = publish  # receiver-status outcomes (#3369) reach the portal too
    path = path or socket_path()
    server = local_api_transport.LocalApiServer(
        path, make_handler(core, owner, publish, checkpoint))
    if not sc_core_steps.claim(server, path):
        return ALREADY_RUNNING
    owner_fd = sc_core_steps.claim_profile(owner, receiver_port, checkpoint)
    receiver_state = ("not_owner" if owner_fd is None else
                      "attached" if receiver_port is not None else "none_configured")
    timer.mark("receiver")
    # Only the claimed core classifies the previous exit and marks this run live: a crash
    # or SIGKILL leaves it 'running', so the next start counts it unclean (#465).
    shutdown_plan.begin_ledger()
    daemon_telemetry.start()  # only a claimed core counts a start (#3330)
    try:
        checkpoint.restore()  # only the profile owner reads the queue a previous run saved
        try:
            portal_host = headless_portal.serve(owner, os.environ)
            if portal_host is not None:
                hosted.append(portal_host)
                if owner_fd is not None:
                    import portal_update_runner
                    portal_update_runner.attach_daemon(portal_host, owner, stop, os.environ)
                checkpoint.bind_portal(portal_host.host)
                sc_core_steps.bind_settings(owner, portal_host.host)
                portal_host.persist_port()
                headless_portal.start_mpris(portal_host)
                portal_host.publish_endpoint()
                timer.mark("portal")
                portal_host.on_pin_rotated = lambda _pin: portal_host.publish_endpoint()
        except (OSError, ValueError, portal.PortalError) as exc:
            print(f"smoothcast core could not host the portal: {exc}", file=sys.stderr)
            return 1
        core.start()
        sc_core_steps.start_install_store()
        daemon_launch.publish_build_identity()
        boot_telemetry.note_boot(timer, receiver_state)
        next_service_check = 0.0
        next_network_check = 0.0
        migration = (network_recovery.MigrationMonitor()
                     if owner_fd is not None and hosted and network_recovery.enabled(os.environ)
                     else None)
        while not stop.wait(1.0):  # timed: an untimed wait is not interrupted by signals on Windows
            if daemon_service.consume_stop_request():  # graceful stop where no signal can arrive
                stop.set()
                continue
            now = time.monotonic()
            if migration is not None and now >= next_network_check:
                next_network_check = now + network_recovery.POLL_SECONDS
                if network_recovery.recover_if_idle(migration, hosted[0], owner, stop):
                    continue
            if hosted and now >= next_service_check:
                next_service_check = now + 10.0
                runner = getattr(hosted[0].server, "update_runner", None)
                if getattr(runner, "service_owned", False):
                    import portal_update_status
                    portal_update_status.start_first_check(runner, runner.snapshot())
    finally:
        sc_core_steps.shutdown(owner, hosted, server, core, checkpoint)
        daemon_telemetry.stop()
        owner_arbitration.release(owner_fd)
    return 0


def main() -> int:
    import portal_host_failures
    portal_host_failures.install()  # escaped failures reach the host's page, not only the log (#3413)
    stop = threading.Event()
    # SIGBREAK is the Windows console's Ctrl+Break / group stop; POSIX has no such name.
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        number = getattr(signal, name, None)
        if number is not None:
            signal.signal(number, lambda *_: stop.set())
    return run(stop=stop)


if __name__ == "__main__":
    sys.exit(main())
