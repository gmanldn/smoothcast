"""Kill-at-every-journal-write recovery matrix for link acquisition (#590).

A crash is simulated by freezing the room's whole private directory (journal and
staged media) after *each* journal write a real job performs, then starting a
fresh ``LinkJobs`` on each frozen copy. Whatever instant the process died, a
restart must never download, deliver or queue anything by itself, must never
expose a session secret, and must leave exactly one safe way forward.
No network, GTK or receiver is involved.
"""
from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import headless_links
import link_acquisition as acquisition

YOUTUBE = "https://www.youtube.com/watch?v=abcdefghijk"
JOURNAL = "acquisition-journal.json"
SAFE_AFTER_RESTART = {"failed", "cancelled", "ready", "delivery_uncertain"}


class Provider:
    def __init__(self):
        self.calls = []

    def capabilities(self):
        return {"youtube": True, "magnet": False}

    def acquire(self, source, root, stage, progress, cancelled):
        self.calls.append(source)
        stage("downloading")
        progress(4, 8)
        stage("verifying")
        path = root / "sample.mp4"
        path.write_bytes(b"testdata")
        return path


def _wait(predicate, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate()


def _record_every_journal_write(monkeypatch, root: Path, frozen: list[Path]):
    original = acquisition._JobJournal.save
    lock = threading.Lock()

    def save(self, jobs):
        original(self, jobs)
        with lock:                                   # the file is durable: the process may die now
            target = root.parent / f"frozen-{len(frozen)}"
            shutil.copytree(root, target, ignore=shutil.ignore_patterns(".acquisition.lock"))
            frozen.append(target)

    monkeypatch.setattr(acquisition._JobJournal, "save", save)


def _run_one_job(monkeypatch, tmp_path):
    root = tmp_path / "live"
    root.mkdir()
    frozen: list[Path] = []
    _record_every_journal_write(monkeypatch, root, frozen)
    provider, deliveries = Provider(), []
    jobs = acquisition.LinkJobs(root, provider, lambda owner, path: deliveries.append(path),
                                lambda owner: True)
    try:
        jobs.submit("guest-session-secret", YOUTUBE, "guest-request-secret")
        _wait(lambda: jobs.snapshot()[0]["stage"] == "ready")
    finally:
        jobs.close()
        monkeypatch.undo()                           # recovery runs must not keep recording
    assert len(provider.calls) == 1 and len(deliveries) == 1
    return list(frozen)


def _stages(directory: Path) -> list[str]:
    return [row["stage"] for row in json.loads((directory / JOURNAL).read_text())["jobs"]]


def test_every_durable_instant_is_observed_and_never_contains_secrets(monkeypatch, tmp_path):
    frozen = _run_one_job(monkeypatch, tmp_path)
    seen = [_stages(path)[-1] for path in frozen]
    # pending receipt, in-flight stage, delivery intent (queueing) and the final receipt.
    assert seen[0] == "pending" and "queueing" in seen and seen[-1] == "ready"
    for path in frozen:
        text = (path / JOURNAL).read_text()
        assert "guest-session-secret" not in text and "guest-request-secret" not in text
        assert str(tmp_path) not in text and "sample.mp4" not in text


def test_restart_after_a_crash_at_any_write_never_acts_alone(monkeypatch, tmp_path):
    frozen = _run_one_job(monkeypatch, tmp_path)
    assert len(frozen) >= 4
    for index, directory in enumerate(frozen):
        before = _stages(directory)[-1]
        provider, deliveries = Provider(), []
        jobs = acquisition.LinkJobs(directory, provider, lambda owner, path: deliveries.append(path),
                                    lambda owner: True)
        try:
            row = jobs.snapshot("a-new-session")[0]
            time.sleep(0.05)                          # a stray worker would have started by now
            assert provider.calls == [] and deliveries == [], (index, before)
            assert row["stage"] in SAFE_AFTER_RESTART, (index, before, row)
            assert row["can_cancel"] is False
            if before in {"queueing", "delivery_uncertain"}:
                assert row["stage"] == "delivery_uncertain"   # may already be in Up Next
            if before in {"pending", "resolving", "downloading", "verifying"}:
                assert row["stage"] == "failed"
            assert row["error"] and str(directory) not in json.dumps(row)
        finally:
            jobs.close()


def test_the_only_way_forward_after_each_crash_is_one_explicit_safe_action(monkeypatch, tmp_path):
    frozen = _run_one_job(monkeypatch, tmp_path)
    for index, directory in enumerate(frozen):
        before = _stages(directory)[-1]
        provider, deliveries = Provider(), []
        jobs = acquisition.LinkJobs(directory, provider, lambda owner, path: deliveries.append(path),
                                    lambda owner: True)
        try:
            known = jobs.snapshot()[0]["id"]
            new = jobs.submit("fresh-session", YOUTUBE, f"request-{index}")
            if before in {"queueing", "delivery_uncertain"}:
                # Delivery may already have happened: join it, never download or queue again.
                assert new == known
                time.sleep(0.05)
                assert provider.calls == [] and deliveries == []
            elif before == "ready" and (directory / known).is_dir():
                # Verified retained media: deliberate re-queue, one delivery, no second download.
                _wait(lambda: any(r["id"] == new and r["stage"] == "ready" for r in jobs.snapshot()))
                assert provider.calls == [] and len(deliveries) == 1
            else:
                # Interrupted/failed: an explicit new request downloads exactly once, delivers once.
                assert new != known
                _wait(lambda: any(r["id"] == new and r["stage"] == "ready" for r in jobs.snapshot()))
                assert len(provider.calls) == 1 and len(deliveries) == 1
            assert len([r for r in jobs.snapshot() if r["stage"] in {"pending", "resolving",
                        "downloading", "verifying", "queueing"}]) == 0
        finally:
            jobs.close()


def test_a_crash_never_deletes_media_that_may_be_queued(monkeypatch, tmp_path):
    frozen = _run_one_job(monkeypatch, tmp_path)
    for directory in frozen:
        media = list(directory.glob("*/sample.mp4"))
        before = _stages(directory)[-1]
        jobs = acquisition.LinkJobs(directory, Provider(), lambda owner, path: None, lambda owner: True)
        try:
            jobs.snapshot()
        finally:
            jobs.close()
        if before in {"queueing", "delivery_uncertain", "ready"} and media:
            assert all(path.is_file() and path.read_bytes() == b"testdata" for path in media)


@pytest.mark.parametrize("stage", ["pending", "resolving", "downloading", "verifying", "queueing",
                                   "ready", "failed", "cancelled", "delivery_uncertain"])
def test_every_journal_stage_recovers_deterministically_twice(tmp_path, stage):
    payload = {"schema": acquisition.JOURNAL_SCHEMA, "jobs": [
        {"id": "c" * 24, "kind": "youtube", "identity": "abcdefghijk", "stage": stage}]}
    (tmp_path / JOURNAL).write_text(json.dumps(payload), encoding="utf-8")
    outcomes = []
    for _ in range(2):
        jobs = acquisition.LinkJobs(tmp_path, Provider(), lambda owner, path: None, lambda owner: True)
        try:
            row = jobs.snapshot()[0]
            outcomes.append((row["stage"], row["error"]))
        finally:
            jobs.close()
    # The first restart may explain an interruption; the stage itself must never drift.
    assert outcomes[0][0] == outcomes[1][0] and outcomes[0][0] in SAFE_AFTER_RESTART


class FullDiskProvider(Provider):
    """Writes a partial file, then the filesystem runs out of space."""

    def __init__(self):
        super().__init__()
        self.full = True

    def acquire(self, source, root, stage, progress, cancelled):
        if self.full:
            self.calls.append(source)
            stage("downloading")
            (root / "partial.mp4").write_bytes(b"part")
            raise OSError(28, "No space left on device")
        return super().acquire(source, root, stage, progress, cancelled)


def test_disk_full_during_download_cleans_staging_and_retries_exactly_once(tmp_path):
    provider = FullDiskProvider()
    deliveries = []
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda owner, path: deliveries.append(path),
                                lambda owner: True)
    try:
        ident = jobs.submit("owner", YOUTUBE, "request-1")
        _wait(lambda: any(r["id"] == ident and r["stage"] == "failed" for r in jobs.snapshot()))
        row = next(r for r in jobs.snapshot("owner") if r["id"] == ident)
        assert row["error"] == "Acquisition could not finish on this host." and row["can_retry"] is True
        assert deliveries == [] and not (tmp_path / ident).exists()  # abandoned staging is cleaned
        saved = (tmp_path / JOURNAL).read_text()
        assert "partial.mp4" not in saved and str(tmp_path) not in saved
        assert json.loads(saved)["jobs"][0]["stage"] == "failed"
        provider.full = False
        retry = jobs.retry("owner", ident)
        _wait(lambda: any(r["id"] == retry and r["stage"] == "ready" for r in jobs.snapshot()))
        assert len(provider.calls) == 2 and len(deliveries) == 1
        assert deliveries[0].read_bytes() == b"testdata"
    finally:
        jobs.close()


def test_disk_full_while_cleaning_staging_keeps_the_room_usable(monkeypatch, tmp_path):
    host_os = acquisition.os
    frozen = {"full": True}
    real_unlink, real_rmdir = host_os.unlink, host_os.rmdir

    def full_unlink(*args, **kwargs):
        if frozen["full"]:
            raise OSError(28, "No space left on device")
        return real_unlink(*args, **kwargs)

    def full_rmdir(*args, **kwargs):
        if frozen["full"]:
            raise OSError(28, "No space left on device")
        return real_rmdir(*args, **kwargs)

    monkeypatch.setattr(host_os, "unlink", full_unlink)
    monkeypatch.setattr(host_os, "rmdir", full_rmdir)
    provider = FullDiskProvider()
    deliveries = []
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda owner, path: deliveries.append(path),
                                lambda owner: True)
    try:
        ident = jobs.submit("owner", YOUTUBE, "request-1")
        _wait(lambda: any(r["id"] == ident and r["stage"] == "failed" for r in jobs.snapshot()))
        assert (tmp_path / ident).exists()  # cleanup could not run; nothing unsafe was deleted
        assert json.loads((tmp_path / JOURNAL).read_text())["jobs"][0]["stage"] == "failed"
        frozen["full"] = False
        provider.full = False
        retry = jobs.retry("owner", ident)
        _wait(lambda: any(r["id"] == retry and r["stage"] == "ready" for r in jobs.snapshot()))
        assert len(deliveries) == 1  # the worker survived the ENOSPC cleanup and still delivers
    finally:
        jobs.close()


def test_disk_full_before_staging_preserves_existing_media_and_retries(tmp_path, monkeypatch):
    provider = Provider()
    deliveries = []
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda owner, path: deliveries.append(path),
                                lambda owner: True)
    try:
        first = jobs.submit("owner", YOUTUBE, "request-1")
        _wait(lambda: any(r["id"] == first and r["stage"] == "ready" for r in jobs.snapshot()))
        real_mkdir = Path.mkdir

        def full_mkdir(self, *args, **kwargs):
            if kwargs.get("exist_ok"):  # room bookkeeping may ensure an existing directory
                return real_mkdir(self, *args, **kwargs)
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(Path, "mkdir", full_mkdir)
        other = "https://www.youtube.com/watch?v=zzzzzzzzzzz"  # different source: no reuse
        second = jobs.submit("owner", other, "request-2")
        _wait(lambda: any(r["id"] == second and r["stage"] == "failed" for r in jobs.snapshot()))
        assert not (tmp_path / second).exists()
        assert (tmp_path / first / "sample.mp4").read_bytes() == b"testdata"
        assert len(deliveries) == 1
        monkeypatch.setattr(Path, "mkdir", real_mkdir)
        retry = jobs.retry("owner", second)
        _wait(lambda: any(r["id"] == retry and r["stage"] == "ready" for r in jobs.snapshot()))
        assert len(provider.calls) == 2 and len(deliveries) == 2
        assert deliveries[1].read_bytes() == b"testdata"
    finally:
        jobs.close()


def _restored(tmp_path, records):
    (tmp_path / JOURNAL).write_text(json.dumps({"schema": acquisition.JOURNAL_SCHEMA, "jobs": records}))
    return acquisition.LinkJobs(tmp_path, Provider(), lambda *_: None, lambda _o: True)


def test_shutdown_cancel_is_recorded_and_restored_as_interrupted(tmp_path):
    """close() cuts a pending job short: the journal says so and the restart is honest (#3900)."""
    first = acquisition.LinkJobs(tmp_path, Provider(), lambda *_: None, lambda _o: True)
    first._start_worker = lambda job: None  # keep the job pending: no worker thread
    first.submit("owner", YOUTUBE, "request-1")
    first.close()
    saved = json.loads((tmp_path / JOURNAL).read_text())["jobs"][0]
    assert saved["stage"] == "cancelled" and saved["interrupted"] is True
    jobs = acquisition.LinkJobs(tmp_path, Provider(), lambda *_: None, lambda _o: True)
    try:
        row = jobs.snapshot()[0]
        assert row["stage"] == "cancelled" and row["interrupted"] is True
        assert row["error"] == acquisition.INTERRUPTED_MESSAGE
    finally:
        jobs.close()


@pytest.mark.parametrize("by_user", [False, True])
def test_a_running_download_stopped_by_a_second_close_stays_interrupted(tmp_path, by_user):
    """The daemon closes the room's links and then its server, and each closes the same jobs (#10498)."""
    asked, go = threading.Event(), threading.Event()

    class Busy(Provider):
        def acquire(self, source, root, stage, progress, cancelled):
            stage("downloading")
            _wait(cancelled)
            asked.set()
            assert go.wait(5)  # still ending when the second close arrives
            raise acquisition.LinkError(409, "stopped")

    first = acquisition.LinkJobs(tmp_path, Busy(), lambda *_: None, lambda _o: True)
    job_id = first.submit("owner", YOUTUBE, "request-1")
    _wait(lambda: first.snapshot()[0]["stage"] == "downloading")
    if by_user:
        first.cancel("owner", job_id)
    first.close()
    assert asked.wait(5)
    first.close()
    go.set()
    _wait(lambda: first._worker is None)
    jobs = acquisition.LinkJobs(tmp_path, Provider(), lambda *_: None, lambda _o: True)
    try:
        row = jobs.snapshot("a-new-guest")[0]
        assert row["stage"] == "cancelled"
        assert (row["interrupted"], row["can_retry"]) == (not by_user, not by_user)
        assert row["error"] == ("" if by_user else acquisition.INTERRUPTED_MESSAGE)
    finally:
        jobs.close()


def test_the_daemon_exits_only_after_a_running_download_has_cleared_up(tmp_path):
    """Its thread ends with the process: cut short, a normal stop came back as a crash with a part-file (#10498)."""
    stopping, ended = threading.Event(), threading.Event()

    class Slow(Provider):
        kinds, probe, launcher = frozenset({"youtube"}), "", ""
        search_available = magnet_search_available = lambda self: False

        def acquire(self, source, root, stage, progress, cancelled):
            (root / "sample.mp4.part").write_bytes(b"test")
            stage("downloading")
            _wait(cancelled)
            stopping.set()
            assert ended.wait(3)  # the tool and its sandbox take a moment to end
            raise acquisition.LinkError(409, "stopped")

    server = SimpleNamespace(link_jobs=None, link_readiness_provider=None, stopping=threading.Event(),
                             session_key_active=lambda _key: True)
    links = headless_links.DaemonLinks(server, tmp_path, {"portal_link_youtube": True},
                                       provider_factory=lambda _kinds: Slow())
    links.attach()
    server.link_jobs.submit("owner", YOUTUBE, "request-1")
    _wait(lambda: server.link_jobs.snapshot()[0]["stage"] == "downloading")
    closing = threading.Thread(target=links.close)
    closing.start()
    assert stopping.wait(3)
    closing.join(0.1)
    assert closing.is_alive(), "the process would end here, before its download has"
    ended.set()
    closing.join(5)
    root = server.link_jobs.root  # as the process would leave it, this instant
    saved = json.loads((root / JOURNAL).read_text())["jobs"][0]
    assert (saved["stage"], saved["interrupted"]) == ("cancelled", True)
    assert not list(root.rglob("*.part"))


def test_user_cancel_is_not_marked_interrupted(tmp_path):
    first = acquisition.LinkJobs(tmp_path, Provider(), lambda *_: None, lambda _o: True)
    first._start_worker = lambda job: None
    job_id = first.submit("owner", YOUTUBE, "request-1")
    first.cancel("owner", job_id)
    first.close()
    assert "interrupted" not in json.loads((tmp_path / JOURNAL).read_text())["jobs"][0]
    jobs = acquisition.LinkJobs(tmp_path, Provider(), lambda *_: None, lambda _o: True)
    try:
        row = jobs.snapshot()[0]
        assert row["stage"] == "cancelled" and row["interrupted"] is False
        assert row["error"] == ""
    finally:
        jobs.close()


def test_old_journal_without_interrupted_field_still_loads_as_cancelled(tmp_path):
    jobs = _restored(tmp_path, [{"id": "a" * 24, "kind": "youtube", "identity": "abcdefghijk",
                                 "stage": "cancelled"},
                                {"id": "b" * 24, "kind": "youtube", "identity": "bbbbbbbbbbb",
                                 "stage": "cancelled", "interrupted": "yes"}])
    try:
        assert [(r["stage"], r["interrupted"]) for r in jobs.snapshot()] == [("cancelled", False)] * 2
    finally:
        jobs.close()


class BlockingProvider(Provider):
    """Holds a download mid-transfer until the room cancels it."""

    def __init__(self):
        super().__init__()
        self.started = threading.Event()

    def acquire(self, source, root, stage, progress, cancelled):
        self.calls.append(source)
        stage("downloading")
        progress(4, 8)
        self.started.set()
        while not cancelled():
            time.sleep(0.01)
        raise acquisition.LinkError(409, "cancelled")


def test_restart_mid_download_is_recorded_and_restored_as_interrupted(tmp_path):
    """The headline case: close() lands while bytes are flowing (#3900)."""
    provider = BlockingProvider()
    first = acquisition.LinkJobs(tmp_path, provider, lambda *_: None, lambda _o: True)
    first.submit("owner", YOUTUBE, "request-1")
    assert provider.started.wait(5)
    worker = first._worker
    assert worker is not None
    first.close()
    # The worker, not close(), owns the last interrupted receipt and journal
    # lock release. On Windows polling an unlocked raw file can collide with
    # atomic replacement, and a restart before release is not a restart.
    worker.join(timeout=10)
    assert not worker.is_alive(), "acquisition worker did not release its journal"
    assert first._journal is None and not first._journal_error
    saved = json.loads((tmp_path / JOURNAL).read_text(encoding="utf-8"))["jobs"][0]
    assert saved["stage"] == "cancelled"
    assert saved["interrupted"] is True and "owner" not in json.dumps(saved)
    jobs = acquisition.LinkJobs(tmp_path, Provider(), lambda *_: None, lambda _o: True)
    try:
        row = jobs.snapshot("new-session")[0]
        assert (row["stage"], row["interrupted"], row["error"]) == (
            "cancelled", True, acquisition.INTERRUPTED_MESSAGE)
        assert row["can_retry"] is True and row["can_cancel"] is False
    finally:
        jobs.close()


def test_restored_interrupted_row_offers_retry_to_an_active_guest_once(tmp_path):
    first = acquisition.LinkJobs(tmp_path, Provider(), lambda *_: None, lambda _o: True)
    first._start_worker = lambda job: None
    interrupted = first.submit("owner", YOUTUBE, "request-1")
    first.close()
    provider, deliveries = Provider(), []
    active = {"new-session"}
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda owner, path: deliveries.append((owner, path)),
                                lambda owner: owner in active)
    try:
        assert jobs.snapshot()[0]["can_retry"] is False            # no session, no affordance
        assert jobs.snapshot("stale-session")[0]["can_retry"] is False
        with pytest.raises(acquisition.LinkError) as exc:
            jobs.retry("stale-session", interrupted)
        assert exc.value.status == 401
        attempt = jobs.retry("new-session", interrupted)
        assert attempt != interrupted
        _wait(lambda: any(r["id"] == attempt and r["stage"] == "ready" for r in jobs.snapshot()))
        assert len(provider.calls) == 1 and [o for o, _ in deliveries] == ["new-session"]
    finally:
        jobs.close()


@pytest.mark.parametrize("record", [
    {"stage": "cancelled"},                          # plain (user) cancel from an older journal
    {"stage": "failed"},
    {"stage": "downloading", "interrupted": True},   # crash mid-download: restored as failed
])
def test_only_restart_interrupted_rows_are_adoptable(tmp_path, record):
    jobs = _restored(tmp_path, [{"id": "a" * 24, "kind": "youtube", "identity": "abcdefghijk", **record}])
    try:
        row = jobs.snapshot("new-session")[0]
        if record["stage"] == "cancelled":
            assert row["can_retry"] is False
            with pytest.raises(acquisition.LinkError) as exc:
                jobs.retry("new-session", "a" * 24)
            assert exc.value.status == 404
        else:
            assert row["can_retry"] and row["can_remove"]
    finally:
        jobs.close()


def test_portal_labels_an_interrupted_row_and_shows_retry_from_can_retry():
    # The retry contract moved to paintIncoming; old snapshots sliced renderLinkJobs.
    import portal_page_js
    js = portal_page_js.JS
    paint_start = js.index("function paintIncoming(){")
    paint_end = js.index("const transfers=rows.filter", paint_start)
    row_rendering = js[paint_start:paint_end]
    assert 'status:job.interrupted?"Interrupted"' in row_rendering
    assert 'job.can_retry?"retry"' in row_rendering


@pytest.mark.parametrize("stage", ["failed", "downloading"])
def test_host_can_retry_restored_failed_receipt_but_guest_cannot(tmp_path, stage):
    ident = "a" * 24
    jobs = _restored(tmp_path, [{"id": ident, "kind": "youtube",
                                 "identity": "abcdefghijk", "stage": stage}])
    jobs._start_worker = lambda job: None
    try:
        guest = jobs.snapshot("guest")[0]
        assert guest["can_retry"] and guest["can_remove"]
        host = jobs.snapshot("host", host=True)[0]
        assert host["can_retry"] and host["can_remove"]
        new = jobs.retry("guest", ident)
        assert new != ident
        assert jobs.retry("host", ident, host=True) == new
        rows = jobs.snapshot("host", host=True)
        assert len(rows) == 2 and rows[0]["superseded"] and rows[1]["stage"] == "pending"
        assert jobs.provider.calls == []
    finally:
        jobs.close()


def test_failed_receipt_removal_is_durable_and_cannot_remove_uncertain_delivery(tmp_path):
    failed, uncertain = "a" * 24, "b" * 24
    jobs = _restored(tmp_path, [
        {"id": failed, "kind": "youtube", "identity": "abcdefghijk", "stage": "failed"},
        {"id": uncertain, "kind": "youtube", "identity": "bbbbbbbbbbb", "stage": "delivery_uncertain"},
    ])
    try:
        assert jobs.snapshot("guest")[0]["can_remove"]
        with pytest.raises(acquisition.LinkError) as exc:
            jobs.remove_failed("host", uncertain, host=True)
        assert exc.value.status == 409
        revision = jobs.revision()
        jobs.remove_failed("guest", failed)
        assert jobs.revision() > revision
        assert [row["id"] for row in jobs.snapshot()] == [uncertain]
        with pytest.raises(acquisition.LinkError) as exc:
            jobs.retry("host", failed, host=True)
        assert exc.value.status == 404
        assert not jobs.provider.calls
    finally:
        jobs.close()
    reopened = acquisition.LinkJobs(tmp_path, Provider(), lambda *_: None, lambda _: True)
    try:
        assert [row["id"] for row in reopened.snapshot()] == [uncertain]
    finally:
        reopened.close()


def test_failed_receipt_removal_rolls_back_if_save_fails(tmp_path, monkeypatch):
    ident = "a" * 24
    jobs = _restored(tmp_path, [{"id": ident, "kind": "youtube",
                                 "identity": "abcdefghijk", "stage": "failed"}])
    try:
        def fail(_records):
            raise OSError("disk full")
        monkeypatch.setattr(jobs._journal, "save", fail)
        with pytest.raises(acquisition.LinkError) as exc:
            jobs.remove_failed("host", ident, host=True)
        assert exc.value.status == 503
        assert [row["id"] for row in jobs.snapshot()] == [ident]
        assert json.loads((tmp_path / JOURNAL).read_text())["jobs"][0]["id"] == ident
        assert not jobs.provider.calls
    finally:
        jobs.close()


def test_revoked_host_cannot_remove_or_retry_restored_receipt(tmp_path):
    ident = "a" * 24
    jobs = _restored(tmp_path, [{"id": ident, "kind": "youtube",
                                 "identity": "abcdefghijk", "stage": "failed"}])
    jobs.owner_active = lambda _: False
    try:
        row = jobs.snapshot("host", host=True)[0]
        assert not row["can_retry"] and not row["can_remove"]
        for action in (jobs.retry, jobs.remove_failed):
            with pytest.raises(acquisition.LinkError) as exc:
                action("host", ident, host=True)
            assert exc.value.status == 401
        assert jobs.snapshot()[0]["id"] == ident
    finally:
        jobs.close()


def test_http_host_can_retry_and_remove_restored_failures_with_csrf(tmp_path, monkeypatch):
    from test_portal import PortalRig, decode, login

    failed, retryable = "a" * 24, "b" * 24
    (tmp_path / JOURNAL).write_text(json.dumps({"schema": acquisition.JOURNAL_SCHEMA, "jobs": [
        {"id": failed, "kind": "youtube", "identity": "abcdefghijk", "stage": "failed"},
        {"id": retryable, "kind": "youtube", "identity": "bbbbbbbbbbb", "stage": "failed"},
    ]}), encoding="utf-8")
    rig = PortalRig()
    jobs = acquisition.LinkJobs(tmp_path, Provider(), lambda *_: None, rig.server.session_key_active)
    jobs._start_worker = lambda job: None
    rig.server.link_jobs = jobs
    try:
        origin = "http://" + rig.host
        monkeypatch.setattr(rig.server, "is_host_client", lambda _: False)
        _, guest, guest_cookie = login(rig, name="Guest")
        monkeypatch.setattr(rig.server, "is_host_client", lambda _: True)
        _, host, host_cookie = login(rig, name="Host")
        assert rig.server.session_is_host(host_cookie.partition("=")[2])
        for verb in ("remove", "retry"):
            assert rig.request("POST", "/api/link-jobs/" + verb, {"id": failed},
                               cookie=guest_cookie, origin=origin)[0] == 403
            assert rig.request("POST", "/api/link-jobs/" + verb, {"id": failed},
                               cookie=host_cookie, origin=origin)[0] == 403
        status, body, _ = rig.request("GET", "/api/status", cookie=host_cookie)
        assert status == 200
        assert all(row["can_remove"] and row["can_retry"] for row in decode(body)["state"]["link_jobs"])
        status, body, _ = rig.request("GET", "/api/status", cookie=guest_cookie)
        assert status == 200
        assert all(row["can_remove"] and row["can_retry"] for row in decode(body)["state"]["link_jobs"])
        auth = {"cookie": guest_cookie, "csrf": guest["csrf"], "origin": origin}
        assert rig.request("POST", "/api/link-jobs/remove", {"id": failed}, **auth)[0] == 200
        status, body, _ = rig.request("POST", "/api/link-jobs/retry", {"id": retryable}, **auth)
        assert status == 202 and decode(body)["id"] != retryable
        assert failed not in [row["id"] for row in jobs.snapshot()]
        assert not jobs.provider.calls
    finally:
        rig.close()

def test_same_origin_owner_recovery_restores_queue_controls_without_elevating_guest(tmp_path):
    from test_portal import PortalRig, decode

    ident = "a" * 24
    (tmp_path / JOURNAL).write_text(json.dumps({"schema": acquisition.JOURNAL_SCHEMA, "jobs": [
        {"id": ident, "kind": "youtube", "identity": "abcdefghijk", "stage": "failed"},
    ]}), encoding="utf-8")
    rig = PortalRig()
    jobs = acquisition.LinkJobs(tmp_path, Provider(), lambda *_: None, rig.server.session_key_active)
    jobs._start_worker = lambda job: None
    rig.server.link_jobs = jobs
    try:
        old, old_csrf, _ = rig.server.create_session("Owner", is_host=False)
        guest_cookie = "sc_portal_session=" + old
        origin = "http://" + rig.host
        status, body, _ = rig.request("GET", "/api/session", cookie=guest_cookie)
        assert status == 200
        data = decode(body)
        assert data["local_host"] is True and data["room"]["can_rename"] is False
        rig.server.pin_required = False
        status, body, headers = rig.request("POST", "/api/login", {"pin": "", "name": "Owner"},
                                            cookie=guest_cookie, origin=origin)
        assert status == 200
        host = decode(body)
        host_cookie = headers["Set-Cookie"].split(";", 1)[0]
        assert host_cookie != guest_cookie and host["csrf"] != old_csrf
        assert host["room"]["can_rename"] is True
        assert not rig.server.session_is_host(old)
        for cookie in (guest_cookie, host_cookie):
            status, body, _ = rig.request("GET", "/api/status", cookie=cookie)
            assert status == 200
            row = decode(body)["state"]["link_jobs"][0]
            assert row["can_retry"] and row["can_remove"]
        # A guest remains a guest, but may remove failed shared receipts.
        assert rig.request("POST", "/api/link-jobs/remove", {"id": ident}, cookie=guest_cookie,
                           csrf=old_csrf, origin=origin)[0] == 200
        assert rig.request("POST", "/api/link-jobs/remove", {"id": ident}, cookie=host_cookie,
                           csrf=host["csrf"], origin=origin)[0] == 404
        assert jobs.snapshot() == [] and not jobs.provider.calls
    finally:
        rig.close()


def test_queue_status_and_mutation_share_the_live_guest_capability_policy(tmp_path):
    import room_policy
    from test_portal import PortalRig, decode

    ident = "a" * 24
    (tmp_path / JOURNAL).write_text(json.dumps({"schema": acquisition.JOURNAL_SCHEMA, "jobs": [
        {"id": ident, "kind": "youtube", "identity": "abcdefghijk", "stage": "failed"},
    ]}), encoding="utf-8")
    rig = PortalRig()
    jobs = acquisition.LinkJobs(tmp_path, Provider(), lambda *_: None, rig.server.session_key_active)
    jobs._start_worker = lambda job: None
    rig.server.link_jobs = jobs
    rig.server.capability_policy_path = tmp_path / room_policy.FILE_NAME
    try:
        guest, csrf, _ = rig.server.create_session("Guest", is_host=False)
        host, _, _ = rig.server.create_session("Host", is_host=True)
        rig.server._sessions[rig.server._session_key(host)].is_host = True  # as the login path does
        guest_cookie, host_cookie = ("sc_portal_session=" + token for token in (guest, host))
        origin = "http://" + rig.host
        for preset in ("house_guest", "view_only", "house_guest"):
            assert room_policy.save(rig.server.capability_policy_path, preset)
            for cookie in (guest_cookie, host_cookie):
                status, body, _ = rig.request("GET", "/api/status", cookie=cookie)
                assert status == 200
                row = decode(body)["state"]["link_jobs"][0]
                assert row["id"] == ident and row["stage"] == "failed"
                allowed = preset == "house_guest" or cookie == host_cookie
                assert row["can_retry"] is allowed and row["can_remove"] is allowed
            if preset == "view_only":
                for verb in ("retry", "remove", "cancel"):
                    status, body, _ = rig.request("POST", "/api/link-jobs/" + verb, {"id": ident},
                                                  cookie=guest_cookie, csrf=csrf, origin=origin)
                    assert status == 403 and decode(body)["code"] == "portal.missing_capability"
                assert jobs.snapshot()[0]["id"] == ident
        assert rig.request("POST", "/api/link-jobs/remove", {"id": ident}, cookie=guest_cookie,
                           csrf=csrf, origin=origin)[0] == 200
        assert jobs.snapshot() == [] and not jobs.provider.calls
    finally:
        rig.close()
