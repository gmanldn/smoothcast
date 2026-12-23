"""Host-only Python thread liveness readout (#3187)."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import portal_host_maintenance as hm
import portal_host_threads as ht


class _Handler:
    def __init__(self, host=True):
        self.server = SimpleNamespace(session_key_is_host=lambda key: host,
                                      _session_key=lambda token: "k")
        self.sent, self.errors = [], []

    def _authorized(self, *a, **k): return True
    def _throttle(self, *a, **k): return False
    def _cookie_token(self): return "t"
    def _send(self, status, payload): self.sent.append((status, payload))
    def _error(self, status, message): self.errors.append((status, message))


def test_guest_is_denied():
    handler = _Handler(host=False)
    ht.threads_response(handler)
    assert handler.errors == [(403, "Only the host computer can use this")] and not handler.sent


def test_host_gets_bounded_thread_rows_without_paths():
    stop = threading.Event()
    t = threading.Thread(target=stop.wait, name="probe-thread-3187", daemon=True)
    t.start()
    try:
        handler = _Handler()
        ht.threads_response(handler)
    finally:
        stop.set()
    (status, body), = handler.sent
    assert status == 200 and body["ok"] and body["count"] == len(body["rows"]) >= 2
    assert any("probe-thread-3187" in r and "alive" in r for r in body["rows"])
    assert len(body["rows"]) <= ht.MAX_ROWS


def test_rows_are_capped(monkeypatch):
    monkeypatch.setattr(ht.async_jobs, "thread_inventory", lambda: tuple(f"t{n}" for n in range(500)))
    handler = _Handler()
    ht.threads_response(handler)
    body = handler.sent[0][1]
    assert body["count"] == 500 and len(body["rows"]) == ht.MAX_ROWS


def test_panel_and_route_are_wired():
    html = hm.panel_html()
    for ident in ("hostThreads", "hostThreadsList", "hostThreadsRefresh"):
        assert f'id="{ident}"' in html
    assert hm.ACTIONS["threads"] == "threads_response" and hasattr(hm, "threads_response")
