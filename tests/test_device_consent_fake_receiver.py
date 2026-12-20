"""Idle, standby and unknown receivers get no unsolicited LOAD, LAUNCH or CEC (#5291).

A loopback fake receiver is observed by the real backend while the autonext finish
plan, the idle slate guard and the local-preview page are exercised. Only
read-only CASTV2 traffic may reach the fake; no real receiver or GUI is used.
"""
from __future__ import annotations

import pathlib
import re
import uuid
from types import SimpleNamespace

import pychromecast
import pytest

import cast_receiver_port
import idle_slate
import receiver_watch as rw
from fakecast import FakeCastReceiver
from fakecast.receiver import NS_CONNECTION, NS_HEARTBEAT, NS_MEDIA, NS_RECEIVER
from pychromecast_backend import PyChromecastBackend
from test_fakecast_protocol import wait_for

READ_ONLY = {
    (NS_CONNECTION, "CONNECT"), (NS_CONNECTION, "CLOSE"),
    (NS_HEARTBEAT, "PING"), (NS_HEARTBEAT, "PONG"),
    (NS_RECEIVER, "GET_STATUS"), (NS_MEDIA, "GET_STATUS"),
}
SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
CFG_AUTONEXT = {"autonext": True}
QUEUE = ["a", "b"]


def _observe(receiver):
    cast = pychromecast.get_chromecast_from_host(
        (receiver.host, receiver.port, uuid.uuid4(), receiver.profile, "Idle TV"),
        tries=1, retry_wait=.1, timeout=1)
    backend = PyChromecastBackend(discover=lambda *, callback, **_k: (
        callback(cast), SimpleNamespace(stop_discovery=lambda: None))[1])
    backend.scan(timeout=0)
    cast.wait(timeout=2)
    updates = []
    unsubscribe = backend.subscribe("Idle TV", updates.append)
    backend._refresh_status(str(cast.uuid))
    assert wait_for(lambda: updates), "no status observed"
    return backend, cast, unsubscribe, updates


@pytest.mark.parametrize("app_id,state", [(None, "IDLE"), (None, "UNKNOWN"),
                                          ("E8C28D3C", "IDLE")])
def test_idle_unknown_receivers_get_only_read_only_traffic(app_id, state):
    with FakeCastReceiver(profile="generic", advertise=False) as receiver:
        with receiver._lock:
            receiver._app_id = app_id
            receiver._media_state = state
        backend, _cast, unsubscribe, updates = _observe(receiver)
        try:
            info = updates[-1]
            # Finish plan with autonext on: nothing armed means nothing is chosen
            # or loaded; an idle receiver is never an outcome of ours.
            events = []
            watch = rw.ReceiverWatch(events.append)
            assert watch.feed(info) is None and events == []
            assert rw.next_item("a", QUEUE, CFG_AUTONEXT) == "b"  # plan only; no I/O
            unsubscribe()
        finally:
            backend.close()
        assert wait_for(lambda: not receiver._clients), "sender still connected"
        with receiver._lock:
            observed = {(ns, data.get("type")) for ns, data in receiver.calls}
            assert receiver._app_id == app_id
        assert observed <= READ_ONLY, observed - READ_ONLY


def test_foreign_app_takeover_is_lost_and_never_advances_autonext():
    """The real Cast status path must not treat a takeover as our finish."""
    own_media = "http://127.0.0.1:5000/ours.mp4"
    foreign_media = "http://127.0.0.1:5001/foreign.mp4"
    with FakeCastReceiver(profile="generic", advertise=False) as receiver:
        with receiver._lock:
            receiver._app_id = "CC1AD845"
            receiver._media_state = "PLAYING"
            receiver._content_id = own_media
        backend, cast, unsubscribe, updates = _observe(receiver)
        events = []
        watch = rw.ReceiverWatch(events.append)
        try:
            watch.arm("a")
            assert wait_for(lambda: any(
                update.get("content_id") == own_media for update in updates
            )), "our initial media status was not observed"
            own_status = next(
                update for update in reversed(updates)
                if update.get("content_id") == own_media
            )
            watch.feed(own_status)
            assert events == []

            with receiver._lock:
                receiver._app_id = "233637DE"
                receiver._media_state = "PLAYING"
                receiver._content_id = foreign_media
            before = len(updates)
            backend._refresh_status(str(cast.uuid))
            assert wait_for(lambda: any(
                update.get("content_id") == foreign_media for update in updates[before:]
            )), "takeover media status was not observed"
            foreign_status = next(
                update for update in reversed(updates[before:])
                if update.get("content_id") == foreign_media
            )
            event = watch.feed(foreign_status)
            assert event is not None and event.kind == rw.LOST
            assert "Another app took over" in event.detail
            assert [item.kind for item in events] == [rw.LOST]
            assert rw.next_item("a", QUEUE, CFG_AUTONEXT) == "b"  # plan only; no LOAD
            unsubscribe()
        finally:
            backend.close()
        assert wait_for(lambda: not receiver._clients), "sender still connected"
        with receiver._lock:
            observed = {(namespace, data.get("type")) for namespace, data in receiver.calls}
            assert receiver._app_id == "233637DE"
            assert receiver._content_id == foreign_media
        assert observed <= READ_ONLY, observed - READ_ONLY


@pytest.mark.parametrize("app_id,state", [(None, "IDLE"), ("233637DE", "PLAYING")])
def test_cast_receiver_port_connect_is_passive_for_idle_or_foreign_receiver(
    app_id, state, monkeypatch,
):
    """The product attach path may observe a TV, but cannot wake or take it over."""
    selected_backends = []
    monkeypatch.setattr(cast_receiver_port.castctl, "set_backend", selected_backends.append)
    monkeypatch.setattr(cast_receiver_port.castctl, "set_cast_helper", lambda _helper: None)
    with FakeCastReceiver(profile="generic", advertise=False) as receiver:
        with receiver._lock:
            receiver._app_id = app_id
            receiver._media_state = state
        port = cast_receiver_port.CastReceiverPort(
            f"{receiver.host}:{receiver.port}",
            backend_factory=lambda discover: PyChromecastBackend(discover=discover),
        )
        try:
            assert port.connect() == f"{receiver.host}:{receiver.port}"
            assert len(selected_backends) == 1
        finally:
            port.close()
        assert wait_for(lambda: not receiver._clients), "sender still connected"
        with receiver._lock:
            observed = {(namespace, data.get("type")) for namespace, data in receiver.calls}
            assert receiver._app_id == app_id
            assert receiver._media_state == state
        assert observed <= READ_ONLY, observed - READ_ONLY


def test_unreachable_receiver_connect_fails_closed_without_installing_cast_helpers(monkeypatch):
    """An offline target cannot become the process-wide playback destination."""
    selected_backends, helpers, closed = [], [], []
    monkeypatch.setattr(cast_receiver_port.castctl, "set_backend", selected_backends.append)
    monkeypatch.setattr(cast_receiver_port.castctl, "set_cast_helper", helpers.append)

    class OfflineBackend:
        def scan(self, *, timeout):
            assert timeout == 0
            return []

        def close(self):
            closed.append(True)

    port = cast_receiver_port.CastReceiverPort(
        "127.0.0.1:8009", backend_factory=lambda _discover: OfflineBackend(),
    )
    with pytest.raises(OSError, match="did not answer"):
        port.connect()

    assert closed == [True]
    assert selected_backends == [] and helpers == []
    assert not port._routing_bound


@pytest.mark.parametrize("info", [
    {"app_id": "", "is_stand_by": True},
    {"app_id": "", "is_active_input": False},
    {"app_id": None, "is_stand_by": True, "is_active_input": False},
    {"player_state": "IDLE"},          # no app_id key: unknown, fail closed
    {}, None, "unknown",
])
def test_standby_other_input_and_unknown_never_count_as_free(info):
    assert idle_slate.receiver_is_free(info) is False


@pytest.mark.parametrize("extra", [{"is_stand_by": True}, {"is_active_input": False}])
def test_autonext_stops_instead_of_loading_when_tv_standby_or_other_input(extra):
    events = []
    watch = rw.ReceiverWatch(events.append)
    watch.arm("a")
    url = "http://127.0.0.1:5000/a.m3u8"
    for info in ({"player_state": "PLAYING", "content_id": url},
                 {"player_state": "IDLE", "content_id": url,
                  "idle_reason": "FINISHED", **extra}):
        watch.feed(info)
    assert [e.kind for e in events] == [rw.LOST]  # never FINISHED, so no autonext LOAD


def test_unknown_or_offline_status_never_finishes_an_item():
    events = []
    watch = rw.ReceiverWatch(events.append, miss_limit=3)
    watch.arm("a")
    for info in ({"player_state": "PLAYING", "content_id": "u"}, {}, None):
        watch.feed(info)
    assert events == []


def test_wake_and_load_paths_are_not_reachable_from_preview_or_queue_watch():
    # CEC wake and LOAD need an explicit device action; these modules must not own them.
    for name in ("portal_local_preview.py", "receiver_watch.py", "playback_state.py",
                 "idle_slate.py", "cast_portal_queue.py", "headless_portal_preview.py"):
        text = (SRC / name).read_text(encoding="utf-8")
        assert not re.search(r"cec_control|wake_for_cast|cec-client", text), name
    import portal_local_preview as local
    assert '"/api/action"' not in local.SCRIPT
    assert "/api/uploads/target" not in local.SCRIPT
