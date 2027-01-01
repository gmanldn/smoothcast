"""Automatic quality changes must not rewind an unknown source clock."""
from threading import Event, Lock
from types import SimpleNamespace

import pytest

from headless_owner_status import ReceiverStatusMixin


class Owner(ReceiverStatusMixin):
    def __init__(self, position):
        self._lock = Lock()
        self._closing = False
        self._load_generation = 7
        self._load_idle = Event()
        self._load_idle.set()
        self.state = {"owner": "core", "item": "film", "status": "playing"}
        self.room = SimpleNamespace(snapshot=lambda: {"playback": self.state})
        self.external = SimpleNamespace(active=lambda: False)
        self.position = position
        self.adjustments = []
        self.loads = []
        self.changes = []
        self.on_change = lambda: self.changes.append(True)
        self._port = SimpleNamespace(position=lambda: self.position, starving=lambda: True,
                                     pace=SimpleNamespace(step_down=self.adjust))

    def adjust(self, media, *, require_slow=False):
        assert require_slow  # automatic recovery must revalidate encoder evidence
        if self.adjustments:
            return False
        self.adjustments.append(media)
        return True

    def _play(self, port, media, start):
        self.loads.append((port, media, start))


@pytest.mark.parametrize("position", [None, True, "42", -1, float("nan"), float("inf"), 10**400])
def test_unknown_position_defers_without_consuming_adjustment(position):
    owner = Owner(position)
    owner._step_down(owner._port, "film", 7)
    assert not owner.adjustments and not owner.loads and not owner.changes
    owner.position = 1834.5
    owner._step_down(owner._port, "film", 7)
    assert owner.adjustments == ["film"]
    assert owner.loads == [(owner._port, "film", 1834.5)]
    assert owner.changes == [True]


@pytest.mark.parametrize("position", [0.0, 1834.5])
def test_known_position_restarts_once(position):
    owner = Owner(position)
    owner._step_down(owner._port, "film", 7)
    owner._step_down(owner._port, "film", 7)
    assert owner.loads == [(owner._port, "film", position)]
    assert owner.adjustments == ["film"] and owner.changes == [True]


@pytest.mark.parametrize("blocked", ["generation", "pause", "external", "well_fed", "missing_reader"])
def test_existing_fences_and_missing_reader(blocked):
    owner = Owner(1834.5)
    generation = 7
    if blocked == "generation":
        generation = 6
    elif blocked == "pause":
        owner.state["status"] = "paused"
    elif blocked == "external":
        owner.external.active = lambda: True
    elif blocked == "well_fed":
        owner._port.starving = lambda: False
    else:
        del owner._port.position
    owner._step_down(owner._port, "film", generation)
    assert not owner.adjustments and not owner.loads and not owner.changes
