"""Queue identity and shared-room queue actions for the LAN portal.

Kept out of ``cast_portal`` so the portal bridge remains a small concern; all
methods run on the GTK main thread because ``PortalQueueMixin`` is part of
``MainWindow``.
"""
from __future__ import annotations

import cache_first
import cast_first_paint
import error_log
import pending_copies
import guest_messages
import os
import pathlib
import secrets
import stat
import threading
import time

import settings
from portal_errors import PortalRequestError, QUEUE_NOT_SAVED
import room_store
import server_films
import portal_queue_http
import portal_uploads
from queue_component import QueueComponent
import queue_duplicate
import room_activity
import queue_metadata
from queue_metadata import portal_queue_id
import media_names
from room_events import index_beside, store_for
import media_source
import native_youtube


ALREADY_PLAYING = "That item is already the current one; its position is unchanged."


def playing_queue_id(queue, current) -> str | None:
    """The opaque Up Next id of the item now playing, or None when it is not queued (#324).

    The room page marks that row as playing instead of offering Play now (which would
    restart it) or Play next (which the host refuses) on it.
    """
    return portal_queue_id(current) if current is not None and current in queue else None


def _fetch_message(error: object, title: str) -> str:
    """User-presentable text for a failed copy (house_fetch errors are written for users)."""
    text = error.args[0] if getattr(error, "args", None) and isinstance(error.args[0], str) else ""
    return f"Couldn't copy “{title}”: {text}" if text else f"Couldn't copy “{title}”."



def up_next_title(path, media: object | None, name: str | None) -> str:
    """Tags win; otherwise the title Media and Now Playing show, never a raw file name (#3568)."""
    if native_youtube.video_id(path) is not None:
        return name.strip() if isinstance(name, str) and name.strip() else "YouTube video"
    raw = name.strip() if isinstance(name, str) and name.strip() else pathlib.Path(path).name
    return queue_metadata.media_title(path, media, fallback=media_names.clean_title(raw))

def require_cast_target(host, payload: dict) -> None:
    """An authenticated manual LOAD must match the receiver the user approved."""
    if "_portal_auth_key" not in payload and "cast_target" not in payload:
        return  # internal/native callers retain their own consent contracts
    target = payload.get("cast_target")
    if (not isinstance(target, str) or len(target) != 64
            or any(c not in "0123456789abcdef" for c in target)):
        raise PortalRequestError(409, "Confirm Play to Device before starting playback.")
    if host._portal_upload_target()["target_id"] != target:
        raise PortalRequestError(409, "The playback device changed. Confirm Play to Device again.")


class PortalQueueController:
    """Composition replacement for PortalQueueMixin (#691); all state stays on the window."""

    def __init__(self, window, *, metadata_submit=None) -> None:
        self.w = window
        self._media_reader = (queue_metadata.DisplayMediaReader(metadata_submit)
                              if metadata_submit is not None else None)
        self._queue_status_cache: tuple[list[dict], object] | None = None
        self._queue_status_rows_by_path: dict[str, dict] | None = None
        self._queue_status_source_paths: tuple[str, ...] | None = None
        self._queue_status_media: object | None = None

    def _portal_invalidate_queue_status(self) -> None:
        """Discard ordering while retaining rows reusable across removals and moves."""
        current_paths = tuple(self.w.queue)
        if self._queue_status_source_paths == current_paths:
            self._queue_status_rows_by_path = None
        self._queue_status_cache = None

    def _portal_reset_queue_status_projection(self) -> None:
        """Discard metadata rows when a title or contribution changes."""
        self._queue_status_cache = None
        self._queue_status_rows_by_path = None
        self._queue_status_source_paths = tuple(self.w.queue)
        self._queue_status_media = None

    def _portal_observe_queue(self) -> int:
        """Return the main-thread queue revision, advancing on any ordered change."""
        w = self.w
        service = getattr(w, "_room_service", None)
        if service is not None:
            revision = service.queue_revision()
            w._portal_queue_revision = revision  # legacy diagnostics readers share the store revision
            return revision
        # Headless compatibility hosts may not install MainWindow's facade.
        store = store_for(w)
        w._portal_queue_revision = store.state.revision
        return w._portal_queue_revision

    def _portal_prune_queue_provenance(self) -> None:
        w = self.w
        queued_paths = set(w.queue)
        active = getattr(w, "now_playing", None)
        # The active item keeps its display name until playback ends.
        QueueComponent.prune_records(getattr(w, "_portal_queue_display_names", {}), queued_paths, active)
        QueueComponent.prune_records(getattr(w, "_portal_provisional_durations", {}), queued_paths, active)
        QueueComponent.prune_records(getattr(w, "_portal_queue_provenance", {}), queued_paths)

    def _portal_contributor(self, payload: dict) -> str | None:
        w = self.w
        server = getattr(getattr(w, "_portal", None), "server", None)
        lookup = getattr(server, "session_display_name", None)
        if callable(lookup):
            return lookup(payload.get("_portal_auth_key"))
        return None

    def _portal_note_display_name(self, path: object, name: object) -> None:
        """Keep the guest-supplied filename so the queue never shows the opaque upload id."""
        w = self.w
        self._portal_queue_unannounce(path)  # now queued for real: the receiving row yields
        if not isinstance(name, str) or not name:
            return
        display_names = getattr(w, "_portal_queue_display_names", None)
        if display_names is None:
            display_names = {}
            w._portal_queue_display_names = display_names
        display_names[str(path)] = name
        self._portal_reset_queue_status_projection()

    def _portal_record_contribution(self, path: str, contributor: str | None,
                                    source: str) -> None:
        w = self.w
        w.__dict__.setdefault("_portal_queue_provenance", {})[path] = {
            "contributor": contributor, "source_kind": source,
        }
        self._portal_reset_queue_status_projection()

    def _portal_enqueue_contributed(self, path: str, contributor: str | None,
                                    source: str, *, position: int | None = None,
                                    expected_revision: int | None = None) -> None:
        w = self.w
        if path in w.queue:
            return
        # An explicit position carries the durable "Add To Up Next" intent
        # (#4407); the default keeps the classic append. Both are one store event.
        if position is None:
            w._enqueue([path])
        else:
            w._enqueue([path], position=position, expected_revision=expected_revision)
        if path in w.queue:
            w._portal_record_contribution(path, contributor, source)
            if position is None:
                self._portal_pick_run()["picks"].discard(path)  # an append is not a pick
            else:
                self._portal_note_pick(path)

    def _portal_pick_run(self) -> dict:
        """Items queued "next" that have not been passed, kept on the host (#9457)."""
        return self.w.__dict__.setdefault("_portal_next_picks", {"anchor": None, "picks": set()})

    def _portal_note_pick(self, path: str) -> None:
        w = self.w
        run = self._portal_pick_run()
        current = w.now_playing or getattr(w, "_local_video_path", None)
        if current not in run["picks"]:
            if current != run["anchor"]:
                run["picks"].clear()
            run["anchor"] = current
        run["picks"].add(path)

    def _portal_queue_announce(self, path: object, title: str, size: int = 0) -> None:
        """Show a guest upload as a non-playable 'receiving' row before bytes arrive.

        Receiving rows live outside ``w.queue``: never playable, never
        checkpointed, never restored. Removed on cancel/expiry or once queued.
        """
        self.w.__dict__.setdefault("_portal_receiving", {})[str(path)] = {
            "title": str(title)[:200], "size": int(size or 0)}

    def _portal_queue_unannounce(self, path: object) -> None:
        self.w.__dict__.setdefault("_portal_receiving", {}).pop(str(path), None)

    def _portal_queue_status(self) -> list[dict]:
        rows = self._portal_queue_rows()
        receiving = getattr(self.w, "_portal_receiving", None)
        if not receiving:
            return rows
        queued = set(self.w.queue)
        return rows + [
            {"id": portal_queue_id(path), "title": info["title"], "duration": 0.0,
             "media_kind": "", "state": "receiving", "playable": False}
            for path, info in list(receiving.items()) if path not in queued]

    def _portal_queue_rows(self) -> list[dict]:
        w = self.w
        # Phone status polls can arrive in bursts. The GTK-installed reader
        # keeps this expensive metadata projection until a queue or metadata
        # refresh invalidates it; headless compatibility hosts stay uncached.
        if self._media_reader is not None and self._queue_status_cache is not None:
            cached_rows, cached_metadata = self._queue_status_cache
            if (cached_metadata is self._media_reader._verified
                    and (not cached_metadata
                         or self._media_reader._clock() < self._media_reader._expires)):
                return cached_rows
        w._portal_prune_queue_provenance()
        display_names = getattr(w, "_portal_queue_display_names", {})
        provenance = getattr(w, "_portal_queue_provenance", {})
        rows = []
        sung = getattr(getattr(getattr(w, "_portal", None), "server", None), "sung", None)
        cache = getattr(w, "_media_cache", {})
        # Send the complete authoritative order; the browser limits DOM rows.
        visible = list(w.queue)
        source_paths = tuple(visible)
        metadata_current = (
            self._media_reader is not None
            and self._queue_status_media is self._media_reader._verified
            and (not self._media_reader._verified
                 or self._media_reader._clock() < self._media_reader._expires)
        )
        if (metadata_current and self._queue_status_rows_by_path is not None
                and source_paths != self._queue_status_source_paths
                and all(path in self._queue_status_rows_by_path for path in visible)):
            rows = [self._queue_status_rows_by_path[path] for path in visible]
            self._queue_status_source_paths = source_paths
            self._queue_status_cache = (rows, self._media_reader._verified)
            return rows
        verified = self._media_reader.get(cache, visible) if self._media_reader is not None else None
        for path in visible:
            name = display_names.get(path)
            if native_youtube.video_id(path) is not None:
                metadata = getattr(w, "_youtube_metadata", None)
                facts = metadata.view(path) if metadata is not None else {}
                rows.append({"id": portal_queue_id(path), "title": up_next_title(path, None, name),
                             "duration": 0.0, "media_kind": "video", **provenance.get(path, {}),
                             **facts, "source_kind": "youtube"})
                continue
            # The desktop-installed controller never stats files on GTK.
            # The synchronous fallback is for headless tools/tests only.
            media = verified.get(path) if verified is not None else queue_metadata.cached_media(cache, path)
            suffix = pathlib.Path(name or path).suffix.lower()
            if media is not None and getattr(media, "has_video", False):
                kind = "video"
            elif media is not None and getattr(media, "is_audio_only", False):
                kind = "audio"
            elif suffix in portal_uploads.VIDEO_SUFFIXES:
                kind = "video"
            elif suffix in portal_uploads.AUDIO_SUFFIXES:
                kind = "audio"
            else:
                kind = ""
            crawler = getattr(w, "_queue_crawler", None)
            crawl = crawler.status(path) if crawler is not None else None
            rows.append({
                "id": portal_queue_id(path),
                "title": up_next_title(path, media, name),
                "duration": (getattr(media, "duration", 0.0) or w.queue_durations.get(path, 0.0)
                             or (crawl or {}).get("duration", 0.0)
                             # #4000 ruling 3: the browser's provisional length, last.
                             or getattr(w, "_portal_provisional_durations", {}).get(path, 0.0)),
                "media_kind": kind,
                # Up Next crawl (#423): state ready/indexing/waiting/failed plus
                # duration/start/end and scrub-still progress; absent when idle.
                **({"crawl": crawl} if crawl else {}),
                **({"singing": True} if sung and path in sung else {}),  # prepared for karaoke
                **provenance.get(path, {}),
                **({"source_kind": "server"} if server_films.parts(path) else {}),
            })
        w._portal_observe_queue()
        self._queue_status_rows_by_path = {path: row for path, row in zip(visible, rows)}
        self._queue_status_source_paths = source_paths
        if self._media_reader is not None:
            self._queue_status_media = self._media_reader._verified
            # DisplayMediaReader swaps this mapping when background
            # fingerprint validation completes, invalidating stale titles.
            self._queue_status_cache = (rows, self._media_reader._verified)
        return rows

    def _portal_upload_path(self, payload: dict) -> pathlib.Path:
        w = self.w
        portal_instance = getattr(w, "_portal", None)
        upload_root = getattr(getattr(portal_instance, "server", None), "uploads", None)
        root = getattr(upload_root, "root", None)
        if root is None:
            raise PortalRequestError(503, guest_messages.UPLOAD_STORAGE_UNAVAILABLE)
        try:
            path = media_source.resolve_under(root, payload.get("path", ""))
        except media_source.SourceError:
            raise PortalRequestError(400, "Uploaded media is unavailable") from None
        return path

    def _portal_library_path(self, key: object) -> pathlib.Path:
        """Resolve a search result to a readable file inside a shared library folder."""
        w = self.w
        indexer = getattr(w, "_library_indexer", None)
        entry = None if indexer is None else indexer.entry(key)
        if entry is None:
            raise PortalRequestError(
                404, "That item isn't on this computer. Playing from other computers is coming soon.")
        path = indexer.resolve_path(key)
        if path is None:
            raise PortalRequestError(404, "That file is no longer available.")
        try:
            source = media_source.library_source(indexer.shared_roots(), path)
        except media_source.SourceError:
            raise PortalRequestError(404, "That file is no longer available.") from None
        cast_first_paint.note(w, source, entry.get("duration"))     # the library has read it: Up Next can show it
        return source

    def _portal_run_async(self, work, done, failed) -> None:
        w = self.w
        from ui_async import Async
        Async.run(work, done=done, failed=failed, domain="media",
                  valid=lambda: not getattr(w, "_closing", False))

    def _portal_copy_status(self) -> list[dict]:
        """Bounded, guest-safe transfer receipts; never publish keys or paths."""
        w = self.w
        return [dict(row) for row in getattr(w, "_portal_copy_receipts", {}).values()]

    def _portal_link_notice(self, path: str, owner: object, outcome: str, reason: str = "") -> None:
        """Tell the room who took the TV, or that it was refused; toasts only reach stderr (#10638)."""
        w = self.w
        try:
            server = getattr(getattr(w, "_portal", None), "server", None)
            lookup = getattr(server, "session_key_participant", None)
            participant = lookup(owner) if callable(lookup) else None
            if participant is None:
                return
            ident = portal_queue_id(path)
            name = getattr(w, "_portal_queue_display_names", {}).get(path)
            media = queue_metadata.cached_media(getattr(w, "_media_cache", {}), path)
            server.room.remember({ident: up_next_title(path, media, name)})  # queued just now: no poll has named it
            server.room.record(participant, "action", {
                "action": "queue_play", "id": ident, "outcome": outcome, "reason": reason})
        except Exception:  # noqa: BLE001 - a missing notice must not change what happened to the cast
            error_log.log("Cast now room notice failed", exc_info=True)

    def _portal_link_cast_now(self, path: str, intent: dict) -> None:
        """Cast now on a magnet (#8641): top of Up Next, then take over the TV (#10638).

        However long the download took, it replaces whatever is playing, exactly as if
        the person who clicked pressed Play on it now: only a changed TV refuses, and the
        rules between two people's casts (#8818) still apply. A batch keeps its selection
        order and only its first item may cast. Never raises: the download is already
        queued, whatever happens to the cast.
        """
        w = self.w
        try:
            server = getattr(getattr(w, "_portal", None), "server", None)
            if server is None or not server.session_key_active(intent["owner"]) or path not in w.queue:
                error_log.log("Cast now held: the person who asked has left, or the download left Up Next.")
                return
            ranks = w.__dict__.setdefault("_portal_link_top", {})
            ranks[path] = (intent["batch"], intent["rank"])
            while len(ranks) > 64:
                ranks.pop(next(iter(ranks)))
            current = w.now_playing or getattr(w, "_local_video_path", None)
            if path == current:
                return
            others = [item for item in w.queue if item != path]
            position = others.index(current) + 1 if current in others else 0
            while position < len(others):
                batch, rank = ranks.get(others[position], (None, 0))
                if batch != intent["batch"] or rank >= intent["rank"]:
                    break
                position += 1
            if w.queue.index(path) != position:
                self._portal_queue_action("queue_move", {
                    "id": portal_queue_id(path), "position": position,
                    "queue_revision": w._portal_observe_queue()})
            if intent["rank"]:
                return
            delivery = getattr(w, "on_queue_delivery", None)
            if delivery is not None and not delivery(path):
                error_log.log("Cast now held: the queue is not saved yet; the download will be delivered again.")
                return
            if w.busy:  # a command in flight, not an occupied TV
                raise PortalRequestError(409, "SmoothCast is finishing another command")
            require_cast_target(w, {"_portal_auth_key": intent["owner"], "cast_target": intent["target"]})
            cast_as = getattr(w, "_cast_path_as", None)  # the clicker, not whoever added the download
            reason = (cast_as(intent["owner"], pathlib.Path(path), 0.0) if cast_as is not None
                      else w._cast_path(pathlib.Path(path), 0.0))
            if reason is not None:
                raise PortalRequestError(409, reason)
            self._portal_link_notice(path, intent["owner"], "accepted")
        except PortalRequestError as exc:
            w.toast(f"Downloaded and queued, not cast: {exc.message}", error=True)
            error_log.log(f"Cast now refused ({exc.status}): {exc.message}")
            self._portal_link_notice(path, intent["owner"], "rejected", room_activity.reason_for_status(exc.status))
        except Exception:  # noqa: BLE001 - the delivery already succeeded; never report it as uncertain
            w.toast("Downloaded and queued; SmoothCast could not start it.", error=True)
            error_log.log("Cast now failed after the download", exc_info=True)
            self._portal_link_notice(path, intent["owner"], "uncertain", "error")

    def _portal_cast_fetched_now(self, path, receipt: dict) -> None:
        """Cast Now for a peer-only item: top of the queue, then cast once the copy is local (#7893)."""
        w = self.w
        if str(path) in w.queue and w.queue.index(str(path)) > 0:
            w._portal_queue_action("queue_move", {
                "id": portal_queue_id(str(path)), "position": 0,
                "queue_revision": w._portal_observe_queue()})
        if w.busy:
            w.toast("Copied and queued first; SmoothCast was busy, so press Play to cast it.")
            error_log.log("Cast now held after a copy: SmoothCast was busy.")
            return
        reason = w._cast_path(pathlib.Path(str(path)), 0.0)
        if reason is not None:
            receipt["note"] = reason
            error_log.log(f"Cast now refused after a copy: {reason}")

    def _portal_fetch_remote(self, key: object, contributor: str | None = None,
                             session_key: object = None, *, placement: str = "append",
                             cast_target: str | None = None,
                             reserved_path: str | None = None,
                             waiting_since: float | None = None) -> str:
        """Copy a file, then apply the accepted queue placement intent.

        Cast now on a file that is already on its way takes that copy over (#10809).
        """
        w = self.w
        mesh = getattr(w, "_mesh_library", None)
        source = mesh.remote_source(key) if mesh is not None and isinstance(key, str) else None
        if source is None:
            raise PortalRequestError(
                404, "That item isn't available right now; its computer may be asleep.")
        pending = w.__dict__.setdefault("_portal_fetching", set())
        plans = w.__dict__.setdefault("_portal_copy_plans", {})     # key -> what its running copy is for
        running = plans.get(key) if key in pending else None
        takes_over = running is not None and running["reserved_path"] is None and (
            placement == "now" or reserved_path is not None)
        if key in pending and not takes_over:
            return f"Already fetching “{source['title']}”."
        if len(pending) >= 8 and not takes_over:
            raise PortalRequestError(429, "Too many library copies are in progress. Try again shortly.")
        # Copy delivery is durable; authority to start playback is not.
        # A newer Cast Now or receiver LOAD may supersede this slow copy.
        intent = object()
        owner = getattr(w, "owner", None)
        generation = getattr(owner, "_load_generation", None)
        playing = getattr(w, "now_playing", None)
        if placement == "now":
            w._portal_copy_cast_intent = intent

        def still_current():
            if getattr(w, "_portal_copy_cast_intent", None) is not intent:
                return False
            current_owner = getattr(w, "owner", None)
            if current_owner is not owner or getattr(current_owner, "_load_generation", None) != generation:
                return False
            if getattr(w, "now_playing", None) != playing:
                return False
            if cast_target is not None:
                try:
                    require_cast_target(w, {"cast_target": cast_target})
                except PortalRequestError:
                    return False
            return True

        server = getattr(getattr(w, "_portal", None), "server", None)
        wanted = {"placement": placement, "reserved_path": reserved_path, "still_current": still_current,
                  "server": server, "session_key": session_key}
        title, where = source["title"], source["name"]
        if takes_over:
            running.update(wanted)
            return f"Copying “{title}” from {where}; it casts first as soon as it is ready."
        pending.add(key)
        plan = plans[key] = wanted
        cache_dir = getattr(mesh, "cache_dir", None)
        pending_copies.add(cache_dir, key, placement, contributor)  # survives an update restart (#7903)
        receipts = w.__dict__.setdefault("_portal_copy_receipts", {})
        while len(receipts) >= 24:
            oldest = next((ident for ident, row in receipts.items()
                           if row["stage"] != "copying"), None)
            if oldest is None:
                break
            receipts.pop(oldest)
        ident = secrets.token_hex(12)
        receipt = receipts[ident] = {
            "id": ident, "title": title, "origin": where,
            "contributor": contributor, "stage": "copying",
        }

        def keep():
            import mesh_cache_forget  # first use: keep it off the start-up import path
            return mesh_cache_forget.held_now(w)

        def forget():
            # A copy cancelled because the app is closing is kept: the restart resumes it (#7903).
            if not getattr(w, "_closing", False):
                pending_copies.remove(cache_dir, key)

        def cancelled():
            if getattr(w, "_closing", False):
                return True
            server, session_key = plan["server"], plan["session_key"]
            if session_key is None:
                return False
            current = getattr(getattr(w, "_portal", None), "server", None)
            return current is not server or server is None or not server.session_key_active(session_key)

        def progress(have, total, origin):
            # Worker publishes only bounded scalar facts. Reset when a
            # different peer takes over; no inferred bytes for a cache hit.
            receipt.update(origin=origin, received=have, size=total)

        def work():
            options = ({"destination_suffix": pathlib.Path(reserved_path).suffix}
                       if reserved_path is not None else {})
            return mesh.fetch_remote(key, source, cancelled=cancelled, keep=keep,
                                     progress=progress, **options)

        def done(path):
            pending.discard(key)
            placement, reserved_path = plan["placement"], plan["reserved_path"]
            if cancelled():
                forget()
                receipt["stage"] = "cancelled"
                return
            try:
                if reserved_path is not None:
                    if str(path) != reserved_path:
                        receipt["stage"] = "uncertain"
                        return
                    if reserved_path not in w.queue:
                        forget()
                        receipt.update(stage="cancelled", note="Copy saved; queue item was removed.")
                        return
                w._portal_queue_display_names = getattr(w, "_portal_queue_display_names", {})
                w._portal_queue_display_names[str(path)] = title
                cast_first_paint.note(w, path, source.get("duration"))  # length known before the probe (#7895)
                if reserved_path is not None:
                    pass  # already admitted; replication never adds or moves another row
                elif placement == "now":
                    w._portal_enqueue_contributed(str(path), contributor, "library")
                elif placement == "next":
                    # The original revision was checked at admission. Playback
                    # and other guests may have advanced during a long copy:
                    # resolve the relative intent at the live revision, never
                    # reuse a stale numeric position or fall back to append.
                    live = {"placement": "next", "queue_revision": w._portal_observe_queue()}
                    position, revision = self._portal_next_position(live)
                    if str(path) in w.queue:
                        current = getattr(w, "now_playing", None) or getattr(w, "_local_video_path", None)
                        if str(path) != current:
                            self._portal_queue_action("queue_next", {**live, "id": portal_queue_id(str(path))})
                    else:
                        w._portal_enqueue_contributed(str(path), contributor, "library",
                                                      position=position, expected_revision=revision)
                else:
                    w._portal_enqueue_contributed(str(path), contributor, "library")
                if str(path) not in w.queue:
                    receipt["stage"] = "failed"
                    return
                # The file is local, but the accepted intent is not recoverable
                # until the queue owner confirms its checkpoint (if available).
                delivery = getattr(w, "on_queue_delivery", None)
                if delivery is not None and not delivery(str(path)):
                    receipt["stage"] = "uncertain"
                    w.toast("Library copy saved; queue recovery is not confirmed.", error=True)
                    return
                forget()
                if placement == "now":
                    if not cancelled() and plan["still_current"]():
                        self._portal_cast_fetched_now(path, receipt)
                    else:
                        receipt["note"] = "Copied and queued; playback request was superseded. Press Play to start."
                        error_log.log("Cast now held after a copy: something newer was cast, or the device changed.")
                receipt.update(stage="ready", queue_id=portal_queue_id(str(path)))
            except Exception:  # noqa: BLE001 - queue acceptance unconfirmed is reported as uncertain
                receipt["stage"] = "uncertain"
                w.toast("Library copy finished but queue acceptance could not be confirmed.", error=True)

        def failed(error):
            import house_fetch
            pending.discard(key)
            since = time.monotonic() if waiting_since is None else waiting_since
            if (isinstance(error, house_fetch.Interrupted) and not cancelled()
                    and time.monotonic() - since < pending_copies.MAX_AGE_S):
                receipt.update(stage="waiting", note="Waiting for the other computer")
                # A recovered copy never replays an old Cast Now (as resume does).
                self._wait_for_peer(ident, since, (key, contributor, plan["session_key"]),
                                    "next" if plan["placement"] == "now" else plan["placement"],
                                    plan["reserved_path"])
                return
            forget()
            receipt["stage"] = "cancelled" if cancelled() else "failed"
            if receipt["stage"] == "failed":
                w.toast(_fetch_message(error, title), error=True)

        try:
            w._portal_run_async(work, done, failed)
        except Exception:  # noqa: BLE001 - mark the fetch failed then re-raise
            pending.discard(key)
            receipt["stage"] = "failed"
            raise
        if placement == "now":
            return f"Copying “{title}” from {where}; it casts first as soon as it is ready."
        return f"Copying “{title}” from {where}; it joins Up Next when ready."

    def _portal_queue_index(self, item_id: object) -> int:
        w = self.w
        if not isinstance(item_id, str):
            raise PortalRequestError(400, "Queue item is missing")
        for index, path in enumerate(w.queue):
            if portal_queue_id(path) == item_id:
                return index
        raise PortalRequestError(404, "That queue item is no longer here")

    def _portal_media_info(self, payload: dict) -> dict:
        """Resolve one opaque queue ID to a readable regular file for a room screen.

        Runs on the GTK thread so it sees the live queue. Only queued items can be
        streamed; the path is returned to the portal process internally and never
        reaches a client. The host can turn guest screens off entirely.
        """
        w = self.w
        if not settings.PortalSettings.from_config(w.cfg).screens:
            raise PortalRequestError(
                403, "The host has turned off screens for this room")
        index = w._portal_queue_index(payload.get("id"))
        if native_youtube.video_id(w.queue[index]) is not None:
            raise PortalRequestError(409, "This video uses the YouTube player, not a local media stream.")
        path = pathlib.Path(w.queue[index])
        try:
            info = path.stat() if server_films.parts(path) is None else None
        except OSError:
            raise PortalRequestError(404, "That media is no longer available") from None
        if info is not None and (not stat.S_ISREG(info.st_mode) or not os.access(path, os.R_OK)):
            raise PortalRequestError(404, "That media is no longer available")
        display_names = getattr(w, "_portal_queue_display_names", {})
        return {"path": str(path),
                "title": up_next_title(path, queue_metadata.cached_media(getattr(w, "_media_cache", {}), path),
                                       display_names.get(str(path))),
                "duration": cast_first_paint.known_duration(w, path)[0]}

    def _portal_queue_action(self, operation: str, payload: dict) -> str | dict | None:
        w = self.w
        if operation == "media_path":
            return w._portal_media_info(payload)
        if operation == "queue_server_film":
            return server_films.add(self, payload)
        if operation == "queue_clear":
            revision = w._portal_check_queue_revision(payload)
            if getattr(w, "_room_service", None) is not None:
                if w.clear_queue(expected_revision=revision) is False:
                    raise PortalRequestError(409, "Up Next changed; refresh before editing")
            else:
                w.clear_queue()
            w._portal_observe_queue()
            return "Up Next cleared. Current playback is unchanged."
        if operation == "queue_add" and payload.get("_portal_link_cast") is not None:
            plain = {k: v for k, v in payload.items() if k != "_portal_link_cast"}
            result = self._portal_queue_action(operation, plain)
            if payload.get("_portal_source") == "link":
                self._portal_link_cast_now(str(w._portal_upload_path(plain)), payload["_portal_link_cast"])
            return result
        if operation == "queue_add":
            path = w._portal_upload_path(payload)
            # Queue-only contributions do not own or mutate the receiver.
            # Accept them while cast preparation is in flight.
            source = "link" if payload.get("_portal_source") == "link" else "upload"
            if source == "link" and "placement" not in payload and str(path) not in w.queue:
                # Verified background link delivery has no client revision.
                # Resolve its relative intent on the serialized queue owner.
                payload = {**payload, "placement": "next",
                           "queue_revision": w._portal_observe_queue()}
            position, revision = self._portal_next_position(payload)
            if str(path) not in w.queue:
                w._portal_note_display_name(path, payload.get("name"))
                cast_first_paint.note(w, path, payload.get("duration"))  # #4000 ruling 3
            if position is not None and str(path) in w.queue:
                # Already queued: honour the intent by moving it after the
                # current item, server-side and revision-fenced, never a
                # client-side unfenced move (#4407).
                return self._portal_queue_action(
                    "queue_next", {**payload, "id": portal_queue_id(str(path))})
            w._portal_enqueue_contributed(str(path), w._portal_contributor(payload), source,
                                          position=position, expected_revision=revision)
            if str(path) not in w.queue:
                raise PortalRequestError(503, "The room could not accept this media. Retry shortly.")
            return "Queued next." if position is not None else "Added to the queue."
        if operation in {"queue_remove", "queue_move"} and "ids" in payload:
            return self._portal_batch_queue_action(operation, payload)
        if operation == "queue_remove":
            revision = w._portal_check_queue_revision(payload)
            index = w._portal_queue_index(payload.get("id"))
            if getattr(w, "_room_service", None) is not None:
                if w._remove_queue(index, expected_revision=revision) is False:
                    raise PortalRequestError(409, "Up Next changed; refresh before editing")
            else:
                w._remove_queue(index)
            w._portal_observe_queue()
            return "Removed from the queue."
        if operation == "queue_move" and portal_queue_http.is_neighbour_move(payload):
            return self._portal_move_beside(payload)
        if operation in {"queue_move", "queue_next"}:
            revision = w._portal_check_queue_revision(payload)
            item_id, position = payload.get("id"), payload.get("position")
            index = w._portal_queue_index(item_id)
            if operation == "queue_next":
                current = w.now_playing or getattr(w, "_local_video_path", None)
                if w.queue[index] == current:
                    raise PortalRequestError(409, "That item is already playing")
                if current in w.queue:
                    current_index = w.queue.index(current)
                    position = current_index + int(index > current_index)
                else:
                    position = 0
            if type(position) is not int or not 0 <= position < len(w.queue):
                raise PortalRequestError(400, "Queue position is outside the queue")
            selected = getattr(w, "selected_index", None)
            selected_path = w.queue[selected] if selected is not None and 0 <= selected < len(w.queue) else None
            service = getattr(w, "_room_service", None)
            if service is not None:
                result = service.command({
                    "kind": "move", "key": secrets.token_hex(8),
                    "item": w.queue[index], "index": position,
                    "base_revision": revision,
                })
                if result.get("reason") in QUEUE_NOT_SAVED:
                    raise PortalRequestError(503, QUEUE_NOT_SAVED[result["reason"]])
                if not result["ok"]:
                    code = 409 if result["reason"] == "stale_revision" else 400
                    raise PortalRequestError(code, "Up Next changed; refresh before editing")
            else:
                store_for(w).submit(secrets.token_hex(8), "move", index, position)
            w.selected_index = w.queue.index(selected_path) if selected_path in w.queue else None
            w._rebuild_queue()
            w._portal_observe_queue()
            if operation == "queue_next":
                self._portal_note_pick(self.w.queue[position])  # later picks follow it
            return "Queued next." if operation == "queue_next" else "Queue order updated."
        if operation == "queue_add_key":
            if "queue_revision" in payload:
                # HTTP clients fence the add against the revision they were shown
                # (#414); in-process callers (GTK Find, CLI helpers) already act
                # on the live queue they hold.
                w._portal_check_queue_revision(payload)
            position, revision = self._portal_next_position(payload)
            source = ""
            try:
                path = w._portal_library_path(payload.get("key"))
            except PortalRequestError:
                path = cache_first.cached_copy(getattr(w, "_mesh_library", None), payload.get("key"))
                if path is None:
                    # Carry the validated relative placement through the copy,
                    # rather than appending from the asynchronous completion.
                    return w._portal_fetch_remote(payload.get("key"), w._portal_contributor(payload),
                                                  payload.get("_portal_auth_key"),
                                                  placement="next" if position is not None else "append")
                source = cache_first.FROM_CACHE
            if position is not None and str(path) in w.queue:
                # Already queued: move it after the current item (fenced, #4407).
                return self._portal_queue_action(
                    "queue_next", {**payload, "id": portal_queue_id(str(path))})
            if position is None:
                # A plain re-add says where the title already is instead of
                # claiming a second add (#4459); one file is one row. A
                # playing title with no row is only held back for a caller
                # that asked to be warned and can therefore "add anyway".
                notice = queue_duplicate.duplicate_notice(
                    w.queue, getattr(w, "now_playing", None) or getattr(w, "_local_video_path", None),
                    str(path), portal_queue_id(str(path)))
                if notice is not None and (
                        payload.get("warn_duplicate") is True or str(path) in w.queue):
                    return notice
            # Like validated uploads, a library queue edit does not own the receiver.
            w._portal_enqueue_contributed(str(path), w._portal_contributor(payload), "library",
                                          position=position, expected_revision=revision)
            if str(path) not in w.queue:
                raise PortalRequestError(503, "The room could not accept this media. Retry shortly.")
            if position is not None:
                return f"Queued next {source}." if source else "Queued next."
            return f"Added to the queue {source}." if source else "Added to the queue."
        if operation == "play_key":
            require_cast_target(w, payload)
            # Play a library search result now (#414): enqueue the validated
            # local path, then start that exact item. Remote-only results are
            # not playable yet; they must never be reported as started.
            if "queue_revision" in payload:
                w._portal_check_queue_revision(payload)
            source = ""
            try:
                path = w._portal_library_path(payload.get("key"))
            except PortalRequestError:
                path = cache_first.cached_copy(getattr(w, "_mesh_library", None), payload.get("key"))
                if path is None:
                    early = getattr(w, "_try_cast_mesh_now", None)
                    if callable(early):
                        accepted = early(payload, w._portal_contributor(payload))
                        if accepted is not None:
                            return accepted
                    # Ineligible sources retain the verified complete-copy fallback.
                    return w._portal_fetch_remote(payload.get("key"), w._portal_contributor(payload),
                                                  payload.get("_portal_auth_key"), placement="now",
                                                  cast_target=payload.get("cast_target"))
                source = cache_first.FROM_CACHE
            if w.busy:
                raise PortalRequestError(409, "SmoothCast is finishing another command")
            w._portal_enqueue_contributed(str(path), w._portal_contributor(payload), "library")
            if str(path) not in w.queue:
                raise PortalRequestError(503, "The room could not accept this media. Retry shortly.")
            reason = w._cast_path(pathlib.Path(str(path)), 0.0)
            if reason is not None:
                raise PortalRequestError(409, reason)
            if source:
                return f"Playback requested {source}; waiting for the TV or speaker."
            return "Playback requested; waiting for the TV or speaker."
        if operation == "queue_play":
            index = w._portal_queue_index(payload.get("id"))
            # Idempotent: a double tap or an old page never restarts the current item (#324).
            if w.now_playing is not None and w.queue[index] == w.now_playing:
                return ALREADY_PLAYING
            if w.busy:
                raise PortalRequestError(409, "SmoothCast is finishing another command")
            require_cast_target(w, payload)
            item = w.queue[index]
            reason = w._cast_path(item if native_youtube.video_id(item) else pathlib.Path(item), 0.0)
            if reason is not None:
                raise PortalRequestError(409, reason)
            return "Playback requested; waiting for the TV or speaker."
        if operation in {"next", "previous"}:
            if w.busy:
                raise PortalRequestError(409, "SmoothCast is finishing another command")
            if w.now_playing is None:
                raise PortalRequestError(409, "There is nothing playing")
            # Old pages send no current_id; "" is a playing item that is not in Up Next.
            shown = payload.get("current_id")
            if shown is not None and shown != (playing_queue_id(w.queue, w.now_playing) or ""):
                return room_activity.IGNORED_PRESS
            if operation == "next":
                w.on_next()
            else:
                w.on_prev()
            return "Playback command sent; the dashboard will refresh with the TV or speaker's state."
        return None

    def _portal_move_beside(self, payload: dict) -> portal_queue_http.MoveNotice:
        """Move one item next to a neighbour, whatever else changed meanwhile (#9371)."""
        w = self.w
        neighbours = portal_queue_http.move_neighbours(payload)
        if neighbours is None:
            raise PortalRequestError(400, "Name one other queue item to move before or after")
        w._portal_observe_queue()
        item = w.queue[w._portal_queue_index(payload.get("id"))]
        paths = {portal_queue_id(path): path for path in w.queue}
        # An ID with no row stays as it is: it matches no path, so the store skips it.
        beside = [(side, paths.get(ident, ident)) for side, ident in neighbours]
        selected = getattr(w, "selected_index", None)
        selected_path = w.queue[selected] if selected is not None and 0 <= selected < len(w.queue) else None
        key = payload.get("_portal_command_key") or secrets.token_hex(8)
        service = getattr(w, "_room_service", None)
        if service is not None:
            result = service.command({"kind": "move", "key": key, "item": item, "beside": beside})
            reason = "" if result["ok"] else result["reason"]
            if reason in QUEUE_NOT_SAVED:
                raise PortalRequestError(503, QUEUE_NOT_SAVED[reason])
            if reason == "unknown_item":
                raise PortalRequestError(404, "That queue item is no longer here")
            if reason and reason != "neighbour_gone":
                raise PortalRequestError(400, "That queue item could not be moved")
        else:
            position = index_beside(w.queue, item, beside)
            reason = "neighbour_gone" if position is None else ""
            store_for(w).submit(key, "move", w.queue.index(item), -1 if position is None else position)
        if reason:
            return portal_queue_http.MoveNotice(portal_queue_http.MOVE_KEPT_PLACE, False)
        w.selected_index = w.queue.index(selected_path) if selected_path in w.queue else None
        w._rebuild_queue()
        return portal_queue_http.MoveNotice("Queue order updated.", True, w._portal_observe_queue())

    def _portal_batch_queue_action(self, operation: str, payload: dict) -> str:
        """Resolve all selected opaque IDs against one revision and commit once."""
        w = self.w
        revision = w._portal_check_queue_revision(payload)
        ids = payload["ids"]
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 1000
                or any(not isinstance(item, str) or not 1 <= len(item) <= 64 for item in ids)
                or len(set(ids)) != len(ids) or "id" in payload or "position" in payload):
            raise PortalRequestError(400, "Select between 1 and 1000 distinct queue items")
        by_id = {portal_queue_id(path): path for path in w.queue}
        if any(item not in by_id for item in ids):
            raise PortalRequestError(409, "Up Next changed; refresh before editing")
        paths = [by_id[item] for item in ids]
        active = getattr(w, "now_playing", None)
        session = getattr(w, "session", None)
        playing = getattr(session, "state", None) is not None or getattr(w, "external", False)
        # Removing only drops the item from Up Next; playback is unchanged, so
        # only a move of the playing item is refused (#2333).
        if playing and active in paths and operation != "queue_remove":
            raise PortalRequestError(409, "Deselect the currently playing item before moving")
        selected = getattr(w, "selected_index", None)
        selected_path = w.queue[selected] if selected is not None and 0 <= selected < len(w.queue) else None
        args: tuple
        if operation == "queue_move":
            direction = payload.get("direction")
            if direction not in ("earlier", "later"):
                raise PortalRequestError(400, "Queue move direction is invalid")
            kind, args = "move_many", (paths, direction)
        else:
            kind, args = "remove_many", (paths,)
        service = getattr(w, "_room_service", None)
        submit = service.submit_queue if service is not None else store_for(w).submit
        try:
            events = submit(secrets.token_hex(8), kind, *args, expected_revision=revision)
        except room_store.JournalWriteError as exc:
            raise PortalRequestError(503, QUEUE_NOT_SAVED["journal_unavailable"]) from exc
        if not events:
            if w._portal_observe_queue() != revision or operation == "queue_remove":
                raise PortalRequestError(409, "Up Next changed; refresh before editing")
            return "Selected items are already at that boundary."
        w.selected_index = w.queue.index(selected_path) if selected_path in w.queue else None
        if operation == "queue_remove":
            if active in paths and not playing:
                w.now_playing = None
            retire = getattr(w, "_retire_unqueued_preview", None)
            if callable(retire):
                retire()
        w._rebuild_queue()
        # A removal or a reorder can change which item plays next: re-warm the real successor.
        prewarm = getattr(w, "_prewarm_queue_media", None)
        if callable(prewarm):
            prewarm()
        w._portal_observe_queue()
        # Single edits on the daemon use _queue_command(), which saves the
        # checkpoint. Bulk edits bypass that wrapper but must save too.
        checkpoint = getattr(w, "on_queue_change", None)
        if callable(checkpoint) and checkpoint() is False:
            raise PortalRequestError(503, "Queue changed; recovery checkpoint could not be saved. Refresh before retrying.")
        return ("Removed selected items from Up Next." if operation == "queue_remove"
                else "Selected items moved together.")

    def _portal_check_queue_revision(self, payload: dict) -> int:
        w = self.w
        current = w._portal_observe_queue()
        expected = payload.get("queue_revision")
        if type(expected) is not int or expected != current:
            raise PortalRequestError(409, "Up Next changed; refresh before editing")
        return current

    def _portal_next_position(self, payload: dict) -> tuple[int | None, int | None]:
        """``(position, revision)`` for an "Add To Up Next" placement (#4407).

        Returns ``(None, None)`` for a plain append. A placement is refused
        against a stale revision so two guests adding at once cannot silently
        reorder a queue they did not see. The caller places the new item after
        the current one and any earlier picks still waiting there, so picks play
        in the order added (#9457); with nothing playing queued, at the front.
        """
        w = self.w
        if payload.get("placement") != "next":
            return None, None
        revision = w._portal_check_queue_revision(payload)
        current = w.now_playing or getattr(w, "_local_video_path", None)
        position = w.queue.index(current) + 1 if current is not None and current in w.queue else 0
        run = self._portal_pick_run()
        # Playback moving anywhere but into the run ends it.
        if current == run["anchor"] or current in run["picks"]:
            while position < len(w.queue) and w.queue[position] in run["picks"]:
                position += 1
        return position, revision

    RESUME_RETRY_SECONDS = 20.0
    RESUME_RETRIES = int(pending_copies.MAX_AGE_S / RESUME_RETRY_SECONDS)  # as long as an entry lasts
    COPY_RETRY_SECONDS = 5.0

    def _wait_for_peer(self, ident: str, since: float, who: tuple, placement: str,
                       reserved_path: str | None) -> None:
        """Try an interrupted copy again until the holder is back; the partial is kept (#9318)."""
        def again() -> None:
            w = self.w
            if getattr(w, "_closing", False):
                return                      # the journal resumes it after the restart
            receipts = getattr(w, "_portal_copy_receipts", {})
            waiting = receipts.pop(ident, None)
            try:
                self._portal_fetch_remote(*who, placement=placement, reserved_path=reserved_path,
                                          waiting_since=since)
            except PortalRequestError:      # not listed yet
                if time.monotonic() - since < pending_copies.MAX_AGE_S:
                    if waiting is not None:
                        receipts[ident] = waiting
                    self._wait_for_peer(ident, since, who, placement, reserved_path)

        timer = threading.Timer(self.COPY_RETRY_SECONDS, again)
        timer.daemon = True
        timer.start()

    def resume_pending_copies(self, *, attempt: int = 0, schedule=None) -> int:
        """Restart the copies an update interrupted; their rows rejoin the queue when ready (#7903).

        A peer that is not discovered yet is retried until its entry expires (#7911, #10748).
        """
        w = self.w
        mesh = getattr(w, "_mesh_library", None)
        started, waiting = 0, False
        for row in pending_copies.load(getattr(mesh, "cache_dir", None)):
            if row["key"] in getattr(self, "_resumed", ()):
                continue
            placement = row["placement"]
            if placement == "now":
                # A recovered copy can finish after playback has started, even
                # if the room was idle at attach. Never replay an old Cast Now.
                placement = "next"
            try:
                self._portal_fetch_remote(row["key"], row["contributor"], None, placement=placement)
                self.__dict__.setdefault("_resumed", set()).add(row["key"])
                started += 1
            except PortalRequestError:
                waiting = True  # peer asleep or not discovered yet: try again shortly
        if waiting and attempt < self.RESUME_RETRIES and not getattr(w, "_closing", False):
            import threading
            timer = (schedule or (lambda fn: threading.Timer(self.RESUME_RETRY_SECONDS, fn)))(
                lambda: self.resume_pending_copies(attempt=attempt + 1, schedule=schedule))
            if timer is not None and hasattr(timer, "start"):
                timer.daemon = True
                timer.start()
        return started

    @classmethod
    def install(cls, window) -> "PortalQueueController":
        """Bind every queue method onto ``window`` and return the controller."""
        def submit(*args, **kwargs):
            from ui_async import Async
            return Async.run(*args, **kwargs)

        controller = cls(window, metadata_submit=submit)
        window._portal_queue_controller = controller
        for name in PORTAL_QUEUE_METHODS:
            setattr(window, name, getattr(controller, name))
        return controller


PORTAL_QUEUE_METHODS = ('_portal_queue_announce', '_portal_queue_unannounce', '_portal_queue_rows', '_portal_observe_queue', '_portal_prune_queue_provenance', '_portal_contributor', '_portal_note_display_name', '_portal_record_contribution', '_portal_invalidate_queue_status', '_portal_enqueue_contributed', '_portal_queue_status', '_portal_upload_path', '_portal_library_path', '_portal_run_async', '_portal_copy_status', '_portal_fetch_remote', '_portal_queue_index', '_portal_media_info', '_portal_queue_action', '_portal_check_queue_revision')


class PortalQueueMixin:
    """Headless-host adapter (tests, tools): delegates to ``PortalQueueController``.

    ``MainWindow`` no longer inherits this; it calls ``PortalQueueController.install``.
    """


def _delegate(name: str):
    def method(self, *args, **kwargs):
        return getattr(PortalQueueController(self), name)(*args, **kwargs)
    method.__name__ = name
    return method


for _name in PORTAL_QUEUE_METHODS:
    setattr(PortalQueueMixin, _name, _delegate(_name))
