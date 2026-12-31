"""The addresses the room's invitations carry: the QR code, the links and the join page."""
from __future__ import annotations

from ipaddress import IPv4Address

import portal_join


def room_url(server) -> str:
    """The stable join URL when the portal has claimed an entry name, else the bound endpoint."""
    getter = getattr(server, "join_url", None)
    if callable(getter):
        try:
            url = getter()
        except Exception:  # noqa: BLE001 - a URL getter failure means no URL
            url = None
        if portal_join.is_join_url(url):
            return url
    ip, port = server.server_address[:2]
    return f"http://{ip}:{port}/"


def secure_url(server) -> str | None:
    """The room's HTTPS address (#340) while it is served, else None."""
    secure = getattr(server, "secure", None)
    return secure.state()["url"] if secure is not None else None


def invite_url(handler) -> str:
    """What this page's QR encodes: a page opened over HTTPS invites others to HTTPS."""
    server = handler.server
    return (handler._secure() and secure_url(server)) or room_url(server)


def invite_addresses(server, *, over_https: bool = False) -> dict:
    """Current shareable addresses; a loopback-only room cannot invite LAN guests."""
    secure = secure_url(server)
    if secure and over_https:
        return {"url": secure, "direct_url": None, "secure_url": secure}
    ip, port = server.server_address[:2]
    direct = f"http://{ip}:{port}/"
    url = room_url(server)
    try:
        lan = not IPv4Address(ip).is_loopback and portal_join.is_room_url(direct)
    except ValueError:
        lan = False
    # A real named entry is only established by LAN presence, never by Host input.
    return {"url": url if lan or (url != direct and portal_join.is_join_url(url)) else None,
            "direct_url": direct if lan else None, **({"secure_url": secure} if secure else {}),
            **({"local_url": server.local_url} if getattr(server, "local_url", None) else {})}
