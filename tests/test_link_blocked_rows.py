"""A link accepted without a qualified worker is one durable waiting row (#10581).

No network, engine or receiver: the provider is a fake with a readiness switch.
"""
from __future__ import annotations

import json
import time

import pytest

import link_acquisition as acquisition
import portal_pool

MAGNET = "magnet:?xt=urn:btih:" + "a" * 40
OTHER = "magnet:?xt=urn:btih:" + "b" * 40
YOUTUBE = "https://www.youtube.com/watch?v=abcdefghijk"
JOURNAL = "acquisition-journal.json"


class Provider:
    def __init__(self, ready=(), kinds=("youtube", "magnet")):
        self.ready, self.kinds, self.calls = set(ready), frozenset(kinds), []
        self.asked = 0

    def capabilities(self):
        self.asked += 1
        return {kind: kind in self.kinds and kind in self.ready for kind in ("youtube", "magnet")}

    def acquire(self, source, root, stage, progress, cancelled):
        self.calls.append(source)
        stage("downloading")
        path = root / "sample.mp4"
        path.write_bytes(b"testdata")
        return path


class Room:
    """One journal directory across restarts; sessions belong to a single run."""

    def __init__(self, root):
        self.root, self.delivered, self.active, self.jobs = root, [], {"ann"}, None

    def start(self, provider):
        self.jobs = acquisition.LinkJobs(
            self.root, provider, lambda owner, path, **kw: self.delivered.append((owner, path.name, kw)),
            lambda owner: owner in self.active)
        return self.jobs

    def row(self, viewer="ann"):
        (row,) = self.jobs.snapshot(viewer)
        return row


@pytest.fixture
def room(tmp_path, monkeypatch):
    monkeypatch.setattr(acquisition, "BLOCKED_POLL_SECONDS", 0.02, raising=False)
    made = Room(tmp_path / "links")
    yield made
    if made.jobs is not None:
        made.jobs.close()


def _wait(predicate, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not predicate():
        time.sleep(0.01)
    assert predicate()


def test_no_worker_keeps_one_visible_durable_row_and_runs_nothing(room):
    provider = Provider()
    jobs = room.start(provider)
    first = jobs.submit("ann", MAGNET, "one")
    assert jobs.submit("ann", MAGNET, "one") == first    # a replayed request
    assert jobs.submit("ann", MAGNET, "two") == first    # a second paste of the same link
    row = room.row()
    assert row["stage"] == "blocked" and "Settings → Maintenance" in row["error"]
    assert row["received"] is None and row["elapsed"] is None    # no invented progress
    assert (row["can_cancel"], row["can_retry"], row["can_remove"]) == (True, False, False)
    assert jobs.receipt_message(first, "accepted").startswith("Saved in Up Next. Waiting for a download worker")
    (saved,) = json.loads((room.root / JOURNAL).read_text())["jobs"]
    # "pending" is a stage every released build can read; the flag is additive.
    assert saved["stage"] == "pending" and saved["blocked"] is True and "ann" not in json.dumps(saved)
    asked = provider.asked
    _wait(lambda: provider.asked >= asked + 2)    # the waiter looked again, and still started nothing
    assert provider.calls == [] and room.delivered == []


def test_it_starts_by_itself_exactly_once_when_the_current_worker_qualifies(room):
    provider = Provider()
    jobs = room.start(provider)
    ident = jobs.submit("ann", MAGNET, "one")
    provider.ready.add("magnet")
    _wait(lambda: room.row()["stage"] == "ready")
    assert room.row()["id"] == ident and len(provider.calls) == 1
    assert [(owner, name) for owner, name, _ in room.delivered] == [("ann", "sample.mp4")]


def test_a_repaired_worker_is_rebound_past_blocked_rows_and_starts_them(room, monkeypatch):
    monkeypatch.setattr(acquisition, "BLOCKED_POLL_SECONDS", 60)
    jobs = room.start(Provider())
    jobs.submit("ann", MAGNET, "one")
    assert not jobs.rebind_busy()
    fixed = Provider(ready=("magnet",))
    assert jobs.rebind_idle_provider(fixed)
    _wait(lambda: room.row()["stage"] == "ready")
    assert len(fixed.calls) == 1 and len(room.delivered) == 1


def test_restart_keeps_the_row_and_one_retry_completes_it_once(room):
    ident = room.start(Provider()).submit("ann", MAGNET, "one")
    room.jobs.close()
    room.active = {"ben"}    # sessions are never persisted
    for _ in range(2):    # still blocked after a second restart
        room.start(Provider())
        assert room.row("ben")["id"] == ident and room.row("ben")["stage"] == "blocked"
        room.jobs.close()
    provider = Provider(ready=("magnet",))
    jobs = room.start(provider)
    row = room.row("ben")
    assert row["stage"] == "blocked" and "Retry" in row["error"]
    assert row["can_retry"] and row["can_remove"] and not row["can_cancel"]
    # A restart never acts alone (#590): no worker and no waiter exist to start anything.
    assert jobs._worker is None and jobs._blocked_scope is None and provider.calls == []
    assert jobs.retry("ben", ident) == ident
    _wait(lambda: room.row("ben")["stage"] == "ready")
    assert len(provider.calls) == 1 and [d[0] for d in room.delivered] == ["ben"]
    _wait(lambda: jobs._worker is None)    # "ready" shows before the worker lets go of the journal
    room.jobs.close()
    room.start(provider)
    assert room.row("ben")["stage"] == "ready" and len(room.delivered) == 1


def test_retry_before_the_worker_is_ready_adopts_the_row_and_waits(room):
    ident = room.start(Provider()).submit("ann", MAGNET, "one")
    room.jobs.close()
    room.active = {"ben"}
    provider = Provider()
    jobs = room.start(provider)
    assert jobs.retry("ben", ident) == ident and room.row("ben")["stage"] == "blocked"
    assert room.row("ben")["can_cancel"] and not room.row("ben")["can_retry"]
    provider.ready.add("magnet")
    _wait(lambda: room.row("ben")["stage"] == "ready")
    assert len(provider.calls) == 1


def test_a_kind_the_host_switched_off_is_still_refused(room):
    jobs = room.start(Provider(kinds=("youtube",)))
    with pytest.raises(acquisition.LinkError) as refused:
        jobs.submit("ann", MAGNET, "one")
    assert refused.value.status == 503 and jobs.snapshot("ann") == []


def test_a_restored_row_cannot_be_retried_once_the_host_switches_the_kind_off(room):
    ident = room.start(Provider()).submit("ann", MAGNET, "one")
    room.jobs.close()
    provider = Provider(ready=("magnet",), kinds=("youtube",))
    jobs = room.start(provider)
    with pytest.raises(acquisition.LinkError) as refused:
        jobs.retry("ann", ident)
    assert refused.value.status == 503 and provider.calls == []


@pytest.mark.parametrize("how", ["cancel", "revoke"])
def test_cancel_and_lost_access_end_the_wait(room, how):
    provider = Provider()
    jobs = room.start(provider)
    ident = jobs.submit("ann", MAGNET, "one")
    if how == "cancel":
        jobs.cancel("ann", ident)
    else:
        jobs.revoke({"ann"})
    provider.ready.add("magnet")
    _wait(lambda: jobs._blocked_scope is None)    # the waiter has nothing left to wait for
    assert room.row()["stage"] == "cancelled" and provider.calls == []


def test_another_guest_cannot_take_over_a_waiting_row_but_can_clear_an_orphan(room):
    jobs = room.start(Provider())
    ident = jobs.submit("ann", MAGNET, "one")
    room.active.add("ben")
    for act in (jobs.cancel, jobs.retry, jobs.remove_failed):
        with pytest.raises(acquisition.LinkError) as refused:
            act("ben", ident)
        assert refused.value.status == 404
    room.active.discard("ann")    # her session ended without being revoked
    row = room.row("ben")
    assert "use Retry" in row["error"] and "by itself" not in row["error"] and row["can_retry"]
    jobs.remove_failed("ben", ident)
    assert jobs.snapshot("ben") == []


def test_waiting_rows_do_not_hold_up_a_source_that_works_or_an_update(room, monkeypatch):
    import types

    import portal_update_runner

    monkeypatch.setattr(portal_update_runner, "room_viewers_active", lambda _server: False)
    provider = Provider(ready=("youtube",))
    jobs = room.start(provider)
    for index in range(acquisition.MAX_PENDING):
        jobs.submit("ann", "magnet:?xt=urn:btih:" + str(index) * 40, f"m{index}")
    with pytest.raises(acquisition.LinkError) as full:
        jobs.submit("ann", OTHER, "one-more")
    assert full.value.status == 429
    server = types.SimpleNamespace(link_jobs=jobs, uploads=None)
    assert portal_update_runner.room_transfers_active(server) is False
    video = jobs.submit("ann", YOUTUBE, "video")
    _wait(lambda: next(r for r in jobs.snapshot("ann") if r["id"] == video)["stage"] == "ready")
    assert [source.kind for source in provider.calls] == ["youtube"]
    assert {row["note"] for row in portal_pool._magnet_rows(server)} == {"Waiting for a download worker"}


def test_cast_now_is_not_remembered_for_a_waiting_row(room):
    provider = Provider()
    jobs = room.start(provider)
    cast = {"target": "c" * 64, "batch": "b", "rank": 0}
    jobs.submit("ann", MAGNET, "one", cast=cast)
    jobs.submit("ann", MAGNET, "two", cast=cast)
    provider.ready.add("magnet")
    _wait(lambda: room.row()["stage"] == "ready")
    assert room.delivered[0][2] == {}
