#!/usr/bin/env python3
"""Reproducible web-room screenshot gallery and visual-regression check (#455).

Renders the real room page headlessly (loopback portal, fixed titles, frozen position, animations off, no GTK
window, no network) at the fixed web scenarios, then compares against committed baselines with the tolerant
``visual_diff`` module. Desktop scenarios are not rendered here (no headless GTK capture yet).

  python3 scripts/visual_gallery.py --update   # (re)write baselines/ from a fresh render
  python3 scripts/visual_gallery.py            # render to out/, compare, write red diff PNGs, exit 1 on regression

Needs the test-only Playwright package with Chromium, and Pillow.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
import visual_diff  # noqa: E402

BASELINES = ROOT / "tests" / "visual_baselines"
WEB = {"web-360px-default": 360, "web-1024px-default": 1024}
QUEUE = (("Sintel", "video", 888), ("Tears of Steel", "video", 734), ("Saturday night mix", "audio", 2710))
FREEZE_CSS = "*,*::before,*::after{animation:none!important;transition:none!important;caret-color:transparent!important}"


def load_rgb(png: bytes) -> tuple[bytes, int, int]:
    from PIL import Image
    image = Image.open(io.BytesIO(png)).convert("RGB")
    return image.tobytes(), image.width, image.height


def save_rgb(path: Path, raw: bytes, width: int, height: int) -> None:
    from PIL import Image
    Image.frombytes("RGB", (width, height), raw).save(path, "PNG")


def check_dir(baselines: Path, current: Path, diffs: Path) -> tuple[bool, list[str]]:
    """Compare every fixed scenario's PNG; write a red diff PNG for each failure. -> (all ok, failing lines)."""
    results: dict[str, dict] = {}
    for name in visual_diff.scenario_names():
        base, cur = baselines / f"{name}.png", current / f"{name}.png"
        if not base.exists() or not cur.exists():
            if base.exists() != cur.exists():
                results[name] = {"ok": False, "error": "missing baseline" if cur.exists() else "missing render", "ratio": 1.0}
            continue  # scenario not rendered and no baseline (desktop): skipped, not failed
        braw, bw, bh = load_rgb(base.read_bytes())
        craw, cw, ch = load_rgb(cur.read_bytes())
        if (bw, bh) != (cw, ch):
            results[name] = {"ok": False, "error": "size mismatch", "ratio": 1.0}
            continue
        results[name] = visual_diff.compare(braw, craw, bw, bh)
        if not results[name]["ok"]:
            diffs.mkdir(parents=True, exist_ok=True)
            save_rgb(diffs / f"{name}.diff.png", visual_diff.diff_image(braw, craw, bw, bh), bw, bh)
    return visual_diff.report(results)


def render_web(out: Path) -> None:
    from playwright.sync_api import sync_playwright
    from test_portal import PortalRig

    queue = [{"id": hashlib.sha256(t.encode()).hexdigest()[:16], "title": t, "duration": s, "media_kind": k} for t, k, s in QUEUE]
    rig = PortalRig(queue=queue)
    rig.server.pin_required = False
    rig.server.room.set_name("Lounge")
    fallback = rig.server.dispatch

    def dispatch(action, payload):
        if action != "status":
            return fallback(action, payload)
        return {"title": "Big Buck Bunny", "state": "PLAYING", "state_label": "Playing", "state_short": "Playing",
                "state_description": "Playing", "receiver": "Living Room TV", "position": 212.0, "duration": 596,
                "media_kind": "video", "rate": 1.0, "volume": 42, "queue": queue, "queue_total": len(queue),
                "queue_revision": 7, "active": True, "busy": False, "can_stop": True, "can_play_pause": True,
                "can_seek": True, "length_label": "9:56", "session_id": "a" * 32, "revision": 3,
                "network_activity": [], "library_copies": []}

    rig.server.dispatch = dispatch
    out.mkdir(parents=True, exist_ok=True)
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            for name, width in WEB.items():
                ctx = browser.new_context(viewport={"width": width, "height": 800}, device_scale_factor=1,
                                          color_scheme="dark", reduced_motion="reduce")
                page = ctx.new_page()
                page.goto(f"http://{rig.host}/")
                page.wait_for_selector("#name")
                page.fill("#name", "Sam")
                page.keyboard.press("Enter")
                page.wait_for_selector('nav a[href="#queuePanel"]')
                page.add_style_tag(content=FREEZE_CSS)
                time.sleep(1.5)
                page.evaluate("document.activeElement&&document.activeElement.blur();scrollTo(0,0)")
                (out / f"{name}.png").write_bytes(page.screenshot())
                ctx.close()
            browser.close()
    finally:
        rig.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--update", action="store_true", help="write fresh baselines instead of comparing")
    ap.add_argument("--out", type=Path, default=ROOT / "visual-out", help="render + diff output directory")
    args = ap.parse_args(argv)
    render_web(BASELINES if args.update else args.out)
    if args.update:
        print(f"wrote baselines to {BASELINES}")
        return 0
    ok, lines = check_dir(BASELINES, args.out, args.out / "diffs")
    print("visual check: ok" if ok else "visual check FAILED:\n" + "\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
