"""A guest's finished upload, cast now, under the daemon (#3507).

The room server dispatches ``cast_upload`` when an upload finishes with "Play now"
(and for early casts). The daemon serves it with the desktop's
``portal_cast_upload``; it used to answer 400 Unsupported action.
"""
import threading

import pytest

import cast_takeover
import headless_owner
import headless_portal as hp
import portal_cast_upload
import portal_uploads
from portal_errors import PortalRequestError


class Port:
    name = "127.0.0.1:1"
    host = "127.0.0.1"

    def __init__(self):
        self.loaded = []

    def load(self, media):
        self.loaded.append(media)
        return True

    pause = resume = stop = lambda self: True
    seek = set_volume = lambda self, value: True

    def view(self):
        return {"host": self.host, "state": "PLAYING", "has_info": True, "active": True}


@pytest.fixture
def served(tmp_path, monkeypatch):
    roots = []
    original = portal_uploads.UploadManager

    def manager(*, active_playback_path):
        made = original(tmp_path, disk_usage=lambda p: None, active_playback_path=active_playback_path)
        roots.append(made.root)
        return made

    monkeypatch.setattr(hp.portal_uploads, "UploadManager", manager)
    port = Port()
    room = hp.HostedPortal(hp.HeadlessPortalHost(headless_owner.HeadlessOwner(port=port), cfg={},
                                                 save=lambda cfg: None),
                           ("127.0.0.1", 0), "246810")
    room.port_fake, room.upload_root = port, roots[0]
    yield room
    room.close()


def upload(room, name="film.wav", **extra):
    path = room.upload_root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF....WAVE")
    payload = {"path": str(path), "name": "Holiday film", "upload_id": f"u-{name}",
               "early": False, "_portal_source": "upload",
               "cast_target": room.host._portal_upload_target()["target_id"], **extra}
    return str(path), payload


def test_play_now_upload_is_cast_by_the_daemon_and_joins_up_next(served):
    path, payload = upload(served)
    assert served.server.dispatch("cast_upload", payload) == portal_cast_upload.ACCEPTED_MESSAGE
    assert served.port_fake.loaded and served.port_fake.loaded[-1] == path
    assert served.host.now_playing == path and path in served.host.queue
    assert served.host.selected_index == served.host.queue.index(path)
    # The same upload id again is a duplicate, never a second LOAD.
    loads = len(served.port_fake.loaded)
    assert served.server.dispatch("cast_upload", payload) == portal_cast_upload.DUPLICATE_MESSAGE
    assert len(served.port_fake.loaded) == loads


def test_a_changed_casting_target_is_refused_and_nothing_is_cast(served):
    path, payload = upload(served, cast_target="another-receiver")
    with pytest.raises(PortalRequestError) as refused:
        served.server.dispatch("cast_upload", payload)
    assert refused.value.status == 409
    assert served.port_fake.loaded == [] and path not in served.host.queue


def test_an_early_cast_is_declined_on_a_port_that_cannot_follow_a_growing_file(served):
    # DLNA and unknown ports: nothing proves they can play a file that is still arriving.
    path, payload = upload(served, early=True)
    with pytest.raises(PortalRequestError) as declined:
        served.server.dispatch("cast_upload", payload)
    assert declined.value.status == 409  # transient: completion still dispatches
    assert served.port_fake.loaded == [] and path not in served.host.queue
    payload["early"] = False
    assert served.server.dispatch("cast_upload", payload) == portal_cast_upload.ACCEPTED_MESSAGE
    assert served.port_fake.loaded[-1] == path


def test_the_cast_port_follows_growing_files_and_the_dlna_port_does_not():
    import cast_receiver_port
    import dlna_receiver_port

    assert cast_receiver_port.CastReceiverPort.GROWING_INPUTS is True
    assert not getattr(dlna_receiver_port.DlnaReceiverPort, "GROWING_INPUTS", False)


def test_an_arriving_upload_starts_early_once_and_its_completion_is_not_a_second_load(served):
    served.port_fake.GROWING_INPUTS = True
    path, payload = upload(served, early=True)
    assert served.server.dispatch("cast_upload", payload) == portal_cast_upload.ACCEPTED_MESSAGE
    assert served.port_fake.loaded == [path] and served.host.now_playing == path
    payload["early"] = False  # the transfer finished while it plays
    assert served.server.dispatch("cast_upload", payload) == portal_cast_upload.DUPLICATE_MESSAGE
    assert served.port_fake.loaded == [path]


def test_an_early_cast_that_someone_replaced_is_not_cast_again_at_completion(served):
    served.port_fake.GROWING_INPUTS = True
    path, payload = upload(served, early=True)
    served.server.dispatch("cast_upload", payload)
    other, chosen = upload(served, name="other.wav")
    assert served.server.dispatch("cast_upload", chosen) == portal_cast_upload.ACCEPTED_MESSAGE
    payload["early"] = False
    assert served.server.dispatch("cast_upload", payload) == portal_cast_upload.DUPLICATE_MESSAGE
    assert served.port_fake.loaded == [path, other] and served.host.now_playing == other
    served.host._early_load_failed(path)  # a late report about the replaced cast changes nothing
    assert served.port_fake.loaded == [path, other]


@pytest.fixture
def refusing(tmp_path, monkeypatch):
    """A room whose owner loads off the caller, as the daemon does, and whose port refuses once."""
    roots, original, pending = [], portal_uploads.UploadManager, []

    def manager(*, active_playback_path):
        made = original(tmp_path, disk_usage=lambda p: None, active_playback_path=active_playback_path)
        roots.append(made.root)
        return made

    class Refusing(Port):
        GROWING_INPUTS = True

        def load(self, media):
            self.loaded.append(media)
            return len(self.loaded) > 1

    monkeypatch.setattr(hp.portal_uploads, "UploadManager", manager)
    port = Refusing()
    owner = headless_owner.HeadlessOwner(port=port, spawn=lambda work: pending.append(work) or True)
    room = hp.HostedPortal(hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None),
                           ("127.0.0.1", 0), "246810")
    room.port_fake, room.upload_root, room.pending = port, roots[0], pending
    yield room
    room.close()


def test_a_refused_early_cast_lets_the_finished_upload_cast_instead(refusing):
    room = refusing
    marks = []
    room.server.uploads.mark_early_cast = lambda upload_id, *, accepted, transient=False: marks.append(
        (upload_id, accepted))
    path, payload = upload(room, early=True)
    assert room.server.dispatch("cast_upload", payload) == portal_cast_upload.ACCEPTED_MESSAGE
    room.pending.pop()()  # the load worker: the receiver refuses
    assert room.port_fake.loaded == [path] and room.host.now_playing is None
    assert marks == [("u-film.wav", False)]  # the guest's page is told it did not start
    payload["early"] = False  # the bytes finish arriving: this is a fresh request, not a duplicate
    assert room.server.dispatch("cast_upload", payload) == portal_cast_upload.ACCEPTED_MESSAGE
    room.pending.pop()()
    assert room.port_fake.loaded == [path, path] and room.host.now_playing == path
    assert room.server.dispatch("cast_upload", payload) == portal_cast_upload.DUPLICATE_MESSAGE


def test_a_refusal_after_the_upload_finished_casts_it_once_for_the_same_guest_and_target(refusing):
    room = refusing
    path, payload = upload(room, early=True)
    room.server.dispatch("cast_upload", payload)
    payload["early"] = False  # completion is answered while the receiver is still deciding
    assert room.server.dispatch("cast_upload", payload) == portal_cast_upload.DUPLICATE_MESSAGE
    asked = []
    room.server.uploads.recovery_target = lambda upload_id, media: (
        asked.append((upload_id, media)) or payload["cast_target"])
    room.pending.pop()()  # the refusal arrives late; the same worker then loads the finished file
    assert asked == [("u-film.wav", path)]  # consent and completeness are re-read from the upload
    assert room.port_fake.loaded == [path, path] and room.host.now_playing == path
    assert not room.pending  # once: a second refusal is the room's ordinary recovery offer


def test_a_late_refusal_is_not_recast_to_a_receiver_the_guest_did_not_confirm(refusing):
    room = refusing
    path, payload = upload(room, early=True)
    room.server.dispatch("cast_upload", payload)
    room.server.uploads.recovery_target = lambda upload_id, media: "f" * 64  # the target changed
    room.pending.pop()()
    assert room.port_fake.loaded == [path] and not room.pending and room.host.now_playing is None


def test_upload_target_is_unchanged_for_the_room(served):
    assert served.server.dispatch("upload_target", {})["active"] is True
    assert threading.current_thread() is threading.main_thread()


@pytest.fixture
def two_guests(request, tmp_path, monkeypatch):
    """Ann is casting, then Bob's early upload cast waits and takes the TV; its LOAD is not run yet."""
    roots, original, pending, ticks, now = [], portal_uploads.UploadManager, [], [], [1000.0]

    def manager(*, active_playback_path):
        made = original(tmp_path, disk_usage=lambda p: None, active_playback_path=active_playback_path)
        roots.append(made.root)
        return made

    class Picky(Port):
        GROWING_INPUTS = True

        def __init__(self):
            super().__init__()
            self.refused = set()

        def load(self, media):
            self.loaded.append(media)
            return media not in self.refused

    def schedule(delay, work):
        entry = (now[0] + delay, work)
        ticks.append(entry)
        return lambda: ticks.remove(entry) if entry in ticks else None

    def wait(seconds):
        now[0] += seconds
        for entry in list(ticks):
            if entry[0] <= now[0] and entry in ticks:
                ticks.remove(entry)
                entry[1]()

    def run():
        while pending:
            pending.pop(0)()

    monkeypatch.setattr(hp.portal_uploads, "UploadManager", manager)
    port = Picky()
    owner = headless_owner.HeadlessOwner(port=port, spawn=lambda work: pending.append(work) or True,
                                         clock=lambda: now[0], schedule=schedule)
    room = hp.HostedPortal(hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None),
                           ("127.0.0.1", 0), "246810")
    room.port_fake, room.upload_root, room.wait, room.run = port, roots[0], wait, run
    room.server.session_key_active = lambda key: True
    room.server.session_display_name = lambda key: key.title()
    room.ann, first = upload(room, name="ann.wav", _portal_auth_key="ann",
                             early=getattr(request, "param", False))
    room.server.dispatch("cast_upload", first)
    room.bob, room.payload = upload(room, name="bob.wav", early=True, _portal_auth_key="bob")
    room.server.dispatch("cast_upload", room.payload)
    wait(cast_takeover.STUCK_AFTER)  # Ann's LOAD never confirmed: Bob takes the TV
    yield room
    room.close()


def settle(room):
    room.wait(max(cast_takeover.COOLDOWN, cast_takeover.STUCK_AFTER))
    room.run()


def assert_ann_keeps_the_tv(room):
    assert room.port_fake.loaded == [room.bob, room.ann] and room.host.now_playing == room.ann
    card = room.host.owner.takeover_view()
    assert card["waiting"] == "" and card["failed"].startswith("Bob: ")
    assert room.host.owner.recovery_offer()["label"] == "Try again"


def test_a_refused_guest_whose_upload_finished_does_not_retake_the_tv(two_guests):
    room = two_guests
    room.port_fake.refused.add(room.bob)
    room.payload["early"] = False
    assert room.server.dispatch("cast_upload", room.payload) == portal_cast_upload.DUPLICATE_MESSAGE
    room.server.uploads.recovery_target = lambda upload_id, media: room.payload["cast_target"]
    room.run()
    assert_ann_keeps_the_tv(room)
    settle(room)
    assert_ann_keeps_the_tv(room)


def test_a_refused_guest_whose_upload_finishes_later_does_not_retake_the_tv(two_guests):
    room = two_guests
    room.port_fake.refused.add(room.bob)
    room.run()  # refused while the bytes are still arriving
    assert_ann_keeps_the_tv(room)
    room.payload["early"] = False
    assert room.server.dispatch("cast_upload", room.payload) == portal_cast_upload.DUPLICATE_MESSAGE
    settle(room)
    assert_ann_keeps_the_tv(room)


@pytest.mark.parametrize("two_guests", [False, True], indirect=True, ids=["ann-finished", "ann-early"])
def test_a_dead_tv_does_not_recast_the_returned_guest_over_the_others_try_again(two_guests):
    room = two_guests
    room.port_fake.refused.update({room.ann, room.bob})
    room.server.uploads.recovery_target = lambda upload_id, media: room.payload["cast_target"]
    room.run()
    assert room.port_fake.loaded == [room.bob, room.ann] and room.host.now_playing is None
    assert room.host.owner.takeover_view()["failed"].startswith("Bob: ")
    assert room.host.owner.recovery_offer()["label"] == "Try again"


@pytest.mark.parametrize("finished", [True, False], ids=["upload-finished", "upload-arriving"])
def test_a_refused_guest_does_not_retake_the_tv_from_a_third_person_who_was_waiting(two_guests, finished):
    room = two_guests
    room.port_fake.refused.add(room.bob)
    cat, third = upload(room, name="cat.wav", _portal_auth_key="cat")
    room.server.dispatch("cast_upload", third)  # waits while Bob's LOAD is still unconfirmed
    room.server.uploads.recovery_target = lambda upload_id, media: room.payload["cast_target"]
    done = {**room.payload, "early": False}
    if finished:
        room.server.dispatch("cast_upload", done)
    room.run()
    if not finished:
        assert room.server.dispatch("cast_upload", done) == portal_cast_upload.DUPLICATE_MESSAGE
    settle(room)
    assert room.port_fake.loaded == [room.bob, cat] and room.host.now_playing == cat
    assert room.host.owner.takeover_view()["waiting"] == ""
