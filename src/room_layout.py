"""One layout model for the web room front page (#709, #708).

Every glanceable section is declared once with its user-facing title and the web
element that renders it. GTK-free: the desktop window, and the GTK builders that
used to mirror these sections, were retired with the GTK cutover (#2007).
``tests/test_room_layout.py`` fails when the web room loses a section.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Section:
    key: str
    title: str      # the one name both surfaces show
    question: str   # what the user is asking when they look here
    web_id: str     # element id in the portal page


# Glance order: what is playing, where, what is next, who is here.
FRONT_PAGE = (
    Section("now_playing", "Now playing", "What is playing, and where?",
            "playback"),
    Section("targets", "Devices", "Which screen will it go to?",
            "quickCastCard"),
    Section("queue", "Up next", "What plays after this?",
            "queuePanel"),
    Section("people", "People", "Who is here and what can they do?",
            "peoplePanel"),
)
# Diagnostics are disclosed on demand, never on the front page.
DISCLOSED = (
    Section("details", "Details", "Why is it behaving like this?",
            "advancedPanel"),
    Section("mesh", "Mesh", "Which computers are connected, and how?",
            "meshDetails"),
)


def keys() -> tuple[str, ...]:
    return tuple(section.key for section in FRONT_PAGE + DISCLOSED)
