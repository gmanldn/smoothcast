"""An encode slower than playback is detected, said in words and stepped down once (#5549).

Synthetic case: a source the software encoder converts at about 0.7x real time. The
encoder keeps advancing, so "stopped advancing" never fires and the TV only shows a
spinner. Fakes only: no ffmpeg, no receiver, no threads (the pace watch is sampled
directly with a synthetic clock).
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port  # noqa: E402
import encode_pace  # noqa: E402
import headless_owner as ho  # noqa: E402
import headless_pace  # noqa: E402
import headless_position
import headless_portal as hp  # noqa: E402

MEDIA = str(Path("/media/film.mkv"))


def fed(rate, seconds=20, *, pace=None, start=0.0, out=0.0):
    pace = pace or encode_pace.Pace()
    for tick in range(seconds + 1):
        pace.observe(start + tick, out + tick * rate)
    return pace


# -- the pure tracker ---------------------------------------------------------------------
def test_an_encoder_slower_than_playback_is_slow_with_its_measured_rate():
    pace = fed(0.7)
    assert pace.slow() and abs(pace.rate() - 0.7) < 0.01


def test_a_read_rate_limited_or_bursting_encoder_is_never_slow():
    assert not fed(1.0).slow()
    assert not fed(3.0).slow()  # the start burst, or catching up


def test_no_verdict_before_one_full_window():
    pace = fed(0.5, seconds=int(encode_pace.WINDOW) - 1)
    assert pace.rate() is None and not pace.slow()


def test_a_short_hiccup_inside_a_healthy_window_is_not_slow():
    pace = fed(1.0, seconds=10)
    pace.observe(12.0, 10.0)  # two seconds without a frame
    for tick in range(13, 31):
        pace.observe(float(tick), 10.0 + (tick - 12))
    assert not pace.slow()


def test_a_new_encoder_is_measured_afresh():
    pace = fed(0.5)
    assert pace.slow()
    pace.observe(21.0, 0.0)  # a restart: output time begins again
    assert pace.rate() is None and not pace.slow()
    fed(1.0, pace=pace, start=22.0)
    assert not pace.slow()


def test_a_finished_encode_is_never_slow():
    pace = fed(0.5)
    pace.observe(21.0, 10.5, done=True)
    pace.observe(40.0, 10.5)  # nothing more to write: not a slow encoder
    assert pace.rate() is None and not pace.slow()


def test_bad_samples_are_ignored():
    pace = encode_pace.Pace()
    for value in (None, True, "3", float("nan"), float("inf")):
        pace.observe(1.0, value)
    assert pace.rate() is None


def test_labels_say_what_is_wrong_in_words_and_fit_the_page():
    assert encode_pace.label("Playing", None) == "Playing"
    assert encode_pace.label("Playing", {"rate": None, "lighter": False}) == "Playing"
    stepping = encode_pace.label("Buffering", {"rate": 0.71, "lighter": False, "can_step_down": True})
    assert "0.7x" in stepping and "lighter picture" in stepping and stepping.startswith("Buffering")
    stuck = encode_pace.label("Buffering", {"rate": 0.6, "lighter": True, "can_step_down": False})
    assert "too slowly (0.6x)" in stuck and "switching" not in stuck
    lighter = encode_pace.label("Playing", {"rate": None, "lighter": True, "can_step_down": False})
    assert lighter == "Playing · lighter picture for this computer"
    assert all(len(text) <= encode_pace.LABEL_LIMIT for text in (stepping, stuck, lighter))


# -- the port: watch, view and the lighter LOAD -------------------------------------------
class Session:
    mode = "transcode"

    def __init__(self, log, *, software=True):
        self.log, self.state, self.out, self.done = log, None, 0.0, False
        self.used_software_fallback = software
        self._growing_input_path = None

    def start_transcode(self, info, offset, *, quality, **_kwargs):
        self.log.append(("start", offset, quality))
        self.state = SimpleNamespace(offset=offset, speed=1.0, file=str(info.path), duration=3600.0)

    def progress(self):
        return SimpleNamespace(out_time=self.out, done=self.done)

    def stop(self, device, *, send_stop=True):
        self.log.append(("stop", send_stop))
        return True


class Scope:
    cancelled = False

    def cancel(self):
        self.cancelled = True

    def wait(self, _timeout):
        return True


def make_port(monkeypatch, *, software=True, quality="high", info=None):
    log = []
    cfg = {**cast_receiver_port.config_defaults.DEFAULTS, "quality": quality}
    port = cast_receiver_port.CastReceiverPort(
        "127.0.0.1:1", cfg=cfg, session_factory=lambda: Session(log, software=software))
    monkeypatch.setattr(port, "_connect", lambda: "dev")
    monkeypatch.setattr(port, "_device", "dev")
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path, **_kw: info or SimpleNamespace(
        path=Path(path), duration=3600.0, is_audio_only=False, browser_source=None, chapters=()))
    monkeypatch.setattr(cast_receiver_port.error_log, "log", lambda *a, **k: None)
    # No thread: the test samples the watch itself with a synthetic clock.
    runtime = SimpleNamespace(scope=Scope, spawn_daemon=lambda *a, **k: object())
    monkeypatch.setattr(headless_pace.task_runtime, "shared", lambda: runtime)
    monkeypatch.setattr(headless_pace.error_log, "log", lambda *a, **k: None)
    return port, log


def run(port, rate, seconds=20, start=0.0, out=0.0):
    session = port._session
    for tick in range(seconds + 1):
        session.out = out + tick * rate
        if not port.pace.sample(session, start + tick):
            return False
    return True


def test_a_slow_software_encode_asks_the_owner_and_shows_in_the_view(monkeypatch):
    port, log = make_port(monkeypatch)
    asked = []
    port.pace.on_slow = asked.append
    assert port.load(MEDIA) and log == [("start", 0.0, "high")]
    assert port.pace_view(MEDIA) == {"rate": None, "lighter": False, "can_step_down": True}
    run(port, 0.7)
    view = port.pace_view(MEDIA)
    assert asked and set(asked) == {MEDIA}
    assert abs(view["rate"] - 0.7) < 0.01 and view["can_step_down"] and not view["lighter"]


def test_a_healthy_encode_never_asks(monkeypatch):
    port, _log = make_port(monkeypatch)
    asked = []
    port.pace.on_slow = asked.append
    port.load(MEDIA)
    run(port, 1.0, seconds=60)
    assert asked == [] and port.pace_view(MEDIA)["rate"] is None


def test_step_down_loads_the_lighter_tier_once_and_then_only_reports(monkeypatch):
    port, log = make_port(monkeypatch)
    asked = []
    port.pace.on_slow = asked.append
    port.load(MEDIA)
    old = port._session
    assert port.pace.step_down(MEDIA) is True and port.pace.step_down(MEDIA) is False
    assert port.load(MEDIA, 30.0)
    assert log[-1] == ("start", 30.0, headless_pace.LIGHTER_QUALITY)
    assert port.pace.sample(old, 99.0) is False  # the retired stream's watch ends
    run(port, 0.7)  # still too slow at the lighter tier
    view = port.pace_view(MEDIA)
    assert asked == []  # never a second restart
    assert view["lighter"] and not view["can_step_down"] and abs(view["rate"] - 0.7) < 0.01


def test_hardware_and_manual_saver_are_reported_but_never_restarted(monkeypatch):
    for kwargs in ({"software": False}, {"quality": headless_pace.LIGHTER_QUALITY}):
        port, _log = make_port(monkeypatch, **kwargs)
        asked = []
        port.pace.on_slow = asked.append
        port.load(MEDIA)
        run(port, 0.7)
        view = port.pace_view(MEDIA)
        assert asked == [] and view["rate"] is not None and not view["can_step_down"]


def test_sources_paced_by_their_input_are_not_judged(monkeypatch):
    for extra in ({"is_audio_only": True}, {"browser_source": object()}):
        info = SimpleNamespace(**{"path": Path(MEDIA), "duration": 3600.0, "is_audio_only": False,
                                  "browser_source": None, **extra})
        port, _log = make_port(monkeypatch, info=info)
        port.load(MEDIA)
        assert port.pace._current is None and port.pace_view(MEDIA) is None


def test_stopping_the_stream_cancels_its_watch(monkeypatch):
    port, _log = make_port(monkeypatch)
    port.load(MEDIA)
    scope = port.pace._current[4]
    port.retire()
    assert scope.cancelled and port.pace._current is None and port.pace_view(MEDIA) is None


# -- the owner: one fenced restart where the item was -------------------------------------
def make_owner(monkeypatch, **kwargs):
    port, log = make_port(monkeypatch, **kwargs)
    owner = ho.HeadlessOwner(port=port)
    monkeypatch.setattr(ho, "_record", lambda *_a: None)
    assert owner.handle("play", {"media": MEDIA})["accepted"]
    return owner, port, log


@pytest.fixture
def clock(monkeypatch):
    """The stream clock's own time: it moves only when a test says so."""
    now = [1000.0]
    monkeypatch.setattr(headless_position, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


@pytest.mark.parametrize("last_word", [None, {"player_state": "BUFFERING", "current_time": 0.0}])
def test_the_lighter_picture_starts_where_the_film_is_not_at_the_last_report(monkeypatch, clock, last_word):
    """A TV playing steadily reports nothing, so its last report can be many minutes old (#9085)."""
    owner, port, log = make_owner(monkeypatch)
    port.observe({"player_state": "PLAYING", "current_time": 10.0}, True)
    clock[0] += 1200.0
    if last_word is not None:
        port.observe(last_word, True)  # a rebuffer placeholder is not a place either
    run(port, 0.7, out=1200.0)  # the encoder ends four seconds ahead: nearly dry
    assert log[-1] == ("start", 1210.0, headless_pace.LIGHTER_QUALITY)


def test_the_owner_restarts_a_slow_item_once_at_its_position(monkeypatch, clock):
    owner, port, log = make_owner(monkeypatch)
    changed = []
    owner.on_change = lambda: changed.append(True)
    port.observe({"player_state": "PLAYING", "current_time": 42.0}, True)
    run(port, 0.7)
    assert log == [("start", 0.0, "high"), ("stop", False),
                   ("start", 42.0, headless_pace.LIGHTER_QUALITY)]
    assert owner.room.snapshot()["playback"]["status"] == "playing" and changed
    run(port, 0.7)  # the lighter picture is slow too: reported, never restarted again
    assert len(log) == 3
    assert owner.encode_pace(MEDIA) == port.pace_view(MEDIA)
    assert "too slowly" in encode_pace.label("Buffering", owner.encode_pace(MEDIA))


def test_the_owner_never_overrides_a_pause_a_stop_or_a_newer_play(monkeypatch):
    owner, port, log = make_owner(monkeypatch)
    monkeypatch.setattr(cast_receiver_port.castctl, "command", lambda *a, **k: (True, ""))
    assert owner.handle("pause", {})["accepted"]
    run(port, 0.7)
    owner._step_down(port, MEDIA, owner._load_generation)  # a request that raced the pause
    assert len(log) == 1  # paused: asked again later, not restarted under the viewer
    assert owner.handle("resume", {})["accepted"]
    session = port._session
    assert owner.handle("stop", {})["accepted"]
    assert port.pace.sample(session, 500.0) is False
    owner._step_down(port, MEDIA, owner._load_generation)  # a late request after the stop
    assert [entry[0] for entry in log] == ["start", "stop"]
    assert owner.handle("play", {"media": MEDIA})["accepted"]
    owner._step_down(port, MEDIA, owner._load_generation - 1)  # a request from the old LOAD
    assert log[-1] == ("start", 0.0, "high")


def test_a_dip_while_the_receiver_is_well_fed_never_restarts_until_it_runs_dry(monkeypatch, clock):
    owner, port, log = make_owner(monkeypatch)
    port.observe({"player_state": "PLAYING", "current_time": 5.0}, True)
    run(port, 0.5, out=60.0)  # a busy host mid-film: slow, but a minute is already encoded
    assert len(log) == 1 and port.pace_view(MEDIA)["rate"] is not None  # said, not restarted
    port.observe({"player_state": "PLAYING", "current_time": 68.0}, True)  # the lead is gone
    run(port, 0.5, start=21.0, out=70.5)
    assert log[-1] == ("start", 68.0, headless_pace.LIGHTER_QUALITY)


def test_a_brief_dip_never_restarts_a_tv_that_last_reported_in_the_first_second(monkeypatch, clock):
    """A Cast TV reports only changes: steady playback sends nothing new (#9085)."""
    owner, port, log = make_owner(monkeypatch)
    port.observe({"player_state": "PLAYING", "current_time": 0.5}, True)
    clock[0] += 1200.0
    run(port, 0.7, out=1300.0)  # slow for a moment, with 100 seconds in hand
    assert len(log) == 1 and port.pace_view(MEDIA)["rate"] is not None  # said, not restarted
    clock[0] += 110.0  # still slow, and now the TV has nearly played what it had
    run(port, 0.1, start=21.0, out=1314.1)
    assert log[-1] == ("start", 1310.5, headless_pace.LIGHTER_QUALITY)


def test_a_receiver_that_never_started_or_is_buffering_counts_as_running_dry(monkeypatch):
    port, _log = make_port(monkeypatch)
    port.load(MEDIA)
    port._session.out = 60.0
    assert port.starving()  # nothing confirmed past the start, whatever the optimistic clock says
    port.observe({"player_state": "PLAYING", "current_time": 5.0}, True)
    assert not port.starving()
    port.observe({"player_state": "BUFFERING", "current_time": 6.0}, True)
    assert port.starving()


# -- the room page: the guest is told, before, during and after the restart ---------------
def test_room_status_explains_a_slow_encode_through_the_restart(monkeypatch, clock):
    port, log = make_port(monkeypatch)
    work = []
    owner = ho.HeadlessOwner(port=port, spawn=work.append)
    monkeypatch.setattr(ho, "_record", lambda *_a: None)
    host = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    host._enqueue([MEDIA])
    host._portal_queue_action("queue_play", {"id": host._portal_queue_status()[0]["id"]})
    assert host.status()["state_label"].startswith("Starting on ")
    work.pop()()  # the LOAD settled
    assert host.status()["state_label"] == "Buffering"  # no receiver proof yet (#7951)
    port.observe({"player_state": "PLAYING", "current_time": 0.5}, True)  # still at the start: starving
    assert host.status()["state_label"] == "Playing"
    monkeypatch.setattr(port.pace, "on_slow", None)  # hold the restart: read the label first
    run(port, 0.7)
    slow = host.status()["state_label"]
    assert "converting too slowly (0.7x)" in slow and "lighter picture" in slow
    owner._on_slow_encode(port, MEDIA)
    work.pop(0)()  # the owner's worker decides: restart with the lighter picture
    restarting = host.status()
    assert restarting["starting"] and "converted too slowly" in restarting["state_label"]
    assert "lighter picture" in restarting["state_label"]
    work.pop()()  # the lighter LOAD settled
    assert log[-1][2] == headless_pace.LIGHTER_QUALITY
    port.observe({"player_state": "PLAYING", "current_time": 0.5}, True)
    assert host.status()["state_label"] == "Playing · lighter picture for this computer"
    run(port, 0.7)  # even the lighter picture cannot keep up
    assert "this computer converts the video too slowly (0.7x)" in host.status()["state_label"]


def test_progress_read_failure_keeps_watch_alive_and_requires_fresh_slow_window(monkeypatch):
    port, _log = make_port(monkeypatch)
    asked, logged = [], []
    port.pace.on_slow = asked.append
    port.load(MEDIA)
    session = port._session
    monkeypatch.setattr(headless_pace.error_log, "log_throttled",
                        lambda *args, **kwargs: logged.append(kwargs["code"]))
    run(port, 0.7, seconds=14)
    assert asked == []
    read = session.progress

    def missing():
        raise OSError("progress unavailable")

    monkeypatch.setattr(session, "progress", missing)
    assert port.pace.sample(session, 15.0) is True
    assert logged == ["cast.backend_failure"]
    assert port.pace_view(MEDIA)["rate"] is None
    monkeypatch.setattr(session, "progress", read)
    run(port, 0.7, seconds=14, start=30.0, out=10.0)
    assert asked == []  # an unreadable interval cannot trigger a restart
    run(port, 0.7, seconds=15, start=45.0, out=20.5)
    assert asked and port.pace_view(MEDIA)["rate"] is not None


def test_retired_pace_session_is_not_read(monkeypatch):
    port, _log = make_port(monkeypatch)
    port.load(MEDIA)
    old = port._session
    port.retire()

    def unexpected():
        pytest.fail("retired session must not be sampled")

    monkeypatch.setattr(old, "progress", unexpected)
    assert port.pace.sample(old, 30.0) is False


def test_same_session_rearmed_during_progress_read_discards_old_sample(monkeypatch):
    port, _log = make_port(monkeypatch)
    port.load(MEDIA)
    session = port._session
    original = session.progress

    def replaced():
        info = SimpleNamespace(is_audio_only=False, browser_source=None)
        port.pace.start(session, MEDIA, info, "high")
        return original()

    monkeypatch.setattr(session, "progress", replaced)
    assert port.pace.sample(session, 30.0) is False
    assert port.pace_view(MEDIA)["rate"] is None


def test_delayed_quality_change_does_not_restart_recovered_encoder(monkeypatch, clock):
    owner, port, log = make_owner(monkeypatch)
    work = []
    owner._spawn = work.append
    port.observe({"player_state": "PLAYING", "current_time": 42.0}, True)
    run(port, 0.7, seconds=15)
    assert len(work) == 1 and port.pace_view(MEDIA)["rate"] is not None
    # The owner worker is delayed while the encoder recovers. The receiver
    # is still short of media, but a downgrade is no longer justified.
    monkeypatch.setattr(port.pace, "on_slow", None)
    run(port, 1.0, seconds=16, start=16.0, out=11.5)
    assert port.starving() and port.pace_view(MEDIA)["rate"] is None
    work.pop(0)()
    assert log == [("start", 0.0, "high")]
    assert port.pace.quality(MEDIA, "high") == "high"
    # A fresh sustained slow window still warrants the existing one retry.
    port.pace.on_slow = lambda media: owner._on_slow_encode(port, media)
    run(port, 0.5, seconds=15, start=33.0, out=28.0)
    assert work
    work.pop(0)()
    assert port.pace.quality(MEDIA, "high") == headless_pace.LIGHTER_QUALITY


@pytest.mark.parametrize("changed", ["retired", "missing", "cancelled", "healthy", "other_item", "hardware"])
def test_automatic_step_down_rechecks_current_pace_under_lock(monkeypatch, changed):
    port, _log = make_port(monkeypatch, software=changed != "hardware")
    port.load(MEDIA)
    monkeypatch.setattr(port.pace, "on_slow", None)
    run(port, 0.5)
    current = port.pace._current
    assert current is not None and current[2].slow()
    if changed == "retired":
        port.pace.stop()
    elif changed == "missing":
        current[2].reset()
    elif changed == "cancelled":
        current[4].cancel()
    elif changed == "healthy":
        run(port, 1.0, seconds=16, start=21.0, out=11.0)
    elif changed == "other_item":
        port.pace._current = (current[0], "another film", *current[2:])
    assert port.pace.step_down(MEDIA, require_slow=True) is False
    assert port.pace.quality(MEDIA, "high") == "high"


@pytest.mark.parametrize("encoded", [None, True, "2", float("nan"), float("inf"), -1, 10**400],
                         ids=["missing", "boolean", "text", "nan", "inf", "negative", "overflow"])
def test_unknown_encoder_lead_does_not_authorise_adaptive_restart(monkeypatch, encoded):
    port, _log = make_port(monkeypatch)
    port.load(MEDIA)
    monkeypatch.setattr(port._session, "progress",
                        lambda: SimpleNamespace(out_time=encoded, done=False))
    assert not port.starving()


@pytest.mark.parametrize("mode", ["done", "unloaded", "replaced", "exception", "no_reader"])
def test_unusable_encoder_snapshot_does_not_authorise_adaptive_restart(monkeypatch, mode):
    port, _log = make_port(monkeypatch)
    port.load(MEDIA)
    session = port._session

    def progress():
        if mode == "exception":
            raise OSError("progress missing")
        if mode == "replaced":
            port._session = object()
        return SimpleNamespace(out_time=2.0, done=mode == "done")

    monkeypatch.setattr(session, "progress", None if mode == "no_reader" else progress)
    if mode == "unloaded":
        port._loaded.clear()
    assert not port.starving()


@pytest.mark.parametrize(("encoded", "starving"), [(2.0, True), (60.0, False)])
def test_current_encoder_lead_still_distinguishes_starvation(monkeypatch, clock, encoded, starving):
    port, _log = make_port(monkeypatch)
    port.load(MEDIA)
    port.observe({"player_state": "PLAYING", "current_time": 5.0}, True)
    port._session.out = encoded
    assert port.starving() is starving


@pytest.mark.parametrize("delay,allowed", [(0.0, True), (3.0, True), (3.01, False), (30.0, False)])
def test_queued_step_down_requires_recent_encoder_evidence(monkeypatch, delay, allowed):
    port, _log = make_port(monkeypatch)
    now = [100.0]
    port.pace._clock = lambda: now[0]
    port.load(MEDIA)
    port.pace.on_slow = None
    run(port, 0.5)
    assert port.pace_view(MEDIA)["rate"] == pytest.approx(0.5)
    now[0] += delay
    view = port.pace_view(MEDIA)
    if allowed:
        assert view["rate"] == pytest.approx(0.5)
    else:
        assert view["rate"] is None
    assert port.pace.step_down(MEDIA, require_slow=True) is allowed
    assert port.pace.quality(MEDIA, "high") == (headless_pace.LIGHTER_QUALITY if allowed else "high")


def test_blocked_progress_read_does_not_refresh_old_slow_evidence(monkeypatch):
    port, _log = make_port(monkeypatch)
    now = [100.0]
    port.pace._clock = lambda: now[0]
    port.load(MEDIA)
    port.pace.on_slow = None
    run(port, 0.5)
    session = port._session
    asked = []
    port.pace.on_slow = asked.append

    def slow_read():
        now[0] += 30.0
        return SimpleNamespace(out_time=10.5, done=False)

    monkeypatch.setattr(session, "progress", slow_read)
    assert port.pace.sample(session, 21.0)
    assert not asked
    assert port.pace_view(MEDIA)["rate"] is None
    assert not port.pace.step_down(MEDIA, require_slow=True)
