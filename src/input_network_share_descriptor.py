"""Pure SMB/NFS network-share descriptor (Refs #8199, parent #8178).

Parses smb:// and nfs:// locators into an immutable descriptor and applies a
credentials policy: explicit user consent is required, credentials embedded in
the locator are rejected (they would leak into logs and persisted queues), and
the descriptor never carries a secret. Callers supply credentials out of band
via an OS keyring or prompt. No network access happens here.
"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

_SCHEMES = {"smb": 445, "nfs": 2049}
_MAX_PATH = 1024


@dataclass(frozen=True)
class ShareDescriptor:
    scheme: str
    host: str
    port: int
    path: str
    needs_credentials: bool  # smb may prompt; nfs is host-based
    persist_secret: bool = False  # always False: secrets are never stored
    live: bool = False
    seekable: bool = True

    def redacted(self) -> str:
        """Log-safe form; contains no credentials by construction."""
        return f"{self.scheme}://{self.host}:{self.port}{self.path}"


@dataclass(frozen=True)
class ShareResult:
    descriptor: "ShareDescriptor | None"
    reason: str

    @property
    def ok(self) -> bool:
        return self.descriptor is not None


def _fail(reason: str) -> ShareResult:
    return ShareResult(None, reason)


def describe_network_share(locator: str, *, consent: bool = False) -> ShareResult:
    """Return a descriptor for an smb/nfs locator, or a denial reason. Never raises."""
    text = (locator or "").strip()
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return _fail("malformed locator")
    scheme = parts.scheme.lower()
    if scheme not in _SCHEMES:
        return _fail(f"scheme {scheme!r} is not a network share")
    if parts.username is not None or parts.password is not None:
        return _fail("credentials in locator are not allowed")
    if parts.query or parts.fragment:
        return _fail("unexpected parameters")
    if not consent:
        return _fail("network share access requires explicit user consent")
    host = (parts.hostname or "").strip()
    if not host:
        return _fail("host required")
    path = unquote(parts.path)
    if len(path) > _MAX_PATH or any(ord(c) < 32 for c in path) or ".." in path.split("/"):
        return _fail("invalid share path")
    if not path.strip("/"):
        return _fail("share path required")
    return ShareResult(ShareDescriptor(scheme, host, port or _SCHEMES[scheme], path, scheme == "smb"), "ok")
