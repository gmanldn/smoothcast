"""The receiver status feed is a supervised service: a dead loop is restarted (#692)."""
import receiver_watch as rw
import supervisor
from receiver_status_supervised import ReceiverStatusSupervised


def _status(monkeypatch, events):
    monkeypatch.setattr(rw.castctl, "supports_push_status", lambda: False)
    return rw.ReceiverStatus(events.append, interval=30, info=lambda device: None)


def test_unstarted_status_is_healthy_and_a_dead_feed_is_not(monkeypatch):
    status = _status(monkeypatch, [])
    try:
        assert status.healthy()  # nothing started, nothing to lose
        status.start("dev")
        assert status.healthy()
        status._feed.close()  # loop gone, feed object kept: what a crashed loop looks like
        assert not status.healthy()
    finally:
        status.close()


def test_supervisor_restarts_a_dead_feed_and_keeps_the_armed_item(monkeypatch):
    status = _status(monkeypatch, [])
    now = [0.0]
    sup = supervisor.Supervisor(clock=lambda: now[0])
    try:
        status.arm("a")
        status.start("dev")
        sup.add("receiver_status", ReceiverStatusSupervised(status), graceful=1, hard=2)
        sup.start("receiver_status")
        dead = status._feed
        dead.close()
        assert sup.tick()["receiver_status"] in (supervisor.FAILED, supervisor.RUNNING)
        now[0] += 60
        assert sup.tick()["receiver_status"] == supervisor.RUNNING
        assert status._feed is not dead and status._feed.alive()
        assert status.watch.item == "a"
    finally:
        sup.stop_all()
        status.close()


def test_supervised_stop_closes_the_feed(monkeypatch):
    status = _status(monkeypatch, [])
    status.start("dev")
    ReceiverStatusSupervised(status).stop()
    assert status._feed is None
