"""Fire TV profiles are truthful about protocols and follow power/app state (#5120).

Simulated only: production ``dlna.discover`` runs against a loopback SSDP
responder. No physical Fire TV compatibility is claimed.
"""
from __future__ import annotations

import socket
from unittest import mock

import pytest

import dlna
from fake_receivers import allow_loopback
from fire_tv_lab import PROFILES, FakeFireTv


def _closed_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _discover(port: int):
    with allow_loopback(), mock.patch.object(dlna, "SSDP_ADDRESS", ("127.0.0.1", port)):
        return dlna.discover(timeout=0.6)


def test_profiles_claim_no_native_cast_or_dlna_and_no_physical_evidence():
    assert PROFILES
    for p in PROFILES.values():
        assert not p.native_cast and not p.native_dlna
        assert p.evidence == "simulated"


@pytest.mark.parametrize("profile,app", [("fire-tv-stock", True), ("fire-tv-stick", False)])
def test_stock_fire_tv_without_a_renderer_app_exposes_nothing(profile, app):
    tv = FakeFireTv(profile, renderer_app=app)
    tv.open_app()
    assert tv.renderer is None
    assert _discover(_closed_udp_port()) == []


def test_renderer_app_is_discovered_only_while_awake_and_foreground():
    tv = FakeFireTv("fire-tv-stick-4k", name="Lounge Stick")
    try:
        assert tv.renderer is None                 # launcher only
        tv.open_app()
        found = _discover(tv.ssdp_port)
        assert [(r.name, r.model) for r in found] == [("Lounge Stick", "FireTvApp")]
        tv.background_app()
        assert tv.renderer is None
        tv.open_app()
        tv.sleep()
        assert tv.renderer is None
        tv.wake()
        assert tv.renderer is None                 # wakes to launcher, app not resumed
        tv.open_app()
        assert len(_discover(tv.ssdp_port)) == 1
    finally:
        tv.close()
    assert tv.renderer is None
