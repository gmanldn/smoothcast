#!/usr/bin/env python3
"""Capture the manual's web-room screenshots (docs/manual/*.jpg).

Serves the real room page from a loopback-only portal with sample titles and a
recording fake dispatcher, then photographs it in headless Chromium. No GTK
window is opened, no receiver or LAN is contacted and no user settings are read.

Needs the optional test-only Playwright package with its Chromium runtime, and
Pillow:  python3 scripts/manual_screenshots.py
"""
from __future__ import annotations

import base64
import hashlib
import io
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "manual"
SAMPLE_QUEUE = (
    ("Sintel", "video", 888), ("Tears of Steel", "video", 734),
    ("Elephants Dream", "video", 654), ("Saturday night mix — side A", "audio", 2710),
    ("Cosmos Laundromat", "video", 730), ("Holiday 2026 — the long drive", "video", 1264),
)
HERO = """<!doctype html><meta charset=utf-8><style>
html,body{margin:0}body{width:1600px;height:900px;overflow:hidden;position:relative;
background:radial-gradient(ellipse at top left,#074BAF,transparent 45%),
radial-gradient(ellipse at bottom right,#0754B9,transparent 40%),#050D2B}
.desk{position:absolute;left:70px;top:70px;width:1180px;border-radius:14px;overflow:hidden;
box-shadow:0 0 0 1px #ffffff26,0 30px 80px #000a}
.bar{height:30px;background:#101a2a;display:flex;align-items:center;gap:7px;padding-left:14px}
.bar i{width:10px;height:10px;border-radius:50%;background:#40516a}
.desk img{display:block;width:100%}
.phone{position:absolute;right:80px;top:150px;width:300px;border-radius:38px;overflow:hidden;
border:9px solid #0b1220;box-shadow:0 0 0 1px #ffffff40,0 30px 80px #000c}
.phone img{display:block;width:100%}
</style><div class=desk><div class=bar><i></i><i></i><i></i></div><img src="data:image/png;base64,DESK"></div>
<div class=phone><img src="data:image/png;base64,PHONE"></div>"""


def _save(png: bytes, name: str, width: int) -> None:
    from PIL import Image
    image = Image.open(io.BytesIO(png)).convert("RGB")
    if image.width > width:
        image = image.resize((width, round(image.height * width / image.width)), Image.LANCZOS)
    image.save(OUT / name, "JPEG", quality=88, optimize=True, progressive=True)


def main() -> int:
    sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
    from playwright.sync_api import sync_playwright
    from test_portal import PortalRig

    queue = [{"id": hashlib.sha256(title.encode()).hexdigest()[:16], "title": title,
              "duration": seconds, "media_kind": kind} for title, kind, seconds in SAMPLE_QUEUE]
    rig = PortalRig(queue=queue)
    rig.server.pin_required = False
    rig.server.room.set_name("Lounge")
    fallback, started = rig.server.dispatch, time.monotonic()

    def dispatch(action, payload):
        if action != "status":
            return fallback(action, payload)
        return {"title": "Big Buck Bunny", "state": "PLAYING", "state_label": "Playing",
                "state_short": "Playing", "state_description": "Playing",
                "receiver": "Living Room TV", "position": 212 + time.monotonic() - started,
                "duration": 596, "media_kind": "video", "rate": 1.0, "volume": 42,
                "queue": queue, "queue_total": len(queue), "queue_revision": 7,
                "active": True, "busy": False, "can_stop": True, "can_play_pause": True,
                "can_seek": True, "length_label": "9:56", "session_id": "a" * 32,
                "revision": 3, "network_activity": [], "library_copies": []}

    rig.server.dispatch = dispatch
    origin = f"http://{rig.host}"
    for guest in ("Priya", "Alex", "Mum"):
        rig.request("POST", "/api/login", {"name": guest, "pin": ""}, origin=origin)
    OUT.mkdir(parents=True, exist_ok=True)
    shots: dict[str, bytes] = {}
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()

            def room(name, width, height, scale, phone):
                context = browser.new_context(
                    viewport={"width": width, "height": height}, device_scale_factor=scale,
                    color_scheme="dark", is_mobile=phone, has_touch=phone)
                page = context.new_page()
                page.goto(origin + "/")
                page.wait_for_selector("#name")
                if not phone:
                    shots["join"] = page.screenshot()
                page.fill("#name", name)
                page.keyboard.press("Enter")
                page.wait_for_selector('nav a[href="#queuePanel"]')
                time.sleep(2.0)
                return context, page

            def settle(page):
                page.evaluate("document.activeElement&&document.activeElement.blur();scrollTo(0,0)")
                time.sleep(0.4)
                return page.screenshot()

            context, page = room("Sam", 1280, 800, 2, False)
            shots["live"] = settle(page)
            page.click('nav a[href="#queuePanel"]')
            time.sleep(0.8)
            shots["queue"] = settle(page)
            context.close()
            context, page = room("Jo", 390, 800, 3, True)
            shots["phone"] = settle(page)
            context.close()
            context = browser.new_context(viewport={"width": 1600, "height": 900},
                                          device_scale_factor=1.5)
            page = context.new_page()
            page.set_content(HERO.replace("DESK", base64.b64encode(shots["live"]).decode())
                             .replace("PHONE", base64.b64encode(shots["phone"]).decode()))
            time.sleep(0.5)
            shots["hero"] = page.screenshot()
            browser.close()
    finally:
        rig.close()
    for name, width in (("hero", 2400), ("join", 1800), ("queue", 1800), ("phone", 900)):
        _save(shots[name], name + ".jpg", width)
        print(f"wrote docs/manual/{name}.jpg")
    return 0


if __name__ == "__main__":
    import isolated_state  # before main() imports src (#9813)
    isolated_state.isolate()
    raise SystemExit(main())
