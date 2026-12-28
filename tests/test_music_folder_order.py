"""Web music folder import with order review (#3063): pure ordering, route, page ids."""
from __future__ import annotations

from types import SimpleNamespace

import music_folder_order as mfo
import portal_host_maintenance as hm
import portal_music_folder
import portal_page_js


def test_albums_keep_first_seen_order_and_tracks_use_natural_order():
    names = ["B/10 x.mp3", "B/2 y.mp3", "A/b.flac", "A/a.flac", "B/cover.jpg", "B/2 y.mp3", "../../etc/p.mp3"]
    out = mfo.review(names)
    assert [t["index"] for t in out["tracks"]] == [1, 0, 3, 2, 6]
    assert out["skipped"] == 2  # the .jpg and the duplicate
    assert all("/" not in t["label"] for t in out["tracks"])


def test_unsafe_and_bounded_input_never_raises_or_echoes():
    assert mfo.review("nope") == {"tracks": [], "skipped": 0, "truncated": False}
    out = mfo.review(["a/ok.mp3", 5, None, "x" * 500 + ".mp3", "bad\x00.mp3", "C:\\Music\\z.mp3"])
    assert [t["label"] for t in out["tracks"]] == ["ok.mp3", "z.mp3"]
    big = mfo.review([f"d/{n}.mp3" for n in range(mfo.MAX_ENTRIES + 10)])
    assert big["truncated"] and len(big["tracks"]) == mfo.MAX_ENTRIES


def test_native_dialog_and_web_share_the_row_label():
    media = SimpleNamespace(artist="Ann", title="Song", album="LP")
    assert mfo.track_label("/m/a.mp3", media) == "Ann — Song · LP"
    assert mfo.track_label("/m/a.mp3", None) == "a.mp3"


class _Handler:
    def __init__(self, body):
        self._body_cache = body
        self.sent, self.errors = [], []
    def _send(self, status, payload): self.sent.append((status, payload))
    def _error(self, status, message): self.errors.append((status, message))


def test_route_is_registered_for_any_session_and_validates_body():
    assert hm.ACTIONS["music_order"] == "music_order_response"
    ok = _Handler({"action": "music_order", "names": ["A/2.mp3", "A/1.mp3"]})
    hm.music_order_response(ok)
    (status, body), = ok.sent
    assert status == 200 and [t["index"] for t in body["tracks"]] == [1, 0]
    bad = _Handler({"names": "x"})
    hm.music_order_response(bad)
    assert bad.errors == [(400, "Send the folder's file names as a list")]


def test_page_script_carries_the_stable_ids_and_the_directory_picker():
    js = portal_page_js.JS
    for ident in ("musicFolderPick", "musicFolderInput", "musicOrderReview", "musicOrderList",
                  "musicOrderStatus", "musicOrderAdd", "musicOrderCancel"):
        assert ident in js
    assert 'setAttribute("webkitdirectory"' in js and 'action:"music_order"' in js
    assert portal_music_folder.SCRIPT in js
