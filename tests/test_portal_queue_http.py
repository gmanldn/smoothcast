from dataclasses import dataclass, field

import portal_queue_http


@dataclass
class FakePortalHost:
    queue_ids: set[str] = field(default_factory=lambda: {"q1"})
    calls: list = field(default_factory=list)
    result: tuple[int, str] = (202, "Queue updated")

    def execute_queue_command(self, participant_id, body, *, session_key=None):
        self.calls.append((participant_id, body, session_key))
        return self.result


def test_queue_handler_uses_fake_host_without_http_or_sockets():
    host = FakePortalHost()
    body = {"action": "queue_move", "id": "q1", "position": 0,
            "queue_command_id": "q-command"}

    reply = portal_queue_http.dispatch_queue_edit(
        host, "participant", "queue_move", body, session_key="session-key")

    assert reply == portal_queue_http.QueueReply(202, "Queue updated", "q-command")
    assert host.calls == [("participant", body, "session-key")]


def test_queue_handler_rejects_malformed_item_before_host_dispatch():
    host = FakePortalHost()

    reply = portal_queue_http.dispatch_queue_edit(
        host, "participant", "queue_remove", {"id": None})

    assert reply == portal_queue_http.QueueReply(
        404, "That queue item is no longer here", error_code="room.queue_item_gone")
    assert not host.calls


def test_queue_handler_rejects_invalid_position_before_host_dispatch():
    host = FakePortalHost()

    reply = portal_queue_http.dispatch_queue_edit(
        host, "participant", "queue_move", {"id": "q1", "position": True})

    assert reply == portal_queue_http.QueueReply(
        400, "Queue position must be a non-negative integer")
    assert not host.calls


def test_non_queue_action_is_left_to_the_other_handler():
    host = FakePortalHost()

    assert portal_queue_http.dispatch_queue_edit(
        host, "participant", "seek", {"value": 10}) is None
    assert not host.calls


def test_batch_move_routes_through_receipt_and_revision_fence():
    host = FakePortalHost()
    body = {"action": "queue_move", "ids": ["q1", "q2"], "direction": "earlier",
            "queue_revision": 3, "queue_command_id": "batch-move"}
    reply = portal_queue_http.dispatch_queue_edit(host, "participant", "queue_move", body)
    assert reply.status == 202
    assert host.calls == [("participant", body, None)]


def test_batch_remove_replay_reaches_authoritative_receipt_after_items_disappear():
    host = FakePortalHost(queue_ids=set())
    body = {"action": "queue_remove", "ids": ["q1", "q2"],
            "queue_revision": 3, "queue_command_id": "batch-remove"}
    reply = portal_queue_http.dispatch_queue_edit(host, "participant", "queue_remove", body)
    assert reply.status == 202
    assert host.calls == [("participant", body, None)]


def test_batch_rejects_duplicates_and_bad_direction_without_dispatch():
    host = FakePortalHost()
    for ids, direction in [(["q1", "q1"], "earlier"), (["q1"], "sideways"),
                           ([], "earlier"), ([{}], "earlier")]:
        body = {"ids": ids, "direction": direction}
        assert portal_queue_http.dispatch_queue_edit(
            host, "participant", "queue_move", body).status == 400
    assert not host.calls


def test_batch_bounds_are_exact_and_rejected_before_dispatch():
    bad = [
        [f"q{i}" for i in range(1001)], [""], ["x" * 65], [True], [1], "q1",
        None, {"q1": 1},
    ]
    for action in ("queue_remove", "queue_move"):
        host = FakePortalHost()
        for ids in bad:
            body = {"ids": ids, "direction": "later"}
            assert portal_queue_http.dispatch_queue_edit(
                host, "p", action, body).status == 400, (action, str(ids)[:20])
        for extra in ({"id": "q1"}, {"position": 0}):
            assert portal_queue_http.dispatch_queue_edit(
                host, "p", action, {"ids": ["q1"], "direction": "later", **extra}
            ).status == 400
        assert not host.calls
        for ids in ([f"q{i}" for i in range(1000)], ["x" * 64]):
            body = {"ids": ids, "direction": "later"}
            assert portal_queue_http.dispatch_queue_edit(
                host, "p", action, body).status == 202
        assert len(host.calls) == 2


def test_singular_remove_replay_bypasses_stale_queue_projection():
    from test_portal import PortalRig, decode, login

    rig = PortalRig(queue=[{"id": "one", "title": "one.mkv", "duration": 0}])
    try:
        _, result, cookie = login(rig)
        origin = f"http://{rig.host}"
        rig.request("GET", "/api/status", cookie=cookie)
        command = {"action": "queue_remove", "id": "one",
                   "queue_revision": 0, "queue_command_id": "remove-once"}

        def send(body):
            return rig.request("POST", "/api/action", body, cookie=cookie,
                               csrf=result["csrf"], origin=origin)

        first_status, first_body, _ = send(command)
        assert first_status == 202
        rig.queue = []
        rig.request("GET", "/api/status", cookie=cookie)
        assert "one" not in rig.server.queue_ids
        replay_status, replay_body, _ = send(command)
        assert replay_status == 202
        assert decode(replay_body) == decode(first_body)
        altered_status, _, _ = send({**command, "id": "other"})
        assert altered_status == 409
        assert [action for action, _ in rig.calls].count("queue_remove") == 1
    finally:
        rig.close()


def test_singular_unknown_item_uses_authoritative_rejection():
    host = FakePortalHost(queue_ids=set(), result=(404, "That queue item is no longer here"))
    command = {"action": "queue_remove", "id": "gone", "queue_revision": 7,
               "queue_command_id": "fresh-edit"}
    reply = portal_queue_http.dispatch_queue_edit(host, "participant", "queue_remove", command)
    assert reply.status == 404
    assert reply.error_code == "room.queue_item_gone"
    assert host.calls == [("participant", command, None)]


def test_add_key_routes_through_the_receipt_and_revision_fence():
    host = FakePortalHost()
    body = {"action": "queue_add_key", "key": "qh:" + "a" * 32,
            "queue_revision": 2, "queue_command_id": "add-key-1"}
    reply = portal_queue_http.dispatch_queue_edit(host, "participant", "queue_add_key", body)
    assert reply == portal_queue_http.QueueReply(202, "Queue updated", "add-key-1")
    assert host.calls == [("participant", body, None)]


def test_add_key_rejects_a_malformed_search_key_before_host_dispatch():
    host = FakePortalHost()
    for bad in ("../etc/passwd", "qh:short", 5, None, "qh:" + "G" * 32):
        reply = portal_queue_http.dispatch_queue_edit(
            host, "participant", "queue_add_key",
            {"action": "queue_add_key", "key": bad})
        assert reply == portal_queue_http.QueueReply(400, "That search result is not valid"), bad
    assert not host.calls


def test_play_key_routes_through_the_receipt_and_rejects_a_malformed_key():
    host = FakePortalHost()
    body = {"action": "play_key", "key": "qh:" + "a" * 32,
            "queue_revision": 2, "queue_command_id": "play-key-1"}
    reply = portal_queue_http.dispatch_queue_edit(host, "participant", "play_key", body)
    assert reply == portal_queue_http.QueueReply(202, "Queue updated", "play-key-1")
    assert host.calls == [("participant", body, None)]
    host = FakePortalHost()
    reply = portal_queue_http.dispatch_queue_edit(
        host, "participant", "play_key", {"action": "play_key", "key": "../x"})
    assert reply == portal_queue_http.QueueReply(400, "That search result is not valid")
    assert not host.calls


def test_neighbour_move_needs_no_position_and_carries_moved():
    host = FakePortalHost()
    for moved in (True, False):
        host.execute_queue_command = lambda *_args, **_kw: (
            202, portal_queue_http.MoveNotice("reply", moved))
        reply = portal_queue_http.dispatch_queue_edit(
            host, "p", "queue_move", {"id": "q1", "before_id": "q2", "queue_command_id": "c"})
        assert (reply.status, reply.message, reply.moved) == (202, "reply", moved)


def test_neighbour_choices_are_ordered_nearest_first():
    neighbours = portal_queue_http.move_neighbours
    assert neighbours({"id": "x", "before_id": "c", "prev_id": "b", "next_id": "d"}) == [
        ("before", "c"), ("after", "b"), ("before", "d")]
    assert neighbours({"id": "x", "after_id": "b", "prev_id": "a", "next_id": None}) == [
        ("after", "b"), ("after", "a")]


def test_malformed_neighbour_moves_are_rejected_before_dispatch():
    host = FakePortalHost()
    for fields in ({"before_id": "q2", "after_id": "q3"}, {"before_id": "q2", "position": 0},
                   {"prev_id": "q2"}, {"before_id": None}, {"before_id": "q1"}, {"before_id": 2},
                   {"after_id": ""}, {"after_id": "x" * 65}, {"after_id": "q2", "next_id": "q1"}):
        assert portal_queue_http.dispatch_queue_edit(
            host, "p", "queue_move", {"id": "q1", **fields}).status == 400, fields
    assert portal_queue_http.dispatch_queue_edit(
        host, "p", "queue_move", {"ids": ["q1"], "direction": "later", "before_id": "q2"}).status == 400
    assert not host.calls
