"""Portal early-cast reconciliation logic (no GTK window, no sockets)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
import os
import pathlib
import stat
import sys
import textwrap
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import command_trace
import media_source
import portal_cast_upload
import portal_commands
from portal_errors import PortalRequestError
import portal_dispatch
import paths
import portal_uploads
import portal_status
from gui_source import main_window_methods, requires_gui_modules


def test_stale_early_casts_ignores_starting_and_playing_casts():
    casting = {
        "playing": ("/p/play", 0.0),
        "starting": ("/p/start", 199.0),
        "stale": ("/p/stale", 0.0),
    }
    # The playing upload is kept, the one still within its grace period is kept,
    # and only the cast that never started is reported stale.
    assert portal_uploads.stale_early_casts(
        casting, now=200.0, busy=False, now_playing="/p/play", grace=5.0) == ["stale"]
    # A busy window never marks anything stale.
    assert portal_uploads.stale_early_casts(
        casting, now=200.0, busy=True, now_playing="/p/play", grace=5.0) == []
    assert portal_uploads.stale_early_casts(
        {}, now=200.0, busy=False, now_playing=None, grace=5.0) == []


def _require_usable_gi():
    """Kept for the dispatch harness; the owner loop no longer needs PyGObject."""
    try:
        from gi.repository import GLib  # noqa: F401
    except ImportError as exc:
        if (exc.name or "").split(".")[0] != "gi":
            raise
        pytest.skip("requires a working PyGObject (gi)")


@pytest.fixture(autouse=True)
def _restore_portal_dispatch_globals():
    """_build_window points portal_dispatch at fakes; never leak them into later tests."""
    missing = object()
    saved = {name: getattr(portal_dispatch, name, missing) for name in ("GLib", "PortalRequestError")}
    yield
    for name, value in saved.items():
        if value is missing:
            if hasattr(portal_dispatch, name):
                delattr(portal_dispatch, name)
        else:
            setattr(portal_dispatch, name, value)


def _build_window(tmp_path, *, idle_add=None):
    methods = main_window_methods()
    code = "\n".join(textwrap.indent(methods[name], "    ") for name in (
        "_portal_upload_path", "_portal_queue_action", "_portal_handle",
        "_portal_note_display_name",
        "_portal_dispatch"))
    idle: list = []
    namespace = {
        "PortalRequestError": PortalRequestError,
        "command_trace": command_trace,
        "media_source": media_source,
        "portal_cast_upload": portal_cast_upload,
        "portal_commands": portal_commands,
        "portal_dispatch": portal_dispatch,
        "portal_uploads": portal_uploads,
        "save_config": lambda cfg: saved.append(dict(cfg)),
        "pathlib": pathlib, "os": os, "stat": stat, "time": time,
        "PORTAL_CAST_GRACE_SECONDS": 5.0,
        "threading": threading, "paths": paths,
        "GLib": SimpleNamespace(
            idle_add=idle_add or (lambda fn, *args: idle.append((fn, args)))),
    }
    # _portal_dispatch delegates to portal_dispatch.dispatch, which reads its own
    # GLib/PortalRequestError globals; point GLib at this harness's fake.
    portal_dispatch.GLib = namespace["GLib"]
    portal_dispatch.PortalRequestError = PortalRequestError
    exec(compile("class Window:\n" + code, "<portal-handle-test>", "exec"), namespace)
    window = namespace["Window"]()
    window.w = window
    import portal_upload_recovery
    recovery = portal_upload_recovery.PortalUploadRecoveryController(window, glib=namespace["GLib"])
    import portal_room_core
    window._publish_portal_status = lambda: portal_room_core.publish_status(window)
    window._portal_apply_music_autogain = lambda value: portal_room_core.apply_music_autogain(
        window, value, save=namespace["save_config"])
    window._reconcile_portal_casts = recovery.reconcile
    window._retry_portal_cast = recovery.retry
    window._portal_reset_queue_status_projection = lambda: None
    saved = []
    window.busy = False
    window.now_playing = None
    window.queue = []
    window._closing = False
    window._portal_cast_uploads = {}
    window._portal_cast_retried = set()
    window._portal_accepted_uploads = set()
    window.cfg = {"music_autogain": False}
    window.casts = []
    window.early_flags = []
    window.set_selection = lambda path: None

    def _cast(path, offset=None):
        window.casts.append((str(path), offset))
        window.early_flags.append(getattr(window, "_portal_early", None))

    window._cast_path = _cast
    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    window._portal = SimpleNamespace(uploads=uploads,
                                     server=SimpleNamespace(uploads=uploads))
    # Retry consent is covered by test_portal_recovery_target.py; here the
    # confirmed receiver is unchanged so the retry path itself is exercised.
    uploads.recovery_target = lambda upload_id, path: "confirmed"
    window._portal_upload_target = lambda: {"target_id": "confirmed"}
    window.saved_configs = saved
    window._portal_health_reader = SimpleNamespace(get=lambda *_args: None)  # no disk or workers
    window._portal_fence = portal_commands.CommandFence()
    window._device = lambda: "TV"
    window.device_state = "PLAYING"
    window.session = SimpleNamespace(state=object())
    window.external = False
    window._preview_path = None
    window._dlna_cancel = None
    window.stop_calls = []
    window.stop_stream = lambda: window.stop_calls.append("stop")
    return window, uploads, idle


@requires_gui_modules("cast_portal.py")
def test_phone_autogain_toggle_persists_and_reports_shared_setting(tmp_path):
    window, _uploads, _idle = _build_window(tmp_path)
    assert window._portal_handle("music_autogain", {"value": True}).startswith(
        "Music autogain enabled")
    assert window.cfg["music_autogain"] is True
    assert window.saved_configs == [{"music_autogain": True}]
    try:
        window._portal_handle("music_autogain", {"value": 1})
    except PortalRequestError as exc:
        assert exc.status == 400
    else:
        raise AssertionError("non-boolean setting was accepted")


@requires_gui_modules("cast_portal.py")
def test_early_dispatch_tracks_the_cast_and_dedupes_finalize(tmp_path):
    window, uploads, _ = _build_window(tmp_path)
    created = uploads.create("owner", "film.mkv", 4)
    upload_id = created["id"]
    partial = uploads.root / f"{upload_id}.partial"
    partial.write_bytes(b"abcd")
    payload = {"path": str(partial), "name": "film.mkv", "upload_id": upload_id}
    assert window._portal_handle("cast_upload", {**payload, "early": True}) == (
        "Cast request submitted; receiver confirmation is pending.")
    assert window.casts == [(str(partial), 0)]
    assert window.early_flags == [True]  # forced transcode, never direct-cast
    assert upload_id in window._portal_cast_uploads
    assert upload_id in window._portal_accepted_uploads
    # The finalize dispatch for the same upload is deduped, not cast again.
    assert window._portal_handle("cast_upload", {**payload, "early": False}) == (
        "Cast request already submitted. Check Now Playing for receiver status.")
    assert window.casts == [(str(partial), 0)]


@requires_gui_modules("cast_portal.py")
def test_failed_early_cast_is_not_resubmitted_on_finalize(tmp_path):
    window, uploads, idle = _build_window(tmp_path)
    created = uploads.create("owner", "film.mkv", 4)
    upload_id = created["id"]
    uploads.append("owner", upload_id, "bytes 0-3/4", 4, BytesIO(b"abcd"))
    path, _name, _dispatch = uploads.finalize("owner", upload_id)
    window._portal_handle("cast_upload", {"path": str(path), "name": "film.mkv",
                                          "upload_id": upload_id, "early": True})
    # Simulate a cast that never started, past the grace period.
    window._portal_cast_uploads[upload_id] = (str(path), time.monotonic() - 60)
    window._reconcile_portal_casts()
    assert upload_id not in window._portal_cast_uploads
    assert upload_id in window._portal_accepted_uploads
    assert idle == []
    window._portal_handle("cast_upload", {"path": str(path), "name": "film.mkv",
                                          "upload_id": upload_id, "early": False})
    assert window.casts == [(str(path), 0)]
    assert window.early_flags == [True]


@requires_gui_modules("cast_portal.py")
def test_reconcile_keeps_a_playing_early_cast(tmp_path):
    window, uploads, idle = _build_window(tmp_path)
    created = uploads.create("owner", "film.mkv", 4)
    upload_id = created["id"]
    partial = uploads.root / f"{upload_id}.partial"
    partial.write_bytes(b"abcd")
    window._portal_handle("cast_upload", {"path": str(partial), "name": "film.mkv",
                                          "upload_id": upload_id, "early": True})
    window._portal_cast_uploads[upload_id] = (str(partial), time.monotonic() - 60)
    window.now_playing = str(partial)
    window._reconcile_portal_casts()
    assert upload_id not in window._portal_cast_uploads
    assert upload_id in window._portal_accepted_uploads  # still deduped
    assert idle == []


def test_cast_path_forces_transcode_for_an_early_portal_cast():
    cast = main_window_methods()["_cast_path"]
    assert 'and not getattr(self, "_portal_early", False)' in cast


@requires_gui_modules("cast_portal.py")
def test_command_branch_runs_fenced_mutation(tmp_path):
    window, _uploads, _idle = _build_window(tmp_path)
    session_id, revision, _owner = window._portal_fence.snapshot()
    envelope = portal_commands.MutationEnvelope(
        client_id="phone", command_id="c1", expected_session_id=session_id,
        expected_revision=revision, action="stop", payload={})
    receipt = window._portal_handle("command", {"envelope": envelope})
    assert receipt.command_id == "c1"
    assert window.stop_calls == ["stop"]
    window._portal_fence.rotate(owner="TV")
    with pytest.raises(portal_commands.CommandError):
        window._portal_handle("command", {"envelope": envelope})


@requires_gui_modules("cast_portal.py")
def test_status_dispatch_reads_snapshot_without_idle_callback(tmp_path):
    window, _uploads, idle = _build_window(tmp_path)
    window._portal_status = portal_status.PublishedStatus()
    window._portal_status.publish({"title": "Cached", "queue": []})

    result = window._portal_dispatch("status", {})

    assert result["title"] == "Cached"
    assert result["snapshot_version"] == 1
    assert isinstance(result["snapshot_age_ms"], int)
    assert idle == []


@requires_gui_modules("cast_portal.py")
@pytest.mark.parametrize(("info", "expected", "size"), [
    ({"duration": 3723.2, "stream_type": "BUFFERED", "size_bytes": 2048000}, "1:02:03", "2.05 MB"),
    ({"duration": 0, "stream_type": "LIVE"}, "Live", "Size unavailable"),
    ({"duration": None, "stream_type": "BUFFERED", "size_bytes": "unknown"}, "Length unknown", "Size unavailable"),
])
def test_published_external_status_has_explicit_length_and_reported_size(tmp_path, info, expected, size):
    _require_usable_gi()
    window, uploads, _idle = _build_window(tmp_path)
    window.external = True
    window.device_info = info
    window._portal_status = portal_status.PublishedStatus()
    window._portal_handle = lambda _operation, _payload: {"duration": info.get("duration") or 0}
    try:
        window._publish_portal_status()
        published = window._portal_status.read()
        assert published["length_label"] == expected
        assert published["media_size"] == size
    finally:
        uploads.close()


@requires_gui_modules("cast_portal.py")
def test_portal_mutation_and_snapshot_publication_stay_on_the_owner_thread(tmp_path):
    callbacks = Queue()
    window, uploads, _idle = _build_window(tmp_path, idle_add=callbacks.put)
    window._portal_status = portal_status.PublishedStatus()
    owner_thread = threading.get_ident()
    handle = window._portal_handle

    def guarded_handle(operation, payload):
        assert threading.get_ident() == owner_thread
        if operation == "status":
            return {"music_autogain": window.cfg["music_autogain"]}
        return handle(operation, payload)

    window._portal_handle = guarded_handle
    window._publish_portal_status()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            mutation = pool.submit(window._portal_dispatch, "music_autogain", {"value": True})
            run_on_owner = callbacks.get(timeout=1)
            before = pool.submit(window._portal_dispatch, "status", {}).result(timeout=1)
            assert before["music_autogain"] is False
            assert before["snapshot_version"] == 1

            assert run_on_owner() is False
            assert mutation.result(timeout=1) == "Music autogain enabled."
            after = pool.submit(window._portal_dispatch, "status", {}).result(timeout=1)
            assert after["music_autogain"] is True
            assert after["snapshot_version"] == 2
            assert callbacks.empty()
    finally:
        uploads.close()


@requires_gui_modules("cast_portal.py")
def test_immediate_receiver_rejection_does_not_poison_upload_id(tmp_path):
    window, uploads, _ = _build_window(tmp_path)
    upload_id = uploads.create("owner", "film.mkv", 4)["id"]
    partial = uploads.root / f"{upload_id}.partial"
    partial.write_bytes(b"abcd")
    payload = {"path": str(partial), "name": "film.mkv", "upload_id": upload_id}
    accepted_cast = window._cast_path
    window._cast_path = lambda *_args: "Choose a room receiver before casting"

    with pytest.raises(PortalRequestError, match="Choose a room receiver") as rejected:
        window._portal_handle("cast_upload", {**payload, "early": True})
    assert rejected.value.status == 409
    assert upload_id not in window._portal_accepted_uploads
    assert upload_id not in window._portal_cast_uploads
    assert window._portal_early is False

    window._cast_path = accepted_cast
    window._portal_handle("cast_upload", {**payload, "early": False})
    assert window.casts == [(str(partial), 0)]
    assert upload_id in window._portal_accepted_uploads
    uploads.close()


@requires_gui_modules("cast_portal.py")
def test_status_publication_failure_cannot_erase_command_receipt(tmp_path):
    def immediate_idle(callback):
        callback()
        return 1

    window, uploads, _ = _build_window(tmp_path, idle_add=immediate_idle)

    def failed_publish():
        raise RuntimeError("status serialization failed")

    window._publish_portal_status = failed_publish
    window._portal_handle = lambda _operation, _payload: "accepted once"
    assert window._portal_dispatch("music_autogain", {"value": True}) == "accepted once"
    uploads.close()


@requires_gui_modules("cast_portal.py")
@pytest.mark.parametrize("raises", [False, True])
def test_failed_early_cast_fallback_clears_deduplication(tmp_path, raises):
    window, uploads, _ = _build_window(tmp_path)
    upload_id = uploads.create("owner", "film.mkv", 4)["id"]
    path = uploads.root / f"{upload_id}.partial"

    def rejected(*_args):
        if raises:
            raise RuntimeError("could not submit")
        return "Choose a room receiver before casting"

    window._cast_path = rejected
    if raises:
        with pytest.raises(RuntimeError, match="could not submit"):
            window._retry_portal_cast(upload_id, str(path))
    else:
        assert window._retry_portal_cast(upload_id, str(path)) is False
    assert upload_id not in window._portal_accepted_uploads
    assert upload_id not in window._portal_cast_uploads
    uploads.close()


def _activity_host(monkeypatch, portal):
    import cast_host
    import ui_async
    monkeypatch.setattr(ui_async, "_dispatcher", None)  # restored after the test
    monkeypatch.setattr("config_persistence.save_config", lambda cfg: None)
    host = cast_host.HeadlessHost(sink=cast_host.RecordingSink(), cfg={
        "device": "Fake", "recents": [], "keep_streaming": False, "subs": "off",
        "autonext": True, "loop": False, "loop_all": False})
    host._portal = portal
    return cast_host, host


def test_portal_activity_snapshot_is_single_flight_and_fenced(monkeypatch):
    jobs, rendered, reads = [], [], []

    def submit(work, done=None, failed=None, **kwargs):
        jobs.append((work, done, failed))
        assert kwargs["domain"] == "background"
        return True

    def snapshot(value):
        reads.append(value)
        return value

    portal = SimpleNamespace(
        uploads=SimpleNamespace(snapshot=lambda: snapshot([])),
        server=SimpleNamespace(room=SimpleNamespace(snapshot=lambda: snapshot({"participants": []})),
                               screens=SimpleNamespace(snapshot=lambda: snapshot([]))),
        peers=SimpleNamespace(snapshot=lambda: snapshot([])),
        peer_discovery_available=True,
    )
    cast_host, window = _activity_host(monkeypatch, portal)
    monkeypatch.setattr(cast_host.Async, "run", submit)
    monkeypatch.setattr(window, "_apply_portal_activity", rendered.append)

    assert window._refresh_portal_activity()
    assert window._refresh_portal_activity()
    assert not reads and len(jobs) == 1  # the owner loop never takes snapshot locks
    work, done, failed = jobs.pop()
    result = work()
    assert len(reads) == 4
    window._portal = object()
    done(result)
    assert not rendered  # a late snapshot cannot overwrite replacement room
    window._portal = portal
    assert window._refresh_portal_activity()
    work, done, failed = jobs.pop()
    done(work())
    assert len(rendered) == 1
    assert window._refresh_portal_activity()
    jobs.pop()[2]("busy")
    assert window._refresh_portal_activity()
    work, done, failed = jobs.pop()
    window._closing = True
    done(work())
    assert len(rendered) == 1


def test_portal_activity_rejected_worker_retries(monkeypatch):
    calls = []

    def reject(*args, **kwargs):
        calls.append(1)
        return False

    cast_host, window = _activity_host(monkeypatch, object())
    monkeypatch.setattr(cast_host.Async, "run", reject)
    monkeypatch.setattr(window, "_apply_portal_activity", lambda _result: None)
    assert window._refresh_portal_activity()
    assert window._refresh_portal_activity()
    assert calls == [1, 1] and window._activity_flight is None
