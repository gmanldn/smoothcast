"""Temporary: pictures of the Find page (fixtures only). Removed before review."""
import sys
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parents[2] / d) for d in ("src", "tests")]
import test_major_browser_journeys_find_sections as j
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
WIDE = """() => [...document.querySelectorAll('body *')].filter(e => e.getClientRects().length
  && e.getBoundingClientRect().right > document.documentElement.clientWidth + 1)
  .map(e => `${e.tagName}#${e.id}.${e.className} ${Math.round(e.getBoundingClientRect().right)}`).slice(0, 30)"""
rows = [*j._rows(1, 2, "book"), *j._rows(11, 14, "film"), *j._rows(41, 3, "music"), *j._rows(51, 2, "show")]
works = [{"kind": "film", "title": "Sintel", "year": 2010, "match_rank": 2},
         {"kind": "music", "title": "Sintel theme", "artist": "Example Artist"}, {"kind": "book", "title": "Sintel, the book"}]
for name, width in (("narrow", 360), ("phone", 390), ("desktop", 1280)):
    for scheme in ("light", "dark"):
        if name == "narrow" and scheme == "dark":
            continue
        try:
            with j._find(width, rows, works, library=2) as (page, _):
                page.emulate_media(color_scheme=scheme)
                page.locator("#findInput").fill("Sintel"); page.locator("#findSubmit").click(); page.wait_for_timeout(2500)
                print("WIDE", name, width, page.evaluate("document.documentElement.scrollWidth"), page.evaluate(WIDE))
                page.screenshot(path=str(out / f"{name}-{scheme}-top.png"))
                page.screenshot(path=str(out / f"{name}-{scheme}-full.png"), full_page=True)
        except Exception as exc:  # a picture run reports and goes on
            print("SHOT FAILED", name, scheme, repr(exc)[:400])

import test_portal_find_phone_browser as h
from playwright.sync_api import sync_playwright
with sync_playwright() as pw:
    browser = pw.chromium.launch(); room = h.ExternalRoom()
    context, page = h._open(browser, room, 360)
    print("HEADER", page.evaluate("[document.documentElement.scrollWidth, innerWidth]"), page.evaluate("""() => {
      const clipped = e => { for (let p = e.parentElement; p; p = p.parentElement) if (getComputedStyle(p).overflowX !== 'visible') return p.id || p.className || p.tagName; return ''; };
      return [...document.querySelectorAll('body *')].filter(e => e.getClientRects().length && e.getBoundingClientRect().right > innerWidth + 1)
        .map(e => `${e.tagName}#${e.id}.${e.getAttribute('class')} ${Math.round(e.getBoundingClientRect().left)}-${Math.round(e.getBoundingClientRect().right)} clip=${clipped(e)}`); }"""))
    page.screenshot(path=str(out / "header-360.png")); context.close(); room.close(); browser.close()
