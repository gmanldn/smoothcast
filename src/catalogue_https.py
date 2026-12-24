"""Read-only, fixed-origin catalogue JSON transport, independent of download isolation.

No arbitrary destinations, redirects, proxy environment, credentials, cookies,
subprocesses or media payloads. DNS results are checked and pinned before TLS
with the original hostname. Caller owns worker admission and cancellation.
"""
from __future__ import annotations

from collections import OrderedDict
import http.client
import json
import re
import socket
import ssl
import time
import threading
from urllib.parse import parse_qs, urlsplit

from link_egress import resolve_public

MAX_BYTES = 512 * 1024
USER_AGENT = "SmoothCast/2 (https://github.com/gmanldn/smoothcast)"


def _title(value):
    return (isinstance(value, str) and 1 <= len(value.strip()) <= 200
            and all(c.isprintable() and c not in "/\\:@" for c in value))


def _integer(value, maximum):
    return bool(re.fullmatch(r"[0-9]{1,9}", value) and int(value) <= maximum)


def _wikidata_search(value):
    film = " haswbstatement:P31=Q11424"
    human = " haswbstatement:P31=Q5"
    if value.endswith(human):
        # Generated, bounded name tokens only; never allow extra operators.
        name = value.removesuffix(human)
        return bool(re.fullmatch(r"[^\W_]+~?(?: [^\W_]+~?){1,2}", name)
                    and name == name.casefold() and _title(name))
    if re.fullmatch(r"haswbstatement:P31=Q11424 haswbstatement:P161=Q[1-9]\d{0,11}", value):
        return True
    return value.endswith(film) and _title(value.removesuffix(film))


def endpoint(url):
    """Validate the complete generated route and all parameters before DNS."""
    if not isinstance(url, str) or len(url) > 4096 or any(ord(c) < 33 for c in url):
        raise ValueError("invalid catalogue URL")
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.fragment:
        raise ValueError("invalid catalogue scheme")
    host, path = parts.netloc, parts.path
    raw = parse_qs(parts.query, strict_parsing=True, max_num_fields=8, keep_blank_values=True)
    if any(len(values) != 1 for values in raw.values()):
        raise ValueError("duplicate catalogue parameter")
    params = {key: values[0] for key, values in raw.items()}
    valid = False
    if host == "itunes.apple.com" and path == "/search":
        shape = (params.get("media"), params.get("entity"), params.get("limit"))
        valid = ((set(params) == {"term", "media", "entity", "limit"}
                  or (set(params) == {"term", "media", "entity", "limit", "country"}
                      and params["country"] == "GB"))
                 and _title(params["term"]) and shape in {
                     ("movie", "movie", "50"), ("music", "song", "50"),
                     ("ebook", "ebook", "50")})
    elif host == "api.tvmaze.com" and path == "/search/shows":
        valid = set(params) == {"q"} and _title(params["q"])
    elif host == "api.tvmaze.com" and re.fullmatch(r"/shows/[1-9]\d{0,8}/episodebynumber", path):
        valid = (set(params) == {"season", "number"}
                 and _integer(params["season"], 99) and _integer(params["number"], 999)
                 and int(params["number"]) > 0)
    elif host == "www.wikidata.org" and path == "/w/api.php":
        if params.get("action") == "query":
            valid = (set(params) == {"format", "action", "generator", "gsrsearch", "gsrlimit",
                                     "prop", "wbetterms", "wbetlanguage"}
                     and params["format"] == "json" and params["generator"] == "search"
                     and _wikidata_search(params["gsrsearch"])
                     and params["gsrlimit"] == "20" and params["prop"] == "entityterms"
                     and params["wbetterms"] == "label|description" and params["wbetlanguage"] in ("en", "mul"))
        elif params.get("action") == "wbsearchentities":
            valid = (set(params) == {"format", "action", "search", "language", "type", "limit"}
                     and params["format"] == "json" and _title(params["search"])
                     and params["language"] == "en" and params["type"] == "item"
                     and params["limit"] == "20")
        elif params.get("action") == "wbgetentities":
            valid = (set(params) == {"format", "action", "ids", "props", "languages"}
                     and params["format"] == "json" and params["languages"] in ("en", "en|mul")
                     and params["props"] == "claims|labels|aliases"
                     and bool(re.fullmatch(r"Q[1-9]\d{0,11}(?:\|Q[1-9]\d{0,11}){0,4}", params["ids"])))
    elif host == "commons.wikimedia.org" and path == "/w/api.php":
        from wikimedia_duration import commons_filename
        title = params.get("titles", "")
        valid = (set(params) == {"format", "action", "titles", "prop", "iiprop", "iiextmetadatafilter"}
                 and params["format"] == "json" and params["action"] == "query"
                 and title.startswith("File:") and commons_filename(title[5:]) is not None
                 and params["prop"] == "imageinfo" and params["iiprop"] == "url|size|mime|extmetadata"
                 and params["iiextmetadatafilter"] == "LicenseShortName|AttributionRequired")
    if not valid:
        raise ValueError("catalogue endpoint not allowed")
    return host, path + "?" + parts.query


def _remaining(deadline, cancelled):
    if cancelled():
        raise TimeoutError("catalogue request cancelled")
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("catalogue deadline expired")
    return min(seconds, 3.0)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, deadline, cancelled):
        super().__init__(host, port=443, timeout=_remaining(deadline, cancelled),
                         context=ssl.create_default_context())
        self.deadline, self.cancelled = deadline, cancelled

    def connect(self):
        # No second DNS lookup, even for a mixed public/private DNS answer.
        targets = resolve_public(self.host, 443)
        for family, address in targets[:8]:
            timeout = _remaining(self.deadline, self.cancelled)
            sock = socket.socket(family, socket.SOCK_STREAM)
            try:
                sock.settimeout(timeout)
                sock.connect((address, 443))
                sock.settimeout(_remaining(self.deadline, self.cancelled))
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                return
            except ssl.SSLError:
                sock.close()
                raise
            except OSError:
                sock.close()
        raise OSError("catalogue connection unavailable")


def fetch_json(url, cancelled, deadline):
    host, target = endpoint(url)
    connection = _PinnedHTTPS(host, deadline, cancelled)
    try:
        connection.connect()
        sock = connection.sock
        sock.settimeout(_remaining(deadline, cancelled))
        connection.request("GET", target, headers={
            "Accept": "application/json", "Accept-Encoding": "identity",
            "User-Agent": USER_AGENT, "Connection": "close",
        })
        response = connection.getresponse()
        with response:
            if response.status != 200:
                raise OSError("catalogue HTTP failure")
            encoding = response.getheader("Content-Encoding", "identity")
            if encoding.lower() != "identity":
                raise ValueError("unexpected catalogue compression")
            length = response.getheader("Content-Length")
            transfer = response.getheader("Transfer-Encoding")
            if transfer is not None and (transfer.strip().lower() != "chunked" or length is not None):
                raise ValueError("invalid catalogue transfer framing")
            if length is not None and (not re.fullmatch(r"\d{1,10}", length)
                                       or int(length) > MAX_BYTES):
                raise ValueError("catalogue response too large")
            data = bytearray()
            # #8802: a reply with a Content-Length closes its socket once read.
            drained = getattr(response, "isclosed", lambda: False)
            while not drained():
                sock.settimeout(_remaining(deadline, cancelled))
                block = response.read1(min(65536, MAX_BYTES + 1 - len(data)))
                if not block:
                    break
                data.extend(block)
                if len(data) > MAX_BYTES:
                    raise ValueError("catalogue response too large")
            _remaining(deadline, cancelled)
            # read1() can silently close at premature EOF, unlike read().
            # Valid-looking JSON is not evidence of a complete HTTP message.
            if length is not None and len(data) != int(length):
                raise OSError("incomplete catalogue response")
            try:
                return json.loads(data)
            except RecursionError as exc:
                raise ValueError("catalogue JSON nesting too deep") from exc
    except http.client.HTTPException as exc:
        raise OSError("invalid catalogue response") from exc
    finally:
        connection.close()


def _shareable_response(url, result):
    """Only cache complete-looking envelopes, not provider errors or identities.

    The consumer still validates the individual records and their relevance.
    """
    if isinstance(result, dict) and ("error" in result or "errors" in result
                                     or "errorMessage" in result):
        return False
    parts = urlsplit(url)
    if parts.hostname == "itunes.apple.com" and parts.path == "/search":
        return isinstance(result, dict) and isinstance(result.get("results"), list)
    if parts.hostname == "api.tvmaze.com":
        if parts.path == "/search/shows":
            return isinstance(result, list)
        return (isinstance(result, dict) and type(result.get("id")) is int
                and result["id"] > 0)
    if parts.hostname in ("www.wikidata.org", "commons.wikimedia.org") and isinstance(result, dict):
        action = parse_qs(parts.query).get("action", [None])[0]
        if action == "wbsearchentities":
            return isinstance(result.get("search"), list)
        if action == "wbgetentities":
            return isinstance(result.get("entities"), dict)
        if action == "query":
            if "query" in result:
                query = result["query"]
                return isinstance(query, dict) and isinstance(query.get("pages"), dict)
            return "batchcomplete" in result and "continue" not in result
    return False


class _SharedCatalogue:
    """Small process-local cache of responses, not of accepted media identities."""

    def __init__(self):
        self._condition = threading.Condition()
        self._cache = OrderedDict()
        self._active = set()

    def get(self, url, cancelled, deadline, fetch):
        # Separate transport implementations; never reuse an isolated-launcher result.
        key = (url, fetch)
        with self._condition:
            while True:
                _remaining(deadline, cancelled)
                hit = self._cache.get(key)
                if hit is not None:
                    expires, raw = hit
                    if time.monotonic() < expires:
                        self._cache.move_to_end(key)
                        break
                    del self._cache[key]
                if key not in self._active:
                    if len(self._active) >= 16:
                        raise TimeoutError("catalogue sharing capacity exhausted")
                    self._active.add(key)
                    raw = None
                    break
                self._condition.wait(min(0.05, _remaining(deadline, cancelled)))
        if raw is not None:
            result = json.loads(raw)  # independently owned mutable data for each consumer
            _remaining(deadline, cancelled)
            return result
        try:
            result = fetch(url, cancelled, deadline)
            _remaining(deadline, cancelled)
            if _shareable_response(url, result):
                try:
                    raw = json.dumps(result, separators=(",", ":")).encode("utf-8")
                except (ValueError, TypeError, RecursionError):
                    # Optional sharing must not destroy the original result.
                    return result
                if len(raw) <= MAX_BYTES:
                    with self._condition:
                        self._cache[key] = (time.monotonic() + 15.0, raw)
                        self._cache.move_to_end(key)
                        while len(self._cache) > 16:
                            self._cache.popitem(last=False)
            return result
        finally:
            with self._condition:
                self._active.discard(key)
                self._condition.notify_all()


_SHARED_CATALOGUE = _SharedCatalogue()


def shared_json(url, cancelled, deadline):
    """Reuse recent fixed-origin evidence after the caller's consent checks.

    Exact endpoint validation and cancellation apply even on cache hits. Each
    consumer must still independently qualify identity, runtime and artwork.
    """
    endpoint(url)
    return _SHARED_CATALOGUE.get(url, cancelled, deadline, fetch_json)
