"""#10650: the session record says how a cast got into trouble, from events the app already has."""
import json
from types import SimpleNamespace

import pytest

import cast_receiver_port
import headless_pace
import receiver_watch
import reliability_metrics as metrics
from test_cast_receiver_port_metrics import Rig, Session, play
from test_encode_pace import MEDIA, make_owner

NEW = {"load_failure", "receiver_gap_count", "receiver_lost_count", "encoder_slow_count", "encoder_slowest_rate",
       "encoder_died_count", "buffer_lead_min_s", "buffer_lead_at_stall_s"}


@pytest.fixture
def rig(monkeypatch):
    return lambda *plan: Rig(monkeypatch, plan or ({},))


def offline(r, after):
    r.now += after
    r.port.observe(None, False)


def test_a_quiet_cast_records_no_trouble(rig):
    r = rig()
    r.port.load("a.mp4")
    play(r, 5, 10, 15)
    r.port.stop()
    (row,) = r.records
    assert {key: row[key] for key in NEW | {"recovery_ms"}} == {
        "load_failure": None, "receiver_gap_count": 0, "receiver_lost_count": 0, "recovery_ms": None,
        "encoder_slow_count": 0, "encoder_slowest_rate": None, "encoder_died_count": 0,
        "buffer_lead_min_s": None, "buffer_lead_at_stall_s": None}   # not measured is not zero


def test_a_tv_that_stops_answering_and_returns_is_a_gap_with_its_longest_time(rig):
    r = rig()
    r.port.load("a.mp4")
    play(r, 5)
    offline(r, 1)
    offline(r, 1)                       # the same gap
    play(r, 9, every=2.0)               # back after 3 s
    offline(r, 1)
    play(r, 11, every=1.0)              # back after 1 s
    r.port.stop()
    (row,) = r.records
    assert (row["receiver_gap_count"], row["recovery_ms"], row["receiver_lost_count"]) == (2, 3000, 0)
    assert row["outcome"] == "stopped"


def test_an_answer_without_media_does_not_end_a_gap(rig):
    r = rig()
    r.port.load("a.mp4")
    play(r, 5)
    offline(r, 1)
    r.port.observe({"volume_level": 0.5}, False)
    play(r, 9, every=2.0)
    r.port.stop()
    assert r.records[0]["receiver_gap_count"] == 1 and r.records[0]["recovery_ms"] == 2000


@pytest.mark.parametrize("settled,lost", [("interrupted", 1), (None, 0)])
def test_only_a_cast_that_ended_in_a_gap_lost_its_tv(rig, settled, lost):
    r = rig()
    r.port.load("a.mp4")
    play(r, 5)
    offline(r, 1)
    if settled:
        r.port.settle(settled)
    r.port.stop()                       # one missed answer and a person's Stop is not a lost TV
    assert r.records[0]["receiver_lost_count"] == lost
    assert r.records[0]["recovery_ms"] is None


def test_a_load_that_fails_says_how_far_it_got(rig, monkeypatch):
    r = rig({"fail": True})
    assert not r.port.load("a.mp4")     # nothing was offered to the TV

    def refuse(self, *_args, **_kwargs):
        self.on_receiver_load("http://192.0.2.1/stream.m3u8")
        raise RuntimeError("the TV refused it")

    r = rig({}, {})
    with monkeypatch.context() as patched:
        patched.setattr(Session, "start_transcode", refuse)
        assert not r.port.load("a.mp4")
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path: (_ for _ in ()).throw(OSError()))
    assert not r.port.load("b.mp4")     # after an offered LOAD: its flag must not be left over
    assert [row["load_failure"] for row in r.records] == ["refused", "not_sent"]

    r = rig({})
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path: object())
    monkeypatch.setattr(r.port, "_connect", lambda: (_ for _ in ()).throw(OSError("no answer")))
    assert not r.port.load("a.mp4")
    assert [row["load_failure"] for row in r.records] == ["unreachable"]
    assert r.records[0]["outcome"] == "failed"


def test_a_cancelled_or_successful_load_is_not_a_load_failure(rig):
    r = rig({})
    r.port.begin_load()
    r.port.cancel_load()
    assert not r.port.load("a.mp4")
    assert r.port.load("b.mp4") and r.port.stop()
    assert [row["load_failure"] for row in r.records] == [None, None]


def test_the_converters_shortfall_and_lead_come_from_its_cached_progress(rig, monkeypatch):
    r = rig()
    r.port.load("a.mp4")
    rate = [None]
    lead = [30.0]
    monkeypatch.setattr(r.port.pace, "slow_rate", lambda session: rate[0] if session is r.port._session else None)
    monkeypatch.setattr(r.port, "_buffer_ahead", lambda session: lead[0])
    r.sample("BUFFERING", 1.0)          # the first buffer is always short: not a measurement
    lead[0] = 12.34
    play(r, 5, 10)
    rate[0] = 0.71
    play(r, 15, 20)                     # one slow spell, seen twice
    rate[0] = None
    play(r, 25)
    rate[0], lead[0] = 0.555, 1.26
    r.sample("BUFFERING", 1.0)          # a stall
    lead[0] = 0.4
    r.sample("BUFFERING", 1.0)
    r.port.stop()
    (row,) = r.records
    assert (row["encoder_slow_count"], row["encoder_slowest_rate"]) == (2, 0.56)
    assert (row["buffer_lead_at_stall_s"], row["buffer_lead_min_s"]) == (1.3, 0.4)


def test_the_lead_is_read_only_from_an_unfinished_conversion(rig):
    r = rig()
    r.port.load("a.mp4")
    progress = SimpleNamespace(out_time=60.0, done=False)
    r.port._session.state = SimpleNamespace(mode="transcode")
    r.port._session.progress = lambda: progress
    play(r, 50)
    progress.done = True                # all of it is ready: there is no lead to lose
    play(r, 59)
    r.port.stop()
    assert r.records[0]["buffer_lead_min_s"] == pytest.approx(10.0, abs=0.5)


def test_unreadable_progress_never_disturbs_playback(rig, monkeypatch):
    r = rig()
    r.port.load("a.mp4")
    monkeypatch.setattr(r.port, "_buffer_ahead", lambda _session: 1 / 0)
    play(r, 5, 10)
    r.port.stop()
    assert r.records[0]["playing_ms"] == 5000 and r.records[0]["buffer_lead_min_s"] is None


def test_the_pace_watch_gives_a_fresh_slow_rate_of_that_session_only():
    now = [0.0]
    watch, session = headless_pace.PaceWatch(clock=lambda: now[0]), object()
    pace = headless_pace.encode_pace.Pace()
    watch._current = (session, MEDIA, pace, False, SimpleNamespace(cancelled=False, cancel=lambda: None))
    for now[0] in (0.0, 15.0):
        pace.observe(now[0], now[0] * 0.5)
    watch._last_sample_at = now[0]
    assert watch.slow_rate(session) == 0.5
    assert watch.slow_rate(object()) is None
    now[0] += headless_pace.MAX_SAMPLE_AGE + 1
    assert watch.slow_rate(session) is None


@pytest.fixture
def owned(monkeypatch):
    records = []
    monkeypatch.setattr(metrics, "append", lambda summary, *a, **k: records.append(summary))
    owner, port, _log = make_owner(monkeypatch)
    records.clear()

    def event(kind, **extra):
        owner._on_status_event(receiver_watch.WatchEvent(kind, MEDIA, generation=owner._load_generation, **extra))
        return [row["outcome"] for row in records]
    return SimpleNamespace(port=port, event=event, records=records)


@pytest.mark.parametrize("kind,extra,outcome", [
    (receiver_watch.FINISHED, {}, "completed"),
    (receiver_watch.FAILED, {}, "failed"),
    (receiver_watch.LOST, {}, "interrupted"),
    (receiver_watch.LOST, {"allow_recovery": False, "stopped_at_receiver": True}, "stopped"),
])
def test_only_a_finished_film_is_recorded_as_completed(owned, kind, extra, outcome):
    assert owned.event(kind, **extra) == [outcome]


def test_a_film_cut_short_by_its_converter_is_not_completed(owned):
    owned.port._session.state.mode = "transcode"
    owned.port._session.ffmpeg = SimpleNamespace(poll=lambda: 255)
    owned.port._session.out = 600.0
    assert owned.event(receiver_watch.FINISHED) == ["failed"]


def test_a_converter_that_dies_is_counted_and_reported_once(owned):
    owned.port._session.on_encoder_death()
    assert [(row["outcome"], row["encoder_died_count"]) for row in owned.records] == [("failed", 1)]


def test_a_tv_given_to_youtube_did_not_complete_the_film(rig, monkeypatch):
    r = rig()
    monkeypatch.setattr(r.port, "_own_backend", lambda _name: (_ for _ in ()).throw(OSError("no TV in this test")))
    r.port.load("a.mp4")
    play(r, 5)
    r.port._load_youtube("youtube:dQw4w9WgXcQ", "dQw4w9WgXcQ", 0.0, None)
    assert r.records[0]["outcome"] == "replaced"


def test_closing_an_idle_target_does_not_complete_its_film(rig):
    r = rig()
    r.port.load("a.mp4")
    r.port.close_idle()
    assert r.records[0]["outcome"] == "interrupted"


def summary(**over):
    return {**metrics.SessionMetrics("cast", started=0.0, wall_time=1_700_000_000).finish("stopped", now=1.0), **over}


@pytest.mark.parametrize("key,good,bad", [
    ("load_failure", [None, "unreachable", "refused", "not_sent", "superseded"], ["/home/a/film.mkv", "", 1, [], True]),
    *[(key, [0, 3], [-1, True, 1.0, None, "1"]) for key in
      ("receiver_gap_count", "receiver_lost_count", "encoder_slow_count", "encoder_died_count")],
    *[(key, [None, 0.0, 1, 90.5], [-0.1, True, "1", float("nan"), float("inf")]) for key in
      ("encoder_slowest_rate", "buffer_lead_min_s", "buffer_lead_at_stall_s")],
])
def test_the_new_fields_take_only_fixed_labels_and_bounded_numbers(key, good, bad):
    for value in good:
        assert metrics._safe_summary(summary(**{key: value}))[key] == value
    for value in bad:
        assert metrics._safe_summary(summary(**{key: value})) is None, (key, value)


def test_a_record_from_an_older_version_still_reads_and_a_full_store_still_fits(tmp_path):
    old = {key: value for key, value in summary().items() if key not in NEW}
    assert metrics._safe_summary(old) == old
    path, now = tmp_path / "r.json", 1_700_000_000.0
    big = summary(load_failure="unreachable", recovery_ms=10**8, encoder_slowest_rate=0.55, buffer_lead_min_s=3600.0,
                  buffer_lead_at_stall_s=3600.0, seek_latency_ms=[12345.678901234] * 20,
                  **dict.fromkeys(("receiver_gap_count", "receiver_lost_count", "encoder_slow_count",
                                   "encoder_died_count"), 10**6))
    rows = json.dumps({"schema": 1, "_schema": 1, "sessions": [big] * metrics.MAX_SUMMARIES}, separators=(",", ":"))
    assert len(rows) < metrics.MAX_FILE_BYTES
    metrics.append(big, path, now=now)
    assert metrics.recent(path, now=now) == [big]


def test_a_huge_lead_is_capped():
    session = metrics.SessionMetrics("cast", started=0.0)
    session.observe_state("PLAYING", now=1.0)
    session.observe_encoder(None, 1e9)
    session.observe_encoder(float("nan"), float("nan"))
    row = session.finish("stopped", now=2.0)
    assert row["buffer_lead_min_s"] == metrics.MAX_LEAD_S and row["encoder_slow_count"] == 0


def test_the_real_watch_delivers_the_missed_answers(rig):
    r = rig()
    r.port.load("a.mp4")
    url, events = "http://192.0.2.1/stream.m3u8", []
    watch = receiver_watch.ReceiverWatch(events.append)
    watch.on_sample = r.port.observe
    watch.arm("a.mp4", generation=1, require_content_identity=True)
    assert watch.bind_content(url, generation=1)

    def answer(after, position):
        r.now += after
        watch.feed(None if position is None else {
            "player_state": "PLAYING", "content_id": url, "current_time": position, "status_stamp": r.now})
    answer(1, 1)
    answer(1, None)
    answer(2, 4)
    for _ in range(receiver_watch.MISS_LIMIT):
        answer(1, None)
    assert [event.kind for event in events] == [receiver_watch.LOST]
    r.port.settle("interrupted")
    r.port.retire()
    (row,) = r.records
    assert (row["receiver_gap_count"], row["recovery_ms"], row["receiver_lost_count"]) == (2, 2000, 1)
