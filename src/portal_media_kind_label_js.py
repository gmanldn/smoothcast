"""Page script: media kind label (#8237).

Extracted from ``portal_page_js``. ``mediaKindLabel`` maps ``audio``/``video`` to a display label
and anything else to an empty string. Pure, DOM-free, GTK-free and dependency-free.
"""

from __future__ import annotations

SCRIPT = r"""function mediaKindLabel(kind){return kind==="audio"?"Audio":kind==="video"?"Video":""}
"""
