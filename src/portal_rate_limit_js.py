"""Page script: 429 Retry-After helpers (#8237).

Extracted from ``portal_page_js``. ``retryAfterSeconds`` clamps the header to 1..60 whole
seconds so a bad value cannot park the page; ``waitCopy`` words the wait. Pure, DOM-free,
GTK-free and dependency-free.
"""

from __future__ import annotations

SCRIPT = r"""// 429 helpers: honour Retry-After (whole seconds, capped so a bad header cannot park the page).
function retryAfterSeconds(r){return Math.min(60,Math.max(1,Math.ceil(Number(r.headers.get("Retry-After"))||1)))}
function waitCopy(seconds){return "Try again in "+seconds+" s."}
"""
