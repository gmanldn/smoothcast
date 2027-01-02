"""Owned-media catalogue enrichment and artwork policy for the headless portal."""
from __future__ import annotations

import portal_cover


class HeadlessMetadataMixin:
    """Reuse the canonical metadata and artwork authorities without playback control."""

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

    def _publish_lookup_reasons(self, doc, item, cover, external, art):
        """Say why details or artwork are absent, for a title the catalogues could have answered."""
        import lookup_reason
        from external_identity import external_title_query
        from settings import ExternalLookupSettings

        off = not ExternalLookupSettings.from_config(self.cfg).title
        ended, artwork = art.missing() if art is not None and cover is not None else (cover is None, None)
        details = searchable = None
        if isinstance(external, dict):
            details, searchable = external.get("details_reason"), external.get("catalogue_identity")
        elif isinstance(cover, portal_cover.Cover) and not cover.audio:
            name = getattr(self, "_portal_queue_display_names", {}).get(item) or cover.path.name
            searchable = cover.query or external_title_query({"title": name})
            observer = getattr(self, "_owned_metadata_observer", None)
            if off and searchable:
                details = lookup_reason.LOOKUP_OFF
            elif observer is not None and not doc.get("rich_metadata"):
                details = observer.absent_reason()
        if off and searchable:
            artwork = lookup_reason.LOOKUP_OFF
        lookup_reason.publish(doc, details=details, artwork=artwork if ended else None)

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
        from portal_catalogue_art import resolve_with_knowledge
        from settings import ExternalLookupSettings

        def stopped():
            return self._closing or cancelled()

        def catalogue(c, stale):
            def revoked():
                return stopped() or stale() or not ExternalLookupSettings.from_config(self.cfg).title
            knowledge = getattr(getattr(self.owner, "external", None), "duration_cache", None)
            return resolve_with_knowledge(c.query, getattr(server, "link_readiness_provider", None),
                                          revoked, knowledge)

        return self._prepared_covers.resolve(
            cover, cancelled=stopped, catalogue_art=catalogue,
            peer_art=lambda c: peer_artwork(getattr(server, "library_browser", None), c, stopped))
