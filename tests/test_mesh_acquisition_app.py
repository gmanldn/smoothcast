"""Mesh workers as a LinkJobs provider: end to end on loopback (#589)."""
from __future__ import annotations

import threading
from types import SimpleNamespace as NS

import link_acquisition as links
import mesh_acquisition_app as app
import mesh_acquisition_assignment as core
import mesh_acquisition_bridge as bridge_mod
import mesh_acquisition_executor as executor
import mesh_acquisition_rpc as wire
import mesh_acquisition_transfer as transfer
import mesh_membership as membership
import pytest

VIDEO = "abcdefghijk"
DATA = b"verified-media" * 100
WORKER = "w" * 32
BOOT = "b" * 32


class WorkerProvider:
    def __init__(self):
        self.calls = []
        self.gate = None  # a test may hold the download open
        self.filename = "clip.mp4"

    def capabilities(self):
        return {"youtube": True, "magnet": False}

    def acquire(self, source, directory, stage, progress, cancelled):
        self.calls.append(source)
        if self.gate is not None:
            self.gate.wait(5)
        stage("downloading")
        progress(7, 14)
        (directory / self.filename).write_bytes(DATA)
        return directory / self.filename


class Stage:
    def __init__(self):
        self.stages, self.progress = [], []

    def __call__(self, value):
        self.stages.append(value)


def make(tmp_path, *, use=True, hint=True, caps=("acquire-youtube-local",)):
    srv = transfer.TransferServer("127.0.0.1")
    provider = WorkerProvider()
    box = {"now": [1.0]}
    ex = executor.RemoteExecutor(tmp_path / "wk", provider,
                                 lambda sender, msg: {"ok": box["host"].on_message(WORKER, msg, box["now"][0])},
                                 server=srv, retry_wait=lambda s: None)
    worker = wire.WorkerService(ex.start, ex.stop, 1, ticket=ex.ticket)
    ex.bind(worker)
    member = NS(node_id=WORKER, boot_id=BOOT, address="127.0.0.1", endpoint="127.0.0.1:1",
                status=membership.ALIVE)
    record = NS(boot_id=BOOT, capabilities=((bridge_mod.HINT,) if hint else ()) + tuple(caps))
    bridge = NS(members=lambda: [member], record=lambda n: record if n == WORKER else None,
                disabled=lambda n: frozenset(), host=None,
                send=lambda node, msg: worker.handle(msg, sender="host"))
    remote = app.RemoteAcquisition(tmp_path / "state", bind_ip="127.0.0.1", local_provider=None,
                                   use_workers=lambda: use, sleep=lambda s: None,
                                   clock=lambda: box["now"][0])
    remote.attach(bridge)
    box["host"] = remote.host
    remote.now = box["now"]
    return remote, provider, ex, srv


def test_remote_provider_downloads_via_worker_and_returns_a_local_verified_path(tmp_path):
    remote, provider, ex, srv = make(tmp_path)
    try:
        assert remote.capabilities() == {"youtube": True, "magnet": False}
        stage = Stage()
        directory = tmp_path / "job"
        path = remote.acquire(links.Source("youtube", VIDEO), directory, stage, lambda r, t: None,
                              lambda: False)
        ex.join()
        assert path.read_bytes() == DATA and path.parent == directory
        assert provider.calls == [links.Source("youtube", VIDEO)]
        assert stage.stages and "verifying" in stage.stages
        ledger = remote.ledger
        assert [j.state for j in ledger.jobs.values()] == ["queued"]
        assert (tmp_path / "state" / "acquisition-ledger.json").is_file()
    finally:
        srv.close()


def test_without_opt_in_or_hint_there_is_no_remote_capability(tmp_path):
    for kwargs in ({"use": False}, {"hint": False}, {"caps": ()}):
        remote, _, _, srv = make(tmp_path / str(len(kwargs)), **kwargs)
        try:
            assert remote.capabilities() == {"youtube": False, "magnet": False}
            with pytest.raises(links.LinkError):
                remote.acquire(links.Source("youtube", VIDEO), tmp_path / "j", lambda s: None,
                               lambda r, t: None, lambda: False)
            # the failed attempt must not block a later one for the same source
            assert all(j.state == "cancelled" for j in remote.ledger.jobs.values())
        finally:
            srv.close()


def test_cancel_while_remote_work_is_running_stops_the_worker(tmp_path):
    remote, provider, ex, srv = make(tmp_path)
    try:
        states = iter([False, False, True])
        remote.use_workers = lambda: True
        original = remote.collector.collect
        remote.collector.collect = lambda job, **kwargs: "unavailable"  # keep it from completing
        with pytest.raises(links.LinkError) as err:
            remote.acquire(links.Source("youtube", VIDEO), tmp_path / "j", lambda s: None,
                           lambda r, t: None, lambda: next(states, True))
        assert err.value.status == 409
        remote.collector.collect = original
        ex.join()
        assert all(j.state == "cancelled" for j in remote.ledger.jobs.values())
    finally:
        srv.close()


def test_lost_worker_is_ambiguous_and_fails_without_reassignment(tmp_path):
    remote, provider, ex, srv = make(tmp_path)
    now = remote.now
    provider.gate = threading.Event()  # the worker is still busy while its lease lapses
    try:
        remote.use_workers = lambda: True
        remote.collector.collect = lambda job, **kwargs: "unavailable"
        calls = []

        def sleep(seconds):
            calls.append(seconds)
            now[0] += 120.0  # lease (60s) lapses while we wait

        remote._sleep = sleep
        with pytest.raises(links.LinkError) as err:
            remote.acquire(links.Source("youtube", VIDEO), tmp_path / "j", lambda s: None,
                           lambda r, t: None, lambda: False)
        assert "not retried" in err.value.message or err.value.status in (502, 504)
        assert len(provider.calls) <= 1  # never assigned a second time
    finally:
        provider.gate.set()
        ex.join()
        srv.close()


def test_reconcile_after_restart_resolves_only_acknowledged_stops(tmp_path):
    remote, provider, ex, srv = make(tmp_path)
    try:
        ledger = remote.ledger
        ledger.create("job-restart1", core.source_key("youtube", VIDEO), 0.0)
        ledger.assign("job-restart1", WORKER, 0.0)
        ledger.jobs["job-restart1"].ambiguous = True  # as restore() would mark it
        remote.host._send = lambda node, msg: {"ok": False}
        assert remote.reconcile() == ["job-restart1"]
        remote.host._send = lambda node, msg: {"ok": True}
        ledger.jobs["job-restart1"].state = "resolving"
        assert remote.reconcile() == []
        assert ledger.jobs["job-restart1"].state == "cancelled"
    finally:
        srv.close()


def test_damaged_ledger_disables_remote_use_instead_of_guessing(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "acquisition-ledger.json").write_text("{not json")
    remote = app.RemoteAcquisition(tmp_path / "state", bind_ip="127.0.0.1", local_provider=None,
                                   use_workers=lambda: True)
    remote.attach(NS(members=lambda: [], record=lambda n: None, disabled=lambda n: frozenset(),
                     host=None, send=lambda *a: {}))
    assert remote.host is None and remote.capabilities() == {"youtube": False, "magnet": False}


def test_composite_prefers_a_local_worker_and_otherwise_uses_the_mesh(tmp_path):
    remote, provider, ex, srv = make(tmp_path)
    try:
        class Local:
            def capabilities(self):
                return {"youtube": True, "magnet": False}

            def acquire(self, *a):
                return "local-path"

        composite = app.CompositeProvider(Local(), remote)
        assert composite.acquire(links.Source("youtube", VIDEO), None, None, None, None) == "local-path"
        assert composite.capabilities()["youtube"] is True
        magnet = links.Source("magnet", "a" * 40)
        with pytest.raises(links.LinkError):
            composite.acquire(magnet, tmp_path / "m", lambda s: None, lambda r, t: None, lambda: False)
    finally:
        srv.close()


class _Server:
    def __init__(self):
        self.link_jobs = None
        self.dispatched = []

    def dispatch(self, op, payload):
        self.dispatched.append((op, payload))

    def session_key_active(self, key):
        return True


def test_ensure_jobs_needs_an_owner_enabled_kind_and_is_idempotent(tmp_path):
    portal = NS(server=_Server(), uploads=NS(root=tmp_path))
    assert app.ensure_jobs(portal, {}) is None and portal.server.link_jobs is None
    jobs = app.ensure_jobs(portal, {"portal_link_youtube": True})
    try:
        assert jobs is portal.server.link_jobs and app.ensure_jobs(portal, {}) is jobs
        assert jobs.provider.kinds == frozenset({"youtube"})
        assert app.ensure_jobs(NS(server=None), {"portal_link_youtube": True}) is None
    finally:
        jobs.close()


def test_mesh_workers_never_widen_the_owner_enabled_kinds(tmp_path):
    remote, *_ = make(tmp_path)
    remote.local_provider = links.CommandProvider(("magnet",))   # owner enabled only magnets
    remote.host = object()
    assert remote.capabilities()["youtube"] is False
    remote.local_provider = links.CommandProvider(("youtube",))
    assert remote.capabilities()["youtube"] is True


def test_gui_owner_without_a_local_worker_adds_a_video_through_a_mesh_worker(tmp_path):
    """GUI add on a machine with no yt-dlp: mesh worker downloads, GUI queues it once."""
    import time

    import link_add

    remote, provider, ex, srv = make(tmp_path)
    portal = NS(server=_Server(), uploads=NS(root=tmp_path / "room"))
    jobs = app.ensure_jobs(portal, {"portal_link_youtube": True})
    queued = []
    try:
        remote.local_provider = jobs.provider           # the owner-enabled, tool-less provider
        jobs.provider = app.CompositeProvider(jobs.provider, remote)
        assert jobs.capabilities()["youtube"] is True
        assert link_add.attach(jobs, queued.append)
        result = link_add.submit(jobs, "https://youtu.be/" + VIDEO)
        assert result.ok
        end = time.monotonic() + 8
        while time.monotonic() < end and not link_add.describe(jobs, result.job_id)[1]:
            time.sleep(0.02)
        ex.join()
        assert link_add.describe(jobs, result.job_id) == ("Added to Up Next", True)
        assert len(queued) == 1 and queued[0].read_bytes() == DATA
        assert provider.calls == [links.Source("youtube", VIDEO)]
        assert portal.server.dispatched == []           # GUI owner never uses the guest path
    finally:
        jobs.close()
        srv.close()


def test_composite_routes_search_to_capable_peer_not_legacy_worker(tmp_path):
    remote, _, _, srv = make(tmp_path, caps=("acquire-youtube-local", bridge_mod.SEARCH_HINT))
    calls = []
    try:
        remote.local_provider = links.CommandProvider(("youtube",))
        local = NS(capabilities=lambda: {"youtube": False})
        composite = app.CompositeProvider(local, remote)
        def send(node, msg):
            calls.append((node, msg))
            if msg["t"] == "search_start":
                return {"ok": True, "verdict": "pending"}
            return {"ok": True, "verdict": "ready", "results": [{"id": VIDEO, "title": "Music"}]}
        remote.bridge.send = send
        assert composite.search_available()
        assert composite.search_youtube("music", lambda: False)[0]["id"] == VIDEO
        assert [msg["t"] for _, msg in calls] == ["search_start", "search_poll"]
        assert calls[0][0] == WORKER
        remote.bridge.record(WORKER).capabilities = (bridge_mod.HINT, "acquire-youtube-local")
        assert not composite.search_available()
    finally:
        srv.close()


def test_reattaching_transport_preserves_live_ledger_and_routes_through_new_bridge(tmp_path):
    remote, _, _, srv = make(tmp_path)
    try:
        ledger, host, collector = remote.ledger, remote.host, remote.collector
        ledger.create("active-job", core.source_key("youtube", VIDEO), 0.0)
        ledger.assign("active-job", WORKER, 0.0)
        sent = []
        replacement = NS(host=None, send=lambda node, message: sent.append((node, message)))
        remote.attach(replacement)
        assert remote.ledger is ledger and remote.host is host and remote.collector is collector
        assert replacement.host is host
        assert "active-job" in ledger.jobs
        host._send(WORKER, {"probe": True})
        assert sent == [(WORKER, {"probe": True})]
    finally:
        srv.close()


def test_ledger_capacity_refusal_is_a_link_error_not_a_crash(tmp_path, monkeypatch):
    remote, _provider, _ex, srv = make(tmp_path)
    try:
        def full(*_a, **_k):
            raise core.LedgerError("too many active jobs")
        monkeypatch.setattr(remote.host, "submit", full)
        with pytest.raises(links.LinkError) as err:
            remote.acquire(links.Source("youtube", VIDEO), tmp_path / "job", Stage(),
                           lambda r, t: None, lambda: False)
        assert err.value.status == 503
    finally:
        srv.close()


def test_unpersistable_ledger_refuses_and_leaves_no_blocking_job(tmp_path, monkeypatch):
    remote, provider, _ex, srv = make(tmp_path)
    try:
        def broken(_ledger):
            raise core.LedgerError("cannot persist ledger: disk full")
        monkeypatch.setattr(remote.store, "save", broken)
        with pytest.raises(links.LinkError) as err:
            remote.acquire(links.Source("youtube", VIDEO), tmp_path / "job", Stage(),
                           lambda r, t: None, lambda: False)
        assert err.value.status == 503
        assert all(j.state in core.TERMINAL for j in remote.ledger.jobs.values())
    finally:
        srv.close()


def _acquire_named(tmp_path, filename, *, strip_name=False):
    remote, provider, ex, srv = make(tmp_path)
    try:
        provider.filename = filename
        if strip_name:  # an old worker's ticket carries no "name"
            original = ex.ticket
            ex.ticket = lambda job, gen: {k: v for k, v in (original(job, gen) or {}).items() if k != "name"}
            remote.host._send = lambda node, msg, _s=remote.host._send: _s(node, msg)
            worker = wire.WorkerService(ex.start, ex.stop, 1, ticket=ex.ticket)
            ex.bind(worker)
            remote.bridge.send = lambda node, msg: worker.handle(msg, sender="host")
        path = remote.acquire(links.Source("youtube", VIDEO), tmp_path / "job", Stage(),
                              lambda r, t: None, lambda: False)
        ex.join()
        return path
    finally:
        srv.close()


def test_adopted_file_keeps_the_workers_real_title(tmp_path):
    path = _acquire_named(tmp_path, "Some Song - Artist.mp4")
    assert path.name == "Some Song - Artist.mp4" and path.read_bytes() == DATA
    assert path.parent == tmp_path / "job"


def test_legacy_worker_without_a_name_keeps_remote_filename(tmp_path):
    path = _acquire_named(tmp_path, "Some Song.mp4", strip_name=True)
    assert path.name == "remote.mp4"


def test_ticket_reply_is_additive_so_an_old_host_still_reads_it(tmp_path):
    remote, provider, ex, srv = make(tmp_path)
    try:
        provider.filename = "Song.mp4"
        remote.collector.collect = lambda job, **kwargs: "unavailable"
        with pytest.raises(links.LinkError):
            remote.acquire(links.Source("youtube", VIDEO), tmp_path / "job", Stage(),
                           lambda r, t: None, iter([False] * 3 + [True] * 50).__next__)
        ex.join()
        job, (gen, _path, _digest, _size) = next(iter(ex.results.items()))
        reply = ex.ticket(job, gen)
        # Keys an old host reads are unchanged; "name" is only an extra optional key.
        assert {"port", "token", "size", "ext"} <= set(reply) and reply["ext"] == ".mp4"
        assert reply["name"] == "Song"
    finally:
        srv.close()


@pytest.mark.parametrize("hostile,expected", [
    ("../../etc/passwd", "_.._etc_passwd"),
    ("a\x00b", "ab"),
    ("evil\u202egnp.exe", "evilgnp.exe"),
    ("tab\tnew\nline", "tab new line"),
    ("zero\u200bwidth", "zerowidth"),
    ("C:\\dir\\f", "C_dir_f"),
    ("..", None), (".", None), ("   ", None), ("", None), ("NUL", None), ("con.txt", None),
    (None, None), (7, None), (["x"], None),
])
def test_display_name_sanitiser_rejects_hostile_values(hostile, expected):
    assert transfer.display_name(hostile) == expected


def test_display_name_is_length_bounded_in_chars_and_bytes():
    assert len(transfer.display_name("a" * 5000)) == transfer.MAX_NAME_CHARS
    wide = transfer.display_name("\U0001f3b5" * 500)
    assert wide and len(wide.encode("utf-8")) <= transfer.MAX_NAME_BYTES


def test_hostile_ticket_name_never_escapes_the_job_directory(tmp_path):
    remote, provider, ex, srv = make(tmp_path)
    try:
        original = ex.ticket
        ex.ticket = lambda job, gen: {**(original(job, gen) or {}), "name": "../../../evil\x00\u202e"}
        worker = wire.WorkerService(ex.start, ex.stop, 1, ticket=ex.ticket)
        ex.bind(worker)
        remote.bridge.send = lambda node, msg: worker.handle(msg, sender="host")
        path = remote.acquire(links.Source("youtube", VIDEO), tmp_path / "job", Stage(),
                              lambda r, t: None, lambda: False)
        assert path.parent == tmp_path / "job" and path.suffix == ".mp4"
        assert path.name == "_.._.._evil.mp4"
    finally:
        srv.close()


def test_queue_row_title_uses_the_adopted_name(tmp_path):
    """LinkJobs titles the Up Next row and queue_add name from the provider's path."""
    import time
    remote, provider, ex, srv = make(tmp_path)
    delivered = []
    jobs = links.LinkJobs(tmp_path / "links", remote,
                          lambda owner, path: delivered.append(path), lambda owner: True)
    try:
        provider.filename = "Real Title.mp4"
        jobs.submit("owner", "https://www.youtube.com/watch?v=" + VIDEO, "req-1")
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not (jobs.snapshot() and jobs.snapshot()[0]["stage"] == "ready"):
            time.sleep(0.02)
        row = jobs.snapshot()[0]
        assert row["stage"] == "ready" and row["title"] == "Real Title.mp4"
        assert delivered and delivered[0].name == "Real Title.mp4"
    finally:
        jobs.close()
        srv.close()



def test_mesh_reuses_room_provider_during_background_qualification(tmp_path):
    provider = NS(kinds=frozenset(("youtube", "magnet")), ready=False)
    provider.capabilities = lambda: {"youtube": provider.ready, "magnet": False}
    provider.search_available = lambda: provider.ready
    portal = NS(server=_Server(), uploads=NS(root=tmp_path))
    portal.server.link_readiness_provider = provider
    jobs = app.ensure_jobs(portal, {"portal_link_youtube": True, "portal_link_magnet": True})
    try:
        assert jobs.provider is provider
        assert not jobs.capabilities()["youtube"]
        provider.ready = True
        assert jobs.capabilities()["youtube"]
        assert jobs.search_available()
    finally:
        jobs.close()


def test_mesh_does_not_replace_room_provider_with_different_permissions(tmp_path):
    portal = NS(server=_Server(), uploads=NS(root=tmp_path))
    portal.server.link_readiness_provider = NS(kinds=frozenset(("youtube",)))
    assert app.ensure_jobs(portal, {"portal_link_youtube": True, "portal_link_magnet": True}) is None
    assert portal.server.link_jobs is None


def test_composite_uses_local_qualified_search_without_download_worker():
    calls = []
    local = NS(capabilities=lambda: {"youtube": False}, search_available=lambda: True,
               search_youtube=lambda q, cancelled: calls.append(q) or [{"id": VIDEO}])
    remote = NS(search_offers=lambda: False)
    composite = app.CompositeProvider(local, remote)
    assert composite.search_available()
    assert composite.search_youtube("fixture", lambda: False) == [{"id": VIDEO}]
    assert calls == ["fixture"]
    local.search_available = lambda: False
    assert not composite.search_available()


def test_composite_keeps_the_byte_ceiling_and_drops_arrival_for_a_mesh_worker(tmp_path):
    """A mesh worker takes no layout hook, and a capped transfer never goes to one."""
    calls = []
    local = NS(capabilities=lambda: {})
    remote = NS(acquire=lambda *a: calls.append(a) or "done")
    composite = app.CompositeProvider(local, remote)
    source = links.Source("youtube", VIDEO)
    assert composite.acquire(source, tmp_path, None, None, None, arrival=print) == "done"
    with pytest.raises(links.LinkError):
        composite.acquire(source, tmp_path, None, None, None, byte_cap=1)
    assert len(calls) == 1


def test_composite_hands_the_peer_counts_to_this_computers_own_worker_only(tmp_path):
    seen = []
    local = NS(capabilities=lambda: {"magnet": True}, supports_peers=True,
               acquire=lambda *a, **kw: seen.append(kw) or "done")
    remote = NS(acquire=lambda *a: seen.append({}) or "done")
    composite = app.CompositeProvider(local, remote)
    source = links.Source("magnet", "a" * 40)
    composite.acquire(source, tmp_path, None, None, None, peers=print)
    local.supports_peers = False
    composite.acquire(source, tmp_path, None, None, None, peers=print)
    local.capabilities = dict
    composite.acquire(source, tmp_path, None, None, None, peers=print)
    assert seen == [{"peers": print}, {}, {}]
