"""#9363 Find "More YouTube results": bounded later pages, mesh compatible."""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

import link_acquisition as acquisition
import mesh_acquisition_app as app
import mesh_acquisition_bridge as bridge_mod
from test_mesh_acquisition_app import VIDEO, WORKER, make


def test_later_page_walks_deeper_and_emits_only_its_own_rows(monkeypatch):
    provider = acquisition.CommandProvider(("youtube",))
    provider.launcher = "/trusted/sandbox"
    provider.tools["youtube"] = "/trusted/yt-dlp"
    monkeypatch.setattr(provider, "_search_verified", lambda *_a, **_k: True)
    commands = []

    def launch(command, **kwargs):
        commands.append(command)
        return NS(poll=lambda: 0, returncode=0)

    monkeypatch.setattr(acquisition.subprocess, "Popen", launch)
    provider.search_youtube("song", lambda: False)
    provider.search_youtube("song", lambda: False, offset=20)
    assert "--playlist-items" not in commands[0] and commands[0][-1] == "ytsearch10:song"
    assert commands[1][commands[1].index("--playlist-items") + 1] == "21:30"
    assert commands[1][-2:] == ["--", "ytsearch30:song"]


@pytest.mark.parametrize("offset", [-10, 5, 100, "10", True, 10.0])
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
            return ({"ok": True, "verdict": "ready", "results": [{"id": VIDEO, "title": "Music"}]}
                    if reply == "ready" else {"ok": False, "verdict": "invalid"})

        remote.bridge.send = send
        if reply == "ready":
            assert composite.search_youtube("music", lambda: False, offset=10)[0]["id"] == VIDEO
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
    p.wb.search_provider = NS(
        capabilities=lambda: {"youtube": True},
        search_youtube=lambda q, cancelled, offset=0: asked.append(offset) or [{"id": URL, "title": q}])
    peer = p.wb.members()[0]
    p.hb.record(WORK).capabilities = (bridge_mod.HINT, bridge_mod.SEARCH_HINT)
    bad = {"t": "search_start", "id": "1" * 32, "q": "music", "offset": 7}
    assert p.wb._search_answer(peer, bad)["verdict"] == "invalid"
    assert p.wb._search_answer(peer, {**bad, "offset": 20})["verdict"] == "pending"
    assert p.wb._search_job["done"].wait(2)
    assert asked == [20]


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
