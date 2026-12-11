"""Live master strip: Top/Mid/Bass tone plus Trim with an autogain-default mode (#5043).

The three band gains remain the ``tone_knobs`` authority (#346); this module adds the
master-level **Trim**, the autogain/manual **mode** and the revisioned per-room
**persistence** the Live strip needs (#5043, parent #5044). Every control is
-12..+12 dB, rounds to 0.1 dB and neutral state emits no filter, so the default
audio path stays byte-identical. This is pure: no GTK, portal or receiver I/O.
"""
from __future__ import annotations

import tone_knobs

BANDS = tone_knobs.BANDS
CONTROLS = (*BANDS, "trim")
LABELS = {"bass": "Bass", "mid": "Mid", "treble": "Top", "trim": "Trim"}
MODES = ("autogain", "manual")
DEFAULT_MODE = "autogain"
MIN_INTERVAL_S = tone_knobs.MIN_INTERVAL_S
_ALIASES = {"top": "treble"}


def clamp(value) -> float:
    """One bounded 0.1 dB step; anything malformed becomes neutral."""
    return tone_knobs.clamp(value)


def canonical(control) -> str | None:
    """Canonical control name, accepting the Live screen's ``top`` for ``treble``."""
    name = _ALIASES.get(control, control)
    return name if name in CONTROLS else None


def normalize(state) -> dict[str, float]:
    """Four bounded controls in Bass/Mid/Top/Trim order; unknown keys are ignored."""
    raw = state if isinstance(state, dict) else {}
    values = {b: 0.0 for b in BANDS}
    values["trim"] = 0.0
    for key, value in raw.items():
        name = canonical(key)
        if name is not None:
            values[name] = clamp(value)
    return values


def mode_of(state) -> str:
    mode = state.get("mode") if isinstance(state, dict) else None
    return mode if mode in MODES else DEFAULT_MODE


def is_neutral(state) -> bool:
    return all(v == 0.0 for v in normalize(state).values())


def filter_args(state) -> list[str]:
    """['-af', chain] or [] when neutral: tone bands, master Trim, headroom limiter."""
    values = normalize(state)
    parts = tone_knobs.band_filters(values)
    if values["trim"] != 0.0:
        parts.append(f"volume={values['trim']}dB")
    if not parts:
        return []
    if any(v > 0 for v in values.values()):
        parts.append(tone_knobs.LIMITER)                        # ~ -1 dBFS ceiling
    return ["-af", ",".join(parts)]


def compose(state, tenband_active: bool) -> tuple[list[str], str]:
    """Filter args plus a note; never double-filter with the 10-band EQ."""
    if is_neutral(state):
        return [], ""
    if tenband_active:
        return [], "Tone knobs are off while the 10-band equaliser is on."
    return filter_args(state), ""


class Room:
    """Revisioned master-strip state; one owner, persisted per room across restart."""

    def __init__(self) -> None:
        self.gains = tone_knobs.normalize(None)
        self.trim = 0.0
        self.mode = DEFAULT_MODE
        self.revision = 0
        self._last: dict[str, float] = {}

    def set(self, control, value, expected_revision: int, now: float) -> tuple[bool, str]:
        name = canonical(control)
        if name is None:
            return False, "Unknown control."
        if expected_revision != self.revision:
            return False, "Someone else changed this. Showing the latest."
        if now - self._last.get(name, -1e9) < MIN_INTERVAL_S:
            return False, "Too fast."
        new = clamp(value)
        current = self.trim if name == "trim" else self.gains[name]
        if new != current:
            if name == "trim":
                self.trim = new
            else:
                self.gains[name] = new
            self.mode = "manual"        # the first manual change leaves autogain
            self.revision += 1
        self._last[name] = now
        return True, ""

    def set_mode(self, mode, expected_revision: int) -> tuple[bool, str]:
        if mode not in MODES:
            return False, "Unknown mode."
        if expected_revision != self.revision:
            return False, "Someone else changed this. Showing the latest."
        if mode != self.mode:
            self.mode = mode
            self.revision += 1
        return True, ""

    def reset(self) -> None:
        self.gains = tone_knobs.normalize(None)
        self.trim = 0.0
        self.mode = DEFAULT_MODE
        self.revision += 1

    def is_neutral(self) -> bool:
        return tone_knobs.is_neutral(self.gains) and self.trim == 0.0

    def snapshot(self) -> dict:
        """Durable per-room state: mode, revision, Trim and the three band gains."""
        return {"mode": self.mode, "revision": self.revision,
                "trim": self.trim, "gains": dict(self.gains)}

    @classmethod
    def restore(cls, data) -> Room:
        """Rebuild from persisted state; junk or absent data falls back to defaults."""
        room = cls()
        if not isinstance(data, dict):
            return room
        room.gains = tone_knobs.normalize(data.get("gains"))
        room.trim = clamp(data.get("trim", 0.0))
        room.mode = mode_of(data)
        revision = data.get("revision")
        if isinstance(revision, int) and not isinstance(revision, bool) and revision > 0:
            room.revision = revision
        return room
