"""Preview, cover art, Up Next crawl and external-media status for the headless portal host (#3254, #3920, #423).

Split from ``headless_portal`` as a mixin; same methods, same ``self`` contract.
"""
from __future__ import annotations

import math
import os

import cast_first_paint
import error_log
import headless_discovery
import portal_cover
import task_runtime
import native_youtube
from web_scrub_preview import Source
from queue_metadata import portal_queue_id


class HeadlessPreviewMixin:
    """Preview and cover publication plus external-receiver observation."""

    def _preview_submit(self, work, lane="media") -> None:
        runtime = task_runtime.shared()
        if self._preview_scope is None:
            self._preview_scope = runtime.scope()
        if runtime.submit(lane, self._preview_scope, lambda _scope: work()) is None:
            raise RuntimeError("preview worker unavailable")

    def _cover_submit(self, work) -> None:
        # CoverBridge owns admission failure handling; do not strand a pending token.
        self._preview_submit(work, "disk")

    def _publish_preview(self, doc: dict, item: str | None) -> None:
        """Wire the existing opaque-token bridges to the actual headless LOAD."""
        server = getattr(self._portal, "server", None)
        if server is None:
            return
        published = self.owner.preview_media(item) if item and not self._closing else None
        source = cover = None
        if published is not None:
            generation, info = published
            from video_settings import VideoSettings
            name = getattr(self, "_portal_queue_display_names", {}).get(item)
            cover = self._owned_cover(info.path, name, info.is_audio_only,
                                      VideoSettings.from_config(self.cfg).show_cover_art)
            duration = doc["duration"]
            if (info.has_video and type(duration) in (int, float) and math.isfinite(duration)
                    and duration > 0 and type(info.video_stream_index) is int
                    and info.video_stream_index >= 0):
                crawler = self._queue_crawler
                source = Source(generation, info.path, duration, info.video_stream_index,
                                key=crawler.known_key(str(info.path)) if crawler else None)
        if published is None and doc.get("starting") and not getattr(self, "_closing", False):
            cover = self._starting_cover(item)
        native_art = None
        metadata = getattr(self, "_youtube_metadata", None)
        video = native_youtube.video_id(item)
        if video is not None and metadata is not None and not self._closing:
            token = metadata.view(item).get("thumbnail")
            if token:
                native_art = (portal_queue_id(item), token)
                cover = portal_cover.ExternalCover(
                    f"https://i.ytimg.com/vi/{video}/hqdefault.jpg", doc["title"], None, token)
        external = doc.get("external")
        provider = getattr(server, "link_readiness_provider", None)
        if cover is None and isinstance(external, dict) and not self._closing:
            url = portal_cover.canonical_external_art(external.get("artwork"))
            from playback_state import external_title_query
            from settings import ExternalLookupSettings

            policy = ExternalLookupSettings.from_config(self.cfg)
            title = external.get("title") or "External stream"
            query = (external["catalogue_identity"] if "catalogue_identity" in external
                     else external_title_query({"title": title})) if policy.title else None
            # YouTube thumbnails have their own consent gate; never search a film
            # catalogue using the title of an identified public video.
            acquisition = external.get("acquisition") or {}
            is_video = bool((url and url.startswith("https://i.ytimg.com/"))
                            or acquisition.get("youtube_id"))
            if is_video:
                query = None
            if not (policy.video if is_video else policy.title):
                url = None
            if query and query[0] not in {"film", "episode", "programme", "music"}:
                query = None  # resolver independently qualifies bare-title candidates
            # Catalogue resolution has a private cache and its own pinned transport.
            # Direct receiver artwork still requires an isolated provider.
            if provider is None:
                url = None
            if url or query:
                display, year = portal_cover.parse_title(title)
                if query and query[0] == "film":
                    year = query[2]
                cover = portal_cover.ExternalCover(url or "", display, year,
                                                  external.get("receiver") or "", query)
        preview = getattr(server, "preview_bridge", None)
        art = getattr(server, "cover_bridge", None)
        if preview is not None:
            doc["preview_id"] = preview.publish(source, allow_decode=bool(
                doc["can_seek"] and not doc["busy"] and doc["state"] in {"PLAYING", "PAUSED"}))
            doc["can_preview"] = doc["preview_id"] is not None
        if art is not None:
            if native_art is not None:
                # The queue worker already verified and cached these exact bytes.
                doc["cover_id"] = art.publish(
                    cover, resolve=lambda _c, cancelled: None if cancelled() else metadata.image(*native_art))
            elif isinstance(cover, portal_cover.ExternalCover):
                doc["cover_id"] = art.publish(
                    cover, start=lambda work: self._preview_submit(work, "network"),
                    retry_after=60.0,
                    resolve=lambda c, cancelled: self._resolve_external_cover(
                        c, provider, lambda: self._closing or cancelled()))
            elif isinstance(cover, portal_cover.Cover) and cover.query:
                doc["cover_id"] = art.publish(
                    cover, start=lambda work: self._preview_submit(work, "network"),
                    retry_after=60.0,
                    resolve=lambda c, cancelled: self._resolve_owned_cover(c, server, cancelled))
            else:
                doc["cover_id"] = art.publish(cover)
            doc["cover_title"] = cover.title if cover else None
            doc["cover_year"] = cover.year if cover else None
        self._publish_owned_metadata(doc, item, published, cover, provider)

    def _publish_owned_metadata(self, doc, item, published, cover, provider):
        """Use the external catalogue/cache authority without importing its clock."""
        observer = getattr(self, "_owned_metadata_observer", None)
        knowledge = getattr(getattr(self.owner, "external", None), "duration_cache", None)
        cache_path = getattr(knowledge, "path", None)
        if (self._closing or published is None or not isinstance(cover, portal_cover.Cover)
                or not cover.query or cache_path is None):
            if observer is not None:
                observer.reset()
            return
        if (observer is None or observer.provider is not provider
                or observer.metadata_cache.path != cache_path):
            from external_duration_observation import Observation
            from external_metadata_cache import MetadataCache

            if observer is not None:
                observer.reset()
            observer = self._owned_metadata_observer = Observation(
                provider, lambda work: self._preview_submit(work, "network"),
                metadata_cache=MetadataCache(cache_path))
        generation, info = published
        name = getattr(self, "_portal_queue_display_names", {}).get(item) or info.path.name
        # The item/session tuple is an internal generation fence only. The
        # provider receives the independently parsed, safe catalogue query.
        result, epoch = observer.observe(
            {"title": name, "media_session_id": (item, generation)}, "owned",
            enabled=False, title_enabled=True)
        if result is None or result.generation != epoch or not result.rich_metadata:
            return
        rich = result.rich_metadata
        doc["rich_metadata"] = {key: rich[key] for key in
                                ("kind", "year", "description", "genres", "season", "episode",
                                 "identity_id", "provenance", "confidence") if key in rich}
        if not doc.get("cover_year") and rich.get("year"):
            doc["cover_year"] = rich["year"]
        details = [doc.get("media_details")]
        if rich.get("genres"):
            details.append("Genres: " + ", ".join(rich["genres"]))
        if rich.get("description"):
            details.append(rich["description"][:240])
        doc["media_details"] = " · ".join(part for part in details if part)[:480]
        links = []
        if rich.get("imdb_id"):
            links.append({"label": "IMDb", "href": f"https://www.imdb.com/title/{rich['imdb_id']}/"})
        if rich.get("provider_id") and rich.get("provider") == "Apple" and rich.get("kind") == "film":
            links.append({"label": "Apple", "href": f"https://itunes.apple.com/movie/id{rich['provider_id']}"})
        if rich.get("provider_id") and rich.get("provider") == "TVmaze":
            links.append({"label": "TVmaze", "href": f"https://www.tvmaze.com/shows/{rich['provider_id']}"})
        doc["industry_links"] = links

    @staticmethod
    def _resolve_external_cover(cover, provider, cancelled):
        if cover.url:
            art = portal_cover.fetch_external(cover, provider, cancelled)
            if art is not None or cancelled():
                return art
        if cover.query and not cancelled():
            from portal_catalogue_art import resolve
            return resolve(cover.query, provider, cancelled)
        return None

    def _owned_cover(self, path, name, audio, embedded):
        from external_identity import external_title_query
        from settings import ExternalLookupSettings

        original = name or path.name
        title, year = portal_cover.parse_title(original)
        query = None
        if (not audio and self._prepared_covers is not None
                and ExternalLookupSettings.from_config(self.cfg).title):
            candidate = external_title_query({"title": original})
            # A bare title is only a candidate; the catalogue resolver must
            # independently qualify a unique work before returning artwork.
            if candidate and candidate[0] in {"film", "episode", "programme"}:
                query = candidate
        return portal_cover.Cover(path, title, year, audio, embedded, query)

    def _resolve_owned_cover(self, cover, server, cancelled):
        from mesh_prepared_art import peer_artwork
        from portal_catalogue_art import resolve
        from settings import ExternalLookupSettings

        def stopped():
            return self._closing or cancelled()

        def catalogue(c, stale):
            def revoked():
                return stopped() or stale() or not ExternalLookupSettings.from_config(self.cfg).title
            return resolve(c.query, getattr(server, "link_readiness_provider", None), revoked)

        return self._prepared_covers.resolve(
            cover, cancelled=stopped, catalogue_art=catalogue,
            peer_art=lambda c: peer_artwork(getattr(server, "library_browser", None), c, stopped))

    def _starting_cover(self, item: str | None):
        """The artwork we already know while our LOAD prepares (#4000 ruling 1).

        Built exactly as the loaded cover is, so the bridge keeps one lookup and one
        token across the LOAD; a growing partial upload is never looked up.
        """
        path = cast_first_paint.starting_cover_path(item)
        if path is None:
            return None
        from video_settings import VideoSettings
        import portal_uploads
        name = getattr(self, "_portal_queue_display_names", {}).get(item)
        crawler = self._queue_crawler
        summary = crawler.summary(str(path)) if crawler is not None else None
        audio = (summary.video_stream is None if summary is not None
                 else path.suffix.lower() in portal_uploads.AUDIO_SUFFIXES)
        return self._owned_cover(path, name, audio,
                                 VideoSettings.from_config(getattr(self, "cfg", {})).show_cover_art)

    def _external_status(self, active: bool) -> dict | None:
        """The bound receiver's external media, or with none bound, a discovered one's."""
        if active or self.owner.loading():
            return None
        port = self.owner.bound_port()
        if port is not None and not self.owner.external.active(getattr(port, "name", None)):
            return None
        return self.owner.external.snapshot()

    def _observer_port(self, kind: str, device: object) -> object:
        """A passive observer for a discovered receiver (never launches an app or STOPs)."""
        if kind == "cast":
            import cast_receiver_port
            return cast_receiver_port.CastReceiverPort(
                headless_discovery.cast_address(device.host, device.port), cfg=self.cfg)
        import dlna_receiver_port
        return dlna_receiver_port.DlnaReceiverPort(device, cfg=self.cfg)

    # -- Up Next crawl (#423, #2071): probe + scrub stills for queued items ------
    _queue_crawler = None
    _crawl_last: tuple | None = None

    def enable_queue_crawl(self, crawler=None) -> None:
        """Start crawling queued media in the background (production wiring only)."""
        import queue_crawl
        self._queue_crawler = crawler or queue_crawl.QueueCrawler(
            queue_crawl.thread_submit,
            busy=lambda: self._closing or bool(self.owner.loading()),
            on_change=self._publish_portal_status,
            prepare=self._prepare_queue_cover)
        self._crawl_last = None
        self._crawl_sync()

    def _prepare_queue_cover(self, path, summary, cancelled) -> None:
        """Reuse the Live cover resolver on the existing low-priority crawl worker."""
        cache = getattr(self, "_prepared_covers", None)
        if cache is None or cancelled() or self._closing:
            return
        from pathlib import Path
        from video_settings import VideoSettings

        source = Path(path)
        title, year = portal_cover.parse_title(source.name)
        cover = portal_cover.Cover(source, title, year, summary.video_stream is None,
                                   VideoSettings.from_config(self.cfg).show_cover_art)
        cache.resolve(cover, cancelled=lambda: cancelled() or self._closing)

    def enable_queue_crawl_from_env(self) -> None:
        """Tests never crawl real media unless asked; SMOOTHCAST_QUEUE_CRAWL=0 opts out."""
        flag = os.environ.get("SMOOTHCAST_QUEUE_CRAWL")
        if flag == "1" or (flag != "0" and os.environ.get("SMOOTHCAST_TEST_CONTEXT") != "1"):
            self.enable_queue_crawl()

    def _still_lookup(self, key: str, position: float):
        """Scrub still from the crawl index, or None (used by the preview bridge)."""
        crawler = self._queue_crawler
        return crawler.stills.lookup(key, position) if crawler is not None else None

    def close_queue_crawl(self) -> None:
        if self._queue_crawler is not None:
            self._queue_crawler.close()

    def _crawl_sync(self) -> None:
        """Reconcile the crawl with the queue; only when the queue or playing item changed."""
        crawler = self._queue_crawler
        if crawler is None or self._closing:
            return
        try:
            seen = (tuple(item for item in self.queue if native_youtube.video_id(item) is None),
                    None if native_youtube.video_id(self.now_playing) else self.now_playing)
            if seen != self._crawl_last:
                self._crawl_last = seen
                crawler.sync(*seen)
        except Exception:  # noqa: BLE001 - a crawl problem must never break status publishing
            error_log.log_throttled("queue-crawl-sync",
                                    error_log.site_tag("queue_crawl_sync") + "Up Next crawl sync failed",
                                    code="runtime.background_job_failed")
