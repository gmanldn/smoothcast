"""Production catalogue pool must admit the entire bounded fan-out (Refs #7991)."""
from threading import Barrier

import link_acquisition as links
import magnet_sources
import task_runtime
from torznab_search import ReviewedResult


def test_all_first_pass_sources_enter_real_runtime_together(monkeypatch):
    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    policy = dict(magnet_sources.DEFAULT_POLICY)
    monkeypatch.setattr(magnet_sources.Policy, "read", lambda self: policy)
    ready = Barrier(4, timeout=3)
    seen = set()
    endpoints = ("enrolled fixture",)

    class Registry:
        def active(self):
            return endpoints

    def adapter(name, number):
        def search(*args):
            ready.wait()
            return [{"id": f"{number:040x}", "title": "Sintel", "provider": name}]
        return search

    def indexers(*args):
        ready.wait()
        return ReviewedResult(({"id": "4".zfill(40), "title": "Sintel",
                                "provider": "archive"},), True, True)

    monkeypatch.setattr(links, "_webtorrent_results", adapter("webtorrent", 1))
    monkeypatch.setattr(links, "_archive_search_results", adapter("archive", 2))
    monkeypatch.setattr(links, "_archive_texts_search_results", adapter("archive_texts", 3))
    monkeypatch.setattr(links.torznab_search, "search_enrolled_catalogues", indexers)
    try:
        result = links._archive_search_command(
            "fixture", "fixture", "Sintel", lambda: False, policy=policy,
            indexer_registry=Registry(),
            on_source=lambda source, rows: seen.add(source))
        assert len(result) == 4
        assert result.indexer_coverage == "complete"
        assert not result.unavailable_sources
        assert seen == {"webtorrent", "archive", "archive_texts", "torznab"}
    finally:
        runtime.shutdown(budget=5)
