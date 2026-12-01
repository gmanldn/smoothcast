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


def test_queue_handler_rejects_stale_item_before_host_dispatch():
    host = FakePortalHost()

    reply = portal_queue_http.dispatch_queue_edit(
        host, "participant", "queue_remove", {"id": "gone"})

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
