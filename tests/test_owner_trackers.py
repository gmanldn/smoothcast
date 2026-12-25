"""The owner's own announce trackers (#9559): one box, all used, ordered by measured speed and peers.

No network: every fetch is a fake. Covers the scoring, the order of use, what a download is
given, measurement storage, the on-demand test, the settings route and the box's own script.
"""
from __future__ import annotations

import itertools
import json
import shutil
import subprocess

import pytest

import bencode_lite  # noqa: F401 - the probe imports it; fail early if it is missing
import link_acquisition
import magnet_settings_view
import magnet_sources
import owner_trackers as ot
import portal
import tracker_book as tb
import tracker_probe
from test_portal import PIN, PortalRig, decode

H = "https://{}.example.org/announce".format
U = "udp://{}.example.org:6969/announce".format


@pytest.fixture
def rig():
    value = PortalRig()
    yield value
    value.server.shutdown()
    value.server.server_close()


def book(tmp_path, now=None):
    now = now if now is not None else [1_000_000.0]
    return tb.Book(tmp_path / "book.json", clock=lambda: now[0]), now


def entry(**probe):
    row = tb._entry(None)
    row.update(probe)
    return row


def scrape(peers: int, seeds: int = 0) -> bytes:
    """A well-formed scrape reply for the probe's own infohash."""
    return (b"d5:filesd20:" + tracker_probe.PROBE_INFOHASH + b"d8:completei" + str(seeds).encode()
            + b"e10:incompletei" + str(peers - seeds).encode() + b"eeee")


# ---- scoring --------------------------------------------------------------------------

def test_class_decides_first_returning_then_answering_then_unmeasured_then_silent():
    now = 1_000_000.0
    worst_returning = tb.owner_score(entry(probed=now, probe_ok=True, probe_peers=1, probe_ms=900_000), now)
    best_answering = tb.owner_score(entry(probed=now, probe_ok=True, probe_peers=0, probe_ms=0), now)
    worst_answering = tb.owner_score(entry(probed=now, probe_ok=True, probe_peers=0, probe_ms=900_000), now)
    unmeasured = tb.owner_score(entry(), now)
    silent = tb.owner_score(entry(probed=now, probe_ok=False, probe_ms=10), now)
    assert worst_returning > best_answering > worst_answering > unmeasured > silent == 0.0
    assert tb.owner_score(entry(probed=now, probe_ok=True, probe_peers=10**9, probe_ms=0), now) == 100.0


@pytest.mark.parametrize("peers, slower, faster", itertools.product((0, 1, 50, 5000), (800, 5000), (20, 300)))
def test_within_a_class_a_quicker_answer_never_ranks_lower(peers, slower, faster):
    now = 5.0
    quick = tb.owner_score(entry(probed=now, probe_ok=True, probe_peers=peers, probe_ms=faster), now)
    slow = tb.owner_score(entry(probed=now, probe_ok=True, probe_peers=peers, probe_ms=slower), now)
    assert quick > slow


@pytest.mark.parametrize("fewer, more", [(1, 2), (9, 10), (100, 1000), (5000, 9999)])
def test_at_the_same_speed_more_peers_ranks_higher_and_volume_outweighs_speed(fewer, more):
    now = 5.0
    assert (tb.owner_score(entry(probed=now, probe_ok=True, probe_peers=more, probe_ms=200), now)
            > tb.owner_score(entry(probed=now, probe_ok=True, probe_peers=fewer, probe_ms=200), now))
    # a big swarm on a slow tracker beats a tiny one on a fast tracker
    assert (tb.owner_score(entry(probed=now, probe_ok=True, probe_peers=5000, probe_ms=1500), now)
            > tb.owner_score(entry(probed=now, probe_ok=True, probe_peers=2, probe_ms=40), now))


def test_an_old_measurement_counts_as_unmeasured_not_as_good_or_bad():
    now = 1_000_000.0
    old = now - tb.STALE_SECONDS - 1
    assert tb.owner_score(entry(probed=old, probe_ok=True, probe_peers=9000, probe_ms=10), now) == 30.0
    assert tb.owner_score(entry(probed=old, probe_ok=False), now) == 30.0


# ---- order of use ---------------------------------------------------------------------

def test_order_of_use_is_measured_but_the_saved_list_is_never_rewritten(tmp_path, monkeypatch):
    monkeypatch.setattr(magnet_sources.paths, "state_dir", lambda: tmp_path)
    saved = [H("slow"), U("udp"), H("dead"), H("big"), H("quick"), H("quiet")]
    policy = magnet_sources.Policy()
    policy.save({**magnet_sources.DEFAULT_POLICY, "trackers": saved})
    ledger = tb.Book()
    ledger.record_probe(H("slow"), ok=True, peers=40, millis=2400, owner=saved)
    ledger.record_probe(H("dead"), ok=False, millis=6000, owner=saved)
    ledger.record_probe(H("big"), ok=True, peers=8000, millis=600, owner=saved)
    ledger.record_probe(H("quick"), ok=True, peers=40, millis=90, owner=saved)
    ledger.record_probe(H("quiet"), ok=True, peers=0, millis=120, owner=saved)
    assert ledger.owner_ranked(saved) == [H("big"), H("quick"), H("slow"), H("quiet"), U("udp"), H("dead")]
    assert policy.read()["trackers"] == saved                       # storage keeps the owner's own order
    assert json.loads((tmp_path / "magnet-discovery.json").read_text())["trackers"] == saved
    report = magnet_sources.settings_snapshot()["owner_trackers"]
    assert [row["url"] for row in report] == ledger.owner_ranked(saved)
    assert [row["rank"] for row in report] == [1, 2, 3, 4, 5, 6]
    assert [row["health"] for row in report] == ["returning", "returning", "returning", "responding", "unchecked", "silent"]
    assert report[0]["peers"] == 8000 and report[0]["probe_ms"] == 600 and report[0]["measurable"] is True
    assert report[4]["measurable"] is False                         # UDP: used, cannot be measured here


def test_unmeasured_trackers_keep_exactly_the_order_they_were_saved_in(tmp_path):
    ledger, _ = book(tmp_path)
    saved = [U(f"t{i}") for i in range(30)]
    assert ledger.owner_ranked(saved) == saved
    assert ledger.owner_ranked(list(reversed(saved))) == list(reversed(saved))


def test_owner_list_is_cleaned_deduplicated_and_capped_before_it_is_ordered(tmp_path):
    ledger, _ = book(tmp_path)
    messy = ["HTTPS://A.example.org:443/announce", H("a"), "junk", "http://127.0.0.1/announce", None, 7,
             "https://user:pw@b.example.org/announce", U("b"), U("b")]
    assert ledger.owner_ranked(messy) == [H("a"), U("b")]
    assert ledger.owner_ranked("https://a.example.org/announce") == []      # a string is not a list
    assert len(ledger.owner_ranked([H(f"n{i}") for i in range(250)])) == tb.MAX_OWNER
    assert ledger.owner_ranked([H("a"), U("b")], schemes=("https",)) == [H("a")]


def test_every_owner_tracker_is_used_and_managed_ones_only_top_up(tmp_path):
    ledger, _ = book(tmp_path)
    managed = [H(f"m{i}") for i in range(60)]
    ledger.ingest({"ngosang-all": managed})
    hundred = [H(f"own{i}") for i in range(100)]
    assert ledger.ordered(hundred) == hundred                               # all 100, nothing added
    ten = hundred[:10]
    mixed = ledger.ordered(ten)
    assert mixed[:10] == ten and len(mixed) == tb.MAX_ACTIVE and set(mixed[10:]) <= set(managed)
    assert ledger.ordered(hundred, limit=6) == hundred[:6]                  # an explicit budget is a hard cap
    assert len(ledger.ordered(hundred, limit=10_000)) == tb.MAX_ACTIVE
    assert ledger.ordered(hundred, limit=0) == [] and ledger.ordered(hundred, limit=True) == []
    ledger.set_enabled(False)
    assert ledger.ordered(ten) == ten                                       # managed list switched off


def test_a_tracker_in_both_lists_appears_once_and_borrows_the_managed_measurement(tmp_path):
    ledger, _ = book(tmp_path)
    shared, mine = H("shared"), H("mine")
    ledger.ingest({"ngosang-all": [shared, H("other")]})
    ledger.record_probe(shared, ok=True, peers=700, millis=150)             # measured as a managed tracker
    order = ledger.ordered([mine, shared])
    assert order[:2] == [shared, mine] and order.count(shared) == 1
    ledger.record_probe(shared, ok=False, millis=5000, owner=[mine, shared])   # the owner's own check wins
    assert ledger.ordered([mine, shared])[:2] == [mine, shared]


# ---- what a download is given ---------------------------------------------------------

def test_a_download_gets_every_owner_tracker_in_measured_order_in_one_safe_option():
    saved = [H("a"), H("b"), H("c")]
    policy = {**magnet_sources.DEFAULT_POLICY, "trackers": saved}
    ranked = [H("c"), H("a"), H("m1"), H("b"), H("m2")]
    assert magnet_sources.tracker_list(policy, ranked) == [H("c"), H("a"), H("b"), H("m1"), H("m2")]
    options = magnet_sources.tracker_options(policy, ranked)
    assert options[0] == "--enable-dht=true"
    assert options[1] == "--bt-tracker=" + ",".join([H("c"), H("a"), H("b"), H("m1"), H("m2")])
    assert options[2:] == ["--bt-tracker-connect-timeout=10", "--bt-tracker-timeout=15"]
    assert all("," not in url and " " not in url for url in magnet_sources.tracker_list(policy, ranked))


def test_owner_trackers_are_never_dropped_and_untrusted_extras_never_get_in():
    saved = [H(f"own{i}") for i in range(100)]
    policy = {**magnet_sources.DEFAULT_POLICY, "trackers": saved}
    hostile = ["https://evil.example.org/announce?x=1", "http://127.0.0.1/announce", "not a url", "",
               "https://a.example.org/a,--dir=/etc", H("extra")]
    assert magnet_sources.tracker_list(policy, hostile) == saved            # full: no room for extras
    assert magnet_sources.tracker_list(policy, saved[50:] + saved[:10]) == saved[50:] + saved[:10] + saved[10:50]
    few = {**policy, "trackers": saved[:2]}
    assert magnet_sources.tracker_list(few, hostile) == saved[:2] + [H("extra")]
    assert magnet_sources.tracker_list(few, [H("extra"), H("extra")]) == saved[:2] + [H("extra")]
    off = {**policy, "trackers": [], "dht": True}
    assert magnet_sources.tracker_options(off) == ["--enable-dht=true"]


def test_the_limit_is_one_hundred_and_the_refusal_says_so(tmp_path):
    store = magnet_sources.Policy(tmp_path / "policy.json")
    hundred = [H(f"own{i}") for i in range(100)]
    assert store.save({**magnet_sources.DEFAULT_POLICY, "trackers": hundred})["trackers"] == hundred
    with pytest.raises(ValueError, match="no more than 100 of your own"):
        store.save({**magnet_sources.DEFAULT_POLICY, "trackers": hundred + [H("one-more")]})
    assert store.read()["trackers"] == hundred                              # a refused save changes nothing
    with pytest.raises(ValueError, match="public http, https or udp"):
        store.save({**magnet_sources.DEFAULT_POLICY, "trackers": hundred[:5] + ["https://10.0.0.1/announce"]})
    assert store.read()["trackers"] == hundred
    import api_spec
    schema = api_spec.SCHEMAS["MagnetSettings"]["properties"]
    assert schema["trackers"]["maxItems"] == magnet_sources.MAX_TRACKERS and schema["test_trackers"] == {"type": "boolean"}


# ---- measuring ------------------------------------------------------------------------

def test_measurements_are_kept_per_owner_tracker_and_forgotten_when_it_leaves_the_list(tmp_path):
    ledger, now = book(tmp_path)
    saved = [H("a"), H("b")]
    ledger.record_probe(H("a"), ok=True, peers=12, millis=80, owner=saved)
    ledger.record_probe(H("b"), ok=True, peers=3, millis=10**9, owner=saved)          # absurd time is clamped
    ledger.record_probe(H("stranger"), ok=True, peers=999, millis=1, owner=saved)      # not on the list: ignored
    stored = json.loads((tmp_path / "book.json").read_text())["owner"]
    assert set(stored) == set(saved) and stored[H("b")]["probe_ms"] == 10**6
    assert set(stored[H("a")]) == {"probed", "probe_ok", "probe_ms", "probe_peers"}    # nothing else is kept
    assert "trackers" not in json.loads((tmp_path / "book.json").read_text())           # never joins the managed book
    ledger.record_probe(H("a"), ok=False, peers=55, millis=9, owner=[H("a")])           # b removed by the owner
    stored = json.loads((tmp_path / "book.json").read_text())["owner"]
    assert set(stored) == {H("a")} and stored[H("a")]["probe_peers"] == 0               # a failure reports no peers
    assert ledger.owner_snapshot([H("a")])[0]["health"] == "silent"


def test_a_damaged_measurement_file_reads_as_unmeasured(tmp_path):
    (tmp_path / "book.json").write_text(json.dumps({"_schema": 1, "owner": {
        H("a"): {"probed": "yesterday", "probe_ok": "yes", "probe_ms": -5, "probe_peers": 1.5},
        H("b"): ["not", "a", "row"], "junk": 5}}))
    ledger, _ = book(tmp_path)
    assert ledger.owner_ranked([H("a"), H("b")]) == [H("a"), H("b")]
    assert {row["health"] for row in ledger.owner_snapshot([H("a"), H("b")])} == {"unchecked"}


def test_due_list_is_never_checked_first_then_longest_unchecked(tmp_path):
    ledger, now = book(tmp_path)
    saved = [H("a"), H("b"), H("c"), U("d")]
    assert ledger.owner_due_for_probe(saved) == saved[:3]                  # UDP can never be due
    ledger.record_probe(H("a"), ok=True, peers=1, millis=1, owner=saved)
    now[0] += 100
    ledger.record_probe(H("b"), ok=True, peers=1, millis=1, owner=saved)
    assert ledger.owner_due_for_probe(saved) == [H("c")]
    assert ledger.owner_due_for_probe(saved, 1) == [H("c")]
    now[0] += tb.OWNER_PROBE_EVERY
    assert ledger.owner_due_for_probe(saved) == [H("c"), H("a"), H("b")]
    assert ledger.owner_due_for_probe([]) == [] and ledger.owner_due_for_probe(saved, 0) == []


def test_measuring_asks_only_the_harmless_scrape_and_records_speed_and_peers(tmp_path, monkeypatch):
    ledger, _ = book(tmp_path)
    saved = [H("big"), U("udp"), H("down"), "https://odd.example.org/track", H("empty"), H("garbage")]
    asked = []
    ticks = iter(range(0, 10_000, 1))
    monkeypatch.setattr(tracker_probe.time, "monotonic", lambda: next(ticks) * 0.05)

    def fetch(url, limit):
        asked.append(url)
        assert limit == tracker_probe.MAX_REPLY
        if "down." in url:
            raise OSError("no route")
        return {"big.": scrape(1200, 300), "empty.": scrape(0), "garbage.": b"<html>not bencode"}[
            next(key for key in ("big.", "empty.", "garbage.") if key in url)]

    assert tracker_probe.probe_owner(fetch, ledger, saved, force=True) == 4
    assert len(asked) == 4 and all(
        url.endswith("/scrape?info_hash=" + tracker_probe.quote_from_bytes(tracker_probe.PROBE_INFOHASH)) for url in asked)
    assert not any("udp" in url or "odd." in url for url in asked)          # cannot be scraped: left alone
    rows = {row["url"]: row for row in ledger.owner_snapshot(saved)}
    assert (rows[H("big")]["health"], rows[H("big")]["peers"]) == ("returning", 1200)
    assert rows[H("big")]["probe_ms"] == 50
    assert rows[H("empty")]["health"] == "responding" and rows[H("empty")]["peers"] == 0
    assert rows[H("down")]["health"] == rows[H("garbage")]["health"] == "silent"
    assert rows[U("udp")]["health"] == "unchecked" and rows["https://odd.example.org/track"]["measurable"] is False
    assert ledger.owner_ranked(saved) == [H("big"), H("empty"), U("udp"), "https://odd.example.org/track",
                                          H("down"), H("garbage")]


def test_routine_measuring_skips_fresh_results_and_stops_when_cancelled(tmp_path):
    ledger, now = book(tmp_path)
    saved = [H("a"), H("b"), H("c")]
    calls = []
    fetch = lambda url, limit: (calls.append(url), scrape(5))[1]            # noqa: E731
    assert tracker_probe.probe_owner(fetch, ledger, saved) == 3
    assert tracker_probe.probe_owner(fetch, ledger, saved) == 0             # all fresh: nothing asked again
    assert len(calls) == 3
    assert tracker_probe.probe_owner(fetch, ledger, saved, force=True) == 3  # the owner pressed Test
    now[0] += tb.OWNER_PROBE_EVERY
    stop = iter([False, True, True, True, True])
    assert tracker_probe.probe_owner(fetch, ledger, saved, cancelled=lambda: next(stop)) == 0
    assert len(calls) == 7                                                   # one more asked, its answer discarded


def test_plain_http_is_unmeasured_even_if_an_older_build_recorded_it_silent(tmp_path):
    ledger, now = book(tmp_path)
    plain = "http://plain.example.org/announce"
    saved = [plain, H("down")]
    ledger.store.write({"owner": {u: {"probed": now[0], "probe_ok": False} for u in saved},
                        "trackers": {plain: {"probed": now[0], "probe_ok": False}}})
    rows = {row["url"]: row for row in ledger.owner_snapshot(saved)}
    assert rows[plain]["health"] == "unchecked" and rows[plain]["measurable"] is False
    assert ledger.owner_ranked(saved) == [plain, H("down")]                 # neutral beats silent
    now[0] += tb.OWNER_PROBE_EVERY
    assert ledger.owner_due_for_probe(saved) == [H("down")] == ledger.due_for_probe() + [H("down")]
    assert tracker_probe.probe_owner(lambda url, limit: pytest.fail(url), ledger, [plain, U("u")], force=True) == 0


def test_a_test_cut_off_by_its_deadline_is_finished_by_the_next_press(tmp_path, monkeypatch):
    ledger, now = book(tmp_path)
    monkeypatch.setattr(ot.task_runtime, "shared", _Now)
    monkeypatch.setattr(ot, "_started_at", 0.0)
    saved = [H("a"), H("b"), H("c")]
    asked = []

    def press(stop_after=99):
        asked.clear()
        assert ot.test_in_background(lambda url, limit: (asked.append(url.split("/scrape")[0] + "/announce"), scrape(1))[1], saved, ledger,
                                     active=lambda: len(asked) < stop_after)
        now[0] += 1

    press(stop_after=3)                                   # the third answer arrives too late
    began = ot.started_at()
    assert asked == saved
    press()
    assert asked == [H("c")] and ot.started_at() == began  # only the unreached: the pass adds up
    assert all(row["probed"] >= began for row in ledger.owner_snapshot(saved))
    press()
    assert sorted(asked) == saved and ot.started_at() > began


def test_the_routine_owner_measurement_does_not_need_the_managed_list(tmp_path, monkeypatch):
    ledger, _ = book(tmp_path)
    ledger.set_enabled(False)
    monkeypatch.setattr(tb, "Book", lambda *a, **k: ledger)
    monkeypatch.setattr(magnet_sources.Policy, "read", lambda self: {"trackers": [H("a")]})
    monkeypatch.setattr(tb, "refresh_in_background", lambda *a, **k: pytest.fail("managed list is off"))
    provider, tested = object.__new__(link_acquisition.CommandProvider), []
    provider.refresh_daily = lambda **k: None
    provider.test_trackers = lambda owner, **k: tested.append((owner, k["force"]))
    provider._refresh_trackers()
    assert tested == [([H("a")], False)]


def test_the_page_never_calls_a_partial_test_complete():
    out = _run("""
const rows=[{probed:20},{probed:5},{probed:0,measurable:false}];
assert.match(trackerTestSummary(rows,10,false),/^Measured 1 of 2; the rest were not reached/);
assert.match(trackerTestSummary(rows,10,true),/^Still measuring: 1 of 2/);
assert.match(trackerTestSummary(rows,1,false),/^Measured 2 of 2/);
assert.match(trackerTestSummary([rows[2]],1,false),/^None of these/);
""")
    assert not out, out


class _Now:
    """A runtime that runs submitted work at once, for the background wrapper."""
    def __init__(self):
        self.jobs = []

    def scope(self, deadline):
        return type("Scope", (), {"cancelled": False, "deadline": deadline})()

    def submit(self, domain, scope, work):
        self.jobs.append((domain, scope.deadline))
        work(scope)
        future = type("Future", (), {"add_done_callback": lambda self, fn: fn(self)})()
        return future


def test_the_on_demand_test_runs_in_the_background_once_at_a_time(tmp_path, monkeypatch):
    ledger, _ = book(tmp_path)
    runtime = _Now()
    monkeypatch.setattr(ot.task_runtime, "shared", lambda: runtime)
    monkeypatch.setattr(ot, "_started_at", 0.0)
    saved = [H("a"), U("b")]
    assert ot.test_in_background(lambda url, limit: scrape(9), saved, ledger) is True
    assert runtime.jobs == [("network", 150.0)] and not ot.running()   # lock released when done
    assert ot.started_at() == 1_000_000.0                               # the page counts rows from here
    assert ledger.owner_snapshot(saved)[0]["health"] == "returning"
    assert ot.test_in_background(lambda url, limit: scrape(9), [], ledger) is False
    assert ot.test_in_background(lambda url, limit: scrape(9), saved, ledger, active=lambda: False) is False
    assert ot._LOCK.acquire(blocking=False)
    try:
        assert ot.running()
        assert ot.test_in_background(lambda url, limit: scrape(9), saved, ledger) is False   # already running
    finally:
        ot._LOCK.release()
    monkeypatch.setattr(runtime, "submit", lambda *a: None)                  # the runtime refused the job
    assert ot.test_in_background(lambda url, limit: scrape(9), saved, ledger) is False
    assert not ot.running()


# ---- the settings route ---------------------------------------------------------------

def test_save_and_test_is_owner_only_saves_first_and_starts_one_measurement(rig, tmp_path, monkeypatch):
    monkeypatch.setattr(portal.magnet_sources.paths, "state_dir", lambda: tmp_path)
    host_token, host_csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
    guest_token, guest_csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    host, guest, origin, path = (f"sc_portal_session={host_token}", f"sc_portal_session={guest_token}",
                                 f"http://{rig.host}", "/api/settings/magnets")
    started = []

    class Provider:
        def refresh_daily(self):
            pass

        def test_trackers(self, owner):
            assert isinstance(owner, list)
            started.append(list(owner))
            return True

    rig.server.link_readiness_provider = Provider()
    saved = [H("b"), H("a"), U("c")]
    body = {**portal.magnet_sources.DEFAULT_POLICY, "trackers": saved, "test_trackers": True}
    assert rig.request("POST", path, body, cookie=guest, csrf=guest_csrf, origin=origin)[0] == 403
    assert rig.request("POST", path, body, cookie=host, origin=origin)[0] == 403        # no CSRF token
    assert started == []
    status, reply, _ = rig.request("POST", path, body, cookie=host, csrf=host_csrf, origin=origin)
    data = decode(reply)
    assert status == 200 and data["tracker_test_started"] is True and started == [saved]
    assert data["policy"]["trackers"] == saved and "test_trackers" not in data["policy"]
    assert [row["url"] for row in data["owner_trackers"]] == saved and data["tracker_limit"] == 100
    assert "test_trackers" not in json.loads((tmp_path / "magnet-discovery.json").read_text())
    plain = {key: value for key, value in body.items() if key != "test_trackers"}
    status, reply, _ = rig.request("POST", path, plain, cookie=host, csrf=host_csrf, origin=origin)
    assert status == 200 and "tracker_test_started" not in decode(reply) and len(started) == 1
    for bad in ("yes", 1, None):
        assert rig.request("POST", path, {**plain, "test_trackers": bad}, cookie=host, csrf=host_csrf,
                           origin=origin)[0] == 400
    status, _, _ = rig.request("POST", path, {**body, "trackers": saved + ["https://10.1.1.1/announce"]},
                               cookie=host, csrf=host_csrf, origin=origin)
    assert status == 400 and len(started) == 1                              # an invalid list is never measured
    status, reply, _ = rig.request("GET", path, cookie=host)
    assert status == 200 and decode(reply)["tracker_testing"] is False
    assert rig.request("GET", path, cookie=guest)[0] == 403
    rig.server.link_readiness_provider = None                               # no engine: saved, honestly not started
    status, reply, _ = rig.request("POST", path, body, cookie=host, csrf=host_csrf, origin=origin)
    assert status == 200 and decode(reply)["tracker_test_started"] is False


# ---- the box --------------------------------------------------------------------------

def _run(checks: str) -> str:
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    script = magnet_sources.settings_script()
    pure = script[script.index("function trackerCandidate("):script.index("function setTrackerDraft(")]
    result = subprocess.run(["node", "-"], input='const assert=require("node:assert/strict");' + pure + checks,
                            capture_output=True, text=True, timeout=20)
    return result.stderr if result.returncode else result.stdout


def test_one_large_box_replaces_the_three_tracker_editors():
    html = magnet_settings_view.panel_html()
    assert html.count("<textarea") == 1                                    # the one box
    assert html.count('id="magnetSettingTrackers"') == 1 and 'rows="14"' in html
    for gone in ("magnetTrackerImport", "magnetTrackerAdd", "Bulk edit entire priority list", "Move up"):
        assert gone not in html and gone not in magnet_sources.settings_script()
    for present in ("magnetTrackerTidy", "magnetTrackerBundled", "magnetTrackerTest", "magnetTrackerProblems",
                    "magnetTrackerRows", "magnetTrackerFeedback"):
        assert f'id="{present}"' in html
    assert "cannot search by title" in html and "learns your IP address" in html


def test_anything_pasted_becomes_one_tracker_per_line_and_nothing_is_lost():
    assert _run(r"""
const a="https://a.example.org/announce",b="udp://b.example.org:6969/announce",c="http://c.example.org:8080/announce";
const pasted=["# my list","",a+", "+b+";"+c,"  HTTPS://A.example.org:443/announce  ",
  "magnet:?xt=urn:btih:08ada5a7a6183aae1e09d831df6748d566095a10&dn=Sintel&tr=udp%3A%2F%2Fd.example.org%3A1337%2Fannounce&tr.1=https%3A%2F%2Fe.example.org%2Fannounce&ws=https%3A%2F%2Fseed.example.org%2F",
  "wss://tracker.example.org","udp://f.example.org/announce","magnet:?xt=urn:btih:08ada5a7a6183aae1e09d831df6748d566095a10"].join("\r\n");
const t=tidyTrackers(pasted,100);
assert.deepEqual(t.entries,[a,b,c,"udp://d.example.org:1337/announce","https://e.example.org/announce"]);
assert.equal(t.duplicates,1);assert.equal(t.over,0);
assert.deepEqual(t.problems.map(p=>p.line),[6,7,8]);
assert.match(t.problems[0].reason,/WebTorrent/);assert.match(t.problems[1].reason,/without a port/);assert.match(t.problems[2].reason,/no trackers in it/);
assert.equal(t.lines.length,t.entries.length+t.problems.length);          // unusable text is kept, never dropped
assert.ok(t.lines.includes("wss://tracker.example.org")&&t.lines.includes("udp://f.example.org/announce"));
const again=tidyTrackers(t.lines.join("\n"),100);                          // tidying twice changes nothing
assert.deepEqual(again.entries,t.entries);assert.deepEqual(again.lines,t.lines);assert.equal(again.duplicates,0);
assert.deepEqual(tidyTrackers("",100),{entries:[],lines:[],problems:[],duplicates:0,over:0});
assert.equal(tidyTrackers(Array.from({length:103},(_,i)=>"https://t"+i+".example.org/announce").join("\n"),100).over,3);
assert.equal(tidyTrackers("magnet:?tr=%E0%A4%A",100).problems.length,1);   // broken escaping is reported, not thrown
assert.deepEqual(mergeTrackerDraft([a],["https://A.example.org:443/announce",b],100),{entries:[a,b],error:null});
process.stdout.write("ok");
""") == "ok"


def test_every_unusable_line_gets_a_plain_reason():
    assert _run(r"""
const cases=[["tracker.example.org/announce",/should start with https/],["ftp://t.example.org/announce",/scheme/],
 ["wss://t.example.org/announce",/WebTorrent/],["https://user:pw@t.example.org/announce",/sign-in/],
 ["https://t.example.org/announce?passkey=abc",/parameters/],["https://t.example.org/announce#x",/parameters/],
 ["https://t.local/announce",/private or local/],["https://localhost/announce",/private or local/],
 ["https://t.example.onion/announce",/private or local/],["udp://t.example.org/announce",/without a port/],
 ["udp://t.example.org:0/announce",/port/],["https://t.example.org:99999/announce",/port/],["https://t.example.org:abc/announce",/port/],
 ["https://t.example.org",/no path/],["https://t.example.org/an%20nounce",/characters/],["https://t.example.org/"+"a".repeat(80),/path/],
 ["https://"+"a".repeat(300)+".example.org/announce",/longer than 256/],["https://t.exämple.org/announce",/characters/]];
for(const [value,reason] of cases){
  assert.equal(trackerCandidate(value),null,value);
  assert.match(trackerProblem(value),reason,value+" -> "+trackerProblem(value));
  assert.ok(!/undefined|null/.test(trackerProblem(value)));
}
process.stdout.write("ok");
""") == "ok"


CORPUS = [
    "https://tracker.example.org/announce", "HTTPS://Tracker.Example.org:443/announce", "http://t.example.org:80/announce",
    "http://t.example.org:8080/announce", "udp://t.example.org:6969/announce", "udp://t.example.org:6969",
    "udp://t.example.org/announce", "https://t.example.org", "https://t.example.org/", "https://t.example.org/a/b.php",
    "ftp://t.example.org/announce", "wss://t.example.org/announce", "https://user:pw@t.example.org/announce",
    "https://t.example.org/announce?x=1", "https://t.example.org/announce#f", "https://t.local/announce",
    "https://localhost/announce", "https://t.example.i2p/announce", "udp://t.example.org:0/announce",
    "udp://t.example.org:65535/announce", "udp://t.example.org:65536/announce", "https://t.example.org/an,nounce",
    "https://t.example.org/%2e", "https://[::1]/announce", "https://t.example.org/" + "a" * 64,
    "https://t.example.org/" + "a" * 65, "", "magnet:?xt=urn:btih:abc", "https://t.example.org/announce ",
    "https://sub.domain.example.co.uk:2710/announce", "http://tracker-01.example.org/announce.php",
]


def test_the_box_and_the_server_agree_on_every_address_in_a_corpus():
    """The page's check is advisory; it must never accept what the server refuses, or disagree on the form."""
    out = _run("process.stdout.write(JSON.stringify(" + json.dumps(CORPUS) + ".map(trackerCandidate)));")
    page = json.loads(out)
    assert len(page) == len(CORPUS) and sum(shown is not None for shown in page) >= 8
    for value, shown in zip(CORPUS, page):
        assert tb.canonical(value) == shown, value      # same verdict and the same canonical form, both ways
