"""Shared ``doctor`` result contract (#690, #211).

``doctor`` and its check modules (firewall, SSDP, storage, VPN) all need the
result shape and statuses. Keeping them here lets the check modules import the
contract without importing ``doctor``, which lazily imports the checks;
otherwise the package is a runtime import cycle.
"""
from __future__ import annotations

import socket
from dataclasses import dataclass
from typing import Callable

PASS, WARN, FAIL = "pass", "warn", "fail"
CAST_PORT = 8009


@dataclass(frozen=True)
class Result:
    name: str
    status: str
    detail: str
    fix: str = ""


def receiver(host: str, port: int = CAST_PORT, timeout: float = 2.0,
             connect: Callable = socket.create_connection) -> Result:
    try:
        connect((host, port), timeout).close()
    except OSError as exc:
        return Result("receiver", FAIL, f"Cannot reach {host}:{port} ({exc.__class__.__name__})",
                      "Check the TV is on, on the same network, and that a firewall or VPN is not blocking port 8009.")
    return Result("receiver", PASS, f"{host}:{port} accepts connections")