"""The SuperQuiz single page for the SmoothCast easter egg (#9442, rebuilt in #9458).

Written for SmoothCast in its own palette: one self-contained document with inline style
and script and no external request. ``__VERSION__`` is filled in by
``portal_superquiz_http.page_html``. The text lives in four slices to keep modules small.
"""
from __future__ import annotations

import superquiz_page_markup
import superquiz_page_script_a
import superquiz_page_script_b
import superquiz_page_script_c

HTML = "\n".join((superquiz_page_markup.PART, superquiz_page_script_a.PART, superquiz_page_script_b.PART,
                  superquiz_page_script_c.PART))
