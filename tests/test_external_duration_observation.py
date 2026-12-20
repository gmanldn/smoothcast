"""Public-ID duration observation regressions without network or GTK."""
from types import SimpleNamespace

from external_duration_observation import Observation, observe_window, refresh_window
from playback_state import ExternalDuration, external_display_duration

VIDEO = "abcdefghijk"
OTHER = "aaaaaaaaaaa"
INFO = {"content_id": VIDEO, "display_name": "YouTube",
        "current_time": 20, "player_state": "PLAYING", "media_session_id": 1}


class Provider:
    def __init__(self):
        self.calls = []

    def youtube_duration(self, identity, cancelled):
        assert not cancelled()
        self.calls.append(identity)
        return 120.0


def test_opt_in_and_exact_identity_required():
    provider, jobs = Provider(), []
    observation = Observation(provider, jobs.append)
    assert observation.observe(INFO, "TV", enabled=False)[0] is None
    for info in ({**INFO, "content_id": "http://192.168.0.2/movie.mkv"},
                 {**INFO, "content_id": "", "stream_type": "LIVE"}, {**INFO, "duration": 90}):
        assert observation.observe(info, "TV", enabled=True)[0] is None
    assert not jobs and not provider.calls
    metadata, generation = observation.observe(INFO, "TV", enabled=True)
    assert metadata is None and len(jobs) == 1
    jobs.pop()()
    metadata, generation = observation.observe(INFO, "TV", enabled=True)
    assert metadata == ExternalDuration(VIDEO, generation, 120.0)
    assert external_display_duration(INFO, metadata, generation=generation) == (120.0, "provider")
    assert not jobs and provider.calls == [VIDEO]


def test_switch_or_revocation_drops_queued_lookup():
    provider, jobs = Provider(), []
    observation = Observation(provider, jobs.append)
    observation.observe(INFO, "TV", enabled=True)
    observation.observe({**INFO, "content_id": OTHER}, "TV", enabled=True)
    assert len(jobs) == 2  # a superseded request must not block the new stream
    jobs.pop(0)()
    assert not provider.calls
    observation.observe({**INFO, "content_id": OTHER}, "TV", enabled=True)
    assert len(jobs) == 1
    observation.observe(INFO, "TV", enabled=False)
    jobs.pop()()
    assert not provider.calls


def test_completion_updates_only_duration_not_elapsed_or_ownership():
    provider, jobs, published = Provider(), [], []
    clock = SimpleNamespace(duration=0.0, value=lambda: 47.0)
    window = SimpleNamespace(
        cfg={"external_duration_lookup": True}, external=True, device_info=INFO,
        _device=lambda: "TV", _external_display_clock=clock,
        _portal=SimpleNamespace(server=SimpleNamespace(link_readiness_provider=provider)),
        _publish_portal_status=lambda: published.append(clock.duration))
    def submit(work, *, done, domain):
        assert domain == "background"
        jobs.append((work, done))
        return True
    assert observe_window(window, INFO, submit=submit)[0] is None
    work, done = jobs.pop()
    done(work())
    assert clock.duration == 120.0 and clock.value() == 47.0
    assert window.external and window._external_duration_label == "2:00 (estimated)"
    assert published == [120.0]
    window.cfg["external_duration_lookup"] = False
    refresh_window(window)
    assert clock.duration == 0.0 and clock.value() == 47.0
    assert window._external_duration_label == "Length unknown"


def test_title_fallback_is_separately_opted_in_and_generation_fenced():
    class TitleProvider(Provider):
        def title_duration(self, query, cancelled):
            assert not cancelled()
            assert query == ("episode", "south park", 2, 16)
            return 22 * 60.0

    info = {"title": "South.Park.S02E16.1080p.mkv", "current_time": 20,
            "media_session_id": 1, "content_type": "video/x-matroska"}
    jobs = []
    observation = Observation(TitleProvider(), jobs.append)
    assert observation.observe(info, "TV", enabled=True)[0] is None
    assert not jobs
    assert observation.observe(info, "TV", enabled=True, title_enabled=True)[0] is None
    jobs.pop()()
    metadata, generation = observation.observe(info, "TV", enabled=True, title_enabled=True)
    assert external_display_duration(info, metadata, generation=generation) == (1320.0, "provider")
    assert external_display_duration({**info, "title": "Other.S02E16.mkv"},
                                     metadata, generation=generation) == (0.0, "unknown")
    assert external_display_duration({**info, "current_time": 1400},
                                     metadata, generation=generation) == (0.0, "unknown")
    assert external_display_duration({**info, "duration": 1250},
                                     metadata, generation=generation) == (1250.0, "receiver")
    assert external_display_duration({**info, "stream_type": "LIVE"},
                                     metadata, generation=generation) == (1320.0, "provider")


def test_youtube_precedes_title_and_local_hints():
    from playback_state import external_title_query
    class Both(Provider):
        def title_duration(self, query, cancelled):
            raise AssertionError("exact YouTube result must win")

    info = {**INFO, "title": "South.Park.S02E16.1080p.mkv",
            "size_bytes": 100000000, "bitrate_bps": 1000000}
    jobs = []
    observation = Observation(Both(), jobs.append)
    observation.observe(info, "TV", enabled=True, title_enabled=True)
    jobs.pop()()
    metadata, generation = observation.observe(info, "TV", enabled=True, title_enabled=True)
    assert external_display_duration(info, metadata, generation=generation) == (120.0, "provider")
    assert external_display_duration(info) == (800.0, "estimate")
    assert external_display_duration({**info, "display_name": "Chrome Mirroring"}) == (0.0, "mirroring")
    assert external_title_query({"title": "/private/Film.2020.mkv"}) is None
    assert external_title_query({"title": "Film.2020.1080p.mkv"}) == ("film", "film", 2020, 0)
    assert external_title_query({"title": "Show.S01E01E02.mkv"}) is None
    assert external_display_duration({"title": "Example (runtime: 22 min)"}) == (1320.0, "estimate")


def test_external_film_release_tag_after_the_year_keeps_its_identity():
    """A bracketed release tag after the year must not hide the film (#4999).

    "Almost Famous (2000) [1080p]" is the same film as "Almost Famous (2000)":
    the tag is quality/source noise. Losing the identity also loses the web Live
    pane's catalogue length and movie artwork, which both need the film/year query.
    """
    from playback_state import external_title_query

    film = ("film", "almost famous", 2000, 0)
    for title in ("Almost Famous (2000) [1080p]", "Almost Famous (2000) (1080p)",
                  "Almost Famous 2000 [1080p] [BluRay]", "Almost.Famous.2000.[1080p].BluRay",
                  "Almost Famous [2000] [1080p]"):
        assert external_title_query({"title": title}) == film
    assert external_title_query({"title": "Heat (1995) [BluRay] [1080p]"}) == ("film", "heat", 1995, 0)
    # An explicit different cut is still a different identity, never this film.
    assert external_title_query({"title": "Almost Famous (2000) [Director's Cut]"}) is None
    # The dotted release form without brackets was never affected.
    assert external_title_query({"title": "Almost.Famous.2000.1080p.BluRay.mkv"}) == film


def test_local_length_hint_is_finite_file_only():
    """Only a file-like static stream's size and bit rate estimate a duration."""
    size, rate = 800_000_000, 4_000_000            # 1600 s at 4 Mbit/s
    file_like = {"stream_type": "BUFFERED", "content_type": "video/mp4",
                 "size_bytes": size, "bitrate_bps": rate}
    assert external_display_duration(file_like) == (1600.0, "estimate")
    # Explicit LIVE is refused even with size and bit rate: never a finite estimate.
    assert external_display_duration({**file_like, "stream_type": "LIVE"}) == (0.0, "live")
    assert external_display_duration({"stream_type": "LIVE", "size_bytes": size,
                                      "bitrate_bps": rate}) == (0.0, "live")
    # An adaptive manifest's byte length is not an aggregate duration.
    for ctype in ("application/vnd.apple.mpegurl", "application/x-mpegurl",
                  "application/dash+xml", "APPLICATION/DASH+XML; charset=utf-8"):
        assert external_display_duration({**file_like, "content_type": ctype}) == (0.0, "unknown")
    # The canonical facts may arrive only inside media_metadata.
    nested = {"stream_type": "BUFFERED",
              "media_metadata": {"size_bytes": size, "bitrate_bps": rate}}
    assert external_display_duration(nested) == (1600.0, "estimate")
    # A top-level value is preferred; a missing or invalid one falls back to the nested copy.
    assert external_display_duration({**nested, "size_bytes": 400_000_000}) == (800.0, "estimate")
    assert external_display_duration({"stream_type": "BUFFERED", "size_bytes": True,
                                      "media_metadata": {"size_bytes": size,
                                                         "bitrate_bps": rate}}) == (1600.0, "estimate")
    # An explicit runtime label still estimates a live stream.
    assert external_display_duration({"title": "Example (runtime: 22 min)",
                                      "stream_type": "LIVE", "size_bytes": size,
                                      "bitrate_bps": rate}) == (1320.0, "estimate")


def test_catalogue_runtime_matches_exact_identity_not_first_result():
    from link_acquisition import _title_duration_result
    calls = []
    def fetch(url):
        calls.append(url)
        if "/search/shows?" in url:
            return [{"show": {"id": 3, "name": "Other Show"}},
                    {"show": {"id": 5, "name": "South Park"}}]
        return {"season": 2, "number": 16, "runtime": 22}

    assert _title_duration_result(("episode", "south park", 2, 16), fetch,
                                  lambda: False) == 1320.0
    assert "/shows/5/episodebynumber?" in calls[1]
    assert _title_duration_result(("episode", "south park", 2, 16),
                                  lambda _: [{"show": {"id": i, "name": "South Park"}}
                                             for i in (1, 2)], lambda: False) is None
    rows = {"results": [{"kind": "feature-movie", "trackName": "Example",
                         "releaseDate": "2000-01-01", "trackTimeMillis": 6000000},
                        {"kind": "feature-movie", "trackName": "Example",
                         "releaseDate": "2020-01-01", "trackTimeMillis": 7200000}]}
    assert _title_duration_result(("film", "example", 2020, 0), lambda _: rows,
                                  lambda: False) == 7200.0


def test_library_rows_match_exact_identity_only():
    from library_runtime import library_duration_from_rows as pick
    film = [{"kind": "video", "title": "Example", "year": 2020, "duration": 7200.0},
            {"kind": "video", "title": "Example", "year": 2000, "duration": 6000.0}]
    assert pick(("film", "example", 2020, 0), film) == 7200.0
    assert pick(("film", "example", 2020, 0), [film[1]]) is None  # wrong year
    assert pick(("film", "example", 2020, 0), film[:1] * 2) == 7200.0  # agreeing copies
    two = [{**film[0], "duration": 7100.0}, film[0]]
    assert pick(("film", "example", 2020, 0), two) is None
    ep = {"kind": "video", "show": "South Park", "season": 2, "episode": 16, "duration": 1300.0}
    assert pick(("episode", "south park", 2, 16), [ep]) == 1300.0
    assert pick(("episode", "south park", 2, 15), [ep]) is None
    for bad in (float("nan"), float("inf"), -1, 10**9, True, None, "9"):
        assert pick(("episode", "south park", 2, 16), [{**ep, "duration": bad}]) is None
    assert pick(("film", "example", 2020, 0), [{**film[0], "kind": "music"}]) is None


def test_library_stage_precedes_network_and_needs_no_consent():
    class Local(Provider):
        def library_duration(self, query, cancelled):
            return 1300.0

        def title_duration(self, query, cancelled):
            raise AssertionError("local match must win and network is not opted in")

    info = {"title": "South.Park.S02E16.1080p.mkv", "current_time": 20, "media_session_id": 1}
    jobs = []
    observation = Observation(Local(), jobs.append)
    observation.observe(info, "TV", enabled=False)
    jobs.pop()()
    metadata, generation = observation.observe(info, "TV", enabled=False)
    assert external_display_duration(info, metadata, generation=generation) == (1300.0, "provider")


def test_window_wires_library_index_without_consent_or_main_thread_work():
    class Indexer:
        calls = []

        def search_rows(self, text, limit=50):
            self.calls.append((text, limit))
            return [{"kind": "video", "show": "South Park", "season": 2, "episode": 16,
                     "duration": 1300.0}]

    info = {"title": "South.Park.S02E16.mkv", "current_time": 20, "media_session_id": 1,
            "player_state": "PLAYING"}
    clock = SimpleNamespace(duration=0.0, value=lambda: 20.0)
    window = SimpleNamespace(cfg={}, external=True, device_info=info, _device=lambda: "TV",
                             _external_display_clock=clock, _library_indexer=Indexer())
    jobs = []
    def submit(work, *, done, domain):
        jobs.append((work, done))
        return True
    assert observe_window(window, info, submit=submit)[0] is None
    assert not Indexer.calls  # nothing synchronous on the caller's thread
    work, done = jobs.pop()
    done(work())
    assert Indexer.calls == [("south park", 50)]
    assert clock.duration == 1300.0
    window._library_indexer = None  # index closed: stage disappears, no crash
    assert observe_window(window, info, submit=submit) == (None, None)


def test_external_duration_defaults_match_web_and_missing_config():
    from config_defaults import DEFAULTS
    from settings_catalog import HOST_CONTROLS

    for key in ("external_duration_lookup", "external_title_duration_lookup"):
        assert DEFAULTS[key] is True
        assert HOST_CONTROLS[key]["default"] is True

    provider, jobs = Provider(), []
    window = SimpleNamespace(
        cfg={}, _device=lambda: "TV",
        _portal=SimpleNamespace(server=SimpleNamespace(link_readiness_provider=provider)))
    def submit(work, *, done, domain):
        jobs.append(work)
        return True

    observe_window(window, INFO, submit=submit)
    assert len(jobs) == 1
    jobs.pop()()
    assert provider.calls == [VIDEO]
    window.cfg["external_duration_lookup"] = False
    observe_window(window, INFO, submit=submit)
    assert not jobs


def test_invalid_provider_duration_falls_through_to_next_stage():
    class Invalid(Provider):
        def youtube_duration(self, identity, cancelled):
            return float("nan")

        def library_duration(self, query, cancelled):
            return 0

        def title_duration(self, query, cancelled):
            assert query == ("episode", "example show", 1, 2)
            return 1200.0

    info = {**INFO, "title": "Example.Show.S01E02.mkv"}
    jobs = []
    observation = Observation(Invalid(), jobs.append)
    observation.observe(info, "TV", enabled=True, title_enabled=True)
    jobs.pop()()
    metadata, generation = observation.observe(info, "TV", enabled=True, title_enabled=True)
    assert external_display_duration(info, metadata, generation=generation) == (1200.0, "provider")


def test_programme_runtime_requires_unique_corroborated_catalogue_evidence():
    from link_acquisition import _title_duration_result
    query = ("programme", "example programme", 0, 0)
    show = {"id": 5, "name": "Example Programme", "runtime": 30, "averageRuntime": 29}
    def resolve(*shows):
        return _title_duration_result(query, lambda _: [{"show": s} for s in shows], lambda: False)
    assert resolve(show) == 1740.0
    assert resolve(show, dict(show, id=6)) is None
    assert resolve(dict(show, averageRuntime=60)) is None
    assert resolve(dict(show, type="News")) is None
    assert resolve(dict(show, name="Other Programme")) is None


def test_programme_lookup_recovers_false_live_without_claiming_ownership():
    class ProgrammeProvider:
        def title_duration(self, query, cancelled):
            assert query == ("programme", "example programme", 0, 0)
            return 1800.0

    info = {"title": "Example Programme", "stream_type": "LIVE", "current_time": 30}
    jobs = []
    obs = Observation(ProgrammeProvider(), jobs.append)
    obs.observe(info, "TV", enabled=True, title_enabled=False)
    assert not jobs
    obs.observe(info, "TV", enabled=True, title_enabled=True)
    jobs.pop()()
    result, generation = obs.observe(info, "TV", enabled=True, title_enabled=True)
    assert external_display_duration(info, result, generation=generation) == (1800.0, "provider")


def test_bare_external_film_title_reaches_feature_movie_catalogue():
    from link_acquisition import _title_duration_result
    from playback_state import external_title_query
    title = {"title": "The Iron Giant"}
    query = external_title_query(title)
    assert query == ("programme", "the iron giant", 0, 0)
    calls = []
    movie = {"kind": "feature-movie", "trackName": "The Iron Giant",
             "releaseDate": "1999-08-06", "trackTimeMillis": 5160000}

    def resolve(*movies):
        def fetch(url):
            calls.append(url)
            if "tvmaze.com" in url:
                return [{"show": {"id": 1, "name": "Unrelated Giant"}}]
            assert "itunes.apple.com" in url
            return {"results": list(movies)}
        return _title_duration_result(query, fetch, lambda: False)

    assert resolve(movie) == 5160.0
    assert len(calls) == 2
    assert resolve(movie, movie) == 5160.0
    assert resolve(movie, dict(movie, releaseDate="2020-01-01")) is None
    assert resolve(movie, dict(movie, trackTimeMillis=5300000)) is None
    assert resolve(dict(movie, trackName="The Iron Giant 2")) is None
    assert resolve(dict(movie, trackTimeMillis=None)) is None

def test_bare_film_duration_survives_unavailable_tv_catalogue():
    from link_acquisition import LinkError, _title_duration_result

    movie = {"kind": "feature-movie", "trackName": "The Iron Giant",
             "releaseDate": "1999-08-06", "trackTimeMillis": 5160000}
    for failure in (None, {"error": "unavailable"}, OSError("offline"),
                    ValueError("invalid JSON"), TimeoutError("timed out"),
                    LinkError(503, "isolated catalogue unavailable")):
        calls = []

        def fetch(url):
            calls.append(url)
            if "tvmaze.com" in url:
                if isinstance(failure, Exception):
                    raise failure
                return failure
            assert "itunes.apple.com" in url
            return {"results": [movie]}

        bare = ("programme", "the iron giant", 0, 0)
        assert _title_duration_result(bare, fetch, lambda: False) == 5160.0
        assert len(calls) == 2
        calls.clear()
        episode = ("episode", "the iron giant", 1, 2)
        assert _title_duration_result(episode, fetch, lambda: False) is None
        assert len(calls) == 1
        calls.clear()
        assert _title_duration_result(bare, fetch, lambda: bool(calls)) is None
        assert len(calls) == 1


def test_deadpool_duration_retries_when_provider_qualification_arrives_late():
    # Deliberately fake catalogue response, not a claimed real movie runtime.
    info = {"title": "Deadpool (2016)", "current_time": 20, "media_session_id": 1,
            "stream_type": "LIVE", "player_state": "PLAYING"}
    now, jobs, calls = [100.0], [], []
    class Catalogue:
        ready = False
        def title_duration(self, query, cancelled):
            assert query == ("film", "deadpool", 2016, 0) and not cancelled()
            calls.append(query)
            return 6480.0 if self.ready else None
    provider = Catalogue()
    obs = Observation(provider, jobs.append, clock=lambda: now[0])
    obs.observe(info, "TV", enabled=True, title_enabled=True)
    jobs.pop()()
    provider.ready = True
    now[0] += 1.9
    assert obs.observe(info, "TV", enabled=True, title_enabled=True)[0] is None
    assert not jobs
    now[0] += 0.2
    obs.observe(info, "TV", enabled=True, title_enabled=True)
    assert len(jobs) == 1
    jobs.pop()()
    result, generation = obs.observe(info, "TV", enabled=True, title_enabled=True)
    assert external_display_duration(info, result, generation=generation) == (6480.0, "provider")
    assert external_display_duration({**info, "duration": 6500}, result, generation=generation) == (6500.0, "receiver")
    assert len(calls) == 2 and not jobs


def test_new_stream_resolves_before_old_provider_returns():
    jobs = []
    class SwitchingProvider:
        def youtube_duration(self, identity, cancelled):
            if identity == VIDEO:
                assert not cancelled()
                assert obs.observe({**INFO, "content_id": OTHER}, "TV", enabled=True)[0] is None
                assert cancelled()
                assert len(jobs) == 1
                jobs.pop()()  # complete the new stream while old I/O is still running
                result, generation = obs.observe(
                    {**INFO, "content_id": OTHER}, "TV", enabled=True)
                assert result == ExternalDuration(OTHER, generation, 240.0)
                return 120.0
            assert identity == OTHER and not cancelled()
            return 240.0

    obs = Observation(SwitchingProvider(), jobs.append)
    obs.observe(INFO, "TV", enabled=True)
    jobs.pop()()
    result, generation = obs.observe({**INFO, "content_id": OTHER}, "TV", enabled=True)
    assert result == ExternalDuration(OTHER, generation, 240.0)
    assert not jobs


def test_rapid_stream_switches_remain_bounded_and_retry_latest():
    provider, jobs = Provider(), []
    obs = Observation(provider, jobs.append)
    last = {**INFO, "content_id": "bbbbbbbbbbb"}
    obs.observe(INFO, "TV", enabled=True)
    obs.observe({**INFO, "content_id": OTHER}, "TV", enabled=True)
    obs.observe(last, "TV", enabled=True)
    assert len(jobs) == 2
    jobs.pop(0)()
    assert not provider.calls
    obs.observe(last, "TV", enabled=True)
    assert len(jobs) == 2
    jobs.pop(0)()
    jobs.pop()()
    result, generation = obs.observe(last, "TV", enabled=True)
    assert result == ExternalDuration("bbbbbbbbbbb", generation, 120.0)
    assert provider.calls == ["bbbbbbbbbbb"] and not jobs


def test_tv_episode_identity_handles_receiver_metadata_and_release_formats():
    from playback_state import external_title_query
    from media_knowledge import identity_key

    query = ("episode", "example show", 2, 3)
    for title in ("Example.Show.S02E03.1080p.mkv", "Example_Show_S02E03_WEB.mkv",
                  "Example Show 2x3", "Example Show Season 2 Episode 3"):
        assert external_title_query({"title": title}) == query
    meta = {"seriesTitle": "Example Show", "seasonNumber": "02", "episodeNumber": "03"}
    assert external_title_query({"media_metadata": meta}) == query
    assert external_title_query({"title": "An Episode Title", "media_metadata": meta}) == query
    qualified = ("episode", "example show (2021)", 2, 3)
    assert external_title_query({"title": "Example.Show.2021.S02E03.mkv",
                                 "media_metadata": meta}) == qualified
    assert identity_key(query=qualified) != identity_key(query=query)
    assert external_title_query({"title": "Example Show S02E04", "media_metadata": meta}) is None
    for title in ("Example Show S02E03E04", "Example Show S02E03-E04",
                  "Example Show 2x3-2x4", "Example Show Season 2 Episode 3 & 4"):
        assert external_title_query({"title": title, "media_metadata": meta}) is None
    assert external_title_query({"media_metadata": {**meta, "seasonNumber": True}}) is None
    assert external_title_query({"media_metadata": {**meta, "seriesTitle": "/private/show"}}) is None


def test_tv_runtime_selects_exact_remake_and_episode_not_series_average():
    from link_acquisition import _title_duration_result

    rows = [{"show": {"id": 1, "name": "Example Show", "premiered": "2001-01-01", "runtime": 22}},
            {"show": {"id": 2, "name": "Example Show", "premiered": "2021-01-01", "runtime": 45}}]
    calls = []
    def fetch(url):
        calls.append(url)
        if "/search/shows?" in url:
            assert "q=example+show" in url
            return rows
        assert "/shows/2/episodebynumber?" in url
        return {"season": 2, "number": 3, "runtime": 57}

    query = ("episode", "example show (2021)", 2, 3)
    assert _title_duration_result(query, fetch, lambda: False) == 3420
    assert len(calls) == 2
    calls.clear()
    assert _title_duration_result(("episode", "example show", 2, 3), fetch, lambda: False) is None
    assert len(calls) == 1
    assert _title_duration_result(("episode", "example show (2020)", 2, 3), fetch, lambda: False) is None

    def wrong_episode(url):
        return rows if "/search/shows?" in url else {"season": 2, "number": 4, "runtime": 57}
    assert _title_duration_result(query, wrong_episode, lambda: False) is None
    def missing_runtime(url):
        return rows if "/search/shows?" in url else {"season": 2, "number": 3, "runtime": None}
    assert _title_duration_result(query, missing_runtime, lambda: False) is None


def test_catalogue_identity_survives_generic_receiver_title_and_release_noise():
    from playback_state import external_title_query
    for title, expected in (
        ("2001.A.Space.Odyssey.1968.1080p.mkv", ("film", "2001 a space odyssey", 1968, 0)),
        ("2001 A Space Odyssey", ("programme", "2001 a space odyssey", 0, 0)),
        ("The.Iron.Giant.1080p.WEB-DL.x264.mkv", ("programme", "the iron giant", 0, 0)),
        ("Heat (1995)", ("film", "heat", 1995, 0)),
    ):
        assert external_title_query({"title": "Default Media Receiver",
                                     "display_name": "Default Media Receiver",
                                     "media_metadata": {"title": title}}) == expected
    assert external_title_query({"title": "Netflix", "display_name": "Netflix"}) is None
    assert external_title_query({"title": "Heat (1995)", "display_name": "Netflix",
                                 "media_metadata": {"title": "Netflix"}}) == ("film", "heat", 1995, 0)
    for title in ("/private/Film.2020.mkv", "https://example.com/film",
                  "Film.2020.Extended.Cut.mkv", "Show.S01E01E02.mkv"):
        assert external_title_query({"title": title}) is None


def test_sender_status_titles_and_runtime_identity():
    from playback_state import external_title_query, _external_title

    for app in ("Chrome Mirroring", "Default Media Receiver"):
        for prefix in ("Casting:", "Casting tab:", "Now playing:"):
            info = {"display_name": app, "title": app,
                    "status_text": prefix + " Example: The Film (2020)"}
            assert _external_title(info) == "Example: The Film (2020)"
            assert external_title_query(info) == ("film", "example the film", 2020, 0)
            assert external_title_query({**info, "media_metadata": {"title": "Other (2021)"}}) == (
                "film", "other", 2021, 0)
        for status in ("Casting tab", "Casting: Chrome tab casting", "Now playing: https://private.example",
                       "Casting: file:secret", "Casting: data:secret"):
            info = {"display_name": app, "title": app, "status_text": status}
            assert external_title_query(info) is None
    assert external_title_query({"title": "Show: Discovery S02E03"}) == (
        "episode", "show discovery", 2, 3)


def test_almost_famous_reference_estimate_is_immediate_and_never_overrides_stream():
    from playback_state import external_title_identity, external_mirror_catalogue_duration
    from external_duration_observation import label
    for title in ("Almost Famous", "Almost Famous (2000) [1080p]",
                  "Almost.Famous.2000.1080p.BluRay.mkv"):
        info = {"title": title, "stream_type": "BUFFERED", "current_time": 60}
        total, provenance = external_display_duration(info)
        assert (total, provenance) == (7320, "estimate")
        assert "estimated" in label(info, total, provenance)
        assert external_display_duration({**info, "duration": 9720}) == (9720, "receiver")
        metadata = ExternalDuration(external_title_identity(info), 1, 9720)
        assert external_display_duration(info, metadata, generation=1) == (9720, "provider")
        assert external_display_duration({**info, "current_time": 8000}) == (0, "unknown")
        mirror = {**info, "display_name": "Chrome Mirroring"}
        assert external_display_duration(mirror) == (0, "mirroring")
        assert external_mirror_catalogue_duration(mirror, None, None) == 7320
    for title in ("Almost Famous (2000) [Bootleg Cut]", "Almost Famous (2000) [Extended]",
                  "Almost Famous (2000) [Bootleg]", "Almost Famous (2024)", "Almost Famous S01E01"):
        assert external_display_duration({"title": title, "stream_type": "BUFFERED"}) == (0, "unknown"), title
    # A known film work may arrive over a LIVE-marked transport. A catalogue
    # estimate must not be confused with the receiver's actual duration.
    assert external_display_duration({"title": "Almost Famous", "stream_type": "LIVE"}) == (7320, "estimate")
    assert external_display_duration({"title": "Unknown live", "stream_type": "LIVE"}) == (0, "live")
    assert external_display_duration({"title": "Almost Famous", "stream_type": "LIVE",
                                      "display_name": "YouTube", "content_id": VIDEO}) == (0, "unknown")


def test_darling_title_quality_tags_preserve_catalogue_identity():
    from playback_state import external_title_query

    for title in ("Darling", "Darling [1080p]", "Darling (BluRay) [x264]",
                  "Darling.[2160p].WEB-DL.mkv"):
        assert external_title_query({"title": title}) == ("programme", "darling", 0, 0), title
    assert external_title_query({"title": "Darling [1080p]", "media_metadata": {
        "metadataType": 1, "releaseDate": "1965-01-01"}}) == ("film", "darling", 1965, 0)
    assert external_title_query({"title": "Darling [Extended] [1080p]"}) is None
    assert external_title_query({"title": "Darling (Another Title)"}) != ("programme", "darling", 0, 0)


def test_bare_title_parser_is_total_and_preserves_malformed_or_unknown_tags():
    from playback_state import external_title_query

    for title in ("Darling", "Darling [1080p]", "Darling (BluRay) [x264]",
                  "Darling.[2160p].WEB-DL.mkv"):
        assert external_title_query({"title": title}) == ("programme", "darling", 0, 0)
    for title in ("Darling [1080p)", "Darling (1080p]", "Darling [Unknown Tag]"):
        assert external_title_query({"title": title}) != ("programme", "darling", 0, 0)
    assert external_title_query({"title": "Never Gonna Give You Up"}) == (
        "programme", "never gonna give you up", 0, 0)
    assert external_title_query({"title": "Darling.1965.1080p.BluRay.x264.YIFY.mp4"}) == (
        "film", "darling", 1965, 0)


def test_receiver_application_session_fences_queued_duration_result():
    provider, jobs = Provider(), []
    observation = Observation(provider, jobs.append)
    first = {**INFO, "receiver_session_id": "app-a"}
    second = {**INFO, "receiver_session_id": "app-b"}
    _, old = observation.observe(first, "TV", enabled=True)
    _, new = observation.observe(second, "TV", enabled=True)
    assert new != old and len(jobs) == 2
    jobs.pop(0)()
    assert not provider.calls
    jobs.pop(0)()
    result, generation = observation.observe(second, "TV", enabled=True)
    assert result == ExternalDuration(VIDEO, generation, 120.0)
    assert provider.calls == [VIDEO]
