"""Deterministic GTK-free tests for portal command fencing and idempotency."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_commands as commands
import audio_delay
import track_choices


SESSION = "0" * 32


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def envelope(*, action="stop", payload=None, session_id=SESSION, revision=0,
             client_id="phone", command_id="cmd"):
    return commands.MutationEnvelope(
        client_id=client_id, command_id=command_id,
        expected_session_id=session_id, expected_revision=revision,
        action=action, payload=payload or {})


class FakeWindow:
    def __init__(self, fence):
        self._portal_fence = fence
        self._closing = False
        self.busy = False
        self.session = SimpleNamespace(state=object())
        self.external = False
        self.tracker = SimpleNamespace(known=True, duration=100.0)
        self.device_state = "PLAYING"
        self._preview_path = None
        self._dlna_cancel = None
        self.calls = []
        self.volume_scale = SimpleNamespace(
            set_value=lambda value: self.calls.append(("volume", value)))

    def _device(self):
        return "TV"

    def _volume_control_available(self):
        return True

    def toggle_play(self):
        self.calls.append("play_pause")

    def stop_stream(self):
        self.calls.append("stop")

    def seek_to(self, value):
        self.calls.append(("seek", value))


def test_parse_envelope_returns_none_for_legacy_body():
    assert commands.parse_envelope({"action": "stop"}) is None


def test_parse_envelope_accepts_bounded_seek():
    body = {"client_id": "phone", "command_id": "cmd",
            "expected_session_id": SESSION, "expected_revision": 2,
            "action": "seek", "payload": {"value": 12.5}}
    parsed = commands.parse_envelope(body)
    assert parsed is not None
    assert parsed.action == "seek" and parsed.payload == {"value": 12.5}


@pytest.mark.parametrize("track_id", ["off", "t0123456789ab"])
def test_parse_envelope_accepts_opaque_audio_track(track_id):
    body = {"client_id": "phone", "command_id": "cmd",
            "expected_session_id": SESSION, "expected_revision": 2,
            "action": "audio_track", "payload": {"track_id": track_id}}
    parsed = commands.parse_envelope(body)
    assert parsed is not None
    assert parsed.action == "audio_track" and parsed.payload == {"track_id": track_id}


@pytest.mark.parametrize("body", [
    {"client_id": "phone"},
    {"client_id": "phone", "command_id": "cmd", "expected_session_id": SESSION,
     "expected_revision": 0, "action": "stop", "payload": {}, "extra": 1},
    {"client_id": "bad id", "command_id": "cmd", "expected_session_id": SESSION,
     "expected_revision": 0, "action": "stop", "payload": {}},
    {"client_id": "phone", "command_id": "x" * 200, "expected_session_id": SESSION,
     "expected_revision": 0, "action": "stop", "payload": {}},
    {"client_id": "phone", "command_id": "cmd", "expected_session_id": "abc",
     "expected_revision": 0, "action": "stop", "payload": {}},
    {"client_id": "phone", "command_id": "cmd", "expected_session_id": SESSION,
     "expected_revision": True, "action": "stop", "payload": {}},
    {"client_id": "phone", "command_id": "cmd", "expected_session_id": SESSION,
     "expected_revision": 0, "action": "cast", "payload": {}},
    {"client_id": "phone", "command_id": "cmd", "expected_session_id": SESSION,
     "expected_revision": 0, "action": "stop", "payload": {"value": 1}},
    {"client_id": "phone", "command_id": "cmd", "expected_session_id": SESSION,
     "expected_revision": 0, "action": "seek", "payload": {"value": float("nan")}},
    {"client_id": "phone", "command_id": "cmd", "expected_session_id": SESSION,
     "expected_revision": 0, "action": "volume", "payload": {"value": 101}},
])
def test_parse_envelope_rejects_invalid_bodies(body):
    with pytest.raises(commands.CommandError):
        commands.parse_envelope(body)


@pytest.mark.parametrize("track_id", [True, "1", "t0123", "tZZZZZZZZZZZZ", 1])
def test_parse_envelope_rejects_invalid_audio_track(track_id):
    body = {"client_id": "phone", "command_id": "cmd",
            "expected_session_id": SESSION, "expected_revision": 0,
            "action": "audio_track", "payload": {"track_id": track_id}}
    with pytest.raises(commands.CommandError) as error:
        commands.parse_envelope(body)
    assert error.value.status == 400


@pytest.mark.parametrize("track_id", ["off", "t0123456789ab"])
def test_parse_envelope_accepts_opaque_subtitle_track(track_id):
    body = {"client_id": "phone", "command_id": "cmd",
            "expected_session_id": SESSION, "expected_revision": 2,
            "action": "subtitle_track", "payload": {"track_id": track_id}}
    parsed = commands.parse_envelope(body)
    assert parsed is not None
    assert parsed.action == "subtitle_track" and parsed.payload == {"track_id": track_id}


@pytest.mark.parametrize("track_id", [True, "1", "t0123", "tZZZZZZZZZZZZ", 1])
def test_parse_envelope_rejects_invalid_subtitle_track(track_id):
    body = {"client_id": "phone", "command_id": "cmd",
            "expected_session_id": SESSION, "expected_revision": 0,
            "action": "subtitle_track", "payload": {"track_id": track_id}}
    with pytest.raises(commands.CommandError) as error:
        commands.parse_envelope(body)
    assert error.value.status == 400


@pytest.mark.parametrize("key,value", [
    ("picture_brightness", 0.2), ("picture_contrast", 1.2),
    ("picture_saturation", 0.5), ("picture_hue", -30.0)])
def test_parse_envelope_accepts_bounded_picture(key, value):
    body = {"client_id": "phone", "command_id": "cmd",
            "expected_session_id": SESSION, "expected_revision": 2,
            "action": "picture", "payload": {"key": key, "value": value}}
    parsed = commands.parse_envelope(body)
    assert parsed is not None
    assert parsed.action == "picture"
    assert parsed.payload == {"key": key, "value": float(value)}


@pytest.mark.parametrize("payload", [
    {"key": "picture_brightness", "value": 0.9},
    {"key": "picture_hue", "value": 400},
    {"key": "picture_contrast", "value": 0.4},
    {"key": "nope", "value": 0},
    {"key": ["picture_hue"], "value": 0},
    {"key": {"name": "picture_hue"}, "value": 0},
    {"key": "picture_contrast", "value": True},
    {"key": "picture_contrast", "value": "1"},
    {"key": "picture_hue", "value": 10**400},
    {"key": "picture_hue", "value": -(10**400)},
])
def test_parse_envelope_rejects_invalid_picture(payload):
    body = {"client_id": "phone", "command_id": "cmd",
            "expected_session_id": SESSION, "expected_revision": 0,
            "action": "picture", "payload": payload}
    with pytest.raises(commands.CommandError) as error:
        commands.parse_envelope(body)
    assert error.value.status == 400


@pytest.mark.parametrize("position", [10**400, -(10**400), 86401, -1])
def test_seek_out_of_range_is_a_safe_client_error(position):
    body = {"client_id": "phone", "command_id": "cmd",
            "expected_session_id": SESSION, "expected_revision": 0,
            "action": "seek", "payload": {"value": position}}
    with pytest.raises(commands.CommandError) as error:
        commands.parse_envelope(body)
    assert error.value.status == 400


@pytest.mark.parametrize("position", [0, 86400])
def test_seek_range_boundaries_are_accepted(position):
    body = {"client_id": "phone", "command_id": "cmd",
            "expected_session_id": SESSION, "expected_revision": 0,
            "action": "seek", "payload": {"value": position}}
    assert commands.parse_envelope(body).payload == {"value": float(position)}


def test_fence_rotates_when_media_generation_changes():
    state = {"film": "A", "device": "TV"}
    fence = commands.CommandFence(
        generation=lambda: state["film"], owner=lambda: state["device"])
    session, revision, _ = fence.snapshot()
    state["film"] = "B"
    with pytest.raises(commands.CommandError) as error:
        fence.check(session, revision, owner="TV")
    assert error.value.status == 409
    new_session, new_revision, _ = fence.snapshot()
    fence.check(new_session, new_revision, owner="TV")


def test_fence_rotates_when_owner_changes():
    state = {"device": "TV"}
    fence = commands.CommandFence(owner=lambda: state["device"])
    session, revision, _ = fence.snapshot()
    state["device"] = "Other TV"
    with pytest.raises(commands.CommandError):
        fence.check(session, revision, owner="Other TV")
    new_session, new_revision, _ = fence.snapshot()
    fence.check(new_session, new_revision, owner="Other TV")


def test_fence_rejects_stale_generation_and_foreign_owner():
    fence = commands.CommandFence(clock=Clock())
    session_id, revision, _ = fence.snapshot()
    fence.rotate(owner="TV")
    with pytest.raises(commands.CommandError) as error:
        fence.check(session_id, revision)
    assert error.value.status == 409 and error.value.revision == 1
    new_session, new_revision, _ = fence.snapshot()
    fence.check(new_session, new_revision, owner="TV")
    with pytest.raises(commands.CommandError):
        fence.check(new_session, new_revision, owner="Other TV")


def test_duplicate_command_returns_original_receipt_and_altered_replay_fails():
    fence = commands.CommandFence()
    calls = []

    def dispatch(item):
        calls.append(item)
        return commands.CommandReceipt(item.command_id, SESSION, 0, "accepted")

    dispatcher = commands.CommandDispatcher(dispatch, fence=fence)
    try:
        first = envelope(action="seek", payload={"value": 1})
        one = dispatcher.execute(first)
        two = dispatcher.execute(first)
        assert one == two and len(calls) == 1
        altered = envelope(action="seek", payload={"value": 2})
        with pytest.raises(commands.CommandError) as error:
            dispatcher.execute(altered)
        assert error.value.status == 409 and len(calls) == 1
    finally:
        dispatcher.close()


def test_concurrent_duplicate_waits_for_original_receipt():
    fence = commands.CommandFence()
    started = threading.Event()
    release = threading.Event()
    calls = []

    def dispatch(item):
        calls.append(item)
        started.set()
        assert release.wait(2)
        return commands.CommandReceipt(item.command_id, SESSION, 0, "accepted")

    dispatcher = commands.CommandDispatcher(dispatch, fence=fence)
    try:
        item = envelope()
        results = []
        errors = []

        def run():
            try:
                results.append(dispatcher.execute(item))
            except Exception as exc:  # pragma: no cover - asserted below
                errors.append(exc)

        first = threading.Thread(target=run)
        first.start()
        assert started.wait(2)
        second = threading.Thread(target=run)
        second.start()
        time.sleep(0.05)
        assert len(calls) == 1
        release.set()
        first.join(2)
        second.join(2)
        assert not errors and len(results) == 2 and results[0] == results[1]
    finally:
        dispatcher.close()


def test_concurrent_distinct_commands_are_serialized():
    fence = commands.CommandFence()
    active = 0
    peak = 0
    order = []
    lock = threading.Lock()

    def dispatch(item):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            order.append(item.command_id)
        time.sleep(0.02)
        with lock:
            active -= 1
        return commands.CommandReceipt(item.command_id, SESSION, 0, "accepted")

    dispatcher = commands.CommandDispatcher(dispatch, fence=fence, per_client_cap=8)
    try:
        threads = [threading.Thread(target=dispatcher.execute,
                                    args=(envelope(command_id=f"c{i}"),))
                   for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(3)
        assert peak == 1
        assert len(order) == 8
    finally:
        dispatcher.close()


def test_timed_out_command_never_returns_success():
    fence = commands.CommandFence()

    def dispatch(_item):
        raise commands.CommandError(503, "SmoothCast did not respond in time")

    dispatcher = commands.CommandDispatcher(dispatch, fence=fence)
    try:
        with pytest.raises(commands.CommandError) as error:
            dispatcher.execute(envelope())
        assert error.value.status == 503
        with pytest.raises(commands.CommandError):
            dispatcher.execute(envelope())
    finally:
        dispatcher.close()


def test_receipt_cache_expires_and_is_bounded():
    clock = Clock()
    fence = commands.CommandFence(clock=clock)
    calls = []

    def dispatch(item):
        calls.append(item.command_id)
        return commands.CommandReceipt(item.command_id, SESSION, 0, "accepted")

    dispatcher = commands.CommandDispatcher(dispatch, fence=fence, clock=clock,
                                            ttl=10.0, capacity=2)
    try:
        for index in range(3):
            dispatcher.execute(envelope(command_id=f"c{index}"))
        assert len(calls) == 3
        dispatcher.execute(envelope(command_id="c0"))
        assert calls.count("c0") == 2
        clock.now = 11.0
        dispatcher.execute(envelope(command_id="c2"))
        assert calls.count("c2") == 2
    finally:
        dispatcher.close()


@pytest.mark.parametrize("action,payload,expected", [
    ("play_pause", {}, ["play_pause"]),
    ("stop", {}, ["stop"]),
    ("seek", {"value": 12.5}, [("seek", 12.5)]),
    ("volume", {"value": 40}, [("volume", 40)]),
])
def test_run_mutation_applies_valid_actions(action, payload, expected):
    fence = commands.CommandFence()
    window = FakeWindow(fence)
    session_id, revision, _ = fence.snapshot()
    receipt = commands.run_mutation(
        window, fence, envelope(action=action, payload=payload,
                                session_id=session_id, revision=revision))
    assert window.calls == expected
    assert receipt.command_id == "cmd"


def test_run_mutation_applies_audio_track_to_the_fenced_current_media():
    fence = commands.CommandFence()
    window = FakeWindow(fence)
    window.session = SimpleNamespace(
        state=SimpleNamespace(file="/media/movie.mkv", audio_track_index=0), mode="transcode")
    window.media = SimpleNamespace(
        path="/media/movie.mkv", audio_streams=[SimpleNamespace(index=0, label="English"),
                                                  SimpleNamespace(index=1, label="French")])
    selected = []
    window._apply_audio_track_choice = lambda index: selected.append(index) or True
    session_id, revision, _ = fence.snapshot()

    receipt = commands.run_mutation(
        window, fence, envelope(action="audio_track", payload={"track_id": track_choices.track_id(
                                    "/media/movie.mkv", session_id, "audio", 1)},
                                session_id=session_id, revision=revision))

    assert selected == [1]
    assert receipt.command_id == "cmd"
    assert "Soundtrack change requested" in receipt.message


@pytest.mark.parametrize("change", ["external", "busy", "dlna", "different_media"])
def test_run_mutation_rejects_audio_track_when_current_media_is_not_selectable(change):
    fence = commands.CommandFence()
    window = FakeWindow(fence)
    window.session = SimpleNamespace(
        state=SimpleNamespace(file="/media/movie.mkv", audio_track_index=0), mode="transcode")
    window.media = SimpleNamespace(
        path="/media/movie.mkv", audio_streams=[SimpleNamespace(index=0, label="English")])
    selected = []
    window._apply_audio_track_choice = lambda index: selected.append(index) or True
    if change == "external":
        window.external = True
    elif change == "busy":
        window.busy = True
    elif change == "dlna":
        window.session.mode = "dlna"
    else:
        window.media.path = "/media/other.mkv"
    session_id, revision, _ = fence.snapshot()

    with pytest.raises(commands.CommandError) as error:
        commands.run_mutation(
            window, fence, envelope(action="audio_track", payload={"track_id": track_choices.track_id(
                                        "/media/movie.mkv", session_id, "audio", 0)},
                                    session_id=session_id, revision=revision))

    assert error.value.status == 409
    assert selected == []


def test_run_mutation_applies_subtitle_track_to_the_fenced_current_media():
    fence = commands.CommandFence()
    window = FakeWindow(fence)
    window.session = SimpleNamespace(
        state=SimpleNamespace(file="/media/movie.mkv", embedded_subtitle_index=0), mode="transcode")
    window.media = SimpleNamespace(
        path="/media/movie.mkv",
        subtitle_tracks=[SimpleNamespace(index=0, is_supported=True, label="English")])
    selected = []
    window._apply_subtitle_track_choice = lambda index: selected.append(index) or True
    session_id, revision, _ = fence.snapshot()

    receipt = commands.run_mutation(
        window, fence, envelope(action="subtitle_track", payload={"track_id": track_choices.track_id(
                                    "/media/movie.mkv", session_id, "subtitle", 0)},
                                session_id=session_id, revision=revision))

    assert selected == [0]
    assert receipt.command_id == "cmd"
    assert "Subtitle-track change requested" in receipt.message


@pytest.mark.parametrize("change", ["external", "busy", "dlna", "different_media"])
def test_run_mutation_rejects_subtitle_track_when_current_media_is_not_selectable(change):
    fence = commands.CommandFence()
    window = FakeWindow(fence)
    window.session = SimpleNamespace(
        state=SimpleNamespace(file="/media/movie.mkv", embedded_subtitle_index=0), mode="transcode")
    window.media = SimpleNamespace(
        path="/media/movie.mkv",
        subtitle_tracks=[SimpleNamespace(index=0, is_supported=True, label="English")])
    selected = []
    window._apply_subtitle_track_choice = lambda index: selected.append(index) or True
    if change == "external":
        window.external = True
    elif change == "busy":
        window.busy = True
    elif change == "dlna":
        window.session.mode = "dlna"
    else:
        window.media.path = "/media/other.mkv"
    session_id, revision, _ = fence.snapshot()

    with pytest.raises(commands.CommandError) as error:
        commands.run_mutation(
            window, fence, envelope(action="subtitle_track", payload={"track_id": track_choices.track_id(
                                        "/media/movie.mkv", session_id, "subtitle", 0)},
                                    session_id=session_id, revision=revision))

    assert error.value.status == 409
    assert selected == []


def test_run_mutation_applies_picture_to_the_fenced_current_media():
    fence = commands.CommandFence()
    window = FakeWindow(fence)
    window.session = SimpleNamespace(
        state=SimpleNamespace(file="/media/movie.mkv"), mode="transcode")
    window.media = SimpleNamespace(path="/media/movie.mkv")
    applied = []
    window._apply_picture_choice = lambda key, value: applied.append((key, value)) or True
    session_id, revision, _ = fence.snapshot()

    receipt = commands.run_mutation(
        window, fence, envelope(action="picture",
                                payload={"key": "picture_hue", "value": 30.0},
                                session_id=session_id, revision=revision))

    assert applied == [("picture_hue", 30.0)]
    assert receipt.command_id == "cmd"
    assert "Picture change requested" in receipt.message


@pytest.mark.parametrize("change", ["external", "busy", "dlna", "different_media"])
def test_run_mutation_rejects_picture_when_current_media_is_not_selectable(change):
    fence = commands.CommandFence()
    window = FakeWindow(fence)
    window.session = SimpleNamespace(
        state=SimpleNamespace(file="/media/movie.mkv"), mode="transcode")
    window.media = SimpleNamespace(path="/media/movie.mkv")
    applied = []
    window._apply_picture_choice = lambda key, value: applied.append((key, value)) or True
    if change == "external":
        window.external = True
    elif change == "busy":
        window.busy = True
    elif change == "dlna":
        window.session.mode = "dlna"
    else:
        window.media.path = "/media/other.mkv"
    session_id, revision, _ = fence.snapshot()

    with pytest.raises(commands.CommandError) as error:
        commands.run_mutation(
            window, fence, envelope(action="picture",
                                    payload={"key": "picture_hue", "value": 0.0},
                                    session_id=session_id, revision=revision))

    assert error.value.status == 409
    assert applied == []


def test_run_mutation_rejects_stale_session_before_effects():
    fence = commands.CommandFence()
    window = FakeWindow(fence)
    old_session, old_revision, _ = fence.snapshot()
    fence.rotate(owner="TV")
    with pytest.raises(commands.CommandError) as error:
        commands.run_mutation(window, fence,
                              envelope(session_id=old_session, revision=old_revision))
    assert error.value.status == 409 and window.calls == []


def test_run_mutation_rejects_foreign_owner_before_effects():
    fence = commands.CommandFence()
    fence.rotate(owner="Other TV")
    window = FakeWindow(fence)
    session_id, revision, _ = fence.snapshot()
    with pytest.raises(commands.CommandError):
        commands.run_mutation(window, fence,
                              envelope(session_id=session_id, revision=revision))
    assert window.calls == []


def test_run_mutation_rejects_busy_or_closing_before_effects():
    fence = commands.CommandFence()
    window = FakeWindow(fence)
    session_id, revision, _ = fence.snapshot()
    window.busy = True
    with pytest.raises(commands.CommandError) as error:
        commands.run_mutation(window, fence,
                              envelope(session_id=session_id, revision=revision))
    assert error.value.status == 409 and window.calls == []
    window.busy = False
    window._closing = True
    with pytest.raises(commands.CommandError) as error:
        commands.run_mutation(window, fence,
                              envelope(session_id=session_id, revision=revision))
    assert error.value.status == 503 and window.calls == []


def test_reordered_commands_cannot_touch_the_new_generation():
    fence = commands.CommandFence()
    window = FakeWindow(fence)
    old_session, old_revision, _ = fence.snapshot()
    fence.rotate(owner="TV")
    new_session, new_revision, _ = fence.snapshot()
    commands.run_mutation(window, fence,
                          envelope(command_id="new", session_id=new_session,
                                   revision=new_revision))
    with pytest.raises(commands.CommandError):
        commands.run_mutation(window, fence,
                              envelope(command_id="old", session_id=old_session,
                                       revision=old_revision))
    assert window.calls == ["stop"]


def test_dispatcher_rejects_when_queue_is_full():
    fence = commands.CommandFence()
    started = threading.Event()
    release = threading.Event()

    def apply(_item):
        started.set()
        assert release.wait(2)
        return commands.CommandReceipt("one", SESSION, 0, "ok")

    dispatcher = commands.CommandDispatcher(apply, fence=fence, queue_capacity=1)
    try:
        first = threading.Thread(target=dispatcher.execute,
                                 args=(envelope(command_id="one"),))
        first.start()
        assert started.wait(2)
        with pytest.raises(commands.CommandError) as error:
            dispatcher.execute(envelope(command_id="two"))
        assert error.value.status == 503
        release.set()
        first.join(2)
    finally:
        dispatcher.close()


def test_precheck_rejects_before_dispatch():
    fence = commands.CommandFence(owner=lambda: "TV")
    session_id, revision, _owner = fence.snapshot()
    item = envelope(session_id=session_id, revision=revision)
    commands.precheck(FakeWindow(fence), fence, item)
    closed = FakeWindow(fence)
    closed._closing = True
    with pytest.raises(commands.CommandError) as error:
        commands.precheck(closed, fence, item)
    assert error.value.status == 503
    with pytest.raises(commands.CommandError) as error:
        commands.precheck(FakeWindow(fence), None, item)
    assert error.value.status == 503
    foreign = FakeWindow(fence)
    foreign._device = lambda: "Other TV"
    with pytest.raises(commands.CommandError) as error:
        commands.precheck(foreign, fence, item)
    assert error.value.status == 409


def test_participant_buckets_limit_a_flood_without_starving_other_guests():
    clock = Clock()
    limiter = commands.ParticipantRateLimiter(clock=clock)
    allowed = sum(limiter.retry_after("noisy", "mutation") == 0 for _ in range(500))
    assert allowed == 12  # whole flood arrived in a single simulated second
    assert limiter.retry_after("noisy", "mutation") > 0
    assert limiter.retry_after("quiet", "mutation") == 0
    assert limiter.retry_after("noisy", "read") == 0
    clock.now += 1
    assert sum(limiter.retry_after("noisy", "mutation") == 0 for _ in range(7)) == 6


def test_rate_limiter_bounds_memory_and_does_not_trust_clock_going_backwards():
    clock = Clock()
    limiter = commands.ParticipantRateLimiter(
        clock=clock, limits={"read": (1.0, 2.0)}, max_buckets=3,
    )
    for i in range(100):
        assert limiter.retry_after(str(i), "read") == 0
    assert len(limiter._buckets) == 3
    assert limiter.retry_after("99", "read") > 0
    clock.now = -10
    assert limiter.retry_after("99", "read") > 0
    clock.now = 1
    assert limiter.retry_after("99", "read") == 0


def test_per_participant_command_cap_preserves_a_second_guests_admission():
    fence = commands.CommandFence()
    running = threading.Event()
    release = threading.Event()
    completed = []
    failures = []

    def dispatch(item):
        if item.client_id == "flood0":
            running.set()
            assert release.wait(30)
        completed.append(item.client_id)
        return commands.CommandReceipt(item.command_id, SESSION, 0, "ok")

    dispatcher = commands.CommandDispatcher(
        dispatch, fence=fence, queue_capacity=2, per_client_cap=1,
    )
    try:
        def first():
            try:
                dispatcher.execute(envelope(client_id="flood0", command_id="a"),
                                   participant_key="same-guest")
            except Exception as exc:
                failures.append(exc)

        thread = threading.Thread(target=first)
        thread.start()
        assert running.wait(30)
        for i in range(500):
            # A guest cannot evade the cap by supplying fresh envelope client_ids.
            with pytest.raises(commands.CommandError) as exc:
                dispatcher.execute(envelope(client_id=f"flood{i+1}", command_id=f"c{i}"),
                                   participant_key="same-guest")
            assert exc.value.status == 429
        other = threading.Thread(target=lambda: dispatcher.execute(
            envelope(client_id="quiet", command_id="b"), participant_key="quiet-guest"))
        other.start()
        release.set()
        thread.join(30)
        other.join(30)
        assert not thread.is_alive() and not other.is_alive()
        assert not failures
        assert completed == ["flood0", "quiet"]
    finally:
        release.set()
        dispatcher.close()

@pytest.mark.parametrize("cancel_attribute", ["_dlna_cancel", "_restart_token"])
def test_busy_cancellable_operation_accepts_stop_but_not_other_transport(cancel_attribute):
    fence = commands.CommandFence()
    window = FakeWindow(fence)
    window.busy = True
    setattr(window, cancel_attribute, object())
    session_id, revision, _ = fence.snapshot()
    for action in ("play_pause", "seek"):
        with pytest.raises(commands.CommandError) as error:
            commands.run_mutation(window, fence, envelope(
                action=action, session_id=session_id, revision=revision))
        assert error.value.status == 409
    assert window.calls == []
    receipt = commands.run_mutation(window, fence, envelope(
        action="stop", session_id=session_id, revision=revision))
    assert "Stop requested" in receipt.message
    assert window.calls == ["stop"]


def test_authenticated_participants_have_independent_command_receipts():
    fence = commands.CommandFence()
    calls = []

    def dispatch(item):
        calls.append(item)
        return commands.CommandReceipt(item.command_id, SESSION, 0, str(len(calls)))

    dispatcher = commands.CommandDispatcher(dispatch, fence=fence)
    try:
        first = envelope(action="seek", payload={"value": 1})
        altered = envelope(action="seek", payload={"value": 2})
        alice = dispatcher.execute(first, participant_key="alice")
        bob = dispatcher.execute(altered, participant_key="bob")
        assert alice.message == "1" and bob.message == "2"
        assert dispatcher.execute(first, participant_key="alice") == alice
        assert dispatcher.execute(altered, participant_key="bob") == bob
        with pytest.raises(commands.CommandError) as error:
            dispatcher.execute(altered, participant_key="alice")
        assert error.value.status == 409
        assert len(calls) == 2
    finally:
        dispatcher.close()


def test_authenticated_participant_cannot_replay_another_participants_failure():
    fence = commands.CommandFence()
    calls = []

    def dispatch(item):
        calls.append(item)
        if len(calls) == 1:
            raise commands.CommandError(409, "Original command rejected")
        return commands.CommandReceipt(item.command_id, SESSION, 0, "accepted")

    dispatcher = commands.CommandDispatcher(dispatch, fence=fence)
    try:
        item = envelope()
        with pytest.raises(commands.CommandError):
            dispatcher.execute(item, participant_key="alice")
        assert dispatcher.execute(item, participant_key="bob").message == "accepted"
        with pytest.raises(commands.CommandError):
            dispatcher.execute(item, participant_key="alice")
        assert len(calls) == 2
    finally:
        dispatcher.close()


def test_authenticated_and_unscoped_receipts_do_not_collide():
    calls = []

    def dispatch(item):
        calls.append(item)
        return commands.CommandReceipt(item.command_id, SESSION, 0, str(len(calls)))

    dispatcher = commands.CommandDispatcher(dispatch, fence=commands.CommandFence())
    try:
        item = envelope(client_id="phone")
        unscoped = dispatcher.execute(item)
        authenticated = dispatcher.execute(item, participant_key="phone")
        assert unscoped.message == "1" and authenticated.message == "2"
        assert dispatcher.execute(item) == unscoped
        assert dispatcher.execute(item, participant_key="phone") == authenticated
        assert len(calls) == 2
    finally:
        dispatcher.close()


# --- Room lip-sync (audio delay) envelope, #2036 -----------------------------


def _audio_window(*, mode="transcode", path="/media/movie.mkv", busy=False,
                  external=False, session_path=None):
    """A window whose audio nudge stores the value exactly as the desktop does."""
    fence = commands.CommandFence()
    window = FakeWindow(fence)
    window.session = SimpleNamespace(
        state=SimpleNamespace(file=session_path if session_path is not None else path),
        mode=mode)
    window.media = SimpleNamespace(path=path)
    window.cfg = {}
    window.external = external
    window.busy = busy

    def adjust(direction):
        window.calls.append(("audio_delay", direction))
        default = window.cfg.get("audio_sync_ms", 0)
        current = audio_delay.get(window.cfg, path, default)
        if direction == 0:
            audio_delay.put(window.cfg, path, 0)
        else:
            stored = audio_delay.step(current, direction)
            audio_delay.put(window.cfg, path, stored, default_ms=default)

    window._adjust_audio_delay = adjust
    return window, fence


@pytest.mark.parametrize("direction", [-1, 0, 1])
def test_parse_envelope_accepts_bounded_audio_delay(direction):
    body = {"client_id": "phone", "command_id": "cmd",
            "expected_session_id": SESSION, "expected_revision": 2,
            "action": "audio_delay", "payload": {"value": direction}}
    parsed = commands.parse_envelope(body)
    assert parsed is not None
    assert parsed.action == "audio_delay"
    assert parsed.payload == {"value": direction}


@pytest.mark.parametrize("payload", [
    {},
    {"value": 2},
    {"value": -2},
    {"value": True},
    {"value": 1.0},
    {"value": "1"},
])
def test_parse_envelope_rejects_invalid_audio_delay(payload):
    body = {"client_id": "phone", "command_id": "cmd",
            "expected_session_id": SESSION, "expected_revision": 0,
            "action": "audio_delay", "payload": payload}
    with pytest.raises(commands.CommandError) as error:
        commands.parse_envelope(body)
    assert error.value.status == 400


def test_audio_delay_ignores_unrelated_payload_values():
    """The legacy solo shape forwards unrelated body keys, so extra values stay inert."""
    body = {"client_id": "phone", "command_id": "cmd",
            "expected_session_id": SESSION, "expected_revision": 0,
            "action": "audio_delay", "payload": {"value": 1, "queue_command_id": "q1"}}
    parsed = commands.parse_envelope(body)
    assert parsed is not None
    assert parsed.payload == {"value": 1}


def test_audio_delay_steps_the_per_film_value_earlier_and_later():
    window, fence = _audio_window()
    session_id, revision, _ = fence.snapshot()

    receipt = commands.run_mutation(
        window, fence, envelope(action="audio_delay", payload={"value": 1},
                                session_id=session_id, revision=revision))
    assert window.calls == [("audio_delay", 1)]
    assert audio_delay.get(window.cfg, "/media/movie.mkv") == 50
    assert audio_delay.label(50) in receipt.message
    assert receipt.command_id == "cmd"

    session_id, revision, _ = fence.snapshot()
    commands.run_mutation(
        window, fence, envelope(command_id="cmd-2", action="audio_delay",
                                payload={"value": -1},
                                session_id=session_id, revision=revision))
    assert audio_delay.get(window.cfg, "/media/movie.mkv") == 0


def test_audio_delay_reset_reports_the_saved_value():
    window, fence = _audio_window()
    audio_delay.put(window.cfg, "/media/movie.mkv", 150)
    session_id, revision, _ = fence.snapshot()

    receipt = commands.run_mutation(
        window, fence, envelope(action="audio_delay", payload={"value": 0},
                                session_id=session_id, revision=revision))

    assert window.calls == [("audio_delay", 0)]
    assert audio_delay.get(window.cfg, "/media/movie.mkv") == 0
    assert "Off" in receipt.message


def test_audio_delay_message_matches_where_the_timing_applies():
    direct, fence = _audio_window(mode="direct")
    session_id, revision, _ = fence.snapshot()
    receipt = commands.run_mutation(
        direct, fence, envelope(action="audio_delay", payload={"value": 1},
                                session_id=session_id, revision=revision))
    assert "applies the next time you cast" in receipt.message

    idle, idle_fence = _audio_window()
    idle.session = None
    session_id, revision, _ = idle_fence.snapshot()
    receipt = commands.run_mutation(
        idle, idle_fence, envelope(action="audio_delay", payload={"value": 1},
                                   session_id=session_id, revision=revision))
    # The film comes from the selected media when nothing owns the receiver.
    assert audio_delay.get(idle.cfg, "/media/movie.mkv") == 50
    assert "applies the next time you cast" in receipt.message

    live, live_fence = _audio_window()
    session_id, revision, _ = live_fence.snapshot()
    receipt = commands.run_mutation(
        live, live_fence, envelope(action="audio_delay", payload={"value": 1},
                                   session_id=session_id, revision=revision))
    assert "requested; the dashboard will refresh" in receipt.message


@pytest.mark.parametrize("change", ["external", "busy", "no_film"])
def test_run_mutation_rejects_audio_delay_when_unavailable(change):
    window, fence = _audio_window()
    if change == "no_film":
        window.session = None
        window.media = None
    else:
        setattr(window, change, True)
    applied = []
    window._adjust_audio_delay = applied.append
    session_id, revision, _ = fence.snapshot()

    with pytest.raises(commands.CommandError) as error:
        commands.run_mutation(
            window, fence, envelope(action="audio_delay", payload={"value": 1},
                                    session_id=session_id, revision=revision))

    assert error.value.status == 409
    assert applied == []
    assert window.cfg == {}


def test_run_mutation_rejects_a_stale_audio_delay_command():
    window, fence = _audio_window()
    applied = []
    window._adjust_audio_delay = applied.append

    with pytest.raises(commands.CommandError) as error:
        commands.run_mutation(
            window, fence, envelope(action="audio_delay", payload={"value": 1},
                                    session_id=SESSION,
                                    revision=fence.snapshot()[1] + 1))

    assert error.value.status == 409
    assert applied == []


def test_audio_sync_capabilities_publish_the_capability_and_the_saved_value():
    window, _fence = _audio_window()
    window.cfg["audio_sync_ms"] = 150
    assert commands.audio_sync_capabilities(window) == (True, 150)
    audio_delay.put(window.cfg, "/media/movie.mkv", -250)
    assert commands.audio_sync_capabilities(window) == (True, -250)

    window.busy = True
    assert commands.audio_sync_capabilities(window) == (False, -250)
    window.busy = False
    window.external = True
    assert commands.audio_sync_capabilities(window) == (False, -250)


def test_audio_delay_nudge_uses_and_reports_default_until_film_override_exists():
    window, fence = _audio_window()
    window.cfg["audio_sync_ms"] = 150
    session_id, revision, _ = fence.snapshot()
    receipt = commands.run_mutation(
        window, fence, envelope(action="audio_delay", payload={"value": 1},
                                session_id=session_id, revision=revision))
    assert audio_delay.get(window.cfg, "/media/movie.mkv", 150) == 200
    assert "+0.2 s" in receipt.message


def test_audio_delay_target_prefers_the_playing_film_over_the_selection():
    window, _fence = _audio_window(session_path="/media/playing.mkv",
                                   path="/media/selected.mkv")
    assert commands.audio_delay_target(window) == "/media/playing.mkv"
    window.session = None
    assert commands.audio_delay_target(window) == "/media/selected.mkv"
    window.media = None
    window._preview_path = "/media/preview.mkv"
    assert commands.audio_delay_target(window) == "/media/preview.mkv"


def test_parse_envelope_accepts_picture_reset_only_when_true():
    body = {"client_id": "phone", "command_id": "cmd", "expected_session_id": SESSION,
            "expected_revision": 2, "action": "picture", "payload": {"reset": True}}
    assert commands.parse_envelope(body).payload == {"reset": True}
    body["payload"] = {"reset": "yes"}
    with pytest.raises(commands.CommandError):
        commands.parse_envelope(body)


def test_reset_picture_drops_only_the_current_films_preset(monkeypatch):
    from types import SimpleNamespace

    import av_picture_choice

    saved = []
    monkeypatch.setattr(av_picture_choice, "save_config", lambda cfg: saved.append(dict(cfg)))
    restarted = []
    w = SimpleNamespace(
        _syncing=False, external=False, busy=False,
        media=SimpleNamespace(path="/m/a.mkv", duration=60.0),
        session=SimpleNamespace(state=SimpleNamespace(file="/m/a.mkv"), mode="hls"),
        cfg={"picture_by_file": {"/m/a.mkv": {"picture_hue": 30.0}, "/m/b.mkv": {"picture_hue": 5.0}}},
        tracker=SimpleNamespace(value=lambda: 12.0, device_update=lambda *a: None),
        _refresh_controls=lambda: None, toast=lambda *_: None,
        _restart_at=lambda session, position: restarted.append(position))
    assert av_picture_choice.reset_picture(w) is True
    assert w.cfg["picture_by_file"] == {"/m/b.mkv": {"picture_hue": 5.0}} and restarted == [12.0]
    w.busy = False
    assert av_picture_choice.reset_picture(w) is True and restarted == [12.0]  # already original: no restart
    w.session.mode = "dlna"
    assert av_picture_choice.reset_picture(w) is False
