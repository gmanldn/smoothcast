"""#9363 Find "More YouTube results": bounded later pages, mesh compatible."""
from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

import link_acquisition as acquisition
import mesh_acquisition_app as app
import mesh_acquisition_bridge as bridge_mod
import youtube_order
from test_mesh_acquisition_app import VIDEO, WORKER, make


def _walking_provider(monkeypatch, ranking):
    """A provider whose worker prints ``ranking(depth)``: (rank numbers, live numbers)."""
    provider = acquisition.CommandProvider(("youtube",))
    provider.launcher = "/trusted/sandbox"
    provider.tools["youtube"] = "/trusted/yt-dlp"
    monkeypatch.setattr(provider, "_search_verified", lambda *_a, **_k: True)
    commands = []

    def launch(command, stdout=None, **kwargs):
        commands.append(command[-1])
        assert "--playlist-items" not in command
        depth = int(command[-1].split(":")[0].removeprefix("ytsearch"))
        stdout.write(_walk(*ranking(depth)))
        return NS(poll=lambda: 0, returncode=0)

    monkeypatch.setattr(acquisition.subprocess, "Popen", launch)

    def page(offset, query="song"):
        rows = provider.search_youtube(query, lambda: False, offset=offset)
        return [int(row["id"][5:]) for row in rows], rows.more

    return page, commands


def _walk(numbers, live=()) -> bytes:
    """Flat rows in this order, those in ``live`` streaming now."""
    return b"\n".join(json.dumps({"id": f"video{n:06d}", "title": f"Video {n}",
                                  "live_status": "is_live" if n in live else None}).encode()
                      for n in numbers)


def test_later_page_walks_deeper_and_emits_only_its_own_rows(monkeypatch):
    page, commands = _walking_provider(monkeypatch, lambda depth: (range(1, depth + 1), ()))
    assert page(0) == (list(range(1, 11)), True)
    assert page(20) == (list(range(21, 31)), True)
    assert page(30) == (list(range(31, 41)), True)
    assert commands == ["ytsearch30:song", "ytsearch60:song"]


def test_a_reranked_deeper_search_neither_repeats_nor_skips_rows(monkeypatch):
    def ranking(depth):  # every deeper search promotes newcomers above rows already shown
        head = list(range(1, depth + 1))
        return (head if depth == 30 else head[30:] + head[:30]), ()

    page, commands = _walking_provider(monkeypatch, ranking)
    served = [page(offset)[0] for offset in range(0, 100, 10)]
    assert served[:3] == [list(range(1, 11)), list(range(11, 21)), list(range(21, 31))]
    assert sum(served, []) and sorted(sum(served, [])) == list(range(1, 101))
    assert len(commands) < 6 and commands[0] == "ytsearch30:song"
    assert page(10)[0] == served[1] and page(0)[0] == served[0]  # a retry or second guest
    assert len(commands) < 6
    assert page(90)[1] is True  # the old 100-row stop is gone


def test_filtered_rows_are_made_up_from_later_ranks_without_repeats_or_gaps(monkeypatch):
    page, _ = _walking_provider(monkeypatch, lambda depth: (range(1, depth + 1), range(1, 11)))
    assert page(0) == (list(range(11, 21)), True)
    assert page(10) == (list(range(21, 31)), True)


def test_batches_that_are_all_live_say_more_until_videos_appear(monkeypatch):
    page, _ = _walking_provider(monkeypatch, lambda depth: (range(1, depth + 1), range(1, 51)))
    assert [page(offset) for offset in (0, 10)] == [([], True)] * 2
    later = [page(offset)[0] for offset in (20, 30, 40)]
    assert sum(later, [])[:10] == list(range(51, 61))


def test_more_stops_at_the_end_of_youtubes_ranking_and_at_the_depth_cap(monkeypatch):
    page, commands = _walking_provider(
        monkeypatch, lambda depth: (range(1, 13), ()))
    assert page(0) == (list(range(1, 11)), True)
    assert page(10) == ([11, 12], False)
    assert commands == ["ytsearch30:song"]
    short, _ = _walking_provider(monkeypatch, lambda depth: (range(1, 11), range(1, 8)))
    assert short(0) == ([8, 9, 10], False)
    empty, _ = _walking_provider(monkeypatch, lambda depth: (range(1, 11), range(1, 11)))
    assert empty(0) == ([], False)
    deep, asked = _walking_provider(monkeypatch, lambda depth: (range(1, depth + 1), ()))
    last = acquisition.SEARCH_MAX_OFFSET
    assert deep(last) == (list(range(last + 1, acquisition.SEARCH_MAX_ROWS + 1)), False)
    assert asked == [f"ytsearch{acquisition.SEARCH_MAX_ROWS}:song"]


@pytest.mark.parametrize("source", [429, 10_000])
def test_paging_runs_to_the_source_end_or_the_safety_bound_in_few_walks(monkeypatch, source):
    page, commands = _walking_provider(
        monkeypatch, lambda depth: (range(1, min(depth, source) + 1), ()))
    served, offset, more = [], 0, True
    while more:
        rows, more = page(offset)
        served += rows
        offset += acquisition.SEARCH_LIMIT
    assert served == list(range(1, min(source, acquisition.SEARCH_MAX_ROWS) + 1))
    assert commands == [f"ytsearch{depth}:song" for depth in (30, 60, 120, 240, 480, 600)
                        if depth <= (480 if source == 429 else 600)]


def test_a_deep_walk_gets_the_output_and_time_it_needs(monkeypatch):
    rows = acquisition.SEARCH_MAX_ROWS
    padded = b"\n".join(json.dumps({"id": f"video{n:06d}", "title": f"Video {n}", "x": "y" * 2000}).encode()
                        for n in range(rows))
    assert len(padded) > acquisition.SEARCH_OUTPUT_LIMIT

    def launch(command, stdout=None, **kwargs):
        stdout.write(padded)
        return NS(poll=lambda: 0, returncode=0)

    monkeypatch.setattr(acquisition.subprocess, "Popen", launch)
    found = acquisition._youtube_search_command("/s", "/y", "song", lambda: False, depth=rows)
    assert len(found) == rows == found.ranked
    assert acquisition.search_seconds(100) == acquisition.SEARCH_SECONDS
    assert acquisition.page_seconds(10) == acquisition.search_seconds(rows) >= 60


def test_the_page_stops_offering_more_at_the_same_bound_as_the_host():
    import portal_page_js
    from pathlib import Path
    script = Path(portal_page_js.__file__).read_text(encoding="utf-8")
    assert f"page.offset<={acquisition.SEARCH_MAX_OFFSET};" in script
    assert f"page.offset>{acquisition.SEARCH_MAX_OFFSET}?" in script


def test_unshown_rows_are_ordered_against_the_whole_walk_and_shown_rows_stay():
    def row(n, title, channel="Fan"):
        return {"id": f"video{n:06d}", "title": title, "channel": channel, "duration": 200}

    walk = acquisition.SearchWalk("band song")
    first = [row(n, f"Band song take {n}") for n in range(9)] + [row(9, "Band - Song", "Band - Topic")]
    walk.add(first, 10, 10)
    shown = walk.page(0)
    assert shown[0]["id"] == "video000009"
    walk.add(first + [row(10, "Band - Song", "someone"), row(11, "Band song demo")], 30, 12)
    later = walk.page(10)
    assert [item["id"] for item in later] == ["video000011", "video000010"]  # the repeat sinks
    assert youtube_order.ranked("band song", later) == later  # the portal's per-page pass agrees
    assert walk.page(0) == shown


@pytest.mark.parametrize("offset", [-10, 5, acquisition.SEARCH_MAX_OFFSET + 10, "10", True, 10.0])
def test_offsets_outside_whole_bounded_pages_never_reach_the_worker(monkeypatch, offset):
    provider = acquisition.CommandProvider(("youtube",))
    monkeypatch.setattr(acquisition, "_youtube_search_command",
                        lambda *_a, **_k: pytest.fail("invalid page reached worker"))
    with pytest.raises(acquisition.LinkError) as exc:
        provider.search_youtube("song", lambda: False, offset=offset)
    assert exc.value.status == 400


@pytest.mark.parametrize("reply", ["ready", "invalid"])
def test_mesh_search_carries_the_page_and_names_an_older_worker(tmp_path, reply):
    remote, _, _, srv = make(tmp_path, caps=("acquire-youtube-local", bridge_mod.SEARCH_HINT))
    sent = []
    try:
        composite = app.CompositeProvider(NS(capabilities=lambda: {"youtube": False}), remote)

        def send(node, message):
            sent.append(message)
            assert node == WORKER
            return ({"ok": True, "verdict": "ready", "results": [], "more": True}
                    if reply == "ready" else {"ok": False, "verdict": "invalid"})

        remote.bridge.send = send
        if reply == "ready":
            found = composite.search_youtube("music", lambda: False, offset=10)
            assert found == [] and found.more
        else:
            with pytest.raises(acquisition.LinkError, match="cannot fetch more results"):
                composite.search_youtube("music", lambda: False, offset=10)
        assert sent[0]["offset"] == 10
    finally:
        srv.close()


def test_mesh_worker_passes_a_valid_page_to_its_search():
    from test_mesh_acquisition_bridge import URL, WORK, pair

    p = pair()
    asked = []
    found = acquisition.SearchRows([{"id": URL, "title": "music"}])
    found.more = True
    p.wb.search_provider = NS(
        capabilities=lambda: {"youtube": True},
        search_youtube=lambda q, cancelled, offset=0: asked.append(offset) or found)
    peer = p.wb.members()[0]
    p.hb.record(WORK).capabilities = (bridge_mod.HINT, bridge_mod.SEARCH_HINT)
    bad = {"t": "search_start", "id": "1" * 32, "q": "music", "offset": 7}
    assert p.wb._search_answer(peer, bad)["verdict"] == "invalid"
    assert p.wb._search_answer(peer, {**bad, "offset": 20})["verdict"] == "pending"
    assert p.wb._search_job["done"].wait(2)
    assert asked == [20] and p.wb._search_job["reply"]["more"] is True


def test_order_is_words_matched_then_official_then_youtubes_rank_with_derived_last():
    import youtube_order

    def row(name, title, channel="", duration=200):
        return {"id": name, "title": title, "channel": channel, "duration": duration}

    page = [row("react", "Blue Monday REACTION"), row("partial", "Monday mix"),
            row("short", "Blue Monday", duration=30), row("plain", "Blue Monday live"),
            row("again", "Blue Monday live (HD)"), row("topic", "Blue Monday", "New Order - Topic"),
            row("video", "New Order - Blue Monday (Official Video)", "New Order")]
    assert [item["id"] for item in youtube_order.ranked("blue monday", page)] == [
        "topic", "video", "plain", "react", "short", "again", "partial"]
    # Asking for the derived kind keeps it in place; no rows are added or lost.
    assert youtube_order.ranked("blue monday reaction", page)[0]["id"] == "react"
    assert len(youtube_order.ranked("", page)) == len(page)


def test_thumbnails_are_same_origin_receipts_fetched_without_the_title_switch(monkeypatch):
    import portal_cover_external
    import portal_find_watch

    fetched, sent = [], []
    provider = NS(launcher="/sandbox", archive_curl="/curl")
    server = NS(link_readiness_provider=provider, session_key_active=lambda _owner: True)
    payload = {"results": [{"id": VIDEO, "title": "Music"}]}
    portal_find_watch.decorate(server, "ann", "search_youtube", payload)
    thumb = payload["results"][0]["thumb"]
    assert thumb.startswith(portal_find_watch.ART_PATH) and "ytimg" not in thumb
    monkeypatch.setattr(portal_cover_external, "fetch_external",
                        lambda cover, *_a: fetched.append(cover.url) or NS(data=b"x", mime="image/jpeg"))
    handler = NS(server=server, _send=lambda status, *_a, **_k: sent.append(status),
                 _error=lambda status, *_a: sent.append(status))
    token = thumb.removeprefix(portal_find_watch.ART_PATH)
    portal_find_watch.send_art(handler, "ann", token)
    portal_find_watch.send_art(handler, "someone-else", token)
    assert fetched == [f"https://i.ytimg.com/vi/{VIDEO}/hqdefault.jpg"] and sent == [200, 404]
