"""Pick the ``ReceiverPort`` for a receiver by kind (cast or dlna). GTK-free (#2007).

A spec is one of: ``host:port`` (Google Cast), a catalogue key ``DLNA · name · host``
(resolved through the discovery catalogue's ``dlna_by_key``), or the UPnP description
URL ``http://host:port/path`` (resolved by fetching it). The engine imports stay lazy
so a daemon without a receiver loads neither.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

DLNA_PREFIX = "DLNA · "


def kind_of(spec: str) -> str:
    """``"dlna"`` or ``"cast"``; raises ``ValueError`` for anything else."""
    text = (spec or "").strip()
    if text.startswith(DLNA_PREFIX) or text.startswith("http://"):
        return "dlna"
    host, _, port = text.rpartition(":")
    if host and "/" not in host and port.isdigit():
        return "cast"
    raise ValueError("receiver must be host:port, a DLNA key or a DLNA description URL")


def make_receiver_port(spec: str, *, dlna_by_key: Mapping[str, Any] | None = None, cfg: dict | None = None):
    kind = kind_of(spec)
    if kind == "cast":
        import cast_receiver_port
        return cast_receiver_port.CastReceiverPort(spec.strip(), cfg=cfg)
    import dlna_receiver_port
    text = spec.strip()
    if text.startswith(DLNA_PREFIX):
        renderer = (dlna_by_key or {}).get(text)
        if renderer is None:
            raise ValueError("That DLNA receiver is not in the discovered list. Scan again.")
    else:
        renderer = dlna_receiver_port.resolve_renderer(text)
    return dlna_receiver_port.DlnaReceiverPort(renderer, cfg=cfg)
