"""#2070 slice 1: the canonical Find discovery-result schema stays honest."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import find_schema as fs  # noqa: E402

NOW = 1_000_000.0
HEX = "0123456789abcdef0123456789abcdef01234567"
OTHER = "fedcba9876543210fedcba9876543210fedcba98"
ROOT = Path(__file__).resolve().parents[1]


def observed(title, kind, seeders, *, at=NOW - 10, source="provider", **kw):
    return fs.FindResult(key=kw.pop("key", f"{kind}:{title}"), title=title, kind=kind,
                         source=source, seeders=seeders, seeders_observed_at=at,
                         seed_provenance=fs.OBSERVED, **kw)


def test_kind_normalisation_maps_aliases_and_falls_back():
    assert fs.normalise_kind("audiobook") == "book"
    assert fs.normalise_kind("Texts") == "book"
    assert fs.normalise_kind("Movies") == "film"
    assert fs.normalise_kind("video") == "film"
    assert fs.normalise_kind("music") == "music"
    assert fs.normalise_kind("soundtrack") == "music"
    assert fs.normalise_kind("TVShows") == "show"
    assert fs.normalise_kind("episode") == "show"
    assert fs.normalise_kind("software") == fs.UNKNOWN_KIND
    assert fs.normalise_kind(None) == fs.UNKNOWN_KIND
    assert fs.normalise_kind(7) == fs.UNKNOWN_KIND


def test_canonical_infohash_validates_hex_base32_prefix_and_magnet():
    assert fs.canonical_infohash(HEX.upper()) == HEX
    assert fs.canonical_infohash("urn:btih:" + HEX.upper()) == HEX
    assert fs.canonical_infohash("btih:" + HEX) == HEX
    encoded = base64.b32encode(bytes.fromhex(HEX)).decode()
    assert encoded != HEX and fs.canonical_infohash(encoded) == HEX
    assert fs.canonical_infohash(f"magnet:?xt=urn:btih:{HEX}&dn=x") == HEX
    for bad in (HEX[:39], HEX + "0", "g" * 40, "", None, 12,
                "magnet:?xt=urn:btih:nothex"):
        assert fs.canonical_infohash(bad) is None


def test_seed_observation_never_promotes_unmeasured_values():
    assert fs.seed_observation(100, NOW, "observed") == (100, NOW, "observed")
    stamp = datetime(2026, 12, 2, tzinfo=timezone.utc).timestamp()
    assert fs.seed_observation(0, "2026-12-02T00:00:00Z", "observed") == (0, stamp, "observed")
    # an unmeasured signal keeps its label but never becomes a seed number
    assert fs.seed_observation(42000, NOW, "catalogue") == (None, None, "catalogue")
    assert fs.seed_observation(9, NOW, "provider") == (None, None, "provider")
    assert fs.seed_observation(9, NOW, "dht") == (None, None, "dht")
    assert fs.seed_observation(9, NOW, "nonsense") == (None, None, "unknown")
    # observed but unusable is unknown, never invented
    assert fs.seed_observation(-1, NOW, "observed") == (None, None, "unknown")
    assert fs.seed_observation(True, NOW, "observed") == (None, None, "unknown")
    assert fs.seed_observation(5, None, "observed") == (None, None, "unknown")
    assert fs.seed_observation(5, "not-a-time", "observed") == (None, None, "unknown")


def test_availability_status_is_honest():
    assert fs.availability_status(100, NOW - 10, now=NOW) == "available"
    assert fs.availability_status(0, NOW - 10, now=NOW) == "unavailable"
    assert fs.availability_status(5, NOW - fs.FRESH_SECONDS - 1, now=NOW) == "stale"
    assert fs.availability_status(None, None, now=NOW) == "unknown"
    assert fs.availability_status(3, NOW, now=NOW, discovery_only=True) == "discovery-only"


def test_canonical_work_folds_titles():
    assert fs.canonical_work("The  Hound of the Baskervilles!") == "the hound of the baskervilles"


def test_dedupe_by_hash_keeps_distinct_releases_and_prefers_evidence():
    weak = fs.FindResult(key="a", title="Sherlock Holmes", kind="film", source="cache",
                         infohash=HEX, seed_provenance="unknown")
    strong = observed("Sherlock Holmes", "film", 42, key="b", source="WebTorrent",
                      infohash=HEX, licence="https://example.org/licence")
    # a different hash is a different release even with a similar title
    other = fs.FindResult(key="c", title="Sherlock Holmes (1970)", kind="film",
                          source="archive", infohash=OTHER)
    plain = fs.FindResult(key="d", title="A Study in Scarlet", kind="book", source="archive")
    merged = fs.dedupe([weak, strong, other, plain])
    assert [r.infohash for r in merged] == [HEX, OTHER, None]
    winner = merged[0]
    assert winner.seeders == 42 and winner.source == "WebTorrent"
    assert winner.licence == "https://example.org/licence" and winner.key == "a"


def test_order_results_puts_fresh_measured_seeds_first():
    rows = [
        observed("Hundred", "film", 100, key="hundred"),
        observed("Five", "film", 5, key="five"),
        observed("Zero", "film", 0, key="zero"),
        observed("Stale", "film", 50, key="stale", at=NOW - fs.FRESH_SECONDS - 1),
        fs.FindResult(key="unknown", title="Unknown", kind="film", source="p",
                      seeders=None, seed_provenance="unknown"),
    ]
    assert [r.key for r in fs.order_results(rows, now=NOW)] == [
        "hundred", "five", "zero", "stale", "unknown"]


def test_group_by_kind_orders_categories_and_only_surfaces_unknown_when_present():
    rows = [
        observed("Hound", "film", 20, key="f1"),
        observed("Sign of Four", "book", 3, key="b1"),
        observed("Return", "show", 1, key="s1"),
        observed("Album", "music", 8, key="m1"),
        fs.FindResult(key="x1", title="Disk image", kind=fs.UNKNOWN_KIND, source="p"),
    ]
    groups = fs.group_by_kind(rows, now=NOW)
    assert [kind for kind, _ in groups] == ["book", "film", "music", "show", fs.UNKNOWN_KIND]
    assert [r.key for r in groups[0][1]] == ["b1"]
    only_films = fs.group_by_kind([observed("x", "film", 1, key="x")], now=NOW)
    assert [kind for kind, _ in only_films] == ["book", "film", "music", "show"]


def test_normalise_result_is_defensive_and_honest():
    assert fs.normalise_result({}, now=NOW).title == "Untitled"
    assert fs.normalise_result(None, now=NOW).kind == fs.UNKNOWN_KIND
    raw = {
        "title": "Sherlock Holmes",
        "mediatype": "movies",
        "source": "Internet Archive",
        "magnet": f"magnet:?xt=urn:btih:{HEX}",
        "size": 700_000_000,
        "format": "MP4",
        "seeders": 12,
        "seeders_observed_at": NOW,
        "seed_provenance": "catalogue",
    }
    result = fs.normalise_result(raw, now=NOW)
    assert result.kind == "film" and result.infohash == HEX and result.key == f"bt:{HEX}"
    assert result.seeders is None and result.seed_provenance == "catalogue"
    assert result.availability == "unknown"
    measured = fs.normalise_result({**raw, "seed_provenance": "observed"}, now=NOW)
    assert measured.seeders == 12 and measured.availability == "available"


def test_schema_module_is_gtk_free_and_pure():
    from import_purity import modules_loaded_by_import
    loaded = modules_loaded_by_import("find_schema")
    for forbidden in ("gi", "subprocess", "socket", "requests"):
        assert forbidden not in loaded, forbidden


def test_magnet_identity_rejects_truncated_and_ambiguous_hashes():
    for bad in (
        f"magnet:?xt=urn:btih:{HEX}0",
        f"magnet:?xt=urn:btih:{HEX}&xt=urn:btih:{OTHER}",
        f"magnet:?xt=urn:btih:{HEX}&xt=",
        f"https://example.org/?xt=urn:btih:{HEX}",
        f"magnet:?dn=xt=urn:btih:{HEX}",
        f"magnet:?xt=urn:btih:{HEX}#fragment",
    ):
        assert fs.canonical_infohash(bad) is None
    assert fs.canonical_infohash(f"magnet:?xt=urn%3Abtih%3A{HEX}") == HEX


def test_invalid_seed_times_and_zero_size():
    for stamp in (10 ** 1000, float("inf"), "1969-12-31T00:00:00Z"):
        assert fs.seed_observation(5, stamp, "observed") == (None, None, "unknown")
    result = fs.normalise_result({"seeders": 5, "seed_provenance": "observed",
                                  "observed_at": NOW + 1, "size": 0, "length": 200}, now=NOW)
    assert result.seeders is None and result.availability == "unknown"
    assert result.size == 0
    assert fs.availability_status(5, NOW + 1, now=NOW) == "unknown"


def test_dedupe_prefers_newest_measurement_even_when_seed_count_falls():
    old = observed("Film", "film", 200, at=NOW - 1000, infohash=HEX)
    new = observed("Film", "film", 0, at=NOW - 10, infohash=HEX)
    assert fs.dedupe([old, new])[0].seeders == 0
    assert fs.dedupe([new, old])[0].seeders == 0
    future = observed("Future", "film", 1000, at=NOW + 1, key="future")
    assert [r.key for r in fs.order_results([future, new], now=NOW)] == [new.key, "future"]
