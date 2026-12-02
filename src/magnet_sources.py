"""Bounded health history for reviewed magnet search sources; never a URL trust store."""
from __future__ import annotations

import math
import re
from urllib.parse import urlsplit
from pathlib import Path
import time

import paths
from store import Store

# Adapter identities survive a reviewed origin change. Never use a URL read
# from this file for a fetch. No search terms, guest identities or media names.
ORIGINS = {"archive": "https://archive.org", "webtorrent": "https://webtorrent.io"}
MAX_FAILURES = 8
MAX_HISTORY = 8
MAX_BACKOFF = 900


def _timestamp(value) -> float:
    if type(value) not in (int, float):
        return 0.0
    try:
        value = float(value)
    except OverflowError:
        return 0.0
    return value if math.isfinite(value) and value >= 0 else 0.0


def _row(value: object, origin: str) -> dict:
    old = value if isinstance(value, dict) else {}
    history = old.get("previous_origins")
    history = [v for v in history[-MAX_HISTORY:] if isinstance(v, str) and len(v) <= 256] if isinstance(history, list) else []
    previous = old.get("origin")
    if previous != origin:
        if isinstance(previous, str) and len(previous) <= 256:
            history = [v for v in history if v != previous] + [previous]
        old = {}  # old endpoint health never suppresses a newly reviewed origin
    failures = old.get("failures", 0)
    failures = min(MAX_FAILURES, max(0, failures)) if type(failures) is int else 0
    return {"origin": origin, "previous_origins": history[-MAX_HISTORY:],
            "last_attempt": _timestamp(old.get("last_attempt")),
            "last_success": _timestamp(old.get("last_success")),
            "last_failure": _timestamp(old.get("last_failure")),
            "failures": failures}


class Registry:
    """Advisory provider health; persistent history must never establish trust."""

    def __init__(self, path: Path | None = None, *, clock=time.time):
        self.store = Store(path if path is not None else paths.state_dir() / "magnet-sources.json")
        self.clock = clock

    def ready(self, provider: str) -> bool:
        origin = ORIGINS[provider]
        row = _row(self.store.read().get(provider), origin)
        failures = row["failures"]
        if not failures:
            return True
        delay = min(MAX_BACKOFF, 30 * 2**(failures - 1))
        elapsed = self.clock() - row["last_failure"]
        # A wall-clock reset must not disable a source indefinitely.
        return elapsed < 0 or elapsed >= delay

    def record(self, provider: str, *, success: bool) -> bool:
        origin = ORIGINS[provider]
        now = _timestamp(self.clock())

        def update(data):
            row = _row(data.get(provider), origin)
            row["last_attempt"] = now
            if success:
                row["last_success"] = now
                row["failures"] = 0
            else:
                row["last_failure"] = now
                row["failures"] = min(MAX_FAILURES, row["failures"] + 1)
            data[provider] = row

        return self.store.update(update)


# Owner configuration is distinct from advisory provider health. Only reviewed
# catalogue IDs are enabled here; user tracker URLs never become search URLs.
MAX_TRACKERS = 8
MAX_RESULTS = 8
# Operator publishes this public endpoint; also present in ngosang's HTTPS list
# on 2026-12-02. Availability is not a qualification or an observed seed count.
# https://open.ftorrent.com/ and https://ngosang.github.io/trackerslist/
RECOMMENDED_TRACKERS = ("https://open.ftorrent.com/announce",)
DEFAULT_POLICY = {"archive": True, "webtorrent": True, "dht": True,
                  "result_limit": MAX_RESULTS, "trackers": list(RECOMMENDED_TRACKERS)}
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\Z", re.ASCII)


def validate_policy(value: object) -> dict:
    """Validate owner settings without network or DNS lookups."""
    if not isinstance(value, dict) or set(value) != set(DEFAULT_POLICY):
        raise ValueError("Supply all magnet discovery settings.")
    for key in ("archive", "webtorrent", "dht"):
        if type(value[key]) is not bool:
            raise ValueError("Catalogue and DHT settings must be on or off.")
    limit = value["result_limit"]
    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise ValueError("Result limit must be between 1 and 8.")
    raw = value["trackers"]
    if not isinstance(raw, list) or len(raw) > MAX_TRACKERS:
        raise ValueError("Supply no more than eight HTTP or HTTPS announce trackers.")
    trackers = []
    for item in raw:
        if (not isinstance(item, str) or not 1 <= len(item) <= 256
                or any(ord(c) <= 32 or ord(c) >= 127 for c in item)
                or any(c in item for c in (",", "\\", "%", "@", "?", "#"))):
            raise ValueError("Use public HTTP(S) tracker announce URLs without credentials or parameters.")
        try:
            url = urlsplit(item)
            host = url.hostname or ""
            port = {"https": 443, "http": 80}.get(url.scheme)
            if (port is None or not _HOST.fullmatch(host)
                    or host.endswith((".local", ".localhost", ".internal", ".lan", ".home"))
                    or url.port not in (None, port) or url.path != "/announce"
                    or url.netloc.lower() not in (host, host + ":" + str(port))):
                raise ValueError
        except ValueError as exc:
            raise ValueError("Use public DNS HTTP(S) tracker URLs ending in /announce (HTTP port 80 or HTTPS port 443). UDP requires separate isolation qualification.") from exc
        canonical = url.scheme + "://" + host + "/announce"
        if canonical not in trackers:
            trackers.append(canonical)
    if not value["dht"] and not trackers:
        raise ValueError("Keep DHT on or configure at least one tracker.")
    return {**value, "trackers": trackers}


class Policy:
    def __init__(self, path: Path | None = None):
        self.store = Store(path if path is not None else paths.state_dir() / "magnet-discovery.json")

    def read(self) -> dict:
        raw = self.store.read()
        try:
            return validate_policy(raw)
        except ValueError:
            return {**DEFAULT_POLICY, "trackers": list(RECOMMENDED_TRACKERS)}

    def save(self, value: object) -> dict:
        clean = validate_policy(value)
        if not self.store.write(clean):
            raise OSError("Could not save magnet discovery settings.")
        return clean


def tracker_options(policy: dict) -> list[str]:
    """Only explicit owner-approved trackers; worker must already be qualified."""
    clean = validate_policy(policy)
    options = ["--enable-dht=" + ("true" if clean["dht"] else "false")]
    if clean["trackers"]:
        options += ["--bt-tracker=" + ",".join(clean["trackers"]),
                    "--bt-tracker-connect-timeout=10", "--bt-tracker-timeout=15"]
    return options


def settings_snapshot() -> dict:
    registry = Registry()
    rows = registry.store.read()
    health = {}
    for provider, origin in ORIGINS.items():
        row = _row(rows.get(provider), origin)
        health[provider] = {"origin": origin, "last_success": row["last_success"],
                            "last_failure": row["last_failure"], "failures": row["failures"],
                            "ready": registry.ready(provider)}
    return {"policy": Policy().read(), "health": health,
            "defaults": {**DEFAULT_POLICY, "trackers": list(RECOMMENDED_TRACKERS)}}


def panel_html() -> str:
    return """
<section id="magnetSettingsPanel" class="preference-map" hidden aria-labelledby="magnetSettingsHeading">
<h4 id="magnetSettingsHeading">Magnet search &amp; peer discovery</h4>
<p>Choose reviewed open-media catalogues. Trackers help find peers for a selected authorised torrent, not titles. Settings apply on this computer to new requests.</p>
<form id="magnetSettingsForm">
<div class="host-setting-grid">
<label class="host-setting"><strong>Internet Archive catalogue</strong><input id="magnetSettingArchive" type="checkbox"><span id="magnetHealthArchive" class="field-hint"></span></label>
<label class="host-setting"><strong>WebTorrent open films</strong><input id="magnetSettingWebtorrent" type="checkbox"><span id="magnetHealthWebtorrent" class="field-hint"></span></label>
<label class="host-setting"><strong>Maximum search results</strong><input id="magnetSettingLimit" type="number" min="1" max="8" step="1" required></label>
<label class="host-setting"><strong>Enable DHT peer discovery</strong><input id="magnetSettingDht" type="checkbox"><span class="field-hint">Default on; works without additional trackers on a qualified peer-capable worker.</span></label>
</div>
<label class="host-setting" for="magnetSettingTrackers"><strong>Additional HTTP(S) announce trackers (one per line)</strong>
<textarea id="magnetSettingTrackers" rows="5" maxlength="2055" spellcheck="false" placeholder="https://your-reviewed-tracker.example.org/announce"></textarea>
<span class="field-hint">Optional, maximum eight; public HTTPS port 443 (preferred) or HTTP port 80. HTTP is unencrypted. A tracker learns your IP and selected infohash. UDP awaits separate isolation qualification. No guest-supplied trackers, credentials or automatic downloads.</span></label>
<div class="queue-actions"><button type="submit" id="magnetSettingsSave">Save magnet settings</button><button type="button" class="secondary" id="magnetSettingsDefaults">Restore defaults</button><button type="button" class="secondary" id="magnetSettingsRefresh">Refresh provider health</button></div>
<p id="magnetSettingsStatus" role="status" aria-live="polite"></p>
</form></section>"""
