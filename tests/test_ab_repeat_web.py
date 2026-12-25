"""Web A-B loop (#3060): shared pure marking, room command and status view. GTK-free."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import ab_repeat
import ab_repeat_marks
import actions
import portal_commands as commands
from cast_ab_repeat_ui import AbRepeatUiMixin

SESSION = "0" * 32


def test_marks_accept_valid_points_and_reject_invalid_ones_with_messages():
    loop = ab_repeat.ABRepeat()
    assert not ab_repeat_marks.mark_b(loop, 5.0, 60.0).ok  # B before A
    assert not ab_repeat_marks.mark_a(loop, None, 60.0).ok
    assert not ab_repeat_marks.mark_a(loop, 60.0, 60.0).ok  # at the end
    a = ab_repeat_marks.mark_a(loop, 12.0, 60.0)
    assert a.ok and "0:12" in a.message
    b = ab_repeat_marks.mark_b(loop, 30.0, 60.0)
    assert b.ok and "0:12" in b.message and "0:30" in b.message
    assert ab_repeat_marks.view(loop) == {
        "a": 12.0, "b": 30.0, "a_label": "A · 0:12", "b_label": "B · 0:30"}
    assert ab_repeat_marks.clear(loop).ok
    assert ab_repeat_marks.view(loop) == {
        "a": None, "b": None, "a_label": "Mark A", "b_label": "Mark B"}


def test_remarking_a_resets_b_label():
    loop = ab_repeat.ABRepeat()
    ab_repeat_marks.apply(loop, "mark_a", 1.0, 10.0)
    ab_repeat_marks.apply(loop, "mark_b", 5.0, 10.0)
    ab_repeat_marks.apply(loop, "mark_a", 2.0, 10.0)
    assert ab_repeat_marks.view(loop)["b_label"] == "Mark B"
    assert not ab_repeat_marks.apply(loop, "bogus", 1.0, 10.0).ok


def test_action_is_registered_for_the_room_and_fenced():
    assert actions.BY_ID["ab_repeat"].web == ("ab_repeat",)
    assert "ab_repeat" in commands.ACTIONS


def _parse(payload):
    return commands.parse_envelope({
        "client_id": "phone", "command_id": "c1", "expected_session_id": SESSION,
        "expected_revision": 1, "action": "ab_repeat", "payload": payload})


@pytest.mark.parametrize("op", ["mark_a", "mark_b", "clear"])
def test_envelope_accepts_each_operation(op):
    assert _parse({"op": op}).payload == {"op": op}


@pytest.mark.parametrize("payload", [{}, {"op": "loop"}, {"op": 1}, {"op": "clear", "x": 1}])
def test_envelope_rejects_malformed_payload(payload):
    with pytest.raises(commands.CommandError) as caught:
        _parse(payload)
    assert caught.value.status == 400


class Host(AbRepeatUiMixin):
    """The real mixin over a headless host: no buttons, no toolkit."""

    def __init__(self, position=10.0, duration=60.0):
        self._fence = commands.CommandFence()
        self._portal_fence = self._fence
        self._closing = False
        self.busy = False
        self.external = False
        self.session = None
        self._preview_path = "/m.mkv"
        self._preview_position = position
        self.media = SimpleNamespace(duration=duration)
        self.tracker = SimpleNamespace(duration=duration, value=lambda: position, known=True)
        self.ab_repeat = ab_repeat.ABRepeat()

    def _device(self):
        return "TV"


def _run(host, op):
    session_id, revision, _ = host._fence.snapshot()
    item = commands.MutationEnvelope("phone", "c" + op, session_id, revision, "ab_repeat", {"op": op})
    return commands.run_mutation(host, host._fence, item)


def test_room_command_marks_and_clears_without_desktop_buttons():
    host = Host(position=10.0)
    assert "starts at 0:10" in _run(host, "mark_a").message
    host._preview_position = 25.0
    assert "0:10–0:25" in _run(host, "mark_b").message
    assert (host.ab_repeat.start, host.ab_repeat.end) == (10.0, 25.0)
    assert _run(host, "clear").message == "A–B repeat cleared"
    assert host.ab_repeat.start is None and host.ab_repeat.end is None


def test_room_command_rejects_invalid_mark_with_409():
    host = Host(position=10.0)
    with pytest.raises(commands.CommandError) as caught:
        _run(host, "mark_b")  # no A yet
    assert caught.value.status == 409


def test_desktop_buttons_follow_room_marks():
    labels = {}
    host = Host(position=7.0)
    host.mark_a_button = SimpleNamespace(set_label=lambda v: labels.__setitem__("a", v))
    host.mark_b_button = SimpleNamespace(set_label=lambda v: labels.__setitem__("b", v))
    _run(host, "mark_a")
    assert labels == {"a": "A · 0:07", "b": "Mark B"}
    _run(host, "clear")
    assert labels == {"a": "Mark A", "b": "Mark B"}


def test_page_script_offers_three_buttons_wired_to_the_action():
    import portal_host_maintenance
    page = portal_host_maintenance.panel_html()
    # Built with createElement, never innerHTML (tests/test_portal_screen_page.py).
    for needle in ('abButton("Mark A"', 'abButton("Mark B"', 'abButton("Clear A–B"',
                   'markA.id="abMarkA";markB.id="abMarkB";clear.id="abClear";',
                   'box.append(markA,markB,clear)', 'act("ab_repeat"',
                   'send("mark_a")', 'send("mark_b")', 'send("clear")'):
        assert needle in page, needle


def test_page_offers_no_marks_to_a_host_without_loop_state():
    """A host without A-B state is offered no marks (#9600); the headless room has it (#9611)."""
    import portal_host_maintenance
    assert "ok=Boolean(shortcutState&&shortcutState.active&&ab)&&!busy" in portal_host_maintenance.panel_html()
