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
import portal_commands
import portal_dispatch
import peer_discovery_ui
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
    """Status publication formats times via ``cast_widgets`` (GTK); skip, never fail, without PyGObject."""
    try:
        import cast_widgets  # noqa: F401
    except ImportError as exc:
        if (exc.name or "").split(".")[0] != "gi":
            raise
        pytest.skip("requires a working PyGObject (gi)")


class _PortalRequestError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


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
        "PortalRequestError": _PortalRequestError,
        "command_trace": command_trace,
        "media_source": media_source,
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
    # GLib/PortalRequestError globals; point them at this harness's fakes.
    portal_dispatch.GLib = namespace["GLib"]
    portal_dispatch.PortalRequestError = _PortalRequestError
    exec(compile("class Window:\n" + code, "<portal-handle-test>", "exec"), namespace)
    window = namespace["Window"]()
    window.w = window
    import portal_upload_recovery
    recovery = portal_upload_recovery.PortalUploadRecoveryController(window, glib=namespace["GLib"])
    import cast_portal_room
    room = cast_portal_room.PortalRoomController(window, save=namespace["save_config"])
    window._publish_portal_status = room._publish_portal_status
    window._portal_apply_music_autogain = room._portal_apply_music_autogain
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
    except _PortalRequestError as exc:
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
def test_portal_mutation_and_snapshot_publication_stay_on_gtk_thread(tmp_path):
    callbacks = Queue()
    window, uploads, _idle = _build_window(tmp_path, idle_add=callbacks.put)
    window._portal_status = portal_status.PublishedStatus()
    gtk_thread = threading.get_ident()
    handle = window._portal_handle

    def guarded_handle(operation, payload):
        assert threading.get_ident() == gtk_thread
        if operation == "status":
            return {"music_autogain": window.cfg["music_autogain"]}
        return handle(operation, payload)

    window._portal_handle = guarded_handle
    window._publish_portal_status()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            mutation = pool.submit(window._portal_dispatch, "music_autogain", {"value": True})
            run_on_gtk = callbacks.get(timeout=1)
            before = pool.submit(window._portal_dispatch, "status", {}).result(timeout=1)
            assert before["music_autogain"] is False
            assert before["snapshot_version"] == 1

            assert run_on_gtk() is False
            assert mutation.result(timeout=1) == "Music autogain enabled."
            after = pool.submit(window._portal_dispatch, "status", {}).result(timeout=1)
            assert after["music_autogain"] is True
            assert after["snapshot_version"] == 2
            assert callbacks.empty()
    finally:
        uploads.close()


def test_peer_links_open_only_compatible_hosts_and_keep_the_pin_boundary():
    class Widget:
        def __init__(self, label="", uri=""):
            self.label, self.uri = label, uri
            self.classes = []
            self.tooltip = ""
            self.parent = None

        def add_css_class(self, name):
            self.classes.append(name)

        def set_halign(self, _align):
            pass

        def set_tooltip_text(self, value):
            self.tooltip = value

        def get_next_sibling(self):
            index = self.parent.children.index(self)
            return self.parent.children[index + 1] if index + 1 < len(
                self.parent.children) else None

    class Box:
        def __init__(self):
            self.children = []

        def get_first_child(self):
            return self.children[0] if self.children else None

        def remove(self, child):
            self.children.remove(child)
            child.parent = None

        def append(self, child):
            child.parent = self
            self.children.append(child)

    class LinkButton:
        @staticmethod
        def new_with_label(uri, label):
            return Widget(label=label, uri=uri)

    gtk = SimpleNamespace(
        Label=lambda **kwargs: Widget(label=kwargs.get("label", "")),
        LinkButton=LinkButton,
        Align=SimpleNamespace(START="start"),
    )
    window = SimpleNamespace()
    window.portal_peers_box = Box()
    rows = [
        ("a" * 32, "http://192.168.1.20:8765/", "smoothcast-lounge", True),
        ("b" * 32, "http://192.168.1.21:8765/", "smoothcast-old", False),
    ]
    peer_discovery_ui.refresh_peer_links(window, [
        {"id": peer_id, "url": url, "name": name, "compatible": compatible}
        for peer_id, url, name, compatible in rows
    ], available=True, gtk=gtk)
    first, second = window.portal_peers_box.children
    assert first.uri == rows[0][1]
    assert "PIN is required" in first.tooltip
    assert second.label == "smoothcast-old (incompatible)"
    assert second.uri == ""
    # Duplicate display names keep the short id suffix so the user can tell
    # two hosts with the same default room name apart.
    peer_discovery_ui.refresh_peer_links(window, [
        {"id": "a" * 32, "url": "http://192.168.1.20:8765/", "name": "Lounge ~café",
         "compatible": True},
        {"id": "b" * 32, "url": "http://192.168.1.21:8765/", "name": "Lounge ~café",
         "compatible": True},
    ], available=True, gtk=gtk)
    assert [child.label for child in window.portal_peers_box.children] == [
        "Lounge ~café · aaaaaa", "Lounge ~café · bbbbbb"]
    peer_discovery_ui.refresh_peer_links(
        window, [], available=False, status="Peer discovery is unavailable", gtk=gtk)
    assert [child.label for child in window.portal_peers_box.children] == [
        "Peer discovery is unavailable"]


@requires_gui_modules("cast_portal.py")
def test_immediate_receiver_rejection_does_not_poison_upload_id(tmp_path):
    window, uploads, _ = _build_window(tmp_path)
    upload_id = uploads.create("owner", "film.mkv", 4)["id"]
    partial = uploads.root / f"{upload_id}.partial"
    partial.write_bytes(b"abcd")
    payload = {"path": str(partial), "name": "film.mkv", "upload_id": upload_id}
    accepted_cast = window._cast_path
    window._cast_path = lambda *_args: "Choose a room receiver before casting"

    with pytest.raises(_PortalRequestError, match="Choose a room receiver") as rejected:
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


def test_portal_activity_snapshot_is_single_flight_and_fenced(monkeypatch):
    _require_usable_gi()
    import cast_portal_host

    jobs, rendered, reads = [], [], []
    def submit(work, done=None, failed=None, **kwargs):
        jobs.append((work, done, failed))
        assert kwargs["domain"] == "background"
        return True

    monkeypatch.setattr(cast_portal_host.Async, "run", submit)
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
    window = SimpleNamespace(_portal=portal, _closing=False, portal_activity_label=object())
    controller = cast_portal_host.PortalHostController(window)
    monkeypatch.setattr(controller, "_apply_portal_activity", rendered.append)

    assert controller._refresh_portal_activity()
    assert controller._refresh_portal_activity()
    assert not reads and len(jobs) == 1  # GTK never takes snapshot locks
    work, done, failed = jobs.pop()
    result = work()
    assert len(reads) == 4
    window._portal = object()
    done(result)
    assert not rendered  # a late snapshot cannot overwrite replacement room
    window._portal = portal
    assert controller._refresh_portal_activity()
    work, done, failed = jobs.pop()
    done(work())
    assert len(rendered) == 1
    assert controller._refresh_portal_activity()
    jobs.pop()[2]("busy")
    assert controller._refresh_portal_activity()
    work, done, failed = jobs.pop()
    window._closing = True
    done(work())
    assert len(rendered) == 1


def test_portal_activity_rejected_worker_retries(monkeypatch):
    _require_usable_gi()
    import cast_portal_host

    calls = []
    def reject(*args, **kwargs):
        calls.append(1)
        return False

    monkeypatch.setattr(cast_portal_host.Async, "run", reject)
    window = SimpleNamespace(_portal=object(), _closing=False, portal_activity_label=object())
    controller = cast_portal_host.PortalHostController(window)
    assert controller._refresh_portal_activity()
    assert controller._refresh_portal_activity()
    assert calls == [1, 1] and controller._activity_flight is None
