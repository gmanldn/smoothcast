"""Mesh-source casting for the headless portal host: resolve an admitted peer file, cast it before the copy.

Split from ``headless_portal_ops`` as a mixin; same methods, same ``self`` contract.
"""
from __future__ import annotations

from pathlib import Path

from cast_portal_queue import portal_queue_id, require_cast_target
from portal_errors import PortalRequestError
import server_films


class HeadlessMeshCastMixin:
    """Peer-media cast now, without waiting for the mesh cache copy."""

    def bind_remote_sources(self, port) -> None:
        """Let *port* ask here for a film that is not a file of this computer, whatever starts it."""
        bind = getattr(port, "bind_mesh_source", None)
        if callable(bind):
            bind(self._resolve_mesh_source)
            cache_bind = getattr(port, "bind_mesh_cache", None)
            if callable(cache_bind):
                cache_bind(self._verified_mesh_cache)

        if hasattr(port, "find_peer_subtitles"):
            port.find_peer_subtitles = self._peer_subtitles

    def _peer_subtitles(self, media: str):
        """The subtitle files that lie beside *media* on the computer it comes from, or came from; else None."""
        mesh = getattr(self, "_mesh_library", None)
        computers = getattr(mesh, "computers_with", None)
        if computers is None:
            return None
        row, path = self._mesh_cast_sources.get(media), Path(media)
        key = row[1] if row is not None else f"qh:{path.stem}" if path.parent == Path(mesh.cache_dir) else ""
        from mesh_file_wire import KEY
        if not KEY.fullmatch(key):
            return None
        import mesh_subtitles
        return mesh_subtitles.PeerSubtitles(media, key, lambda: computers(key))

    def _verified_mesh_cache(self, media: str) -> bool:
        """Worker-only fallback eligibility for the exact admitted queue identity."""
        import house_fetch

        row = self._mesh_cast_sources.get(media)
        if row is None:
            return False
        mesh, key, suffix = row
        try:
            cached = house_fetch.cached(mesh.cache_dir, key, suffix)
        except house_fetch.FetchError:
            return False  # present but unreadable: not a fallback, and not deleted
        return cached is not None and str(cached) == media

    def _resolve_mesh_source(self, media: str):
        """Worker-only resolution of an admitted queue identity, never an arbitrary URL."""
        import house_fetch
        from streamer import StreamPreparationError

        if server_films.parts(media) is not None:
            import portal_server_films
            return portal_server_films.cast_source(self, media)
        row = self._mesh_cast_sources.get(media)
        if row is None:
            return None
        mesh, key, suffix = row
        # A complete verified local copy always wins, including on retry/seek.
        try:
            if house_fetch.cached(mesh.cache_dir, key, suffix) is not None:
                return None
        except house_fetch.FetchError as exc:
            unreadable = str(exc)  # the computer it came from may still have it
        else:
            unreadable = ""
        if mesh is not getattr(self, "_mesh_library", None):
            raise StreamPreparationError("The libraries on your network changed. Try again.", code="media.probe_failed")
        source = mesh.files.open_playback_source(key)
        if source is None:
            # Replication may have published a verified cache during the
            # peer HEAD attempts. Recover before any receiver LOAD is sent.
            if self._verified_mesh_cache(media):
                return None
            raise StreamPreparationError((unreadable + " " if unreadable else "")
                                         + "The computer holding this film is not answering. "
                                         "Check that it is on and connected, then try again.",
                                         code="media.probe_failed")
        source.holder_name = getattr(mesh, "computer_name", None)
        return source

    def _try_cast_mesh_now(self, payload: dict, contributor: str | None) -> str | None:
        """Accept eligible peer media without placing cache replication on the LOAD path."""
        import cast_first_paint
        import house_fetch
        import settings

        port = self.owner.bound_port()
        mesh = getattr(self, "_mesh_library", None)
        key = payload.get("key")
        if (not self.queue_delivery_authorised or not callable(getattr(port, "bind_mesh_source", None))
                or getattr(self.owner, "_spawn", None) is None or mesh is None
                or not isinstance(key, str) or not callable(getattr(getattr(mesh, "files", None),
                                                                   "open_playback_source", None))):
            return None
        # Whole-file music analysis and picture scans still require a complete copy.
        audio = settings.AudioSettings.from_config(self.cfg)
        picture = settings.PlaybackSettings.from_config(self.cfg)
        if audio.music_autogain or picture.auto_crop or picture.auto_deinterlace:
            return None
        source = mesh.remote_source(key)
        if source is None:
            return None
        suffix = str(source.get("suffix") or "").lower()
        if suffix not in {".mp4", ".m4v", ".mov", ".mkv", ".webm"}:
            return None
        try:
            path = str(house_fetch.cache_path(mesh.cache_dir, key, suffix))
        except house_fetch.FetchError:
            return None
        if not Path(path).is_absolute():
            return None
        pending = getattr(self, "_portal_fetching", set())
        if key in pending and path in self._mesh_cast_sources and path in self.queue and self.now_playing != path:
            # Stopped or replaced while its copy is still on the way: play the row again, keep that one copy (#8005).
            require_cast_target(self, payload)
            reason = self._cast_path(Path(path), 0.0, expected_port=port)
            if reason is not None:
                raise PortalRequestError(409, reason)
            return "Mesh playback requested; waiting for the TV. Cache copy is already running."
        # A copy made for Up Next does not hold up Cast now: that copy is then kept for this row (#10809).
        copying = key in pending
        if (copying and self.now_playing == path) or (not copying and len(pending) >= 8):
            return None
        require_cast_target(self, payload)
        if self.owner.bound_port() is not port:
            raise PortalRequestError(409, "The playback device changed. Confirm Play to Device again.")
        if self.now_playing == path:
            return "This item is already playing."
        live = set(self.queue)
        if self.now_playing:
            live.add(self.now_playing)
        self._mesh_cast_sources = {p: v for p, v in self._mesh_cast_sources.items() if p in live}
        if path not in self._mesh_cast_sources and len(self._mesh_cast_sources) >= 128:
            return None
        self._mesh_cast_sources[path] = (mesh, key, suffix)
        self._portal_queue_display_names = getattr(self, "_portal_queue_display_names", {})
        self._portal_queue_display_names[path] = source["title"]
        cast_first_paint.note(self, path, source.get("duration"))
        self._portal_enqueue_contributed(path, contributor, "library", position=0,
                                          expected_revision=self._portal_observe_queue())
        if path not in self.queue:
            self._mesh_cast_sources.pop(path, None)
            raise PortalRequestError(503, "The room could not accept this media. Retry shortly.")
        if self.queue.index(path) > 0:
            self._portal_queue_action("queue_move", {"id": portal_queue_id(path), "position": 0,
                                                     "queue_revision": self._portal_observe_queue()})
        reason = self._cast_path(Path(path), 0.0, expected_port=port)
        # Replication is a separate queue-only operation, even if the receiver
        # refuses preparation. Never replay a later completed copy automatically.
        copy_note = "Cache copy runs separately."
        try:
            self._portal_fetch_remote(key, contributor, payload.get("_portal_auth_key"),
                                      placement="append", reserved_path=path)
        except Exception:  # noqa: BLE001 - replication must not invalidate an accepted LOAD
            copy_note = "Cache copy could not be scheduled; playback is independent."
            self.toast(copy_note, error=True)
        if reason is not None:
            raise PortalRequestError(409, reason)
        return f"Mesh playback requested; waiting for the TV. {copy_note}"
