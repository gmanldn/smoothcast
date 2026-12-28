"""#8953: a stream that ends properly but too early is a failure, not a finished item."""
from types import SimpleNamespace

import pytest

import playback_state
import receiver_watch
from test_encode_pace import MEDIA, make_owner, make_port

EARLY = "Playback ended early: the rest of this item was not converted."


@pytest.mark.parametrize("why, args, options, end", [
    ("ended by a signal", (0.0, 600.0, 3600.0), {}, 600.0),
    ("after a seek, at double speed", (1000.0, 100.0, 3600.0), {"speed": 2.0}, 1200.0),
    ("the source was lost and it closed cleanly", (0.0, 600.0, 3600.0), {"clean": True}, 600.0),
    ("the whole film", (0.0, 3599.0, 3600.0), {}, None),
    ("the rest after a seek", (3000.0, 599.0, 3600.0), {}, None),
    ("a container a little longer than its streams", (0.0, 3545.0, 3600.0), {"clean": True}, None),
    ("a guessed length", (0.0, 600.0, 3600.0), {"clean": True, "estimated": True}, None),
    ("a guessed length, but ended by a signal", (0.0, 600.0, 3600.0), {"estimated": True}, 600.0),
    ("no length known", (0.0, 600.0, 0.0), {}, None),
    ("nothing measured", (0.0, 0.0, 3600.0), {}, None),
    ("a damaged report", (0.0, float("nan"), 3600.0), {}, None),
])
def test_only_a_clear_shortfall_is_an_early_end(why, args, options, end):
    assert playback_state.stopped_short(*args, **options) == end, why


def _ended(session, code, encoded):
    session.state.mode = "transcode"
    session.ffmpeg = SimpleNamespace(poll=lambda: code)
    session.out = encoded


@pytest.mark.parametrize("media, code, encoded, end", [
    (MEDIA, 255, 600.0, 600.0),
    (MEDIA, 0, 600.0, 600.0),
    (MEDIA, 0, 3600.0, None),
    (MEDIA, None, 600.0, None),   # still converting
    ("/media/song.mp3", 0, 600.0, None),
])
def test_the_port_reads_its_own_converter(monkeypatch, media, code, encoded, end):
    port, _log = make_port(monkeypatch)
    assert port.load(media)
    _ended(port._session, code, encoded)
    assert port.stopped_short(media) == end
    assert port.stopped_short("/media/other.mkv") is None


def _finish(owner):
    owner._on_status_event(receiver_watch.WatchEvent(
        receiver_watch.FINISHED, MEDIA, generation=owner._load_generation))


def test_an_early_end_is_reported_releases_the_room_and_offers_the_rest(monkeypatch):
    owner, port, _log = make_owner(monkeypatch)
    _ended(port._session, 255, 600.0)
    offered = []
    monkeypatch.setattr(owner.recovery, "failed", lambda *args, **kwargs: offered.append(kwargs["position"]))
    _finish(owner)
    playback = owner.room.snapshot()["playback"]
    assert owner.last_error == EARLY
    assert playback["status"] == "idle" and playback["owner"] is None
    assert offered == [600.0]   # resumes where the stream stopped, not at the start


def test_a_whole_item_still_finishes_without_an_error(monkeypatch):
    owner, port, _log = make_owner(monkeypatch)
    _ended(port._session, 0, 3600.0)
    _finish(owner)
    assert owner.last_error == ""
    assert owner.room.snapshot()["playback"]["status"] == "idle"
