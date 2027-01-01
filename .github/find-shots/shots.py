"""Temporary: pictures of Find while typing (fixtures only). Removed before review."""
import sys
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parents[2] / d) for d in ("src", "tests")]
import test_major_browser_journeys_find_online as j
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
for name, width in (("phone", 390), ("desktop", 1280)):
    with j._find(width) as (page, searches):
        searches.held.add("Sintel")
        j._type(page, "Sintel")
        page.wait_for_timeout(2500)
        page.screenshot(path=str(out / f"{name}-1-typed-and-waiting.png"))
        page.keyboard.press("Enter"); page.wait_for_timeout(500)
        searches.held.clear(); page.wait_for_timeout(4000)
        page.screenshot(path=str(out / f"{name}-2-results.png"))
