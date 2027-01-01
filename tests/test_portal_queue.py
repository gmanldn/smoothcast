"""Queue edit fencing on the GTK-owned portal queue seam."""
from __future__ import annotations

from pathlib import Path
import secrets
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal
import room_events
import room_service
from cast_portal_queue import PortalQueueMixin, portal_queue_id


class QueueHost(PortalQueueMixin):
    def __init__(self, *, with_room_service=False):
        self.queue = ["/private/one.mkv", "/private/two.mkv"]
        self.queue_durations = {}
        self.now_playing = "/private/one.mkv"
        self.session = object()
        self.busy = False
        self.selected_index = 0
        if with_room_service:
            self._room_service = room_service.RoomService(
                queue_store=room_events.QueueStore(self.queue))

    def clear_queue(self, *, expected_revision=None):
        service = getattr(self, "_room_service", None)
        if service is not None:
            service.submit_queue(secrets.token_hex(8), "clear", expected_revision=expected_revision)
        else:
            self.queue.clear()
        self.selected_index = None

    def _remove_queue(self, index, *, expected_revision=None):
        service = getattr(self, "_room_service", None)
        if service is not None:
            service.submit_queue(secrets.token_hex(8), "remove", index,
                                 expected_revision=expected_revision)
        else:
            self.queue.pop(index)

    def _rebuild_queue(self):
        pass


def test_upload_path_rejects_parent_traversal_outside_upload_root(tmp_path):
    root = tmp_path / "uploads"
    root.mkdir()
    outside = tmp_path / "private.mp4"
    outside.write_bytes(b"not a guest upload")
    host = QueueHost()
    host._portal = SimpleNamespace(server=SimpleNamespace(
        uploads=SimpleNamespace(root=root),
    ))

    with pytest.raises(portal.PortalRequestError) as error:
        host._portal_upload_path({"path": str(root / ".." / outside.name)})

    assert error.value.status == 400
    assert "unavailable" in str(error.value).lower()


def test_upload_path_rejects_symlink_escape_outside_upload_root(tmp_path):
    root = tmp_path / "uploads"
    root.mkdir()
    outside = tmp_path / "private.mp4"
    outside.write_bytes(b"not a guest upload")
    (root / "link.mp4").symlink_to(outside)
    host = QueueHost()
    host._portal = SimpleNamespace(server=SimpleNamespace(
        uploads=SimpleNamespace(root=root),
    ))

    with pytest.raises(portal.PortalRequestError) as error:
        host._portal_upload_path({"path": str(root / "link.mp4")})

    assert error.value.status == 400


def test_library_path_uses_shared_root_containment(tmp_path):
    shared = tmp_path / "shared"
    private = tmp_path / "private"
    shared.mkdir()
    private.mkdir()
    media = private / "unshared.mp4"
    media.write_bytes(b"private")

    class Indexer:
        def entry(self, key):
            return {"key": key}

        def resolve_path(self, key):
            return media

        def shared_roots(self):
            return [shared]

    host = QueueHost()
    host._library_indexer = Indexer()

    with pytest.raises(portal.PortalRequestError) as error:
        host._portal_library_path("forged-key")

    assert error.value.status == 404


def test_library_path_accepts_resolved_file_in_shared_root(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    media = shared / "film.mp4"
    media.write_bytes(b"shared")

    class Indexer:
        def entry(self, key):
            return {"key": key}

        def resolve_path(self, key):
            return media

        def shared_roots(self):
            return [shared]

    host = QueueHost()
    host._library_indexer = Indexer()

    assert host._portal_library_path("valid-key") == media.resolve()


def test_stale_revision_rejects_queue_edits_before_mutation():
    host = QueueHost()
    host._portal_queue_status()
    item_id = portal_queue_id(host.queue[1])
    before = list(host.queue)

    with pytest.raises(portal.PortalRequestError) as error:
        host._portal_queue_action("queue_remove", {
            "id": item_id, "queue_revision": host._portal_queue_revision - 1,
        })

    assert error.value.status == 409
    assert host.queue == before


def test_clear_up_next_changes_revision_and_preserves_active_cast():
    host = QueueHost()
    host._portal_queue_status()
    old_revision = host._portal_queue_revision
    session = host.session

    result = host._portal_queue_action("queue_clear", {
        "queue_revision": old_revision,
    })

    assert result == "Up Next cleared. Current playback is unchanged."
    assert host.queue == []
    assert host.now_playing == "/private/one.mkv"
    assert host.session is session
    assert host._portal_queue_revision == old_revision + 1


def test_desktop_queue_changes_advance_revision_on_status_read():
    host = QueueHost()
    host._portal_queue_status()
    revision = host._portal_queue_revision

    host.queue.reverse()
    host._portal_queue_status()

    assert host._portal_queue_revision == revision + 1


def test_queue_next_rejects_stale_revision():
    host = QueueHost()
    host._portal_queue_status()
    before = list(host.queue)
    with pytest.raises(portal.PortalRequestError) as error:
        host._portal_queue_action("queue_next", {
            "id": portal_queue_id(before[1]),
            "queue_revision": host._portal_queue_revision - 1})
    assert error.value.status == 409 and host.queue == before


def test_portal_reorder_uses_the_same_room_queue_store_as_desktop():
    host = QueueHost(with_room_service=True)
    service = host._room_service
    host.queue.append("/private/three.mkv")
    revision = host._portal_observe_queue()
    target = host.queue[2]

    assert host._portal_queue_action("queue_next", {
        "id": portal_queue_id(target), "queue_revision": revision,
    }) == "Queued next."

    assert host.queue == ["/private/one.mkv", target, "/private/two.mkv"]
    assert service.queue.state.revision == revision + 1
    assert room_events.replay(service.queue.log).items == host.queue
    assert "/private" not in str(service.snapshot())


@pytest.mark.parametrize("action", ("queue_remove", "queue_clear"))
def test_portal_remove_and_clear_use_shared_room_queue_commands(action):
    host = QueueHost(with_room_service=True)
    service = host._room_service
    revision = host._portal_observe_queue()
    session = host.session
    payload = {"queue_revision": revision}
    if action == "queue_remove":
        payload["id"] = portal_queue_id(host.queue[1])

    host._portal_queue_action(action, payload)

    assert host.session is session
    assert room_events.replay(service.queue.log).items == host.queue
    assert service.queue.state.revision == revision + 1


@pytest.mark.parametrize("target,expected", [
    ("/private/history.mkv", ["one", "history", "two", "three"]),
    ("/private/three.mkv", ["history", "one", "three", "two"]),
])
def test_queue_next_preserves_playback_and_selected_item(target, expected):
    host = QueueHost()
    host.queue = [f"/private/{stem}.mkv" for stem in ("history", "one", "two", "three")]
    host.selected_index = 2
    host.busy = True
    session = host.session
    revision = host._portal_observe_queue()

    assert host._portal_queue_action("queue_next", {
        "id": portal_queue_id(target), "queue_revision": revision,
    }) == "Queued next."

    assert [Path(path).stem for path in host.queue] == expected
    assert host.queue[host.selected_index] == "/private/two.mkv"
    assert host.now_playing == "/private/one.mkv"
    assert host.session is session
    assert host._portal_queue_revision == revision + 1
    from playback_state import next_media

    assert next_media(host.now_playing, host.queue, repeat_current=False, auto_next=True) == target


def test_queue_next_with_no_active_queue_item_moves_to_front():
    host = QueueHost()
    host.now_playing = "/private/unlisted.mkv"
    target = host.queue[-1]
    host._portal_queue_action("queue_next", {
        "id": portal_queue_id(target), "queue_revision": host._portal_observe_queue(),
    })
    assert host.queue[0] == target
    assert host.now_playing == "/private/unlisted.mkv"


def test_two_guests_see_the_same_queue_next_and_replay_is_idempotent():
    from test_room_conformance import RoomHarness

    host = QueueHost()
    host.queue.append("/private/three.mkv")

    class Room(RoomHarness):
        def dispatch(self, action, payload):
            self.calls.append((action, payload))
            if action == "status":
                return {"queue": host._portal_queue_status(),
                        "queue_revision": host._portal_observe_queue()}
            return host._portal_queue_action(action, payload)

    room = Room()
    try:
        alice, bob = room.login("Alice"), room.login("Bob")
        state = alice.status()[1]["state"]
        body = {"action": "queue_next", "id": state["queue"][2]["id"],
                "queue_revision": state["queue_revision"], "queue_command_id": "next-1"}
        assert alice.action(body)[0] == 202
        assert alice.action(body)[0] == 202
        assert bob.action({**body, "queue_command_id": "next-2"})[0] == 409
        a, b = (guest.status()[1]["state"] for guest in (alice, bob))
        assert a["queue"] == b["queue"]
        # Up Next uses cleaned media titles (#3568); assert identity/order separately.
        assert [item["id"] for item in b["queue"]] == [
            state["queue"][i]["id"] for i in (0, 2, 1)
        ]
        assert [item["title"] for item in b["queue"]] == ["one", "three", "two"]
        assert a["queue_revision"] == b["queue_revision"] == state["queue_revision"] + 1
        assert [action for action, _ in room.calls].count("queue_next") == 2
    finally:
        room.close()


@pytest.mark.parametrize(("known", "shown"), [(34.0, 34.0), (None, 0.0)])
def test_a_library_film_in_up_next_has_the_length_the_library_knows(tmp_path, known, shown):
    film = tmp_path / "film.mp4"
    film.write_bytes(b"shared")
    host = QueueHost()
    host._library_indexer = SimpleNamespace(entry=lambda _key: {"duration": known}, resolve_path=lambda _key: film,
                                            shared_roots=lambda: [tmp_path])
    host._portal_contributor = lambda payload: "Guest"
    host.cfg = {}
    host._enqueue = host.queue.extend
    host._portal_queue_action("queue_add_key", {"key": "opaque"})
    assert [row["duration"] for row in host._portal_queue_rows()] == [0.0, 0.0, shown]
    on_screen = host._portal_media_info({"id": portal_queue_id(str(film.resolve()))})
    assert on_screen["duration"] == shown
    host.queue_durations[str(film.resolve())] = 35.0                       # what the room read itself counts more
    assert host._portal_queue_rows()[-1]["duration"] == 35.0


@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.parametrize("accept", [False, True])
def test_local_library_queue_add_preserves_receiver_and_reports_real_acceptance(busy, accept):
    host = QueueHost()
    host.busy = busy
    session, playing = host.session, host.now_playing
    path = str(Path("/shared/film.mp4"))
    host._portal_library_path = lambda key: Path(path)
    host._portal_contributor = lambda payload: "Guest"

    def enqueue(paths):
        if accept:
            host.queue.extend(paths)

    host._enqueue = enqueue
    before = list(host.queue)
    for attempt in range(2):
        if accept:
            # A repeat is still idempotent, and now says so truthfully (#4459).
            assert host._portal_queue_action("queue_add_key", {"key": "opaque"}) == (
                "Already in Up Next." if attempt else "Added to the queue.")
        else:
            with pytest.raises(portal.PortalRequestError) as error:
                host._portal_queue_action("queue_add_key", {"key": "opaque"})
            assert error.value.status == 503
    assert host.queue == before + ([path] if accept else [])
    assert host.session is session and host.now_playing == playing
    if accept:
        assert host._portal_queue_provenance[path] == {
            "contributor": "Guest", "source_kind": "library",
        }


def test_queue_add_key_is_revision_fenced_for_http_clients():
    host = QueueHost()
    host._portal_queue_status()          # publish the authoritative revision
    revision = host._portal_queue_revision
    path = str(Path("/shared/film.mp4"))
    host._portal_library_path = lambda key: Path(path)
    host._portal_contributor = lambda payload: "Guest"
    host._enqueue = lambda paths: host.queue.extend(paths)
    before = list(host.queue)

    # A stale revision is refused before the add, like every other queue edit.
    with pytest.raises(portal.PortalRequestError) as error:
        host._portal_queue_action("queue_add_key",
                                  {"key": "opaque", "queue_revision": revision - 1})
    assert error.value.status == 409
    assert host.queue == before

    # The revision the client was shown is accepted.
    assert host._portal_queue_action(
        "queue_add_key", {"key": "opaque", "queue_revision": revision},
    ) == "Added to the queue."
    assert host.queue == before + [path]

    # In-process callers (GTK Find, CLI helpers) send no revision and own the
    # live queue they already hold: no fence, and a repeat is named (#4459).
    assert host._portal_queue_action("queue_add_key", {"key": "opaque"}) == "Already in Up Next."
    assert host.queue == before + [path]


def test_queue_only_contribution_preserves_active_source_time_and_track_choices(tmp_path):
    """An Up Next edit must leave receiver ownership and session media state intact."""
    from types import SimpleNamespace

    root = tmp_path / "uploads"
    root.mkdir()
    upload = root / ("a" * 32 + ".mkv")
    upload.write_bytes(b"validated media")
    host = QueueHost()
    host._portal = SimpleNamespace(server=SimpleNamespace(
        uploads=SimpleNamespace(root=root),
    ))
    host.busy = True
    state = SimpleNamespace(offset=91.25, audio_track_index=2, subs="/private/en.srt",
                            embedded_subtitle_index=1)
    session = SimpleNamespace(state=state)
    host.session = session
    playing = host.now_playing
    host._enqueue = lambda paths: host.queue.extend(paths)
    payload = {"path": str(upload), "name": "guest.mkv", "_portal_source": "upload"}

    assert host._portal_queue_action("queue_add", payload) == "Added to the queue."
    assert host._portal_queue_action("queue_add", payload) == "Added to the queue."

    assert host.queue.count(str(upload.resolve())) == 1
    assert host.busy and host.session is session and host.now_playing == playing
    assert (state.offset, state.audio_track_index, state.subs, state.embedded_subtitle_index) == (
        91.25, 2, "/private/en.srt", 1,
    )


def test_active_upload_title_survives_clear_until_playback_ends():
    host = QueueHost()
    active, waiting = host.queue
    host._portal_note_display_name(active, "Original film.mp4")
    host._portal_note_display_name(waiting, "Waiting film.mp4")
    host._portal_record_contribution(active, "Guest", "upload")
    host.clear_queue()
    host._portal_queue_status()
    assert host._portal_queue_display_names == {active: "Original film.mp4"}
    assert host._portal_queue_provenance == {}
    host.now_playing = None
    host._portal_queue_status()
    assert host._portal_queue_display_names == {}


def test_portal_queue_id_survives_non_utf8_filename():
    from cast_portal_queue import portal_queue_id
    bad = portal_queue_id("/music/\udcff.mp3")
    assert len(bad) == 12 and bad != portal_queue_id("/music/ok.mp3")
    assert portal_queue_id("/music/ok.mp3") == portal_queue_id("/music/ok.mp3")


def test_play_key_enqueues_then_plays_the_local_result_and_hides_paths(tmp_path):
    host = QueueHost()
    path = str(tmp_path / "film.mp4")
    cast = []
    host._portal_library_path = lambda key: Path(path)
    host._portal_contributor = lambda payload: "Guest"
    host._enqueue = lambda paths: host.queue.extend(paths)
    host._cast_path = lambda p, start: cast.append((str(p), start)) or None
    message = host._portal_queue_action("play_key", {"key": "opaque"})
    assert message == "Playback requested; waiting for the TV or speaker."
    assert "receiver" not in message.lower()  # guests see this text (#599)
    assert path in host.queue and cast == [(path, 0.0)]


def test_play_key_without_a_local_copy_reports_unavailable_and_does_not_play():
    host = QueueHost()
    cast, before = [], list(host.queue)

    def missing(key):
        raise portal.PortalRequestError(404, "gone")

    host._portal_library_path = missing
    host._cast_path = lambda p, start: cast.append(p)
    with pytest.raises(portal.PortalRequestError) as error:
        host._portal_queue_action("play_key", {"key": "opaque"})
    assert (error.value.status, error.value.message) == (
        404, "That item isn't available right now; its computer may be asleep.")  # #7893 remote path
    assert cast == [] and host.queue == before


def test_play_key_is_revision_fenced_and_refuses_while_busy(tmp_path):
    host = QueueHost()
    host._portal_queue_status()
    path = tmp_path / "film.mp4"
    host._portal_library_path = lambda key: path
    host._cast_path = lambda p, start: None
    with pytest.raises(portal.PortalRequestError) as error:
        host._portal_queue_action("play_key", {"key": "k", "queue_revision": host._portal_queue_revision - 1})
    assert error.value.status == 409
    host.busy = True
    with pytest.raises(portal.PortalRequestError) as error:
        host._portal_queue_action("play_key", {"key": "k"})
    assert error.value.status == 409 and str(path) not in host.queue


class NextHost(QueueHost):
    """A host whose enqueue reaches the shared store, so placement is durable."""

    def __init__(self):
        super().__init__(with_room_service=True)

    def _enqueue(self, paths, *, position=None, expected_revision=None):
        service = self._room_service
        args = (paths,) if position is None else (paths, position)
        service.submit_queue(secrets.token_hex(8), "add" if position is None else "add_at",
                             *args, expected_revision=expected_revision)

    def _rebuild_queue(self):
        pass


def _uploaded(root: Path, name: str) -> Path:
    root.mkdir(exist_ok=True)
    path = root / f"{name}.mkv"
    path.write_bytes(b"validated media")
    return path


def _next_host(tmp_path: Path) -> "NextHost":
    host = NextHost()
    host._portal = SimpleNamespace(server=SimpleNamespace(
        uploads=SimpleNamespace(root=tmp_path / "uploads")))
    host.busy = False
    (tmp_path / "uploads").mkdir(exist_ok=True)
    return host


def test_queue_add_next_places_a_new_upload_after_the_current_item(tmp_path):
    host = _next_host(tmp_path)
    upload = _uploaded(tmp_path / "uploads", "a" * 32)
    revision = host._portal_observe_queue()

    assert host._portal_queue_action("queue_add", {
        "path": str(upload), "name": "guest.mkv", "placement": "next",
        "queue_revision": revision,
    }) == "Queued next."

    resolved = str(upload.resolve())
    assert host.queue == ["/private/one.mkv", resolved, "/private/two.mkv"]
    assert room_events.replay(host._room_service.queue.log).items == host.queue


def test_queue_add_next_places_at_front_when_nothing_playing_is_queued(tmp_path):
    host = _next_host(tmp_path)
    upload = _uploaded(tmp_path / "uploads", "b" * 32)
    host.now_playing = "/private/unlisted.mkv"   # playing media is not in Up Next
    revision = host._portal_observe_queue()

    assert host._portal_queue_action("queue_add", {
        "path": str(upload), "placement": "next", "queue_revision": revision,
    }) == "Queued next."
    assert host.queue[0] == str(upload.resolve())


def test_queue_add_still_appends_without_the_placement_field(tmp_path):
    host = _next_host(tmp_path)
    upload = _uploaded(tmp_path / "uploads", "c" * 32)

    assert host._portal_queue_action("queue_add", {"path": str(upload)}) == "Added to the queue."
    assert host.queue[-1] == str(upload.resolve())


def test_two_guests_adding_next_cannot_reorder_a_stale_queue(tmp_path):
    host = _next_host(tmp_path)
    first = _uploaded(tmp_path / "uploads", "d" * 32)
    second = _uploaded(tmp_path / "uploads", "e" * 32)
    stale = host._portal_observe_queue()

    assert host._portal_queue_action("queue_add", {
        "path": str(first), "placement": "next", "queue_revision": stale,
    }) == "Queued next."   # the accepted edit advances the revision

    with pytest.raises(portal.PortalRequestError) as error:
        host._portal_queue_action("queue_add", {
            "path": str(second), "placement": "next", "queue_revision": stale,
        })
    assert error.value.status == 409
    assert str(second.resolve()) not in host.queue


def test_add_to_up_next_on_an_already_queued_upload_moves_it(tmp_path):
    host = _next_host(tmp_path)
    upload = _uploaded(tmp_path / "uploads", "f" * 32)
    resolved = str(upload.resolve())
    host._enqueue([resolved])                     # already in Up Next, at the end
    revision = host._portal_observe_queue()

    assert host._portal_queue_action("queue_add", {
        "path": str(upload), "placement": "next", "queue_revision": revision,
    }) == "Queued next."
    assert host.queue == ["/private/one.mkv", resolved, "/private/two.mkv"]
    assert host.queue.count(resolved) == 1



@pytest.mark.parametrize("placement", ["next", "append"])
@pytest.mark.parametrize("already_queued", [False, True])
def test_remote_copy_retains_placement_after_queue_changes(tmp_path, placement, already_queued):
    host = _next_host(tmp_path)
    copied = str(tmp_path / "remote.mkv")
    host._mesh_library = SimpleNamespace(
        remote_source=lambda key: {"title": "Remote film", "name": "Peer"},
        fetch_remote=lambda *args, **kwargs: copied,
    )

    def hold(work, done, failed):
        host.copy_work, host.copy_done = work, done

    host._portal_run_async = hold
    revision = host._portal_observe_queue()
    assert "Copying" in host._portal_queue_action("queue_add_key", {
        "key": "qh:" + "a" * 32, "placement": placement, "queue_revision": revision,
    })
    assert copied not in host.queue
    # Another guest adds an item and playback advances during the transfer.
    host._enqueue(["/private/three.mkv"])
    if already_queued:
        host._enqueue([copied])
    host.now_playing = "/private/two.mkv"
    host.copy_done(host.copy_work())
    expected = ["/private/one.mkv", "/private/two.mkv"]
    expected += ([copied, "/private/three.mkv"] if placement == "next"
                 else ["/private/three.mkv", copied])
    assert host.queue == expected
    assert host.now_playing == "/private/two.mkv"
    assert host._portal_copy_status()[0]["stage"] == "ready"
    assert room_events.replay(host._room_service.queue.log).items == expected


def test_every_playback_requested_reply_uses_plain_guest_words():
    """#599: the cached-source reply (not reached by the host fakes above) is plain too.

    Source-text guard (tight to the literal layout) because that branch needs a
    mesh cache fake to reach through the action.
    """
    import re
    import cast_portal_queue

    source = Path(cast_portal_queue.__file__).read_text(encoding="utf-8")
    replies = re.findall(r'f?"Playback requested[^"]*"', source)
    assert len(replies) >= 3
    assert not [r for r in replies if "receiver" in r.lower()]
