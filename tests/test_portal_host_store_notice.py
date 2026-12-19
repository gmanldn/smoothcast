"""Host-only web banner for data files set aside at start-up (#2094, #701)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import portal
import portal_host_maintenance as hm
import portal_host_store_notice as sn
import store


class _Handler:
    def __init__(self, host=True):
        self.server = SimpleNamespace(session_key_is_host=lambda key: host,
                                      _session_key=lambda token: "k")
        self.sent, self.errors = [], []

    def _cookie_token(self): return "t"
    def _send(self, status, payload): self.sent.append((status, payload))
    def _error(self, status, message): self.errors.append((status, message))


def _clean(monkeypatch):
    monkeypatch.setattr(store, "QUARANTINED", [])
    monkeypatch.setattr(store, "FUTURE_SET_ASIDE", [])


def test_guest_is_denied_even_when_a_file_was_set_aside(monkeypatch):
    _clean(monkeypatch)
    store.QUARANTINED.append("settings.json")
    handler = _Handler(host=False)
    sn.store_notice_response(handler)
    assert handler.errors == [(403, "Only the host computer can use this")] and not handler.sent


def test_host_gets_no_notice_when_nothing_was_set_aside(monkeypatch):
    _clean(monkeypatch)
    handler = _Handler()
    sn.store_notice_response(handler)
    assert handler.sent == [(200, {"ok": True, "notice": None})]


def test_host_gets_the_catalogued_banner_for_a_newer_schema_file(tmp_path, monkeypatch):
    _clean(monkeypatch)
    (tmp_path / "new.json").write_text(json.dumps({"_schema": 99}))
    assert store.Store(tmp_path / "new.json", schema=1).read() == {}
    handler = _Handler()
    sn.store_notice_response(handler)
    (status, body), = handler.sent
    notice = body["notice"]
    assert status == 200 and notice["code"] == "app.store_future_schema"
    assert "new.json" in notice["message"] and str(tmp_path) not in json.dumps(notice)
    assert notice["steps"] and all(isinstance(step, str) for step in notice["steps"])


def test_corrupt_only_uses_the_corrupt_code(tmp_path, monkeypatch):
    _clean(monkeypatch)
    (tmp_path / "bad.json").write_text("{nope")
    store.Store(tmp_path / "bad.json", schema=1).read()
    assert sn.notice()["code"] == "app.store_corrupt_set_aside"


def test_banner_and_route_are_served_to_the_room_page():
    html = portal._HTML
    for ident in ("hostStoreNotice", "hostStoreNoticeMessage", "hostStoreNoticeSteps",
                  "hostStoreNoticeDismiss"):
        assert f'id="{ident}"' in html
    assert '<section id="hostStoreNotice" class="host-notice" role="alert" hidden' in html
    assert 'post("/api/update",{action:"store_notice"})' in html
    assert hm.ACTIONS["store_notice"] == "store_notice_response"
    # Text only: the page never writes notice text as HTML.
    script = sn.PANEL.split("<script", 1)[1]
    assert "innerHTML" not in script and ".textContent=n.message" in script
