"""Recover an automatically bound, supervised LAN room after its address disappears.

Do not retarget a still-valid multihomed binding, guess from DNS, bounce on
network loss alone or restart an active room. The existing service supervisor
recreates the room, including mDNS, port 80, mesh and the published endpoint.
"""
from __future__ import annotations

import socket
import sys

import lan_interfaces

POLL_SECONDS = 5.0
STABLE_SAMPLES = 3


def enabled(env) -> bool:
    return (env.get("SMOOTHCAST_PNODE_STAGE_OWNER") == "1"
            and env.get("SMOOTHCAST_AUTO_LAN_RECOVERY") == "1"
            and env.get("SMOOTHCAST_TEST_CONTEXT") != "1"
            and sys.platform.startswith("linux"))


def network_snapshot() -> tuple[set[str], str | None] | None:
    """One local-interface snapshot; unavailable enumeration is not evidence."""
    try:
        import psutil
        addresses = psutil.net_if_addrs()
        states = psutil.net_if_stats()
        live = {record.address for name, records in addresses.items()
                if name in states and states[name].isup
                for record in records if record.family == socket.AF_INET}
        candidate = lan_interfaces.select_private_lan_ip(
            interface_addrs=lambda: addresses, interface_stats=lambda: states,
            preferred_interface=lan_interfaces.configured_interface(),
            hostname_lookup=lambda *_a, **_kw: [])
        return live, candidate if candidate in live else None
    except (ImportError, OSError, RuntimeError, ValueError):
        return None


class MigrationMonitor:
    def __init__(self, snapshot=network_snapshot) -> None:
        self.snapshot = snapshot
        self.candidate: str | None = None
        self.samples = 0

    def observe(self, bound: str) -> str | None:
        result = self.snapshot()
        replacement = None
        if result is not None:
            live, selected = result
            if selected in live and selected != bound and (
                    bound == "127.0.0.1" or bound not in live):
                replacement = selected
        if replacement is None:
            self.candidate, self.samples = None, 0
            return None
        if replacement != self.candidate:
            self.candidate, self.samples = replacement, 1
        else:
            self.samples = min(self.samples + 1, STABLE_SAMPLES)
        return replacement if self.samples >= STABLE_SAMPLES else None


def recover_if_idle(monitor, hosted, owner, stop) -> bool:
    """Use the same idle reservation as updates; let normal teardown run."""
    from portal_update_runner import room_transfers_active

    if stop.is_set():
        return False
    replacement = monitor.observe(str(hosted.server.server_address[0]))
    if replacement is None:
        return False
    external = getattr(owner, "external", None)
    if (owner.update_busy() or (external is not None and external.active())
            or room_transfers_active(hosted.server)):
        return False
    if not owner.reserve_idle_update_shutdown():
        return False
    print("SmoothCast: LAN address changed; restarting idle managed room "
          "to restore WebUI and discovery.", file=sys.stderr, flush=True)
    stop.set()
    return True
