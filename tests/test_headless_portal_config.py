"""Config-driven portal options of the headless daemon (#2007)."""
from __future__ import annotations

import headless_portal as hp
import headless_owner


def _serve(env, cfg, saved):
    owner = headless_owner.HeadlessOwner()
    host = hp.HeadlessPortalHost(owner, cfg=cfg, save=lambda c: saved.append(dict(c)))
    required = env.get("SMOOTHCAST_PORTAL_PIN_REQUIRED", "1") != "0"
    return hp.HostedPortal(host, ("127.0.0.1", 0), "246810", pin_required=required)


def test_pin_not_required_when_house_pin_off_and_legacy_port_migrated():
    saved: list = []
    hosted = _serve({"SMOOTHCAST_PORTAL_PIN_REQUIRED": "0"}, {"portal_port": 58959}, saved)
    try:
        assert hosted.server.pin_required is False
        assert hosted.url == f"http://127.0.0.1:{hosted.port}/"
        hosted.persist_port()
        assert saved[-1]["portal_port"] == 0
        n = len(saved)
        hosted.persist_port()  # unchanged port: no rewrite
        assert len(saved) == n
    finally:
        hosted.close()


def test_pin_required_by_default():
    hosted = _serve({}, {"portal_port": 0}, [])
    try:
        assert hosted.server.pin_required is True and hosted.pin == "246810"
    finally:
        hosted.close()


def test_explicit_custom_port_is_not_overwritten_by_actual_binding():
    saved = []
    cfg = {"portal_port": 51000, "portal_port_custom": True}
    hosted = _serve({}, cfg, saved)
    try:
        hosted.persist_port()
        assert cfg["portal_port"] == 51000
        assert not saved
    finally:
        hosted.close()
