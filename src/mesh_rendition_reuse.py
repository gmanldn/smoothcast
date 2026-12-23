"""Authorised verified rendition reuse across mesh nodes (#5065).

A node that has already prepared and verified a rendition for one full-content
digest and one trusted profile may offer its exact identity to an authorised
peer. The receiving node derives the identity from its own trusted,
generation-bound profile, accepts only a bounded and well-formed claim, and
adopts the offered output only after independently re-verifying its exact size
and full-content SHA-256. A stale, conflicting, partial or unauthorised offer
never becomes a cache hit, so the caller prepares locally instead.

No local paths cross the mesh, a peer never selects a profile, nothing is
inferred from a sampled hash and no receiver is ever commanded. The caller
supplies the existing authorised, bounded, verified transfer; this module opens
no socket. Fake nodes only in tests.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import re
import time

import portal_local_rendition as worker

MAX_PEERS = 2
OFFER_TIMEOUT_S = 4.0
MAX_OFFER_BYTES = worker.MAX_BYTES
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_KINDS = frozenset({"audio", "video"})


@dataclass(frozen=True)
class Offer:
    """One validated peer claim: an identity, never a path or a transfer token."""

    key: str
    digest: str
    size: int
    sha256: str


def offer(cache, source, generation, digest, kind, *, route=None,
          cancelled: Callable[[], bool] = lambda: False, compute: bool = True) -> dict | None:
    """Publish this node's verified rendition identity, or ``None``.

    Only a currently verified and servable output for the exact digest and
    profile is offered, so a peer can never adopt an unverified, stale or
    partial rendition.
    """
    try:
        options = {"reverify": True} if compute else {"compute": False}
        identity = cache.verified_rendition(source, generation, digest, kind,
                                            route=route, cancelled=cancelled, **options)
    except (ValueError, OSError):
        return None
    if identity is None:
        return None
    return {"key": identity["key"], "digest": identity["digest"], "kind": kind,
            "size": identity["size"], "sha256": identity["sha256"]}


def accept(payload, *, key, kind, max_bytes: int = MAX_OFFER_BYTES) -> Offer | None:
    """Validate one peer claim against the locally derived identity, or ``None``.

    *key* is derived by the receiver from its own trusted, generation-bound
    profile, so a peer cannot choose the profile, widen the bound or substitute
    another rendition. Every field is checked; nothing is defaulted.
    """
    if (not isinstance(payload, dict) or not _HEX64.fullmatch(key or "")
            or kind not in _KINDS):
        return None
    if (payload.get("key") != key or payload.get("kind") != kind
            or not _HEX64.fullmatch(payload.get("digest") or "")
            or not _HEX64.fullmatch(payload.get("sha256") or "")):
        return None
    size = payload.get("size")
    if type(size) is not int or not 0 < size <= max_bytes:
        return None
    return Offer(key=key, digest=payload["digest"], size=size, sha256=payload["sha256"])


def adopt(cache, source, generation, digest, kind, *, path, size, sha256,
          route=None, cancelled: Callable[[], bool] = lambda: False) -> bool:
    """Adopt one offered output; the cache re-verifies size and SHA-256 itself."""
    return cache.adopt_verified(source, generation, digest, kind, path, size, sha256,
                                route=route, cancelled=cancelled)


def peer_rendition(mesh, cache, source, generation, digest, kind, *, content_key,
                   fetch: Callable[[str, Offer], "Path | None"],
                   route=None, cancelled: Callable[[], bool] = lambda: False,
                   deadline_s: float = OFFER_TIMEOUT_S,
                   max_bytes: int = MAX_OFFER_BYTES,
                   clock: Callable[[], float] = time.monotonic) -> bool:
    """Reuse an authorised peer's verified rendition, else leave local fallback.

    Asks at most :data:`MAX_PEERS` current holders of the exact content key, as
    ``mesh_prepared_art.peer_artwork`` does, within a bounded deadline. Any
    refusal, malformed or mismatching claim, transfer or verification failure
    returns ``False`` without recording anything, so the caller prepares
    locally and nothing partial or unverified is ever reused.

    *fetch* is the caller's existing authorised, bounded and verified transfer:
    it downloads the offered rendition to a private temporary file and returns
    its path, or ``None``. Adoption re-verifies that file independently.
    """
    if mesh is None or cancelled() or not isinstance(deadline_s, (int, float)) or deadline_s <= 0:
        return False
    try:
        key = worker.rendition_key(digest, kind, route=route)
    except ValueError:
        return False
    if not isinstance(content_key, str) or not content_key:
        return False
    end = clock() + deadline_s
    try:
        origins = mesh._peers_with(content_key)[:MAX_PEERS]
    except Exception:  # noqa: BLE001 - a closing or optional mesh must not block playback
        return False
    for origin in origins:
        if cancelled() or clock() >= end:
            return False
        try:
            status, body = mesh.fetcher(origin, "/mesh/library/entry/" + content_key,
                                        {"revalidate": "1", "rendition": key})
        except Exception:  # noqa: BLE001 - an optional peer must not block local preparation
            continue
        if status != 200 or not isinstance(body, dict) or body.get("ok") is not True:
            continue
        claim = accept(body.get("rendition"), key=key, kind=kind, max_bytes=max_bytes)
        if claim is None or cancelled() or clock() >= end:
            continue
        try:
            received = fetch(origin, claim)
        except Exception:  # noqa: BLE001 - a failed peer transfer falls back locally
            received = None
        if received is None:
            continue
        if (not cancelled() and clock() < end
                and adopt(cache, source, generation, digest, kind, path=received,
                          size=claim.size, sha256=claim.sha256, route=route,
                          cancelled=cancelled)):
            return True
        try:
            Path(received).unlink()
        except OSError:
            pass
    return False
