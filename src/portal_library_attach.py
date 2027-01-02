"""GTK-free attach of the shared-library indexer and mesh search (#408, #2007).

Moved from ``cast_portal_host._ensure_library_indexer`` / ``_ensure_mesh_library``
so a headless owner can index folders and publish search to the portal server
without a window. ``LibraryHandles`` holds what the window kept in
``_library_indexer`` / ``_mesh_library``; ``busy`` is injected.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import library_folders
import settings


@dataclass
class LibraryHandles:
    indexer: object | None = None
    mesh: object | None = None


def ensure_indexer(cfg: dict, server: object | None, handles: LibraryHandles,
                   folders=None, *, busy: Callable[[], bool]) -> None:
    """Start the indexer once folders exist, then (re)point search at it."""
    import library_index_v2          # sqlite + search stack: only when folders exist (#463)
    import library_replication
    if not settings.PortalSettings.from_config(cfg).library_indexer:
        return
    folders = library_folders.load(cfg) if folders is None else folders
    indexer = handles.indexer
    if indexer is None and folders:
        try:
            indexer = library_index_v2.LibraryIndexer(busy=busy)
        except Exception:  # noqa: BLE001 - library indexing is optional; run without it
            return
        try:
            import sqlite_housekeeping
            indexer.extra_databases = sqlite_housekeeping.default_targets()
        except Exception:  # noqa: BLE001 - extra upkeep is optional
            import error_log
            error_log.log_throttled("library.housekeep_targets", error_log.site_tag("other")
                                    + "Library extra database backup targets unavailable",
                                    code="runtime.background_job_failed")
        handles.indexer = indexer
        indexer.start()
    if indexer is not None:
        indexer.set_folders(folders)
        if server is not None:
            server.library_search = indexer.search
            ensure_mesh(server, handles, indexer, busy=busy)
            if server.library_replication is None:
                server.library_replication = library_replication.Replication(
                    indexer, rendition=lambda path, key: _offer(server, path, key))


def _offer(server: object, path: object, key: str) -> dict | None:
    """A peer's rendition question, answered by the local preview cache if it is running (#5065)."""
    renditions = getattr(server, "local_renditions", None)
    return None if renditions is None else renditions.offer(path, key)


def ensure_mesh(server: object, handles: LibraryHandles, indexer: object, *,
                busy: Callable[[], bool]) -> None:
    """House-wide search: replicas of peers' shared libraries (#411, #412)."""
    import mesh_library
    mesh = handles.mesh
    if mesh is None:
        try:
            mesh = mesh_library.MeshLibrary(indexer, busy=busy)
        except Exception:  # noqa: BLE001 - mesh library is optional; run without it
            return
        handles.mesh = mesh
        mesh.start()
    server.library_search = mesh.search_service.search
    server.library_search_stream = mesh.search_service.stream
    server.mesh_files = mesh.files
    server.mesh_subtitles = mesh.subtitles
    server.library_browser = mesh
