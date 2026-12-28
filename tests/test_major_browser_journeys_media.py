"""The Media pane over a large house library, in a real headless browser (#3561, #2094).

5,000 films on this computer and 3,000 tracks on a second computer that is partly
away: the first page arrives quickly with exact per-tab counts, the tablist follows
the arrow keys, search narrows every count and says when nothing matches, Show more
pages without losing focus, away copies offer a request, and every control is a
44 px target with no sideways scrolling at 320 px. Media links to Find's folder
browser for drill-down by folder (#3584). Run through
``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

FILMS, TRACKS = 5000, 3000
QUEUE_KEY = "qh:" + "a" * 32


class HouseLibrary:
    """The ``library_browser`` contract of ``mesh_library`` over an in-memory catalogue."""

    PAGE = 120

    def __init__(self) -> None:
        here = [{"origin": "local", "origin_name": "This computer", "online": True}]
        self.items = [
            {"id": f"v{i:05d}", "kind": "video", "duration": 5400, "size": 2_000_000_000,
             "title": f"Film {i:05d}" + (" with a long release title that keeps going" if i % 7 == 0 else ""),
             "artist": None, "album": None, "show": None, "copies": here}
            for i in range(FILMS)
        ] + [
            {"id": f"m{i:05d}", "kind": "music", "duration": 200, "size": 8_000_000,
             "title": f"Track {i:05d}", "artist": "Band", "album": f"Album {i // 12}", "show": None,
             "copies": [{"origin": "den", "origin_name": "Den PC", "online": i % 5 != 0}]}
            for i in range(TRACKS)
        ]
        self.calls: list[tuple] = []

    def libraries(self) -> dict:
        return {"origins": [
            {"id": "local", "name": "This computer", "online": True, "folders": [{"label": "Films", "count": FILMS}]},
            {"id": "den", "name": "Den PC", "online": True, "folders": [{"label": "Music", "count": TRACKS}]},
        ]}

    def recent(self) -> dict:
        return {"days": 30, "items": []}

    def browse(self, origin, folder, path="", cursor=None):
        """Den PC / Music holds one folder per album, each with one disc folder."""
        if (origin, folder) != ("den", "Music"):
            return None
        self.calls.append(("browse", origin, folder, path))
        dirs = ([{"name": f"Album {i}", "count": 12} for i in range(3)] if not path
                else [{"name": "Disc 1", "count": 12}] if path.count("/") == 0 else [])
        return {"origin": origin, "folder": folder, "path": path, "dirs": dirs, "items": [], "next": None}

    def pool(self, kind=None, offset=0, limit=PAGE, text=""):
        self.calls.append((kind, offset, text))
        needle = " ".join(str(text or "").split()).casefold()
        matching = [item for item in self.items if needle in item["title"].casefold()]
        counts: dict[str, int] = {}
        for item in matching:
            counts[item["kind"]] = counts.get(item["kind"], 0) + 1
        rows = [item for item in matching if kind is None or item["kind"] == kind]
        limit = max(1, min(int(limit), self.PAGE))
        end = offset + limit
        return {"items": rows[offset:end], "counts": counts, "next": end if end < len(rows) else None}


PANE = r"""() => {
  const shown = el => !!el && !el.hidden && el.offsetParent !== null;
  const panel = document.getElementById('mediaPanel');
  const box = el => el.getBoundingClientRect();
  return {
    sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth
      + panel.scrollWidth - panel.clientWidth,
    small: [...panel.querySelectorAll('button, input, select, a, [role=tab]')].filter(shown)
      .map(el => [el.getAttribute('aria-label') || el.textContent.trim().slice(0, 40),
                  Math.round(box(el).width), Math.round(box(el).height)])
      .filter(([, w, h]) => w < 44 || h < 44),
    rows: document.querySelectorAll('#mediaList > li.media-item').length,
    tabs: [...document.querySelectorAll('.media-tabs [role=tab]')]
      .map(t => t.textContent.trim().replace(/\s+/g, ' ')),
    selected: (document.querySelector('.media-tabs [aria-selected=true]') || {}).id,
    list: document.getElementById('mediaList').textContent,
  };
}"""


def _rows(page) -> int:
    return page.evaluate("() => document.querySelectorAll('#mediaList > li.media-item').length")


def _wait_rows(page, predicate: str) -> None:
    page.wait_for_function(f"() => {{ const n = document.querySelectorAll('#mediaList > li.media-item').length; return {predicate}; }}",
                           timeout=15000)


class OneQueuedFilm:
    """Resolve one synthetic Media row through the production queue-key path."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def entry(self, key):
        return {"folder_id": "films"} if key == QUEUE_KEY else None

    def resolve_path(self, key):
        return self.path if key == QUEUE_KEY else None

    def shared_roots(self):
        return [self.path.parent]


def test_media_add_to_up_next_commits_queue_without_starting_playback():
    room = Room([])
    library = HouseLibrary()
    library.items[0]["id"] = QUEUE_KEY
    source = Path(room.scratch) / "film-00000.mp4"
    source.write_bytes(b"media fixture")
    room.server.library_browser = library
    room.app._library_indexer = OneQueuedFilm(source.resolve())
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ann.open("mediaPanel")
            _wait_rows(ann.page, "n === 120")
            with ann.page.expect_response(lambda response: response.url.endswith("/api/action")) as response:
                ann.page.locator('#mediaList button[aria-label^="Add Film 00000"]').click()
            assert response.value.status in {200, 202}, response.value.text()
            result = response.value.json()
            assert result.get("ok") is True, result
            wait_until(lambda: room.app.queue == [str(source.resolve())],
                       "Media's Add to Up Next request to commit to the shared queue", pump=ann.page)
            assert room.app.now_playing is None, "queueing from Media must not start playback"
    finally:
        room.close()


@pytest.mark.parametrize("viewport", [(320, 800), (1280, 900)], ids=["phone-320", "desktop"])
def test_media_pane_browses_a_large_library_with_reachable_44px_controls(viewport):
    room = Room([])
    library = HouseLibrary()
    room.server.library_browser = library
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", viewport)
            page = ann.page
            started = time.monotonic()
            ann.open("mediaPanel")
            _wait_rows(page, "n === 120")
            assert time.monotonic() - started < 10, "the first page is slow"
            box = page.locator("#smartUploadBox")
            assert box.is_visible()
            assert not box.evaluate("el => el.open")
            assert not box.locator("#smartUploadFiles").is_visible()
            assert not box.locator("#smartShareImportUrl").is_visible()
            # Compare the actual cascade against SmartFind, not hard-coded colours.
            # All primary Media controls must inherit the same paint and border.
            same_primary = """selector => {
                const reference = document.getElementById('findSubmit');
                const el = document.querySelector(selector);
                if (!el || el.getAttribute('data-entry-action') !== 'true') return false;
                const original = reference.disabled;
                try {
                    reference.disabled = el.matches(':disabled,[aria-disabled=true]');
                    const ref = getComputedStyle(reference), css = getComputedStyle(el);
                    return ['backgroundImage','backgroundColor','color','borderTopColor',
                            'borderTopWidth','borderTopStyle','borderRadius','opacity']
                        .every(key => css[key] === ref[key]);
                } finally { reference.disabled = original; }
            }"""
            for selector in (".media-upload-trigger", "#mediaBrowseFolders",
                             "#mediaTabVideo", "#mediaList button[data-entry-action]"):
                assert page.evaluate(same_primary, selector), selector
            collapsed_height = box.bounding_box()["height"]
            box.locator("summary").click()
            assert box.evaluate("el => el.open")
            assert box.locator("#smartUploadFiles").is_visible()
            assert box.locator("#smartUploadStart").is_visible()
            assert box.locator("#smartUploadStart").is_disabled()
            assert box.locator("#smartShareOpen").is_visible()
            assert box.locator("#smartShareImportUrl").is_visible()
            for selector in ("#smartUploadStart", "#smartShareOpen", "#smartShareImport"):
                assert page.evaluate(same_primary, selector), selector
            assert box.locator("#smartUploadPause").is_hidden()
            assert box.locator("#smartUploadForget").is_hidden()
            assert box.bounding_box()["height"] > collapsed_height + 80
            box.locator("summary").click()
            assert not box.evaluate("el => el.open")
            assert box.bounding_box()["y"] < page.locator("#mediaSearch").bounding_box()["y"]
            if viewport[0] > 850:
                actions = page.locator("#mediaList .media-action > button").all()
                bounds = [button.bounding_box() for button in actions[:12]]
                assert max(b["x"] for b in bounds) - min(b["x"] for b in bounds) <= 1
                assert max(b["width"] for b in bounds) - min(b["width"] for b in bounds) <= 1
            pane = page.evaluate(PANE)
            assert pane["tabs"] == ["Video 5,000", "Music 3,000", "Pictures 0", "Other 0"], pane["tabs"]
            assert pane["sideways"] == 0
            assert pane["small"] == [], f"controls under 44 px: {pane['small'][:4]}"
            # Every visible catalogue action explains its actual effect.
            missing = page.evaluate("""() => [...document.querySelectorAll(
              '#mediaPanel button,#mediaPanel input,#mediaPanel select,#mediaPanel a'
            )].filter(el => !el.hidden && el.offsetParent !== null && !el.title.trim())
              .map(el => el.id || el.textContent.trim())""")
            assert missing == [], missing
            assert "already loaded" in page.locator("#mediaSort").get_attribute("title")
            assert "without replacing" in page.locator("#mediaList button").first.get_attribute("title") or (
                "Up Next" in page.locator("#mediaList button").first.get_attribute("title"))

            page.locator("#mediaTabVideo").focus()
            page.keyboard.press("ArrowRight")
            page.wait_for_function("() => document.getElementById('mediaList').textContent.includes('Track 00001')",
                                   timeout=15000)
            assert page.evaluate("() => document.activeElement.id") == "mediaTabMusic"
            pane = page.evaluate(PANE)
            assert pane["selected"] == "mediaTabMusic"
            assert page.evaluate(same_primary, "#mediaTabMusic")
            assert page.locator("#mediaTabVideo").get_attribute("data-entry-action") is None
            assert page.locator(".media-tabs button.secondary[aria-selected=false]").count() == 3
            assert page.locator(".media-tabs button[data-entry-action=true][aria-selected=true]").count() == 1
            assert page.evaluate("""() => {
                const reference=document.getElementById('youtubeSearch');
                const original=reference.disabled;
                try {
                    reference.disabled=false;
                    const ref=getComputedStyle(reference);
                    return [...document.querySelectorAll('.media-tabs button.secondary')].every(el=>{
                        const s=getComputedStyle(el);
                        return ['backgroundImage','backgroundColor','color'].every(key=>s[key]===ref[key]);
                    });
                } finally { reference.disabled=original; }
            }""")
            assert page.evaluate(same_primary, '#mediaList button[aria-label="Request Track 00000 when Den PC is back"]')
            assert "does not start a background download" in page.locator(
                '#mediaList button[aria-label="Request Track 00000 when Den PC is back"]'
            ).get_attribute("title")
            assert "Request Track 00000 when Den PC is back" in page.evaluate(
                "() => [...document.querySelectorAll('#mediaList button')].map(b => b.getAttribute('aria-label')).join('|')")
            assert pane["small"] == [], f"controls under 44 px on the Music tab: {pane['small'][:4]}"

            # Sort and filter the loaded rows without losing pagination.
            sort = page.locator("#mediaSort")
            titles = page.locator("#mediaList .media-title strong")
            sort.select_option("title-desc")
            assert titles.first.inner_text() == "Track 00119"
            page.locator("#mediaAvailability").select_option("unavailable")
            _wait_rows(page, "n === 24")
            assert page.locator("#mediaList .media-item.away").count() == 24
            assert "24 shown of 120 loaded" in page.locator("#mediaStatus").inner_text()
            page.locator("#mediaSource").select_option("shared")
            _wait_rows(page, "n === 0")
            assert not page.locator("#mediaMore").is_hidden()
            page.locator("#mediaSource").select_option("all")
            page.locator("#mediaAvailability").select_option("all")
            sort.select_option("title")
            _wait_rows(page, "n === 120")
            assert titles.first.inner_text() == "Track 00000"

            page.locator("#mediaSearch").fill("00042")
            _wait_rows(page, "n === 1")
            assert page.evaluate(PANE)["tabs"][:2] == ["Video 1", "Music 1"], "search narrows every count"
            page.locator("#mediaSearch").fill("zzzz")
            page.wait_for_function("() => document.getElementById('mediaList').textContent.includes('Nothing in music matches')",
                                   timeout=15000)

            page.locator("#mediaSearch").fill("")
            page.locator("#mediaTabVideo").click()
            _wait_rows(page, "n === 120")
            more = page.locator("#mediaMore")
            more.click()
            _wait_rows(page, "n === 240")
            more.click()
            _wait_rows(page, "n === 360")
            assert page.evaluate("() => document.activeElement.id") == "mediaMore", "Show more keeps focus"
            assert page.evaluate(PANE)["sideways"] == 0
            assert ("video", 240, "") in library.calls, "paging asks the library for the next page only"
            page.locator("#mediaSort").select_option("title-desc")
            assert page.locator("#mediaList .media-title strong").first.inner_text().startswith("Film 00359")
            assert "360 shown of 360 loaded" in page.locator("#mediaStatus").inner_text()
            ann.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("viewport", [(320, 800), (1280, 900)], ids=["phone-320", "desktop"])
def test_media_links_to_the_folder_browser_for_drill_down(viewport):
    room = Room([])
    library = HouseLibrary()
    room.server.library_browser = library
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", viewport)
            page = ann.page
            ann.open("mediaPanel")
            _wait_rows(page, "n === 120")
            link = page.locator("#mediaPanel a[href='#libraries']")
            assert link.count() == 1, "Media has no way to browse by folder"
            assert page.evaluate(PANE)["small"] == []
            link.click()
            page.wait_for_function(
                "() => document.getElementById('dashboard').getAttribute('data-room-blade') === 'findPanel'"
                " && document.getElementById('libraries').open", timeout=8000)
            assert page.evaluate("() => document.activeElement === document.querySelector('#libraries > summary')"), \
                "focus is left on the hidden Media link"
            body = page.locator("#libBody")
            body.locator("h3", has_text="Den PC").wait_for(timeout=8000)
            body.locator("li", has_text="Music").locator("button", has_text="Browse").click()
            body.locator("p", has_text="Den PC / Music").wait_for(timeout=8000)
            body.locator("li", has_text="Album 1").locator("button", has_text="Open").click()
            body.locator("p", has_text="Den PC / Music / Album 1").wait_for(timeout=8000)
            assert ("browse", "den", "Music", "Album 1") in library.calls
            ann.assert_clean()
    finally:
        room.close()


def test_media_primary_and_delete_slots_do_not_shift_for_mixed_rows():
    room = Room([])
    base = {"kind": "video", "size": 1024, "duration": 60, "state": "ready",
            "from": "This computer", "local": True, "note": "Available"}
    rows = [
        {**base, "id": "fixture-library", "title": "A library film", "source": "library"},
        {**base, "id": "fixture-upload", "title": "B uploaded film", "source": "shared"},
        {**base, "id": "fixture-away", "title": "C unavailable film", "source": "shared",
         "state": "gone", "from": "Guest", "local": False, "note": "Never finished arriving"},
    ]
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1440, 900))
            page = ann.page
            page.route("**/api/pool?*", lambda route: route.fulfill(json={
                "items": rows, "counts": {"video": 3}, "next": None,
            }))
            ann.open("mediaPanel")
            _wait_rows(page, "n === 3")
            actions = page.locator("#mediaList .media-action")
            primary = [actions.nth(i).locator("button:not(.media-delete)").bounding_box()
                       for i in range(3)]
            deletes = [actions.nth(i).locator(".media-delete").bounding_box() for i in (1, 2)]
            assert actions.first.locator(".media-delete").count() == 0
            assert page.locator(".media-delete[data-entry-action]").count() == 0
            for scheme in ("dark", "light"):
                page.emulate_media(color_scheme=scheme)
                assert page.evaluate("""() => [...document.querySelectorAll('.media-delete')].every(el=>{
                    const s=getComputedStyle(el), token=getComputedStyle(document.documentElement);
                    const probe=document.createElement('span');
                    probe.style.color=token.getPropertyValue('--danger');
                    probe.style.backgroundColor=token.getPropertyValue('--card');
                    document.body.append(probe);
                    try {
                        const expected=getComputedStyle(probe);
                        return s.color===expected.color && s.backgroundColor===expected.backgroundColor
                            && s.backgroundImage==='none';
                    } finally { probe.remove(); }
                })""")
            for boxes in (primary, deletes):
                assert max(b["x"] for b in boxes) - min(b["x"] for b in boxes) <= 1
                assert max(b["width"] for b in boxes) - min(b["width"] for b in boxes) <= 1
                assert all(b["height"] >= 44 for b in boxes)
            assert primary[0]["x"] + primary[0]["width"] < deletes[0]["x"]
            assert room.app.queue == []
            ann.assert_clean()
    finally:
        room.close()
