"""Is this request the host computer's session? One check for the host-only panels (#3486).

``portal_host_maintenance`` dispatches the host-only ``/api/update`` actions to the panel
modules (store notice, failure notices, threads); those modules ask this one instead of importing
the dispatcher back, so the runtime import graph stays acyclic.
"""
from __future__ import annotations


def is_host(handler) -> bool:
    server = handler.server
    try:
        return bool(server.session_key_is_host(server._session_key(handler._cookie_token() or "")))
    except Exception:  # noqa: BLE001 - an unreadable session is never the host
        return False
