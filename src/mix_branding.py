"""Project branding: title and optional artwork, validated and previewable (#6853). Pure.

Branding lives in a project's ``presentation`` section as ``{"branding": {...}}`` so it saves,
undoes and restores with the rest of the project. Artwork is an existing media id, never a path
or URL, and its type and size are checked against a bounded allowlist. ``preview`` returns
exactly what a published project will carry, with the title already escaped for display.
"""
from __future__ import annotations

import html
import re
import unicodedata
from typing import Any

from mix_projects import ProjectError

MAX_TITLE = 80
MAX_ARTWORK_BYTES = 5 * 1024 * 1024
ARTWORK_TYPES = ("image/png", "image/jpeg", "image/webp")
_MEDIA_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_UNSAFE_TITLE = re.compile(r"[<>]")


def clean_title(raw: object) -> str:
    if not isinstance(raw, str):
        raise ProjectError("title_invalid", "Title must be text")
    title = " ".join(unicodedata.normalize("NFC", raw).split())
    if len(title) > MAX_TITLE:
        raise ProjectError("title_too_long", f"Titles are at most {MAX_TITLE} characters")
    if any(unicodedata.category(ch).startswith("C") for ch in title) or _UNSAFE_TITLE.search(title):
        raise ProjectError("title_unsafe", "Title cannot contain markup or control characters")
    return title


def _artwork(raw: object, library: dict[str, dict[str, Any]]) -> str:
    if raw in (None, ""):
        return ""
    if not isinstance(raw, str) or not _MEDIA_ID.fullmatch(raw):
        raise ProjectError("artwork_invalid", "Artwork must be a media item from this room")
    item = library.get(raw)
    if item is None:  # unknown, or another room's asset: indistinguishable on purpose
        raise ProjectError("artwork_missing", "That artwork is not available in this room")
    if item.get("type") not in ARTWORK_TYPES:
        raise ProjectError("artwork_type", "Artwork must be a PNG, JPEG or WebP image")
    size = item.get("size")
    if type(size) is not int or not 0 < size <= MAX_ARTWORK_BYTES:
        raise ProjectError("artwork_size", "Artwork must be 5 MB or smaller")
    return raw


def validate(branding: object, library: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Normalised ``{"title", "artwork"}``; unknown keys are refused, empty means cleared."""
    if branding is None:
        branding = {}
    if not isinstance(branding, dict) or not set(branding) <= {"title", "artwork"}:
        raise ProjectError("branding_invalid", "Branding has a title and optional artwork only")
    return {"title": clean_title(branding.get("title", "")), "artwork": _artwork(branding.get("artwork"), library)}


def preview(branding: object, library: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """What publishing would include. Never contains a path; the title is display-escaped."""
    clean = validate(branding, library)
    return {"title_html": html.escape(clean["title"]), "title": clean["title"],
            "artwork": clean["artwork"] or None, "empty": not (clean["title"] or clean["artwork"])}


def with_branding(presentation: dict[str, Any], branding: object,
                  library: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Presentation section with branding set (or removed when cleared); other keys untouched."""
    clean = validate(branding, library)
    out = {k: v for k, v in presentation.items() if k != "branding"}
    if clean["title"] or clean["artwork"]:
        out["branding"] = clean
    return out
