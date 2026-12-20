"""'Sign everyone out' under the daemon keeps the daemon's PIN and endpoint in step (#3494)."""
import http.client
import json

import pytest

import error_log
import headless_owner
import headless_portal as hp
import portal_uploads

OLD = "246810"


@pytest.fixture
def served(tmp_path, monkeypatch):
    original = portal_uploads.UploadManager
    monkeypatch.setattr(hp.portal_uploads, "UploadManager", lambda *, active_playback_path: original(
        tmp_path, disk_usage=lambda p: None, active_playback_path=active_playback_path))
    room = hp.HostedPortal(hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={},
                                                 save=lambda cfg: None),
                           ("127.0.0.1", 0), OLD, pin_required=True)
    yield room
    room.close()


def call(room, method, path, body=None, cookie="", csrf=""):
    conn = http.client.HTTPConnection("127.0.0.1", room.port, timeout=10)
    head = {"Host": f"127.0.0.1:{room.port}", "Origin": f"http://127.0.0.1:{room.port}",
            "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {}),
            **({"X-CSRF-Token": csrf} if csrf else {})}
    conn.request(method, path, json.dumps(body) if body is not None else None, head)
    reply = conn.getresponse()
    return reply.status, json.loads(reply.read() or b"{}"), reply.getheader("Set-Cookie", "")


def login(room, pin):
    status, data, cookie = call(room, "POST", "/api/login", {"pin": pin, "name": "Host"})
    return status, data.get("csrf", ""), cookie.split(";", 1)[0]


def test_sign_everyone_out_updates_the_daemon_pin_and_republishes_the_endpoint(served):
    published = []
    served.on_pin_rotated = lambda pin: served.publish_endpoint(
        lambda url, pin: published.append((url, pin)))
    status, csrf, cookie = login(served, OLD)
    assert status == 200
    status, data, _ = call(served, "POST", "/api/room/access",
                           {"op": "sign_out_all", "confirmed": True}, cookie, csrf)
    assert status == 200 and data == {"ok": True, "signed_out": True}  # never the PIN
    new = served.pin
    assert new != OLD and len(new) == 6 and new.isdigit()
    assert published == [(served.url, new)]
    assert login(served, OLD)[0] != 200
    assert login(served, new)[0] == 200


def test_endpoint_carries_the_pin_only_when_one_is_required(served):
    written = []
    served.publish_endpoint(lambda url, pin: written.append(pin))
    served.pin_required = False
    served.publish_endpoint(lambda url, pin: written.append(pin))
    assert written == [OLD, None]


def test_a_failed_republish_is_logged_and_the_new_pin_stays_in_force(served, monkeypatch):
    logged = []
    monkeypatch.setattr(error_log, "log",
                        lambda message, *, exc_info=False, code=None: logged.append(code))

    def broken(_pin):
        raise OSError("runtime dir gone")

    served.on_pin_rotated = broken
    served.server.pin_rotated("135791")
    assert served.pin == "135791"
    assert logged == ["runtime.background_job_failed"]


def test_without_a_listener_the_pin_is_still_kept_in_step(served):
    served.server.pin_rotated("975310")
    assert served.pin == "975310"


def test_a_persistent_republish_failure_withdraws_the_stale_pin_endpoint(served, monkeypatch):
    import daemon_launch
    cleared, calls = [], []
    monkeypatch.setattr(daemon_launch, "clear_endpoint", lambda *a, **k: cleared.append(True))
    monkeypatch.setattr(error_log, "log", lambda *a, **k: None)

    def broken(_pin):
        calls.append(_pin)
        raise OSError("disk full")

    served.on_pin_rotated = broken
    served.server.pin_rotated("135791")
    assert served.pin == "135791"
    assert calls == ["135791", "135791"]  # one retry
    assert cleared == [True]


def test_a_transient_republish_failure_is_retried_and_nothing_is_withdrawn(served, monkeypatch):
    import daemon_launch
    cleared, published = [], []
    monkeypatch.setattr(daemon_launch, "clear_endpoint", lambda *a, **k: cleared.append(True))

    def flaky(pin):
        if not published:
            published.append("failed")
            raise OSError("try again")
        published.append(pin)

    served.on_pin_rotated = flaky
    served.server.pin_rotated("864209")
    assert published == ["failed", "864209"] and cleared == []


def test_a_successful_republish_withdraws_nothing(served, monkeypatch):
    import daemon_launch
    cleared = []
    monkeypatch.setattr(daemon_launch, "clear_endpoint", lambda *a, **k: cleared.append(True))
    served.on_pin_rotated = lambda pin: None
    served.server.pin_rotated("102938")
    assert cleared == []


def test_withdrawal_failure_never_masks_the_original_error_log(served, monkeypatch):
    import daemon_launch
    logged = []
    monkeypatch.setattr(error_log, "log", lambda message, *, exc_info=False, code=None: logged.append(code))

    def boom(*a, **k):
        raise OSError("cannot unlink")

    monkeypatch.setattr(daemon_launch, "clear_endpoint", boom)

    def broken(_pin):
        raise OSError("disk full")

    served.on_pin_rotated = broken
    served.server.pin_rotated("555555")
    assert logged == ["runtime.background_job_failed"] * 2  # withdrawal failure and the republish failure
