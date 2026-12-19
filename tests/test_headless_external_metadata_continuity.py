"""External title and runtime harvesting must survive sparse status and restart."""
from media_knowledge import MediaKnowledge
from headless_external import ExternalPlayback


SAMPLE = {"player_state": "PLAYING", "app_id": "A123",
          "display_name": "Default Media Receiver", "media_session_id": 17,
          "content_id": "opaque-source-1", "current_time": 20.0,
          "stream_type": "BUFFERED", "content_type": "video/mp4",
          "title": "e4a1f8c0980a4c72ad113b95d39f990f",
          "media_metadata": {"title": "Example Film (2020)"}}
QUERY = ("film", "example film", 2020, 0)


class Provider:
    def __init__(self):
        self.calls = []

    def title_duration(self, query, cancelled):
        assert not cancelled()
        self.calls.append(query)
        return 5400.0


def _model(path, provider):
    jobs, updates = [], []
    def submit(work, *, done):
        jobs.append((work, done))
        return True
    model = ExternalPlayback(provider=lambda: provider, submit=submit,
                             on_change=lambda: updates.append(1))
    model.duration_cache = MediaKnowledge(path)
    return model, jobs, updates


def _drain(jobs):
    while jobs:
        work, done = jobs.pop(0)
        work()
        done()


def _sparse(**changes):
    return {**{k: v for k, v in SAMPLE.items() if k != "media_metadata"},
            "current_time": 27.0, **changes}


def test_metadata_survives_sparse_samples_and_database_restart(tmp_path):
    path = tmp_path / "metadata.sqlite3"
    provider = Provider()
    model, jobs, updates = _model(path, provider)
    model.observe("tv", SAMPLE, ours=False)
    assert model.snapshot()["title"] == "Example Film (2020)"
    # Sparse samples arrive before the catalogue request has even finished.
    model.observe("tv", _sparse(), ours=False)
    assert model.snapshot()["title"] == "Example Film (2020)"
    _drain(jobs)
    assert provider.calls == [QUERY]
    snap = model.snapshot()
    assert snap["duration"] == 5400.0 and snap["duration_provenance"] == "provider"
    assert snap["position"] >= 27 and not snap["can_seek"]
    assert updates
    model.observe("tv", _sparse(current_time=34), ours=False)
    assert model.snapshot()["duration"] == 5400.0
    _drain(jobs)
    assert provider.calls == [QUERY]
    assert MediaKnowledge(path).title_duration(QUERY) == 5400.0
    # A fresh model and fresh SQLite connection need no catalogue call.
    second = Provider()
    restarted, jobs, _ = _model(path, second)
    restarted.observe("tv", SAMPLE, ours=False)
    _drain(jobs)
    assert restarted.snapshot()["duration"] == 5400.0
    assert second.calls == []


def test_sparse_status_never_inherits_identity_across_session_or_receiver(tmp_path):
    for receiver, changes in (("other-tv", {}), ("tv", {"media_session_id": 18}),
                              ("tv", {"content_id": "new-source"}),
                              ("tv", {"app_id": "B456"}),
                              ("tv", {"media_session_id": None}),
                              ("tv", {"display_name": "Chrome Mirroring"})):
        model, jobs, _ = _model(tmp_path / "metadata.sqlite3", Provider())
        model.observe("tv", SAMPLE, ours=False)
        model.observe(receiver, _sparse(**changes), ours=False)
        assert model.snapshot()["title"] != "Example Film (2020)"
        _drain(jobs)
        assert model.snapshot()["duration"] is None


def test_same_session_explicit_new_title_supersedes_old_lookup(tmp_path):
    model, jobs, _ = _model(tmp_path / "metadata.sqlite3", Provider())
    model.observe("tv", SAMPLE, ours=False)
    model.observe("tv", _sparse(media_metadata={"title": "Other Film (2021)"}), ours=False)
    assert model.snapshot()["title"] == "Other Film (2021)"
    _drain(jobs)
    assert model.snapshot()["title"] == "Other Film (2021)"


def test_sparse_sample_does_not_retain_reported_seek_authority(tmp_path):
    model, jobs, _ = _model(tmp_path / "metadata.sqlite3", Provider())
    model.observe("tv", {**SAMPLE, "duration": 5400.0, "supported_media_commands": 3}, ours=False)
    assert model.snapshot()["duration_provenance"] == "receiver"
    model.observe("tv", _sparse(), ours=False)
    assert model.snapshot()["title"] == "Example Film (2020)"
    assert not model.snapshot()["can_seek"]
    _drain(jobs)
    assert not model.snapshot()["can_seek"]


def test_retained_length_is_display_only_until_receiver_reports_length_again(tmp_path):
    model, jobs, _ = _model(tmp_path / "metadata.sqlite3", Provider())
    model.observe("tv", {**SAMPLE, "duration": 5400.0, "supported_media_commands": 3}, ours=False)
    assert model.snapshot()["can_seek"]
    model.observe("tv", _sparse(supported_media_commands=3), ours=False)
    assert model.snapshot()["duration"] == 5400.0
    assert model.snapshot()["duration_provenance"] == "receiver"
    assert not model.snapshot()["can_seek"]
    _drain(jobs)
    assert not model.snapshot()["can_seek"]
    model.observe("tv", _sparse(duration=5400.0, supported_media_commands=3), ours=False)
    assert model.snapshot()["can_seek"]
    model.observe("other-tv", _sparse(supported_media_commands=3), ours=False)
    assert not model.snapshot()["can_seek"]


# Exact owner screenshot, 2.6.788 (#4868). Duration is deliberately synthetic.
REGRESSION_FILENAME = "Around.The.World.In.80.Days.1956.1080p.BluRay.x264.AAC5.1-[YTS.MX].mp4"
REGRESSION_QUERY = ("film", "around the world in 80 days", 1956, 0)
REGRESSION_RUNTIME = 10800.0
REGRESSION_SAMPLE = {
    **SAMPLE, "title": REGRESSION_FILENAME,
    "media_metadata": {"title": REGRESSION_FILENAME},
    "current_time": 4383.0,
}


def test_external_numbered_film_resolves_length_and_reuses_durable_cache(tmp_path):
    from playback_state import external_title_query

    class Catalogue:
        def __init__(self):
            self.calls = []

        def title_duration(self, query, cancelled):
            assert not cancelled()
            self.calls.append(query)
            assert query == REGRESSION_QUERY
            from link_acquisition import _title_duration_result

            def fetch(url):
                assert url.startswith("https://itunes.apple.com/search?")
                return {"results": [
                    {"kind": "feature-movie", "trackName": "Around the World in 80 Days",
                     "releaseDate": "2004-06-16", "trackTimeMillis": 7200000},
                    {"kind": "feature-movie", "trackName": "Around the World in 80 Days",
                     "releaseDate": "1956-10-17", "trackTimeMillis": REGRESSION_RUNTIME * 1000},
                ]}

            return _title_duration_result(query, fetch, cancelled)

    assert external_title_query(REGRESSION_SAMPLE) == REGRESSION_QUERY
    path = tmp_path / "owner-regression.sqlite3"
    provider = Catalogue()
    model, jobs, updates = _model(path, provider)
    model.observe("tv", REGRESSION_SAMPLE, ours=False)
    assert model.snapshot()["duration"] is None
    assert not model.snapshot()["can_seek"]
    _drain(jobs)
    assert provider.calls == [REGRESSION_QUERY]
    snap = model.snapshot()
    assert snap["duration"] == REGRESSION_RUNTIME
    assert snap["duration_label"] == "3:00:00 (estimated)"
    assert snap["duration_provenance"] == "provider"
    assert snap["position"] >= 4383 and not snap["can_seek"] and updates
    assert MediaKnowledge(path).title_duration(REGRESSION_QUERY) == REGRESSION_RUNTIME

    # Fresh runtime and cache connection, no network provider or opt-in.
    restarted, jobs, _ = _model(path, None)
    restarted.cfg = lambda: {"external_duration_lookup": False,
                             "external_title_duration_lookup": False}
    restarted.observe("tv", REGRESSION_SAMPLE, ours=False)
    _drain(jobs)
    assert restarted.snapshot()["duration"] == REGRESSION_RUNTIME
    restarted.observe("tv", {**REGRESSION_SAMPLE, "current_time": 4390}, ours=False)
    assert restarted.snapshot()["duration"] == REGRESSION_RUNTIME
    assert restarted.snapshot()["position"] >= 4390
    assert not restarted.snapshot()["can_seek"]
    # A different year must not inherit this cached edition.
    other = REGRESSION_FILENAME.replace("1956", "2004")
    restarted.observe("tv", {**REGRESSION_SAMPLE, "title": other,
                             "media_metadata": {"title": other},
                             "media_session_id": 18, "content_id": "other-film"}, ours=False)
    _drain(jobs)
    assert restarted.snapshot()["duration"] is None


def test_title_lookup_without_provider_cache_or_index_respects_consent(monkeypatch):
    import link_acquisition

    calls, jobs = [], []
    def lookup(query, cancelled, **kwargs):
        assert not cancelled()
        calls.append(query)
        return REGRESSION_RUNTIME
    monkeypatch.setattr(link_acquisition, "catalogue_title_duration", lookup)

    def submit(work, *, done):
        jobs.append((work, done))
        return True

    config = {"external_title_duration_lookup": False, "external_duration_lookup": False}
    model = ExternalPlayback(cfg=lambda: config, submit=submit)
    assert model.duration_cache is None
    model.observe("tv", REGRESSION_SAMPLE, ours=False)
    assert model.snapshot()["duration"] is None and not jobs and not calls
    config["external_title_duration_lookup"] = True
    model.observe("tv", REGRESSION_SAMPLE, ours=False)
    _drain(jobs)
    assert calls == [REGRESSION_QUERY]
    assert model.snapshot()["duration"] == REGRESSION_RUNTIME
    assert model.snapshot()["duration_provenance"] == "provider"
    assert not model.snapshot()["can_seek"]
