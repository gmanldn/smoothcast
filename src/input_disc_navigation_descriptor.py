"""Pure disc navigation semantics descriptor (Refs #8199, parent #8178).

Describes DVD/Blu-ray/CD title, chapter and angle selection as an immutable
descriptor. Unencrypted media only; explicit user consent is required before
any device or image read. No device access or I/O happens here.
"""
from __future__ import annotations

from dataclasses import dataclass

_KINDS = {
    # kind: (has_chapters, has_angles, max_title, max_chapter, max_angle)
    "dvd": (True, True, 99, 999, 9),
    "bluray": (True, True, 999, 999, 9),
    "dvdsimple": (True, True, 99, 999, 9),  # DVD without menus, same title/chapter model
    "cdda": (False, False, 99, 1, 1),
    "vcd": (False, False, 99, 1, 1),
}


@dataclass(frozen=True)
class DiscNavigation:
    kind: str
    title: int
    chapter: int
    angle: int
    has_chapters: bool
    has_angles: bool
    seekable: bool = True
    live: bool = False

    def label(self) -> str:
        if not self.has_chapters:
            return f"{self.kind} track {self.title}"
        return f"{self.kind} title {self.title} chapter {self.chapter} angle {self.angle}"


@dataclass(frozen=True)
class DiscNavigationResult:
    navigation: "DiscNavigation | None"
    reason: str

    @property
    def ok(self) -> bool:
        return self.navigation is not None


def _int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def describe_disc_navigation(
    kind: str,
    title: int = 1,
    chapter: int = 1,
    angle: int = 1,
    *,
    encrypted: bool = False,
    consent: bool = False,
) -> DiscNavigationResult:
    """Validate a disc selection; returns a descriptor or a denial reason. Never raises."""
    spec = _KINDS.get(str(kind or "").strip().lower())
    if spec is None:
        return DiscNavigationResult(None, f"unsupported disc kind {kind!r}")
    if encrypted:
        return DiscNavigationResult(None, "encrypted discs are not supported")
    if not consent:
        return DiscNavigationResult(None, "disc access requires explicit user consent")
    has_chapters, has_angles, max_t, max_c, max_a = spec
    t, c, a = _int(title), _int(chapter), _int(angle)
    if t is None or not 1 <= t <= max_t:
        return DiscNavigationResult(None, "title out of range")
    if c is None or not 1 <= c <= max_c:
        return DiscNavigationResult(None, "chapter out of range")
    if a is None or not 1 <= a <= max_a:
        return DiscNavigationResult(None, "angle out of range")
    return DiscNavigationResult(DiscNavigation(str(kind).strip().lower(), t, c, a, has_chapters, has_angles), "ok")
