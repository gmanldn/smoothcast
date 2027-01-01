"""GTK-free regression coverage for supervised external search ownership."""
from pathlib import Path
from types import SimpleNamespace
from threading import Event

import link_acquisition
import portal_service


class _Runtime:
    def __init__(self):
        self.work = []

    def spawn_daemon(self, name, scope, fn):
        self.work.append(lambda: fn(scope))
        return object()


def _room(tmp_path, *, ready=True):
    provider = SimpleNamespace(
        kinds=("youtube", "magnet"), search_available=lambda: ready,
        magnet_search_available=lambda: ready, capabilities=lambda: {},
    )
    scope = SimpleNamespace(cancelled=False)
    calls = []
    server = SimpleNamespace(
        link_readiness_provider=provider, stopping=Event(), link_jobs=None,
        uploads=SimpleNamespace(root=tmp_path),
        dispatch=lambda cmd, args: calls.append((cmd, args)),
        session_key_active=lambda owner: owner == "guest",
    )
    def stop():
        scope.cancelled = True
        server.stopping.set()
        if server.link_jobs is not None:
            server.link_jobs.close()

    return SimpleNamespace(server=server, _runtime=_Runtime(), _server_scope=scope,
                           stop=stop, calls=calls)


def _fake_jobs(monkeypatch):
    made = []

    def create(root, provider, deliver, owner_active):
        jobs = SimpleNamespace(root=root, deliver=deliver, owner_active=owner_active,
                               close=lambda: None)
        made.append(jobs)
        return jobs

    monkeypatch.setattr(link_acquisition, "LinkJobs", create)
    return made


def test_service_publishes_search_without_gtk_and_preserves_queue_authority(monkeypatch, tmp_path):
    made = _fake_jobs(monkeypatch)
    room = _room(tmp_path)
    service = portal_service.PortalService(lambda: room,
        search_prepare=lambda provider: (True, "qualified"))
    service.start()
    service.start()
    assert len(room._runtime.work) == 1 and room.server.link_jobs is None
    room._runtime.work[0]()
    assert room.server.link_jobs is made[0]
    assert made[0].root == tmp_path / "link-acquisitions"
    assert made[0].owner_active("guest") and not made[0].owner_active("stranger")
    made[0].deliver("guest", Path("film.mp4"))
    assert room.calls == [("queue_add", {"path": "film.mp4", "name": "film.mp4",
                                        "_portal_source": "link", "_portal_auth_key": "guest"})]


def test_retired_room_cannot_publish_after_replacement(monkeypatch, tmp_path):
    made = _fake_jobs(monkeypatch)
    old, new = _room(tmp_path), _room(tmp_path)
    rooms = iter((old, new))
    service = portal_service.PortalService(lambda: next(rooms),
        search_prepare=lambda provider: (True, "qualified"))
    service.start()
    service.stop()
    service.start()
    old._runtime.work[0]()
    assert not made and old.server.link_jobs is None
    new._runtime.work[0]()
    assert new.server.link_jobs is made[0]


def test_failed_qualification_and_existing_jobs_do_not_create_writer(monkeypatch, tmp_path):
    """Since #10581 a failed check leaves one store, where links wait; a second writer is still never made."""
    made = _fake_jobs(monkeypatch)
    room = _room(tmp_path, ready=False)
    service = portal_service.PortalService(lambda: room,
        search_prepare=lambda provider: (False, "failed"))
    service.start()
    room._runtime.work[0]()
    assert room.server.link_jobs is made[0]    # #10581: an allowed link can wait as a row
    existing = object()
    room.server.link_jobs = existing
    room.server.link_readiness_provider.search_available = lambda: True
    room._runtime.work[0]()
    assert len(made) == 1 and room.server.link_jobs is existing
