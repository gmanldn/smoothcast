"""The owner's own trackers: what is accepted, what is measured and the order of use (#9559)."""
import pytest

import tracker_book as tb

H = "https://{}.example.org/announce".format


def book(tmp_path, now=None):
    now = now if now is not None else [1_000_000.0]
    return tb.Book(tmp_path / "book.json", clock=lambda: now[0]), now


@pytest.mark.parametrize("given,expected", [
    ("https://tracker.example.org/announce", "https://tracker.example.org/announce"),
    ("HTTPS://Tracker.Example.org:443/announce", "https://tracker.example.org/announce"),
    ("http://tracker.example.org:6969/announce", "http://tracker.example.org:6969/announce"),
    ("udp://tracker.example.org:1337", "udp://tracker.example.org:1337/announce"),
    ("https://93.184.216.34/announce", "https://93.184.216.34/announce"),
])
def test_public_announce_addresses_are_canonicalised(given, expected):
    assert tb.canonical(given) == expected


@pytest.mark.parametrize("given", [
    None, "", "tracker.example.org/announce", "ftp://tracker.example.org/announce", "wss://tracker.example.org/announce",
    "https://user:pw@tracker.example.org/announce", "https://tracker.example.org/announce?passkey=1",
    "https://tracker.example.org/announce#x", "https://tracker.example.org", "udp://tracker.example.org",
    "https://localhost/announce", "https://nas.local/announce", "https://127.0.0.1/announce", "https://10.0.0.1/announce",
    "https://tracker.example.org:0/announce", "https://tracker.example.org/a b", "https://tracker.example.org/a,b",
    "https://tracker.example.org/" + "a" * 300, "https://[::1]/announce"])
def test_private_credentialed_or_malformed_addresses_are_refused(given):
    assert tb.canonical(given) is None


def test_the_owner_list_is_deduplicated_filtered_by_scheme_and_bounded():
    urls = [H("a"), "junk", H("a"), "udp://u.example.org:1/announce", H("b")]
    assert tb.owner_list(urls) == [H("a"), "udp://u.example.org:1/announce", H("b")]
    assert tb.owner_list(urls, schemes=("https",)) == [H("a"), H("b")]
    assert len(tb.owner_list([H(f"t{n}") for n in range(tb.MAX_OWNER + 20)])) == tb.MAX_OWNER
    assert tb.owner_list("not a list") == []


def test_measured_trackers_are_used_best_first_and_unmeasured_keep_their_saved_order(tmp_path):
    ledger, _ = book(tmp_path)
    owner = [H("silent"), H("fresh"), H("slow"), H("busy"), H("answers")]
    ledger.record_probe(H("silent"), ok=False, owner=owner)
    ledger.record_probe(H("slow"), ok=True, peers=50, millis=2000, owner=owner)
    ledger.record_probe(H("busy"), ok=True, peers=5000, millis=200, owner=owner)
    ledger.record_probe(H("answers"), ok=True, peers=0, millis=100, owner=owner)
    assert ledger.owner_ranked(owner) == [H("busy"), H("slow"), H("answers"), H("fresh"), H("silent")]
    shown = ledger.owner_snapshot(owner)
    assert [(row["url"], row["health"], row["rank"]) for row in shown] == [
        (H("busy"), "returning", 1), (H("slow"), "returning", 2), (H("answers"), "responding", 3),
        (H("fresh"), "unchecked", 4), (H("silent"), "silent", 5)]
    assert shown[0]["peers"] == 5000 and shown[0]["probe_ms"] == 200 and shown[0]["measurable"] is True


def test_a_measurement_is_kept_only_while_the_owner_lists_that_tracker(tmp_path):
    ledger, _ = book(tmp_path)
    ledger.record_probe(H("a"), ok=True, peers=9, owner=[H("a"), H("b")])
    ledger.record_probe(H("stranger"), ok=True, peers=9, owner=[H("a"), H("b")])   # not the owner's: dropped
    assert set(ledger.store.read()["owner"]) == {H("a")}
    ledger.record_probe(H("b"), ok=True, peers=1, owner=[H("b")])                 # a was taken off the list
    assert set(ledger.store.read()["owner"]) == {H("b")}


def test_an_old_measurement_counts_as_unmeasured(tmp_path):
    ledger, now = book(tmp_path)
    ledger.record_probe(H("a"), ok=True, peers=9, owner=[H("a")])
    now[0] += tb.STALE_SECONDS + 1
    assert ledger.owner_snapshot([H("a")])[0]["health"] == "unchecked"


def test_what_cannot_be_measured_is_never_due_and_never_reads_as_silent(tmp_path):
    ledger, _ = book(tmp_path)
    owner = ["udp://u.example.org:1/announce", "http://plain.example.org/announce", H("a")]
    ledger.store.write({"owner": {owner[1]: {"probed": 999_999.0, "probe_ok": False}}})   # an older build's record
    assert ledger.owner_due_for_probe(owner) == [H("a")]
    assert [row["health"] for row in ledger.owner_snapshot(owner)] == ["unchecked"] * 3
    assert [row["measurable"] for row in ledger.owner_snapshot(owner)] == [False, False, True]


def test_due_trackers_are_the_never_checked_then_the_longest_unchecked(tmp_path):
    ledger, now = book(tmp_path)
    owner = [H("a"), H("b"), H("c")]
    ledger.record_probe(H("a"), ok=True, owner=owner)
    now[0] += 60
    ledger.record_probe(H("b"), ok=True, owner=owner)
    assert ledger.owner_due_for_probe(owner) == [H("c")]
    now[0] += tb.OWNER_PROBE_EVERY
    assert ledger.owner_due_for_probe(owner) == [H("c"), H("a"), H("b")]
    assert ledger.owner_due_for_probe(owner, 1) == [H("c")]
    assert ledger.owner_due_for_probe(owner, before=now[0] - tb.OWNER_PROBE_EVERY) == [H("c"), H("a")]


def test_a_file_from_a_build_with_a_managed_list_still_reads_and_is_cleaned_on_the_next_write(tmp_path):
    ledger, _ = book(tmp_path)
    ledger.store.write({"enabled": True, "trackers": {H("managed"): {"uses": 3}},
                        "owner": {H("a"): {"probed": 999_000.0, "probe_ok": True, "probe_peers": 4, "probe_ms": 30}}})
    assert ledger.owner_snapshot([H("a")])[0]["peers"] == 4
    ledger.record_probe(H("a"), ok=True, peers=5, owner=[H("a")])
    assert "trackers" not in ledger.store.read() and ledger.owner_snapshot([H("a")])[0]["peers"] == 5


def test_corrupt_measurements_are_read_as_unmeasured(tmp_path):
    ledger, _ = book(tmp_path)
    ledger.store.write({"owner": {H("a"): "junk", H("b"): {"probed": "soon", "probe_peers": -4, "probe_ms": float("inf")}}})
    assert [(row["health"], row["peers"], row["probe_ms"]) for row in ledger.owner_snapshot([H("a"), H("b")])] == [
        ("unchecked", 0, 0), ("unchecked", 0, 0)]
