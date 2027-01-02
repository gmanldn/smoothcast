"""The daemon-hosted web room acquires YouTube and magnet links like the desktop room (#3439)."""
import http.client
import json
import threading

import pytest

import headless_links
import headless_owner
import headless_portal as hp
import link_acquisition
import link_ubuntu_limit
import portal_uploads


class FakeProvider:
    """A ready worker that runs nothing: capability flags only."""

    def __init__(self, kinds=(), *, ready=True, search=False):
        self.kinds = frozenset(kinds)
        self.ready = ready
        self.search = search
        self.tools = {"youtube": "/usr/bin/yt-dlp" if ready else None, "magnet": None}
        self.probe = "/usr/bin/ffprobe"
        self.launcher = "/opt/launcher" if ready else ""

    def capabilities(self):
        return {kind: self.ready and kind in self.kinds for kind in ("youtube", "magnet")}

    def search_available(self):
        return self.search

    def magnet_search_available(self):
        return False


class FakeServer:
    def __init__(self):
        self.link_jobs = None
        self.link_readiness_provider = None
        self.stopping = threading.Event()
        self.dispatched = []

    def dispatch(self, action, payload):
        self.dispatched.append((action, payload))

    def session_key_active(self, key):
        return key == "k" * 64


def links(tmp_path, cfg, provider, **kw):
    server = FakeServer()
    attached = headless_links.DaemonLinks(server, tmp_path, cfg,
                                          provider_factory=lambda kinds: provider, **kw)
    return server, attached


def test_link_kinds_follow_the_owner_switches_and_need_explicit_true():
    assert headless_links.link_kinds({"portal_link_youtube": True, "portal_link_magnet": True}) == (
        "youtube", "magnet")
    assert headless_links.link_kinds({"portal_link_youtube": True, "portal_link_magnet": False}) == ("youtube",)
    assert headless_links.link_kinds({"portal_link_youtube": 1}) == ()
    assert headless_links.link_kinds({}) == ()


def test_ready_worker_gets_jobs_that_deliver_to_up_next_never_cast(tmp_path):
    kinds_seen = []
    server = FakeServer()
    provider = FakeProvider(("youtube",))
    attached = headless_links.DaemonLinks(
        server, tmp_path, {"portal_link_youtube": True},
        provider_factory=lambda kinds: kinds_seen.append(kinds) or provider)
    attached.attach()
    assert kinds_seen == [("youtube",)]
    assert server.link_readiness_provider is provider
    assert isinstance(server.link_jobs, link_acquisition.LinkJobs)
    assert server.link_jobs.capabilities() == {"youtube": True, "magnet": False}
    assert server.link_jobs.root == tmp_path / "link-acquisitions"
    server.link_jobs.deliver("owner-key", tmp_path / "film.mp4")
    assert server.dispatched == [("queue_add", {
        "path": str(tmp_path / "film.mp4"), "name": "film.mp4",
        "_portal_source": "link", "_portal_auth_key": "owner-key"})]
    assert server.link_jobs.owner_active("k" * 64) is True
    attached.close()
    assert server.link_jobs.capabilities() == {"youtube": False, "magnet": False}


def test_no_worker_publishes_the_provider_but_no_jobs_and_skips_qualification_in_tests(tmp_path, monkeypatch):
    """Since #10581 the store is open so a link can wait as a row; still no job runs and nothing is qualified."""
    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", "1")
    spawned = []
    server, attached = links(tmp_path, {"portal_link_youtube": True}, FakeProvider(("youtube",), ready=False),
                             spawn=lambda name, work: spawned.append(name))
    attached.attach()
    jobs = server.link_jobs
    assert server.link_readiness_provider is attached.provider is jobs.provider
    assert spawned == [] and jobs._worker is None and jobs._blocked_scope is None    # only a file was opened
    try:
        ident = jobs.submit("k" * 64, "https://youtu.be/abcdefghijk", "one")    # #10581: was a 503
        (row,) = jobs.snapshot("k" * 64)
        assert (row["id"], row["stage"]) == (ident, "blocked") and jobs._worker is None
        with pytest.raises(link_acquisition.LinkError):    # a kind the host left off
            jobs.submit("k" * 64, "magnet:?xt=urn:btih:" + "a" * 40, "two")
    finally:
        attached.close()


def test_a_worker_installed_later_replaces_the_idle_one_even_before_it_can_download(tmp_path, monkeypatch):
    """The store now exists from the start, so a refresh must still pick up new tools and search."""
    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", "1")
    server, attached = links(tmp_path, {"portal_link_youtube": True}, FakeProvider(("youtube",), ready=False))
    attached.attach()
    try:
        jobs, first = server.link_jobs, attached.provider
        searching = FakeProvider(("youtube",), ready=False, search=True)
        attached._factory = lambda kinds: searching
        assert attached.refresh_readiness() == "search_only"
        assert server.link_jobs is jobs and jobs.provider is server.link_readiness_provider is searching is not first
        attached._factory = lambda kinds: FakeProvider(("youtube",), ready=False)    # nothing gained
        attached.refresh_readiness()
        assert jobs.provider is searching
    finally:
        attached.close()


def test_search_qualification_runs_off_thread_then_publishes_jobs(tmp_path):
    provider = FakeProvider(("youtube",), ready=False)
    calls, logged, spawned = [], [], []

    def prepare(given):
        calls.append(given)
        given.search = True  # qualification passed
        return True, "ready"

    server, attached = links(tmp_path, {"portal_link_youtube": True}, provider, prepare=prepare,
                             spawn=lambda name, work: spawned.append((name, work)), log=logged.append)
    attached.attach()
    jobs = server.link_jobs
    assert not jobs.search_available() and calls == []  # nothing ran on the serving thread
    [(name, work)] = spawned
    assert name == "room-search-qualification"
    work()
    assert calls == [provider]
    assert logged == ["SmoothCast external search: ready"]
    assert server.link_jobs is jobs and jobs.search_available() is True


def test_missing_download_tools_are_reported_at_each_start_and_search_still_starts(tmp_path, monkeypatch):
    import link_diagnostics

    notice = "Magnet downloads need aria2."
    monkeypatch.setattr(link_diagnostics, "download_tools_notice", lambda: notice)

    def start(kinds):
        logged = []
        cfg = {"portal_link_" + kind: True for kind in kinds}
        server, attached = links(tmp_path / kinds[0], cfg, FakeProvider(kinds, ready=False, search=True),
                                 prepare=lambda p: (True, "ready"), spawn=lambda name, work: work(), log=logged.append)
        attached.attach()
        assert server.link_jobs is not None  # the missing tool does not stop the room
        return logged

    assert start(("magnet",)) == ["SmoothCast: " + notice, "SmoothCast external search: ready"]
    assert start(("youtube",)) == ["SmoothCast external search: ready"]


def test_owner_with_links_and_metadata_off_never_qualifies(tmp_path):
    spawned = []
    cfg = {"external_duration_lookup": False, "external_title_duration_lookup": False}
    server, attached = links(tmp_path, cfg, FakeProvider((), ready=False),
                             prepare=lambda p: (True, "x"), spawn=lambda name, work: spawned.append(name))
    attached.attach()
    assert spawned == [] and server.link_jobs is None


def test_metadata_qualification_does_not_enable_guest_acquisition(tmp_path, monkeypatch):
    import link_setup

    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    qualified = []
    provider = FakeProvider((), ready=False)

    def prepare(candidate, *, metadata):
        qualified.append((candidate, metadata))
        return True, "ready"

    monkeypatch.setattr(link_setup, "prepare_room", prepare)
    server, attached = links(tmp_path, {}, provider, spawn=lambda _name, work: work())
    attached.attach()
    assert qualified == [(provider, True)]
    assert server.link_jobs is None


def test_failures_are_logged_and_never_reach_the_daemon(tmp_path):
    logged = []

    def broken(_kinds):
        raise RuntimeError("no tools")

    server = FakeServer()
    headless_links.DaemonLinks(server, tmp_path, {"portal_link_youtube": True},
                               provider_factory=broken, log=logged.append).attach()
    assert server.link_jobs is None
    assert logged == ["SmoothCast link acquisition unavailable: RuntimeError"]

    def failing(_provider):
        raise OSError("disk")

    server, attached = links(tmp_path, {"portal_link_youtube": True}, FakeProvider(("youtube",), ready=False),
                             prepare=failing, spawn=lambda name, work: work(), log=logged.append)
    attached.attach()
    assert not any(server.link_jobs.capabilities().values())    # links can wait; nothing is ready
    assert logged[-1] == "SmoothCast external search setup failed: OSError"
    attached.close()


def test_qualification_finishing_after_close_or_stop_publishes_nothing(tmp_path):
    for stop in ("close", "stopping"):
        pending = []
        provider = FakeProvider(("youtube",), ready=False, search=True)
        server, attached = links(tmp_path, {"portal_link_youtube": True}, provider,
                                 prepare=lambda p: (True, "ready"),
                                 spawn=lambda name, work: pending.append(work), log=lambda m: None)
        attached.attach()
        before = server.link_jobs
        if stop == "close":
            attached.close()
        else:
            server.stopping.set()
        pending[0]()
        assert server.link_jobs is before, stop    # never a second writer
        attached.close()
        server.link_jobs = None
        attached._publish()
        assert server.link_jobs is None, stop


def test_daemon_room_status_reports_link_readiness_and_close_stops_jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(link_ubuntu_limit, "namespace_block", lambda: "")  # hosted CI is Ubuntu
    """The served daemon room tells the page what the owner allows and what is ready."""
    original = portal_uploads.UploadManager
    monkeypatch.setattr(hp.portal_uploads, "UploadManager", lambda *, active_playback_path: original(
        tmp_path, disk_usage=lambda p: None, active_playback_path=active_playback_path))
    monkeypatch.setattr(link_acquisition, "CommandProvider", lambda kinds: FakeProvider(kinds))
    cfg = {"portal_link_youtube": True, "portal_link_magnet": False}
    served = hp.HostedPortal(hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg=cfg,
                                                   save=lambda cfg: None),
                             ("127.0.0.1", 0), "246810")
    try:
        def call(method, path, body=None, cookie=""):
            conn = http.client.HTTPConnection("127.0.0.1", served.port, timeout=10)
            head = {"Host": f"127.0.0.1:{served.port}", "Origin": f"http://127.0.0.1:{served.port}",
                    "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})}
            conn.request(method, path, json.dumps(body) if body is not None else None, head)
            reply = conn.getresponse()
            return reply.status, json.loads(reply.read() or b"{}"), reply.getheader("Set-Cookie", "")

        status, _, cookie = call("POST", "/api/login", {"pin": "246810", "name": "Host"})
        assert status == 200
        status, data, _ = call("GET", "/api/status", cookie=cookie.split(";", 1)[0])
        assert status == 200
        state = data["state"]
        assert state["link_capabilities"] == {"youtube": True, "magnet": False}
        assert state["link_owner_enabled"] == {"youtube": True, "magnet": False}
        assert state["link_local_prerequisites"]["youtube"] == {
            "engine": True, "probe": True, "isolation": True}
        assert state["link_worker_unsupported"] == ""  # the owner has a launcher
        assert state["link_worker_blocked"] == ""
        with monkeypatch.context() as ubuntu:
            ubuntu.setattr(link_ubuntu_limit, "namespace_block", lambda: "downloads")
            limited = call("GET", "/api/status", cookie=cookie.split(";", 1)[0])[1]["state"]
        assert limited["link_worker_blocked"] == "downloads"
        assert state["link_storage_available"] is True
        # Only fixed flags reach the browser, never tool or launcher paths.
        assert "/usr/bin" not in json.dumps(state) and "/opt/launcher" not in json.dumps(state)
        jobs = served.server.link_jobs
    finally:
        served.close()
    assert jobs.capabilities() == {"youtube": False, "magnet": False}


@pytest.mark.parametrize("cfg", [{}, {"portal_link_youtube": False, "portal_link_magnet": False}])
def test_daemon_room_without_owner_permission_has_no_jobs(tmp_path, monkeypatch, cfg):
    original = portal_uploads.UploadManager
    monkeypatch.setattr(hp.portal_uploads, "UploadManager", lambda *, active_playback_path: original(
        tmp_path, disk_usage=lambda p: None, active_playback_path=active_playback_path))
    monkeypatch.setattr(link_acquisition, "CommandProvider", lambda kinds: FakeProvider(kinds))
    served = hp.HostedPortal(hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg=cfg,
                                                   save=lambda cfg: None),
                             ("127.0.0.1", 0), "246810")
    try:
        assert served.server.link_jobs is None
        assert served.server.link_readiness_provider.kinds == frozenset()
    finally:
        served.close()


def test_successful_setup_rebinds_missing_worker_and_preserves_existing_jobs(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", "1")
    server = FakeServer()
    ready = [False]
    kinds_seen = []
    def factory(kinds):
        kinds_seen.append(tuple(kinds))
        return FakeProvider(kinds, ready=ready[0], search=ready[0])
    attached = headless_links.DaemonLinks(
        server, tmp_path, {"portal_link_youtube": True, "portal_link_magnet": False},
        provider_factory=factory)
    attached.attach()
    jobs, original = server.link_jobs, server.link_readiness_provider
    server.refresh_link_readiness()  # no qualification, still unavailable
    assert server.link_jobs is jobs and not any(jobs.capabilities().values())
    ready[0] = True
    server.refresh_link_readiness()
    assert server.link_readiness_provider is not original
    assert server.link_jobs is jobs and jobs.provider is server.link_readiness_provider
    assert jobs.capabilities() == {"youtube": True, "magnet": False}
    assert kinds_seen == [("youtube",)] * 3
    server.refresh_link_readiness()
    assert server.link_jobs is jobs and len(kinds_seen) == 3
    attached.close()
    server.refresh_link_readiness()
    assert server.link_jobs is jobs and not jobs.capabilities()["youtube"]


def test_setup_refresh_never_publishes_after_shutdown_or_enables_disabled_kinds(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", "1")
    server = FakeServer()
    seen = []
    def factory(kinds):
        seen.append(tuple(kinds))
        return FakeProvider(kinds, ready=True)
    attached = headless_links.DaemonLinks(
        server, tmp_path, {"portal_link_youtube": False, "portal_link_magnet": False},
        provider_factory=factory)
    attached.attach()
    server.refresh_link_readiness()
    assert seen == [(), ()] and server.link_jobs is None
    server.stopping.set()
    server.refresh_link_readiness()
    assert seen == [(), ()] and server.link_jobs is None

def test_catalogue_maintenance_is_room_owned_and_stops_on_close(tmp_path, monkeypatch):
    import task_runtime

    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    scopes, workers = [], []

    class Runtime:
        def scope(self):
            scope = task_runtime.Scope()
            scopes.append(scope)
            return scope

        def spawn_daemon(self, name, scope, fn):
            workers.append((name, scope, fn))
            return object()

    monkeypatch.setattr(headless_links.task_runtime, "shared", lambda: Runtime())
    provider = FakeProvider(("magnet",), ready=False)
    server, attached = links(tmp_path, {"portal_link_magnet": True}, provider,
                             prepare=lambda _p: (False, "not qualified"),
                             spawn=lambda _name, _work: None)
    attached.attach()
    attached._start_catalogue_maintenance()
    assert len(workers) == 1
    assert workers[0][:2] == ("room-catalogue-maintenance", scopes[0])
    assert attached._current_catalogue_provider() is provider
    server.stopping.set()
    assert attached._current_catalogue_provider() is None
    attached.close()
    assert scopes[0].cancelled
    assert attached._current_catalogue_provider() is None


def test_catalogue_maintenance_does_not_admit_disabled_or_unqualified_provider(monkeypatch):
    calls = []

    class Provider:
        def magnet_search_available(self):
            return False

        def _warm_public_catalogue(self, *_args, **_kwargs):
            calls.append("unexpected")

    provider = Provider()
    link_acquisition.CommandProvider.maintain_public_catalogue(provider, lambda: True)
    assert calls == []
