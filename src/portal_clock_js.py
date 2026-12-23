"""Page script: clock formatter (#8237).

Extracted from ``portal_page_js``. ``clock`` renders seconds as ``m:ss`` or ``h:mm:ss`` and
``--:--`` for null or non-finite input; negatives clamp to zero. Pure, DOM-free, GTK-free and
dependency-free.
"""

from __future__ import annotations

SCRIPT = r"""function clock(s){if(s==null||!Number.isFinite(s))return "--:--";s=Math.floor(Math.max(0,s));const h=Math.floor(s/3600),m=Math.floor((s%3600)/60),sec=s%60;return h?`${h}:${String(m).padStart(2,"0")}:${String(sec).padStart(2,"0")}`:`${m}:${String(sec).padStart(2,"0")}`}
"""
