"""Pure playlist (M3U/PLS/XSPF) and disc-image path descriptors (Refs #8199).

Text/lexical only: no filesystem access, DNS or network. Network entries are
validated through ``input_url_policy``; callers pass already-resolved
addresses per host. Sizes are bounded.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from src.input_url_policy import check_input_url

MAX_PLAYLIST_BYTES = 256 * 1024
MAX_ENTRIES = 1000
_NET_SCHEMES = ("http", "https", "rtsp", "rtp", "udp")


@dataclass(frozen=True)
class PlaylistEntry:
    kind: str  # "network" or "local"
    target: str
    title: str


@dataclass(frozen=True)
class PlaylistResult:
    format: str
    entries: tuple
    rejected: tuple  # (target, reason) pairs
    truncated: bool
    reason: str

    @property
    def ok(self) -> bool:
        return self.reason == "ok"


def _fail(reason: str, fmt: str = "") -> PlaylistResult:
    return PlaylistResult(fmt, (), (), False, reason)


def detect_format(text: str, hint: str = "") -> str:
    h = (hint or "").lower().lstrip(".")
    if h in ("m3u", "m3u8", "pls", "xspf"):
        return "m3u" if h == "m3u8" else h
    head = text.lstrip("\ufeff \t\r\n")[:64].lower()
    if head.startswith("[playlist]"):
        return "pls"
    if head.startswith("<?xml") or head.startswith("<playlist"):
        return "xspf"
    if head.startswith("#extm3u") or head:
        return "m3u"
    return ""


def _raw_m3u(lines):
    title = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            if line.upper().startswith("#EXTINF:") and "," in line:
                title = line.split(",", 1)[1].strip()
            continue
        yield line, title
        title = ""


def _raw_pls(lines):
    files, titles = {}, {}
    for line in lines:
        m = re.match(r"\s*(File|Title)(\d{1,5})\s*=(.*)$", line, re.I)
        if m:
            (files if m.group(1).lower() == "file" else titles)[int(m.group(2))] = m.group(3).strip()
    for n in sorted(files):
        yield files[n], titles.get(n, "")


def _raw_xspf(text):
    if re.search(r"<!(DOCTYPE|ENTITY)", text, re.I):
        raise ValueError("DTD/entities not allowed")
    root = ET.fromstring(text)
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] != "track":
            continue
        loc = title = ""
        for c in el:
            name = c.tag.rsplit("}", 1)[-1]
            if name == "location" and not loc:
                loc = (c.text or "").strip()
            elif name == "title":
                title = (c.text or "").strip()
        if loc:
            yield loc, title


def _classify(target, resolver, allow_private):
    scheme = urlsplit(target).scheme.lower() if "://" in target else ""
    if scheme == "file":
        target = unquote(urlsplit(target).path)
        scheme = ""
    if scheme:
        if scheme not in _NET_SCHEMES:
            return None, f"scheme {scheme!r} not allowed"
        host = urlsplit(target).hostname or ""
        addrs = (resolver or {}).get(host.lower(), ())
        d = check_input_url(target, addrs, allow_private=allow_private)
        return ("network", target) if d.allowed else (None, d.reason)
    if re.match(r"^[A-Za-z]:[\\/]", target) is None and re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target):
        return None, "unsupported locator"
    if "\0" in target or len(target) > 2048:
        return None, "invalid path"
    if ".." in re.split(r"[\\/]+", target):
        return None, "path traversal not allowed"
    return "local", target


def parse_playlist(text, *, hint: str = "", resolver=None, allow_private: bool = False,
                   max_entries: int = MAX_ENTRIES) -> PlaylistResult:
    """Parse playlist *text*; *resolver* maps lower-case host -> addresses.

    Never raises. Entries failing policy are listed in ``rejected`` so the
    caller can surface them rather than silently dropping them.
    """
    if isinstance(text, (bytes, bytearray)):
        if len(text) > MAX_PLAYLIST_BYTES:
            return _fail("playlist too large")
        text = bytes(text).decode("utf-8", "replace")
    if not isinstance(text, str) or not text.strip():
        return _fail("empty playlist")
    if len(text) > MAX_PLAYLIST_BYTES:
        return _fail("playlist too large")
    fmt = detect_format(text, hint)
    if not fmt:
        return _fail("unknown format")
    try:
        lines = text.splitlines()
        raw = _raw_xspf(text) if fmt == "xspf" else (_raw_pls(lines) if fmt == "pls" else _raw_m3u(lines))
        entries, rejected, truncated = [], [], False
        for target, title in raw:
            if len(entries) + len(rejected) >= max_entries:
                truncated = True
                break
            kind, value = _classify(target.strip(), resolver, allow_private)
            if kind is None:
                rejected.append((target[:200], value))
            else:
                entries.append(PlaylistEntry(kind, value, title))
    except (ET.ParseError, ValueError):
        return _fail("malformed playlist", fmt)
    return PlaylistResult(fmt, tuple(entries), tuple(rejected), truncated, "ok")


@dataclass(frozen=True)
class DiscDescriptor:
    kind: str  # "iso", "bluray", "dvd"
    root: str
    navigable: bool  # title/chapter navigation expected (needs libdvdnav/libbluray)


def describe_disc_path(path: str) -> "DiscDescriptor | None":
    """Classify a path lexically as ISO image or BDMV/VIDEO_TS tree; else None.

    No filesystem access. Encryption/DRM is never handled or circumvented.
    """
    p = (path or "").strip()
    if not p or len(p) > 4096 or "\0" in p:
        return None
    parts = [s for s in re.split(r"[\\/]+", p) if s]
    if ".." in parts:
        return None
    sep = "\\" if "\\" in p and "/" not in p else "/"
    lead = p[:1] if p[:1] in "/\\" else ""
    low = [s.lower() for s in parts]
    if low and low[-1].endswith(".iso"):
        return DiscDescriptor("iso", p, True)
    for marker, kind in (("bdmv", "bluray"), ("video_ts", "dvd")):
        for i in range(len(low) - 1, -1, -1):
            if low[i] == marker:
                if i == 0:
                    return None
                return DiscDescriptor(kind, lead + sep.join(parts[:i]), True)
    return None
