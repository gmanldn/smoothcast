"""Host magnet settings: peer discovery, the owner's trackers and the result limit.

Where magnet results come from is the host's addon list (``stremio_addons``)
and their own indexers (``indexers``, #10479).
This module holds only what applies to every download on this computer.
"""
from __future__ import annotations

from pathlib import Path

import find_extras
import owner_trackers
import paths
import prowlarr_local
import stremio_addons
import tracker_book
from store import Store
from find_extras_view import find_html as find_lists_html  # noqa: F401 - the page imports it here

MAX_TRACKERS = tracker_book.MAX_OWNER   # every one the owner enters is used (#9559)
SETTINGS_MAX_BODY = 64 * 1024  # 100 trackers of 256 bytes, plus JSON
MAX_RESULTS = 50
# The owner's default announce trackers (supplied 26 December 2026), in his order. They fill
# "My trackers" on a new install and are what "Add the bundled trackers" adds. Announce
# endpoints only: not searchable catalogues or a promise of reachability. Owner choices survive.
RECOMMENDED_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "http://tracker.opentrackr.org:1337/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://open.tracker.cl:1337/announce",
    "http://open.tracker.cl:1337/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://tracker.qu.ax:6969/announce",
    "http://tracker.qu.ax:6969/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://tracker.theoks.net:6969/announce",
    "udp://tracker-udp.gbitt.info:80/announce",
    "udp://tracker.corpscorp.online:80/announce",
    "udp://tracker.startwork.cv:1337/announce",
    "udp://tracker.bittor.pw:1337/announce",
    "udp://tracker2.dler.org:80/announce",
    "udp://tracker.dler.org:6969/announce",
    "udp://explodie.org:6969/announce",
    "http://tracker.dler.org:6969/announce",
    "http://tracker.dler.com:6969/announce",
    "http://tracker2.dler.org/announce",
    "udp://retracker01-msk-virt.corbina.net:80/announce",
    "udp://tracker.t-rb.org:6969/announce",
    "udp://tracker.ixuexi.click:6969/announce",
    "udp://tracker.edkj.club:6969/announce",
    "https://tracker.aburaya.live/announce",
    "https://track3r.site/announce",
    "https://t1.hloli.org/announce",
    "http://tracker.edkj.club:6969/announce",
    "udp://tracker.tryhackx.org:6969/announce",
    "udp://tracker.peerfect.org:6969/announce",
    "udp://tracker.opentrackr.com:6969/announce",
    "udp://tracker.ilibr.org:6969/announce",
    "udp://mail.segso.net:6969/announce",
    "udp://tracker.ducks.party:1984/announce",
    "udp://tracker.nyaa.vc:6969/announce",
    "http://tracker.renfei.net:8080/announce",
    "udp://tracker.gmi.gd:6969/announce",
    "udp://t.overflow.biz:6969/announce",
    "udp://bittorrent-tracker.e-n-c-r-y-p-t.net:1337/announce",
    "http://t.overflow.biz:6969/announce",
    "https://tracker.pmman.tech/announce",
    "https://ht.therarbg.to/announce",
    "udp://tracker.filemail.com:6969/announce",
    "udp://evan.im:6969/announce",
    "udp://tracker.wildkat.net:6969/announce",
    "udp://tr4ck3r.duckdns.org:6969/announce",
    "udp://martin-gebhardt.eu:25/announce",
    "https://tracker.nekomi.cn/announce",
    "https://004430.xyz/announce",
    "http://004430.xyz/announce",
    "udp://tracker.skynetcloud.site:6969/announce",
    "udp://tracker.fnix.net:6969/announce",
    "udp://tracker.bluefrog.pw:2710/announce",
    "udp://seedpeer.net:6969/announce",
    "udp://open.ftorrent.com:443/announce",
    "udp://ns575949.ip-51-222-82.net:6969/announce",
    "https://tracker.gcrenwp.top/announce",
    "https://tracker.7471.top/announce",
    "https://open.ftorrent.com/announce",
    "http://tracker.mywaifu.best:6969/announce",
    "http://tracker.dhitechnical.com:6969/announce",
    "http://tracker.bittor.pw:1337/announce",
    "udp://tracker.23794.top:6969/announce",
    "udp://admin.52ywp.com:6969/announce",
    "https://tracker.zhuqiy.com/announce",
    "https://tracker.foreverpirates.co/announce",
    "http://tracker.23794.top:6969/announce",
    "udp://tracker.torrents.observer:80/announce",
    "udp://tracker.okade.pro:1337/announce",
    "udp://tracker.nyaa.net:6969/announce",
    "udp://tracker.kagami.blog:810/announce",
    "udp://tracker.evergarden.uk:1914/announce",
    "udp://tracker.cn.nyaa.net:6969/announce",
    "udp://tracker.bunk.im:6969/announce",
    "udp://tr3.ysagin.top:2715/announce",
    "udp://t2.itrus.su:1212/announce",
    "udp://opentracker.lain.moscow:6969/announce",
    "udp://archive.torrentonline.cc:42069/announce",
    "https://tr.nyacat.pw/announce",
    "https://edgev.duckdns.org/announce",
    "http://tracker.zhuqiy.dgj055.icu/announce",
    "http://tracker.okade.pro:1337/announce",
    "http://tr.nyacat.pw/announce",
    "http://tr.highstar.shop/announce",
    "http://opentracker.lain.moscow:6969/announce",
    "http://1337.abcvg.info/announce",
    "udp://whybother.torrentonline.cc:42069/announce",
    "udp://tracker.playground.ru:6969/announce",
    "udp://t1.itrus.su:1212/announce",
    "udp://ipv4announce.sktorrent.eu:6969/announce",
    "https://t.213891.xyz/announce",
)
# ``webtorrent`` is the one built-in source: the reviewed, pinned open films (#10379).
DEFAULT_POLICY = {"dht": True, "webtorrent": True, "result_limit": MAX_RESULTS,
                  "trackers": list(RECOMMENDED_TRACKERS)}


def panel_html() -> str:
    import magnet_settings_view  # only the room page needs the markup
    return magnet_settings_view.panel_html()


def settings_script() -> str:
    import magnet_settings_view
    return magnet_settings_view.settings_script()


def validate_policy(value: object) -> dict:
    """Validate owner settings without network or DNS lookups."""
    # A file or page from before the open-film switch does not name it: the default stands.
    value = {"webtorrent": True, **value} if isinstance(value, dict) else value
    if not isinstance(value, dict) or set(value) != set(DEFAULT_POLICY):
        raise ValueError("Supply all magnet settings.")
    if type(value["webtorrent"]) is not bool:
        raise ValueError("Reviewed open films must be on or off.")
    if type(value["dht"]) is not bool:
        raise ValueError("DHT must be on or off.")
    limit = value["result_limit"]
    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise ValueError(f"Result limit must be between 1 and {MAX_RESULTS}.")
    raw = value["trackers"]
    if not isinstance(raw, list) or len(raw) > MAX_TRACKERS:
        raise ValueError(f"Supply no more than {MAX_TRACKERS} of your own announce trackers.")
    trackers = []
    for item in raw:
        canon = tracker_book.canonical(item)
        if canon is None:
            raise ValueError("Use public http, https or udp tracker announce URLs without credentials or parameters.")
        if canon not in trackers:
            trackers.append(canon)
    return {**value, "trackers": trackers}


class Policy:
    def __init__(self, path: Path | None = None):
        self.store = Store(path if path is not None else paths.state_dir() / "magnet-discovery.json")

    def read(self) -> dict:
        raw = self.store.read()
        # A file saved before addons also held catalogue switches; its other choices still stand.
        raw = {key: raw[key] for key in DEFAULT_POLICY if key in raw} if isinstance(raw, dict) else raw
        try:
            return validate_policy(raw)
        except ValueError:
            return {**DEFAULT_POLICY, "trackers": list(RECOMMENDED_TRACKERS)}

    def save(self, value: object) -> dict:
        clean = validate_policy(value)
        # SmoothCast 2.8 drops every choice in a file without its archive switch, so keep that
        # switch, or 2.8's default, for an owner who goes back (#10578).
        stored = self.store.read()
        archive = stored.get("archive") if isinstance(stored, dict) else None
        if not self.store.write({**clean, "archive": archive is not False}):
            raise OSError("Could not save magnet settings.")
        return clean


def save_settings(body: object, *, policy: Policy | None = None,
                  features: find_extras.Features | None = None) -> dict:
    """Validate everything, then save the policy and the list-search switches."""
    if not isinstance(body, dict):
        raise ValueError("Supply all magnet settings.")
    body = dict(body)
    if type(body.pop("test_trackers", False)) is not bool:   # an action for the caller, not a setting
        raise ValueError("Testing trackers must be on or off.")
    switches = body.pop("find_features", None)
    if switches is not None:
        switches = find_extras.validate_features(switches)
    policy = policy if policy is not None else Policy()
    previous = policy.read()
    # A page opened before the switch existed must not turn the source back on.
    clean = validate_policy({"webtorrent": previous["webtorrent"], **body})
    policy.save(clean)
    if switches is not None and not (features or find_extras.Features()).save(switches):
        try:
            policy.save(previous)
        except OSError:
            raise OSError("Could not save or restore magnet settings.") from None
        raise OSError("Could not save the list search settings.")
    return clean


def tracker_list(policy: dict, extra=()) -> list[str]:
    """One download's trackers in order of use; see ``owner_trackers.download_list``."""
    return owner_trackers.download_list(validate_policy(policy)["trackers"], extra)


def tracker_options(policy: dict, extra=()) -> list[str]:
    """Worker options for ``tracker_list``; the worker must be qualified."""
    clean = validate_policy(policy)
    trackers = tracker_list(clean, extra)
    options = ["--enable-dht=" + ("true" if clean["dht"] else "false")]
    if trackers:
        options += ["--bt-tracker=" + ",".join(trackers),
                    "--bt-tracker-connect-timeout=10", "--bt-tracker-timeout=15"]
    return options


def settings_snapshot() -> dict:
    """The host's view. It holds addon and indexer addresses, so it is never sent to a guest."""
    policy = Policy().read()
    return {"policy": policy, "addons": stremio_addons.snapshot(), "indexers": prowlarr_local.snapshot(),
            "find_features": find_extras.Features().read(), "find_daily": find_extras.snapshot(),
            "defaults": {**DEFAULT_POLICY, "trackers": list(RECOMMENDED_TRACKERS)},
            "tracker_limit": MAX_TRACKERS,
            "owner_trackers": tracker_book.Book().owner_snapshot(policy["trackers"]),
            "tracker_testing": owner_trackers.running(),
            "tracker_test_since": owner_trackers.started_at()}


def shared_snapshot() -> dict:
    """What anyone who may search sees: the list switches and new release titles. Reading starts no check."""
    return {"find_features": {name: on for name, on in find_extras.Features().read().items() if name != "health"},
            "find_daily": {"releases": find_extras.snapshot()["releases"]}}
