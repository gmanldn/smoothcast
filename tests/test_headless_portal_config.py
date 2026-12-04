"""Config-driven portal options of the headless daemon (#2007)."""
from __future__ import annotations

import headless_portal as hp
import headless_owner


def _serve(env, cfg, saved):
    owner = headless_owner.HeadlessOwner()
    host = hp.HeadlessPortalHost(owner, cfg=cfg, save=lambda c: saved.append(dict(c)))
    required = env.get("SMOOTHCAST_PORTAL_PIN_REQUIRED", "1") != "0"
    return hp.HostedPortal(host, ("127.0.0.1", 0), "246810", pin_required=required)


def test_pin_not_required_when_house_pin_off_and_port_persisted():
    saved: list = []
    hosted = _serve({"SMOOTHCAST_PORTAL_PIN_REQUIRED": "0"}, {"portal_port": 0}, saved)
    try:
        assert hosted.server.pin_required is False
        assert hosted.url == f"http://127.0.0.1:{hosted.port}/"
        hosted.persist_port()
        assert saved[-1]["portal_port"] == hosted.port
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
