"""#8103: media deliveries leave metadata-only samples in the flow ring."""
from __future__ import annotations

import media_activity
import portal_media


class _Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def test_serving_with_a_peer_records_open_data_and_close_but_no_payload():
    clock = _Clock()
    activity = media_activity.StreamActivity(clock)
    with activity.serving("192.168.1.20") as sent:
        clock.now = 1.0
        sent.add(4096)
        clock.now = 2.0
        sent.add(1024)
    assert list(activity.flows._samples) == [
        (0.0, "192.168.1.20", "media", "open", 0), (1.0, "192.168.1.20", "media", "data", 4096),
        (2.0, "192.168.1.20", "media", "data", 1024), (2.0, "192.168.1.20", "media", "close", 0)]
    assert sent.count == 5120


def test_serving_without_a_peer_records_nothing_and_still_counts():
    activity = media_activity.StreamActivity(_Clock())
    with activity.serving() as sent:
        sent.add(10)
    assert sent.count == 10 and not activity.flows._samples


def test_a_failed_delivery_still_closes_its_flow():
    activity = media_activity.StreamActivity(_Clock())
    try:
        with activity.serving("tv", "mesh"):
            raise OSError("peer went away")
    except OSError:
        pass
    assert [s[3] for s in activity.flows._samples] == ["open", "close"]
    assert activity.busy() is False


def test_stalled_delivery_is_explained_from_the_recorded_flow():
    clock = _Clock()
    activity = media_activity.StreamActivity(clock)
    with activity.serving("tv") as sent:
        for at in (0.5, 1.0, 1.5):
            clock.now = at
            sent.add(1000)
        out = activity.flows.summary(now=9.0)
    assert out["flows"][0]["stalled_now"] is True
    assert "stopped reading the video" in out["cause"]


def test_peer_is_only_the_connecting_address():
    class Handler:
        client_address = ("10.0.0.7", 51234)
        path = "/secret/token"
    assert portal_media._peer(Handler()) == "10.0.0.7"
    assert portal_media._peer(object()) is None
