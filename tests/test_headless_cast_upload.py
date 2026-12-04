"""A guest's finished upload, cast now, under the daemon (#3507).

The room server dispatches ``cast_upload`` when an upload finishes with "Play now"
(and for early casts). The daemon serves it with the desktop's
``portal_cast_upload``; it used to answer 400 Unsupported action.
"""
import threading

import pytest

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


def test_an_early_cast_is_declined_so_the_finished_file_is_cast_instead(served):
    path, payload = upload(served, early=True)
    with pytest.raises(PortalRequestError) as declined:
        served.server.dispatch("cast_upload", payload)
    assert declined.value.status == 409  # transient: completion still dispatches
    assert served.port_fake.loaded == [] and path not in served.host.queue
    payload["early"] = False
    assert served.server.dispatch("cast_upload", payload) == portal_cast_upload.ACCEPTED_MESSAGE
    assert served.port_fake.loaded[-1] == path


def test_upload_target_is_unchanged_for_the_room(served):
    assert served.server.dispatch("upload_target", {})["active"] is True
    assert threading.current_thread() is threading.main_thread()
