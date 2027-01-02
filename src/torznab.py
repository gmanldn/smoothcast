"""Torznab, the protocol Prowlarr, Jackett and similar indexer apps speak (#10479).

One request at a time to an address the host typed: ``t=caps``, ``t=search``,
``t=movie`` or ``t=tvsearch``. This module owns what makes that safe: which
addresses may be asked, a connection that goes only where it was checked, bounded
time and size, a parser that refuses entities, and errors that carry no text from
the server or from the request, because both can hold the host's key.
"""
from __future__ import annotations

from dataclasses import dataclass
import http.client
import io
import ipaddress
import re
import socket
import ssl
import time
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from xml.etree import ElementTree

import egress
import find_schema
import tls_trust
import tracker_book
from lan_address import _unwrap, is_wrapper_or_metadata
from link_egress import is_public_address

MAX_ADDRESS = 512
MAX_CAPS_BYTES = 256 * 1024
MAX_FEED_BYTES = 2 * 1024 * 1024
MAX_TORRENT_BYTES = 2 * 1024 * 1024
MAX_HEADER_BYTES = 32 * 1024
MAX_ELEMENTS = 40_000
MAX_DEPTH = 16
MAX_ITEMS = 1000          # read from one answer; Jackett ignores the size asked for
MAX_ROWS = 100            # kept from one answer, most shared first
MAX_TRACKERS = 20
MAX_RETRY_AFTER = 3600
CONNECT_SECONDS = 5.0
_POLL = 0.2
_NS = "{http://torznab.com/schemas/2015/feed}"
_LOCAL_NAMES = (".local", ".localhost", ".lan", ".home", ".internal", ".home.arpa")
# Tailscale's own ranges (tailscale.com/kb/1033). Some internet providers use the first one too,
# so the page says to use it only for a machine on the host's own Tailscale network.
_TAILSCALE = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
_KEY = re.compile(r"[\x21-\x7e]{1,256}")
_HEX40 = re.compile(r"[0-9a-fA-F]{40}")

# What a search may ask for: caps section -> ``t`` value.
MODES = {"search": "search", "movie-search": "movie", "tv-search": "tvsearch"}
PARAMETERS = ("q", "imdbid", "season", "ep")
# Offered to the host. Console, PC and adult categories are not (rule of 25 December 2026).
CATEGORIES = {2000: "Films", 3000: "Audio", 5000: "TV", 7000: "Books", 8000: "Other"}
_KINDS = {5: "show", 2: "film", 3: "music", 7: "book"}


class Fault(OSError):
    """Why a request gave nothing usable: one fixed word and a wait, never the server's text."""

    def __init__(self, kind: str, retry_after: int = 0):
        super().__init__("indexer request failed: " + kind)
        self.kind, self.retry_after = kind, retry_after


# ---------------------------------------------------------------- addresses

def _ip_scope(text: str) -> str | None:
    """``local`` for this computer and private addresses, ``tailscale``, ``internet``, or None for none."""
    ip = _unwrap(text)
    if ip is None or is_wrapper_or_metadata(ip):
        return None
    if any(ip in net for net in _TAILSCALE):   # the metadata address in this range is refused above
        return "tailscale"
    if is_public_address(str(ip)):
        return "internet"
    if ip.is_loopback or egress.is_rfc1918(str(ip)) or (
            ip.version == 6 and ip in ipaddress.ip_network("fc00::/7")):
        return "local"
    return None


def host_scope(host: str) -> str | None:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if re.fullmatch(r"[0-9.]+|0x[0-9a-f.x]*", host):   # 127.1 and friends: some resolvers read them as numbers
            return None
        if host.endswith(".ts.net"):   # http is fine only because every address it has must be Tailscale's
            return "tailscale"
        return "local" if "." not in host or host.endswith(_LOCAL_NAMES) else "internet"
    return _ip_scope(host)


@dataclass(frozen=True)
class Address:
    """A checked base address. Requests go to ``<base>/api``."""
    scheme: str
    host: str
    port: int
    path: str
    scope: str

    @property
    def origin(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{host}:{self.port}"

    @property
    def text(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        shown = "" if self.port == (443 if self.scheme == "https" else 80) else f":{self.port}"
        return f"{self.scheme}://{host}{shown}{self.path}"


def parse_address(value: object) -> Address:
    """The base address a host typed or pasted. No message repeats it: a pasted one can hold the key."""
    text = value.strip() if isinstance(value, str) else ""
    if not 1 <= len(text) <= MAX_ADDRESS or any(not 32 < ord(c) < 127 for c in text) or "\\" in text:
        raise ValueError("Enter the whole address, starting with http:// or https://.")
    try:
        url = urlsplit(text)
        host, port = (url.hostname or "").rstrip("."), url.port
    except ValueError:
        raise ValueError("Enter the whole address, starting with http:// or https://.") from None
    if url.scheme not in ("http", "https") or not host or port == 0:
        raise ValueError("Enter the whole address, starting with http:// or https://.")
    if "@" in url.netloc:
        raise ValueError("Leave the sign-in name and password out of the address.")
    if url.query or url.fragment or "?" in text or "#" in text:
        raise ValueError("Leave out everything from the ? onwards. The API key goes in its own box.")
    if not re.fullmatch(r"[a-z0-9._-]{1,253}|[0-9a-f:.]{2,45}", host):
        raise ValueError("That address has characters that cannot be used.")
    path = url.path.rstrip("/")
    if path.endswith("/api"):
        path = path[:-4]
    if not re.fullmatch(r"[A-Za-z0-9._~!$&'()*+,;=:@%/-]*", path) or re.search(r"(^|/)\.\.?(/|$)|%2e|%2f|%5c", path, re.I):
        raise ValueError("That address has characters that cannot be used.")
    scope = host_scope(host)
    if scope is None:
        raise ValueError("That address is not this computer, your home network, a Tailscale network or the internet, so it cannot be used.")
    if scope == "internet" and url.scheme != "https":
        raise ValueError("An address on the internet must start with https://, so that your key is sent encrypted. "
                         "Plain http:// only works for this computer, your home network and Tailscale.")
    return Address(url.scheme, host, port or (443 if url.scheme == "https" else 80), path, scope)


def valid_key(value: object) -> str:
    """The API key, trimmed; empty when the app has none. Never repeated in the message."""
    key = value.strip() if isinstance(value, str) else None
    if key is None or (key and not _KEY.fullmatch(key)):
        raise ValueError("That API key has spaces or characters a key cannot have. Copy it again from the app.")
    return key


def _addresses(address: Address, resolver) -> list[str]:
    """Every address the name has, only if all of them are where the host said the indexer is."""
    try:
        ipaddress.ip_address(address.host)
        found = [address.host]
    except ValueError:
        try:
            found = [str(row[4][0]) for row in resolver(address.host, address.port, type=socket.SOCK_STREAM)]
        except (OSError, ValueError):   # ValueError covers a label the resolver cannot encode
            raise Fault("name") from None
    if address.scope == "local":   # a home name often also lists link-local IPv6, which is never used
        found = [one for one in found if not getattr(_unwrap(one), "is_link_local", False)]
    found = list(dict.fromkeys(found))
    if not found:
        raise Fault("name")
    if any(_ip_scope(one) != address.scope for one in found) or address.host == "localhost" and not all(
            getattr(_unwrap(one), "is_loopback", False) for one in found):   # the page says it is this computer
        raise Fault("address")
    if address.host == "localhost":   # Windows takes two seconds to refuse ::1, and most apps answer on 127.0.0.1
        found.sort(key=lambda one: ":" in one)
    return found[:4]


# ---------------------------------------------------------------- one request

class _Wire(io.RawIOBase):
    """A socket whose every read stops at the deadline, on cancellation, and at a byte limit.

    A server that sends one byte at a time cannot outlast it: the clock is checked
    before each read, not only between complete lines.
    """

    def __init__(self, sock, check, limit: int):
        self.sock, self.check, self.left = sock, check, limit

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        while True:
            self.sock.settimeout(min(_POLL, self.check()))
            try:
                count = self.sock.recv_into(buffer)
            except (TimeoutError, ssl.SSLWantReadError):
                continue
            self.left -= count
            if self.left < 0:
                raise Fault("size")
            return count


class _Reply:
    """What ``http.client.HTTPResponse`` needs of a socket."""

    def __init__(self, wire: _Wire):
        self.wire = wire

    def makefile(self, _mode):
        return io.BufferedReader(self.wire, 16384)


def _connect(address: Address, check, resolver, dial, tls):
    last: Fault = Fault("connect")
    for ip in _addresses(address, resolver):
        try:
            sock = dial((ip, address.port), min(CONNECT_SECONDS, check()))
        except TimeoutError:
            check()
            last = Fault("connect")
            continue
        except OSError:
            continue
        try:
            # The connection itself is checked too, not only the name's answer.
            if _ip_scope(str(sock.getpeername()[0])) != address.scope:
                raise Fault("address")
            if address.scheme == "https":
                sock.settimeout(min(CONNECT_SECONDS, check()))
                sock = (tls or tls_trust.default_context()).wrap_socket(sock, server_hostname=address.host)
            return sock
        except ssl.SSLError:
            sock.close()
            raise Fault("certificate") from None
        except TimeoutError:
            sock.close()
            check()
            last = Fault("connect")
        except OSError as exc:
            sock.close()
            if isinstance(exc, Fault):
                raise
    raise last


def _retry_after(value: str | None, now=time.time) -> int:
    if not value:
        return 0
    if re.fullmatch(r"[0-9]{1,9}", value.strip()):
        return min(MAX_RETRY_AFTER, int(value))
    try:
        return max(0, min(MAX_RETRY_AFTER, int(parsedate_to_datetime(value).timestamp() - now())))
    except (TypeError, ValueError, OverflowError):
        return 0


def _get(address: Address, target: str, limit: int, cancelled, deadline: float, *, key: str = "",
         clock=time.monotonic, resolver=socket.getaddrinfo, dial=socket.create_connection, tls=None):
    """``(status, headers, body)`` of one GET. Redirects are returned, never followed.

    ``key`` goes in a header. Nothing raised here holds it or the target, which can carry one too.
    """
    def check() -> float:
        if cancelled():
            raise Fault("cancelled")
        left = deadline - clock()
        if left <= 0:
            raise Fault("slow")
        return max(0.01, left)

    sock = response = None
    try:
        check()
        sock = _connect(address, check, resolver, dial, tls)
        host = f"[{address.host}]" if ":" in address.host else address.host
        default = address.port == (443 if address.scheme == "https" else 80)
        sock.settimeout(min(CONNECT_SECONDS, check()))
        sock.sendall((f"GET {target} HTTP/1.1\r\nHost: {host}{'' if default else ':%d' % address.port}\r\n"
                      + (f"X-Api-Key: {key}\r\n" if key else "") +
                      "User-Agent: SmoothCast\r\nAccept: */*\r\nAccept-Encoding: identity\r\n"
                      "Connection: close\r\n\r\n").encode("ascii"))
        response = http.client.HTTPResponse(
            _Reply(_Wire(sock, check, limit + MAX_HEADER_BYTES)), method="GET")   # type: ignore[arg-type]
        response.begin()
        declared = response.getheader("Content-Length") or ""
        if response.status == 200 and declared.isdigit() and int(declared) > limit:
            raise Fault("size")
        body = response.read(limit + 1) if response.status == 200 else b""
        if len(body) > limit:
            raise Fault("size")
        if response.status == 200 and declared.isdigit() and len(body) != int(declared):
            raise Fault("broken")
        check()
        return response.status, response.headers, body
    except Fault:
        raise
    except TimeoutError:
        raise Fault("slow") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise Fault("broken") from None
    finally:
        if response is not None:
            response.close()
        if sock is not None:
            sock.close()


def ask(address: Address, key: str, params: dict, limit: int, cancelled, deadline: float, *,
        header: bool = False, **wire) -> ElementTree.Element:
    """The XML answer to one query, or ``Fault``. ``params`` are ours; the key is added here only.

    Prowlarr takes the key in a header. Torznab itself only knows it as a parameter.
    """
    query = urlencode({**params, **({"apikey": key} if key and not header else {})}, quote_via=quote)
    body, wait = _body(address, f"{address.path}/api?{query}", limit, cancelled, deadline,
                       key=key if header else "", **wire)
    root = parse_xml(body)
    if root.tag == "error":   # sent with HTTP 200; its description is the server's text, so it is not kept
        raise Fault(_error_kind(root.get("code")), wait)
    return root


def ask_json(address: Address, path: str, key: str, limit: int, cancelled, deadline: float, **wire) -> bytes:
    """The answer to one of our fixed API paths, with the key in a header only."""
    return _body(address, address.path + path, limit, cancelled, deadline, key=key, **wire)[0]


def _body(address: Address, target: str, limit: int, cancelled, deadline: float, **wire) -> tuple[bytes, int]:
    """The body of a good answer and any ``Retry-After``; every other status is a ``Fault``."""
    status, headers, body = _get(address, target, limit, cancelled, deadline, **wire)
    wait = _retry_after(headers.get("Retry-After"))
    if 300 <= status < 400:
        raise Fault("moved")
    if status in (401, 403):
        raise Fault("key")
    if status in (429, 503):
        raise Fault("busy", wait)
    if status in (404, 410):
        raise Fault("missing")
    if status != 200:
        raise Fault("status", wait)
    return body, wait


def _error_kind(code: object) -> str:
    text = str(code or "")
    number = int(text) if re.fullmatch(r"[0-9]{1,5}", text) else -1
    if 100 <= number <= 199:
        return "key"
    if number in (429, 500, 501):
        return "busy"
    if number == 201:
        return "setup"
    return "refused"


# ---------------------------------------------------------------- XML

class _Tree(ElementTree.TreeBuilder):
    """Stops while reading, not after: a small answer can still describe a huge or deep tree."""

    def __init__(self):
        super().__init__()
        self.count = self.depth = 0

    def doctype(self, *_args):
        raise Fault("format")

    def start(self, tag, attrs):
        self.count += 1
        self.depth += 1
        if self.count > MAX_ELEMENTS or self.depth > MAX_DEPTH:
            raise Fault("format")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


def parse_xml(raw: bytes) -> ElementTree.Element:
    """A UTF-8 document with no document type, so no entity can be declared or expanded."""
    try:
        text = raw.decode("utf-8-sig")
        if "\x00" in text or "<!DOCTYPE" in text or "<!ENTITY" in text:
            raise Fault("format")
        return ElementTree.fromstring(text, parser=ElementTree.XMLParser(target=_Tree()))
    except Fault:
        raise
    except (ValueError, ElementTree.ParseError):   # ValueError covers UnicodeError
        raise Fault("format") from None


def label(value: object, most: int) -> str:
    """Untrusted words as one short printable line. The page still sets it as text, never as markup."""
    return "".join(c for c in " ".join(str(value or "").split()) if c.isprintable())[:most].strip()


def _number(value: object, digits: int) -> int | None:
    text = str(value or "").strip()
    return int(text) if text.isascii() and text.isdigit() and len(text) <= digits else None


# ---------------------------------------------------------------- capabilities

def parse_caps(root: ElementTree.Element) -> dict:
    """What an indexer offers: ``{"app", "modes": {t: [params]}, "categories": [ids], "limit"}``."""
    section = root.find("searching") if root.tag == "caps" else None
    if section is None:
        raise Fault("format")
    modes = {}
    for name, kind in MODES.items():
        node = section.find(name)
        if node is None or node.get("available") != "yes":
            continue
        # The attribute is optional; a plain search always takes words.
        listed = {p.strip() for p in (node.get("supportedParams") or "q").split(",")}
        if usable := [p for p in PARAMETERS if p in listed]:
            modes[kind] = usable
    offered = {_number(node.get("id"), 6) for node in root.findall("categories/category")}
    server, limits = root.find("server"), root.find("limits")
    most = _number(limits.get("max"), 5) if limits is not None else None
    return {"app": label(server.get("title"), 40) if server is not None else "", "modes": modes,
            "categories": [n for n in CATEGORIES if n in offered], "limit": min(MAX_ROWS, most or MAX_ROWS)}


def _bare_year(text: str) -> str:
    return re.sub(r"\(((?:19|20)\d\d)\)", r"\1", text)


def queries(caps: dict, text: str, episode=None, imdb: str | None = None) -> list[dict]:
    """The requests that ask for ``text`` with only what the indexer says it understands; may be none."""
    modes = caps["modes"]
    # Find writes an identified film as "Title (2008)", but release names have a bare year and many sites
    # match words as typed. Prowlarr passes the brackets on, so they would hide those releases.
    text, episode = _bare_year(text), episode and (_bare_year(episode[0]), *episode[1:])
    if imdb:   # an id is not a title: searching for it as words finds nothing and would read as "no torrents"
        found = [{"t": t, "imdbid": imdb[2:]} for t in ("movie", "tvsearch") if "imdbid" in modes.get(t, ())]
    elif episode and {"q", "season", "ep"} <= set(modes.get("tvsearch", ())):
        found = [{"t": "tvsearch", "q": episode[0], "season": str(episode[1]), "ep": str(episode[2])}]
    elif "q" in modes.get("search", ()):
        found = [{"t": "search", "q": text}]
    else:
        found = [{"t": t, "q": text} for t in ("movie", "tvsearch") if "q" in modes.get(t, ())]
    return found


# ---------------------------------------------------------------- results

def _attrs(item: ElementTree.Element, name: str) -> list[str]:
    return [node.get("value") or "" for node in item.findall(_NS + "attr") if (node.get("name") or "").casefold() == name]


def _trackers(magnet: str) -> tuple[str, ...]:
    try:
        listed = parse_qs(urlsplit(magnet).query, max_num_fields=200).get("tr", [])
    except ValueError:
        return ()
    return tuple(dict.fromkeys(filter(None, map(tracker_book.canonical, listed))))[:MAX_TRACKERS]


def _link(item: ElementTree.Element, origin: str) -> str | None:
    """Path and query of the item's .torrent link, only when the indexer itself serves it."""
    enclosure = item.find("enclosure")
    for value in ((enclosure.get("url") if enclosure is not None else ""), item.findtext("link")):
        text = (value or "").strip()
        if not text or len(text) > 4096 or any(not 32 < ord(c) < 127 for c in text) or "\\" in text:
            continue
        try:
            url = urlsplit(text)
            port = url.port or (443 if url.scheme == "https" else 80)
        except ValueError:
            continue
        host = url.hostname or ""
        if url.scheme in ("http", "https") and "@" not in url.netloc and url.path.startswith("/") and (
                f"{url.scheme}://{f'[{host}]' if ':' in host else host}:{port}" == origin):
            return url.path + ("?" + url.query if url.query else "")
    return None


def _usenet(item: ElementTree.Element) -> bool:
    enclosure = item.find("enclosure")
    kind = (enclosure.get("type") or "").casefold() if enclosure is not None else ""
    address = (enclosure.get("url") or "") if enclosure is not None else (item.findtext("link") or "")
    return "nzb" in kind or address.split("?")[0].casefold().endswith(".nzb")


@dataclass(frozen=True)
class Item:
    title: str
    kind: str
    size: int | None
    seeders: int | None
    digest: str | None              # BitTorrent v1 infohash
    trackers: tuple[str, ...] = ()
    link: str | None = None         # private: may hold the indexer's own key. Never leaves the host.
    guid: str = ""

    def __repr__(self) -> str:      # a traceback or a log line must not show the link
        return f"Item({self.title!r}, {self.digest})"


def parse_items(root: ElementTree.Element, origin: str) -> list[Item]:
    """Torrents in one answer, most shared first. Usenet, console, PC and adult results are left out."""
    channel = root.find("channel") if root.tag == "rss" else None
    if channel is None:
        raise Fault("format")
    found = []
    for item in channel.findall("item")[:MAX_ITEMS]:
        title = label(item.findtext("title"), 200)
        codes = [_number(v, 6) for v in _attrs(item, "category") + [n.text or "" for n in item.findall("category")]]
        majors = {n // 1000 for n in codes if n is not None and 1000 <= n < 10000}
        if not title or majors & {1, 4, 6} or _usenet(item):
            continue
        magnet = next((v for v in [*_attrs(item, "magneturl"), item.findtext("link") or "",
                                   *(n.get("url") or "" for n in item.findall("enclosure")), item.findtext("guid") or ""]
                       if v[:8].casefold() == "magnet:?"), "")
        listed = {v.lower() for v in _attrs(item, "infohash") if _HEX40.fullmatch(v)}
        digest = listed.pop() if len(listed) == 1 else magnet_digest(magnet)
        link = None if digest else _link(item, origin)
        if digest is None and link is None:
            continue
        kind = ("show" if re.search(r"\bs\d{1,2}(?:e\d{1,3})?\b", title, re.I) and 5 in majors else
                next((name for major, name in sorted(_KINDS.items()) if major in majors), find_schema.UNKNOWN_KIND))
        enclosure = item.find("enclosure")
        size = (_number(next(iter(_attrs(item, "size")), ""), 15) or _number(item.findtext("size"), 15)
                or _number(enclosure.get("length") if enclosure is not None else "", 15))
        found.append(Item(title, kind, size, _number(next(iter(_attrs(item, "seeders")), ""), 7), digest,
                          _trackers(magnet) if magnet else (), link, label(item.findtext("guid"), 500)))
    found.sort(key=lambda one: -(one.seeders or 0))
    return found[:MAX_ROWS]


def magnet_digest(text: str) -> str | None:
    """The v1 infohash of a magnet link. Its trackers can make it longer than a link a guest may paste."""
    try:
        exact = parse_qs(urlsplit(text).query, max_num_fields=200).get("xt", []) if text[:8].casefold() == "magnet:?" else []
    except ValueError:
        return None
    hashes = {found for value in exact if (found := find_schema.canonical_infohash(value))}
    return hashes.pop() if len(hashes) == 1 else None


def fetch_torrent(address: Address, target: str, cancelled, deadline: float, **wire) -> bytes | str:
    """The indexer's own .torrent file, or the infohash when it answers with a magnet link.

    Prowlarr and Jackett redirect to ``magnet:`` when that is all they have. That is
    read here; any other redirect is refused, so the link's key goes nowhere else.
    """
    status, headers, body = _get(address, target, MAX_TORRENT_BYTES, cancelled, deadline, **wire)
    if 300 <= status < 400:
        if digest := magnet_digest((headers.get("Location") or "").strip()):
            return digest
        raise Fault("moved")
    if status in (429, 503):
        raise Fault("busy", _retry_after(headers.get("Retry-After")))
    if status != 200:
        raise Fault("key" if status in (401, 403) else "status")
    return body
