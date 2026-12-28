"""Batch queue edits must fit the request-body cap at the 1000-item limit (Refs #1812)."""
import hashlib
import io
import json

import pytest

import portal


def _handler(raw: bytes):
    h = portal._Handler.__new__(portal._Handler)
    h.headers = {"Content-Length": str(len(raw))}
    h.rfile = io.BytesIO(raw)
    return h


def _ids(n):
    # Same shape as cast_portal_queue.portal_queue_id (12 hex chars).
    return [hashlib.sha256(f"/m/{i}".encode()).hexdigest()[:12] for i in range(n)]


def _body(action, ids):
    return json.dumps({"action": action, "ids": ids, "direction": "earlier",
                       "queue_revision": 9_999_999,
                       "queue_command_id": "bulk-lzzzzzzz-zzzz"},
                      separators=(",", ":")).encode()


@pytest.mark.parametrize("action", ["queue_remove", "queue_move"])
def test_thousand_item_batch_fits_the_cap(action):
    raw = _body(action, _ids(1000))
    assert len(raw) > portal.MAX_BODY
    assert _handler(raw)._body(allow_queue_batch=True)["ids"] == _ids(1000)


def test_large_body_rejected_for_non_batch_endpoints():
    with pytest.raises(portal.PortalRequestError) as err:
        _handler(_body("queue_remove", _ids(1000)))._body()
    assert err.value.status == 413


def test_large_body_rejected_when_action_is_not_a_batch_edit():
    raw = _body("seek", _ids(1000))
    with pytest.raises(portal.PortalRequestError) as err:
        _handler(raw)._body(allow_queue_batch=True)
    assert err.value.status == 413


def test_batch_cap_is_hard_limit():
    raw = _body("queue_remove", _ids(1000)) + b" " * 20000
    with pytest.raises(portal.PortalRequestError) as err:
        _handler(raw)._body(allow_queue_batch=True)
    assert err.value.status == 413


@pytest.mark.parametrize("depth", [20_000, 200_000])
def test_deeply_nested_json_is_a_400_not_a_recursion_crash(depth):
    # state_import accepts a multi-megabyte body, so nesting can exceed the interpreter's recursion limit.
    raw = b'{"a":' * depth + b"1" + b"}" * depth
    with pytest.raises(portal.PortalRequestError) as err:
        _handler(raw)._body(max_bytes=portal.IMPORT_MAX_BODY)
    assert err.value.status == 400
