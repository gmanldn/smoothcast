"""Daemon queue persistence over the room checkpoint (#3261, #2007)."""
from __future__ import annotations

import json
import os
import time

import headless_owner
import headless_state
import room_checkpoint


def _media(tmp_path, *names):
    paths = []
    for name in names:
        path = tmp_path / name
        path.write_bytes(b"x")
        paths.append(str(path))
    return paths


def test_default_file_is_the_desktop_room_checkpoint():
    import paths
    assert headless_state.checkpoint_file() == paths.config_dir() / "room-checkpoint.json"


def test_save_then_restore_round_trips_the_queue_into_a_new_owner(tmp_path):
    items = _media(tmp_path, "a.wav", "b.wav")
    path = tmp_path / "cfg" / "room-checkpoint.json"
    owner = headless_owner.HeadlessOwner()
    for item in items:
        assert owner.handle("queue.add", {"media": item})["accepted"] is True
    headless_state.QueueCheckpoint(owner, path).save()
    assert json.loads(path.read_text("utf-8"))["items"] == items

    fresh = headless_owner.HeadlessOwner()
    checkpoint = headless_state.QueueCheckpoint(fresh, path)
    offer = checkpoint.restore()
    assert [row["item"] for row in fresh.room.snapshot()["queue"]["items"]] == items
    assert offer == {"restored": 2, "unavailable": 0, "items": ["a.wav", "b.wav"], "error": None}
    assert fresh.room.snapshot()["playback"]["owner"] is None  # never resumes playback


def test_restore_skips_unreadable_items_and_reports_them(tmp_path):
    kept, gone = _media(tmp_path, "kept.wav", "gone.wav")
    path = tmp_path / "room-checkpoint.json"
    room_checkpoint.write_checkpoint(path, [kept, gone])
    (tmp_path / "gone.wav").unlink()
    owner = headless_owner.HeadlessOwner()
    offer = headless_state.QueueCheckpoint(owner, path).restore()
    assert [row["item"] for row in owner.room.snapshot()["queue"]["items"]] == [kept]
    assert offer["restored"] == 1 and offer["unavailable"] == 1


def test_no_checkpoint_offers_nothing_and_an_empty_queue_writes_nothing(tmp_path):
    path = tmp_path / "room-checkpoint.json"
    checkpoint = headless_state.QueueCheckpoint(headless_owner.HeadlessOwner(), path)
    assert checkpoint.restore() is None and checkpoint.offer is None
    checkpoint.save()
    assert not path.exists()


def test_a_corrupt_checkpoint_is_kept_and_reported_not_overwritten_by_restore(tmp_path):
    path = tmp_path / "room-checkpoint.json"
    path.write_text("{not json", "utf-8")
    path.chmod(0o600)
    owner = headless_owner.HeadlessOwner()
    offer = headless_state.QueueCheckpoint(owner, path).restore()
    assert offer["error"] and offer["restored"] == 0
    assert path.read_text("utf-8") == "{not json"
    assert not owner.room.snapshot()["queue"]["items"]


def test_a_cleared_queue_is_saved_as_empty(tmp_path):
    (item,) = _media(tmp_path, "a.wav")
    path = tmp_path / "room-checkpoint.json"
    owner = headless_owner.HeadlessOwner()
    owner.handle("queue.add", {"media": item})
    checkpoint = headless_state.QueueCheckpoint(owner, path)
    checkpoint.save()
    owner.room.command({"kind": "clear", "key": "k1"})
    checkpoint.save()
    assert json.loads(path.read_text("utf-8"))["items"] == []


def test_portal_queue_edits_trigger_the_save_hook(tmp_path):
    import headless_portal
    owner = headless_owner.HeadlessOwner()
    host = headless_portal.HeadlessPortalHost(owner, cfg={}, save=lambda _cfg: None)
    saves = []
    host.on_queue_change = lambda: saves.append(1)
    host._enqueue(_media(tmp_path, "a.wav"))
    assert saves == [1]
    assert host.clear_queue() is True and saves == [1, 1]


def test_queue_delivery_retry_requires_actual_durable_checkpoint(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import pytest
    import headless_portal
    from portal_errors import PortalRequestError

    owner = headless_owner.HeadlessOwner()
    host = headless_portal.HeadlessPortalHost(owner, cfg={}, save=lambda _: None)
    path = tmp_path / "room.json"
    (item,) = _media(tmp_path, "upload.wav")
    host._portal = SimpleNamespace(server=SimpleNamespace(
        uploads=SimpleNamespace(root=tmp_path)))
    checkpoint = headless_state.QueueCheckpoint(owner, path)
    checkpoint.bind_portal(host)
    write = room_checkpoint.write_checkpoint
    def disk_full(*args, **kwargs):
        raise OSError("simulated full disk")
    monkeypatch.setattr(room_checkpoint, "write_checkpoint", disk_full)
    payload = {"path": item, "name": "original.wav", "upload_id": "synthetic"}
    with pytest.raises(PortalRequestError, match="queue recovery is not saved"):
        host._portal_handle("queue_add", payload)
    assert host.queue == [item]
    assert not path.exists()
    monkeypatch.setattr(room_checkpoint, "write_checkpoint", write)
    assert host._portal_handle("queue_add", payload) == "Added to the queue."
    assert host.queue == [item]
    assert room_checkpoint.load_checkpoint(path).items == (item,)
    fresh = headless_owner.HeadlessOwner()
    headless_state.QueueCheckpoint(fresh, path).restore()
    assert [row["item"] for row in fresh.room.snapshot()["queue"]["items"]] == [item]


def test_unowned_profile_refuses_queue_delivery_before_mutation(tmp_path):
    import pytest
    import headless_portal
    import sc_core_steps
    from portal_errors import PortalRequestError

    owner = headless_owner.HeadlessOwner()
    host = headless_portal.HeadlessPortalHost(owner, cfg={}, save=lambda _: None)
    checkpoint = sc_core_steps.ProfileCheckpoint(
        headless_state.QueueCheckpoint(owner, tmp_path / "room.json"))
    checkpoint.bind_portal(host)
    with pytest.raises(PortalRequestError, match="does not own"):
        host._portal_handle("queue_add", {"path": "/synthetic.wav"})
    assert host.queue == []


def test_profile_checkpoint_save_reports_the_durability_result(tmp_path, monkeypatch):
    import sc_core_steps

    owner = headless_owner.HeadlessOwner()
    assert owner.handle("queue.add", {"media": _media(tmp_path, "a.wav")[0]})["accepted"] is True
    inner = headless_state.QueueCheckpoint(owner, tmp_path / "room.json")
    checkpoint = sc_core_steps.ProfileCheckpoint(inner)
    assert checkpoint.save() is True            # unowned: nothing owed, nothing written
    assert not (tmp_path / "room.json").exists()
    checkpoint.owned = True

    def refuse(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(room_checkpoint, "write_checkpoint", refuse)
    assert checkpoint.save() is False           # a failed write must not read as saved
    monkeypatch.undo()
    assert checkpoint.save() is True
    assert (tmp_path / "room.json").exists()


def test_restore_reports_items_the_room_refused_and_lists_only_those_it_kept(tmp_path):
    first, second, third = _media(tmp_path, "one.wav", "two.wav", "three.wav")
    path = tmp_path / "room-checkpoint.json"
    room_checkpoint.write_checkpoint(path, [first, second, third])
    owner = headless_owner.HeadlessOwner()
    real = owner.room.command

    def refuse_second(command):
        if command.get("item") == second:
            return {"ok": False, "reason": "journal_unavailable"}
        return real(command)

    owner.room.command = refuse_second
    offer = headless_state.QueueCheckpoint(owner, path).restore()
    assert [row["item"] for row in owner.room.snapshot()["queue"]["items"]] == [first, third]
    assert offer["restored"] == 2 and offer["unavailable"] == 0
    assert offer["rejected"] == 1                       # the user is told one item did not come back
    assert offer["items"] == ["one.wav", "three.wav"]   # and the list names only what is queued


def test_a_long_but_valid_queued_path_survives_save_and_restore(tmp_path):
    """room_checkpoint accepts paths up to 4096 chars; the room must accept every path it saved."""
    folder = tmp_path
    while len(str(folder)) < 600:
        folder = folder / ("d" * 100)
    folder.mkdir(parents=True)
    media = folder / "long.wav"
    media.write_bytes(b"x")
    assert 512 < len(str(media)) <= room_checkpoint.MAX_PATH_CHARS
    path = tmp_path / "room-checkpoint.json"
    room_checkpoint.write_checkpoint(path, [str(media)])
    owner = headless_owner.HeadlessOwner()
    offer = headless_state.QueueCheckpoint(owner, path).restore()
    assert [row["item"] for row in owner.room.snapshot()["queue"]["items"]] == [str(media)]
    assert offer["restored"] == 1 and "rejected" not in offer


def test_restore_says_on_the_console_when_the_room_refused_saved_items(tmp_path, capsys):
    first, second = _media(tmp_path, "one.wav", "two.wav")
    path = tmp_path / "room-checkpoint.json"
    room_checkpoint.write_checkpoint(path, [first, second])
    owner = headless_owner.HeadlessOwner()
    real = owner.room.command
    owner.room.command = lambda c: ({"ok": False, "reason": "x"} if c.get("item") == second else real(c))
    headless_state.QueueCheckpoint(owner, path).restore()
    err = capsys.readouterr().err
    assert "restored 1 queued item(s)" in err and "1 refused by the room" in err


def test_a_clean_restore_prints_nothing(tmp_path, capsys):
    (item,) = _media(tmp_path, "one.wav")
    path = tmp_path / "room-checkpoint.json"
    room_checkpoint.write_checkpoint(path, [item])
    headless_state.QueueCheckpoint(headless_owner.HeadlessOwner(), path).restore()
    assert capsys.readouterr().err == ""


# -- resume a playing guest cast once after a restart ----------------------------------------


class _Receiver:
    name = "tv"

    def __init__(self):
        self.loaded = []

    def load(self, media, start=0.0):
        self.loaded.append((media, start))
        return True

    def stop(self):
        return True

    def external_info(self):
        return {"app_id": "", "player_state": "UNKNOWN"}  # on no app: free to resume


def _guest_playing(tmp_path, port=None):
    item = _media(tmp_path, "guest.mp4")[0]
    path = tmp_path / "cfg" / "room-checkpoint.json"
    owner = headless_owner.HeadlessOwner(port=port or _Receiver())
    checkpoint = headless_state.QueueCheckpoint(owner, path)
    checkpoint._names_source = type("H", (), {"_portal_queue_provenance": {item: {}}})()
    owner.handle("queue.add", {"media": item})
    owner.handle("play", {"media": item})
    return item, path, owner, checkpoint


def _restart(path, port):
    fresh = headless_owner.HeadlessOwner(port=port)
    checkpoint = headless_state.QueueCheckpoint(fresh, path)
    checkpoint.restore()
    return fresh, checkpoint


def test_a_playing_guest_cast_is_saved_and_resumes_once_after_a_restart(tmp_path):
    item, path, _owner, saved = _guest_playing(tmp_path)
    assert saved.save() and json.loads(path.read_text("utf-8"))["resume"]["item"] == item
    port = _Receiver()
    fresh, checkpoint = _restart(path, port)
    assert fresh.room.snapshot()["playback"]["status"] == "idle"  # restore alone never plays
    assert checkpoint.resume_playback() is True
    assert [m for m, _ in port.loaded] == [item]
    assert checkpoint.resume_playback() is False and len(port.loaded) == 1  # once only
    assert fresh.room.snapshot()["playback"]["status"] == "playing"


def test_a_stale_resume_marker_is_dropped(tmp_path):
    item, path, _o, saved = _guest_playing(tmp_path)
    saved.save()
    port = _Receiver()
    _fresh, checkpoint = _restart(path, port)
    assert checkpoint.resume_playback(now=time.time() + headless_state.RESUME_MAX_AGE + 5) is False
    assert port.loaded == []


def test_a_missing_file_is_not_resumed(tmp_path):
    item, path, _o, saved = _guest_playing(tmp_path)
    saved.save()
    port = _Receiver()
    _fresh, checkpoint = _restart(path, port)
    os.unlink(item)
    assert checkpoint.resume_playback() is False and port.loaded == []


def test_a_user_command_before_the_receiver_binds_wins(tmp_path):
    item, path, _o, saved = _guest_playing(tmp_path)
    saved.save()
    port = _Receiver()
    fresh, checkpoint = _restart(path, port)
    other = _media(tmp_path, "other.mp4")[0]
    fresh.handle("queue.add", {"media": other})
    fresh.handle("play", {"media": other})
    assert checkpoint.resume_playback() is False
    assert [m for m, _ in port.loaded] == [other]


def test_a_checkpoint_without_a_resume_marker_loads_as_before(tmp_path):
    items = _media(tmp_path, "a.wav")
    path = tmp_path / "cfg" / "room-checkpoint.json"
    room_checkpoint.write_checkpoint(path, items)
    assert room_checkpoint.load_checkpoint(path).resume is None


def test_an_unsafe_resume_marker_is_ignored(tmp_path):
    items = _media(tmp_path, "a.wav")
    path = tmp_path / "cfg" / "room-checkpoint.json"
    for bad in ({"item": "/elsewhere", "position": 1, "saved_at": 1}, {"item": items[0], "position": -1, "saved_at": 1},
                {"item": items[0], "position": float("inf"), "saved_at": 1}):
        room_checkpoint.write_checkpoint(path, items, resume=bad)
        assert room_checkpoint.load_checkpoint(path).resume is None
