"""Temporary (#8352): in what order things happen around a refused press."""
import json
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / part) for part in ("src", "setup", "tests")]
import test_major_browser_journeys_restart_splash as t  # noqa: E402

TRACE = """(() => {
  if (!location.origin.startsWith("http") || window.traced) return; window.traced = true;
  const doc = Math.random().toString(36).slice(2, 5), raw = Storage.prototype.setItem;
  const log = text => { const all = JSON.parse(sessionStorage.getItem("trace") || "[]"); all.push([Date.now() % 1e6, doc, text]); raw.call(sessionStorage, "trace", JSON.stringify(all)); };
  Storage.prototype.setItem = function (k, v) { if (/^sc_(press|same|silent)/.test(k)) log("set " + k); return raw.call(this, k, v); };
  const gone = Storage.prototype.removeItem;
  Storage.prototype.removeItem = function (k) { if (/^sc_(press|same|silent)/.test(k)) log("read " + k + " had=" + this.getItem(k)); return gone.call(this, k); };
  const real = window.fetch;
  window.fetch = async (...a) => { const p = String(a[0]), post = a[1]?.method === "POST"; if (post) log("send " + p + " active=" + navigator.userActivation?.isActive);
    try { const r = await real(...a); if (post || r.status >= 400) log("answer " + p + " " + r.status); return r } catch (e) { log("failed " + p + " " + e.message); throw e } };
  let last = ""; const see = () => { const now = document.getElementById("errorDash")?.textContent ?? "-"; if (now !== last) { last = now; log("says: " + now) } };
  new MutationObserver(see).observe(document, {childList: true, subtree: true, characterData: true});
  addEventListener("pagehide", () => log("pagehide"));
})()"""

for slow in (1, 1, 1, 4, 4, 4):
    for change in ("audio", "shared"):
        with t._visit(Path(tempfile.mkdtemp()), "homePanel") as visit:
            page, holding = visit.page, [True]
            page.locator('[data-action="play_pause"]').first.wait_for(timeout=10000)
            page.add_init_script(TRACE)
            page.evaluate(TRACE)
            visit.guest.context.new_cdp_session(page).send("Emulation.setCPUThrottlingRate", {"rate": slow})
            page.route(re.compile(r"/api/(status|events|session|update)"), lambda r: None if holding[0] else r.continue_())
            page.on("request", lambda q: holding.__setitem__(0, False) if q.is_navigation_request() else None)
            visit.room.kill()
            visit.room.start(change)
            page.locator('[data-action="play_pause"]').first.click(timeout=3000)
            time.sleep(0)
            visit.live_again(new_build=True)
            said = page.locator("#errorDash").inner_text()
            print(f"=== cpu/{slow} {change}: {'OK' if said == t.LOST_PRESS else 'LOST ' + repr(said)}")
            for row in json.loads(page.evaluate("sessionStorage.getItem('trace')")):
                print("   ", *row)
            sys.stdout.flush()
