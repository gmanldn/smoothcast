"""Shared Cast backend contract: messages, errors and receiver identity (#690).

Both ``castctl`` and the PyChromecast adapter depend on this module so the
adapter never has to import ``castctl`` (which would close a runtime import
cycle through ``demo_mode``). GTK-free and side-effect free.
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass

NO_DEVICE_MESSAGE = "No receiver selected. Scan the network and choose one."
COMMAND_TIMEOUT_MESSAGE = "The receiver did not respond in time."


class CastError(RuntimeError):
    pass


def validate_manual_target(address: str) -> str:
    """Accept only unicast LAN IPv4 receivers for manual Cast connections.

    This adds a target to the existing Google Cast backend. It is not a
    generic DLNA/AirPlay connection and never tries to probe other protocols.
    """
    value = str(address).strip()
    try:
        ip = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError as exc:
        raise ValueError("Enter a valid IPv4 address for a Google Cast receiver") from exc
    if (ip.is_loopback or ip.is_multicast or ip.is_unspecified
            or ip.is_link_local or ip.is_reserved or ip.is_global):
        raise ValueError("Enter a private LAN IPv4 address for a Cast receiver")
    return str(ip)


@dataclass(frozen=True)
class Device:
    name: str
    host: str = ""
    port: int = 0
    model: str = ""
    manufacturer: str = ""
    uuid: str = ""


def log_backend_failure(message: str, *, exc_info: bool = False) -> None:
    # Keep diagnostic failure independent of the receiver result.
    try:
        import error_log

        error_log.log(message, exc_info=exc_info, code="cast.backend_failure")
    except OSError:
        pass


def __getattr__(name: str):
    # Backend-only helper, resolved on first access so the CLI import path stays free of cast_* modules.
    if name == "stop_media":
        from cast_stop_verdict import stop_media
        return stop_media
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
