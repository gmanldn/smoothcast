"""A queued YouTube video survives a daemon restart: status only, never a LOAD (#9575)."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

import cast_receiver_port
import headless_owner
import headless_state
import native_youtube as yt
import receiver_watch as rw
import youtube_captions
from test_ring1_native_youtube import ITEM, OTHER, Status, status

SECOND = "sc-youtube:" + "B" * 11
FILM = 600.0


def at(position, state="PLAYING", **extra):
    return status(state, current_time=position, duration=FILM, **extra)


class Feed(Status):
    seed = rw.ReceiverStatus.seed

    def start(self, device):
        self.device = device


class TV:
    """What the receiver reports; records everything that would change it."""

    def __init__(self, info):
        self.info, self.commands = info, []
        self.autoplay_off = []  # casts asked to stop autoplaying

    def port(self, monkeypatch, address="127.0.0.1:8009"):
        port = cast_receiver_port.CastReceiverPort(address)

        def attach():
            port._device = "tv"
            return "tv"

        monkeypatch.setattr(port, "_attach", attach)
        monkeypatch.setattr(port, "_connect", attach)
        monkeypatch.setattr(port, "_own_backend", lambda _name: lambda *a, **k: self.info)
        monkeypatch.setattr(port, "load", lambda *a, **k: self.commands.append(("load", *a)) or True)
        monkeypatch.setattr(port, "_command", lambda *a: self.commands.append(a) or True)
        port._cast = SimpleNamespace(quit_app=lambda: self.commands.append(("quit_app",)))
        monkeypatch.setattr(youtube_captions, "disable_autoplay", self.autoplay_off.append)
        return port


def daemon(tmp_path, port=None):
    """A freshly started core over the profile in ``tmp_path``."""
    statuses = []
    owner = headless_owner.HeadlessOwner(
        status=lambda cb: statuses.append(Feed(cb)) or statuses[-1])
    checkpoint = headless_state.QueueCheckpoint(owner, tmp_path / "room-checkpoint.json")
    checkpoint.restore()
    if port is not None:
        assert owner.attach(port)
    return owner, checkpoint, statuses


def playing_before_restart(tmp_path, monkeypatch):
    tv = TV(at(100))
    port = tv.port(monkeypatch)
    owner, checkpoint, _ = daemon(tmp_path, port)
    for item in (ITEM, SECOND):
        assert owner.handle("queue.add", {"media": item})["accepted"]
    port._youtube_item, port._youtube_session = ITEM, yt.session(tv.info)
    port.note_length(ITEM, FILM)
    for command in ({"kind": "claim", "receiver": port.name}, {"kind": "play", "item": ITEM}):
        owner._send(command.pop("kind"), **command)
    checkpoint.save()
    marker = json.loads((tmp_path / "youtube-playing.json").read_text())
    assert marker["item"] == ITEM and marker["app_session"] == "receiver-1"
    assert marker["media_session"] == "1" and marker["known"] == FILM
    return tv


def restart(tmp_path, monkeypatch, tv, info, **port_args):
    tv.info, tv.commands, tv.autoplay_off = info, [], []
    port = tv.port(monkeypatch, **port_args)
    owner, checkpoint, statuses = daemon(tmp_path, port)
    followed = checkpoint.resume_playback()
    return owner, checkpoint, statuses, followed


def state(owner):
    playback = owner.snapshot()["playback"]
    return playback["status"], playback["item"]


@pytest.mark.parametrize("info, shown", [
    (at(200), "playing"), (at(200, "PAUSED"), "paused"), (at(200, media=7), "playing"),
    (at(200, "BUFFERING"), "playing"),
])
def test_the_video_still_on_the_tv_is_followed_without_a_load(tmp_path, monkeypatch, info, shown):
    tv = playing_before_restart(tmp_path, monkeypatch)
    owner, _, statuses, followed = restart(tmp_path, monkeypatch, tv, info)
    assert followed and state(owner) == (shown, ITEM) and tv.commands == []
    assert statuses[0].watch.item == ITEM
    assert (tmp_path / "youtube-playing.json").exists()
    assert len(tv.autoplay_off) == 1 and hasattr(tv.autoplay_off[0], "quit_app")  # this port's cast


def test_the_reattached_video_hands_on_to_the_queue_when_it_ends(tmp_path, monkeypatch):
    tv = playing_before_restart(tmp_path, monkeypatch)
    owner, _, statuses, _ = restart(tmp_path, monkeypatch, tv, at(595))
    statuses[0].watch.feed(status(video=OTHER, media=2, current_time=0.0, duration=200.0))
    assert state(owner)[1] == SECOND and tv.commands == [("load", SECOND)]


def test_a_video_that_ended_while_down_waits_for_next(tmp_path, monkeypatch):
    tv = playing_before_restart(tmp_path, monkeypatch)
    ended = at(FILM, "IDLE", idle_reason="FINISHED")
    owner, _, statuses, followed = restart(tmp_path, monkeypatch, tv, ended)
    statuses[0].watch.feed(ended)
    assert followed and state(owner) == ("paused", ITEM) and tv.commands == []
    assert len(tv.autoplay_off) == 1  # its up-next may still be counting down
    assert owner.step(1)["accepted"] and tv.commands == [("load", SECOND)]


@pytest.mark.parametrize("info", [
    status(video=OTHER), at(10, receiver="receiver-2"), {"app_id": "CC1AD845"}, None,
], ids=["other video", "other app session", "other app", "unreadable"])
def test_anything_else_on_the_tv_is_left_alone_and_the_marker_dropped(tmp_path, monkeypatch, info):
    tv = playing_before_restart(tmp_path, monkeypatch)
    monkeypatch.setattr(cast_receiver_port.CastReceiverPort, "read_youtube",
                        _no_wait(cast_receiver_port.CastReceiverPort.read_youtube))
    owner, _, statuses, followed = restart(tmp_path, monkeypatch, tv, info)
    assert not followed and state(owner)[0] == "idle" and tv.commands == []
    assert tv.autoplay_off == []  # never another app's, or another video's
    assert statuses == [] or statuses[0].watch.item is None
    assert not (tmp_path / "youtube-playing.json").exists()


def _no_wait(read):
    return lambda self, video, session: read(self, video, session, wait=lambda _s: None)


@pytest.mark.parametrize("spoil", ["old", "receiver", "garbage"])
def test_a_stale_foreign_or_broken_marker_is_never_followed(tmp_path, monkeypatch, spoil):
    tv = playing_before_restart(tmp_path, monkeypatch)
    path = tmp_path / "youtube-playing.json"
    marker = json.loads(path.read_text())
    if spoil == "old":
        marker["time"] -= headless_state.MARKER_MAX_AGE + 1
    path.write_text("{" if spoil == "garbage" else json.dumps(marker))
    address = {"address": "127.0.0.2:8009"} if spoil == "receiver" else {}
    owner, checkpoint, _, followed = restart(tmp_path, monkeypatch, tv, at(200), **address)
    checkpoint.save()
    assert not followed and state(owner)[0] == "idle" and tv.commands == []
    assert not path.exists() and tv.autoplay_off == []


def test_the_marker_waits_for_a_receiver_and_goes_when_playback_ends(tmp_path, monkeypatch):
    playing_before_restart(tmp_path, monkeypatch)
    path = tmp_path / "youtube-playing.json"
    owner, checkpoint, _ = daemon(tmp_path)
    assert not checkpoint.resume_playback()
    checkpoint.save()  # no receiver yet: the note must survive
    assert path.exists()


def test_a_receiver_bound_after_the_marker_expired_follows_nothing(tmp_path, monkeypatch):
    tv = playing_before_restart(tmp_path, monkeypatch)
    owner, checkpoint, _ = daemon(tmp_path)
    checkpoint._pending_youtube["time"] -= headless_state.MARKER_MAX_AGE + 1
    assert owner.attach(tv.port(monkeypatch))
    assert not checkpoint.resume_playback() and state(owner)[0] == "idle"
    assert not (tmp_path / "youtube-playing.json").exists() and tv.commands == []


def test_stop_drops_the_marker(tmp_path, monkeypatch):
    tv = playing_before_restart(tmp_path, monkeypatch)
    owner, checkpoint, _, followed = restart(tmp_path, monkeypatch, tv, at(200))
    assert followed and owner.handle("stop", {})["accepted"]
    checkpoint.save()
    assert not (tmp_path / "youtube-playing.json").exists()


def test_the_daemon_status_takes_a_seed():
    status_feed = rw.ReceiverStatus(lambda event: None)
    status_feed.watch.arm(ITEM)
    status_feed.seed(status())
    assert status_feed.watch._youtube_session == yt.session(status())


ENDED = at(FILM, "IDLE", idle_reason="FINISHED")


@pytest.mark.parametrize("info", [
    at(200, "IDLE", idle_reason="CANCELLED"), at(200, "IDLE", idle_reason="INTERRUPTED"),
    at(200, "IDLE", idle_reason="ERROR"), at(0, "IDLE"),
], ids=["cancelled", "interrupted", "error", "no reason"])
def test_a_video_stopped_on_the_tv_is_not_followed(tmp_path, monkeypatch, info):
    tv = playing_before_restart(tmp_path, monkeypatch)
    owner, _, _, followed = restart(tmp_path, monkeypatch, tv, info)
    assert not followed and state(owner)[0] == "idle" and tv.commands == []
    assert tv.autoplay_off == []
    assert not (tmp_path / "youtube-playing.json").exists()


def held(tmp_path, monkeypatch):
    tv = playing_before_restart(tmp_path, monkeypatch)
    owner, _, statuses, followed = restart(tmp_path, monkeypatch, tv, ENDED)
    assert followed
    return tv, owner, statuses[0].watch


PICK = status(video=OTHER, media=2, current_time=0.0, duration=200.0)


@pytest.mark.parametrize("state_", ["PLAYING", "BUFFERING", "IDLE"])
def test_a_video_picked_right_after_the_restart_is_not_taken_over(tmp_path, monkeypatch, state_):
    """When our video ended is unknown, so this may be a person's pick: send nothing."""
    tv, owner, watch = held(tmp_path, monkeypatch)
    assert watch.feed(ENDED) is None and watch.feed({"app_id": yt.APP}) is None
    tv.info = {**PICK, "player_state": state_}
    watch.feed(tv.info)
    assert state(owner)[0] == "idle" and tv.commands == []


def test_autoplay_after_a_held_end_hands_on_to_the_queue(tmp_path, monkeypatch):
    """#9575 reversed the takeover this name describes: an end seen only after a restart
    has no known time, so up-next is left alone and the queued video waits."""
    tv, owner, watch = held(tmp_path, monkeypatch)
    assert watch.feed(ENDED) is None and watch.feed({"app_id": yt.APP}) is None
    assert watch.feed({"app_id": yt.APP, "player_state": "BUFFERING"}) is None
    event = watch.feed(PICK)
    assert event.kind == rw.LOST and not event.allow_recovery
    assert tv.commands == [] and SECOND in [e["item"] for e in owner.room.snapshot()["queue"]["items"]]


def test_a_video_picked_long_after_a_held_end_is_not_taken_over(tmp_path, monkeypatch):
    tv, owner, watch = held(tmp_path, monkeypatch)
    later = time.monotonic() + 60.0
    monkeypatch.setattr(time, "monotonic", lambda: later)
    watch.feed(PICK)
    assert state(owner)[0] == "idle" and tv.commands == []


def test_a_pick_after_the_last_held_video_does_not_close_the_app(tmp_path, monkeypatch):
    tv = playing_before_restart(tmp_path, monkeypatch)
    owner, checkpoint, _ = daemon(tmp_path)
    assert owner.room.command({"kind": "remove", "key": "k", "item": SECOND})["ok"]
    checkpoint.save()
    owner, _, statuses, followed = restart(tmp_path, monkeypatch, tv, ENDED)
    assert followed
    tv.info = PICK
    statuses[0].watch.feed(PICK)
    assert state(owner)[0] == "idle" and tv.commands == []


def guest_cast_saved(tmp_path):
    """A guest upload was playing when the daemon went away."""
    film = tmp_path / "guest.mp4"
    film.write_bytes(b"x")
    owner, checkpoint, _ = daemon(tmp_path)
    assert owner.handle("queue.add", {"media": str(film)})["accepted"]
    checkpoint._pending_resume = (str(film), 50.0, time.time())
    checkpoint.save()
    return str(film)


DEFAULT_APP = cast_receiver_port.DEFAULT_APP


@pytest.mark.parametrize("info", [
    {"app_id": "CA5E8412", "player_state": "PLAYING"}, {"app_id": "CA5E8412", "player_state": "UNKNOWN"},
    at(20), at(20, "PAUSED"), {"app_id": DEFAULT_APP, "player_state": "PLAYING"},
    {"app_id": DEFAULT_APP, "player_state": "BUFFERING"}, {"app_id": DEFAULT_APP},
    {"app_id": DEFAULT_APP, "player_state": "UNKNOWN", "is_stand_by": True},
    {"app_id": DEFAULT_APP, "player_state": "UNKNOWN", "is_active_input": False},
    {"app_id": "", "player_state": "UNKNOWN", "is_stand_by": True},
    {"app_id": "", "player_state": "UNKNOWN", "is_active_input": False}, {"player_state": "UNKNOWN"}, None,
])
def test_a_saved_cast_is_never_loaded_over_a_tv_not_proven_free(tmp_path, monkeypatch, info):
    film = guest_cast_saved(tmp_path)
    tv = TV(info)
    owner, checkpoint, _, followed = restart(tmp_path, monkeypatch, tv, info)
    assert not followed and state(owner)[0] == "idle" and tv.commands == []
    assert [e["item"] for e in owner.room.snapshot()["queue"]["items"]] == [film]
    assert checkpoint._room_resume is None


@pytest.mark.parametrize("info", [
    {"app_id": "", "player_state": "UNKNOWN"}, {"app_id": "E8C28D3C", "player_state": "UNKNOWN"},
    {"app_id": DEFAULT_APP, "player_state": "IDLE"}, {"player_state": "IDLE"},
    {"app_id": DEFAULT_APP, "player_state": "UNKNOWN"},
], ids=["no app", "home screen", "our finished receiver", "idle renderer", "our leftover receiver"])
def test_a_saved_cast_resumes_on_a_free_tv(tmp_path, monkeypatch, info):
    film = guest_cast_saved(tmp_path)
    tv = TV(info)
    owner, _, _, followed = restart(tmp_path, monkeypatch, tv, info)
    assert followed and state(owner) == ("playing", film)
    assert [command[:2] for command in tv.commands] == [("load", film)]


def test_a_play_made_while_the_tv_is_read_is_not_replaced(tmp_path, monkeypatch):
    guest_cast_saved(tmp_path)
    tv = TV({"app_id": "", "player_state": "UNKNOWN"})
    port = tv.port(monkeypatch)
    owner, checkpoint, _ = daemon(tmp_path, port)

    def read():
        assert owner.handle("play", {"media": ITEM})["accepted"]
        return tv.info

    monkeypatch.setattr(port, "external_info", read)
    assert not checkpoint.resume_playback()
    assert [command[:2] for command in tv.commands] == [("load", ITEM)]


@pytest.mark.parametrize("change", [
    {"app_id": "CC1AD845"}, at(5), at(5, media=2), status(video=OTHER, receiver="receiver-2"),
    at(FILM, "IDLE", idle_reason="FINISHED", is_stand_by=True, media=2),
], ids=["other app", "rewound", "replayed", "other app session", "standby"])
def test_any_other_change_releases_a_held_room(tmp_path, monkeypatch, change):
    tv, owner, watch = held(tmp_path, monkeypatch)
    watch.feed(change)
    assert state(owner)[0] == "idle" and tv.commands == []


@pytest.mark.parametrize("removed", ["while playing", "from the saved queue"])
@pytest.mark.parametrize("how", ["next", "auto"])
def test_the_queue_goes_on_when_our_item_was_not_restored(tmp_path, monkeypatch, removed, how):
    tv = playing_before_restart(tmp_path, monkeypatch)
    path = tmp_path / "youtube-playing.json"
    owner, checkpoint, _ = daemon(tmp_path, tv.port(monkeypatch))
    assert checkpoint.resume_playback()
    assert owner.room.command({"kind": "remove", "key": "k", "item": ITEM})["ok"]
    queued_marker = path.read_text()  # written while our item was still queued
    checkpoint.save()
    if removed == "from the saved queue":
        path.write_text(queued_marker)
    owner, _, statuses, followed = restart(tmp_path, monkeypatch, tv, at(595))
    assert followed and [e["item"] for e in owner.room.snapshot()["queue"]["items"]] == [SECOND]
    if how == "next":
        assert owner.step(1)["accepted"]
    else:
        statuses[0].watch.feed(at(FILM, "IDLE", idle_reason="FINISHED"))
    assert state(owner)[1] == SECOND and tv.commands == [("load", SECOND)]


def test_a_few_failed_reads_at_boot_are_retried(monkeypatch):
    port = TV(at(200)).port(monkeypatch)
    replies = [OSError("no route")] * 3 + [at(200)]

    def info(*_a, **_k):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(port, "_own_backend", lambda _name: info)
    assert port.read_youtube(ITEM[-11:], "receiver-1", wait=lambda _s: None) == at(200)
    replies = [OSError("no route")] * 4 + [at(200)]
    assert port.read_youtube(ITEM[-11:], "receiver-1", wait=lambda _s: None) is None


def test_someone_elses_re_cast_of_the_same_video_is_left_alone(tmp_path, monkeypatch):
    tv = playing_before_restart(tmp_path, monkeypatch)
    path = tmp_path / "youtube-playing.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "position": 300.0}))
    owner, _, _, followed = restart(tmp_path, monkeypatch, tv, at(2, media=7))
    assert not followed and state(owner)[0] == "idle" and tv.commands == []
