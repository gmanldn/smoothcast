"""Skip intro from chapter names: the rule, the published state and the setting (#9330)."""
from __future__ import annotations

import math
import types

import pytest

import config_defaults
import settings_catalog
import skip_segments

HOUR = 3600.0


def ch(title, start, end):
    return {"title": title, "start": start, "end": end}


# (name, chapters, duration, expected [(kind, start, end)])
CASES = [
    ("plain intro", [ch("Cold open", 0, 60), ch("Intro", 60, 150), ch("Part 1", 150, 1500)], 1500, [("intro", 60, 150)]),
    ("opening", [ch("Opening", 0, 90), ch("Episode", 90, 1400)], 1400, [("intro", 0, 90)]),
    ("anime OP", [ch("Prologue", 0, 100), ch("OP", 100, 190), ch("A", 190, 1420)], 1420, [("intro", 100, 190)]),
    ("title sequence", [ch("Title Sequence", 30, 75), ch("Act 1", 75, 2700)], 2700, [("intro", 30, 75)]),
    ("titles", [ch("Titles", 0, 45), ch("Film", 45, 6000)], 6000, [("intro", 0, 45)]),
    ("theme", [ch("Theme", 20, 80), ch("Show", 80, 1300)], 1300, [("intro", 20, 80)]),
    ("upper case and spaces", [ch("  INTRO  ", 0, 30), ch("x", 30, 1200)], 1200, [("intro", 0, 30)]),
    ("numbered", [ch("Intro 2", 10, 70), ch("x", 70, 1200)], 1200, [("intro", 10, 70)]),
    ("bracketed", [ch("[Opening]", 0, 88), ch("x", 88, 1300)], 1300, [("intro", 0, 88)]),
    ("french", [ch("Générique", 0, 60), ch("x", 60, 2600)], 2600, [("intro", 0, 60)]),
    ("german", [ch("Vorspann", 0, 50), ch("x", 50, 2600)], 2600, [("intro", 0, 50)]),
    ("spanish", [ch("Introducción", 0, 50), ch("x", 50, 2600)], 2600, [("intro", 0, 50)]),
    ("italian", [ch("Sigla", 0, 95), ch("x", 95, 2600)], 2600, [("intro", 0, 95)]),
    ("japanese", [ch("オープニング", 60, 150), ch("x", 150, 1420)], 1420, [("intro", 60, 150)]),
    ("recap then intro", [ch("Recap", 0, 40), ch("Intro", 40, 100), ch("x", 100, 2600)], 2600,
     [("recap", 0, 40), ("intro", 40, 100)]),
    ("previously on", [ch("Previously on", 0, 55), ch("x", 55, 2600)], 2600, [("recap", 0, 55)]),
    ("exactly 15 s", [ch("Intro", 0, 15), ch("x", 15, 1200)], 1200, [("intro", 0, 15)]),
    ("exactly 180 s", [ch("Intro", 0, 180), ch("x", 180, 1200)], 1200, [("intro", 0, 180)]),
    ("starts exactly at 20%", [ch("x", 0, 200), ch("Intro", 200, 260), ch("y", 260, 1000)], 1000, [("intro", 200, 260)]),
    # Must not match.
    ("too short", [ch("Intro", 0, 14), ch("x", 14, 1200)], 1200, []),
    ("too long", [ch("Intro", 0, 181), ch("x", 181, 1200)], 1200, []),
    ("starts after 20%", [ch("x", 0, 400), ch("Intro", 400, 460), ch("y", 460, 1200)], 1200, []),
    ("credits are not offered", [ch("x", 0, 1100), ch("Credits", 1100, 1200)], 1200, []),
    ("ending named early is not offered", [ch("Ending", 0, 60), ch("x", 60, 1200)], 1200, []),
    ("ordinary names", [ch("Chapter 1", 0, 300), ch("Chapter 2", 300, 1200)], 1200, []),
    ("intro as part of a longer title", [ch("Introducing the family", 0, 60), ch("x", 60, 1200)], 1200, []),
    ("operation is not OP", [ch("Operation", 0, 60), ch("x", 60, 1200)], 1200, []),
    ("no chapters", [], 1200, []),
    ("unknown duration", [ch("Intro", 0, 60)], 0, []),
    ("endless duration", [ch("Intro", 0, 60)], math.inf, []),
    ("not-a-number duration", [ch("Intro", 0, 60)], math.nan, []),
    ("duration is text", [ch("Intro", 0, 60)], "soon", []),
    ("backwards chapter", [ch("Intro", 60, 20), ch("x", 60, 1200)], 1200, []),
    ("chapter past the end", [ch("Intro", 0, 60)], 30, []),
    ("hostile fields", [ch("Intro", "soon", None), ch(None, 0, 60), {"start": 0, "end": 60}], 1200, []),
    ("not-a-number chapter", [ch("Intro", math.nan, 60)], 1200, []),
]


@pytest.mark.parametrize("name,chapters,duration,expected", CASES, ids=[c[0] for c in CASES])
def test_chapter_lists_offer_exactly_the_expected_skip_marks(name, chapters, duration, expected):
    marks = skip_segments.for_playback(chapters, duration)
    assert [(m["kind"], m["start"], m["end"]) for m in marks] == expected
    for mark in marks:
        assert mark["label"] == {"intro": "Skip intro", "recap": "Skip recap"}[mark["kind"]]
        assert set(mark) == {"kind", "label", "start", "end"}


def test_the_table_is_large_and_includes_refusals():
    assert len(CASES) >= 25
    assert sum(1 for case in CASES if not case[3]) >= 10


def test_chapter_objects_from_the_probe_work_like_dicts():
    chapters = (types.SimpleNamespace(start=0.0, end=62.5, title="Intro"),
                types.SimpleNamespace(start=62.5, end=1300.0, title="Chapter 2"))
    assert skip_segments.for_playback(chapters, 1300.0) == [
        {"kind": "intro", "label": "Skip intro", "start": 0.0, "end": 62.5}]


def test_at_most_four_marks_and_a_bounded_scan():
    many = [ch("Intro", i * 20, i * 20 + 16) for i in range(9)] + [ch("x", 180, 9000)]
    assert len(skip_segments.for_playback(many, 9000)) == 4
    flood = [ch("Chapter", i, i + 1) for i in range(600)] + [ch("Intro", 600, 660)]
    assert skip_segments.for_playback(flood, 100000) == []     # beyond the 512-chapter scan


def test_the_button_rule_agrees_with_the_published_marks():
    marks = skip_segments.for_playback([ch("Intro", 60, 150), ch("x", 150, 1500)], 1500)
    assert skip_segments.button(marks, 59.9) is None
    assert skip_segments.button(marks, 60.0)["target"] == 150
    assert skip_segments.button(marks, 148.9)["label"] == "Skip intro"
    assert skip_segments.button(marks, 149.1) is None           # the last second is not worth a press


def _published(external, auto, chapters=None):
    import portal_room_core

    class Snapshot:
        state = None

        def publish(self, state):
            self.state = state

    class Reader:
        def get(self, *_args):
            return None

    if chapters is None:
        chapters = (types.SimpleNamespace(start=0.0, end=60.0, title="Cold open"),
                    types.SimpleNamespace(start=60.0, end=150.0, title="Intro"),
                    types.SimpleNamespace(start=150.0, end=1500.0, title="Part 1"))
    host = types.SimpleNamespace(
        _portal_status=Snapshot(), _closing=False, _portal=None, external=external,
        media=types.SimpleNamespace(duration=1500.0, chapters=chapters),
        cfg={"skip_intro_auto": auto}, device_info={}, _portal_health_reader=Reader(),
        _external_duration_label=None,
        _portal_handle=lambda action, payload: {"active": True, "position": 70.0})
    portal_room_core.publish_status(host)
    assert host._portal_status.state is not None
    return host._portal_status.state


def test_room_status_publishes_marks_for_our_own_cast():
    state = _published(external=False, auto=False)
    assert state["skip_marks"] == [{"kind": "intro", "label": "Skip intro", "start": 60.0, "end": 150.0}]
    assert state["skip_auto"] is False
    assert _published(external=False, auto=True)["skip_auto"] is True
    assert _published(external=False, auto="yes")["skip_auto"] is False     # only a real True turns it on


def test_room_status_offers_nothing_for_external_playback_or_plain_chapters():
    other = _published(external=True, auto=True)
    assert "skip_marks" not in other and "skip_auto" not in other and "chapters" not in other
    plain = _published(external=False, auto=True, chapters=(
        types.SimpleNamespace(start=0.0, end=700.0, title="Chapter 1"),
        types.SimpleNamespace(start=700.0, end=1500.0, title="Chapter 2")))
    assert len(plain["chapters"]) == 2 and "skip_marks" not in plain and "skip_auto" not in plain


def test_automatic_skip_is_a_shared_web_setting_that_defaults_off():
    control = settings_catalog.HOST_CONTROLS["skip_intro_auto"]
    assert control["kind"] == "boolean" and control["default"] is False and control["web_only"] is True
    assert config_defaults.DEFAULTS["skip_intro_auto"] is False
    assert "skip_intro_auto" not in settings_catalog.HOST_ADMIN_KEYS


def test_daemon_status_publishes_the_loaded_files_marks_and_one_press_seeks_once(tmp_path):
    """The web product is served by the daemon, not the legacy cast_host (#9330)."""
    import headless_owner
    import headless_portal
    from test_headless_owner import FakeReceiver

    film = str(tmp_path / "a.mkv")
    info = types.SimpleNamespace(duration=1500.0, title="", chapters=(
        types.SimpleNamespace(start=0.0, end=60.0, title="Cold open"),
        types.SimpleNamespace(start=60.0, end=150.0, title="Intro"),
        types.SimpleNamespace(start=150.0, end=1500.0, title="Part 1")))
    receiver = FakeReceiver()
    loaded = [info]
    receiver.preview_media = lambda media: loaded[0] if media == film else None
    host = headless_portal.HeadlessPortalHost(headless_owner.HeadlessOwner(port=receiver),
                                              cfg={"skip_intro_auto": True}, save=lambda cfg: None)
    assert "skip_marks" not in host.status() and "chapters" not in host.status()  # idle
    host._enqueue([film])
    host._portal_queue_action("queue_play", {"id": host._portal_queue_status()[0]["id"]})

    state = host.status()
    assert state["skip_marks"] == [{"kind": "intro", "label": "Skip intro", "start": 60.0, "end": 150.0}]
    assert state["skip_auto"] is True
    assert [c["title"] for c in state["chapters"]] == ["Cold open", "Intro", "Part 1"]
    host._portal_handle("seek", {"value": state["skip_marks"][0]["end"]})
    assert [call for call in receiver.calls if call[0] == "seek"] == [("seek", 150.0)]

    loaded[0] = None  # nothing verified about the loaded file: offer nothing
    assert not {"chapters", "skip_marks", "skip_auto"} & set(host.status())
