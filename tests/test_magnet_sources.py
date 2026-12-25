"""Provider failures are durable and isolated; persisted origins are not trusted."""
import pytest

import link_acquisition as acquisition
import magnet_sources


def test_backoff_persists_and_is_provider_specific(tmp_path):
    now = [1000.0]
    path = tmp_path / "sources.json"
    registry = magnet_sources.Registry(path, clock=lambda: now[0])
    assert registry.ready("archive")
    assert registry.record("archive", success=False)
    restarted = magnet_sources.Registry(path, clock=lambda: now[0])
    assert not restarted.ready("archive")
    assert restarted.ready("webtorrent")
    now[0] += 30
    assert restarted.ready("archive")
    assert restarted.record("archive", success=False)
    now[0] += 59
    assert not restarted.ready("archive")
    now[0] += 1
    assert restarted.ready("archive")
    assert restarted.record("archive", success=True)
    assert restarted.ready("archive")
    row = restarted.store.read()["archive"]
    assert row["failures"] == 0 and row["last_success"] == now[0]


def test_reviewed_origin_change_resets_failure_and_keeps_history(tmp_path, monkeypatch):
    registry = magnet_sources.Registry(tmp_path / "sources.json", clock=lambda: 1000.0)
    assert registry.record("archive", success=False)
    monkeypatch.setitem(magnet_sources.ORIGINS, "archive", "https://new.example")
    assert registry.ready("archive")
    assert registry.record("archive", success=True)
    row = registry.store.read()["archive"]
    assert row["origin"] == "https://new.example"
    assert row["previous_origins"] == ["https://archive.org"]
    assert row["failures"] == 0


def test_cooling_provider_does_not_block_healthy_result(tmp_path, monkeypatch):
    registry = magnet_sources.Registry(tmp_path / "sources.json", clock=lambda: 1000.0)
    registry.record("archive", success=False)
    row = {"id": "a" * 40, "title": "Sintel"}
    monkeypatch.setattr(acquisition, "_webtorrent_results", lambda *_: [row])

    def must_not_call(*_):
        pytest.fail("cooling provider was called")

    monkeypatch.setattr(acquisition, "_archive_search_results", must_not_call)
    assert acquisition._archive_search_command(
        "launcher", "curl", "Sintel", lambda: False, registry=registry) == [row]
    assert registry.store.read()["webtorrent"]["last_success"] == 1000.0
    assert not registry.ready("archive")


def test_owner_policy_persists_deduplicates_and_builds_bounded_worker_options(tmp_path):
    settings = magnet_sources.Policy(tmp_path / "magnet-policy.json")
    assert settings.read() == magnet_sources.DEFAULT_POLICY
    policy = {**settings.read(), "archive": False, "result_limit": 3,
              "dht": False, "trackers": ["https://Tracker.example.org:443/announce",
                                         "https://tracker.example.org/announce"]}
    saved = settings.save(policy)
    assert saved["trackers"] == ["https://tracker.example.org/announce"]
    assert magnet_sources.Policy(settings.store.path).read() == saved
    assert magnet_sources.tracker_options(saved) == [
        "--enable-dht=false", "--bt-tracker=https://tracker.example.org/announce",
        "--bt-tracker-connect-timeout=10", "--bt-tracker-timeout=15"]


@pytest.mark.parametrize("tracker", [
    "https://localhost/announce", "udp://tracker.example.org/announce",
    "ftp://tracker.example.org/announce", "http://127.0.0.1/announce",
    "https://127.0.0.1/announce", "https://[::1]/announce",
    "https://foo.local/announce", "https://user:pass@tracker.example.org/announce",
    "https://tracker.example.org/announce?passkey=x",
    "https://tracker.example.org:99999/announce", "https://tracker.example.org/announce,evil",
    "https://tracker.example.org/announce#fragment",
])
def test_owner_policy_rejects_unsafe_tracker_syntax(tracker):
    with pytest.raises(ValueError):
        magnet_sources.validate_policy({**magnet_sources.DEFAULT_POLICY, "trackers": [tracker]})


def test_provider_selection_and_result_limit(monkeypatch):
    rows = [{"id": str(i), "title": "Sintel"} for i in range(4)]
    monkeypatch.setattr(acquisition, "_archive_search_results",
                        lambda *_: pytest.fail("disabled provider called"))
    monkeypatch.setattr(acquisition, "_archive_texts_search_results",
                        lambda *_: pytest.fail("disabled provider called"))
    monkeypatch.setattr(acquisition, "_webtorrent_results", lambda *_: rows)
    policy = {**magnet_sources.DEFAULT_POLICY, "archive": False, "archive_texts": False, "result_limit": 2}
    assert acquisition._archive_search_command("launcher", "curl", "Sintel", lambda: False,
                                                policy=policy) == rows[:2]
    policy["webtorrent"] = False
    assert acquisition._archive_search_command("launcher", "curl", "Sintel", lambda: False,
                                                policy=policy) == []


def test_default_dht_and_invalid_policy():
    assert magnet_sources.tracker_options({**magnet_sources.DEFAULT_POLICY, "trackers": []}) == ["--enable-dht=true"]
    assert magnet_sources.DEFAULT_POLICY["trackers"] == list(magnet_sources.RECOMMENDED_TRACKERS)
    assert magnet_sources.tracker_options(magnet_sources.DEFAULT_POLICY)[1].startswith("--bt-tracker=https://")
    with pytest.raises(ValueError):
        magnet_sources.validate_policy({**magnet_sources.DEFAULT_POLICY, "dht": False, "trackers": []})


def test_http_announce_canonicalisation_and_explicit_empty_policy(tmp_path):
    settings = magnet_sources.Policy(tmp_path / "policy.json")
    policy = {**settings.read(), "trackers": ["http://Tracker.example.org:80/announce",
                                             "http://tracker.example.org/announce"]}
    assert settings.save(policy)["trackers"] == ["http://tracker.example.org/announce"]
    assert magnet_sources.tracker_options(settings.read())[1] == "--bt-tracker=http://tracker.example.org/announce"
    settings.save({**policy, "trackers": []})
    assert settings.read()["trackers"] == []


def test_magnet_settings_script_lives_in_its_module_and_is_spliced_into_the_page():
    """First portal.py split slice (#2109): the page is unchanged, the source moved."""
    import portal
    script = magnet_sources.settings_script()
    assert "let magnetSettingsLoaded" in script and not script.endswith("\n")
    assert "__SC_MAGNET_SCRIPT__" not in portal._HTML and script in portal._HTML
    assert "function renderMagnetSettings" not in open(portal.__file__, encoding="utf-8").read()


class _FailingBook:
    def __init__(self):
        self.calls = []

    def set_enabled(self, value):
        self.calls.append(value)
        return False


def test_settings_save_is_all_or_nothing_when_the_tracker_switch_cannot_be_saved(tmp_path):
    policy = magnet_sources.Policy(tmp_path / "policy.json")
    before = policy.read()
    wanted = {**magnet_sources.DEFAULT_POLICY, "archive": False, "result_limit": 2,
              "use_harvested_trackers": False}
    with pytest.raises(OSError):
        magnet_sources.save_settings(wanted, policy=policy, book=_FailingBook())
    assert policy.read() == before, "a failed second write must not leave the first applied"


def test_settings_save_validates_everything_before_writing(tmp_path):
    policy = magnet_sources.Policy(tmp_path / "policy.json")
    book = _FailingBook()
    for bad in ({**magnet_sources.DEFAULT_POLICY, "use_harvested_trackers": "yes"},
                {**magnet_sources.DEFAULT_POLICY, "trackers": ["https://user:pw@tracker.example.org/announce"]},
                "not a dict"):
        with pytest.raises(ValueError):
            magnet_sources.save_settings(bad, policy=policy, book=book)
    assert book.calls == [] and not (tmp_path / "policy.json").exists()


def test_settings_save_applies_both_parts_when_both_writes_succeed(tmp_path):
    class Book:
        enabled = None

        def set_enabled(self, value):
            Book.enabled = value
            return True

    policy = magnet_sources.Policy(tmp_path / "policy.json")
    clean = magnet_sources.save_settings({**magnet_sources.DEFAULT_POLICY, "dht": False,
                                   "trackers": ["https://tracker.example.org/announce"],
                                   "use_harvested_trackers": False}, policy=policy, book=Book())
    assert policy.read() == clean and clean["dht"] is False and Book.enabled is False


@pytest.mark.parametrize("outcome", ["success", "write_refused", "late_validation"])
def test_combined_tracker_settings_transaction(tmp_path, monkeypatch, outcome):
    import tracker_book

    policy = magnet_sources.Policy(tmp_path / "policy.json")
    book = tracker_book.Book(tmp_path / "book.json")
    before = policy.save(magnet_sources.DEFAULT_POLICY)
    original = {"enabled": True, "trackers": {"retained": {"uses": 3}}}
    assert book.store.write(original)
    name = next(iter(tracker_book.SOURCES))
    wanted = {**before, "archive": False, "use_harvested_trackers": False,
              "tracker_lists": {name: False}}
    writes = []
    write = book.store._write_locked

    def intercept(data, **kwargs):
        writes.append(dict(data))
        if outcome == "write_refused" and "sources_off" in data:
            return False
        return write(data, **kwargs)

    monkeypatch.setattr(book.store, "_write_locked", intercept)
    if outcome == "late_validation":
        def refuse(*args, **kwargs):
            raise ValueError("selection changed")
        monkeypatch.setattr(book, "set_sources", refuse)

    if outcome == "success":
        clean = magnet_sources.save_settings(wanted, policy=policy, book=book)
        assert policy.read() == clean and clean["archive"] is False
        assert book.store.read() == {**original, "enabled": False, "sources_off": [name]}
        assert len(writes) == 1
    else:
        with pytest.raises(ValueError if outcome == "late_validation" else OSError):
            magnet_sources.save_settings(wanted, policy=policy, book=book)
        assert policy.read() == before
        assert book.store.read() == original


def test_bundled_tracker_defaults_are_distinct_canonical_https_and_preserve_owner_settings(tmp_path):
    import tracker_book
    seeds = magnet_sources.RECOMMENDED_TRACKERS
    assert len(seeds) == 8 == len(set(seeds))
    assert len(seeds) < magnet_sources.MAX_TRACKERS
    assert all(url.startswith("https://") and tracker_book.canonical(url) == url for url in seeds)
    settings = magnet_sources.Policy(tmp_path / "policy.json")
    assert settings.read()["trackers"] == list(seeds)
    settings.save({**settings.read(), "trackers": []})
    assert settings.read()["trackers"] == []


def test_custom_tracker_capacity_preserves_managed_budget(tmp_path):
    """#9559: every owner tracker is used; the managed list only tops up to the old budget."""
    import tracker_book
    assert magnet_sources.MAX_TRACKERS == tracker_book.MAX_OWNER == 100
    managed = [f"https://managed{i}.example.org/announce" for i in range(100)]
    few = [f"https://custom{i}.example.org/announce" for i in range(32)]
    policy = {**magnet_sources.DEFAULT_POLICY, "trackers": few}
    store = magnet_sources.Policy(tmp_path / "policy.json")
    assert store.save(policy)["trackers"] == few
    assert store.read() == policy
    endpoints = magnet_sources.tracker_options(policy, managed)[1].split("=", 1)[1].split(",")
    assert endpoints == few + managed[:tracker_book.MAX_ACTIVE - len(few)]
    full = [f"https://custom{i}.example.org/announce" for i in range(magnet_sources.MAX_TRACKERS)]
    full_policy = {**policy, "trackers": full}
    assert store.save(full_policy)["trackers"] == full
    assert magnet_sources.tracker_options(full_policy, managed)[1].split("=", 1)[1].split(",") == full
    with pytest.raises(ValueError, match="100"):
        store.save({**policy, "trackers": full + managed[:1]})
    assert store.read() == full_policy


def test_tracker_draft_merge_is_bounded_and_deduplicates_before_save():
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    script = magnet_sources.settings_script()
    pure = script[script.index("function trackerCandidate("):script.index("function setTrackerDraft(")]
    checks = r"""
const assert=require("node:assert/strict");
const a="https://tracker.example.org/announce",b="udp://tracker.example.org:6969/announce";
assert.deepEqual(mergeTrackerDraft([a],["https://TRACKER.example.org:443/announce",b],32),{entries:[a,b],error:null});
assert.deepEqual(mergeTrackerDraft([a],[b],1).entries,[a]);
assert.ok(mergeTrackerDraft([a],[b],1).error);
for(const bad of ["https://a.local/announce","https://user:pw@tracker.example.org/announce","https://tracker.example.org/announce?token=x","udp://tracker.example.org/announce","https://tracker.example.org:99999/announce"]){
  assert.ok(mergeTrackerDraft([a],[bad],32).error,bad);
  assert.deepEqual(mergeTrackerDraft([a],[bad],32).entries,[a]);
}
assert.deepEqual(mergeTrackerDraft([],[],32),{entries:[],error:null});
"""
    subprocess.run(["node", "-"], input=pure+checks, text=True, check=True, timeout=10)


def test_settings_page_offers_one_checkbox_per_published_tracker_list(tmp_path):
    """#8121: the host picks published lists; the choice is saved and a lone list cannot be switched off."""
    import re
    import tracker_book
    import magnet_settings_view as view
    assert 'id="magnetListRows"' in view.panel_html()
    script = view.settings_script()
    assert "renderTrackerLists(data.tracker_book)" in script
    assert "policy.tracker_lists=lists" in script and "Keep at least one published tracker list on." in script
    snapshot = tracker_book.Book(tmp_path / "b.json").snapshot()
    assert [row["name"] for row in snapshot["lists"]] == list(tracker_book.SOURCES)
    assert all(re.fullmatch(r"[a-z-]+", row["name"]) for row in snapshot["lists"])  # safe as dataset keys


def test_expanded_result_policy_preserves_existing_owner_choice(tmp_path):
    settings = magnet_sources.Policy(tmp_path / "policy.json")
    assert settings.read()["result_limit"] == 50
    saved = {**settings.read(), "result_limit": 8}
    settings.save(saved)
    assert magnet_sources.Policy(settings.store.path).read() == saved
    for invalid in (0, 51, True):
        with pytest.raises(ValueError, match="Result limit"):
            settings.save({**saved, "result_limit": invalid})
    assert settings.read() == saved
    settings.save({**saved, "result_limit": 50})
    assert settings.read()["result_limit"] == 50


def test_api_document_allows_every_result_limit_the_policy_accepts():
    import api_spec

    limit = api_spec.spec()["components"]["schemas"]["MagnetSettings"]["properties"]["result_limit"]
    assert (limit["minimum"], limit["maximum"]) == (1, magnet_sources.MAX_RESULTS)


@pytest.mark.parametrize("limit", [8, 30, 50])
def test_combined_search_respects_owner_limit_without_archive_ceiling(monkeypatch, limit):
    live = {"id": "f" * 40, "title": "Open film", "source": "Internet Archive"}
    retained = [{"id": f"{n:040x}", "title": "Open film",
                 "source": "Cached archive", "seeders": None} for n in range(60)]
    monkeypatch.setattr(acquisition, "_archive_search_results", lambda *_: [live])
    monkeypatch.setattr(acquisition, "_archive_texts_search_results", lambda *_: [])
    policy = {**magnet_sources.DEFAULT_POLICY, "webtorrent": False, "result_limit": limit}
    results = acquisition._archive_search_command(
        "launcher", "curl", "Open film", lambda: False, policy=policy,
        cached=lambda text, settings: [dict(live), *retained])
    assert len(results) == limit
    assert results[0] == live
    assert len({row["id"] for row in results}) == limit
    assert results[1:] == retained[:limit - 1]
    assert results.unavailable_sources == ()


@pytest.mark.parametrize("outcome", ["success", "failure", "revoked"])
def test_provider_progress_precedes_slow_source_and_respects_revocation(monkeypatch, outcome):
    from threading import Event

    first = {"id": "a" * 40, "title": "Sintel"}
    duplicate = {**first, "source": "Archive"}
    second = {"id": "b" * 40, "title": "Sintel"}
    published = Event()
    revoked = Event()
    reports = []

    def archive(*_):
        assert published.wait(timeout=3), "fast source was held behind the slow source"
        if outcome == "failure":
            raise acquisition.LinkError(503, "fixture unavailable")
        return [duplicate, second]

    def report(provider, rows):
        reports.append((provider, rows))
        if provider == "webtorrent":
            rows[0]["title"] = "Changed by consumer"
            if outcome == "revoked":
                revoked.set()
            published.set()

    monkeypatch.setattr(acquisition, "_webtorrent_results", lambda *_: [first])
    monkeypatch.setattr(acquisition, "_archive_search_results", archive)
    monkeypatch.setattr(acquisition, "_archive_texts_search_results", lambda *_: [])

    def discover():
        return acquisition._archive_search_command(
            "launcher", "curl", "Sintel", revoked.is_set, on_source=report,
        )

    if outcome == "revoked":
        with pytest.raises(acquisition.LinkError) as error:
            discover()
        assert error.value.status == 403
        assert [provider for provider, _ in reports] == ["webtorrent"]
    elif outcome == "failure":
        rows = discover()
        assert rows == [first]
        assert rows.unavailable_sources == ("archive",)
        assert [provider for provider, _ in reports] == ["webtorrent"]
    else:
        assert discover() == [first, second]
        assert reports[1] == ("archive", [duplicate, second])
        assert [provider for provider, _ in reports] == ["webtorrent", "archive"]
    assert first["title"] == "Sintel"


def test_retained_magnet_rows_are_reported_before_blocked_live_source(monkeypatch):
    from threading import Event

    retained = {"id": "a" * 40, "title": "Sintel", "source": "Retained"}
    live = {"id": "b" * 40, "title": "Sintel", "source": "Archive"}
    live_started = Event()
    release_live = Event()
    reports = []

    def archive(*_):
        live_started.set()
        assert release_live.wait(timeout=3), "fixture did not release live provider"
        return [live]

    def report(source, rows):
        reports.append((source, rows))
        if source == "retained":
            release_live.set()

    monkeypatch.setattr(acquisition, "_webtorrent_results", lambda *_: [])
    monkeypatch.setattr(acquisition, "_archive_search_results", archive)
    results = acquisition._archive_search_command(
        "launcher", "curl", "Sintel", lambda: False,
        policy={**magnet_sources.DEFAULT_POLICY, "webtorrent": False},
        cached=lambda *_: [retained],
        on_source=report,
    )

    assert live_started.is_set()
    assert reports[0] == ("retained", [retained])
    assert [source for source, _ in reports] == ["retained", "archive"]
    assert [row["id"] for row in results] == [live["id"], retained["id"]]


@pytest.mark.parametrize("case", ["complete", "partial", "disabled", "revoked", "unavailable"])
def test_enrolled_indexer_worker_preserves_builtin_priority_and_reports_coverage(monkeypatch, tmp_path, case):
    from torznab_enrollment import Enrollment, Registry
    from torznab_search import ReviewedResult
    from torznab_transport import LocalEndpoint

    reg = Registry(tmp_path / "private" / "endpoints.json")
    endpoint = LocalEndpoint("prowlarr", "7", 9696, "x" * 32)
    reg.replace((Enrollment(endpoint, case != "disabled"),))
    policy = {**magnet_sources.DEFAULT_POLICY, "archive": True, "archive_texts": False,
              "webtorrent": False, "result_limit": 2}
    monkeypatch.setattr(magnet_sources.Policy, "read", lambda self: policy)
    builtin = {"id": "a" * 40, "title": "Open film", "provider": "archive"}
    extra = {"id": "b" * 40, "title": "Open film", "provider": "archive"}
    retained = {**builtin, "source": "Cached archive"}
    calls, reports, observations = [], [], []
    monkeypatch.setattr(acquisition, "_archive_search_results", lambda *_: [builtin])

    def indexers(text, registry, endpoints, catalogue, read_policy, cancelled, deadline):
        calls.append(endpoints)
        assert text == "Open film" and endpoints == (endpoint,)
        assert not cancelled()
        if case == "revoked":
            registry.replace(())
            assert cancelled()
        if case == "unavailable":
            raise OSError("fixture unavailable")
        return ReviewedResult((retained, extra), True, case != "partial")

    monkeypatch.setattr(acquisition.torznab_search, "search_enrolled_catalogues", indexers)
    result = acquisition._archive_search_command(
        "launcher", "curl", "Open film", lambda: False, policy=policy,
        observe=lambda source, rows: observations.append((source, list(rows))),
        on_source=lambda source, rows: reports.append((source, rows)),
        indexer_registry=reg)
    assert result[0] == builtin
    assert observations == [("archive", [builtin])]
    assert result.unavailable_sources == result.partial_sources == ()
    expected = {"complete": "complete", "partial": "incomplete", "disabled": None,
                "revoked": "not_checked", "unavailable": "unavailable"}[case]
    assert result.indexer_coverage == expected
    payload = acquisition.magnet_search_response(result)
    assert payload.get("indexer_coverage") == expected
    assert "x" * 32 not in repr(payload)
    if case in ("complete", "partial"):
        assert result == [builtin, extra]
        assert ("torznab", [retained, extra]) in reports
    else:
        assert result == [builtin]
        assert all(source != "torznab" for source, _ in reports)
    assert calls == ([] if case == "disabled" else [(endpoint,)])
