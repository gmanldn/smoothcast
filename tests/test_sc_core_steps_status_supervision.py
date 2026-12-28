"""The headless core supervises its receiver status feed (#692): a dead loop is restarted."""
import receiver_watch as rw
import sc_core_steps
import supervisor


def _owner(monkeypatch):
    monkeypatch.setattr(rw.castctl, "supports_push_status", lambda: False)
    return sc_core_steps.make_owner()


def test_core_owner_adopts_its_status_feed_and_restarts_a_dead_loop(monkeypatch):
    owner = _owner(monkeypatch)
    supervision = owner.supervision
    now = [0.0]
    supervision.supervisor.clock = lambda: now[0]
    try:
        assert supervision.supervisor.states()["receiver_status"] == supervisor.RUNNING
        owner._status.arm("a")
        owner._status.start("dev")
        dead = owner._status._feed
        dead.close()  # the loop is gone, the feed object stays: a crashed loop
        supervision.tick()
        now[0] += 60
        assert supervision.tick()["receiver_status"] == supervisor.RUNNING
        assert owner._status._feed is not dead and owner._status._feed.alive()
        assert owner._status.watch.item == "a"  # the armed item survives the restart
    finally:
        supervision.shutdown()
        owner._status.close()


def test_shutdown_stops_the_supervision_and_the_feed(monkeypatch):
    owner = _owner(monkeypatch)
    owner._status.start("dev")
    sc_core_steps.shutdown_supervision(owner)
    assert owner._status._feed is None
    assert owner.supervision._closed
