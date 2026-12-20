"""Storage-only HTTP intent never aliases the room queue/cast uploader."""
from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

import portal_uploads
from test_portal import PortalRig, decode


@pytest.fixture
def room(tmp_path, monkeypatch):
    import streamer

    monkeypatch.setattr(streamer, "ffprobe", lambda _: SimpleNamespace(
        duration=1.0, audio_streams=[], has_video=True, is_audio_only=False))
    uploads = portal_uploads.UploadManager(tmp_path)
    rig = PortalRig(uploads)
    rig.server.pin_required = False
    try:
        def login(name):
            status, raw, headers = rig.request("POST", "/api/login", {"name": name, "pin": ""},
                                               origin=f"http://{rig.host}")
            assert status == 200
            return dict(cookie=headers["Set-Cookie"].split(";", 1)[0],
                        csrf=decode(raw)["csrf"], origin=f"http://{rig.host}")

        yield rig, login
    finally:
        rig.close()
        uploads.close()


def request_start(rig, auth, **overrides):
    body = dict(name="fixture.mkv", size=3, storage_only=True,
                expected_sha256=hashlib.sha256(b"abc").hexdigest())
    body.update(overrides)
    status, raw, _ = rig.request("POST", "/api/uploads", body, **auth)
    return status, decode(raw)


def test_storage_only_http_receipt_and_intent_fences(room):
    rig, login = room
    auth, other = login("Sender"), login("Other")
    status, created = request_start(rig, auth)
    assert status == 201 and created["storage_only"] is True
    path = "/api/uploads/" + created["id"]
    assert rig.request("GET", path, cookie=other["cookie"])[0] == 404
    assert rig.request("POST", path + "/complete", {"storage_only": True}, **auth)[0] == 409
    status, raw, _ = rig.request("PUT", path, b"abc", **auth,
                                 content_type="application/octet-stream",
                                 extra_headers={"Content-Range": "bytes 0-2/3"})
    assert status == 200 and not decode(raw)["ready_to_cast"]
    assert rig.request("POST", path + "/complete", {"queue": True}, **auth)[0] == 409
    for _ in range(2):
        status, raw, _ = rig.request("POST", path + "/complete", {"storage_only": True}, **auth)
        assert status == 202
        receipt = decode(raw)
        assert receipt["storage_only"] is True and receipt["receipt_saved"] is True
        assert receipt["dispatch_state"] == "stored" and "path" not in receipt
    status, raw, _ = rig.request("GET", path, cookie=auth["cookie"])
    assert status == 200 and decode(raw)["dispatch_state"] == "stored"
    assert not any(action in {"queue_add", "cast_upload", "upload_target"} for action, _ in rig.calls)


@pytest.mark.parametrize("overrides", [
    {"storage_only": "true"}, {"expected_sha256": "bad"}, {"queue": True},
    {"cast_target": "a" * 64}, {"fingerprint": "a" * 16}, {"storage_only": False},
])
def test_storage_only_rejects_mixed_or_invalid_intent(room, overrides):
    rig, login = room
    status, _ = request_start(rig, login("Sender"), **overrides)
    assert status == 400
    assert not any(action in {"queue_add", "cast_upload", "upload_target"} for action, _ in rig.calls)


def test_storage_only_rejects_mismatched_bytes(room):
    rig, login = room
    auth = login("Sender")
    status, created = request_start(rig, auth)
    assert status == 201
    path = "/api/uploads/" + created["id"]
    assert rig.request("PUT", path, b"abd", **auth, content_type="application/octet-stream",
                       extra_headers={"Content-Range": "bytes 0-2/3"})[0] == 200
    assert rig.request("POST", path + "/complete", {"storage_only": True}, **auth)[0] == 409
    status, raw, _ = rig.request("GET", path, cookie=auth["cookie"])
    assert status == 200 and decode(raw)["receipt_saved"] is False
    assert not any(action in {"queue_add", "cast_upload"} for action, _ in rig.calls)


def test_smart_upload_resumes_owned_partial_then_reuses_verified_bytes(room):
    rig, login = room
    auth, other = login("Sender"), login("Other")
    status, created = request_start(rig, auth)
    assert status == 201
    path = "/api/uploads/" + created["id"]
    assert rig.request("PUT", path, b"a", **auth, content_type="application/octet-stream",
                       extra_headers={"Content-Range": "bytes 0-0/3"})[0] == 200

    status, resumed = request_start(rig, auth)
    assert status == 200 and resumed["resumed"] is True and resumed["id"] == created["id"]
    status, raw, _ = rig.request("GET", path, cookie=auth["cookie"])
    assert status == 200 and decode(raw)["received"] == 1
    assert rig.request("PUT", path, b"bc", **auth, content_type="application/octet-stream",
                       extra_headers={"Content-Range": "bytes 1-2/3"})[0] == 200
    assert rig.request("POST", path + "/complete", {"storage_only": True}, **auth)[0] == 202

    status, reused = request_start(rig, auth, name="renamed.mkv")
    assert status == 200 and reused["reused"] is True and reused["id"] == created["id"]
    assert reused["name"] == "fixture.mkv" and reused["dispatch_state"] == "stored"
    assert reused["committed"] == 3 and reused["receipt_saved"] is True
    assert "path" not in reused
    assert rig.server.share_ledger.entries()[0]["state"] == "complete"
    status, separate = request_start(rig, other)
    assert status == 201 and separate["id"] != reused["id"]
    assert not any(action in {"queue_add", "cast_upload", "upload_target"} for action, _ in rig.calls)
