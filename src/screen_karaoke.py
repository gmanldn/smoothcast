"""Karaoke settings of one ``/screen``: what a remote may ask for, checked here (#9594).

They are state, not orders. An order waits in the screen's small mailbox, and a burst of presses
would push the film itself out of it. Every poll answers with all the settings instead, so a
screen that missed one, or was reloaded, has them right with the next. They belong to the song:
the next one starts at its own speed, in its own key.
"""
from __future__ import annotations

from dataclasses import dataclass, field

LIMITS = {
    "speed": (0.5, 1.5),    # times the song's own speed
    "key": (-6, 6),         # semitones; whole numbers
    "voice": (0, 100),      # how much of the recorded singer is left, in percent; whole numbers
    "words": (-5.0, 5.0),   # seconds that the lyrics show later than written
}
WHOLE = frozenset({"key", "voice"})
# Why a song keeps its key or, "singer", its recorded singer. The screen sends the short name only: its page is a guest's, and a guest's
# own words do not belong on everybody's phone. The screen's page shows the same sentences.
KEY_NOTES = {
    "browser": "The browser on this screen cannot change the key.",
    "converted": "The room converts this song while it plays, so the key cannot be changed.",
    "long": "The key can be changed for songs of up to 15 minutes.",
    "large": "This file is too large to change its key.",
    "unread": "The song could not be read again, so the key stays.",
    "sound": "The browser on this screen cannot take the sound out of this file, so the key stays.",
    "memory": "There is not enough memory to change the key of this song.",
    "refused": "The browser on this screen would not play the song in another key.",
    "singer": "The music without the singer could not be used, so the singer stays.",
}


def check(values: object) -> dict | None:
    """The settings in *values*, or None when any of them is unknown or out of range."""
    if not isinstance(values, dict) or not values or not LIMITS.keys() >= values.keys():
        return None
    for name, value in values.items():
        low, high = LIMITS[name]
        if isinstance(value, bool) or not isinstance(value, int if name in WHOLE else (int, float)):
            return None
        if not low <= value <= high:     # refuses NaN and infinity as well
            return None
    return {name: value if name in WHOLE else round(value, 2) for name, value in values.items()}


@dataclass
class Settings:
    values: dict = field(default_factory=dict)
    can: tuple[str, ...] = ()   # what the screen can change on this song
    why: str = ""               # and why not its key, one of KEY_NOTES
    rev: int = 0
    news: bool = False          # the screen has not been told yet

    def reset(self) -> None:
        """Another song, or none. The order that brings it wakes the screen."""
        self.values, self.can, self.why, self.rev, self.news = {}, (), "", self.rev + 1, False

    def order(self, values: object) -> tuple[int, str] | None:
        """Take a remote's change; otherwise the HTTP status and the reason."""
        wanted = check(values)
        if wanted is None:
            return 400, "That karaoke setting is not valid"
        if not set(self.can) >= wanted.keys():
            return 409, "That screen cannot change this for the song it is playing"
        self.values.update(wanted)
        self.rev, self.news = self.rev + 1, True
        return None

    def told(self) -> dict:
        """What the screen is sent with every poll."""
        self.news = False
        return {"rev": self.rev, "values": dict(self.values)}

    def report(self, said: object) -> None:
        """What the screen says it does. A report from before the newest change is left out."""
        if not isinstance(said, dict) or said.get("rev") != self.rev:
            return
        can, values = said.get("can"), check(said.get("values"))
        if isinstance(can, list) and values is not None:
            self.can, self.values = tuple(name for name in LIMITS if name in can), values
            why = said.get("why")
            self.why = why if isinstance(why, str) and why in KEY_NOTES and self._about(why) not in self.can else ""

    @staticmethod
    def _about(why: str) -> str:
        return "voice" if why == "singer" else "key"

    def public(self) -> dict:
        if not self.can:
            return {}
        note = {self._about(self.why) + "_note": KEY_NOTES[self.why]} if self.why else {}
        return {"karaoke": {"can": list(self.can), **self.values, **note}}
