"""Picks queued "next" play in the order they were added (#9457)."""
from __future__ import annotations

from types import SimpleNamespace

import headless_owner
import headless_portal
import native_youtube
from queue_metadata import portal_queue_id
from test_portal_queue import _next_host, _uploaded
from test_ring1_native_youtube import NativeReceiver

ONE, TWO = "/private/one.mkv", "/private/two.mkv"


def _pick(host, path):
    assert host._portal_queue_action("queue_add", {
        "path": str(path), "placement": "next",
        "queue_revision": host._portal_observe_queue(),
    }) == "Queued next."
    return str(path.resolve())


def _uploads(tmp_path, letters="abcd"):
    return [_uploaded(tmp_path / "uploads", letter * 32) for letter in letters]


def test_picks_play_in_the_order_added(tmp_path):
    host = _next_host(tmp_path)
    picked = [_pick(host, path) for path in _uploads(tmp_path, "abc")]
    assert host.queue == [ONE, *picked, TWO]


def test_links_without_a_placement_play_in_the_order_added(tmp_path):
    host = _next_host(tmp_path)
    paths = _uploads(tmp_path, "abc")
    for path in paths:
        host._portal_queue_action("queue_add", {"path": str(path), "_portal_source": "link"})
    assert host.queue == [ONE, *(str(path.resolve()) for path in paths), TWO]


def test_picks_stay_in_order_when_nothing_playing_is_queued(tmp_path):
    host = _next_host(tmp_path)
    host.now_playing = "/private/unlisted.mkv"
    picked = [_pick(host, path) for path in _uploads(tmp_path, "abc")]
    assert host.queue == [*picked, ONE, TWO]


def test_order_holds_after_playback_reaches_the_first_pick(tmp_path):
    host = _next_host(tmp_path)
    a, b, c, d = _uploads(tmp_path)
    picked = [_pick(host, path) for path in (a, b, c)]
    host.now_playing = picked[0]
    picked.append(_pick(host, d))
    assert host.queue == [ONE, *picked, TWO]


def test_a_removed_pick_leaves_the_rest_in_order(tmp_path):
    host = _next_host(tmp_path)
    a, b, c, d = _uploads(tmp_path)
    first, second, third = [_pick(host, path) for path in (a, b, c)]
    host._remove_queue(host.queue.index(second))
    fourth = _pick(host, d)
    assert host.queue == [ONE, first, third, fourth, TWO]


def test_playing_past_the_picks_starts_a_new_run(tmp_path):
    host = _next_host(tmp_path)
    a, b = _uploads(tmp_path, "ab")
    first = _pick(host, a)
    host.now_playing = TWO
    second = _pick(host, b)
    assert host.queue == [ONE, first, TWO, second]


def test_a_later_pick_does_not_jump_ahead_of_play_next(tmp_path):
    host = _next_host(tmp_path)
    a, b = _uploads(tmp_path, "ab")
    first = _pick(host, a)
    host._portal_queue_action("queue_next", {
        "id": portal_queue_id(TWO),
        "queue_revision": host._portal_observe_queue()})
    second = _pick(host, b)
    assert host.queue == [ONE, TWO, first, second]


def test_youtube_picks_play_in_the_order_added(tmp_path, monkeypatch):
    owner = headless_owner.HeadlessOwner(port=NativeReceiver())
    host = headless_portal.HeadlessPortalHost(owner, cfg={"portal_link_youtube": True}, save=lambda _: None)
    monkeypatch.setattr(host, "_publish_portal_status", lambda: None)
    host._portal = SimpleNamespace(server=SimpleNamespace(session_key_active=lambda key: True))
    film = tmp_path / "playing.mkv"
    film.write_bytes(b"fixture")
    assert owner.handle("queue.add", {"media": str(film)})["accepted"]
    assert owner.handle("play", {"media": str(film)})["accepted"]
    videos = ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"]
    for video in videos:
        host._portal_handle("queue_youtube", {
            "url": "https://www.youtube.com/watch?v=" + video, "title": video,
            "_portal_auth_key": "guest"})
    assert host.queue == [str(film), *(native_youtube.item(video) for video in videos)]
