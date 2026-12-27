"""The daemon-hosted room can copy a peer's file: it has no ``ui_async`` owner loop (#9318)."""
from __future__ import annotations

import threading

import headless_portal


def test_a_large_film_gets_the_long_digest_limit_and_an_oversized_one_is_not_offered(
        tmp_path, monkeypatch):
    import house_verify
    import mesh_files
    import portal_local_rendition
    asked = {}
    monkeypatch.setattr(portal_local_rendition, "verified_digest",
                        lambda path, generation, **limits: asked.update(limits) or "0" * 64)
    mesh_files._sha256.cache_clear()
    mesh_files._sha256(str(tmp_path / "film.mkv"), "g")
    mesh_files._sha256.cache_clear()
    assert asked == {"max_bytes": mesh_files.DIGEST_MAX_BYTES, "timeout": portal_local_rendition.MAX_SECONDS}
    assert house_verify.DIGEST_TIMEOUT >= portal_local_rendition.MAX_SECONDS

    film = tmp_path / "film.mkv"
    film.write_bytes(b"x" * 8)
    sent = []
    write = mesh_files._with_digest(film, None, False, lambda status, headers: sent.append(headers))
    write(200, {})
    monkeypatch.setattr(mesh_files, "DIGEST_MAX_BYTES", 4)
    write(200, {})
    assert ["X-SmoothCast-Digest" in headers for headers in sent] == [True, False]


def test_the_first_copy_is_journaled_before_its_cache_folder_exists(tmp_path):
    import pending_copies
    folder = tmp_path / "cache" / "house"
    pending_copies.add(folder, "qh:" + "a" * 32, "append", None)
    assert [row["placement"] for row in pending_copies.load(folder)] == ["append"]


def test_the_daemon_room_publishes_its_copy_receipts():
    import headless_owner
    host = headless_portal.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={},
                                              save=lambda cfg: None)
    host._portal_copy_receipts = {"a": {"id": "a", "title": "Alpha", "stage": "waiting"}}
    assert [row["stage"] for row in host.status()["library_copies"]] == ["waiting"]


def test_a_copy_runs_without_a_desktop_dispatcher_and_reports_back(monkeypatch):
    import ui_async
    monkeypatch.setattr(ui_async, "_dispatcher", None)
    host = headless_portal.HeadlessPortalHost.__new__(headless_portal.HeadlessPortalHost)
    host._lock = threading.RLock()
    finished, seen, published = threading.Event(), [], []
    host._publish_portal_status = lambda: published.append(len(seen))

    def report(value):
        seen.append(value)
        finished.set()

    host._portal_run_async(lambda: "path", report, report)
    assert finished.wait(5) and seen == ["path"]
    finished.clear()
    error = OSError("gone")

    def work():
        raise error

    host._portal_run_async(work, report, report)
    assert finished.wait(5) and seen[-1] is error
    assert {0, 1} <= set(published), "the page never heard the copy start and end"
