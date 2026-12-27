#!/usr/bin/env python3
"""Reproducible web-room screenshot gallery and visual-regression check (#455).

Renders the real room page headlessly (loopback portal, fixed titles, frozen position, animations off, no GTK
window, no network) at all required web pane/width/theme scenarios, then compares against reviewed baselines using
``visual_diff``. Desktop capture is out of scope.

  python3 scripts/visual_gallery.py --capture # write review candidates, never rewrite baselines
  python3 scripts/visual_gallery.py            # render to out/, compare, write red diff PNGs, exit 1 on regression

Needs the test-only Playwright package with Chromium, and Pillow.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import sys
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]
if __name__ == "__main__":  # before src imports: they fix config and log paths (#9813)
    import isolated_state
    isolated_state.isolate()
import visual_diff
import visual_audio_reference
import visual_baseline_integrity

BASELINES = ROOT / "tests" / "visual_baselines"
CONTRACT = ROOT / "tests" / "visual_contract.json"


def contract():
    return json.loads(CONTRACT.read_text(encoding="utf-8"))


def room_names():
    rules = contract()
    return tuple(f"web-{width}px-{theme}-{pane}"
                 for width in rules["widths"] for theme in rules["themes"] for pane in rules["panes"]) + tuple(
                     scenario[-1] for scenario in visual_audio_reference.scenarios())
QUEUE = (("Sintel", "video", 888), ("Tears of Steel", "video", 734), ("Saturday night mix", "audio", 2710))
FREEZE_CSS = "*,*::before,*::after{animation:none!important;transition:none!important;caret-color:transparent!important}"


def load_rgb(png: bytes) -> tuple[bytes, int, int]:
    from PIL import Image
    image = Image.open(io.BytesIO(png)).convert("RGB")
    return image.tobytes(), image.width, image.height


def save_rgb(path: Path, raw: bytes, width: int, height: int) -> None:
    from PIL import Image
    Image.frombytes("RGB", (width, height), raw).save(path, "PNG")


def check_dir(baselines: Path, current: Path, diffs: Path, names=None) -> tuple[bool, list[str]]:
    """Compare every fixed scenario's PNG; write a red diff PNG for each failure. -> (all ok, failing lines)."""
    results: dict[str, dict] = {}
    for name in room_names() if names is None else names:
        base, cur = baselines / f"{name}.png", current / f"{name}.png"
        if not base.exists() or not cur.exists():
            error = "missing baseline and render" if not base.exists() and not cur.exists() else "missing baseline" if cur.exists() else "missing render"
            results[name] = {"ok": False, "error": error, "ratio": 1.0}
            continue
        braw, bw, bh = load_rgb(base.read_bytes())
        craw, cw, ch = load_rgb(cur.read_bytes())
        if (bw, bh) != (cw, ch):
            results[name] = {"ok": False, "error": "size mismatch", "ratio": 1.0}
            continue
        results[name] = visual_diff.compare(braw, craw, bw, bh)
        if not results[name]["ok"]:
            diffs.mkdir(parents=True, exist_ok=True)
            save_rgb(diffs / f"{name}.diff.png", visual_diff.diff_image(braw, craw, bw, bh), bw, bh)
    if not results:
        return False, ["no required visual scenarios"]
    return not any(not r["ok"] for r in results.values()), [
        f"{name}: {r.get('error') or str(round(r['ratio'] * 100, 3)) + '% pixels differ'}"
        for name, r in sorted(results.items()) if not r['ok']]


MEASURE = """(pane) => {
    const doc=document.documentElement, main=document.querySelector('main'), cs=getComputedStyle(main);
    const sections=[...document.querySelectorAll('#dashboard > section')];
    const visible=sections.filter(s=>getComputedStyle(s).display!=='none').map(s=>s.id);
    const el=document.getElementById(pane), r=el.getBoundingClientRect();
    const nav=[...document.querySelectorAll('#dashboard > nav a')].map(a=>{
      const s=getComputedStyle(a), rect=a.getBoundingClientRect();
      return {href:a.getAttribute('href'), current:a.getAttribute('aria-current')==='page',
        weight:Number(s.fontWeight), size:parseFloat(s.fontSize), height:rect.height,
        border:parseFloat(s.borderTopWidth), color:s.borderTopColor, style:s.borderTopStyle};
    });
    return {visible,width:r.width,content:main.clientWidth-parseFloat(cs.paddingLeft)-parseFloat(cs.paddingRight),
      overflow:doc.scrollWidth-doc.clientWidth, nav};
}"""


def assert_layout(measurement, pane, theme, rules):
    m = measurement
    assert m["visible"] == [pane], m
    assert abs(m["width"] - m["content"]) <= rules["geometry_tolerance_px"], m
    assert m["overflow"] <= rules["geometry_tolerance_px"], m
    assert [row["href"] for row in m["nav"]] == ["#" + p for p in rules["panes"]], m
    assert [row["href"] for row in m["nav"] if row["current"]] == ["#" + pane], m
    for row in m["nav"]:
        assert row["weight"] >= rules["nav_min_weight"] and row["size"] >= rules["nav_min_font_px"], row
        assert row["height"] >= rules["touch_min_px"] and row["border"] >= 1 and row["style"] == "solid", row
        assert row["color"] == rules["themes"][theme]["active" if row["current"] else "outline"], row


def pixel_review_required(baselines: Path, rules: dict) -> bool:
    status = rules["pixel_baseline_status"]
    if status not in ("pending_review", "approved"):
        raise ValueError("invalid visual baseline review status")
    # Deleting every PNG cannot disable an already-approved comparison.
    return status == "approved" or any(baselines.glob("*.png"))


def verify_reviewed_baselines() -> None:
    visual_baseline_integrity.verify(BASELINES, contract()["pixel_baseline_status"], room_names())


class _StaticUploads:
    """One in-flight incoming transfer, for the Queue pane screenshot.

    ``portal.py`` projects ``room_transfers`` from the server's uploads manager
    on every status build, so injecting them through the dispatch override is
    discarded. Seed the manager instead: a real incoming row then renders and
    the frozen queue contract (transfer row plus accepted items) is exercised.
    """

    def __init__(self, row: dict):
        self._row = row

    def room_transfers(self) -> list[dict]:
        return [dict(self._row)]

    def room_queue_receipts(self, live_ids) -> dict:
        return {}

    def sweep_stale(self) -> None:
        return None

    def sweep_stale_soon(self) -> None:
        # Frozen fixture owns no files or background sweep work.
        return None

    def revoke_owner_keys(self, keys) -> None:
        return None

    def close(self) -> None:
        return None


def render_web(out: Path) -> None:
    """Use the production room; freeze test data, never contact a real receiver."""
    from playwright.sync_api import sync_playwright
    from test_portal import PortalRig

    rules = contract()
    queue = [{"id": hashlib.sha256(t.encode()).hexdigest()[:16], "title": t, "duration": s, "media_kind": k} for t, k, s in QUEUE]
    uploads = _StaticUploads({"id": "visual-upload", "title": "Incoming clip", "stage": "receiving",
                              "received": 5000000, "committed": 4000000, "size": 10000000,
                              "media_kind": "video", "intent": "queue"})
    rig = PortalRig(queue=queue, uploads=uploads)
    rig.server.pin_required = False
    rig.server.room.set_name("Lounge")
    fallback = rig.server.dispatch

    def dispatch(action, payload):
        if action != "status":
            return fallback(action, payload)
        return {"title": "Big Buck Bunny", "state": "PAUSED", "state_label": "Paused", "state_short": "Paused",
                "state_description": "Paused", "receiver": "Living Room TV", "position": 212.0, "duration": 596,
                "media_kind": "video", "rate": 1.0, "volume": 42, "queue": queue, "queue_total": len(queue),
                "queue_revision": 7, "active": True, "busy": False, "can_stop": True, "can_play_pause": True,
                "can_seek": True, "length_label": "9:56", "session_id": "a" * 32, "revision": 3,
                "network_activity": [], "library_copies": []}

    rig.server.dispatch = dispatch
    origin = f"http://{rig.host}"
    out.mkdir(parents=True, exist_ok=True)
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch(headless=True, args=["--disable-background-networking"])
            try:
                for width in rules["widths"]:
                    for theme in rules["themes"]:
                        ctx = browser.new_context(viewport={"width": width, "height": rules["height"]},
                                                  device_scale_factor=1, color_scheme=theme,
                                                  reduced_motion="reduce", service_workers="block",
                                                  locale="en-GB", timezone_id="UTC")
                        try:
                            page = ctx.new_page()
                            errors = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
                            page.goto(origin + "/", wait_until="domcontentloaded")
                            page.locator("#name").fill("Sam")
                            page.locator("#loginForm button").click()
                            page.locator("#dashboard").wait_for()
                            page.wait_for_function("() => document.getElementById('title').textContent === 'Big Buck Bunny'")
                            for pane in rules["panes"]:
                                page.locator(f'#dashboard > nav a[href="#{pane}"]').click()
                                page.wait_for_function("(pane) => document.getElementById('dashboard').dataset.roomBlade === pane", arg=pane)
                                page.mouse.move(0, 0)  # do not measure incidental hover styling
                                page.evaluate("document.activeElement?.blur();scrollTo(0,0)")
                                assert_layout(page.evaluate(MEASURE, pane), pane, theme, rules)
                                if pane == "queuePanel":
                                    page.locator('#queue [data-incoming-id="svisual-upload"][data-expanded="false"]').wait_for()
                                    assert page.locator('#queue [data-queue-id]').count() == len(queue)
                                # Release identity and invite address vary by commit/ephemeral port.
                                # Mask only these dynamic leaves, not the header or pane layout.
                                name = f"web-{width}px-{theme}-{pane}"
                                page.screenshot(path=str(out / f"{name}.png"), animations="disabled",
                                                caret="hide", style=FREEZE_CSS,
                                                mask=[page.locator("#scVersion"), page.locator("#roomLinkText")])
                            assert not errors, errors
                        finally:
                            ctx.close()
                visual_audio_reference.capture(browser, rig, out, FREEZE_CSS)
            finally:
                browser.close()
    finally:
        rig.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--capture", action="store_true", help="capture proposed baselines for human review; not a comparison pass")
    ap.add_argument("--out", type=Path, default=ROOT / "visual-out", help="render + diff output directory")
    args = ap.parse_args(argv)
    if args.out.resolve().is_relative_to(BASELINES.resolve()):
        ap.error("output must not overwrite reviewed baselines")
    if not args.capture:
        verify_reviewed_baselines()
    render_web(args.out)
    if args.capture:
        print(f"captured candidate images in {args.out}; pixel comparison UNVERIFIED")
        return 0
    ok, lines = check_dir(BASELINES, args.out, args.out / "diffs")
    print("visual check: ok" if ok else "visual check FAILED:\n" + "\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
