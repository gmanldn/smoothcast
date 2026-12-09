"""Installed, GTK-free access to SmoothCast's bundled application artwork.

Native wheels are expanded by pip into site-packages; keeping the icon
alongside this package means its location is independent of the Git checkout.
"""
from __future__ import annotations

from pathlib import Path


APP_ID = "local.cast-control"
APP_NAME = "SmoothCast"
TAGLINE = "Media Engineered Beautifully - Automatically"
ICON_NAME = APP_ID


def icon_path() -> Path:
    """Return the shipped GTK icon file; no system theme or GUI import."""
    return Path(__file__).resolve().parent / f"{ICON_NAME}.png"


def brand_svg(instance: str = "scBrand") -> str:
    """Self-contained play/cast mark shared by the desktop and web headers.

    The browser instances are inlined into an HTML document, whose parser puts
    ``<svg>`` elements in the SVG namespace already; emitting the XML namespace
    there is unnecessary and its ``http://`` URI would (correctly) trip the
    served-page URL guard. Only the native instance is handed to a standalone
    XML/SVG decoder (``panel_ui._brand_header_image``), so only it carries the
    namespace.
    """
    if instance not in {"scBrand", "scBoot", "scIdle", "scLive", "scNative", "scNodes", "scScreenJoin", "scScreenStart"}:
        raise ValueError("unknown brand instance")
    gradient = instance + "Blue"
    namespace = ' xmlns="http://www.w3.org/2000/svg"' if instance == "scNative" else ""
    return (
        '<svg' + namespace + ' viewBox="0 0 120 120" '
        'width="120" height="120" aria-hidden="true" focusable="false">'
        '<defs><linearGradient id="' + gradient + '" x1="0%" y1="0%" '
        'x2="100%" y2="100%"><stop stop-color="#24e3ed"/>'
        '<stop offset="1" stop-color="#2764f5"/></linearGradient></defs>'
        '<g fill="none" stroke="url(#' + gradient + ')" stroke-width="10" '
        'stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M18 41 Q18 30 28 35 L76 62 Q85 68 76 74 L28 102 Q18 107 18 96 Z"/>'
        '<path d="M69 12 Q108 12 108 51 M69 29 Q91 29 91 51"/></g></svg>'
    )
