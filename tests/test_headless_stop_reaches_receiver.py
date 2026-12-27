"""Stop during an in-flight LOAD reaches the receiver (Refs #9641): real port, fake TV."""
import pathlib
import sys
import threading
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port
import headless_owner
import streamer
import withdrawn_stop

OLD = "http://host:1/old.m3u8"
NEW = "http://host:1/new.m3u8"
OTHER = "http://elsewhere/film.mp4"


class Session:
    """Fake encoder and LOAD; the exact-URL STOP is the real engine's."""

    stop_owned_hls = streamer.Session.stop_owned_hls

    def __init__(self, url, during):
        self.url, self.during, self.state = url, during, None
        self.on_receiver_load = None

    def start_transcode(self, info, start, *, device, **kwargs):
        assert self.on_receiver_load is None or self.on_receiver_load(self.url)
        if self.during is not None:
            self.during()
        self.state = SimpleNamespace(mode="transcode", device=device, stream_url=self.url)

    def stop(self, device, *, send_stop=True):
        self.state = None
        return True


class TV:
    def __init__(self):
        self.content, self.stops, self.lands, self.reads = None, [], None, 0
        self.refuse = 0  # this many STOPs are refused

    def info(self, device, **kwargs):
        self.reads += 1
        if self.lands is not None and self.reads >= self.lands[0]:
            self.content, self.lands = self.lands[1], None
        return {"content_id": self.content, "player_state": "PLAYING" if self.content else "IDLE"}

    def command(self, device, *args, **kwargs):
        self.stops.append(self.content)
        if self.refuse:
            self.refuse -= 1
            return False, ""
        self.content = None
        return True, ""


@pytest.fixture
def rig(monkeypatch):
    tv, during = TV(), []
    urls = iter([OLD, NEW])
    first = []
    port = cast_receiver_port.CastReceiverPort(
        "127.0.0.1:1",
        session_factory=lambda: Session(next(urls), during.pop(0) if during else None))

    def connect():
        port._device = "dev"
        return "dev"

    monkeypatch.setattr(port, "_connect", connect)
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path, **kw: object())
    monkeypatch.setattr(cast_receiver_port.error_log, "log", lambda *a, **k: None)
    monkeypatch.setattr(streamer.castctl, "info", tv.info)
    monkeypatch.setattr(streamer.castctl, "command", tv.command)
    monkeypatch.setattr(withdrawn_stop, "SETTLE", 0.3)
    monkeypatch.setattr(withdrawn_stop, "POLL", 0.01)
    monkeypatch.setattr(withdrawn_stop, "LATE_POLL", 0.01)

    def load(media):
        port.begin_load()  # as the owner does: cancellation is armed
        return port.load(media)

    def withdraw_reload(lands_after=None):
        """Stop pressed after the LOAD was sent; the TV takes it ``lands_after`` reads later."""
        def cancel():
            port.cancel_load()
            if lands_after is not None:
                tv.lands = (tv.reads + lands_after, NEW)
            raise RuntimeError("cancelled while waiting for the receiver")

        during.append(cancel)
        assert load("new.mp4") is False

    def playing():
        assert load("old.mp4")
        tv.content = OLD
        first.append(True)

    yield SimpleNamespace(port=port, tv=tv, playing=playing, withdraw=withdraw_reload, load=load)
    port._late.cancel()


@pytest.mark.parametrize("lands_after", [1, 4])
def test_stop_ends_the_old_stream_and_the_load_that_lands_around_it(rig, lands_after):
    rig.playing()
    rig.withdraw(lands_after)
    assert rig.port.stop() is True
    assert rig.tv.content is None and rig.tv.stops[-1] == NEW and set(rig.tv.stops) <= {OLD, NEW}


def test_stop_ends_the_old_stream_when_the_new_load_never_lands(rig):
    rig.playing()
    rig.withdraw()
    assert rig.port.stop() is True
    assert rig.tv.stops == [OLD]


def test_stop_during_the_first_load_catches_it_when_it_lands(rig):
    rig.port._session_factory = lambda: Session(NEW, lambda: (rig.port.cancel_load(), 1 / 0))
    rig.port.begin_load()
    assert rig.port.load("new.mp4") is False
    rig.tv.lands = (rig.tv.reads + 3, NEW)
    assert rig.port.stop() is True
    assert rig.tv.stops == [NEW]


def test_stop_never_touches_another_senders_cast(rig):
    rig.playing()
    rig.withdraw()
    rig.tv.content = OTHER
    assert rig.port.stop() is False
    assert rig.tv.stops == [] and rig.tv.content == OTHER


@pytest.mark.parametrize("cap", [0.0, 0.05])
def test_a_cutoff_ends_the_watch_early_after_stopping_our_stream(rig, monkeypatch, cap):
    monkeypatch.setattr(withdrawn_stop, "SETTLE", 30.0)
    rig.playing()
    rig.withdraw()
    until = time.monotonic() + cap if cap else 0.0
    rig.port.stop_cutoff = lambda: until
    started = time.monotonic()
    assert rig.port.stop() is True
    assert time.monotonic() - started < 5.0 and rig.tv.stops == [OLD]


def test_a_cutoff_never_touches_another_senders_cast(rig):
    rig.playing()
    rig.withdraw()
    rig.tv.content = OTHER
    rig.port.stop_cutoff = lambda: 0.0
    assert rig.port.stop() is False
    assert rig.tv.stops == []


def test_the_owner_hurries_the_watch_for_a_queued_load_and_for_exit():
    owner = headless_owner.HeadlessOwner()
    assert owner._stop_cutoff() is None
    before = time.monotonic()
    owner.stop_for_shutdown(5.0)
    assert before + 3.9 < owner._stop_cutoff() < time.monotonic() + 4.0
    owner._queued_load = object()
    assert owner._stop_cutoff() == 0.0


def _until(done):
    deadline = time.monotonic() + 5.0
    while not done() and time.monotonic() < deadline:
        time.sleep(0.01)
    return done()


def _watch_ended():
    return _until(lambda: not any(t.name == "sc-late-landing" for t in threading.enumerate()))


def _given_up_before_the_load_landed(rig):
    rig.playing()
    rig.withdraw()
    assert rig.port.stop() is True and rig.tv.stops == [OLD]


def test_a_load_landing_after_the_stop_gave_up_is_still_stopped(rig):
    _given_up_before_the_load_landed(rig)
    rig.tv.content = NEW
    assert _until(lambda: rig.tv.stops == [OLD, NEW]) and rig.tv.content is None


def test_the_late_watch_leaves_another_senders_cast_alone(rig):
    _given_up_before_the_load_landed(rig)
    rig.tv.content = OTHER
    reads = rig.tv.reads
    assert _until(lambda: rig.tv.reads > reads + 3)
    assert rig.tv.stops == [OLD] and rig.tv.content == OTHER


@pytest.mark.parametrize("end", ["load", "close_idle"])
def test_a_later_load_or_close_ends_the_late_watch(rig, end):
    _given_up_before_the_load_landed(rig)
    if end == "load":
        rig.port._session_factory = lambda: Session("http://host:1/later.m3u8", None)
        assert rig.load("later.mp4")
    else:
        rig.port.close_idle()
    rig.tv.content = NEW  # even our own late URL is no longer ours to stop
    assert _watch_ended()
    assert rig.tv.stops == [OLD] and rig.tv.content == NEW


def _owner_mid_reload(rig, monkeypatch):
    """A real owner and port: the second LOAD is in flight until it is cancelled."""
    monkeypatch.setattr(withdrawn_stop, "SETTLE", 60.0)
    sent, later = threading.Event(), "http://host:1/later.m3u8"

    def in_flight():
        sent.set()
        assert rig.port._load_cancel.wait(5.0)
        raise RuntimeError("cancelled")

    sessions = iter([Session(OLD, None), Session(NEW, in_flight), Session(later, None)])
    rig.port._session_factory = lambda: next(sessions)
    monkeypatch.setattr(rig.port._meter, "start", lambda *a: None)

    def spawn(work):
        threading.Thread(target=work, daemon=True).start()
        return True

    owner = headless_owner.HeadlessOwner(port=rig.port, spawn=spawn)
    owner.handle("play", {"media": "/tmp/a.mkv"})
    assert owner._load_idle.wait(5.0)
    rig.tv.content = OLD
    owner.handle("play", {"media": "/tmp/b.mkv"})
    assert sent.wait(5.0)
    return owner, later


def test_a_play_after_stop_is_not_held_by_the_watch_nor_stopped_by_it(rig, monkeypatch):
    owner, later = _owner_mid_reload(rig, monkeypatch)
    assert owner.handle("stop", {})["accepted"]
    assert owner.handle("play", {"media": "/tmp/c.mkv"})["accepted"]
    assert owner._load_idle.wait(5.0)
    rig.tv.content = later
    assert _watch_ended()
    assert rig.tv.stops == [OLD] and rig.tv.content == later


def test_exit_during_a_reload_stops_ours_within_the_budget(rig, monkeypatch):
    owner, _later = _owner_mid_reload(rig, monkeypatch)
    owner.begin_shutdown()
    started = time.monotonic()
    assert owner.stop_for_shutdown(2.0) is True
    assert time.monotonic() - started < 2.0 and rig.tv.stops == [OLD]


def test_closing_after_stop_ends_the_watch_within_the_budget(rig, monkeypatch):
    monkeypatch.setattr(headless_owner, "EXIT_BUDGET", 1.5)
    owner, _later = _owner_mid_reload(rig, monkeypatch)
    assert owner.handle("stop", {})["accepted"]
    owner.begin_shutdown()
    assert owner._load_idle.wait(3.0) and rig.tv.stops == [OLD]


def _fail_before_offer(rig, monkeypatch):
    def unreadable(path, **kwargs):
        raise OSError("unreadable")

    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", unreadable)


def test_a_load_that_fails_before_it_is_offered_leaves_the_late_watch_running(rig, monkeypatch):
    _given_up_before_the_load_landed(rig)
    _fail_before_offer(rig, monkeypatch)
    assert rig.load("broken.mp4") is False
    rig.tv.content = NEW
    assert _until(lambda: rig.tv.stops == [OLD, NEW]) and rig.tv.content is None


def test_a_play_after_stop_that_cannot_prepare_still_stops_the_withdrawn_film(rig, monkeypatch):
    owner, _later = _owner_mid_reload(rig, monkeypatch)
    _fail_before_offer(rig, monkeypatch)
    assert owner.handle("stop", {})["accepted"]
    assert owner.handle("play", {"media": "/tmp/c.mkv"})["accepted"]
    assert owner._load_idle.wait(5.0)
    rig.tv.content = NEW
    assert _until(lambda: rig.tv.stops == [OLD, NEW]) and rig.tv.content is None


def test_a_refused_stop_of_the_landed_load_is_retried_by_the_stop_itself(rig, monkeypatch):
    rig.playing()
    rig.withdraw(1)
    rig.tv.refuse = 1
    assert rig.port.stop() is True
    assert rig.tv.content is None and rig.tv.stops[-2:] == [NEW, NEW]


def _late_landing_refused(rig, monkeypatch, refusals):
    monkeypatch.setattr(withdrawn_stop, "LATE", 0.5)
    reports = []
    rig.port.stop_unconfirmed = lambda: reports.append(True)
    _given_up_before_the_load_landed(rig)
    rig.tv.refuse = refusals
    rig.tv.content = NEW
    return reports


def test_a_refused_late_stop_is_retried_and_an_accepted_one_is_not_reported(rig, monkeypatch):
    reports = _late_landing_refused(rig, monkeypatch, 1)
    assert _watch_ended()
    assert rig.tv.stops == [OLD, NEW, NEW] and rig.tv.content is None and reports == []


def test_a_late_stop_refused_for_the_whole_window_is_reported_once(rig, monkeypatch):
    reports = _late_landing_refused(rig, monkeypatch, 10_000)
    assert _watch_ended()
    assert len(rig.tv.stops) > 2 and reports == [True]


@pytest.mark.parametrize("then", ["other", "load"])
def test_a_refused_late_stop_never_follows_onto_other_or_newer_content(rig, monkeypatch, then):
    reports = _late_landing_refused(rig, monkeypatch, 10_000)
    assert _until(lambda: len(rig.tv.stops) > 1)
    later = "http://host:1/later.m3u8"
    if then == "load":
        rig.port._session_factory = lambda: Session(later, None)
        assert rig.load("later.mp4")
    rig.tv.content = OTHER if then == "other" else later
    stops = len(rig.tv.stops)
    assert _watch_ended()
    assert len(rig.tv.stops) == stops and reports == []


def test_the_owner_says_when_the_tv_never_confirmed_a_withdrawn_stop(rig, monkeypatch):
    monkeypatch.setattr(withdrawn_stop, "LATE", 0.5)
    owner, _later = _owner_mid_reload(rig, monkeypatch)
    monkeypatch.setattr(withdrawn_stop, "SETTLE", 0.1)
    assert owner.handle("stop", {})["accepted"]
    assert owner._load_idle.wait(5.0)
    rig.tv.refuse = 10_000
    rig.tv.content = NEW
    assert _watch_ended()
    assert "did not confirm Stop" in owner.snapshot()["last_error"]
