"""Fetch an exact develop commit as an HTTPS archive, with no git and no checkout (#1695).

An installed copy updates from the official remote only: it asks GitHub for the develop tip,
downloads the archive pinned to that full SHA, unpacks it through ``managed_archive`` (bounded,
fail-closed, nothing executed) and records the build marker the installed readers already use
(``src/.smoothcast-build``: SHA, then commit date). Stdlib only, so Windows, macOS and Linux
behave the same and neither ``git`` nor ``wget`` has to exist. Local checkout state is never read.

Trust is the owner rule of 2026-11-28: the exact SHA from the official HTTPS origin. A signature
GitHub reports as invalid is still refused; unsigned is accepted.
"""
from __future__ import annotations

import http.client
import json
import os
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.request

REPO = "gmanldn/smoothcast"
API = f"https://api.github.com/repos/{REPO}"
ARCHIVE = f"https://codeload.github.com/{REPO}/tar.gz/{{sha}}"
HOSTS = ("api.github.com", "codeload.github.com")
MAX_BYTES = 256 * 1024 * 1024
ARCHIVE_BUDGET_S = 120.0  # elapsed transfer budget, checked between bounded reads
MAX_JSON = 1024 * 1024
# Ancestry (#3003, #2985): never a single large GitHub `compare` answer (it grows with the gap and
# its `files` list is unbounded). Walk the tip's commit list in fixed-size pages instead; every
# page is small, individually capped and counted, and the whole walk has a page and time budget.
WALK_PAGE = 100                      # commits per page (GitHub maximum)
MAX_WALK_PAGES = 30                  # 3000 commits behind; further is "not provably forward"
MAX_PAGE_JSON = 2 * 1024 * 1024      # 100 commits are ~0.3 MiB; 2 MiB is generous, not unbounded
WALK_BUDGET_S = 30.0                 # whole walk, however many pages
MARKER = Path("src") / ".smoothcast-build"
_SHA = re.compile(r"[0-9a-f]{40}")
_BAD_SIGNATURE = {"invalid", "malformed_signature"}


# url -> (etag, body), least recently used first. Only saves bandwidth: an unauthenticated 304 still
# counts against the API rate limit, and the cache is per process.
_CACHE: OrderedDict[str, tuple[str, bytes]] = OrderedDict()
_CACHE_MAX = 32


class FetchError(RuntimeError):
    """The archive could not be fetched, bounded or verified."""


class RateLimitError(FetchError):
    """GitHub explicitly asked this client to stop making REST requests."""

    def __init__(self, status: int, headers):
        self.reset_at = None
        headers = headers or {}
        try:
            reset = int(headers.get("X-RateLimit-Reset", "0"))
            if 0 < reset < 253402300799:
                self.reset_at = reset
        except (TypeError, ValueError):
            pass
        try:
            retry = int(headers.get("Retry-After", "0"))
            if 0 < retry <= 86400:
                self.reset_at = max(self.reset_at or 0, int(time.time()) + retry)
        except (TypeError, ValueError):
            pass
        detail = f"HTTP {status} (GitHub API rate limit exhausted)"
        limit = headers.get("X-RateLimit-Limit", "")
        if isinstance(limit, str) and re.fullmatch(r"[0-9]{1,8}", limit):
            if headers.get("X-RateLimit-Remaining") == "0":
                detail += f"; 0/{limit} requests remaining"
        if self.reset_at:
            try:
                reset_text = datetime.fromtimestamp(self.reset_at, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                detail += f"; retry after {reset_text}"
            except (OSError, OverflowError, ValueError):
                self.reset_at = None
        super().__init__(detail + " fetching api.github.com")


def official_url(url: object) -> bool:
    """True for an https URL on an official host, with no userinfo (egress model, #2890)."""
    if not isinstance(url, str) or not url.startswith("https://"):
        return False
    authority = url[8:].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    return authority in HOSTS


class _OfficialRedirects(urllib.request.HTTPRedirectHandler):
    """Re-check every redirect hop against the official-host allow-list (#2890)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not official_url(newurl):
            raise urllib.error.URLError("refusing a redirect outside the official hosts")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_OfficialRedirects)


def default_open(request, timeout: float):
    """The updater's only network opener: official hosts, redirect hops re-checked."""
    return _OPENER.open(request, timeout=timeout)


def _open(url: str, opener, accept: str, timeout: float, etag: str = ""):
    if not official_url(url):
        raise FetchError("refusing a URL outside the official hosts")
    request = urllib.request.Request(url, headers={
        "Accept": accept, "User-Agent": "smoothcast-updater", "X-GitHub-Api-Version": "2022-11-28",
        **({"If-None-Match": etag} if etag else {})})
    try:
        return (opener or default_open)(request, timeout=timeout)
    except (OSError, http.client.HTTPException) as exc:
        host = url.split("/")[2]
        if isinstance(exc, urllib.error.HTTPError):
            detail = f"HTTP {exc.code}"
            headers = exc.headers or {}
            if host == "api.github.com" and (
                exc.code == 429 or exc.code == 403 and (
                    headers.get("X-RateLimit-Remaining") == "0" or headers.get("Retry-After")
                )
            ):
                raise RateLimitError(exc.code, headers) from exc
        elif isinstance(exc, urllib.error.URLError):
            # Report the exception category, never proxy URLs or credentials.
            detail = f"URLError ({type(exc.reason).__name__})"
        else:
            detail = type(exc).__name__
        raise FetchError(f"{detail} fetching {host}") from exc


def _json(url: str, opener, timeout: float = 15.0, limit: int = MAX_JSON, cache: bool = True):
    cached = _CACHE.get(url) if cache else None
    try:
        response = _open(url, opener, "application/vnd.github+json", timeout, cached[0] if cached else "")
    except FetchError as exc:
        if cached and getattr(exc.__cause__, "code", None) == 304:
            _CACHE.move_to_end(url)
            return _decode(cached[1])
        raise
    try:
        with response:
            raw = response.read(limit + 1)
            etag = (getattr(response, "headers", None) or {}).get("ETag") or ""
    except (OSError, http.client.HTTPException) as exc:
        raise FetchError(f"{type(exc).__name__} reading {url.split('/')[2]}") from exc
    if len(raw) > limit:
        raise FetchError("API answer too large")
    data = _decode(raw)
    if etag and cache:
        _CACHE[url] = (etag, raw)
        _CACHE.move_to_end(url)
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    return data


def _decode(raw: bytes):
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise FetchError("API answer was not JSON") from exc
    if not isinstance(data, (dict, list)):
        raise FetchError("unexpected API answer")
    return data


def latest_tip_checked(opener=None, branch: str = "develop") -> str:
    """Exact official tip, retaining safe diagnostics for explicit maintenance."""
    data = _json(f"{API}/commits/{branch}", opener)
    sha = data.get("sha") if isinstance(data, dict) else None
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise FetchError("official GitHub tip response did not contain an exact commit SHA")
    return sha


def latest_tip(opener=None, branch: str = "develop") -> str | None:
    """Exact tip of ``branch`` or None (offline, rate-limited, odd answer)."""
    try:
        return latest_tip_checked(opener, branch)
    except FetchError:
        return None


def recent_history(count: int, opener=None, branch: str = "develop") -> list[str]:
    """Newest-first SHAs of ``branch`` (no git needed); raises FetchError on any odd answer."""
    data = _json(f"{API}/commits?sha={branch}&per_page={count}", opener)
    shas = [item.get("sha") for item in data if isinstance(item, dict)] if isinstance(data, list) else []
    if not shas or len(shas) > count or not all(isinstance(x, str) and _SHA.fullmatch(x) for x in shas):
        raise FetchError("unexpected history answer")
    return shas


def is_forward(installed: str | None, tip: str, opener=None, *, max_pages: int = MAX_WALK_PAGES,
               budget_s: float = WALK_BUDGET_S, clock=time.monotonic,
               raise_rate_limit: bool = False) -> bool:
    """``installed`` is an ancestor of (or equal to) ``tip``; unknown installed allowed.

    Bounded: pages of ``WALK_PAGE`` commits reachable from ``tip`` are read newest first until
    ``installed`` appears (ancestor: True) or the history ends (not an ancestor: False). Running out
    of pages, time or answer size is "not provably forward" and fails closed.
    """
    if not installed:
        return True
    if not (_SHA.fullmatch(installed) and _SHA.fullmatch(tip)):
        return False
    if installed == tip:
        return True
    started = clock()
    for page in range(1, max(0, max_pages) + 1):
        if clock() - started > budget_s:
            return False
        try:
            data = _json(f"{API}/commits?sha={tip}&per_page={WALK_PAGE}&page={page}", opener,
                         limit=MAX_PAGE_JSON, cache=False)
        except RateLimitError:
            if raise_rate_limit:
                raise
            return False
        except FetchError:
            return False
        if not isinstance(data, list):
            return False  # an invalid API payload cannot prevent an independent proof
        shas = [item.get("sha") for item in data if isinstance(item, dict)]
        if (len(shas) != len(data) or len(shas) > WALK_PAGE
                or not all(isinstance(x, str) and _SHA.fullmatch(x) for x in shas)
                or (page == 1 and (not shas or shas[0] != tip))):
            return False
        if installed in shas:
            return True
        if len(shas) < WALK_PAGE:
            return False
    return False


def _field(value: object, *keys: str) -> object:
    """Walk nested JSON objects; any non-object on the way yields None, never raises."""
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _commit_date(info: dict) -> str:
    stamp = _field(info, "commit", "committer", "date")
    if not isinstance(stamp, str):
        raise FetchError("commit date missing")
    match = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)Z", stamp)
    if not match:
        raise FetchError("commit date missing")
    year, month, day, hour, minute, second = match.groups()
    return f"{year}-{month}-{day} {hour}{minute}{second}"


def fetch_stage(stage_root: Path, tip: str, opener=None) -> Path:
    """Download and unpack exactly ``tip`` into ``stage_root/<sha12>``; reuse a verified stage."""
    import managed_archive
    import managed_generations
    if not _SHA.fullmatch(tip or ""):
        raise FetchError("candidate is not an exact commit")
    stage_root = Path(stage_root)
    final = stage_root / tip[:12]
    if final.exists() or final.is_symlink():
        verify_stage(final, tip)
        return final
    info = _json(f"{API}/commits/{tip}", opener)
    if not isinstance(info, dict) or info.get("sha") != tip:
        raise FetchError("GitHub answered for a different commit")
    reason = _field(info, "commit", "verification", "reason")
    if isinstance(reason, str) and reason in _BAD_SIGNATURE:
        raise FetchError("candidate has a bad signature; refusing")
    date = _commit_date(info)
    try:
        stage_root.mkdir(parents=True, exist_ok=True)
        scratch = Path(tempfile.mkdtemp(prefix=".fetch-", dir=stage_root))
    except OSError as exc:
        raise FetchError(f"staging failed: {type(exc).__name__}") from exc
    try:
        archive = scratch / "source.tar.gz"
        deadline = time.monotonic() + ARCHIVE_BUDGET_S
        with _open(ARCHIVE.format(sha=tip), opener, "application/octet-stream", 60.0) as response, \
                open(archive, "wb") as out:
            total = 0
            # HTTPResponse.read1 returns available bytes without waiting to fill
            # the whole buffer. Retain read for compatible injected transports.
            read = getattr(response, "read1", response.read)
            while True:
                if time.monotonic() >= deadline:
                    raise FetchError("archive transfer exceeded its time budget")
                chunk = read(1 << 20)
                if time.monotonic() >= deadline:
                    raise FetchError("archive transfer exceeded its time budget")
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BYTES:
                    raise FetchError("archive larger than the allowed size")
                out.write(chunk)
        tree = scratch / "tree"
        try:
            managed_archive.unpack_archive(archive, tree, strip_prefix=f"smoothcast-{tip}")
        except managed_generations.StageError as exc:
            raise FetchError(f"archive refused: {exc}") from exc
        (tree / MARKER).write_bytes(f"{tip}\n{date}\n".encode("ascii"))
        if final.exists() or final.is_symlink():
            verify_stage(final, tip)
        else:
            os.replace(tree, final)
    except (OSError, http.client.HTTPException) as exc:
        raise FetchError(f"staging failed: {type(exc).__name__}") from exc
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return final


def verify_stage(stage: Path, tip: str) -> None:
    """A reusable archive stage is a private plain directory whose marker names ``tip``."""
    stage = Path(stage)
    marker = stage / MARKER
    if stage.is_symlink() or not stage.is_dir() or marker.is_symlink() or not marker.is_file():
        raise FetchError("staged path is not a private archive directory")
    try:
        named = marker.read_text(encoding="utf-8").splitlines()[:1]
    except (OSError, UnicodeError) as exc:
        raise FetchError("staged marker is unreadable") from exc
    if named != [tip]:
        raise FetchError("staged revision does not match pinned candidate")


def is_archive_stage(stage: Path) -> bool:
    """True for a stage this module made (marker present, no ``.git``)."""
    stage = Path(stage)
    return not (stage / ".git").exists() and (stage / MARKER).is_file()
