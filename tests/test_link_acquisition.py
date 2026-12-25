"""Headless link acquisition contract; no real network/downloads or receivers."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import threading
import time

import pytest

import link_acquisition as acquisition


YOUTUBE = "https://www.youtube.com/watch?v=abcdefghijk"
HASH = "a" * 40
MAGNET = "magnet:?xt=urn:btih:" + HASH


@pytest.mark.parametrize("url", [
    YOUTUBE, "https://youtu.be/abcdefghijk?t=20",
    "https://m.youtube.com/watch?v=abcdefghijk&list=ignored",
    "https://www.youtube.com/shorts/abcdefghijk",
])
def test_youtube_links_canonicalise_to_one_video(url):
    assert acquisition.parse_link(url) == acquisition.Source("youtube", "abcdefghijk")
    assert acquisition.parse_link(url).url == YOUTUBE


def test_magnets_ignore_untrusted_trackers_webseeds_and_display_names():
    source = acquisition.parse_link(MAGNET + "&tr=http%3A%2F%2F127.0.0.1%2Fadmin&"
                                     "ws=file%3A%2F%2F%2Fsecret&dn=untrusted")
    assert source.url == MAGNET
    b32 = base64.b32encode(bytes.fromhex(HASH)).decode()
    assert acquisition.parse_link("magnet:?xt=urn:btih:" + b32) == source


@pytest.mark.parametrize("value", [
    None, "", "file:///etc/passwd", "http://www.youtube.com/watch?v=abcdefghijk",
    "https://www.youtube.com.evil.invalid/watch?v=abcdefghijk",
    "https://user@www.youtube.com/watch?v=abcdefghijk",
    "https://www.youtube.com:444/watch?v=abcdefghijk",
    "https://www.youtube.com/playlist?list=abc",
    YOUTUBE + "&v=12345678901", "magnet:?xt=urn:btmh:abc",
    MAGNET + "&xt=urn:btih:" + "b" * 40,
    "magnet:?xt=urn:btih:bad", YOUTUBE + "\n",
    "https://127.0.0.1/media.mp4", "x" * 1600,
])
def test_invalid_source_never_reaches_a_worker(value):
    # Outer whitespace is deliberately allowed, but embedded whitespace is not.
    if value == YOUTUBE + "\n":
        assert acquisition.parse_link(value).url == YOUTUBE
    else:
        with pytest.raises(acquisition.LinkError):
            acquisition.parse_link(value)


def _encode(value):
    if isinstance(value, int):
        return b"i" + str(value).encode() + b"e"
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, list):
        return b"l" + b"".join(_encode(item) for item in value) + b"e"
    return b"d" + b"".join(_encode(k) + _encode(v) for k, v in sorted(value.items())) + b"e"


def _torrent(info):
    raw = _encode(info)
    root = _encode({b"announce": b"http://127.0.0.1/admin",
                    b"info": info, b"url-list": b"http://localhost/secret"})
    return root, hashlib.sha1(raw).hexdigest(), raw


def _info(files=None):
    if files is None:
        return {b"name": b"demo.mp4", b"length": 8, b"piece length": 16,
                b"pieces": b"x" * 20}
    total = sum(item[b"length"] for item in files)
    return {b"name": b"demo", b"files": files, b"piece length": 16,
            b"pieces": b"x" * (20 * ((total + 15) // 16))}


def test_torrent_metadata_infohash_and_path_selection():
    raw, digest, info = _torrent(_info([
        {b"length": 1, b"path": [b"notes.txt"]},
        {b"length": 8, b"path": [b"clip.mp4"]},
        {b"length": 3, b"path": [b"audio.mp3"]},
    ]))
    result = acquisition.inspect_torrent(raw, digest)
    assert result.index == 2 and result.size == 8
    assert result.relative == Path("demo/clip.mp4")
    assert result.info == info
    assert b"127.0.0.1" not in result.info and b"url-list" not in result.info
    with pytest.raises(acquisition.LinkError):
        acquisition.inspect_torrent(raw, "b" * 40)


@pytest.mark.parametrize("component", [b"..", b".", b"/etc", b"C:\\secret", b"../escape.mp4",
                                       b"CON.mp4", b"invalid\x00.mp4"])
def test_torrent_rejects_unsafe_paths_before_payload_download(component):
    raw, digest, _ = _torrent(_info([{b"length": 8, b"path": [component]}]))
    with pytest.raises(acquisition.LinkError):
        acquisition.inspect_torrent(raw, digest)


def test_torrent_rejects_private_and_oversized_metadata():
    private = _info()
    private[b"private"] = 1
    raw, digest, _ = _torrent(private)
    with pytest.raises(acquisition.LinkError):
        acquisition.inspect_torrent(raw, digest)
    large = _info()
    large[b"length"] = acquisition.MAX_BYTES + 1
    raw, digest, _ = _torrent(large)
    with pytest.raises(acquisition.LinkError) as exc:
        acquisition.inspect_torrent(raw, digest)
    assert exc.value.status == 413


def test_acquired_media_must_be_private_regular_single_link_inside_staging(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"media")

    linked = staging / "linked.mp4"
    try:
        linked.hardlink_to(outside)
    except OSError as exc:
        pytest.skip(f"filesystem cannot create hard links: {exc}")
    with pytest.raises(acquisition.LinkError):
        acquisition._safe_media(staging, linked)

    alias = staging / "alias.mp4"
    alias.symlink_to(outside)
    with pytest.raises(acquisition.LinkError):
        acquisition._safe_media(staging, alias)

    escaped = tmp_path / "escaped.mp4"
    escaped.write_bytes(b"media")
    with pytest.raises(acquisition.LinkError):
        acquisition._safe_media(staging, escaped)
    assert outside.read_bytes() == b"media"


class FakeProvider:
    def __init__(self):
        self.started = threading.Event()
        self.resume = threading.Event()
        self.calls = []

    def capabilities(self):
        return {"youtube": True, "magnet": True}

    def acquire(self, source, root, stage, progress, cancelled):
        self.calls.append(source)
        stage("downloading")
        progress(3, 8)
        self.started.set()
        while not self.resume.wait(0.01):
            if cancelled():
                raise acquisition.LinkError(409, "Acquisition cancelled.")
        stage("verifying")
        path = root / "sample.mp4"
        path.write_bytes(b"testdata")
        return path


def _wait_for(predicate, timeout=30):
    # A generous ceiling, not a latency budget: it returns as soon as the state is
    # reached, and only a hung worker ever waits it out. A 3s bound failed under
    # host load (#699).
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate(), "acquisition did not reach expected state"


def test_close_before_worker_starts_cancels_scope_and_releases_journal(monkeypatch, tmp_path):
    class DeferredRuntime:
        def scope(self):
            self.owner_scope = acquisition.task_runtime.Scope()
            return self.owner_scope

        def spawn_daemon(self, _name, _scope, fn, *, thread_name=None):
            self.worker = fn
            self.thread_name = thread_name
            return object()

    runtime = DeferredRuntime()
    monkeypatch.setattr(acquisition.task_runtime, "shared", lambda: runtime)
    provider = FakeProvider()
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda *args: None, lambda owner: True)
    jobs.submit("owner", YOUTUBE, "request")
    jobs.close()

    assert runtime.owner_scope.cancelled
    assert runtime.thread_name == "room-link-acquisition"
    reopened = acquisition.LinkJobs(tmp_path, FakeProvider(), lambda *args: None,
                                    lambda owner: True)
    try:
        assert reopened.storage_available()
        assert reopened.snapshot()[0]["stage"] == "cancelled"
        runtime.worker(runtime.owner_scope)
        assert provider.calls == []
    finally:
        reopened.close()


def test_room_jobs_progress_dedup_privacy_and_verified_queue_delivery(tmp_path):
    provider = FakeProvider()
    deliveries = []
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda owner, path: deliveries.append((owner, path)),
                                lambda owner: True)
    try:
        job_id = jobs.submit("owner-key", YOUTUBE, "request-1")
        assert provider.started.wait(2)
        assert jobs.submit("owner-key", YOUTUBE, "request-1") == job_id
        assert jobs.submit("other-key", "https://youtu.be/abcdefghijk", "request-2") == job_id
        with pytest.raises(acquisition.LinkError):
            jobs.submit("other-key", MAGNET, "request-2")
        with pytest.raises(acquisition.LinkError):
            jobs.submit("owner-key", MAGNET, "request-1")
        row = jobs.snapshot("owner-key")[0]
        assert row["stage"] == "downloading" and row["received"] == 3 and row["total"] == 8
        assert row["can_cancel"] is True
        assert jobs.snapshot("other-key")[0]["can_cancel"] is False
        assert "owner-key" not in json.dumps(row) and "abcdefghijk" not in json.dumps(row)
        assert not deliveries
        provider.resume.set()
        _wait_for(lambda: jobs.snapshot()[0]["stage"] == "ready")
        assert len(deliveries) == 1 and deliveries[0][1].read_bytes() == b"testdata"
        assert jobs.submit("owner-key", YOUTUBE, "request-1") == job_id
        assert len(provider.calls) == 1
    finally:
        provider.resume.set()
        jobs.close()


@pytest.mark.parametrize("link", [YOUTUBE, MAGNET])
def test_guest_snapshot_carries_no_source_identity_url_or_path(tmp_path, link):
    """Acceptance #587: guest telemetry has no URL, hash, path or raw output."""
    provider = FakeProvider()
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda *args: None, lambda owner: True)
    source = acquisition.parse_link(link)
    try:
        jobs.submit("owner-key", link, "request")
        assert provider.started.wait(2)
        blob = json.dumps(jobs.snapshot("owner-key")[0])
        assert source.identity not in blob
        assert "magnet:" not in blob and "http" not in blob
        assert str(tmp_path) not in blob and "sample.mp4" not in blob
        assert "owner-key" not in blob
        assert jobs.snapshot("owner-key")[0]["title"] == source.label
    finally:
        provider.resume.set()
        jobs.close()


def test_revocation_or_owner_cancel_stops_acquisition_before_queue(tmp_path):
    provider = FakeProvider()
    deliveries = []
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda *args: deliveries.append(args),
                                lambda owner: True)
    try:
        job_id = jobs.submit("owner", MAGNET, "request")
        assert provider.started.wait(2)
        with pytest.raises(acquisition.LinkError) as exc:
            jobs.cancel("other", job_id)
        assert exc.value.status == 404
        jobs.revoke({"owner"})
        _wait_for(lambda: jobs.snapshot()[0]["stage"] == "cancelled")
        assert not deliveries
        _wait_for(lambda: not (tmp_path / job_id).exists())
    finally:
        provider.resume.set()
        jobs.close()


def test_no_isolation_launcher_means_no_external_worker(monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    provider = acquisition.CommandProvider(("youtube", "magnet"))
    assert provider.capabilities() == {"youtube": False, "magnet": False}


def test_room_http_submission_requires_auth_csrf_and_consent_and_publishes_progress(tmp_path):
    from test_portal import PortalRig, login, decode

    rig = PortalRig()
    provider = FakeProvider()
    deliveries = []
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda *args: deliveries.append(args),
                                rig.server.session_key_active)
    rig.server.link_jobs = jobs
    try:
        origin = "http://" + rig.host
        body = {"url": YOUTUBE, "request_id": "browser-1"}
        assert rig.request("POST", "/api/link-jobs", body, origin=origin)[0] == 403
        status, joined, cookie = login(rig, name="Submitter")
        assert status == 200
        csrf = joined["csrf"]
        assert rig.request("POST", "/api/link-jobs", body, cookie=cookie, origin=origin)[0] == 403
        status, response, _ = rig.request("POST", "/api/link-jobs", body,
                                          cookie=cookie, csrf=csrf, origin=origin)
        assert status == 202
        job_id = decode(response)["id"]
        assert provider.started.wait(2)
        status, response, _ = rig.request("GET", "/api/status", cookie=cookie)
        assert status == 200
        state = decode(response)["state"]
        assert state["link_capabilities"] == {"youtube": True, "magnet": True}
        assert state["link_jobs"][0]["id"] == job_id
        assert state["link_jobs"][0]["received"] == 3
        assert state["link_jobs"][0]["can_cancel"]
        assert "abcdefghijk" not in json.dumps(state["link_jobs"])
        status, viewer, other_cookie = login(rig, name="Viewer")
        assert status == 200
        status, response, _ = rig.request("GET", "/api/status", cookie=other_cookie)
        assert status == 200
        assert decode(response)["state"]["link_jobs"][0]["can_cancel"] is False
        assert rig.request("POST", "/api/link-jobs/cancel", {"id": job_id},
                           cookie=other_cookie, csrf=viewer["csrf"], origin=origin)[0] == 404
        provider.resume.set()
        _wait_for(lambda: jobs.snapshot()[0]["stage"] == "ready")
        assert len(deliveries) == 1
    finally:
        provider.resume.set()
        rig.close()


def test_host_disabled_by_default_has_truthful_capability_and_rejects_download(tmp_path):
    from test_portal import PortalRig, login, decode

    rig = PortalRig()
    try:
        _, joined, cookie = login(rig)
        status, response, _ = rig.request("GET", "/api/status", cookie=cookie)
        assert status == 200
        assert decode(response)["state"]["link_capabilities"] == {"youtube": False, "magnet": False}
        assert rig.request("POST", "/api/link-jobs",
                           {"url": MAGNET, "request_id": "browser-2"},
                           cookie=cookie, csrf=joined["csrf"], origin="http://" + rig.host)[0] == 503
    finally:
        rig.close()


def test_torrent_adapter_authenticates_metadata_before_downloading_and_probes(monkeypatch, tmp_path):
    from types import SimpleNamespace

    root, digest, info = _torrent(_info())
    source = acquisition.parse_link("magnet:?xt=urn:btih:" + digest + "&tr=http://127.0.0.1")
    provider = acquisition.CommandProvider(("magnet",))
    provider.launcher = "/trusted/sandbox"
    provider.tools["magnet"] = "/trusted/aria2c"
    provider.probe = "/trusted/ffprobe"
    monkeypatch.setattr(provider, "_isolation_verified", lambda kind: True)
    calls = []
    stages = []

    def fake_run(tool, args, directory, cancelled, progress, deadline, watch=None):
        calls.append((tool, args))
        if "--bt-metadata-only=true" in args:
            assert args[-1] == source.url
            assert "127.0.0.1" not in " ".join(args)
            (directory / (digest + ".torrent")).write_bytes(root)
        else:
            assert "--select-file=1" in args and "--check-integrity=true" in args
            assert Path(args[-1]).read_bytes() == b"d4:info" + info + b"e"
            assert "--dir=" + str(directory / "payload") in args
            (directory / "payload" / "demo.mp4").write_bytes(b"testdata")
            progress(8, 8)

    def fake_probe(command, **kwargs):
        assert command[:2] == [provider.launcher, provider.probe]
        assert command[command.index("-protocol_whitelist") + 1] == "file,pipe"
        assert kwargs["timeout"] == 30
        return SimpleNamespace(returncode=0, stdout=b"video\n")

    monkeypatch.setattr(provider, "_run", fake_run)
    monkeypatch.setattr(acquisition.subprocess, "run", fake_probe)
    path = provider.acquire(source, tmp_path, stages.append, lambda *args: None, lambda: False)
    assert path == tmp_path / "payload" / "demo.mp4"
    assert len(calls) == 2
    assert stages == ["resolving", "downloading", "verifying"]


def test_youtube_adapter_uses_canonical_video_not_playlist_or_user_options(monkeypatch, tmp_path):
    from types import SimpleNamespace

    provider = acquisition.CommandProvider(("youtube",))
    provider.launcher = "/trusted/sandbox"
    provider.tools["youtube"] = "/trusted/yt-dlp"
    provider.probe = "/trusted/ffprobe"
    monkeypatch.setattr(provider, "_isolation_verified", lambda kind: True)
    calls = []
    stages = []

    def fake_run(tool, args, directory, cancelled, progress, deadline):
        calls.append((tool, args))
        assert args[-1] == YOUTUBE
        assert "--ignore-config" in args and "--no-playlist" in args and "--no-cookies" in args
        assert "--max-filesize" in args
        (directory / "example.mp4").write_bytes(b"testdata")

    monkeypatch.setattr(provider, "_run", fake_run)
    monkeypatch.setattr(acquisition.subprocess, "run", lambda *args, **kw:
                        SimpleNamespace(returncode=0, stdout=b"audio\nvideo\n"))
    source = acquisition.parse_link("https://youtu.be/abcdefghijk?list=other")
    assert provider.acquire(source, tmp_path, stages.append, lambda *args: None, lambda: False).name == "example.mp4"
    assert len(calls) == 1
    assert stages == ["downloading", "verifying"]


def test_readiness_does_not_treat_directory_as_launcher_or_execute_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(acquisition.shutil, "which", lambda name: None if name == "aria2c" else "/trusted/" + name)
    monkeypatch.setattr(acquisition.subprocess, "run", lambda *args, **kwargs: pytest.fail("UI must not run probes"))
    provider = acquisition.CommandProvider(("youtube", "magnet"), launcher=str(tmp_path))
    assert provider.capabilities() == {"youtube": False, "magnet": False}
    assert provider.readiness()["youtube"]["missing"] == ["owner-configured isolation launcher"]
    assert provider.readiness()["magnet"]["missing"] == ["aria2c", "owner-configured isolation launcher"]
    assert provider.readiness()["youtube"]["isolation_verified"] is False
    assert "isolation launcher" in provider.readiness_text("youtube")


def test_headless_worker_diagnostics_report_missing_and_failed_tools_without_paths(monkeypatch, capsys):
    from types import SimpleNamespace

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    monkeypatch.setattr(acquisition.shutil, "which", lambda name: None if name == "aria2c" else "/private/" + name)
    calls = []

    def probe(command, **kwargs):
        calls.append(command)
        assert kwargs["timeout"] == 5
        if command[0].endswith("ffprobe"):
            raise acquisition.subprocess.TimeoutExpired(command, 5)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(acquisition.subprocess, "run", probe)
    assert acquisition.diagnostics_main(["--tools-only"]) == 1
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["tools"] == {"yt-dlp": "executable", "aria2c": "missing",
                               "ffprobe": "probe_timed_out", "curl": "executable"}
    assert report["launcher_configured"] is False and report["isolation_verified"] is False
    assert "/private/" not in output
    assert len(calls) == 3


def test_tools_only_success_is_not_a_claim_of_isolation(monkeypatch, capsys):
    from types import SimpleNamespace

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    monkeypatch.setattr(acquisition.shutil, "which", lambda name: "/trusted/" + name)
    monkeypatch.setattr(acquisition.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0))
    assert acquisition.diagnostics_main(["--tools-only"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["isolation_verified"] is False
    assert acquisition.diagnostics_main([]) == 1


def test_installed_cli_routes_link_check_before_gui(monkeypatch):
    import cli
    import sys

    monkeypatch.setattr(sys, "argv", ["smoothcast", "--link-check", "--tools-only"])
    monkeypatch.setattr(acquisition, "diagnostics_main",
                        lambda args: 17 if args == ["--tools-only"] else 99)
    assert cli.main() == 17


def _journal_payload(*rows):
    return {"schema": acquisition.JOURNAL_SCHEMA, "jobs": [
        {"id": ident, "kind": "youtube", "identity": "abcdefghijk", "stage": stage}
        for ident, stage in rows
    ]}


def test_restart_recovers_uncertain_delivery_without_automatic_replay(tmp_path):
    journal = tmp_path / "acquisition-journal.json"
    ident = "a" * 24
    journal.write_text(json.dumps(_journal_payload((ident, "queueing"))), encoding="utf-8")
    path = tmp_path / ident / "sample.mp4"
    path.parent.mkdir()
    path.write_bytes(b"previously acquired")
    provider = FakeProvider()
    deliveries = []
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda *args: deliveries.append(args), lambda owner: True)
    try:
        row = jobs.snapshot("new-session")[0]
        assert row["stage"] == "delivery_uncertain"
        assert row["can_cancel"] is False
        assert jobs.submit("new-session", YOUTUBE, "new-request") == ident
        assert provider.calls == [] and deliveries == []
        assert path.read_bytes() == b"previously acquired"
    finally:
        jobs.close()


def test_interrupted_download_requires_new_authorised_submission(tmp_path):
    ident = "b" * 24
    journal = tmp_path / "acquisition-journal.json"
    journal.write_text(json.dumps(_journal_payload((ident, "resolving"))), encoding="utf-8")
    provider = FakeProvider()
    deliveries = []
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda *args: deliveries.append(args), lambda owner: True)
    try:
        assert jobs.snapshot()[0]["stage"] == "failed"
        assert not provider.calls
        new_id = jobs.submit("fresh-session", YOUTUBE, "fresh-request")
        assert new_id != ident and provider.started.wait(2)
        provider.resume.set()
        _wait_for(lambda: jobs.snapshot()[-1]["stage"] == "ready")
        assert len(deliveries) == 1
        payload = journal.read_text()
        assert "fresh-session" not in payload and "fresh-request" not in payload
    finally:
        provider.resume.set()
        jobs.close()


def test_queue_delivery_intent_is_on_disk_before_dispatch(tmp_path):
    provider = FakeProvider()
    provider.resume.set()
    receipts = []

    def deliver(owner, path):
        receipt = json.loads((tmp_path / "acquisition-journal.json").read_text())
        receipts.append(receipt["jobs"][-1])
        assert receipt["jobs"][-1]["stage"] == "queueing"
        assert path.read_bytes() == b"testdata"

    jobs = acquisition.LinkJobs(tmp_path, provider, deliver, lambda owner: True)
    try:
        ident = jobs.submit("secret-session", YOUTUBE, "secret-request")
        _wait_for(lambda: jobs.snapshot()[0]["stage"] == "ready")
        import hashlib
        assert receipts == [{"id": ident, "kind": "youtube", "identity": "abcdefghijk",
                             "stage": "queueing", "size": 8,
                             "sha256": hashlib.sha256(b"testdata").hexdigest()}]
        saved = (tmp_path / "acquisition-journal.json").read_text()
        assert json.loads(saved)["jobs"][0]["stage"] == "ready"
        assert "secret" not in saved and "sample.mp4" not in saved
    finally:
        jobs.close()


def test_write_failure_before_queue_delivery_never_dispatches(monkeypatch, tmp_path):
    provider = FakeProvider()
    deliveries = []
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda *args: deliveries.append(args), lambda owner: True)
    try:
        assert jobs._journal is not None
        save = jobs._journal.save

        def fail_queueing(rows):
            rows = list(rows)
            if any(row.stage == "queueing" for row in rows):
                raise OSError("simulated disk full")
            save(rows)

        monkeypatch.setattr(jobs._journal, "save", fail_queueing)
        ident = jobs.submit("owner", YOUTUBE, "request")
        assert provider.started.wait(2)
        provider.resume.set()
        _wait_for(lambda: jobs.snapshot()[0]["stage"] == "failed")
        assert not deliveries and not jobs.storage_available()
        _wait_for(lambda: not (tmp_path / ident).exists())
        assert json.loads((tmp_path / "acquisition-journal.json").read_text())["jobs"][0]["stage"] == "resolving"
    finally:
        provider.resume.set()
        jobs.close()


def test_write_failure_after_dispatch_preserves_media_and_uncertain_receipt(monkeypatch, tmp_path):
    provider = FakeProvider()
    provider.resume.set()
    delivered = []
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda owner, path: delivered.append(path), lambda owner: True)
    try:
        save = jobs._journal.save

        def fail_ready(rows):
            rows = list(rows)
            if any(row.stage == "ready" for row in rows):
                raise OSError("simulated disk full")
            save(rows)

        monkeypatch.setattr(jobs._journal, "save", fail_ready)
        jobs.submit("owner", YOUTUBE, "request")
        _wait_for(lambda: jobs.snapshot()[0]["stage"] == "delivery_uncertain")
        assert len(delivered) == 1 and delivered[0].read_bytes() == b"testdata"
        assert json.loads((tmp_path / "acquisition-journal.json").read_text())["jobs"][0]["stage"] == "queueing"
    finally:
        jobs.close()


def test_room_restart_cannot_take_cache_lock_until_old_delivery_exits(tmp_path):
    provider = FakeProvider()
    provider.resume.set()
    entered = threading.Event()
    release = threading.Event()

    def deliver(owner, path):
        entered.set()
        assert release.wait(3)

    old = acquisition.LinkJobs(tmp_path, provider, deliver, lambda owner: True)
    new = None
    try:
        old.submit("owner", YOUTUBE, "request")
        assert entered.wait(2)
        old.close()
        blocked = acquisition.LinkJobs(tmp_path, FakeProvider(), lambda *args: None, lambda owner: True)
        try:
            assert blocked.capabilities() == {"youtube": False, "magnet": False}
            with pytest.raises(acquisition.LinkError, match="could not save the download"):
                blocked.submit("new-owner", MAGNET, "another-request")
        finally:
            blocked.close()
        release.set()
        _wait_for(lambda: old._worker is None)
        new = acquisition.LinkJobs(tmp_path, FakeProvider(), lambda *args: None, lambda owner: True)
        assert new.storage_available()
        assert new.snapshot()[0]["stage"] == "ready"
    finally:
        release.set()
        old.close()
        if new:
            new.close()


def test_corrupt_journal_is_preserved_and_blocks_new_downloads(tmp_path):
    journal = tmp_path / "acquisition-journal.json"
    journal.write_text('{"schema":999,"jobs":[]}', encoding="utf-8")
    provider = FakeProvider()
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda *args: None, lambda owner: True)
    try:
        assert not jobs.storage_available()
        with pytest.raises(acquisition.LinkError, match="could not save the download"):
            jobs.submit("owner", YOUTUBE, "request")
        assert not provider.calls
        assert journal.read_text() == '{"schema":999,"jobs":[]}'
    finally:
        jobs.close()


def test_retained_cache_budget_preserves_previous_media(monkeypatch, tmp_path):
    existing = tmp_path / ("a" * 24)
    existing.mkdir()
    media = existing / "queued.mp4"
    media.write_bytes(b"existing")
    monkeypatch.setattr(acquisition, "MAX_CACHE_BYTES", acquisition.MAX_BYTES)
    provider = FakeProvider()
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda *args: None, lambda owner: True)
    try:
        jobs.submit("owner", YOUTUBE, "request")
        _wait_for(lambda: jobs.snapshot()[0]["stage"] == "failed")
        assert "cache is full" in jobs.snapshot()[0]["error"]
        assert provider.calls == []
        assert media.read_bytes() == b"existing"
    finally:
        jobs.close()


def test_youtube_search_results_are_projected_and_bounded():
    row = {"id": "abcdefghijk", "title": "Example", "channel": "Artist",
           "duration": 91.9, "url": "http://127.0.0.1/private", "thumbnail": "secret"}
    raw = [
        row, row, {**row, "id": "invalid"}, {**row, "id": "abcdefghij1", "is_live": True},
        {**row, "id": "abcdefghij2", "ie_key": "Other"},
        {**row, "id": "abcdefghij3", "_type": "playlist"},
        *[{**row, "id": f"video{i:06d}"} for i in range(15)],
    ]
    results = acquisition.youtube_results(b"\n".join(json.dumps(v).encode() for v in raw))
    assert len(results) == 10
    assert results[0] == {"id": "abcdefghijk", "title": "Example", "channel": "Artist", "duration": 91}
    assert len({r["id"] for r in results}) == 10
    assert "127.0.0.1" not in json.dumps(results) and "secret" not in json.dumps(results)


@pytest.mark.parametrize("query", [None, "", " ", "x" * 201, "bad\nquery", "bad\x00query"])
def test_youtube_search_validates_query_before_worker(monkeypatch, query):
    provider = acquisition.CommandProvider(("youtube",))
    monkeypatch.setattr(acquisition, "_youtube_search_command",
                        lambda *args: pytest.fail("invalid query reached worker"))
    with pytest.raises(acquisition.LinkError) as exc:
        provider.search_youtube(query, lambda: False)
    assert exc.value.status == 400


def test_youtube_search_uses_isolated_metadata_only_command(monkeypatch):
    from types import SimpleNamespace

    provider = acquisition.CommandProvider(("youtube",))
    provider.launcher = "/trusted/sandbox"
    provider.tools["youtube"] = "/trusted/yt-dlp"
    provider.probe = "/trusted/ffprobe"
    monkeypatch.setattr(provider, "_search_verified", lambda *_a, **_k: True)

    def launch(command, **kwargs):
        assert command[:2] == [provider.launcher, provider.tools["youtube"]]
        assert command[-2:] == ["--", "ytsearch30:--exec malicious"]
        assert {"--ignore-config", "--skip-download", "--flat-playlist", "--no-cookies"} <= set(command)
        kwargs["stdout"].write(b'{"id":"abcdefghijk","title":"Example"}\n')
        kwargs["stdout"].flush()
        return SimpleNamespace(poll=lambda: 0, returncode=0)

    monkeypatch.setattr(acquisition.subprocess, "Popen", launch)
    assert provider.search_youtube("--exec malicious", lambda: False)[0]["id"] == "abcdefghijk"


def test_youtube_search_output_and_global_capacity_are_bounded():
    with pytest.raises(acquisition.LinkError, match="too much"):
        acquisition.youtube_results(b"x" * (acquisition.SEARCH_OUTPUT_LIMIT + 1))
    assert acquisition._SEARCH_SLOT.acquire(blocking=False)
    try:
        with pytest.raises(acquisition.LinkError) as exc:
            acquisition._youtube_search_command("/not/run", "/not/run", "query", lambda: False)
        assert exc.value.status == 429
    finally:
        acquisition._SEARCH_SLOT.release()


def test_youtube_search_http_to_verified_queue(tmp_path):
    from test_portal import PortalRig, login, decode

    class SearchProvider(FakeProvider):
        def search_youtube(self, query, cancelled):
            assert query == "example music" and not cancelled()
            return [{"id": "abcdefghijk", "title": "Example", "channel": "Artist", "duration": 90}]

    rig = PortalRig()
    provider = SearchProvider()
    deliveries = []
    queued = []

    def deliver(owner, path):
        payload = {"path": str(path), "name": path.name,
                   "_portal_source": "link", "_portal_auth_key": owner}
        assert rig.server.dispatch("queue_add", payload) == "accepted"
        deliveries.append((owner, path))
        queued[:] = [{"id": "queued-youtube-1", "title": path.name, "name": path.name,
                      "path": str(path)}]
        rig.queue[:] = queued

    jobs = acquisition.LinkJobs(tmp_path, provider, deliver, rig.server.session_key_active)
    rig.server.link_jobs = jobs
    try:
        origin = "http://" + rig.host
        route = "/api/search/youtube"
        body = {"q": "example music"}
        assert rig.request("POST", route, body, origin=origin)[0] == 403
        _, joined, cookie = login(rig)
        csrf = joined["csrf"]
        assert rig.request("POST", route, body, cookie=cookie, origin=origin)[0] == 403
        status, response, _ = rig.request("POST", route, body, cookie=cookie, csrf=csrf, origin=origin)
        assert status == 200
        result = decode(response)["results"][0]
        assert result["title"] == "Example" and not provider.calls and not deliveries
        receipt = {"url": "https://www.youtube.com/watch?v=" + result["id"],
                   "request_id": "search-result-1"}
        assert rig.request("POST", "/api/link-jobs", receipt, cookie=cookie,
                           csrf=csrf, origin=origin)[0] == 202
        assert provider.started.wait(2) and not deliveries
        status, response, _ = rig.request("GET", "/api/status", cookie=cookie, origin=origin)
        assert status == 200
        state = decode(response)["state"]
        incoming = next(job for job in state["link_jobs"] if job["kind"] == "youtube")
        assert incoming["stage"] in {"resolving", "downloading"}
        assert state["queue"] == [], "accepted download is visible as pending, not falsely marked committed"
        provider.resume.set()
        _wait_for(lambda: jobs.snapshot()[0]["stage"] == "ready")
        assert len(deliveries) == 1 and provider.calls == [acquisition.parse_link(YOUTUBE)]
        assert queued[0]["path"] == str(deliveries[0][1])
        assert rig.calls[-1][0] == "queue_add" and rig.calls[-1][1]["_portal_auth_key"]
        status, response, _ = rig.request("GET", "/api/status", cookie=cookie, origin=origin)
        assert decode(response)["state"]["queue"][0]["title"] == deliveries[0][1].name
        # A retry after a lost acknowledgement replays the same job and cannot add a second queue row.
        status, response, _ = rig.request("POST", "/api/link-jobs", receipt, cookie=cookie,
                                          csrf=csrf, origin=origin)
        assert status == 202 and decode(response)["id"] == incoming["id"]
        assert len(deliveries) == 1 and len(queued) == len(rig.queue) == 1
    finally:
        provider.resume.set()
        rig.close()


def test_youtube_search_disabled_and_revoked_session(tmp_path):
    from test_portal import PortalRig, login

    rig = PortalRig()
    try:
        _, joined, cookie = login(rig)
        assert rig.request("POST", "/api/search/youtube", {"q": "example"}, cookie=cookie,
                           csrf=joined["csrf"], origin="http://" + rig.host)[0] == 503
    finally:
        rig.close()

    class RevokedProvider(FakeProvider):
        def search_youtube(self, query, cancelled):
            pytest.fail("revoked guest reached search worker")

    jobs = acquisition.LinkJobs(tmp_path, RevokedProvider(), lambda *args: None, lambda owner: False)
    try:
        with pytest.raises(acquisition.LinkError) as exc:
            jobs.search_youtube("revoked", "example")
        assert exc.value.status == 403
    finally:
        jobs.close()


def test_youtube_find_browser_selects_and_retries_same_queue_request():
    import shutil
    import subprocess

    import portal

    if not shutil.which("node"):
        pytest.skip("Node.js required for YouTube Find browser regression")
    markup = portal._HTML
    start = markup.index('(()=>{\n  const input=$("findInput"),search=$("youtubeSearch")')
    # Only the YouTube Find IIFE: later page modules need a full DOM this stub does not model.
    script = markup[start:markup.index("\n})();", start) + len("\n})();")]
    harness = r"""
const assert=require("node:assert/strict");
class Element{
  constructor(){this.children=[];this.events={};this.dataset={};this.checked=false;this.hidden=true;this.value="";}
  addEventListener(name,cb){this.events[name]=cb}
  setAttribute(){}
  append(...items){this.children.push(...items)}
  replaceChildren(...items){this.children=items}
  focus(){}
}
const el=Object.fromEntries(["findInput","youtubeSearch","youtubeResultsPanel",
 "youtubeSearchStatus","youtubeResults"].map(k=>[k,new Element()]));
const $=id=>el[id],document={createElement:()=>new Element(),getElementById:()=>null};
let youtubeSearchBusy=false,linkCapabilities={youtube:true},calls=[],fail=true,refreshes=0,csrf="csrf-token",linkStorageAvailable=null,linkPosting=false,linkOwnerEnabled=null,linkLocalPrerequisites=null,linkSignature="",linkAttempt=null,busy=false,queueRevision=0,queueState=[],roomSnapshotEpoch="",stalePage=false;
function updateLinkControls(){}
function clock(s){return String(s)}
async function refresh(){refreshes++}
async function post(path,body){
  calls.push({path,body});
  if(path==="/api/search/youtube")return {results:[{id:"abcdefghijk",title:"Example",channel:"Artist",duration:90}]};
  if(fail){fail=false;throw Error("network lost")}
  return {message:"Download accepted"};
}
"""
    scenario = r"""
(async()=>{
  el.findInput.value="example";
  el.findInput.events.input();
  assert.equal(calls.length,0,"local typing never sends a YouTube query");
  await el.youtubeSearch.events.click();
  assert.deepEqual(calls,[{path:"/api/search/youtube",body:{q:"example"}}]);
  assert.equal(el.youtubeResultsPanel.hidden,false);
  const button=el.youtubeResults.children[0].children[1].children[0];
  await button.events.click();
  assert.equal(button.disabled,false);
  await button.events.click();
  assert.equal(calls.length,3);
  assert.deepEqual(calls[1],calls[2],"lost response must preserve request identity");
  assert.equal(calls[2].path,"/api/link-jobs");
  assert.equal(Object.hasOwn(calls[2].body,"authorised"),false);
  assert.equal(calls[2].body.url,"https://www.youtube.com/watch?v=abcdefghijk");
  assert.equal(button.textContent,"Download requested");
  assert.equal(refreshes,1);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + script + scenario,
                   check=True, text=True, timeout=30)


def _ready_job(tmp_path, deliveries, provider=None):
    provider = provider or FakeProvider()
    provider.resume.set()
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda owner, path: deliveries.append(path),
                                lambda owner: True)
    first = jobs.submit("owner", YOUTUBE, "request-1")
    _wait_for(lambda: jobs.snapshot()[0]["stage"] == "ready")
    return jobs, provider, first


def test_new_request_for_acquired_media_requeues_without_downloading_again(tmp_path):
    deliveries = []
    jobs, provider, first = _ready_job(tmp_path, deliveries)
    try:
        second = jobs.submit("owner", YOUTUBE, "request-2")
        assert second != first
        _wait_for(lambda: any(r["id"] == second and r["stage"] == "ready" for r in jobs.snapshot()))
        assert len(provider.calls) == 1 and len(deliveries) == 2
        assert deliveries[0] == deliveries[1] and deliveries[1].read_bytes() == b"testdata"
        # Replaying either request id is idempotent: no third delivery.
        assert jobs.submit("owner", YOUTUBE, "request-2") == second
        assert len(deliveries) == 2
        saved = (tmp_path / "acquisition-journal.json").read_text()
        assert "sample.mp4" not in saved and str(tmp_path) not in saved
    finally:
        jobs.close()


def test_tampered_retained_media_is_never_requeued_and_is_downloaded_afresh(tmp_path):
    deliveries = []
    jobs, provider, first = _ready_job(tmp_path, deliveries)
    try:
        (tmp_path / first / "sample.mp4").write_bytes(b"evildata")  # same size, other bytes
        second = jobs.submit("owner", YOUTUBE, "request-2")
        _wait_for(lambda: any(r["id"] == second and r["stage"] == "ready" for r in jobs.snapshot()))
        assert len(provider.calls) == 2  # verification failed: acquired again
        assert deliveries[-1].parent.name == second
        assert deliveries[-1].read_bytes() == b"testdata"
    finally:
        jobs.close()


def test_retained_media_survives_a_room_restart_and_is_reused_by_content(tmp_path):
    deliveries = []
    jobs, provider, first = _ready_job(tmp_path, deliveries)
    jobs.close()
    # "ready" is published before the worker thread exits, and the journal's OS
    # lock is deliberately held until it does: wait for that hand-over, otherwise
    # the restarted room can find the journal busy and start without history.
    _wait_for(lambda: jobs._journal is None)
    provider2 = FakeProvider()
    provider2.resume.set()
    restarted = acquisition.LinkJobs(tmp_path, provider2,
                                     lambda owner, path: deliveries.append(path), lambda owner: True)
    try:
        second = restarted.submit("owner", YOUTUBE, "request-9")
        _wait_for(lambda: any(r["id"] == second and r["stage"] == "ready" for r in restarted.snapshot()))
        assert provider2.calls == [] and len(deliveries) == 2
    finally:
        restarted.close()


def test_in_flight_source_still_coalesces_instead_of_reusing(tmp_path):
    provider = FakeProvider()
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda owner, path: None, lambda owner: True)
    try:
        first = jobs.submit("owner", YOUTUBE, "request-1")
        assert provider.started.wait(2)
        assert jobs.submit("owner", YOUTUBE, "request-2") == first
    finally:
        provider.resume.set()
        jobs.close()


class FlakyProvider(FakeProvider):
    """First acquire fails like an unavailable worker, then succeeds."""

    def __init__(self):
        super().__init__()
        self.failures = 0

    def acquire(self, source, root, stage, progress, cancelled):
        self.failures += 1
        if self.failures == 1:
            self.calls.append(source)
            raise acquisition.LinkError(503, "No acquisition worker is available for this link right now.")
        return super().acquire(source, root, stage, progress, cancelled)


def _failed_job(tmp_path, provider, deliveries):
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda owner, path: deliveries.append(path),
                                lambda owner: True)
    ident = jobs.submit("owner", YOUTUBE, "request-1")
    _wait_for(lambda: any(r["id"] == ident and r["stage"] == "failed" for r in jobs.snapshot()))
    return jobs, ident


def test_retry_of_a_failed_row_downloads_and_delivers_exactly_once(tmp_path):
    provider = FlakyProvider()
    deliveries = []
    jobs, failed = _failed_job(tmp_path, provider, deliveries)
    try:
        rows = {r["id"]: r for r in jobs.snapshot("owner")}
        assert rows[failed]["can_retry"] is True and rows[failed]["can_cancel"] is False
        assert "worker" in rows[failed]["error"].lower()
        assert jobs.snapshot("other")[0]["can_retry"] is True
        attempt = jobs.retry("owner", failed)
        assert attempt != failed
        _wait_for(lambda: any(r["id"] == attempt and r["stage"] == "downloading" for r in jobs.snapshot()))
        rows = {r["id"]: r for r in jobs.snapshot("owner")}
        assert rows[failed]["superseded"] is True and rows[attempt]["superseded"] is False
        # A second explicit retry while the attempt runs joins it: never two downloads.
        assert jobs.retry("owner", failed) == attempt
        assert len(provider.calls) == 2
        provider.resume.set()
        _wait_for(lambda: any(r["id"] == attempt and r["stage"] == "ready" for r in jobs.snapshot()))
        assert len(deliveries) == 1 and deliveries[0].read_bytes() == b"testdata"
        # Replaying the original submission identifier now follows the retry.
        assert jobs.submit("owner", YOUTUBE, "request-1") == attempt
        with pytest.raises(acquisition.LinkError) as exc:
            jobs.retry("owner", attempt)
        assert exc.value.status == 409
    finally:
        provider.resume.set()
        jobs.close()


def test_retry_is_owner_bound_and_allows_a_cancelled_row(tmp_path):
    provider = FakeProvider()
    deliveries = []
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda owner, path: deliveries.append(path),
                                lambda owner: True)
    try:
        ident = jobs.submit("owner", YOUTUBE, "request-1")
        assert provider.started.wait(2)
        jobs.cancel("owner", ident)
        _wait_for(lambda: jobs.snapshot()[0]["stage"] == "cancelled")
        with pytest.raises(acquisition.LinkError) as exc:
            jobs.retry("other", ident)
        assert exc.value.status == 404
        for bad in (None, "z" * 24):
            with pytest.raises(acquisition.LinkError) as exc:
                jobs.retry("owner", bad)
            assert exc.value.status == 404
        assert jobs.snapshot("other")[0]["can_retry"] is False
        attempt = jobs.retry("owner", ident)
        assert attempt != ident
        provider.resume.set()
        _wait_for(lambda: any(r["id"] == attempt and r["stage"] == "ready" for r in jobs.snapshot()))
        assert len(provider.calls) == 2 and len(deliveries) == 1
    finally:
        provider.resume.set()
        jobs.close()


def test_retry_never_pretends_a_disabled_worker_can_try_again(tmp_path, monkeypatch):
    provider = FlakyProvider()
    deliveries = []
    jobs, failed = _failed_job(tmp_path, provider, deliveries)
    try:
        before = jobs.snapshot("owner")
        monkeypatch.setattr(provider, "capabilities", lambda: {"youtube": False, "magnet": False})
        with pytest.raises(acquisition.LinkError) as exc:
            jobs.retry("owner", failed)
        assert exc.value.status == 503
        assert jobs.snapshot("owner") == before and deliveries == []
    finally:
        jobs.close()


def test_retry_reuses_verified_retained_media_without_a_second_download(tmp_path, monkeypatch):
    provider = FakeProvider()
    provider.resume.set()
    deliveries = []
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda owner, path: deliveries.append(path),
                                lambda owner: True)
    holding = {"fail": False}
    real_save = jobs._save

    def gated_save():
        if holding["fail"] and any(j.stage == "queueing" for j in jobs._jobs.values()):
            return False  # freeze the receipt write, like a full disk at queue time
        return real_save()

    monkeypatch.setattr(jobs, "_save", gated_save)
    try:
        jobs.submit("owner", YOUTUBE, "request-1")
        _wait_for(lambda: jobs.snapshot()[0]["stage"] == "ready")
        holding["fail"] = True
        second = jobs.submit("owner", YOUTUBE, "request-2")
        _wait_for(lambda: any(r["id"] == second and r["stage"] == "failed" for r in jobs.snapshot()))
        assert len(provider.calls) == 1 and len(deliveries) == 1
        holding["fail"] = False
        retry = jobs.retry("owner", second)
        _wait_for(lambda: any(r["id"] == retry and r["stage"] == "ready" for r in jobs.snapshot()))
        assert len(provider.calls) == 1  # verified retained media: no second download
        assert len(deliveries) == 2 and deliveries[1].read_bytes() == b"testdata"
        assert deliveries[0] == deliveries[1]
        saved = (tmp_path / "acquisition-journal.json").read_text()
        assert "sample.mp4" not in saved and str(tmp_path) not in saved
    finally:
        jobs.close()


def test_restart_interrupted_rows_are_not_retryable_by_any_guest(tmp_path):
    ident = "c" * 24
    (tmp_path / "acquisition-journal.json").write_text(
        json.dumps(_journal_payload((ident, "downloading"))), encoding="utf-8")
    jobs = acquisition.LinkJobs(tmp_path, FakeProvider(), lambda *args: None, lambda owner: True)
    try:
        row = jobs.snapshot("some-session")[0]
        assert row["stage"] == "failed" and row["can_retry"] is True
        assert row["can_remove"] is True
        jobs._start_worker = lambda job: None
        assert jobs.retry("some-session", ident) != ident
    finally:
        jobs.close()


def test_room_http_retry_is_csrf_protected_owner_bound_and_truthful(tmp_path):
    from test_portal import PortalRig, login, decode

    rig = PortalRig()
    provider = FlakyProvider()
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda *args: None, rig.server.session_key_active)
    rig.server.link_jobs = jobs
    try:
        origin = "http://" + rig.host
        _, joined, cookie = login(rig, name="Submitter")
        csrf = joined["csrf"]
        status, response, _ = rig.request(
            "POST", "/api/link-jobs",
            {"url": YOUTUBE, "request_id": "browser-1"},
            cookie=cookie, csrf=csrf, origin=origin)
        assert status == 202
        failed = decode(response)["id"]
        _wait_for(lambda: any(r["id"] == failed and r["stage"] == "failed" for r in jobs.snapshot()))
        status, state, _ = rig.request("GET", "/api/status", cookie=cookie)
        row = next(r for r in decode(state)["state"]["link_jobs"] if r["id"] == failed)
        assert row["can_retry"] is True and "worker" in row["error"].lower()
        # The retry route keeps the same origin/CSRF/session fences as cancel.
        assert rig.request("POST", "/api/link-jobs/retry", {"id": failed},
                           cookie=cookie, origin=origin)[0] == 403
        assert rig.request("POST", "/api/link-jobs/retry", {"id": failed},
                           csrf=csrf, origin=origin)[0] == 403
        _, viewer, other_cookie = login(rig, name="Viewer")
        status, response, _ = rig.request("POST", "/api/link-jobs/retry", {"id": failed},
                                          cookie=other_cookie, csrf=viewer["csrf"], origin=origin)
        assert status == 202 and decode(response)["id"] != failed
        attempt = decode(response)["id"]
        status, response, _ = rig.request("POST", "/api/link-jobs/retry", {"id": failed},
                                          cookie=cookie, csrf=csrf, origin=origin)
        assert status == 202 and decode(response)["id"] == attempt
        provider.resume.set()
        _wait_for(lambda: any(r["stage"] == "ready" for r in jobs.snapshot()))
        assert len(provider.calls) == 2
    finally:
        provider.resume.set()
        rig.close()



def test_archive_search_ranks_explicit_licences_and_rejects_untrusted_metadata():
    rows = [
        {"identifier": "no-license", "title": "Open film", "downloads": 9000},
        {"identifier": "../escape", "title": "Open film", "licenseurl": "https://creativecommons.org/publicdomain/zero/1.0/", "downloads": 9000},
        {"identifier": "low", "title": "Open film", "licenseurl": "https://creativecommons.org/licenses/by/4.0/", "downloads": 10},
        {"identifier": "high", "title": "Open film", "licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/", "downloads": 20},
        {"identifier": "fake", "title": "Open film", "licenseurl": "https://creativecommons.org.evil.example/publicdomain/zero/1.0/", "downloads": 1000},
    ]
    raw = json.dumps({"response": {"docs": rows}}).encode()
    results = acquisition.archive_candidates(raw, "Open film")
    assert [row["archive_id"] for row in results] == ["high", "low"]
    assert results[0]["downloads"] == 20



def test_archive_result_derives_exact_infohash_and_discards_tracker_metadata():
    raw, digest, _ = _torrent(_info())
    result = acquisition.archive_torrent_result(
        {"archive_id": "demo", "title": "Demo", "downloads": 15}, raw)
    assert result["id"] == digest and result["size"] == 8
    assert result["format"] == "MP4"  # read from verified torrent metadata, not the upload listing
    assert "127.0.0.1" not in str(result) and "localhost" not in str(result)
    unsafe, _, _ = _torrent(_info([{b"length": 8, b"path": [b"../escape.mp4"]}]))
    with pytest.raises(acquisition.LinkError):
        acquisition.archive_torrent_result({"archive_id": "demo"}, unsafe)



def _archive_search_rows(count):
    return json.dumps({"response": {"docs": [
        {"identifier": f"film-{i}", "title": "Open film",
         "licenseurl": ["https://creativecommons.org/publicdomain/zero/1.0/"],
         "downloads": count - i} for i in range(count)
    ]}}).encode()


def test_archive_search_checks_fallback_candidates_after_failures(monkeypatch):
    raw, digest, _ = _torrent(_info())
    calls = []

    def fetch(_launcher, _curl, url, _limit, _cancelled, _deadline):
        calls.append(url)
        if "advancedsearch" in url:
            return _archive_search_rows(12)
        if len(calls) <= 5:
            raise acquisition.LinkError(502, "Source unavailable.")
        return raw

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    monkeypatch.setattr(acquisition, "_archive_texts_search_results", lambda *_: [])
    results = acquisition._archive_search_command("launcher", "curl", "Open film", lambda: False)
    assert [result["id"] for result in results] == [digest]
    assert results[0]["archive_id"] == "film-4"
    assert len(calls) == 1 + acquisition.ARCHIVE_CANDIDATE_LIMIT


@pytest.mark.parametrize("status", [502, 503])
def test_archive_search_reports_provider_failure_instead_of_empty(monkeypatch, status):
    def fetch(_launcher, _curl, url, _limit, _cancelled, _deadline):
        if "advancedsearch" in url:
            return _archive_search_rows(2)
        raise acquisition.LinkError(status, "Provider failure.")

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    with pytest.raises(acquisition.LinkError) as exc:
        acquisition._archive_search_command("launcher", "curl", "Open film", lambda: False)
    assert exc.value.status == status


def test_slow_torrent_reads_answer_partial_without_cooling_the_source(monkeypatch):
    recorded = []

    class Recording:
        def ready(self, _provider):
            return True

        def record(self, provider, *, success):
            recorded.append((provider, success))

    def fetch(_launcher, _curl, url, _limit, _cancelled, _deadline):
        if "advancedsearch" in url:
            return _archive_search_rows(2)
        raise acquisition.LinkError(504, "Archive search timed out.")

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    found = acquisition._archive_search_command("launcher", "curl", "Open film", lambda: False, Recording())

    assert not found and not found.unavailable_sources
    assert "archive" in found.partial_sources
    assert ("archive", True) in recorded and all(success for _, success in recorded)


def test_archive_search_reports_cooling_sources_instead_of_empty(monkeypatch):
    recorded = []

    class Cooling:
        def ready(self, _provider):
            return False

        def record(self, *args, **kwargs):
            recorded.append((args, kwargs))

    monkeypatch.setattr(acquisition, "_archive_fetch",
                        lambda *_: pytest.fail("a cooling source was contacted"))
    with pytest.raises(acquisition.LinkError) as exc:
        acquisition._archive_search_command("launcher", "curl", "Open film", lambda: False, Cooling())
    assert exc.value.status == 503 and "cooling down" in str(exc.value)
    assert not recorded  # skipping a source is not a new failure against it


def test_archive_search_empty_when_all_metadata_is_incompatible(monkeypatch):
    def fetch(_launcher, _curl, url, _limit, _cancelled, _deadline):
        return _archive_search_rows(2) if "advancedsearch" in url else b"invalid torrent"

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    assert acquisition._archive_search_command("launcher", "curl", "Open film", lambda: False) == []


def test_provisioned_wrapper_is_discovered_but_not_trusted(tmp_path, monkeypatch):
    import link_provision
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))  # the config root on Windows
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    body = "#!/bin/sh\nexit 0\n"
    monkeypatch.setattr(link_provision, "unsupported_reason",
                        lambda *, peer: pytest.fail("unexpected peer selection") if peer else "")
    monkeypatch.setattr(link_provision, "_wrapper_body",
                        lambda *, peer: pytest.fail("unexpected peer selection") if peer else body)
    assert acquisition.CommandProvider().launcher == ""
    wrapper = link_provision.wrapper_path()
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    wrapper.write_bytes(body.encode("utf-8"))  # exact bytes: text mode would add CRs on Windows
    wrapper.chmod(0o700)
    provider = acquisition.CommandProvider(("youtube",))
    assert provider.launcher == str(wrapper)
    assert provider.capabilities()["youtube"] is False  # unqualified stays off


def test_install_reports_actionable_repair_when_unsupported(tmp_path, monkeypatch):
    import link_provision
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))  # the config root on Windows
    monkeypatch.setattr(link_provision.shutil, "which", lambda _n: None)
    monkeypatch.setattr(link_provision.sys, "platform", "linux")
    ok, message = link_provision.install()
    assert not ok and "bubblewrap" in message
    assert not link_provision.wrapper_path().exists()


def test_setup_and_qualify_reports_unsupported_without_writing(monkeypatch, tmp_path):
    import link_provision
    import link_setup
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))  # the config root on Windows
    monkeypatch.setattr(link_provision, "unsupported_reason",
                        lambda *, peer: pytest.fail("unexpected peer selection") if peer else "install bubblewrap")
    ok, text = link_setup.setup_and_qualify()
    assert not ok and "bubblewrap" in text
    assert not link_provision.wrapper_path().exists()


def test_start_setup_reports_rejected_admission(monkeypatch):
    import link_setup
    import task_runtime
    runtime = task_runtime.Runtime()
    runtime.shutdown()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    got = []
    link_setup.start_setup(lambda ok, text: got.append((ok, text)))
    assert got and got[0][0] is False and "shutting down" in got[0][1]


def test_start_setup_scopes_qualification_to_its_process_timeout(monkeypatch):
    import link_setup
    import task_runtime

    class Runtime:
        def scope(self, *, deadline):
            self.deadline = deadline
            return object()

        def submit(self, work_class, _scope, _work, _done):
            assert work_class == "disk"
            return object()

    runtime = Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    link_setup.start_setup(lambda *_: None)
    assert runtime.deadline == 110.0  # two 30s probes, four 10s engine checks, 10s overhead


def test_setup_and_qualify_failed_probe_stays_off(monkeypatch, tmp_path):
    import link_provision
    import link_setup
    import link_sandbox_probe
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(link_provision, "unsupported_reason",
                        lambda *, peer: pytest.fail("unexpected peer selection") if peer else "")
    monkeypatch.setattr(link_provision, "_wrapper_body",
                        lambda *, peer: pytest.fail("unexpected peer selection") if peer else "#!/bin/sh\nexit 0\n")
    # A qualification refusal must be exercised even on machines with no native media tools.
    monkeypatch.setattr(link_provision, "wrapper_path", lambda: tmp_path / "wrapper")
    monkeypatch.setattr(link_sandbox_probe, "cache_path", lambda: tmp_path / "receipt.json")
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    fake_curl = tmp_path / "curl"
    fake_curl.write_bytes(b"fake curl")
    monkeypatch.setattr(acquisition.shutil, "which",
                        lambda name: str(fake_curl) if name == "curl" else None)
    monkeypatch.setattr(acquisition.media_tools, "find_media_tool", lambda name: None)
    saved = []
    monkeypatch.setattr(link_sandbox_probe, "qualify",
                        lambda _l, **_kwargs: link_sandbox_probe.Qualification(False, {}, "lan reachable"))
    monkeypatch.setattr(link_sandbox_probe, "save",
                        lambda _l, r, *_a, **_k: saved.append(r.verified))
    ok, text = link_setup.setup_and_qualify()
    assert not ok and "lan reachable" in text and saved == []


def test_webtorrent_pins_infohash_and_federates_without_duplicates(monkeypatch):
    raw, digest, _ = _torrent(_info())
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS",
                        (("Open film", "open-film", digest),))
    urls = []

    def fetch(_launcher, _curl, url, _limit, _cancelled, _deadline):
        urls.append(url)
        return _archive_search_rows(1) if "advancedsearch" in url else raw

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    results = acquisition._archive_search_command("launcher", "curl", "Open film", lambda: False)
    assert [row["id"] for row in results] == [digest]
    assert results[0]["source"] == "WebTorrent · Blender Foundation"
    assert "https://webtorrent.io/torrents/open-film.torrent" in urls
    assert any("advancedsearch" in url for url in urls)
    assert "127.0.0.1" not in str(results)


def test_webtorrent_hash_mismatch_does_not_hide_archive_result(monkeypatch):
    raw, digest, _ = _torrent(_info())
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS",
                        (("Open film", "open-film", "0" * 40),))

    def fetch(_launcher, _curl, url, _limit, _cancelled, _deadline):
        return _archive_search_rows(1) if "advancedsearch" in url else raw

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    results = acquisition._archive_search_command("launcher", "curl", "Open film", lambda: False)
    assert [row["id"] for row in results] == [digest]
    assert results[0]["source"] == "Internet Archive"


def test_archive_failure_preserves_verified_webtorrent_result(monkeypatch):
    raw, digest, _ = _torrent(_info())
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS",
                        (("Open film", "open-film", digest),))

    def fetch(_launcher, _curl, url, _limit, _cancelled, _deadline):
        if "archive.org" in url:
            raise acquisition.LinkError(502, "Source unavailable.")
        return raw

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    results = acquisition._archive_search_command("launcher", "curl", "Open film", lambda: False)
    assert [row["id"] for row in results] == [digest]
    assert results[0]["source"] == "WebTorrent · Blender Foundation"


def test_archive_search_covers_creators_subjects_and_exact_titles():
    licence = "https://creativecommons.org/licenses/by/4.0/"
    rows = [
        {"identifier": "artist", "title": "Concert recording",
         "creator": ["Open Orchestra"], "licenseurl": licence, "downloads": 100},
        {"identifier": "subject", "title": "A documentary",
         "subject": ["Open Orchestra"], "licenseurl": licence, "downloads": 500},
        {"identifier": "exact", "title": "Open Orchestra",
         "licenseurl": licence, "downloads": 1},
        {"identifier": "unlicensed", "title": "Open Orchestra", "downloads": 10000},
    ]
    results = acquisition.archive_candidates(
        json.dumps({"response": {"docs": rows}}).encode(), "Open Orchestra")
    assert results[0]["archive_id"] == "exact"
    assert {row["archive_id"] for row in results} == {"artist", "subject", "exact"}
    assert next(row for row in results if row["archive_id"] == "artist")["creator"] == "Open Orchestra"


def test_archive_request_searches_metadata_and_keeps_licence_filter(monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    calls = []

    def fetch(_launcher, _curl, url, _limit, _cancelled, _deadline):
        calls.append(url)
        return _archive_search_rows(0)

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    assert acquisition._archive_search_command(
        "launcher", "curl", "Open Orchestra", lambda: False) == []
    assert '~1' not in parse_qs(urlsplit(calls[0]).query)["q"][0]  # exact words first
    query = next(q for q in (parse_qs(urlsplit(c).query)["q"][0] for c in calls)  # exact found nothing
                 if "~1" in q and "mediatype:texts" not in q)
    assert 'creator:orchestra~1' in query
    assert 'subject:orchestra~1' in query
    assert 'description:orchestra~1' in query
    assert "licenseurl:*" in query
    assert acquisition.ARCHIVE_RESULT_LIMIT == 8


def test_exact_youtube_duration_uses_only_canonical_video_metadata(monkeypatch):
    from types import SimpleNamespace

    provider = acquisition.CommandProvider(("youtube",))
    provider.launcher = "/trusted/sandbox"
    provider.tools["youtube"] = "/trusted/yt-dlp"
    monkeypatch.setattr(provider, "_read_only_verified",
                        lambda name, tool: (name, tool) == ("yt-dlp", provider.tools["youtube"]))
    rows = iter([
        b'{"id":"abcdefghijk","title":"Example","duration":90}\n',
        b'{"id":"aaaaaaaaaaa","title":"Other","duration":90}\n',
        b'{"id":"abcdefghijk","title":"Live","duration":90,"is_live":true}\n',
    ])
    def launch(command, **kwargs):
        assert command[:2] == [provider.launcher, provider.tools["youtube"]]
        assert command[-2:] == ["--", "https://www.youtube.com/watch?v=abcdefghijk"]
        assert {"--no-playlist", "--skip-download", "--no-cookies"} <= set(command)
        kwargs["stdout"].write(next(rows))
        kwargs["stdout"].flush()
        return SimpleNamespace(poll=lambda: 0, returncode=0)
    monkeypatch.setattr(acquisition.subprocess, "Popen", launch)
    assert provider.youtube_duration("http://127.0.0.1/private", lambda: False) is None
    assert provider.youtube_duration("abcdefghijk", lambda: False) == 90
    assert provider.youtube_duration("abcdefghijk", lambda: False) is None
    assert provider.youtube_duration("abcdefghijk", lambda: False) is None


@pytest.mark.parametrize("component", [
    b"a\x7fb.mp4", b"a\xc2\x85b.mp4", b"a\xe2\x80\xaeb.mp4", b"a\xe2\x80\x8bb.mp4",
    b"\xef\xbb\xbfa.mp4", b"\xed\xa0\x80.mp4", b"\xff\xfe.mp4", b"CON .mp4", b"x" * 181 + b".mp4"])
def test_torrent_component_rejects_hostile_names(component):
    raw, digest, _ = _torrent(_info([{b"length": 8, b"path": [component]}]))
    with pytest.raises(acquisition.LinkError):
        acquisition.inspect_torrent(raw, digest)


def test_torrent_rejects_unicode_equivalent_duplicate_names():
    composed, decomposed = "café.mp4".encode(), "café.mp4".encode()
    raw, digest, _ = _torrent(_info([{b"length": 8, b"path": [composed]},
                                     {b"length": 8, b"path": [decomposed]}]))
    with pytest.raises(acquisition.LinkError):
        acquisition.inspect_torrent(raw, digest)


def test_safe_media_rejects_nul_and_surrogate_paths(tmp_path):
    for name in ("x\x00.mp4", "\ud800.mp4"):
        with pytest.raises(acquisition.LinkError):
            acquisition._safe_media(tmp_path, tmp_path / name)


def test_live_film_lookup_is_independent_of_busy_guest_search(monkeypatch):
    import link_sandbox_probe

    provider = acquisition.CommandProvider(())
    provider.launcher = "/trusted/sandbox"
    provider.archive_curl = "/trusted/curl"
    monkeypatch.setattr(provider, "_platform_supported", lambda: True)
    monkeypatch.setattr(link_sandbox_probe, "is_verified", lambda *_: True)
    calls = []
    def fetch(launcher, curl, url, limit, cancelled, deadline):
        assert launcher == provider.launcher and curl == provider.archive_curl
        assert "itunes.apple.com/search?" in url and "term=deadpool" in url
        calls.append(url)
        return b'{"results":[{"kind":"feature-movie","trackName":"Deadpool","releaseDate":"2016-02-12","trackTimeMillis":6480000}]}'
    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    assert acquisition._SEARCH_SLOT.acquire(blocking=False)
    try:
        assert provider.title_duration(("film", "deadpool", 2016, 0), lambda: False) == 6480
        assert len(calls) == 1
        # A busy video provider and one stale title lookup cannot starve a new film.
        assert acquisition._DURATION_SLOT.acquire(blocking=False)
        try:
            assert acquisition._TITLE_DURATION_SLOT.acquire(blocking=False)
            try:
                assert provider.title_duration(("film", "deadpool", 2016, 0), lambda: False) == 6480
                assert len(calls) == 2
                assert acquisition._TITLE_DURATION_SLOT.acquire(blocking=False)
                try:
                    assert provider.title_duration(("film", "deadpool", 2016, 0), lambda: False) is None
                    assert len(calls) == 2
                finally:
                    acquisition._TITLE_DURATION_SLOT.release()
            finally:
                acquisition._TITLE_DURATION_SLOT.release()
        finally:
            acquisition._DURATION_SLOT.release()
    finally:
        acquisition._SEARCH_SLOT.release()


def test_exact_youtube_metadata_uses_independent_bounded_slot(monkeypatch):
    from types import SimpleNamespace
    def launch(command, **kwargs):
        assert command[-1] == "https://www.youtube.com/watch?v=abcdefghijk"
        kwargs["stdout"].write(b'{"id":"abcdefghijk","title":"Example","duration":90}\n')
        kwargs["stdout"].flush()
        return SimpleNamespace(poll=lambda: 0, returncode=0)
    monkeypatch.setattr(acquisition.subprocess, "Popen", launch)
    assert acquisition._SEARCH_SLOT.acquire(blocking=False)
    try:
        assert acquisition._youtube_search_command("/trusted/sandbox", "/trusted/yt-dlp",
                    "abcdefghijk", lambda: False, exact_video=True)[0]["duration"] == 90
        assert acquisition._DURATION_SLOT.acquire(blocking=False)
        try:
            with pytest.raises(acquisition.LinkError) as exc:
                acquisition._youtube_search_command("/trusted/sandbox", "/trusted/yt-dlp",
                    "abcdefghijk", lambda: False, exact_video=True)
            assert exc.value.status == 429
        finally:
            acquisition._DURATION_SLOT.release()
    finally:
        acquisition._SEARCH_SLOT.release()


def test_publisher_film_catalogue_includes_cosmos_laundromat():
    # Reviewed upstream identity from webtorrent/docs/free-torrents.md.
    assert ("Cosmos Laundromat", "cosmos-laundromat",
            "c9e15763f722f23e98a29decdfae341b98d53056") in acquisition._WEBTORRENT_FILMS
    assert len({digest for _, _, digest in acquisition._WEBTORRENT_FILMS}) == len(acquisition._WEBTORRENT_FILMS)


def test_a_provider_without_the_isolation_probe_is_simply_not_isolated(monkeypatch):
    import link_acquisition as la
    monkeypatch.setattr(la.CommandProvider, "_platform_supported", staticmethod(lambda: False))
    assert la._read_only_isolated(object()) is False and la._read_only_isolated(None) is False
    monkeypatch.setattr(la.CommandProvider, "_platform_supported", staticmethod(lambda: True))
    monkeypatch.setenv("SMOOTHCAST_LINK_SANDBOX", "1")
    assert la.catalogue_title_metadata(("x",), lambda: False, provider=object()) is None      # was AttributeError
    assert la.catalogue_title_duration(("x",), lambda: False, provider=object()) is None


@pytest.mark.parametrize("failure", [None, 403, 502])
def test_magnet_discovery_has_independent_bounded_slot_and_releases_on_failure(monkeypatch, failure):
    """An active YouTube search never blocks magnets; magnets cannot flood their own slot."""
    raw, digest, _ = _torrent(_info())
    calls = []

    def fetch(_launcher, _curl, url, _limit, _cancelled, _deadline):
        calls.append(url)
        # Nested admission models a concurrent same-source request without timing races.
        with pytest.raises(acquisition.LinkError) as busy:
            acquisition._archive_search_command("launcher", "curl", "Open film", lambda: False)
        assert busy.value.status == 429
        if failure is not None:
            raise acquisition.LinkError(failure, "fixture failure")
        return _archive_search_rows(1) if "advancedsearch" in url else raw

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    assert acquisition._SEARCH_SLOT.acquire(blocking=False)
    try:
        if failure is None:
            rows = acquisition._archive_search_command("launcher", "curl", "Open film", lambda: False)
            assert [row["id"] for row in rows] == [digest]
        else:
            with pytest.raises(acquisition.LinkError) as exc:
                acquisition._archive_search_command("launcher", "curl", "Open film", lambda: False)
            assert exc.value.status == failure
        assert calls, "magnet search must reach its provider despite busy YouTube"
        # A refusal is raised at once; the slot follows when the other source's worker stops.
        assert acquisition._MAGNET_SEARCH_SLOT.acquire(timeout=5)
        acquisition._MAGNET_SEARCH_SLOT.release()
    finally:
        acquisition._SEARCH_SLOT.release()


def test_refused_magnet_search_keeps_its_slot_until_every_source_worker_stops(monkeypatch):
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", ())
    running, finish = threading.Event(), threading.Event()

    def refuse(*_args):
        assert running.wait(5)
        raise acquisition.LinkError(403, "fixture refusal")

    def straggle(*_args):
        running.set()
        finish.wait(10)
        return []

    try:
        with pytest.raises(acquisition.LinkError) as exc:
            acquisition._archive_search_command(
                "launcher", "curl", "Open film", lambda: False,
                adapters={"archive": refuse, "archive_texts": straggle})
        assert exc.value.status == 403
        assert not acquisition._MAGNET_SEARCH_SLOT.acquire(blocking=False)
    finally:
        finish.set()
    assert acquisition._MAGNET_SEARCH_SLOT.acquire(timeout=5)
    acquisition._MAGNET_SEARCH_SLOT.release()


def test_catalogue_observation_precedes_ui_cap_and_cross_provider_dedup(monkeypatch):
    first = {"id": "a" * 40, "title": "Open film"}
    second = {"id": "b" * 40, "title": "Another open film"}
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS",
                        (("Open film", "open-film", first["id"]),))
    monkeypatch.setattr(acquisition, "_webtorrent_results", lambda *_: [first])
    monkeypatch.setattr(acquisition, "_archive_search_results", lambda *_: [first, second])
    observations = {}
    policy = {**acquisition.magnet_sources.DEFAULT_POLICY, "result_limit": 1}
    results = acquisition._archive_search_command(
        "launcher", "curl", "Open film", lambda: False, policy=policy,
        observe=lambda provider, rows: observations.update({provider: list(rows)}))
    assert results == [first]
    assert observations == {"webtorrent": [first], "archive": [first, second]}


def test_retained_catalogue_supplements_live_without_overwriting(monkeypatch):
    live = {"id": "a" * 40, "title": "Live open film"}
    retained = {"id": "b" * 40, "title": "Retained open film", "seeders": None}
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", ())
    monkeypatch.setattr(acquisition, "_archive_search_results", lambda *_: [live])
    policy = {**acquisition.magnet_sources.DEFAULT_POLICY, "webtorrent": False}
    results = acquisition._archive_search_command(
        "launcher", "curl", "Open film", lambda: False, policy=policy,
        cached=lambda text, p: [{**live, "title": "Old title"}, retained])
    assert results == [live, retained]


def test_retained_catalogue_preserves_provider_failure_warning(monkeypatch):
    retained = {"id": "b" * 40, "title": "Retained open film", "seeders": None}

    def unavailable(*_):
        raise acquisition.LinkError(503, "Source unavailable")

    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", ())
    monkeypatch.setattr(acquisition, "_archive_search_results", unavailable)
    monkeypatch.setattr(acquisition, "_archive_texts_search_results", lambda *_: [])
    policy = {**acquisition.magnet_sources.DEFAULT_POLICY, "webtorrent": False}
    results = acquisition._archive_search_command(
        "launcher", "curl", "Open film", lambda: False, policy=policy,
        cached=lambda text, p: [retained])
    assert results == [retained]
    assert results.unavailable_sources == ("archive",)


def test_archive_title_identity_beats_popular_incidental_mentions():
    licence = "https://creativecommons.org/licenses/by/4.0/"
    rows = [
        {"identifier": "context", "title": "A popular documentary",
         "description": "Open Orchestra", "downloads": 999999},
        {"identifier": "partial", "title": "Orchestra history",
         "subject": "Open", "downloads": 99999},
        {"identifier": "typo", "title": "Open Orchesta live", "downloads": 8000},
        {"identifier": "tokens", "title": "Orchestra performing Open", "downloads": 7000},
        {"identifier": "edition", "title": "Open Orchestra 2026 recording", "downloads": 1},
        {"identifier": "exact", "title": "Open Orchestra", "downloads": 0},
        {"identifier": "unlicensed", "title": "Open Orchestra", "downloads": 1000000},
    ]
    for row in rows[:-1]:
        row["licenseurl"] = licence
    results = acquisition.archive_candidates(
        json.dumps({"response": {"docs": rows}}).encode(), "Open Orchestra")
    assert [row["archive_id"] for row in results] == [
        "exact", "edition", "tokens", "typo", "partial", "context",
    ]


def test_archive_title_variants_survive_bounded_candidate_budget():
    licence = "https://creativecommons.org/licenses/by/4.0/"
    rows = [
        {"identifier": f"context-{n:02d}", "title": "Concert discussion",
         "creator": "Open Orchestra", "downloads": 1000, "licenseurl": licence}
        for n in range(acquisition.ARCHIVE_CANDIDATE_LIMIT + 2)
    ]
    rows.append({"identifier": "variant", "title": "Open Orchestra rehearsal",
                 "downloads": 0, "licenseurl": licence})
    results = acquisition.archive_candidates(
        json.dumps({"response": {"docs": rows}}).encode(), "Open Orchestra")
    assert len(results) == acquisition.ARCHIVE_CANDIDATE_LIMIT
    assert results[0]["archive_id"] == "variant"
    assert [row["archive_id"] for row in results[1:]] == [
        f"context-{n:02d}" for n in range(acquisition.ARCHIVE_CANDIDATE_LIMIT - 1)
    ]


@pytest.mark.parametrize("mode", ["second-page", "page-failure", "page-cap"])
def test_archive_paging_prefers_later_exact_title_and_reports_partial(monkeypatch, mode):
    from urllib.parse import parse_qs, urlsplit

    licence = "https://creativecommons.org/licenses/by/4.0/"
    calls = []
    total = 100 if mode == "page-cap" else 31

    def fetch(_launcher, _curl, url, _limit, _cancelled, _deadline):
        if "advancedsearch.php" not in url:
            return b"fixture"
        page = int(parse_qs(urlsplit(url).query).get("page", ["1"])[0])
        calls.append(page)
        if page == 2 and mode == "page-failure":
            raise acquisition.LinkError(502, "fixture page unavailable")
        docs = [{"identifier": f"related-{page}-{i}", "title": "News about Open Film",
                 "licenseurl": licence, "downloads": 10000}
                for i in range(30)]
        if page == 2:
            exact = {"identifier": "actual-film", "title": "Open Film",
                     "licenseurl": licence, "downloads": 1}
            docs = [exact] if mode == "second-page" else [exact, *docs[:29]]
        return json.dumps({"response": {"docs": docs, "numFound": total}}).encode()

    def result(candidate, _data):
        import hashlib
        return {**candidate, "id": hashlib.sha1(candidate["archive_id"].encode()).hexdigest(),
                "size": 8, "source": "Internet Archive"}

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    monkeypatch.setattr(acquisition, "_archive_texts_search_results", lambda *_: [])
    monkeypatch.setattr(acquisition, "archive_torrent_result", result)
    rows = acquisition._archive_search_command("launcher", "curl", "Open Film", lambda: False)
    assert calls == ([1, 2, 3] if mode == "page-cap" else [1, 2])
    assert len(rows) == acquisition.ARCHIVE_RESULT_LIMIT
    assert (rows[0]["archive_id"] == "actual-film") == (mode != "page-failure")
    assert rows.partial_sources == (() if mode == "second-page" else ("archive",))
    payload = acquisition.magnet_search_response(rows, "Open Film")
    assert payload.get("partial_sources", []) == list(rows.partial_sources)
    assert not rows.unavailable_sources


def test_reviewed_catalogue_prewarm_is_missing_only_and_bounded(monkeypatch):
    from concurrent.futures import Future
    import task_runtime

    first, second = acquisition._WEBTORRENT_FILMS[:2]
    known = {first[2]}
    fetched, written = [], []
    monkeypatch.setattr(acquisition, "_WEBTORRENT_WARM_NEXT", 0.0)
    monkeypatch.setattr(acquisition, "_WEBTORRENT_WARM_CURSOR", 0)
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", (first, second))
    monkeypatch.setattr(acquisition.magnet_catalogue, "has_observation",
                        lambda provider, digest, **_kw: digest in known)

    def search(launcher, curl, title, cancelled, deadline):
        assert not cancelled()
        fetched.append(title)
        return [{"id": second[2]}, {"id": "0" * 40}]

    def commit(provider, rows):
        written.extend((provider, row["id"]) for row in rows)
        return True

    class Runtime:
        def scope(self, deadline):
            return task_runtime.Scope(deadline)

        def submit(self, lane, scope, work):
            assert lane == "network_probe"
            future = Future()
            future.set_result(work(scope))
            return future

    monkeypatch.setattr(acquisition, "_webtorrent_results", search)
    monkeypatch.setattr(acquisition.magnet_catalogue, "commit_observations", commit)
    monkeypatch.setattr(task_runtime, "shared", lambda: Runtime())
    assert acquisition._warm_reviewed_catalogue("launcher", "curl", lambda: True)
    assert fetched == [second[0]]
    assert written == [("webtorrent", second[2])]
    assert not acquisition._warm_reviewed_catalogue("launcher", "curl", lambda: True)
    assert not acquisition._warm_reviewed_catalogue("launcher", "curl", lambda: False)


def test_catalogue_prewarm_rejection_releases_admission(monkeypatch):
    import task_runtime

    class Rejected:
        def scope(self, deadline):
            return task_runtime.Scope(deadline)

        def submit(self, *_):
            return None

    monkeypatch.setattr(acquisition, "_WEBTORRENT_WARM_NEXT", 0.0)
    monkeypatch.setattr(task_runtime, "shared", lambda: Rejected())
    assert not acquisition._warm_reviewed_catalogue("launcher", "curl", lambda: True)
    assert acquisition._WEBTORRENT_WARM_LOCK.acquire(blocking=False)
    acquisition._WEBTORRENT_WARM_LOCK.release()


class _CapProvider(FakeProvider):
    def __init__(self):
        super().__init__()
        self.caps = []

    def acquire(self, source, root, stage, progress, cancelled, **extra):
        self.caps.append(extra.get("byte_cap"))
        return super().acquire(source, root, stage, progress, cancelled)


def _spec_jobs(tmp_path, deliveries=None):
    provider = _CapProvider()
    sink = deliveries if deliveries is not None else []
    return provider, sink, acquisition.LinkJobs(
        tmp_path, provider, lambda owner, path: sink.append((owner, path)), lambda owner: True)


def test_speculative_job_carries_byte_cap_tag_and_is_never_delivered(tmp_path):
    provider, deliveries, jobs = _spec_jobs(tmp_path)
    try:
        job_id = jobs.submit_speculative("owner-key", YOUTUBE, 1234)
        assert job_id and provider.started.wait(2)
        assert provider.caps == [1234]
        assert jobs.snapshot()[0]["speculative"] is True
        provider.resume.set()
        _wait_for(lambda: jobs.snapshot()[0]["stage"] == "ready")
        assert deliveries == []
        with pytest.raises(acquisition.LinkError):
            jobs.submit_speculative("owner-key", MAGNET, 0)
    finally:
        provider.resume.set()
        jobs.close()


def test_speculative_lane_holds_one_in_flight_and_yields_when_busy(tmp_path):
    provider, _, jobs = _spec_jobs(tmp_path)
    try:
        assert jobs.submit_speculative("owner-key", YOUTUBE, 10)
        assert jobs.submit_speculative("owner-key", MAGNET, 10) is None
        assert sum(r["speculative"] for r in jobs.snapshot()) == 1
    finally:
        provider.resume.set()
        jobs.close()


def test_speculative_refused_while_a_user_job_is_live(tmp_path):
    provider, _, jobs = _spec_jobs(tmp_path)
    try:
        jobs.submit("owner-key", YOUTUBE, "request-1")
        assert provider.started.wait(2)
        assert jobs.submit_speculative("owner-key", MAGNET, 10) is None
        assert [r["speculative"] for r in jobs.snapshot()] == [False]
        assert provider.caps == [None]
    finally:
        provider.resume.set()
        jobs.close()


def test_user_submit_cancels_speculative_and_is_not_counted_against_queue(tmp_path):
    provider, _, jobs = _spec_jobs(tmp_path)
    try:
        spec = jobs.submit_speculative("owner-key", YOUTUBE, 10)
        assert provider.started.wait(2)
        user = jobs.submit("owner-key", MAGNET, "request-1")
        by_id = {r["id"]: r for r in jobs.snapshot()}
        assert by_id[spec]["cancelling"] or by_id[spec]["stage"] == "cancelled"
        assert by_id[user]["speculative"] is False and not by_id[user]["cancelling"]
    finally:
        provider.resume.set()
        jobs.close()


def test_cancel_speculative_touches_only_speculative_jobs(tmp_path):
    provider, _, jobs = _spec_jobs(tmp_path)
    try:
        user = jobs.submit("owner-key", YOUTUBE, "request-1")
        assert provider.started.wait(2)
        assert jobs.cancel_speculative() == 0
        assert not next(r for r in jobs.snapshot() if r["id"] == user)["cancelling"]
        provider.resume.set()
        _wait_for(lambda: jobs.snapshot()[0]["stage"] == "ready")
        provider.resume.clear()
        spec = jobs.submit_speculative("owner-key", MAGNET, 10)
        assert spec
        assert jobs.cancel_speculative() == 1
        _wait_for(lambda: {r["id"]: r["stage"] for r in jobs.snapshot()}[spec] == "cancelled")
        assert {r["id"]: r["stage"] for r in jobs.snapshot()}[user] == "ready"
    finally:
        provider.resume.set()
        jobs.close()


def test_user_submit_promotes_matching_speculative_job(tmp_path):
    provider, deliveries, jobs = _spec_jobs(tmp_path)
    try:
        spec = jobs.submit_speculative("owner-key", YOUTUBE, 10)
        assert provider.started.wait(2)
        assert jobs.submit("owner-key", YOUTUBE, "request-1") == spec
        assert jobs.snapshot()[0]["speculative"] is False
        assert jobs.cancel_speculative() == 0
        provider.resume.set()
        _wait_for(lambda: jobs.snapshot()[0]["stage"] == "ready")
        assert len(deliveries) == 1
    finally:
        provider.resume.set()
        jobs.close()


def _inline_prewarm(monkeypatch, tmp_path, during_fetch=None, digest_of=None):
    """Run the prewarm inline against a real durable catalogue in ``tmp_path``."""
    from concurrent.futures import Future
    import task_runtime

    first, second = acquisition._WEBTORRENT_FILMS[:2]
    scopes, fetched = [], []

    class Runtime:
        def scope(self, deadline):
            scopes.append(task_runtime.Scope(deadline))
            return scopes[-1]

        def submit(self, lane, scope, work):
            future = Future()
            future.set_result(work(scope))
            return future

    def search(launcher, curl, title, cancelled, deadline):
        fetched.append(title)
        digest = next(row[2] for row in (first, second) if row[0] == title)
        if during_fetch:
            during_fetch(scopes[-1])
        return [{"id": digest_of or digest, "title": title, "size": 1,
                 "license": "https://creativecommons.org/licenses/by/3.0/",
                 "source": "WebTorrent · Blender Foundation", "kind": "film",
                 "seeders": None, "seed_provenance": "unknown"}]

    monkeypatch.setattr(acquisition.magnet_catalogue.paths, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(acquisition, "_WEBTORRENT_WARM_CURSOR", 0)
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", (first, second))
    monkeypatch.setattr(acquisition, "_webtorrent_results", search)
    monkeypatch.setattr(task_runtime, "shared", lambda: Runtime())

    def run(enabled=lambda: True):
        monkeypatch.setattr(acquisition, "_WEBTORRENT_WARM_NEXT", 0.0)
        return acquisition._warm_reviewed_catalogue("launcher", "curl", enabled)

    def stored():
        return [acquisition.magnet_catalogue.has_observation("webtorrent", row[2])
                for row in (first, second)]

    return run, stored, fetched


def test_catalogue_prewarm_persists_and_then_fetches_only_what_is_missing(monkeypatch, tmp_path):
    run, stored, fetched = _inline_prewarm(monkeypatch, tmp_path)
    assert stored() == [False, False]  # a cold store is missing, not unreadable
    assert run()
    assert stored() == [True, True] and len(fetched) == 2
    assert run()
    assert len(fetched) == 2


def test_catalogue_prewarm_revalidates_expired_receipts_and_keeps_last_good(
        monkeypatch, tmp_path):
    import sqlite3

    run, stored, fetched = _inline_prewarm(monkeypatch, tmp_path)
    first, second = acquisition._WEBTORRENT_FILMS[:2]
    assert run()
    assert stored() == [True, True]
    fetched.clear()

    path = tmp_path / "magnet-catalogue" / "catalogue.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("UPDATE observations SET last_seen=0 WHERE infohash=?",
                   (acquisition.magnet_catalogue.identity(first[2]),))
    assert run()
    assert fetched == [first[0]]
    assert stored() == [True, True]

    # A failed refresh cannot erase the durable last-good publisher row.
    with sqlite3.connect(path) as db:
        db.execute("UPDATE observations SET last_seen=0 WHERE infohash=?",
                   (acquisition.magnet_catalogue.identity(first[2]),))
    monkeypatch.setattr(acquisition, "_webtorrent_results",
                        lambda *_args: [])
    assert run()
    assert stored() == [True, True]
    assert not acquisition.magnet_catalogue.has_observation(
        "webtorrent", first[2], max_age=acquisition._WEBTORRENT_OBSERVATION_MAX_AGE)


def test_catalogue_prewarm_resumes_after_slow_failed_item(monkeypatch, tmp_path):
    clock = [100.0]
    monkeypatch.setattr(acquisition.time, "monotonic", lambda: clock[0])
    first, second = acquisition._WEBTORRENT_FILMS[:2]

    def exhaust_budget(_scope):
        clock[0] += 17.0
        raise acquisition.LinkError(504, "fixture deadline")

    run, stored, fetched = _inline_prewarm(monkeypatch, tmp_path, during_fetch=exhaust_budget)
    assert run() and fetched == [first[0]]
    assert run() and fetched == [first[0], second[0]]
    assert stored() == [False, False]


def test_catalogue_prewarm_opt_out_blocks_admission_without_cooldown(monkeypatch, tmp_path):
    run, stored, fetched = _inline_prewarm(monkeypatch, tmp_path)
    assert not run(enabled=lambda: False)
    assert fetched == [] and stored() == [False, False]


@pytest.mark.parametrize("revoke", ["cancel", "opt_out"])
def test_catalogue_prewarm_stops_and_commits_nothing_when_revoked_mid_fetch(
        monkeypatch, tmp_path, revoke):
    allowed = [True]

    def during_fetch(scope):
        if revoke == "cancel":
            scope.cancel()
        else:
            allowed[0] = False

    run, stored, fetched = _inline_prewarm(monkeypatch, tmp_path, during_fetch=during_fetch)
    search = acquisition._webtorrent_results

    def observe_cancel(launcher, curl, title, cancelled, deadline):
        rows = search(launcher, curl, title, cancelled, deadline)
        assert cancelled()
        return rows

    monkeypatch.setattr(acquisition, "_webtorrent_results", observe_cancel)
    assert run(enabled=lambda: allowed[0])
    assert len(fetched) == 1 and stored() == [False, False]


def test_catalogue_prewarm_never_commits_a_mismatched_identity(monkeypatch, tmp_path):
    run, stored, fetched = _inline_prewarm(monkeypatch, tmp_path, digest_of="0" * 40)
    assert run()
    assert len(fetched) == 2 and stored() == [False, False]
    assert acquisition.magnet_catalogue.has_observation("webtorrent", "0" * 40) is False


def test_link_jobs_delivers_provider_progress_only_while_owner_is_active():

    class SearchProvider:
        def magnet_search_available(self):
            return True

        def search_magnets(self, value, cancelled, on_source=None):
            assert value == "Sintel"
            on_source("archive", [{"id": "a" * 40, "title": "Sintel"}])
            return [{"id": "a" * 40, "title": "Sintel"}]

    jobs = object.__new__(acquisition.LinkJobs)
    jobs.provider = SearchProvider()
    jobs.owner_active = lambda owner: owner == "guest"
    jobs._closed = False
    delivered = []

    result = jobs.search_magnets("guest", "Sintel", on_source=lambda *item: delivered.append(item))
    assert [source for source, _ in delivered] == ["archive"]
    assert result == delivered[0][1]


def test_link_jobs_suppresses_provider_progress_after_owner_revocation():
    active = [True]

    class SearchProvider:
        def magnet_search_available(self):
            return True

        def search_magnets(self, value, cancelled, on_source=None):
            active[0] = False
            on_source("archive", [{"id": "a" * 40, "title": "Sintel"}])
            return []

    jobs = object.__new__(acquisition.LinkJobs)
    jobs.provider = SearchProvider()
    jobs.owner_active = lambda _owner: active[0]
    jobs._closed = False
    delivered = []

    with pytest.raises(acquisition.LinkError) as error:
        jobs.search_magnets("guest", "Sintel", on_source=lambda *item: delivered.append(item))
    assert error.value.status == 403
    assert delivered == []


@pytest.fixture
def reviewed_publisher_versions(monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    films = (("Open Film One", "one", "a" * 40),
             ("Open Film Two", "two", "b" * 40))
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", films)
    monkeypatch.setattr(acquisition, "inspect_torrent",
                        lambda *_: SimpleNamespace(size=42, relative=Path("film.mp4")))
    return films


@pytest.mark.parametrize("status", [413, 422, 502, 503, 504])
def test_publisher_partial_failure_keeps_verified_rows_and_coverage(monkeypatch, reviewed_publisher_versions, status):
    import time

    def fetch(*args):
        if args[2].endswith("/two.torrent"):
            raise acquisition.LinkError(status, "fixture failure")
        return b"fixture"

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    rows = acquisition._webtorrent_results("launcher", "curl", "Open Film", lambda: False,
                                           time.monotonic() + 20)
    assert [row["id"] for row in rows] == [reviewed_publisher_versions[0][2]]
    assert rows.partial_sources == ("webtorrent",)
    assert rows[0]["seeders"] is None
    policy = {**acquisition.magnet_sources.DEFAULT_POLICY, "archive": False}
    merged = acquisition._archive_search_command("launcher", "curl", "Open Film", lambda: False,
                                                  policy=policy)
    assert merged.partial_sources == ("webtorrent",)
    assert [row["id"] for row in merged] == [reviewed_publisher_versions[0][2]]


def test_publisher_complete_success_has_no_partial_warning(monkeypatch, reviewed_publisher_versions):
    import time
    monkeypatch.setattr(acquisition, "_archive_fetch", lambda *_: b"fixture")
    rows = acquisition._webtorrent_results("launcher", "curl", "Open Film", lambda: False,
                                           time.monotonic() + 20)
    assert len(rows) == 2 and not rows.partial_sources


def test_publisher_total_failure_retains_original_error(monkeypatch, reviewed_publisher_versions):
    import time

    def fail(*args):
        raise acquisition.LinkError(503, "fixture failure")

    monkeypatch.setattr(acquisition, "_archive_fetch", fail)
    with pytest.raises(acquisition.LinkError) as exc:
        acquisition._webtorrent_results("launcher", "curl", "Open Film", lambda: False,
                                        time.monotonic() + 20)
    assert exc.value.status == 503


def test_publisher_cancel_during_final_fetch_refuses_rows(monkeypatch, reviewed_publisher_versions):
    import time
    cancelled = [False]

    def fetch(*args):
        if args[2].endswith("/two.torrent"):
            cancelled[0] = True
        return b"fixture"

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    with pytest.raises(acquisition.LinkError) as exc:
        acquisition._webtorrent_results("launcher", "curl", "Open Film", lambda: cancelled[0],
                                        time.monotonic() + 20)
    assert exc.value.status == 403


@pytest.mark.parametrize("origin", ["archive", "archive_texts"])
@pytest.mark.parametrize("cancel_after_timeout", [False, True])
def test_archive_candidate_deadlines_preserve_later_matches(monkeypatch, origin, cancel_after_timeout):
    from types import SimpleNamespace

    now = [0.0]
    cancelled = [False]
    deadlines = []
    candidates = [{"archive_id": ident, "title": "Open fixture"} for ident in ("slow", "healthy", "last")]
    monkeypatch.setattr(acquisition, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(acquisition, "_rank_archive_candidates", lambda rows, query: candidates)

    def fetch(launcher, curl, url, limit, stopped, deadline):
        assert not stopped()
        if "advancedsearch.php" in url:
            # Pagination has already consumed most of this source's budget.
            now[0] = 13.0
            return b'{"response":{"docs":[],"numFound":0}}'
        ident = url.split("/")[-2]
        deadlines.append((ident, now[0], deadline))
        assert now[0] < deadline <= 20.0
        if ident == "slow":
            now[0] = deadline
            cancelled[0] = cancel_after_timeout
            raise acquisition.LinkError(504, "slow fixture")
        return b"verified fixture metadata"

    def result(candidate, raw):
        assert raw == b"verified fixture metadata"
        return {**candidate, "id": hashlib.sha1(candidate["archive_id"].encode()).hexdigest()}

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    monkeypatch.setattr(acquisition, "archive_torrent_result", result)
    monkeypatch.setattr(acquisition, "archive_text_result", result)
    search = acquisition._archive_search_results if origin == "archive" else acquisition._archive_texts_search_results
    if cancel_after_timeout:
        with pytest.raises(acquisition.LinkError) as error:
            search("fixture", "fixture", "Open fixture", lambda: cancelled[0], 20.0)
        assert error.value.status == 403
        assert len(deadlines) == 1
    else:
        rows = search("fixture", "fixture", "Open fixture", lambda: cancelled[0], 20.0)
        assert [row["archive_id"] for row in rows] == ["healthy", "last"]
        assert rows.partial_sources == (origin,)
        assert [ident for ident, _, _ in deadlines] == ["slow", "healthy", "last"]
        assert deadlines[-1][2] == 20.0
    assert deadlines[0][2] == pytest.approx(13.0 + 7.0 / 3.0)
    assert all(0 < until - started <= 7.0 for _, started, until in deadlines)


@pytest.mark.parametrize("query,matched", [
    ("Big Buck Bunny", True), ("buck bunny", True), ("Bunny Big", True),
    ("Big Buck Buny", False),
    ("BigBuck Bunny", True), ("Big BuckBunny", True),
    ("The Big Buck Bunny", True), ("Big Buck Bunny 2008", False),
    ("Big Buck Funny", True), ("Big Buck Dog", False), ("unrelated", False),
    ("!!!", False),
])
@pytest.mark.parametrize("federated", [False, True])
def test_reviewed_publisher_query_variants_recover_pinned_hash(monkeypatch, query, matched, federated):
    import magnet_sources

    raw, digest, _ = _torrent(_info())
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS",
                        (("Big Buck Bunny", "big-buck-bunny", digest),))
    calls = []

    def fetch(launcher, curl, url, limit, cancelled, deadline):
        assert not cancelled()
        calls.append(url)
        assert url == "https://webtorrent.io/torrents/big-buck-bunny.torrent"
        return raw

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    if federated:
        policy = {**magnet_sources.DEFAULT_POLICY, "archive": False,
                  "archive_texts": False, "webtorrent": True, "trackers": []}
        events = []
        rows = acquisition._archive_search_command("fixture", "fixture", query, lambda: False,
                                                    policy=policy, on_source=lambda origin, found: events.append((origin, found)))
        assert events == ([("webtorrent", list(rows))] if matched else [])
        assert not rows.unavailable_sources
    else:
        rows = acquisition._webtorrent_results("fixture", "fixture", query, lambda: False,
                                               time.monotonic() + 5)
    assert [row["id"] for row in rows] == ([digest] if matched else [])
    assert calls == (["https://webtorrent.io/torrents/big-buck-bunny.torrent"] if matched else [])
    assert all(row["seeders"] is None and row["seed_provenance"] == "unknown" for row in rows)


def test_publisher_title_variant_still_requires_pinned_infohash_and_enabled_policy(monkeypatch):
    import magnet_sources

    raw, digest, _ = _torrent(_info())
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS",
                        (("Big Buck Bunny", "big-buck-bunny", "0" * 40),))
    calls = []
    def fetch(launcher, curl, url, limit, cancelled, deadline):
        calls.append(url)
        return raw
    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    policy = {**magnet_sources.DEFAULT_POLICY, "archive": False,
              "archive_texts": False, "webtorrent": False, "trackers": []}
    assert acquisition._archive_search_command("fixture", "fixture", "BigBuck Bunny", lambda: False,
                                                policy=policy) == []
    assert not calls
    with pytest.raises(acquisition.LinkError):
        acquisition._webtorrent_results("fixture", "fixture", "BigBuck Bunny", lambda: False,
                                        time.monotonic() + 5)
    assert calls == ["https://webtorrent.io/torrents/big-buck-bunny.torrent"]
    calls.clear()
    with pytest.raises(acquisition.LinkError) as exc:
        acquisition._webtorrent_results("fixture", "fixture", "BigBuck Bunny", lambda: True,
                                        time.monotonic() + 5)
    assert exc.value.status == 403 and not calls
