"""Host magnet settings: peer discovery, the owner's trackers and the result limit.

Where magnet results come from is the host's addon list (``stremio_addons``).
This module holds only what applies to every download on this computer.
"""
from __future__ import annotations

from pathlib import Path

import find_extras
import owner_trackers
import paths
import stremio_addons
import tracker_book
from store import Store
from find_extras_view import find_html as find_lists_html  # noqa: F401 - the page imports it here

MAX_TRACKERS = tracker_book.MAX_OWNER   # every one the owner enters is used (#9559)
SETTINGS_MAX_BODY = 64 * 1024  # 100 trackers of 256 bytes, plus JSON
MAX_RESULTS = 50
# Bundled HTTPS bootstrap subset from the published trackers_all_https.txt
# (ngosang/trackerslist, 2026-12-05). These are announce endpoints, not
# searchable catalogues or a promise of reachability. Owner choices survive.
RECOMMENDED_TRACKERS = (
    "https://open.ftorrent.com/announce",
    "https://tracker.aburaya.live/announce",
    "https://track3r.site/announce",
    "https://tracker.pmman.tech/announce",
    "https://tracker.nekomi.cn/announce",
    "https://004430.xyz/announce",
    "https://tracker.7471.top/announce",
    "https://tracker.zhuqiy.com/announce",
)
DEFAULT_POLICY = {"dht": True, "result_limit": MAX_RESULTS, "trackers": list(RECOMMENDED_TRACKERS)}


def panel_html() -> str:
    import magnet_settings_view  # only the room page needs the markup
    return magnet_settings_view.panel_html()


def settings_script() -> str:
    import magnet_settings_view
    return magnet_settings_view.settings_script()


def validate_policy(value: object) -> dict:
    """Validate owner settings without network or DNS lookups."""
    if not isinstance(value, dict) or set(value) != set(DEFAULT_POLICY):
        raise ValueError("Supply all magnet settings.")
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
        if not self.store.write(clean):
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
    clean = validate_policy(body)
    policy = policy if policy is not None else Policy()
    previous = policy.read()
    policy.save(clean)
    if switches is not None and not (features or find_extras.Features()).save(switches):
        if not policy.store.write(previous):
            raise OSError("Could not save or restore magnet settings.")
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
    """The host's view. It holds addon addresses, so it is never sent to a guest."""
    policy = Policy().read()
    return {"policy": policy, "addons": stremio_addons.snapshot(),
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
