"""Room PIN lifecycle; no network, receiver, filesystem credentials or real clock."""
from __future__ import annotations

import pytest

from federation_pin import PIN_TTL_SECONDS, PinGate


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def gate(clock, monkeypatch):
    monkeypatch.setattr("federation_pin.generate_pin", lambda: "01234567")
    return PinGate("Café Room", clock=clock)


def test_default_closed_and_exact_name(gate):
    assert gate.check("8.8.8.8", "Café Room", "01234567") is None
    assert gate.rotate() == "01234567"
    for name in ("café Room", "Cafe\u0301 Room", "Café Room "):
        assert gate.check("8.8.8.8", name, "01234567") is None
    generation = gate.check("8.8.8.8", "Café Room", "01234567")
    assert generation == 1 and gate.is_current(generation)


@pytest.mark.parametrize("pin", [None, 1234567, "1234567", "１２３４５６７８", "01234568"])
def test_invalid_pin(gate, pin):
    gate.rotate()
    assert gate.check("8.8.8.8", "Café Room", pin) is None


@pytest.mark.parametrize("name", ["", " ", "x\n", "x\u202e", "x" * 129, "\ud800"])
def test_invalid_owner_room_name(name):
    with pytest.raises(ValueError, match="invalid room name"):
        PinGate(name)


def test_rotation_invalidates_pending_generation_even_if_pin_repeats(gate):
    gate.rotate()
    old = gate.check("8.8.8.8", "Café Room", "01234567")
    gate.rotate()
    assert not gate.is_current(old)
    new = gate.check("8.8.8.8", "Café Room", "01234567")
    assert new == 2 and gate.is_current(new)
    assert not gate.is_current(True)


def test_rotation_changes_pin_and_preserves_source_budget(gate, monkeypatch):
    gate.rotate()
    for _ in range(4):
        assert gate.check("8.8.8.8", "Café Room", "99999999") is None
    monkeypatch.setattr("federation_pin.generate_pin", lambda: "98765432")
    assert gate.rotate() == "98765432"
    assert gate.check("8.8.8.8", "Café Room", "01234567") is None
    assert gate.check("8.8.8.8", "Café Room", "98765432") is None
    assert gate.check("1.1.1.1", "Café Room", "98765432") == 2


def test_expiry_boundary_and_closed_generation(gate, clock):
    gate.rotate()
    clock.now = PIN_TTL_SECONDS - 0.001
    generation = gate.check("8.8.8.8", "Café Room", "01234567")
    assert gate.is_current(generation)
    clock.now = PIN_TTL_SECONDS
    assert not gate.is_current(generation)
    assert gate.check("8.8.8.8", "Café Room", "01234567") is None
    gate.rotate()
    generation = gate.check("8.8.8.8", "Café Room", "01234567")
    gate.close()
    assert not gate.is_current(generation)
    assert gate.check("8.8.8.8", "Café Room", "01234567") is None


def test_close_reopen_does_not_reset_room_budget(gate):
    gate.rotate()
    for i in range(1, 31):
        assert gate.check(f"8.8.8.{i}", "Café Room", "99999999") is None
    gate.close()
    gate.rotate()
    assert gate.check("1.1.1.1", "Café Room", "01234567") is None


def test_bad_clock_fails_closed(gate, clock):
    clock.now = 100.0
    gate.rotate()
    generation = gate.check("8.8.8.8", "Café Room", "01234567")
    for bad in (99.0, float("nan"), float("inf")):
        clock.now = bad
        assert not gate.is_current(generation)
        assert gate.check("8.8.8.8", "Café Room", "01234567") is None
    with pytest.raises(ValueError, match="invalid enrolment clock"):
        gate.rotate()
    clock.now = 101.0
    assert not gate.is_current(generation)


def test_malformed_attempts_consume_budget(gate):
    gate.rotate()
    for _ in range(5):
        assert gate.check("8.8.8.8", None, None) is None
    assert gate.check("8.8.8.8", "Café Room", "01234567") is None
    assert gate.check("1.1.1.1", "Café Room", "01234567") == 1


def test_no_plaintext_pin_retained(gate):
    pin = gate.rotate()
    key, digest, expiry = gate._verifier
    assert len(key) == len(digest) == 32 and expiry == PIN_TTL_SECONDS
    assert pin not in repr(gate) and pin not in repr(vars(gate))
