"""Room activity feed (#332): safe titles on events and human sentences in the page."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal
import portal_room


def room_with(titles):
    room = portal_room.PortalRoom()
    sam = room.join("Sam")
    room.remember(titles)
    return room, sam


def last(room):
    return room.events[-1]


def test_actions_and_votes_carry_the_remembered_title():
    room, sam = room_with({"a1": "Heat"})
    room.record(sam.id, "action", {"action": "queue_remove", "id": "a1"})
    assert last(room)["data"]["title"] == "Heat"
    room.vote(sam.id, "a1", True)
    assert last(room)["data"]["title"] == "Heat" and last(room)["data"]["voted"] is True
    room.record(sam.id, "action", {"action": "queue_remove", "id": "unknown"})
    assert "title" not in last(room)["data"]


def test_titles_survive_removal_from_the_queue_but_votes_are_pruned():
    room, sam = room_with({"a1": "Heat"})
    room.vote(sam.id, "a1", True)
    room.prune(set())
    assert room.votes == {} and room.titles == {"a1": "Heat"}


def test_paths_are_never_remembered_and_titles_are_clean_and_bounded():
    room, _ = room_with({"p": "/home/sam/Videos/heat.mkv", "w": "C:\\Users\\sam\\heat.mkv",
                         "h": "~/heat.mkv", "ok": "  Heat \n (1995)\t", "long": "x" * 500, "empty": "  "})
    assert set(room.titles) == {"ok", "long"}
    assert room.titles["ok"] == "Heat (1995)" and len(room.titles["long"]) == portal_room.MAX_TITLE


def test_title_memory_is_bounded_and_forgets_oldest():
    room = portal_room.PortalRoom()
    room.remember({f"i{n}": f"Film {n}" for n in range(portal_room.MAX_TITLES + 50)})
    assert len(room.titles) == portal_room.MAX_TITLES
    assert "i0" not in room.titles and f"i{portal_room.MAX_TITLES + 49}" in room.titles


def _line(prefix):
    return next(line for line in portal._HTML.splitlines() if line.startswith(prefix))


def test_page_renders_the_feed_incrementally_in_a_polite_live_region():
    html = portal._HTML
    assert 'role="log" aria-live="polite" aria-relevant="additions"' in html
    assert "const activityLines=new Map()" in html
    assert 'activity.replaceChildren()' not in html  # replacing would re-announce every line


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_sentences_and_relative_times_in_node():
    script = (_line("function describe(event){") + "\n" + _line("function ago(at){") + "\n"
              "const ev=(type,data)=>({type,data});"
              "const out=[describe(ev('action',{name:'Sam',action:'queue_remove',title:'Heat'})),"
              "describe(ev('action',{name:'Sam',action:'queue_clear'})),"
              "describe(ev('action',{name:'Ana',action:'weird_thing'})),"
              "describe(ev('voted',{name:'Ana',title:'Heat',voted:true})),"
              "describe(ev('voted',{name:'Ana',voted:false})),"
              "describe(ev('joined',{name:'Bo'})),describe(ev('mystery',{})),describe({type:'action'})];"
              "const now=Date.now();Date.now=()=>now;"
              "out.push(ago(now/1000-5),ago(now/1000-300),ago(NaN));console.log(JSON.stringify(out));")
    got = json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True,
                                    text=True, timeout=30).stdout)
    assert got[:8] == [
        "Sam removed \u201cHeat\u201d", "Sam cleared Up Next", "Ana used weird thing",
        "Ana voted for \u201cHeat\u201d", "Ana removed a vote from an item", "Bo joined",
        "Someone updated the room", "Someone used a control"]
    assert got[8:] == ["just now", "5 min ago", ""]


def test_page_offers_a_category_filter_for_the_activity_feed():
    html = portal._HTML
    assert 'id="activityFilter"' in html and 'aria-controls="activity"' in html
    for value in ("all", "playback", "queue", "people", "problems"):
        assert f'<option value="{value}">' in html
    assert 'id="activityEmpty"' in html


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_activity_filter_categories_in_node():
    script = (_line("function activityMatches(event,filter){") + "\n"
              "const ev=(type,data)=>({type,data});"
              "const events={pause:ev('action',{action:'play_pause',outcome:'confirmed'}),"
              "add:ev('action',{action:'queue_add_key'}),vote:ev('voted',{voted:true}),"
              "join:ev('joined',{}),refused:ev('action',{action:'seek',outcome:'rejected'}),"
              "timeout:ev('action',{action:'queue_play',outcome:'uncertain'}),odd:ev('mystery',{})};"
              "const out={};for(const f of ['all','playback','queue','people','problems','bogus'])"
              "out[f]=Object.keys(events).filter(k=>activityMatches(events[k],f));"
              "out.noFilter=activityMatches(events.odd);console.log(JSON.stringify(out));")
    got = json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True,
                                    text=True, timeout=30).stdout)
    assert got["all"] == ["pause", "add", "vote", "join", "refused", "timeout", "odd"]
    assert got["playback"] == ["pause", "refused"]
    assert got["queue"] == ["add", "vote", "timeout"]
    assert got["people"] == ["join"]
    assert got["problems"] == ["refused", "timeout"]
    assert got["bogus"] == [] and got["noFilter"] is True


def test_play_key_is_a_recorded_room_activity_action():
    import actions
    import room_activity
    assert "play_key" in actions.WEB_ACTIONS
    fields = room_activity.event_fields("action", {"action": "play_key"}, actor_name="Alice")
    assert fields["action"] == "play_key"


def _sound(room, person, setting, value):
    room.record(person.id, "sound", {"setting": setting, "value": value})


def _said(room):
    return [(e["data"]["name"], e["data"].get("setting"), e["data"].get("value"))
            for e in room.snapshot()["activity"] if e["type"] == "sound"]


def test_working_one_sound_control_is_one_entry_with_the_final_value():
    """#10302: a drag or repeated nudges must not fill the list."""
    now = [1000.0]
    room = portal_room.PortalRoom()
    room.wall_clock = lambda: now[0]
    sam, ana = room.join("Sam"), room.join("Ana")
    for value in ("+1 dB", "+1.5 dB", "+2 dB"):
        _sound(room, sam, "Bass", value)
        now[0] += 6  # within the window of the last change, however long the whole drag takes
    assert _said(room) == [("Sam", "Bass", "+2 dB")]
    assert room.events[-1]["seq"] == room.seq, "open pages redraw an entry only when its number is new"

    _sound(room, ana, "Bass", "0 dB")    # another person
    _sound(room, sam, "Mid", "-1 dB")    # another control
    now[0] += 30
    _sound(room, sam, "Bass", "+4 dB")   # another time
    assert _said(room) == [("Sam", "Bass", "+2 dB"), ("Ana", "Bass", "0 dB"),
                           ("Sam", "Mid", "-1 dB"), ("Sam", "Bass", "+4 dB")]


def test_repeated_lip_sync_presses_are_one_entry_and_a_refused_one_stays():
    room, sam = room_with({})
    for outcome in ("accepted", "accepted", "rejected", "accepted"):
        room.record(sam.id, "action", {"action": "audio_delay", "outcome": outcome, "reason": "conflict"})
    room.record(sam.id, "action", {"action": "audio_track", "outcome": "accepted"})
    room.record(sam.id, "action", {"action": "audio_track", "outcome": "accepted"})
    seen = [(e["data"]["action"], e["data"]["outcome"]) for e in room.events if e["type"] == "action"]
    assert seen == [("audio_delay", "rejected"), ("audio_delay", "accepted"),
                    ("audio_track", "accepted"), ("audio_track", "accepted")]


def test_a_sound_entry_carries_only_short_plain_words():
    room, sam = room_with({})
    room.record(sam.id, "sound", {"setting": "Bass", "value": "/home/sam/private.wav", "key": "strip_bass"})
    assert last(room)["data"] == {"name": "Sam", "setting": "Bass"}


def test_every_sound_setting_has_plain_words():
    import portal_audio_panel as audio
    import settings_catalog

    said = {(key, str(value)): audio.change_words(key, settings_catalog.validate_host_setting(key, value)[1])
            for key, value in (("strip_bass", "2"), ("strip_bass", "0"), ("strip_top", "-1.5"),
                               ("compressor_ratio", "3"), ("compressor_threshold_db", "-20"),
                               ("audio_sync_ms", "150"), ("eq_bypass", True), ("eq_preset", "warm_vocal"),
                               ("audio_loudness", "programme"), ("language_overrides", "some show: audio=fr"),
                               ("preferred_audio_languages", "fr"))}
    assert list(said.values()) == [
        ("Bass", "+2 dB"), ("Bass", "0 dB"), ("Top (treble)", "-1.5 dB"), ("Compressor ratio", "3:1"),
        ("Compressor threshold", "-20 dB"), ("Default lip-sync delay", "+150 ms"), ("Bypass EQ", "on"),
        ("EQ preset", "Warm vocal"), ("Loudness normalisation", "Programme (-16 LUFS)"),
        ("Per-series language overrides", ""), ("Preferred audio languages", "")]
    for key, value in settings_catalog.host_setting_values({}).items():
        if key in settings_catalog.AUDIO_KEYS:
            name, words = audio.change_words(key, value)
            assert name and "_" not in name + words, key


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_sound_sentences_in_node():
    script = (_line("function describe(event){") + "\n" + _line("function activityMatches(event,filter){") + "\n"
              "const s=(setting,value)=>({type:'sound',data:{name:'Sam',setting,value}});"
              "const a=action=>({type:'action',data:{name:'Sam',action}});"
              "console.log(JSON.stringify([describe(s('Bass','+2 dB')),describe(s('Bypass EQ','on')),"
              "describe(s('EQ bands')),describe({type:'sound'}),describe(a('audio_track')),describe(a('audio_delay')),"
              "activityMatches(s('Bass','0 dB'),'playback'),activityMatches(s('Bass','0 dB'),'queue')]));")
    got = json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True,
                                    text=True, timeout=30).stdout)
    assert got == ["Sam set Bass to +2 dB", "Sam turned Bypass EQ on", "Sam changed EQ bands",
                   "Someone changed the sound", "Sam changed the soundtrack", "Sam adjusted the lip-sync", True, False]
