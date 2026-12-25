"""The SuperQuiz single page for the SmoothCast easter egg (#9442).

Ported from the owner's actifix ``superquiz`` module 1.3.6 (GPL-3.0-or-later) and recoloured to
SmoothCast's palette. A ``string.Template``: ``$player_slots``, ``$category_options``, ``$version`` and
``$cache_buster`` are filled by ``portal_superquiz_http.page_html``; a literal dollar is written ``$$``.
Self-contained: inline style and script, no external request. The text lives in three slices.
"""
from __future__ import annotations

import superquiz_page_markup
import superquiz_page_script_a
import superquiz_page_script_b

HTML = "\n".join((superquiz_page_markup.PART, superquiz_page_script_a.PART, superquiz_page_script_b.PART))
