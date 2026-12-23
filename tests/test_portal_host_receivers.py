"""Host-only receiver controls from the browser: add a Cast receiver by IP, scan again (#2175)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import portal
from portal_errors import PortalRequestError
import portal_host_receivers as receivers
import portal_receiver_diagnostics as diagnostics
from test_portal import PIN, PortalRig
import pytest

KEY = "k" * 64


def _window(**over):
    calls = []
    server = SimpleNamespace(session_key_has_capability=lambda key, cap: key == KEY or (key == "g" * 64 and cap == "room:write"))
    w = SimpleNamespace(
        _portal=SimpleNamespace(server=server), cfg={"cast_targets": ["192.168.1.9"]},
        session=None, busy=False, _cast_starting=False, external=None, devices=["TV"],
        scan_devices=lambda: calls.append("scan"),
        _scan_done=lambda devices: calls.append(("scan_done", devices)),
        _poll_device=lambda: calls.append("poll"), calls=calls)
    for name, value in over.items():
        setattr(w, name, value)
    return w


@pytest.mark.parametrize("address", ["8.8.8.8", "127.0.0.1", "224.0.0.1", "169.254.1.1",
                                     "tv.local", "192.168.1", "", 7, None, "1" * 65])
def test_only_a_private_unicast_ipv4_is_remembered(address):
    cfg = {"cast_targets": ["192.168.1.9"], "device": "TV", "device_uuid": "abc"}
    with pytest.raises(ValueError):
        receivers.remember_manual_target(cfg, address)
    assert cfg == {"cast_targets": ["192.168.1.9"], "device": "TV", "device_uuid": "abc"}


def test_target_is_selected_deduplicated_and_bounded():
    cfg = {"cast_targets": [f"10.0.0.{n}" for n in range(1, 40)], "device_uuid": "abc"}
    assert receivers.remember_manual_target(cfg, " 192.168.1.40 ") == "192.168.1.40"
    assert cfg["device"] == "192.168.1.40" and cfg["device_uuid"] == ""
    assert len(cfg["cast_targets"]) == 32 and cfg["cast_targets"][-1] == "192.168.1.40"
    receivers.remember_manual_target(cfg, "192.168.1.40")
    assert cfg["cast_targets"].count("192.168.1.40") == 1
    assert receivers.remember_manual_target({"cast_targets": "broken"}, "10.1.2.3") == "10.1.2.3"


def test_saved_targets_discard_invalid_config_entries():
    cfg = {"cast_targets": [None, 123, "", "192.168.1.9"]}
    receivers.remember_manual_target(cfg, "192.168.1.40")
    assert cfg["cast_targets"] == ["192.168.1.9", "192.168.1.40"]


def test_apply_refuses_guests_and_unknown_actions():
    w = _window()
    for payload in ({"op": "scan"}, {"op": "add", "_portal_auth_key": "g" * 64}):
        with pytest.raises(PortalRequestError) as caught:
            receivers.apply(w, payload)
        assert caught.value.status == 403
    with pytest.raises(PortalRequestError) as caught:
        receivers.apply(w, {"op": "forget", "_portal_auth_key": KEY})
    assert caught.value.status == 400 and w.calls == []
    assert receivers.apply(w, {"op": "scan", "_portal_auth_key": "g" * 64}) == {"scanning": True}
    assert w.calls == ["scan"]


def test_scan_and_add_use_the_owner_methods(monkeypatch):
    import config_persistence
    saved = []
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: saved.append(dict(cfg)))
    w = _window()
    assert receivers.apply(w, {"op": "scan", "_portal_auth_key": KEY}) == {"scanning": True}
    assert receivers.apply(w, {"op": "add", "address": "192.168.1.40", "_portal_auth_key": KEY}) == {
        "added": "192.168.1.40"}
    assert w.calls == ["scan", ("scan_done", ["TV"]), "poll"]
    assert saved and saved[0]["device"] == "192.168.1.40"
    with pytest.raises(PortalRequestError) as caught:
        receivers.apply(w, {"op": "add", "address": "8.8.8.8", "_portal_auth_key": KEY})
    assert caught.value.status == 400 and len(saved) == 1


@pytest.mark.parametrize("owned", [{"session": object()}, {"busy": True},
                                   {"_cast_starting": True}, {"external": "TV"}])
def test_a_receiver_is_never_switched_while_a_cast_is_owned(owned, monkeypatch):
    import config_persistence
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: pytest.fail("saved"))
    w = _window(**owned)
    with pytest.raises(PortalRequestError) as caught:
        receivers.apply(w, {"op": "add", "address": "192.168.1.40", "_portal_auth_key": KEY})
    assert caught.value.status == 409 and w.cfg == {"cast_targets": ["192.168.1.9"]} and w.calls == []


def test_dispatch_runs_apply_through_the_shared_owner_dispatcher(monkeypatch):
    import portal_dispatch
    seen = []

    def fake(owner, operation, payload):
        seen.append(operation)
        assert owner._closing is False  # attributes still come from the real window
        return owner._portal_handle(operation, payload)

    monkeypatch.setattr(portal_dispatch, "dispatch", fake)
    w = _window(_closing=False)
    assert receivers.dispatch(w, {"op": "scan", "_portal_auth_key": KEY}) == {"scanning": True}
    assert seen == ["host_receivers"] and w.calls == ["scan"]


@pytest.fixture
def rig():
    value = PortalRig()
    try:
        yield value
    finally:
        value.close()


def test_route_is_host_only_csrf_protected_and_forwards_a_narrow_payload(rig):
    host_token, host_csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
    guest_token, guest_csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    forwarded = []
    fallback = rig.server.dispatch

    def dispatch(operation, payload):
        if operation != "host_receivers":
            return fallback(operation, payload)
        forwarded.append(payload)
        if payload.get("address") == "8.8.8.8":
            raise PortalRequestError(400, "Enter a valid private IPv4 address for a Google Cast receiver.")
        return {"added": payload.get("address")}

    rig.server.dispatch = dispatch
    origin = f"http://{rig.host}"

    def post(body, token, csrf):
        status, raw, _ = rig.request("POST", "/api/receivers", body, origin=origin,
                                     cookie=f"sc_portal_session={token}", csrf=csrf)
        return status, json.loads(raw)

    for op in ("add", "check", "check_film", "clear_activity"):
        assert post({"op": op}, guest_token, guest_csrf)[0] == 403
    assert post({"op": "scan"}, host_token, "0" * 32)[0] == 403
    assert forwarded == []
    status, body = post({"op": "add", "address": "192.168.1.40", "path": "/etc"}, host_token, host_csrf)
    assert status == 200 and body == {"ok": True, "added": "192.168.1.40"}
    assert set(forwarded[0]) == {"op", "address", "_portal_auth_key"}
    for op in ("scan", "list", "select"):
        assert post({"op": op, "id": "fixture"}, guest_token, guest_csrf)[0] == 200
        assert forwarded[-1]["op"] == op
    status, body = post({"op": "add", "address": "8.8.8.8"}, host_token, host_csrf)
    assert status == 400 and "private IPv4" in json.dumps(body)
    assert 'id="hostReceiversPanel"' in portal._HTML


def test_clear_activity_empties_the_shared_feed_and_native_console():
    import activity_feed
    feed = activity_feed.ActivityFeed()
    feed.note("one")
    w = _window(_clear_console=lambda: w.calls.append("console"))
    w._portal.server.activity_feed = feed
    assert receivers.apply(w, {"op": "clear_activity", "_portal_auth_key": KEY}) == {"cleared": True}
    assert feed.snapshot() == [] and w.calls == ["console"]


def test_check_resolves_a_cast_host_and_refuses_dlna_or_no_selection():
    w = _window(_device=lambda: "TV", _dlna_renderer=lambda d: None, _device_host=lambda d: "192.168.1.9")
    assert receivers.apply(w, {"op": "check", "_portal_auth_key": KEY}) == {"check_host": "192.168.1.9"}
    for over in ({"_dlna_renderer": lambda d: object()}, {"_device_host": lambda d: None}):
        with pytest.raises(PortalRequestError) as caught:
            receivers.apply(_window(_device=lambda: "TV", **{"_dlna_renderer": lambda d: None,
                                                              "_device_host": lambda d: "x", **over}),
                            {"op": "check", "_portal_auth_key": KEY})
        assert caught.value.status == 400


def test_check_route_runs_one_probe_at_a_time(monkeypatch):
    import network_route_ui
    import network_routes
    monkeypatch.setattr(network_routes, "report", lambda host: {"h": host})
    monkeypatch.setattr(network_route_ui, "summary", lambda r: "route " + r["h"])
    assert diagnostics.check_route("192.168.1.9") == "route 192.168.1.9"
    assert diagnostics._CHECK.acquire(blocking=False)
    try:
        with pytest.raises(PortalRequestError) as caught:
            diagnostics.check_route("192.168.1.9")
        assert caught.value.status == 429
    finally:
        diagnostics._CHECK.release()


def test_check_film_needs_a_selected_film_and_previews_without_applying(monkeypatch):
    import video_policy
    with pytest.raises(PortalRequestError) as caught:
        receivers.apply(_window(media=None), {"op": "check_film", "_portal_auth_key": KEY})
    assert caught.value.status == 400
    media = SimpleNamespace(path="/m/a.mkv", duration=60.0, width=1920, height=1080, video_stream_index=0)
    got = receivers.apply(_window(media=media), {"op": "check_film", "_portal_auth_key": KEY})
    assert got == {"film": ["/m/a.mkv", 60.0, 1920, 1080, 0]}
    monkeypatch.setattr(video_policy, "preview", lambda *a, **k: "found")
    monkeypatch.setattr(video_policy, "describe", lambda f, w, h: "plain " + f)
    assert diagnostics.finish(dict(got)) == {"detail": "plain found"}
