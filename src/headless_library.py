"""The host's shared library for the daemon-hosted web room (#3466, #2007). GTK-free.

The desktop starts the library indexer from ``cast_portal`` through
``portal_host_core.ensure_library_indexer`` and re-points it when folders
change (``on_library_folders_changed``, called by the web Folders section),
then stops it with ``portal_host_core.stop_house_services`` at exit. The daemon
binds its room server directly, so ``DaemonLibrary`` runs that same path over
the ``HeadlessPortalHost``:

- the host keeps ``_library_indexer`` / ``_mesh_library`` exactly as the
  window did, so search, the media pool and library queue adds
  (``PortalQueueController._portal_library_path``) resolve the host's files;
- the ``library_indexer`` setting and an empty folder list still mean no
  indexer (``portal_library_attach.ensure_indexer`` decides);
- a failure to start is logged and never reaches the daemon.

Indexing yields while ``portal_host_core.library_busy`` says so; the
headless host has no cast-starting ``busy`` phase yet, so today it never yields.
"""
from __future__ import annotations

from typing import Callable

import error_log
import portal_host_core


class DaemonLibrary:
    """Attach, re-point and stop the shared-library indexer for one headless host."""

    def __init__(self, host, *,
                 ensure: Callable[..., None] = portal_host_core.ensure_library_indexer,
                 stop: Callable[..., None] = portal_host_core.stop_house_services) -> None:
        self.host = host
        self._ensure = ensure
        self._stop = stop
        self._resumed = False

    def attach(self) -> None:
        """Start indexing the configured folders and listen for folder edits."""
        self.host.on_library_folders_changed = self.folders_changed
        self.folders_changed(None)

    def folders_changed(self, folders) -> None:
        import portal_host_folders
        try:
            self._ensure(self.host, folders)
            portal_host_folders.report_indexer(False)
            self._resume_copies()
        except Exception:  # noqa: BLE001 - the room serves without a library
            portal_host_folders.report_indexer(True)  # the Folders panel says why (#5579)
            error_log.log(error_log.site_tag("library_start") + "Library indexer could not start for the web room",
                          exc_info=True,
                          code="runtime.background_job_failed")

    def _resume_copies(self) -> None:
        """Copies a restart interrupted: pick them up once the house library is up (#9318)."""
        if self._resumed or getattr(self.host, "_mesh_library", None) is None:
            return
        self._resumed = True
        import cast_portal_queue
        try:
            cast_portal_queue.PortalQueueController(self.host).resume_pending_copies()
        except Exception:  # noqa: BLE001 - resuming is best effort, never blocks the library
            error_log.log(error_log.site_tag("library_start") + "Interrupted copies could not be resumed",
                          exc_info=True, code="runtime.background_job_failed")

    def close(self) -> None:
        try:
            self._stop(self.host)
        except Exception:  # noqa: BLE001 - shutdown must finish
            error_log.log(error_log.site_tag("library_stop") + "Library indexer did not stop cleanly",
                          exc_info=True,
                          code="runtime.background_job_failed")
