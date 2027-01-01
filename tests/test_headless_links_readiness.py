"""DaemonLinks.refresh_readiness reports the real room state (#8583)."""
import threading
from types import SimpleNamespace

import headless_links
import portal_host_maintenance


class _Provider:
    def __init__(self, kinds, caps):
        self.kinds = frozenset(kinds)
        self._caps = caps

    def capabilities(self):
        return {k: self._caps and k in self.kinds for k in ("youtube", "magnet")}

    def search_available(self):
        return bool(self.kinds)

    def magnet_search_available(self):
        return False


def _links(kinds, caps_before, caps_after, jobs=None):
    server = SimpleNamespace(link_jobs=jobs, link_readiness_provider=None, stopping=threading.Event(),
                             dispatch=lambda *a: None, session_key_active=lambda k: True)
    d = headless_links.DaemonLinks(server, "/nonexistent-uploads", {}, log=lambda m: None,
                                   provider_factory=lambda k: _Provider(k, caps_after))
    d.provider = _Provider(kinds, caps_before)
    return d, server


def test_ready_after_refresh(tmp_path, monkeypatch):
    d, server = _links({"youtube"}, False, True)
    d.root = tmp_path
    assert d.refresh_readiness() == "ready"
    assert server.link_jobs is not None
    d.close()


def test_qualified_but_search_only(tmp_path):
    d, server = _links({"youtube"}, False, False)
    d.root = tmp_path
    assert d.refresh_readiness() == "search_only"
    assert server.link_jobs is not None  # search stays published
    d.close()


def test_owner_off_never_enables_permission():
    d, server = _links(set(), False, True)
    assert d.refresh_readiness() == "owner_off"
    assert d.provider.kinds == frozenset() and server.link_jobs is None


def test_live_journal_is_kept_and_restart_needed():
    class Jobs:
        def capabilities(self):
            return {"youtube": False, "magnet": False}
    jobs = Jobs()
    d, server = _links({"youtube"}, False, True, jobs=jobs)
    assert d.refresh_readiness() == "restart_needed"
    assert server.link_jobs is jobs


def test_live_ready_and_closed():
    class Jobs:
        def capabilities(self):
            return {"youtube": True, "magnet": False}

        def close(self, *, wait=0.0):
            pass
    d, server = _links({"youtube"}, True, True, jobs=Jobs())
    assert d.refresh_readiness() == "ready"
    d.close()
    assert d.refresh_readiness() == "unavailable"


def _peer_after_refresh(live, fresh):
    class Jobs:
        def capabilities(self):
            return dict(live)

    jobs = Jobs()
    d, server = _links({"youtube", "magnet"}, False, False, jobs=jobs)
    d._factory = lambda kinds: SimpleNamespace(kinds=frozenset(kinds), capabilities=lambda: dict(fresh))
    server.link_readiness_provider = d.provider
    d.refresh_readiness()
    assert server.link_jobs is jobs  # the live journal is never replaced
    return portal_host_maintenance._peer_room_message(server)


def test_peer_setup_says_restart_needed_when_only_a_new_worker_can_do_bittorrent():
    message = _peer_after_refresh({"youtube": True, "magnet": False}, {"youtube": True, "magnet": True})
    assert "Restart SmoothCast on the host" in message and "downloads are not available" in message


def test_peer_setup_ignores_a_newly_capable_youtube_worker():
    message = _peer_after_refresh({"youtube": False, "magnet": False}, {"youtube": True, "magnet": False})
    assert "downloads are not available" in message and "earlier worker" not in message

def test_search_only_room_gains_magnet_without_replacing_journal(tmp_path):
    d, server = _links({"youtube", "magnet"}, False, False)
    d.root = tmp_path
    d._publish()
    jobs = server.link_jobs
    journal = jobs._journal
    original = jobs.provider
    jobs._requests[("guest", "request")] = "old-receipt"
    d._factory = lambda kinds: _Provider(kinds, True)
    try:
        assert d.refresh_readiness() == "ready"
        assert server.link_jobs is jobs and jobs._journal is journal
        assert jobs.provider is d.provider is server.link_readiness_provider
        assert jobs.provider is not original
        assert jobs._requests[("guest", "request")] == "old-receipt"
        assert jobs.capabilities() == {"youtube": True, "magnet": True}
        assert not server.link_restart_kinds
        assert "available in this room" in portal_host_maintenance._peer_room_message(server)
    finally:
        d.close()


def test_idle_rebind_refuses_busy_journal_and_permission_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(headless_links.task_runtime, "shared", lambda: _DeferredRuntime(accept=False))
    d, server = _links({"magnet"}, False, True)
    d.root = tmp_path
    d._publish()
    jobs = server.link_jobs
    old = jobs.provider
    candidate = _Provider({"magnet"}, True)
    try:
        jobs._worker = object()
        assert d.refresh_readiness() == "restart_needed"
        assert server.link_jobs is jobs and jobs.provider is old
        jobs._worker = None
        jobs._jobs["pending"] = SimpleNamespace(stage="queueing")
        assert not jobs.rebind_idle_provider(candidate)
        del jobs._jobs["pending"]
        assert not jobs.rebind_idle_provider(_Provider({"magnet", "youtube"}, True))
        assert not jobs.rebind_idle_provider(_Provider({"magnet"}, False))
        jobs._journal_error = True
        assert not jobs.rebind_idle_provider(candidate)
        jobs._journal_error = False
        assert d.refresh_readiness() == "ready"
        assert jobs.provider.kinds == frozenset({"magnet"})
        assert not jobs.capabilities()["youtube"]
    finally:
        jobs._worker = None
        jobs._jobs.pop("pending", None)
        jobs._journal_error = False
        d.close()
    assert not jobs.rebind_idle_provider(candidate)


def test_idle_rebind_does_not_discard_working_download_capability(tmp_path):
    d, server = _links({"youtube", "magnet"}, True, True)
    d.root = tmp_path
    d._publish()
    jobs = server.link_jobs
    old = jobs.provider
    candidate = _Provider({"youtube", "magnet"}, True)
    candidate.capabilities = lambda: {"youtube": False, "magnet": True}
    try:
        assert not jobs.rebind_idle_provider(candidate)
        assert jobs.provider is old
    finally:
        d.close()

class _DeferredRuntime:
    """Deterministic waiter admission; no real threads or sleeps."""
    def __init__(self, *, accept=True):
        self.accept = accept
        self.tasks = []

    def scope(self):
        return headless_links.task_runtime.Scope()

    def spawn_daemon(self, name, scope, work, **kwargs):
        self.tasks.append((name, scope, work))
        return object() if self.accept else None


def test_deferred_rebind_rechecks_fresh_provider_after_current_work(tmp_path, monkeypatch):
    runtime = _DeferredRuntime()
    monkeypatch.setattr(headless_links.task_runtime, "shared", lambda: runtime)
    d, server = _links({"magnet"}, False, True)
    d.root = tmp_path
    d._publish()
    jobs = server.link_jobs
    journal = jobs._journal
    original = jobs.provider
    jobs._worker = object()
    made = []

    def factory(kinds):
        candidate = _Provider(kinds, True)
        made.append(candidate)
        return candidate

    d._factory = factory
    try:
        assert d.refresh_readiness() == "deferred"
        assert d.refresh_readiness() == "deferred"
        assert len(runtime.tasks) == 1
        assert jobs.provider is original
        assert "when they finish" in portal_host_maintenance._peer_room_message(server)
        _, scope, work = runtime.tasks[0]
        ticks = []

        def wait(timeout):
            assert timeout == 2.0
            ticks.append(timeout)
            # Two observations while the old worker is busy; no provider
            # reconstruction or receipt hashing should happen until idle.
            assert len(made) == 2 and jobs.provider is original
            if len(ticks) == 3:
                jobs._worker = None
            return False

        monkeypatch.setattr(scope, "wait", wait)
        work(scope)
        assert len(ticks) == 3
        assert len(made) == 3  # a fresh candidate, not either queued observation
        assert jobs.provider is made[-1] is d.provider is server.link_readiness_provider
        assert server.link_jobs is jobs and jobs._journal is journal
        assert jobs.capabilities()["magnet"]
        assert not server.link_deferred_kinds and not server.link_restart_kinds
        assert scope.cancelled and d._deferred_scope is None
    finally:
        jobs._worker = None
        d.close()


def test_deferred_rebind_revoked_qualification_and_shutdown(tmp_path, monkeypatch):
    runtime = _DeferredRuntime()
    monkeypatch.setattr(headless_links.task_runtime, "shared", lambda: runtime)
    d, server = _links({"magnet"}, False, True)
    d.root = tmp_path
    d._publish()
    jobs = server.link_jobs
    original = jobs.provider
    try:
        jobs._worker = object()
        assert d.refresh_readiness() == "deferred"
        _, scope, work = runtime.tasks[0]
        d._factory = lambda kinds: _Provider(kinds, False)
        jobs._worker = None
        monkeypatch.setattr(scope, "wait", lambda timeout: False)
        work(scope)
        assert jobs.provider is original and not jobs.capabilities()["magnet"]
        assert not server.link_deferred_kinds and d._deferred_scope is None
        d._factory = lambda kinds: _Provider(kinds, True)
        jobs._worker = object()
        assert d.refresh_readiness() == "deferred"
        _, next_scope, next_work = runtime.tasks[1]
        jobs._worker = None
        d.close()
        assert next_scope.cancelled and not server.link_deferred_kinds
        next_work(next_scope)
        assert jobs.provider is original
    finally:
        jobs._worker = None
        d.close()
