"""Direct tests for av_track_choice (#2824) with fake window objects; GTK-free."""
import os
import sys
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import av_track_choice as atc

PATH = "/media/film.mkv"


class Win:
    def __init__(self, **over):
        self.cfg = {}
        self._syncing = False
        self.external = False
        self.busy = False
        self.media = NS(path=PATH, duration=100.0,
                        audio_streams=[NS(index=1), NS(index=2)],
                        subtitle_tracks=[NS(index=3, is_supported=True),
                                         NS(index=4, is_supported=False)])
        self.session = NS(mode="local", state=NS(file=PATH, audio_track_index=-1,
                                                 embedded_subtitle_index=-1))
        self.tracker = NS(value=lambda: 12.5, device_update=self._du)
        self.calls = []
        self.toasts = []
        for k, v in over.items():
            setattr(self, k, v)

    def _du(self, *a):
        self.calls.append(("device_update", a))

    def _refresh_direct_note(self):
        self.calls.append(("note",))

    def _refresh_controls(self):
        self.calls.append(("controls",))

    def _restart_at(self, session, position, **kw):
        self.calls.append(("restart", position, kw))

    def toast(self, msg):
        self.toasts.append(msg)


@pytest.fixture(autouse=True)
def no_save(monkeypatch):
    saved = []
    monkeypatch.setattr(atc, "save_config", lambda cfg: saved.append(dict(cfg)))
    return saved


def restarts(w):
    return [c for c in w.calls if c[0] == "restart"]


def test_audio_valid_index_restarts_at_position(no_save):
    w = Win()
    assert atc.apply_audio_track_choice(w, 2) is True
    assert w.cfg["audio_track_by_file"] == {PATH: 2}
    assert restarts(w) == [("restart", 12.5, {"audio_track_override": 2})]
    assert w.busy is True and w.toasts and len(no_save) == 1


def test_audio_default_choice_minus_one_is_allowed_when_changing(no_save):
    w = Win(cfg={"audio_track_by_file": {PATH: 2}})
    w.session.state.audio_track_index = 2
    assert atc.apply_audio_track_choice(w, -1) is True
    assert w.cfg["audio_track_by_file"] == {PATH: -1}
    assert restarts(w)[0][2] == {"audio_track_override": -1}


def test_audio_same_choice_is_noop_success(no_save):
    w = Win(cfg={"audio_track_by_file": {PATH: 1}})
    w.session.state.audio_track_index = 1
    assert atc.apply_audio_track_choice(w, 1) is True
    assert not restarts(w) and not no_save and w.busy is False


@pytest.mark.parametrize("bad", [99, 0, 3, -2, -100, 4097, 10**12, True, False, 1.0, "1", None, [1]])
def test_audio_rejects_unknown_out_of_range_and_non_int(bad, no_save):
    w = Win()
    assert atc.apply_audio_track_choice(w, bad) is False
    assert not restarts(w) and not no_save and w.cfg == {} and w.busy is False


def test_audio_bool_does_not_match_stream_index_one():
    w = Win()
    assert atc.apply_audio_track_choice(w, True) is False


@pytest.mark.parametrize("over", [
    {"_syncing": True}, {"media": None}, {"external": True}, {"busy": True},
    {"session": None},
    {"session": NS(mode="dlna", state=NS(file=PATH))},
    {"session": NS(mode="local", state=None)},
    {"session": NS(mode="local", state=NS(file="/other.mkv"))},
])
def test_audio_refused_without_exact_active_local_session(over, no_save):
    w = Win(**over)
    assert atc.apply_audio_track_choice(w, 1) is False
    assert not restarts(w) and not no_save


def test_audio_ignores_streams_with_bad_index():
    w = Win()
    w.media.audio_streams = [NS(index="2"), NS(index=True), NS()]
    assert atc.apply_audio_track_choice(w, 2) is False
    assert atc.apply_audio_track_choice(w, 1) is False


def test_subtitle_valid_index_sets_embedded_mode(no_save):
    w = Win(cfg={"subs": "auto"})
    assert atc.apply_subtitle_track_choice(w, 3) is True
    assert w.cfg["subtitle_track_by_file"] == {PATH: 3} and w.cfg["subs"] == "embedded"
    assert restarts(w) == [("restart", 12.5, {"embedded_subtitle_override": 3})]
    assert len(no_save) == 1


def test_subtitle_off_keeps_subs_mode(no_save):
    w = Win(cfg={"subs": "auto"})
    w.session.state.embedded_subtitle_index = 3
    assert atc.apply_subtitle_track_choice(w, -1) is True
    assert w.cfg["subtitle_track_by_file"] == {PATH: -1} and w.cfg["subs"] == "auto"
    assert restarts(w)[0][2] == {"embedded_subtitle_override": -1}


def test_subtitle_unsupported_track_refused(no_save):
    w = Win()
    assert atc.apply_subtitle_track_choice(w, 4) is False
    assert not restarts(w) and not no_save


def test_subtitle_same_choice_is_noop_success(no_save):
    w = Win(cfg={"subtitle_track_by_file": {PATH: 3}})
    w.session.state.embedded_subtitle_index = 3
    assert atc.apply_subtitle_track_choice(w, 3) is True
    assert not restarts(w) and not no_save


@pytest.mark.parametrize("bad", [99, -2, 4097, 2**40, True, False, 3.0, "3", None])
def test_subtitle_rejects_bad_values(bad, no_save):
    w = Win()
    assert atc.apply_subtitle_track_choice(w, bad) is False
    assert not restarts(w) and not no_save and w.cfg == {}


@pytest.mark.parametrize("over", [
    {"_syncing": True}, {"media": None}, {"external": True}, {"busy": True},
    {"session": None}, {"session": NS(mode="dlna", state=NS(file=PATH))},
    {"session": NS(mode="local", state=NS(file="/other.mkv"))},
])
def test_subtitle_refused_without_exact_active_local_session(over, no_save):
    w = Win(**over)
    assert atc.apply_subtitle_track_choice(w, 3) is False
    assert not restarts(w) and not no_save


def test_choices_for_other_files_are_preserved(no_save):
    w = Win(cfg={"audio_track_by_file": {"/a.mkv": 5}})
    assert atc.apply_audio_track_choice(w, 1) is True
    assert w.cfg["audio_track_by_file"] == {"/a.mkv": 5, PATH: 1}


@pytest.mark.parametrize("choose,index,key,override", [
    (atc.apply_audio_track_choice, 2, "audio_track_by_file", "audio_track_override"),
    (atc.apply_subtitle_track_choice, 3, "subtitle_track_by_file", "embedded_subtitle_override"),
])
@pytest.mark.parametrize("position", [None, 0.0, 42.5])
def test_track_change_requires_known_clock_before_mutating_state(choose, index, key, override, position, no_save):
    w = Win(cfg={"subs": "auto", key: {"/other.mkv": 1}})
    w.tracker.value = lambda: position
    assert choose(w, index) is (position is not None)
    if position is None:
        assert w.cfg == {"subs": "auto", key: {"/other.mkv": 1}}
        assert not w.calls and not w.toasts and not no_save and not w.busy
    else:
        assert w.cfg[key] == {"/other.mkv": 1, PATH: index}
        assert restarts(w) == [("restart", position, {override: index})]
        assert len(no_save) == 1 and w.busy


@pytest.mark.parametrize("choose,index,key,state_key", [
    (atc.apply_audio_track_choice, 2, "audio_track_by_file", "audio_track_index"),
    (atc.apply_subtitle_track_choice, 3, "subtitle_track_by_file", "embedded_subtitle_index"),
])
def test_already_selected_track_is_noop_even_when_clock_is_unknown(choose, index, key, state_key, no_save):
    w = Win(cfg={key: {PATH: index}})
    setattr(w.session.state, state_key, index)
    w.tracker.value = lambda: None
    assert choose(w, index)
    assert not w.calls and not no_save and not w.busy
