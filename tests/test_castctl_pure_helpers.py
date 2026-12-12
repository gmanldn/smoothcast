"""Boundary pins for the pure castctl helpers that decide retries, identity and state.

Each assertion sits on an edge a one-token change would move: what is safe to retry,
which discovered receiver may be trusted by name or UUID, and what a status payload
proves about playback.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import castctl  # noqa: E402
from cast_contract import Device  # noqa: E402


def test_only_repeatable_commands_are_idempotent():
    safe = castctl._is_idempotent
    assert safe(("play",)) and safe(("pause",)) and safe(("stop",))
    assert safe(("seek", "30")) and not safe(("seek", "-5")) and not safe(("seek", "abc"))
    assert safe(("volume", "0")) and safe(("volume", "100"))
    assert not safe(("volume", "101")) and not safe(("volume", "abc"))
    assert safe(("volumemute", "true")) and safe(("volumemute", "false"))
    assert not safe(("volumemute", "x")) and not safe(("play", "x"))
    assert not safe(("seek", "1", "2")) and not safe(()) and not safe(("cast", "a.mp4"))


def test_a_host_is_resolved_only_for_a_unique_named_receiver_with_an_address():
    host = castctl.unique_discovered_host
    tv = Device("TV", "10.0.0.2")
    assert host("TV", [tv, Device("Other", "10.0.0.3")]) == "10.0.0.2"
    assert host("TV", [Device("TV", "10.0.0.2"), Device("TV", "10.0.0.9")]) is None
    assert host("TV", [Device("TV", ""), Device("TV", "10.0.0.2")]) == "10.0.0.2"
    assert host("TV", [Device("TV", "")]) is None
    assert host("TV", []) is None


def test_a_uuid_migrates_only_to_one_unambiguous_named_receiver():
    pick = castctl.uniquely_named_device
    tv = Device("TV", "10.0.0.2", uuid="u1")
    assert pick("u1", [tv, Device("Den", "10.0.0.3", uuid="u2")]) == tv
    assert pick("u1", [tv, Device("Den", "10.0.0.3", uuid="u1")]) is None  # same uuid twice
    assert pick("u1", [tv, Device("TV", "10.0.0.4", uuid="u2")]) is None  # name shared
    assert pick("u1", [Device("", "10.0.0.5", uuid="u1"), tv]) == tv      # nameless ignored
    assert pick("u1", [Device("", "10.0.0.5", uuid="u1")]) is None
    assert pick("", [Device("TV", "10.0.0.2", uuid="")]) is None          # no uuid, no match
    assert pick("u1", []) is None


def test_player_state_trusts_only_an_explicit_receiver_state():
    state = castctl.player_state
    assert state(None) == "OFFLINE" and state({}) == "OFFLINE"
    assert state({"volume_level": 0.5}) == "UNKNOWN" and state({"player_state": "x"}) == "UNKNOWN"
    for name in ("PLAYING", "BUFFERING", "PAUSED", "IDLE"):
        assert state({"player_state": name}) == name
    assert state({"player_state": " playing "}) == "PLAYING"
    assert castctl.is_playing({"player_state": "PLAYING"})
    assert castctl.is_playing({"player_state": "BUFFERING"})
    assert not castctl.is_playing({"player_state": "PAUSED"})
    assert not castctl.is_playing({"player_state": "IDLE"}) and not castctl.is_playing(None)


def test_seekable_needs_both_a_duration_and_a_position():
    seekable = castctl.is_seekable
    assert seekable({"duration": 100, "current_time": 0})
    assert not seekable({"duration": 100, "current_time": None}) and not seekable({"duration": 100})
    assert not seekable({"duration": 0, "current_time": 5}) and not seekable({"current_time": 5})
    assert not seekable(None) and not seekable({})


def test_volume_scale_and_mute_edges():
    percent = castctl.volume_percent
    assert percent({"volume_level": 1.0}) == 100 and percent({"volume_level": 0.5}) == 50
    assert percent({"volume_level": 0}) == 0 and percent({"volume_level": -5}) == 0
    assert percent({"volume_level": 150}) == 100 and percent({"volume_level": 100}) == 100
    assert percent({"volume_level": "x"}) is None and percent(None) is None
    assert castctl.volume_muted({"volume_muted": True}) is True
    assert castctl.volume_muted({"volume_muted": False}) is False
    assert castctl.volume_muted({}) is False and castctl.volume_muted(None) is False
