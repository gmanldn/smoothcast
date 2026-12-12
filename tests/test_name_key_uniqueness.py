"""Names that look the same to a person must collide in rooms, residents and presets."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import resident_profiles
import rooms_zones
import speaker_presets
from name_key import name_key

LOOKALIKES = [
    ("Café", "Cafe\u0301"),                  # composed vs decomposed accent
    ("Straße", "STRASSE"),                   # case folding beyond ASCII lower()
    ("Kitchen", "Kitchen\u200b"),            # zero-width space
    ("Kitchen", "Kit\u2060chen"),            # word joiner
    ("Living Room", "Living   Room"),        # whitespace run
    ("Living Room", "living\u00a0room"),     # no-break space
    ("ΣΊΣΥΦΟΣ", "σίσυφος"),                  # final sigma
]


def test_name_key_folds_equivalent_names_and_keeps_different_ones_apart():
    for a, b in LOOKALIKES:
        assert name_key(a) == name_key(b), (a, b)
    assert name_key("Kitchen") != name_key("Kitchen 2")
    assert name_key("Café") != name_key("Cafe")
    assert name_key(None) == "" and name_key(7) == "7"


@pytest.mark.parametrize("first,second", LOOKALIKES)
def test_a_room_with_a_lookalike_name_is_refused(first, second, tmp_path):
    rooms = rooms_zones.Rooms(tmp_path / "rooms.json")
    assert rooms.add(first, "tv", 1.0) is not None
    assert rooms.add(second, "tv", 2.0) is None
    other = rooms.add("Other", "tv", 3.0)
    assert rooms.rename(other, second, 4.0) is False
    assert rooms.rename(other, "Other 2", 5.0) is True


@pytest.mark.parametrize("first,second", LOOKALIKES)
def test_a_resident_with_a_lookalike_name_is_refused(first, second, tmp_path):
    residents = resident_profiles.Residents(tmp_path / "residents.json")
    assert residents.add(first) is not None
    assert residents.add(second) is None
    other = residents.add("Other")
    assert residents.rename(other, second) is False
    assert residents.rename(other, "Other 2") is True


@pytest.mark.parametrize("first,second", LOOKALIKES)
def test_a_preset_with_a_lookalike_name_is_refused(first, second):
    entries = [{"room": "room1", "volume": 10}]
    presets, pid = speaker_presets.save([], first, entries, 1.0)
    assert pid is not None
    same, refused = speaker_presets.save(presets, second, entries, 2.0)
    assert refused is None and same == presets
    updated, pid2 = speaker_presets.save(presets, second, entries, 3.0, preset_id=pid)
    assert pid2 == pid and [p["name"] for p in updated] == [second]


def test_a_room_is_still_renamed_to_its_own_lookalike():
    rooms = rooms_zones.Rooms()
    rid = rooms.add("Café", "tv", 1.0)
    assert rooms.rename(rid, "Cafe\u0301", 2.0) is True
