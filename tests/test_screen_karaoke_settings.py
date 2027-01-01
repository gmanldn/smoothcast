"""Karaoke settings of a screen from a remote: checked, never in the film's way, forgotten with the song (#9594)."""
from __future__ import annotations

import math

import pytest

import portal_screens as screens
import screen_karaoke
from test_portal_screens import make, play
from test_portal_screens_http import Rig

ALL = list(screen_karaoke.LIMITS)


def ready(registry, can=ALL, **values):
    """A screen that plays a song and has said what it can change."""
    screen = make(registry)
    play(registry, screen)
    says(registry, screen, can, **values)
    return screen


def says(registry, screen, can=ALL, rev=None, **values):
    registry.report(screen.id, screen.owner_key, {
        "state": "playing", "position": 5, "play_seq": screen.play_seq, "ack": screen.seq,
        "karaoke": {"rev": screen.karaoke.rev if rev is None else rev, "can": can, "values": values or {"speed": 1}}})


def poll(registry, screen, since=None):
    return registry.poll(screen.id, screen.owner_key, screen.seq if since is None else since)


@pytest.mark.parametrize("value", [
    {"key": 7}, {"key": -7}, {"key": 1.0}, {"key": True}, {"key": "1"}, {"key": None}, {"speed": math.nan}, {"speed": math.inf},
    {"speed": .4}, {"speed": 1.6}, {"voice": 101}, {"voice": -1}, {"voice": 50.5}, {"words": 5.1}, {"words": False},
    {"speed": 10**400}, {"microphone": True}, {"key": 1, "url": "x"}, {}, [], "key", 3, None])
def test_only_known_settings_in_range_are_taken(value):
    registry = screens.ScreenRegistry()
    screen = ready(registry)
    before = dict(screen.karaoke.values), screen.karaoke.rev
    with pytest.raises(screens.ScreenError) as refused:
        registry.command(screen.id, "karaoke", value=value)
    assert refused.value.status == 400
    assert (screen.karaoke.values, screen.karaoke.rev) == before


def test_many_presses_never_push_the_film_out_or_start_it_again():
    registry = screens.ScreenRegistry()
    screen = ready(registry)
    seq = screen.seq
    for step in range(40):
        registry.command(screen.id, "karaoke", value={"key": step % 7})
    registry.command(screen.id, "karaoke", value={"speed": .85})
    answer = poll(registry, screen, since=seq)
    assert answer["orders"] == [] and "resync" not in answer and answer["seq"] == seq
    assert answer["karaoke"]["values"] == {"speed": .85, "key": 39 % 7}


def test_a_waiting_screen_hears_of_a_change_once():
    registry = screens.ScreenRegistry()
    screen = ready(registry)
    poll(registry, screen)
    registry.command(screen.id, "karaoke", value={"key": 2})
    assert screen.karaoke.news
    first = poll(registry, screen)["karaoke"]
    assert not screen.karaoke.news
    assert poll(registry, screen)["karaoke"] == first     # a lost answer is made good by the next


def test_a_report_from_before_the_change_does_not_undo_it():
    registry = screens.ScreenRegistry()
    screen = ready(registry)
    old = screen.karaoke.rev
    registry.command(screen.id, "karaoke", value={"key": 2})
    says(registry, screen, rev=old, key=0)
    assert screen.public(0)["karaoke"]["key"] == 2
    says(registry, screen, key=3)           # somebody at the screen itself went on
    assert screen.public(0)["karaoke"]["key"] == 3


def test_the_next_song_and_a_stop_forget_them():
    registry = screens.ScreenRegistry()
    screen = ready(registry, key=2, speed=.8)
    old = screen.karaoke.rev
    play(registry, screen)
    assert "karaoke" not in screen.public(0)
    assert poll(registry, screen, since=screen.seq - 1)["karaoke"]["values"] == {}
    says(registry, screen, rev=old, key=2)
    assert "karaoke" not in screen.public(0)
    says(registry, screen, key=1)
    registry.command(screen.id, "stop")
    assert "karaoke" not in screen.public(0)
    with pytest.raises(screens.ScreenError) as refused:
        registry.command(screen.id, "karaoke", value={"key": 1})
    assert refused.value.status == 409


def test_a_reloaded_screen_gets_them_back():
    registry = screens.ScreenRegistry()
    screen = ready(registry)
    registry.command(screen.id, "karaoke", value={"key": -3})
    registry.register(screen.owner_key, "p", "TV", ["video/mp4"], claim=screen.id)
    answer = poll(registry, screen, since=0)
    assert [order["kind"] for order in answer["orders"]] == ["play"]
    assert answer["karaoke"]["values"]["key"] == -3


def test_a_screen_is_only_asked_for_what_it_can_do():
    registry = screens.ScreenRegistry()
    screen = ready(registry, can=["speed", "microphone", 7])
    assert screen.public(0)["karaoke"]["can"] == ["speed"]
    with pytest.raises(screens.ScreenError) as refused:
        registry.command(screen.id, "karaoke", value={"speed": 1.1, "key": 1})
    assert refused.value.status == 409 and screen.karaoke.values == {"speed": 1}


def test_everybody_is_told_why_the_key_stays_but_never_in_a_guests_own_words():
    registry = screens.ScreenRegistry()
    screen = ready(registry, can=["speed"])

    def told(why, can=("speed",)):
        registry.report(screen.id, screen.owner_key, {"state": "playing", "position": 1, "play_seq": screen.play_seq, "karaoke": {
            "rev": screen.karaoke.rev, "can": list(can), "values": {"speed": 1}, "why": why}})
        return screen.public(0)["karaoke"].get("key_note")

    assert told("long") == "The key can be changed for songs of up to 15 minutes."
    assert told("long", can=("speed", "key")) is None       # it can after all
    for strange in ("Send me money", "", None, 7, ["long"], {"long": 1}):
        assert told(strange) is None
    assert told("singer") is None and screen.public(0)["karaoke"]["voice_note"].startswith("The music without the singer")
    told("sound")
    registry.command(screen.id, "stop")
    assert screen.karaoke.why == ""


def test_one_command_id_is_one_change():
    registry = screens.ScreenRegistry()
    screen = ready(registry)
    first = registry.command(screen.id, "karaoke", value={"key": 1}, command_id="a")
    rev = screen.karaoke.rev
    assert registry.command(screen.id, "karaoke", value={"key": 1}, command_id="a") == first
    assert screen.karaoke.rev == rev
    with pytest.raises(screens.ScreenError) as refused:
        registry.command(screen.id, "karaoke", value={"key": 2}, command_id="a")
    assert refused.value.status == 409


@pytest.mark.parametrize("said", [None, 5, [], {"rev": 0}, {"rev": True, "can": [], "values": {}}, {"rev": 1, "can": "speed", "values": {"speed": 1}}])
def test_a_strange_report_changes_nothing_but_progress_still_counts(said):
    registry = screens.ScreenRegistry()
    screen = ready(registry)
    kept = dict(screen.karaoke.values)
    registry.report(screen.id, screen.owner_key, {"state": "playing", "position": 9, "play_seq": screen.play_seq, "karaoke": said})
    assert screen.position == 9 and screen.karaoke.values == kept


def test_a_guest_may_steer_and_a_guest_who_may_only_look_may_not(tmp_path):
    rig = Rig(tmp_path)
    try:
        import room_policy
        cookie, csrf = rig.login("Guest")
        for session in rig.server._sessions.values():
            session.is_host = False     # a phone elsewhere in the house, not this computer
        screen_id = rig.register(cookie, csrf)["id"]
        screen = rig.server.screens.get(screen_id)
        play(rig.server.screens, screen)
        says(rig.server.screens, screen)
        path = f"/api/screens/{screen_id}/command"
        assert rig.request("POST", path, {"action": "karaoke", "value": {"key": 1}}, cookie=cookie, csrf=csrf)[0] == 202
        room_policy.save(rig.server.capability_policy_path, "view_only")
        assert rig.request("POST", path, {"action": "karaoke", "value": {"key": 2}}, cookie=cookie, csrf=csrf)[0] == 403
        assert screen.karaoke.values["key"] == 1
    finally:
        rig.close()
