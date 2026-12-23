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

        def close(self):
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
