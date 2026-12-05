"""Stage ordering, failure isolation and window glue of external_duration_observation (#3073)."""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import external_duration_observation as edo
from external_duration_observation import Observation
from playback_state import ExternalDuration

VIDEO = "abcdefghijk"
YT = {"content_id": VIDEO, "display_name": "YouTube", "current_time": 5, "media_session_id": 3}
FILM = {"title": "Alien (1979)", "display_name": "TV", "current_time": 5}
FILM_QUERY = ("film", "alien", 1979, 0)


class Stages:
    """Provider recording the order of stages; each stage returns/raises as scripted."""

    def __init__(self, yt=None, lib=None, title=None, with_lib=True, with_title=True):
        self.log, self._yt, self._lib, self._title = [], yt, lib, title
        if with_lib:
            self.library_duration = self._library
        if with_title:
            self.title_duration = self._title_stage

    def youtube_duration(self, ident, cancelled):
        self.log.append("yt")
        return self._run(self._yt)

    def _library(self, query, cancelled):
        self.log.append("lib")
        return self._run(self._lib)

    def _title_stage(self, query, cancelled):
        self.log.append("title")
        return self._run(self._title)

    @staticmethod
    def _run(value):
        if isinstance(value, BaseException):
            raise value
        return value


def primed(provider, info, **kw):
    """An Observation whose current key is set for info; returns (obs, identity, generation)."""
    obs = Observation(provider, lambda fn: None)
    obs.observe(info, "TV", request=False, **kw)
    return obs, obs._key[1], obs.generation


def test_lookup_ignores_stale_generation_and_missing_key():
    obs, ident, gen = primed(Stages(yt=60.0), YT, enabled=True)
    assert obs._lookup(ident, gen - 1) is None
    obs.reset()
    assert obs._lookup(ident, obs.generation) is None
    assert obs.provider.log == []


@pytest.mark.parametrize("fail", [OSError("x"), ValueError("x"), TimeoutError("x")])
def test_youtube_failure_falls_through_to_next_stage(fail):
    provider = Stages(yt=fail, lib=300.0)
    obs, ident, gen = primed(provider, {**YT, "title": "Alien (1979)"}, enabled=True)
    assert obs._lookup(ident, gen) == ExternalDuration(ident, gen, 300.0)
    assert provider.log == ["yt", "lib"]


@pytest.mark.parametrize("fail", [RuntimeError("x"), KeyError("x"), ConnectionError("x")])
def test_unexpected_provider_failures_still_reach_the_next_stage(fail):
    """Only a valid duration stops the fallback chain; any provider error is a miss."""
    provider = Stages(yt=fail, lib=300.0)
    obs, ident, gen = primed(provider, {**YT, "title": "Alien (1979)"}, enabled=True)
    assert obs._lookup(ident, gen) == ExternalDuration(ident, gen, 300.0)
    assert provider.log == ["yt", "lib"]


def test_a_broken_metadata_cache_is_a_miss_not_a_skipped_provider():
    class BrokenCache:
        def __getattr__(self, _name):
            def fail(*_args):
                raise RuntimeError("cache unavailable")
            return fail

    provider = Stages(yt=42.0)
    obs = Observation(provider, lambda fn: None, knowledge=BrokenCache())
    obs.observe(YT, "TV", enabled=True, request=False)
    assert obs._lookup(obs._key[1], obs.generation) == ExternalDuration(obs._key[1], obs.generation, 42.0)


def test_youtube_hit_skips_later_stages():
    provider = Stages(yt=42.0, lib=1.0, title=2.0)
    obs, ident, gen = primed(provider, {**YT, "title": "Alien (1979)"}, enabled=True, title_enabled=True)
    assert obs._lookup(ident, gen).seconds == 42.0 and provider.log == ["yt"]


@pytest.mark.parametrize("fail", [OSError("x"), ValueError("x"), TimeoutError("x")])
def test_library_failure_falls_to_network_only_when_opted_in(fail):
    provider = Stages(lib=fail, title=777.0)
    obs, ident, gen = primed(provider, FILM, enabled=False, title_enabled=True)
    assert obs._lookup(ident, gen).seconds == 777.0 and provider.log == ["lib", "title"]
    # without title opt-in the network stage never runs
    provider = Stages(lib=fail, title=777.0)
    obs, ident, gen = primed(provider, FILM, enabled=False)
    assert obs._lookup(ident, gen) is None and provider.log == ["lib"]


def test_title_stage_requires_callable_and_positive_result():
    provider = Stages(with_lib=False, with_title=False)
    provider.title_duration = "not callable"
    obs, ident, gen = primed(provider, FILM, enabled=False, title_enabled=True)
    assert obs._lookup(ident, gen) is None
    provider = Stages(title=None, with_lib=False)
    obs, ident, gen = primed(provider, FILM, enabled=False, title_enabled=True)
    assert obs._lookup(ident, gen) is None and provider.log == ["title"]


def test_cancellation_mid_lookup_discards_result():
    obs, ident, gen = primed(None, YT, enabled=True)

    class Racing:
        def youtube_duration(self, _ident, cancelled):
            obs.reset()                       # receiver moved on while we were fetching
            assert cancelled()
            return 99.0
    obs.provider = Racing()
    assert obs._lookup(ident, gen) is None


def test_observe_keying_reset_and_request_flag():
    jobs = []
    obs = Observation(Stages(yt=10.0), jobs.append)
    obs.reset()                               # nothing observed: generation unchanged
    assert obs.generation == 0
    assert obs.observe(YT, "TV", enabled=True, request=False) == (None, 1) and not jobs
    assert obs.observe(YT, "TV", enabled=True, request=False)[1] == 1       # same key
    assert obs.observe(YT, "Other TV", enabled=True, request=False)[1] == 2  # receiver change
    obs.observe({**YT, "media_session_id": 9}, "Other TV", enabled=True, request=False)
    assert obs.generation == 3
    obs.observe("not a dict", "TV", enabled=True, request=False)
    assert obs.generation == 4 and obs._key is None
    obs.reset()
    assert obs.generation == 4                # already cleared
    obs.observe(YT, "TV", enabled=True)       # request=True schedules exactly one job
    assert len(jobs) == 1


LIVE_STREAM = {"content_id": "https://r3.googlevideo.com/a", "display_name": "TV",
               "title": "Live news", "current_time": 5, "stream_type": "LIVE"}


@pytest.mark.parametrize("info", [LIVE_STREAM, {**YT, "duration": 120}], ids=["live", "receiver"])
def test_live_or_receiver_reported_never_requests(info):
    jobs = []
    obs = Observation(Stages(yt=10.0, lib=10.0, title=10.0), jobs.append)
    assert obs.observe(info, "TV", enabled=True, title_enabled=True)[0] is None and not jobs


def test_false_live_hint_on_an_exact_youtube_id_still_resolves_once():
    # Receivers report LIVE for finite programmes (#2071, PR #3246); an exact identity resolves.
    jobs = []
    obs = Observation(Stages(yt=10.0), jobs.append)
    assert obs.observe({**YT, "stream_type": "LIVE"}, "TV", enabled=True)[0] is None
    assert len(jobs) == 1


def test_local_library_enables_title_identity_without_consent_flags():
    jobs = []
    obs = Observation(Stages(lib=1.0), jobs.append)
    obs.observe(FILM, "TV", enabled=False)
    assert len(jobs) == 1 and obs._key[3] == FILM_QUERY and obs._key[4] is None
    jobs.pop()()
    metadata, _ = obs.observe(FILM, "TV", enabled=False, request=False)
    assert metadata.seconds == 1.0


@pytest.mark.parametrize("provenance,total,text", [
    ("live", 100, "Live"), ("receiver", 0, "Length unknown"), ("unknown", -1, "Length unknown"),
    ("provider", 125, "2:05 (estimated)"), ("estimate", 3725, "1:02:05 (estimated)"),
    ("receiver", 59, "0:59")])
def test_label(provenance, total, text):
    assert edo.label({}, total, provenance) == text


# -- window glue ---------------------------------------------------------------

def make_window(cfg=None, base=None, indexer=None, **kw):
    pub = []
    window = SimpleNamespace(
        cfg=cfg or {}, _device=lambda: "TV", external=True, device_info=dict(YT),
        _portal=SimpleNamespace(server=SimpleNamespace(link_readiness_provider=base)),
        _library_indexer=indexer, _publish_portal_status=lambda: pub.append(1), published=pub,
        np_meta=SimpleNamespace(set_text=lambda t: pub.append(t)),
        _external_display_clock=SimpleNamespace(duration=0.0, value=lambda: 1.0), _closing=False)
    window.__dict__.update(kw)
    return window


def test_reset_window_clears_label_and_observer():
    w = SimpleNamespace(_external_duration_label="x")
    edo.reset_window(w)                       # no observer: just clears the label
    assert w._external_duration_label is None
    obs = Observation(Stages(), lambda fn: None)
    obs.observe(YT, "TV", enabled=True, request=False)
    w._external_duration_observation = obs
    edo.reset_window(w)
    assert obs._key is None


def test_base_provider_tolerates_missing_portal():
    assert edo._base_provider(SimpleNamespace()) is None
    assert edo._base_provider(SimpleNamespace(_portal=SimpleNamespace())) is None


def test_observe_window_without_any_capability_resets():
    w = make_window(cfg={edo.LOOKUP_KEY: True}, base=object())   # opted in but no youtube_duration
    w._external_duration_label = "stale"
    assert edo.observe_window(w, YT, submit=lambda *a, **k: None) == (None, None)
    assert w._external_duration_label is None
    # capable but both switches turned off (both default on since #2071)
    w = make_window(cfg={edo.LOOKUP_KEY: False, edo.TITLE_LOOKUP_KEY: False}, base=Stages(yt=1.0))
    assert edo.observe_window(w, YT, submit=lambda *a, **k: None) == (None, None)


def test_observe_window_lookups_default_on_when_unset():
    """#2071: an unset config uses DEFAULTS, so a capable provider is observed."""
    w = make_window(cfg={}, base=Stages(yt=1.0))
    metadata, generation = edo.observe_window(w, YT, submit=lambda *a, **k: True)
    assert metadata is None and generation is not None


def test_observe_window_builds_wrapper_once_and_submits_background_work():
    base = Stages(yt=88.0, with_lib=False, with_title=False)
    submitted = []

    def submit(work, done, domain):
        submitted.append((work, done, domain))
        return True
    w = make_window(cfg={edo.LOOKUP_KEY: True}, base=base)
    metadata, gen = edo.observe_window(w, YT, submit=submit)
    assert metadata is None and gen == 1
    observer, wrapper = w._external_duration_observation, w._external_duration_provider
    edo.observe_window(w, YT, submit=submit)
    assert w._external_duration_observation is observer and w._external_duration_provider is wrapper
    work, done, domain = submitted[0]
    assert domain == "background" and len(submitted) == 1
    work()
    done(None)                                 # completion triggers refresh_window
    assert w._external_duration_label == "1:28 (estimated)"
    assert w._external_display_clock.duration == 88.0 and w.published
    # a new base provider replaces the wrapper and observer
    w._portal.server.link_readiness_provider = Stages(yt=5.0, with_lib=False, with_title=False)
    edo.observe_window(w, YT, submit=submit)
    assert w._external_duration_provider is not wrapper
    assert w._external_duration_observation is not observer


def test_observe_window_local_indexer_alone_enables_observation():
    indexer = SimpleNamespace(search_rows=lambda name, n: [
        {"kind": "video", "title": "Alien", "year": 1979, "duration": 7000}])
    # network stages off explicitly: they default on since #2071
    w = make_window(cfg={edo.LOOKUP_KEY: False, edo.TITLE_LOOKUP_KEY: False},
                    base=None, indexer=indexer, device_info=dict(FILM))
    jobs = []
    edo.observe_window(w, FILM, submit=lambda work, done, domain: jobs.append(work))
    jobs.pop()()
    metadata, _ = w._external_duration_observation.observe(FILM, "TV", enabled=False, request=False)
    assert metadata.seconds == 7000.0


def _wired_window(position, total_seconds=100.0):
    base = Stages(yt=total_seconds, with_lib=False, with_title=False)
    w = make_window(cfg={edo.LOOKUP_KEY: True}, base=base)
    w._external_display_clock = SimpleNamespace(duration=0.0, value=lambda: position)
    jobs = []
    edo.observe_window(w, YT, submit=lambda work, done, domain: jobs.append(work))
    jobs.pop()()
    return w


def test_refresh_window_guards():
    w = _wired_window(1.0)
    edo.refresh_window(w)
    assert w._external_display_clock.duration == 100.0
    for attr, value in (("_closing", True), ("external", False)):
        w2 = _wired_window(1.0)
        setattr(w2, attr, value)
        edo.refresh_window(w2)
        assert w2._external_display_clock.duration == 0.0
    w3 = _wired_window(1.0)
    w3._external_display_clock = None
    edo.refresh_window(w3)                    # no clock: nothing to update
    w4 = _wired_window(1.0)
    w4._portal.server.link_readiness_provider = object()   # base changed under the observer
    edo.refresh_window(w4)
    assert w4._external_display_clock.duration == 0.0
    edo.refresh_window(SimpleNamespace(external=True))     # never observed


def test_refresh_window_ignores_length_shorter_than_playhead():
    w = _wired_window(500.0, total_seconds=100.0)         # estimate 100s but playhead at 500s
    edo.refresh_window(w)
    assert w._external_display_clock.duration == 0.0 and not hasattr(w, "_external_duration_label")


def test_refresh_window_without_np_meta_or_publish():
    w = _wired_window(1.0)
    del w.np_meta
    w._publish_portal_status = None
    edo.refresh_window(w)
    assert w._external_duration_label == "1:40 (estimated)"
