"""Port-lease planner; pure, no network, router, firewall or real clock."""
from __future__ import annotations

from federation_port_lease import (
    LEASE_SECONDS, PNODE_PORT, Action, Journal, Mapping, Reach, classify, plan)

NOW = 1000.0


def clk():
    return NOW


def m(ip="192.168.1.5", exp=NOW + LEASE_SECONDS, port=PNODE_PORT):
    return Mapping(port, ip, PNODE_PORT, exp)


def p(**kw):
    base = dict(listener_ready=True, gateway_authenticated=True, gateway_id="gw1",
                local_ip="192.168.1.5", existing=None, journal=None, clock=clk)
    base.update(kw)
    return plan(**base).action


def test_no_listener_does_nothing_or_releases_owned():
    assert p(listener_ready=False) is Action.NONE
    assert p(listener_ready=False, journal=Journal("gw1", m())) is Action.RELEASE


def test_unauthenticated_gateway_is_manual():
    assert p(gateway_authenticated=False) is Action.MANUAL


def test_create_when_free():
    assert p() is Action.CREATE


def test_foreign_mapping_never_touched():
    assert p(existing=m()) is Action.MANUAL
    assert p(existing=m(ip="192.168.1.9"), journal=Journal("gw1", m())) is Action.MANUAL


def test_owned_renews_only_past_half_life():
    j = Journal("gw1", m())
    assert p(existing=m(), journal=j) is Action.NONE
    old = m(exp=NOW + 100)
    assert p(existing=old, journal=Journal("gw1", old)) is Action.RENEW


def test_ip_change_remaps_owned():
    j = Journal("gw1", m(ip="192.168.1.4"))
    assert p(existing=m(ip="192.168.1.4"), journal=j) is Action.REMAP


def test_expired_journal_is_not_owned():
    old = m(exp=NOW - 1)
    assert p(existing=old, journal=Journal("gw1", old)) is Action.MANUAL


def test_router_change_creates_fresh():
    assert p(journal=Journal("other", m())) is Action.CREATE


def test_classify():
    ok = dict(external_ip="8.8.8.8", supported=True, plan_action=Action.NONE,
              challenge_ok=True, independent_observer=True)
    assert classify(**ok) is Reach.VERIFIED
    assert classify(**{**ok, "independent_observer": False}) is Reach.UNVERIFIED
    assert classify(**{**ok, "challenge_ok": None}) is Reach.UNVERIFIED
    assert classify(**{**ok, "external_ip": "100.64.1.1"}) is Reach.CGNAT
    assert classify(**{**ok, "external_ip": "10.0.0.2"}) is Reach.CGNAT
    assert classify(**{**ok, "supported": False}) is Reach.UNSUPPORTED
    assert classify(**{**ok, "plan_action": Action.MANUAL}) is Reach.CONFLICT
