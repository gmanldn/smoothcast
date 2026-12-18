"""Confirmed recovery offers reach the owner's one guarded LOAD (#8142). Fakes only."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import headless_owner as ho  # noqa: E402
import headless_owner_status  # noqa: E402
import receiver_watch as rw  # noqa: E402
from receiver_watch import RecoveryEvidence  # noqa: E402

EVIDENCE = RecoveryEvidence("sess", 7, "http://h/x.m3u8", 14.5)
GUARD = EVIDENCE.guard()


class Port:
    name, host = "tv", "10.0.0.2"

    def __init__(self, guarded=True, ok=True):
        self.calls, self.ok = [], ok
        if guarded:
            self.load_recovery = self._recovery

    def _recovery(self, media, start, guard):
        self.calls.append(("recovery", media, start, guard))
        return self.ok

    def load(self, media, start=0.0):
        self.calls.append(("load", media, start))
        return self.ok

    def recovery_position(self, media, evidence):
        return 49.0

    def retire(self): pass
    def connect(self): return "dev"


class Status:
    def __init__(self, cb): self.cb = cb
    def arm(self, *a, **k): pass
    def disarm(self): pass
    def start(self, d): pass
    def close(self): pass


def failed(monkeypatch, port, spawn=None, evidence=EVIDENCE):
    monkeypatch.setattr(headless_owner_status, "_record_failure", lambda: None)
    made = []
    owner = ho.HeadlessOwner(port=port, spawn=spawn, status=lambda cb: made.append(Status(cb)) or made[0])
    assert owner.handle("play", {"media": "a"})["accepted"]
    if spawn is not None:
        spawn.__self__.pop(0)()
    made[0].cb(rw.WatchEvent(rw.FAILED, "a", recovery=evidence))
    if spawn is not None:
        while spawn.__self__:
            spawn.__self__.pop(0)()
    port.calls.clear()
    return owner


def test_sync_confirmed_offer_uses_guarded_load_at_source_position(monkeypatch):
    port = Port()
    owner = failed(monkeypatch, port)
    assert owner.recover(owner.recovery_offer()["token"]) is None
    assert port.calls == [("recovery", "a", 49.0, GUARD)]
    assert owner._recovery_evidence is None


def test_unsupported_port_refuses_without_plain_load_or_reoffer(monkeypatch):
    port = Port(guarded=False)
    owner = failed(monkeypatch, port)
    assert owner.recover(owner.recovery_offer()["token"])
    assert port.calls == [] and owner.recovery_offer() is None
    assert owner.snapshot()["playback"]["owner"] is None


def test_guarded_refusal_is_not_reoffered(monkeypatch):
    port = Port()
    owner = failed(monkeypatch, port)
    port.ok = False
    assert owner.recover(owner.recovery_offer()["token"])
    assert len(port.calls) == 1 and port.calls[0][0] == "recovery"
    assert owner.recovery_offer() is None and owner._recovery_evidence is None


def test_async_confirmed_offer_carries_guard_through_worker(monkeypatch):
    work = []
    port = Port()
    owner = failed(monkeypatch, port, spawn=work.append)
    assert owner.recover(owner.recovery_offer()["token"]) is None
    assert port.calls == []
    work.pop(0)()
    assert port.calls == [("recovery", "a", 49.0, GUARD)]


def test_async_guarded_failure_is_not_reoffered(monkeypatch):
    work = []
    port = Port()
    owner = failed(monkeypatch, port, spawn=work.append)
    port.ok = False
    assert owner.recover(owner.recovery_offer()["token"]) is None
    work.pop(0)()
    assert port.calls[0][0] == "recovery"
    assert owner.recovery_offer() is None


def test_newer_play_cancels_stale_queued_recovery(monkeypatch):
    work = []
    port = Port()
    owner = failed(monkeypatch, port, spawn=work.append)
    assert owner.recover(owner.recovery_offer()["token"]) is None
    assert owner.handle("play", {"media": "b"})["accepted"]
    while work:
        work.pop(0)()
    assert [c[0] for c in port.calls] == ["load"] and port.calls[0][1] == "b"


def test_unconfirmed_failure_keeps_plain_manual_retry(monkeypatch):
    port = Port()
    owner = failed(monkeypatch, port, evidence=None)
    port.ok = True
    assert owner.recover(owner.recovery_offer()["token"]) is None
    assert port.calls[0][0] == "load"


def test_guard_is_single_use_and_stale_token_refused(monkeypatch):
    port = Port()
    owner = failed(monkeypatch, port)
    token = owner.recovery_offer()["token"]
    assert owner.recover(token) is None
    assert owner.recover(token)  # stale
    assert len(port.calls) == 1
