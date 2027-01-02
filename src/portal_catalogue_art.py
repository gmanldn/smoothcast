"""Exact public catalogue artwork for external playback; never fetch a stream.

Uses the existing title-lookup consent and pinned catalogue HTTPS transport.
Images are from narrowly validated catalogue CDN paths, not receiver URLs.
Positive results are private, bounded and reusable across restarts.
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import os
import re
import time
import threading
from urllib.parse import urlencode, urlsplit

import catalogue_https
import lookup_reason
import portal_cover


def _normal(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold())) if isinstance(value, str) else ""


_EXACT_ART_PATHS = {
    "static.tvmaze.com": r"/uploads/images/(?:medium_portrait|medium_landscape|original_untouched)/\d{1,10}/\d{1,12}\.jpg",
    "image.tmdb.org": r"/t/p/w500/[A-Za-z0-9_-]{1,160}\.jpg",  # #8908 film posters
}


def image_url(value):
    """Allow only public image paths emitted by the catalogue providers."""
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.query or parts.fragment:
        return None
    if (re.fullmatch(r"is[1-5]-ssl\.mzstatic\.com", parts.netloc)
            and re.fullmatch(r"/image/thumb/(?:[A-Za-z0-9_-]+/){2,12}[A-Za-z0-9_.-]+\.(?:jpg|jpeg|png)/\d{2,4}x\d{2,4}bb(?:-\d+)?\.jpg", parts.path)
            and all(part not in {".", ".."} for part in parts.path.split("/"))):
        return "https://" + parts.netloc + parts.path.rsplit("/", 1)[0] + "/600x600bb.jpg"
    exact = _EXACT_ART_PATHS.get(parts.netloc)
    if exact and re.fullmatch(exact, parts.path):
        return value
    return None


def catalogue_url(query, fetch, cancelled, *, film_fallback=None, qualified_film=None):
    """Exact film, song or unique series/episode art; never guess from first result."""
    kind, name, first, second = query
    if cancelled():
        return None
    if kind == "music":
        title, artist, album = name, first, second
        if not all(isinstance(value, str) and value for value in (title, artist)):
            return None
        params = {"term": " ".join(value for value in (title, artist, album or "") if value),
                  "media": "music", "entity": "song", "limit": 50}
        rows = fetch("https://itunes.apple.com/search?" + urlencode(params))
        rows = rows.get("results") if isinstance(rows, dict) else None
        if not isinstance(rows, list) or len(rows) >= 50 or cancelled():
            return None
        exact = [row for row in rows if isinstance(row, dict) and row.get("kind") == "song"
                 and _normal(row.get("trackName")) == _normal(title)
                 and _normal(row.get("artistName")) == _normal(artist)]
        if isinstance(album, str) and album.strip():
            exact = [row for row in exact
                     if _normal(row.get("collectionName")) == _normal(album)]
        track_ids = {row.get("trackId") for row in exact
                     if type(row.get("trackId")) is int and 0 < row["trackId"] <= 2**53 - 1}
        if len(track_ids) > 1:
            lookup_reason.note(lookup_reason.AMBIGUOUS)
        if (not exact or any(type(row.get("trackId")) is not int
                             or not 0 < row["trackId"] <= 2**53 - 1 for row in exact)
                or len(track_ids) != 1):
            return None
        urls = {image_url(row.get("artworkUrl100")) or image_url(row.get("artworkUrl60"))
                or image_url(row.get("artworkUrl30")) for row in exact}
        urls.discard(None)
        if len(urls) > 1:
            lookup_reason.note(lookup_reason.AMBIGUOUS)
        if len(urls) != 1:
            return None
        return next(iter(urls)) if not cancelled() else None
    if kind in {"film", "programme"}:
        if kind == "programme":
            # A bare title is a candidate, not a verified film identity. Do
            # not mistake an exact same-title series for a film.
            from external_identity import reference_film
            from link_acquisition import LinkError
            try:
                shows = fetch("https://api.tvmaze.com/search/shows?" + urlencode({"q": name}))
            except LinkError as exc:
                if exc.status not in (502, 503, 504):
                    raise
                shows = None
            except (OSError, ValueError, TimeoutError):
                shows = None
            if not isinstance(shows, list):
                # An independently documented exact film/year may still be
                # searched when the unrelated TV catalogue is unavailable.
                # Do not guess an arbitrary bare programme or bypass a
                # positive same-title series result.
                reference = reference_film(query)
                return (catalogue_url(reference[0], fetch, cancelled, film_fallback=film_fallback,
                                      qualified_film=qualified_film) if reference and not cancelled() else None)
            if (len(shows) >= 50 or cancelled()
                    or any(not isinstance(row, dict) or not isinstance(row.get("show"), dict)
                           or not _normal(row["show"].get("name")) for row in shows)
                    or any(_normal(row["show"].get("name")) == _normal(name) for row in shows)):
                if any(isinstance(row, dict) and isinstance(row.get("show"), dict)
                       and _normal(row["show"].get("name")) == _normal(name) for row in shows):
                    lookup_reason.note(lookup_reason.AMBIGUOUS)  # a series also has this bare title
                return None
        from link_acquisition import LinkError
        params = {"term": name, "media": "movie", "entity": "movie", "limit": 50}
        for country in (None, "GB"):
            if cancelled():
                return None
            if country:
                params["country"] = country
            try:
                rows = fetch("https://itunes.apple.com/search?" + urlencode(params))
            except LinkError as exc:
                if exc.status not in (502, 503, 504):
                    raise
                if kind == "programme":
                    return None
                continue
            except (OSError, ValueError, TimeoutError):
                if kind == "programme":
                    return None
                continue
            rows = rows.get("results") if isinstance(rows, dict) else None
            if not isinstance(rows, list) or (kind == "programme" and len(rows) >= 50):
                if kind == "programme":
                    return None  # incomplete evidence cannot qualify a bare title
                continue
            matches = [r for r in rows[:50] if isinstance(r, dict)
                       and r.get("kind") == "feature-movie"
                       and _normal(r.get("trackName")) == _normal(name)
                       and (kind == "programme" or (isinstance(r.get("releaseDate"), str)
                            and r["releaseDate"][:4] == str(first)))]
            if kind == "programme":
                if not matches:
                    continue  # complete storefront miss, not a conflicting match
                years = {str(r.get("releaseDate", ""))[:4] for r in matches}
                if len(years) > 1:
                    lookup_reason.note(lookup_reason.AMBIGUOUS)
                if len(years) != 1 or not re.fullmatch(r"(?:19[2-9]|20[0-4])\d", next(iter(years))):
                    return None
            # Missing artwork is not a contradictory image. Exact-work
            # metadata may be incomplete, but conflicting positive images
            # still fail closed; a second storefront cannot override them.
            urls = {next((url for field in ("artworkUrl100", "artworkUrl60", "artworkUrl30")
                          if (url := image_url(r.get(field)))), None) for r in matches}
            urls.discard(None)
            if len(urls) > 1:
                lookup_reason.note(lookup_reason.AMBIGUOUS)
            if len(urls) > 1 or cancelled():
                return None
            if kind == "programme":
                # TV search ruled out a same-title show, and the complete
                # movie response identified exactly one release year.
                year = int(next(iter(years)))
                if qualified_film is not None:
                    qualified_film(name, year)
                if not urls:
                    return film_fallback(name, year, fetch, cancelled) if film_fallback else None
            if urls:
                if kind == "film" and qualified_film is not None:
                    qualified_film(name, first)
                return next(iter(urls))
        if kind == "film" and film_fallback is not None and not cancelled():
            if qualified_film is not None:
                qualified_film(name, first)
            return film_fallback(name, first, fetch, cancelled)
        return None
    return next(iter(_episode_urls(query, fetch, cancelled)), None) if kind == "episode" else None


def _episode_urls(query, fetch, cancelled):
    """Only exact episode/series art, in rendition preference order."""
    _, name, first, second = query
    if cancelled():
        return ()
    qualified = re.fullmatch(r"(.+) \(((?:19[2-9]|20[0-4])\d)\)", name)
    show_name = qualified[1] if qualified else name
    rows = fetch("https://api.tvmaze.com/search/shows?" + urlencode({"q": show_name}))
    if not isinstance(rows, list):
        return ()
    shows = [r["show"] for r in rows[:50] if isinstance(r, dict)
             and isinstance(r.get("show"), dict)
             and _normal(r["show"].get("name")) == _normal(show_name)
             and type(r["show"].get("id")) is int and 0 < r["show"]["id"] <= 999999999
             and (not qualified or str(r["show"].get("premiered", ""))[:4] == qualified[2])]
    if len(shows) > 1:
        lookup_reason.note(lookup_reason.AMBIGUOUS)
    if len(shows) != 1 or cancelled():
        return ()
    show = shows[0]
    episode = fetch(f"https://api.tvmaze.com/shows/{show['id']}/episodebynumber?"
                    + urlencode({"season": first, "number": second}))
    if not isinstance(episode, dict) or episode.get("season") != first or episode.get("number") != second:
        return ()
    candidates = []
    for entry in (episode, show):
        image = entry.get("image")
        if isinstance(image, dict):
            for field in ("original", "medium"):
                url = image_url(image.get(field))
                if url and url not in candidates:
                    candidates.append(url)
    return tuple(candidates) if not cancelled() else ()


def _image_variants(url):
    """Retry only a smaller rendition of the very same qualified Apple image."""
    yield url
    if url.endswith("/600x600bb.jpg") and image_url(url) == url:
        yield url.rsplit("/", 1)[0] + "/100x100bb.jpg"


def _approved_image_variant(url):
    from wikimedia_duration import commons_image_url
    canonical = image_url(url)
    return (canonical is not None and url in _image_variants(canonical)) or (
        isinstance(url, str) and commons_image_url(url) == url)


def _pinned_image(url, cancelled, deadline):
    """No redirect, proxy, arbitrary DNS target or unbounded image response."""
    if not _approved_image_variant(url):
        return None
    parts = urlsplit(url)
    conn = catalogue_https._PinnedHTTPS(parts.netloc, deadline, cancelled)
    try:
        conn.connect()
        sock = conn.sock
        sock.settimeout(catalogue_https._remaining(deadline, cancelled))
        conn.request("GET", parts.path, headers={"Accept": "image/jpeg,image/png,image/webp",
                     "Accept-Encoding": "identity", "User-Agent": catalogue_https.USER_AGENT,
                     "Connection": "close"})
        with conn.getresponse() as response:
            if (response.status != 200
                    or response.getheader("Content-Encoding", "identity").lower() != "identity"):
                return None
            limit = portal_cover.MAX_ART_BYTES
            length = response.getheader("Content-Length")
            if length is not None and (not re.fullmatch(r"\d{1,10}", length) or int(length) > limit):
                return None
            data = bytearray()
            while len(data) <= limit:
                sock.settimeout(catalogue_https._remaining(deadline, cancelled))
                block = response.read1(min(65536, limit + 1 - len(data)))
                if not block:
                    break
                data.extend(block)
            return bytes(data) if len(data) <= limit and not cancelled() else None
    finally:
        conn.close()



_CANDIDATE_ART_SLOTS = threading.BoundedSemaphore(4)


def candidate_art(value, provider, cancelled):
    """Fetch the specific catalogue result's image, not a fresh title lookup."""
    url = image_url(value)
    if not url or cancelled() or not _CANDIDATE_ART_SLOTS.acquire(blocking=False):
        return None
    try:
        from link_acquisition import _https_fetch
        verified = getattr(provider, "_read_only_verified", None)
        curl = getattr(provider, "search_curl", None)
        isolated = bool(callable(verified) and verified("curl", curl))
        if not isolated and os.environ.get("SMOOTHCAST_LINK_SANDBOX"):
            return None
        deadline = time.monotonic() + 5
        for variant in _image_variants(url):
            if cancelled() or time.monotonic() >= deadline:
                return None
            end = min(deadline, time.monotonic() + 2)
            try:
                if isolated:
                    data = _https_fetch(provider.launcher, curl, variant,
                                          portal_cover.MAX_ART_BYTES, cancelled, end)
                else:
                    data = _pinned_image(variant, cancelled, end)
            except Exception:  # noqa: BLE001 - a broken image must not break identification
                continue
            mime = portal_cover._sniff(data) if isinstance(data, bytes) and len(data) <= portal_cover.MAX_ART_BYTES else None
            if mime and not cancelled():
                return portal_cover.Art(data, mime)
        return None
    finally:
        _CANDIDATE_ART_SLOTS.release()


@lru_cache(maxsize=1)
def _cache():
    import paths
    from portal_cover_cache import PreparedCoverCache
    return PreparedCoverCache(paths.cache_dir() / "catalogue-art")


def resolve_with_knowledge(query, provider, cancelled, knowledge):
    """Reuse qualified public artwork before repeating a catalogue title search."""
    if cancelled():
        return None
    path = getattr(knowledge, "path", None)
    if path is not None and query:
        from external_metadata_cache import MetadataCache
        record = MetadataCache(path).get(query)
        if cancelled():
            return None
        if isinstance(record, dict) and not record.get("refresh_required"):
            url = image_url(record.get("artwork"))
            if query[0] == "programme":
                # Keep the existing stricter one-day bare-title policy.
                age = time.time() - record["observed_at"]
                art_age = time.time() - record["field_observed_at"].get("artwork", 0)
                if not (0 <= age < 86400 and 0 <= art_age < 86400):
                    url = None
            if url:
                result = resolve(query, provider, cancelled, known_url=url)
                if cancelled():
                    return None
                if result is not None:
                    return result
                # A qualified identity can have an obsolete CDN URL. Reuse
                # the ordinary bounded catalogue path, not an arbitrary URL.
    return resolve(query, provider, cancelled)


def resolve(query, provider, cancelled, *, cache=None, fetch=None, fetch_image=None, known_url=None):
    """Run on the existing network lane with a bounded total budget."""
    if cancelled() or not query or query[0] not in {"film", "episode", "programme", "music"}:
        return None
    cache = cache if cache is not None else _cache()
    known_url = image_url(known_url)
    key = hashlib.sha256(repr((2, query, known_url) if known_url else (1, query)).encode("utf-8")).hexdigest()
    target = cache.root / (key + ".art")
    hit = None if cache.root.is_symlink() else portal_cover._read(target)
    if hit is not None and query[0] == "programme":
        # Bare aliases are weaker than exact film/year keys. Requalify them
        # after a day; do not permanently pin a possibly superseded match.
        try:
            age = time.time() - target.stat().st_mtime
            if not 0 <= age < 86400:
                hit = None
        except OSError:
            hit = None
    if hit is not None:
        return hit if not cancelled() else None
    try:
        from link_acquisition import _https_fetch
        verified = getattr(provider, "_read_only_verified", None)
        curl = getattr(provider, "search_curl", None)
        isolated = bool(callable(verified) and verified("curl", curl))
        if not isolated and os.environ.get("SMOOTHCAST_LINK_SANDBOX"):
            return None
        from wikimedia_duration import film_image_url
        budget = {"film": 22, "programme": 22, "episode": 16}.get(query[0], 12)
        deadline = time.monotonic() + budget
        def get(url):
            catalogue_https.endpoint(url)
            end = min(deadline, time.monotonic() + (2 if url.startswith("https://itunes.apple.com/") else 3))
            if cancelled() or time.monotonic() >= end:
                return None
            if isolated:
                return json.loads(_https_fetch(provider.launcher, curl, url,
                                  catalogue_https.MAX_BYTES, cancelled, end,
                                  **({"user_agent": catalogue_https.USER_AGENT} if url.startswith((
                                      "https://www.wikidata.org/", "https://commons.wikimedia.org/")) else {})))
            return catalogue_https.shared_json(url, cancelled, end)
        def image(url):
            if not _approved_image_variant(url) or cancelled() or time.monotonic() >= deadline:
                return None
            # Keep capacity for both Apple renditions AND the independent
            # identity, licence and image requests. A slow CDN must not
            # consume the entire catalogue deadline.
            commons = url.startswith("https://upload.wikimedia.org/")
            end = min(deadline, time.monotonic() + (5 if commons else 2))
            if isolated:
                return _https_fetch(provider.launcher, curl, url,
                                      portal_cover.MAX_ART_BYTES, cancelled, end,
                                      **({"user_agent": catalogue_https.USER_AGENT} if commons else {}))
            return _pinned_image(url, cancelled, end)
        def metadata(url):
            try:
                reply = (fetch or get)(url)
            except Exception:  # noqa: BLE001 - named for the page, then raised unchanged
                lookup_reason.note_failed(url)
                raise
            if reply is None:
                lookup_reason.note_failed(url)
            return reply
        qualified = []
        if known_url:
            urls = (known_url,)
        elif query[0] == "episode":
            urls = _episode_urls(query, metadata, cancelled)
        else:
            url = catalogue_url(query, metadata, cancelled, film_fallback=film_image_url,
                                qualified_film=lambda name, year: qualified.append((name, year)))
            urls = (url,) if url else ()
        if not urls or cancelled():
            return None

        def acquire(candidate):
            for variant in _image_variants(candidate):
                if cancelled() or time.monotonic() >= deadline:
                    return None
                try:
                    data = (fetch_image or image)(variant)
                except Exception:  # noqa: BLE001 - one failed rendition need not prevent fallback
                    continue
                mime = portal_cover._sniff(data) if isinstance(data, bytes) and len(data) <= portal_cover.MAX_ART_BYTES else None
                if mime and not cancelled():
                    cache._save(target, data)
                    return portal_cover.Art(data, mime) if not cancelled() else None
            return None

        for url in urls:
            if cancelled() or time.monotonic() >= deadline:
                break
            result = acquire(url)
            if result is not None:
                return result
        if (qualified and not cancelled()
                and not urls[0].startswith("https://upload.wikimedia.org/") and time.monotonic() < deadline):
            name, year = qualified[-1]
            alternative = film_image_url(name, year, metadata, cancelled)
            result = acquire(alternative) if alternative else None
            if result is not None:
                return result
        lookup_reason.note(lookup_reason.IMAGE_FAILED)  # a qualified picture exists but none loaded
        return None
    except Exception:  # noqa: BLE001 - optional metadata must never interrupt playback
        return None
