"""Room site survey: what else the room's passive discovery has seen on the LAN (#710). GTK-free.

A pure merge of discovery SmoothCast already performs: mesh nodes, DNS-SD "Nearby
SmoothCast hosts", Cast receivers, DLNA renderers and targets other mesh nodes see. It
opens no socket, scans nothing and probes no host; every input is a plain value the
caller already holds. Only private RFC1918 IPv4 addresses are kept.

``Survey`` keeps the last-seen picture for ``TTL_S`` seconds (bounded to ``MAX_ENTRIES``)
and rebuilds at most every ``MIN_REBUILD_S``. ``redact`` is the role boundary, enforced by
the server: the host sees addresses, models and non-SmoothCast devices; a guest sees only
SmoothCast host names and Cast/DLNA receiver names and types. A MAC address, PIN, session,
nickname or media path is never an input, so it cannot be an output. Entry ids are salted
hashes, so a guest cannot recover an address from one.
"""
from __future__ import annotations

import hashlib
import ipaddress
import re
import secrets
import threading
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

TTL_S = 600.0            # an entry not seen for this long is dropped
AWAY_S = 90.0            # not seen for this long (but within the TTL) -> "away"
MIN_REBUILD_S = 5.0      # polling faster than this reuses the last picture
MAX_ENTRIES = 96
MAX_NAME = 64
MAX_WHAT = 80
CATEGORIES = ("smoothcast", "cast", "dlna", "other")
LABELS = {"smoothcast": "SmoothCast computers", "cast": "Cast receivers",
          "dlna": "DLNA TVs and speakers", "other": "Other things this room can see"}
GUEST_CATEGORIES = ("smoothcast", "cast", "dlna")
_RFC1918 = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

HOST_FIELDS = ("id", "name", "category", "what", "ip", "presence", "status", "age_s", "via")
SCAN_NOTE = ("This computer lightly scans the local network every few minutes (a few pings a "
             "second at most, this subnet only) to list IP, name and device type. No ports are "
             "scanned. Only the host sees these results.")
GUEST_FIELDS = ("id", "name", "category", "presence", "status", "age_s")


def private_ip(value: object) -> str:
    """The address when it is RFC1918 IPv4, else an empty string."""
    try:
        address = ipaddress.IPv4Address(str(value or "").strip())
    except ValueError:
        return ""
    return str(address) if any(address in net for net in _RFC1918) else ""


def clean(value: object, limit: int) -> str:
    text = " ".join(_CONTROL.sub(" ", str(value or "")).split())
    return text[:limit]


def _get(obj: Any, name: str, default: Any = "") -> Any:
    return obj.get(name, default) if isinstance(obj, Mapping) else getattr(obj, name, default)


def _url_host(url: object) -> str:
    try:
        return urlsplit(str(url or "")).hostname or ""
    except ValueError:
        return ""


def _unavailable(reason: str) -> dict:
    return {"available": False, "count": 0, "reason": reason}


def _what(*parts: object) -> str:
    seen: list[str] = []
    for part in parts:
        text = clean(part, MAX_WHAT)
        if text and text.casefold() not in (s.casefold() for s in seen):
            seen.append(text)
    return clean(" ".join(seen), MAX_WHAT)


def collect(*, local_id: str = "", peers: Iterable[Any] | None = None,
            mesh_nodes: Iterable[Any] | None = None,
            receivers: tuple[Iterable[Any], Iterable[Any]] | None = None,
            swept: Iterable[Any] | None = None,
            ) -> tuple[dict[str, dict], dict[str, dict]]:
    """Merge the injected discovery results: ``({key: entry}, {source: state})``.

    ``None`` for a source means that discovery is not running here, which is reported
    as unavailable and never as an empty answer. Entries carry the host-form fields plus
    an internal ``key`` (the stable identity used for caching and the hashed id).
    """
    entries: dict[str, dict] = {}
    states: dict[str, dict] = {}

    def add(key: str, entry: dict) -> None:
        old = entries.get(key)
        if old is not None:  # two sources describe one thing: keep the richer facts
            for field in ("name", "what", "ip"):  # the earlier (mesh) source's facts win
                entry[field] = old[field] or entry[field]
            if old["presence"] == "mesh":
                entry["presence"] = "mesh"
            entry["via"] = sorted({*old["via"], *entry["via"]})
        entries[key] = entry

    def node_entry(name: str, ip: str, what: str, presence: str, via: str) -> dict:
        return {"name": name, "category": "smoothcast", "what": what, "ip": ip,
                "presence": presence, "via": [via]}

    mesh_names: set[str] = set()
    if mesh_nodes is None:
        states["mesh"] = _unavailable("The mesh service is not running on this computer.")
    else:
        count = 0
        for node in mesh_nodes:
            node_id = clean(_get(node, "node_id"), 64)
            if not node_id or node_id == local_id:
                continue
            name = clean(_get(node, "name"), MAX_NAME) or "SmoothCast computer"
            ip = next((a for a in map(private_ip, _get(node, "addresses", ()) or ()) if a), "")
            version = clean(_get(node, "version"), 16)
            what = _what(_get(node, "platform"), f"SmoothCast {version}" if version else "SmoothCast")
            mesh_names.add(name.casefold())
            add(f"node:{name.casefold()}", node_entry(name, ip, what, "mesh", "mesh"))
            count += 1
        states["mesh"] = {"available": True, "count": count, "reason": ""}

    if peers is None:
        states["peers"] = _unavailable(
            "Nearby-host discovery (mDNS) is not running here. Multicast may be blocked on this network.")
    else:
        count = 0
        for peer in peers:
            name = clean(_get(peer, "name"), MAX_NAME) or "SmoothCast computer"
            ip = private_ip(_url_host(_get(peer, "url")))
            if _url_host(_get(peer, "url")) and not ip:
                continue  # an advertised address outside the private ranges is never listed
            joined = _get(peer, "joined", None) is True or name.casefold() in mesh_names
            version = _get(peer, "version", "")
            what = _what(f"SmoothCast, protocol {clean(version, 5)}" if version else "SmoothCast")
            if _get(peer, "compatible", True) is False:
                what = _what(what, "needs an update to join")
            add(f"node:{name.casefold()}",
                node_entry(name, ip, what, "mesh" if joined else "lan", "dns-sd"))
            count += 1
        states["peers"] = {"available": True, "count": count, "reason": ""}

    if receivers is None:
        states["receivers"] = _unavailable("Receiver discovery is not reported by this host.")
    else:
        cast, dlna = receivers
        count = 0
        for device in cast or ():
            name = clean(_get(device, "name"), MAX_NAME)
            ip = private_ip(_get(device, "host"))
            if not name or (_get(device, "host") and not ip):
                continue
            add(f"cast:{ip}:{name.casefold()}", {
                "name": name, "category": "cast", "ip": ip, "presence": "lan", "via": ["cast"],
                "what": _what(_get(device, "manufacturer"), _get(device, "model"))})
            count += 1
        for renderer in dlna or ():
            name = clean(_get(renderer, "name"), MAX_NAME)
            ip = private_ip(_get(renderer, "host"))
            if not name or (_get(renderer, "host") and not ip):
                continue
            add(f"dlna:{ip}:{name.casefold()}", {
                "name": name, "category": "dlna", "ip": ip, "presence": "lan", "via": ["upnp"],
                "what": _what(_get(renderer, "model"))})
            count += 1
        states["receivers"] = {"available": True, "count": count, "reason": ""}

    if swept is None:
        states["scan"] = _unavailable("The light network look is off.")
    else:
        mesh_ips = {e["ip"] for e in entries.values() if e["presence"] == "mesh" and e["ip"]}
        have = {e["ip"]: e for e in entries.values() if e["ip"]}
        count = 0
        for row in swept:
            ip = private_ip(_get(row, "ip"))
            if not ip:
                continue
            count += 1
            known = have.get(ip)
            if known is not None:  # already described by richer discovery; keep it, add nothing
                known["via"] = sorted({*known["via"], "scan"})
                continue
            host = clean(_get(row, "hostname"), MAX_NAME)
            add(f"lan:{ip}", {"name": host or "Unnamed device", "category": "other",
                              "what": _what(_get(row, "type"), "(inferred)"), "ip": ip,
                              "presence": "mesh" if ip in mesh_ips else "lan", "via": ["scan"]})
        states["scan"] = {"available": True, "count": count, "reason": ""}

    for key, entry in entries.items():
        entry["key"] = key
    return entries, states


def mesh_targets(nodes: Iterable[Any], local_id: str) -> list[dict]:
    """Targets other mesh nodes see, as entries (never the local node's own, already scanned)."""
    found = []
    for node in nodes:
        if _get(node, "node_id") == local_id:
            continue
        via = clean(_get(node, "name"), MAX_NAME) or "another computer"
        for target in _get(node, "targets", ()) or ():
            name = clean(_get(target, "name"), MAX_NAME)
            kind = str(_get(target, "kind")).casefold()
            if not name:
                continue
            category = kind if kind in ("cast", "dlna") else "other"
            found.append({"name": name, "category": category, "ip": "", "presence": "mesh",
                          "what": _what(_get(target, "model")) if category != "other" else
                          _what(kind or "target", _get(target, "model")),
                          "via": [f"seen by {via}"], "key": f"seen:{category}:{name.casefold()}"})
    return found


class Survey:
    """The cached picture: last-seen times, TTL expiry, a hard bound and a rebuild floor."""

    def __init__(self, clock: Callable[[], float], *, ttl: float = TTL_S,
                 limit: int = MAX_ENTRIES, min_rebuild: float = MIN_REBUILD_S) -> None:
        self._clock, self._ttl, self._limit, self._floor = clock, ttl, limit, min_rebuild
        self._salt = secrets.token_bytes(16)
        self._lock = threading.Lock()
        self._known: dict[str, dict] = {}
        self._seen: dict[str, float] = {}
        self._states: dict[str, dict] = {}
        self._built: float | None = None

    def _id(self, key: str) -> str:
        return hashlib.sha256(self._salt + key.encode("utf-8")).hexdigest()[:12]

    def snapshot(self, load: Callable[[], tuple[dict[str, dict], dict[str, dict]]]) -> dict:
        """The host-form picture. ``load`` runs only when the last rebuild is old enough."""
        with self._lock:
            now = self._clock()
            if self._built is None or now - self._built >= self._floor:
                entries, states = load()
                self._built, self._states = now, states
                for key, entry in entries.items():
                    self._known[key] = entry
                    self._seen[key] = now
                for key in [k for k, t in self._seen.items() if now - t > self._ttl]:
                    self._known.pop(key, None)
                    self._seen.pop(key, None)
                while len(self._known) > self._limit:  # drop the longest-unseen first
                    oldest = min(self._seen, key=self._seen.__getitem__)
                    self._known.pop(oldest, None)
                    self._seen.pop(oldest, None)
            rows = []
            for key, entry in self._known.items():
                age = max(0, int(now - self._seen[key]))
                rows.append({**entry, "id": self._id(key), "age_s": age,
                             "status": "online" if age <= AWAY_S else "away"})
            rows.sort(key=lambda r: (CATEGORIES.index(r["category"]), r["name"].casefold(), r["id"]))
            return {"entries": rows, "sources": dict(self._states), "generated": now,
                    "ttl_s": int(self._ttl)}


def redact(snapshot: dict, *, host: bool) -> dict:
    """The role boundary: build the response from an allow-list, never by deleting fields."""
    wanted = CATEGORIES if host else GUEST_CATEGORIES
    fields = HOST_FIELDS if host else GUEST_FIELDS
    sources = snapshot["sources"]
    rows = [{f: row[f] for f in fields} for row in snapshot["entries"] if row["category"] in wanted]
    groups = [{"id": c, "label": LABELS[c], "entries": [r for r in rows if r["category"] == c]}
              for c in wanted]
    unavailable = [name for name, state in sources.items()
                   if not state["available"] and name != "scan"]
    if len(unavailable) == len([n for n in sources if n != "scan"]):
        state = "unavailable"
    else:
        state = "partial" if unavailable else "ok"
    reasons = [sources[name]["reason"] for name in unavailable]
    if not host:
        reasons = [r for n, r in zip(unavailable, reasons) if n != "mesh"]
    scan = sources.get("scan", {"available": False})
    return {"ok": True, "role": "host" if host else "guest", "state": state, "groups": groups,
            **({"scan": {"enabled": scan["available"], "supported": scan.get("supported", False),
                         "count": scan.get("count", 0),
                         "note": SCAN_NOTE}} if host else {}),
            "count": len(rows), "notices": reasons, "ttl_s": snapshot["ttl_s"],
            "refresh_s": int(MIN_REBUILD_S) * 3,
            # Shown under one empty group while other groups list devices: never
            # claim the whole scan came back empty.
            "empty_note": ("That does not mean there are none: Wi-Fi isolation or blocked "
                           "multicast can hide them.")}
