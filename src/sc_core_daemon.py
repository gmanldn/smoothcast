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
import headless_owner
import local_api_transport
import sc_core

ALREADY_RUNNING = 3  # exit status when another live core owns this user's socket


def socket_path(env: Mapping[str, str] | None = None) -> Path:
    source: Mapping[str, str] = os.environ if env is None else env
    base = source.get("XDG_RUNTIME_DIR") or f"/tmp/smoothcast-{os.getuid()}"
    return Path(base) / "smoothcast" / "core.sock"


def make_ports(stop: threading.Event) -> sc_core.CorePorts:
    return sc_core.CorePorts(
        closing=stop.is_set,
        ensure_mesh=lambda address: None,
        mesh_summary=lambda: {},
        cast_summary=lambda: {},
    )


def make_handler(core: sc_core.ScCore, owner: headless_owner.HeadlessOwner | None = None):
    owner = owner if owner is not None else headless_owner.HeadlessOwner()

    def handle(command: str, args: dict) -> Any:
        if command == "status":
            return {**core.snapshot(), "room": owner.snapshot()}
        if command in local_api.COMMANDS:
            return owner.handle(command, args)
        return {"accepted": False, "reason": "unknown_command", "command": "unknown"}
    return handle


def run(path: Path | None = None, stop: threading.Event | None = None) -> int:
    stop = stop or threading.Event()
    core = sc_core.ScCore(ports=make_ports(stop))
    server = local_api_transport.LocalApiServer(path or socket_path(), make_handler(core))
    try:
        # Take the per-user singleton lock before the coordinator (and its
        # liveness beat) starts, so a refused duplicate never runs one.
        server.start()
    except local_api_transport.AlreadyRunning:
        print("smoothcast core is already running for this user", file=sys.stderr)
        return ALREADY_RUNNING
    try:
        core.start()
        stop.wait()
    finally:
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
