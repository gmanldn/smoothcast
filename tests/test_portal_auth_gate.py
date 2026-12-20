"""Characterization (#689): every authenticated route in the table refuses an anonymous caller.

Pins the auth gate before ``do_GET``/``do_POST`` dispatch through ``portal_routing``.
"""
from __future__ import annotations

import pytest

import portal_routing
from test_portal import PortalRig

DENIED = {401, 403}
AUTHED = [r for r in portal_routing.ROUTES if r.auth and not r.prefix and "{" not in r.path]


@pytest.fixture()
def rig():
    r = PortalRig()
    yield r
    r.server.shutdown()
    r.server.server_close()


@pytest.mark.parametrize("route", AUTHED, ids=lambda r: f"{r.method} {r.path}")
def test_anonymous_caller_is_refused(rig, route):
    body = {} if route.method == "POST" else None
    got = rig.request(route.method, route.path, body)
    status = got[0] if isinstance(got, tuple) else got.status
    assert status in DENIED, f"{route.method} {route.path} answered {status} without a session"


@pytest.mark.parametrize("pin", ["\ud800", "12\udfff456", "\ud83d" * 4])
def test_login_with_lone_surrogate_pin_is_refused_not_500(rig, pin):
    """#2607: a JSON \\ud800 escape must be a 401, never an encoding crash."""
    status, _, _ = rig.request("POST", "/api/login", {"pin": pin, "name": "Sam"},
                               origin=f"http://{rig.host}")
    assert status == 401


def test_secret_equal_tolerates_surrogates():
    import portal
    assert portal._secret_equal("123456", "123456")
    assert not portal._secret_equal("\ud800", "123456")
    assert not portal._secret_equal("123456", "\udfff")
