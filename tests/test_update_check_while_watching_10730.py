"""A build already proved is not proved again while somebody watches (#10730). Offline."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import auto_update
import update_admission
import update_installed
from portal_persistent_update import PersistentStageRunner

RUNNING, TIP, NEWER = "b" * 40, "a" * 40, "c" * 40
ALL = ["stage", "preflight", "classify", "settle", "proof"]


class Room:
    """The real runners; only the slow steps are recorded instead of run."""

    def __init__(self, monkeypatch, scope="core"):
        monkeypatch.setattr(update_admission, "shared", update_admission.Admission())
        self.busy, self.tip, self.running, self.baseline = True, TIP, RUNNING, RUNNING
        self.calls, self.quits = [], []
        self.now = 1000.0
        self.inner = update_installed.InstalledRunner(
            "/app", stage_root="/stage", installed_rev=lambda _root: self.running, latest=self.latest,
            stage=self.step("stage", "/stage/x"), spawn_apply=lambda *_: pytest.fail("no helper"),
            busy=self.is_busy, preflight=self.step("preflight", True), classify_scope=self.classify)
        self.scope = scope
        self.runner = PersistentStageRunner(
            self.inner, lambda: True, busy=self.is_busy, baseline=lambda: self.baseline,
            settle=self.step("settle", False), restart_required=self.step("proof", True),
            prepare=self.step("prepare", True), bounce=self.step("claim", True),
            quit_app=lambda: self.quits.append(self.tip), clock=lambda: self.now)
        self.now += 1000

    def step(self, name, answer):
        return lambda *_args: self.calls.append(name) or answer

    def is_busy(self):
        if isinstance(self.busy, Exception):
            raise self.busy
        return self.busy

    def latest(self):
        if isinstance(self.tip, Exception):
            raise self.tip
        return self.tip

    def classify(self, tip):
        self.calls.append("classify")
        return {"scope_for": tip, "scope_against": self.running, "scope": self.scope, "reason": "loaded_path_changed"}

    def check(self):
        """One update check: the status it leaves and the slow steps it ran."""
        self.calls = []
        return self.runner.check(), self.calls


@pytest.fixture
def room(monkeypatch):
    return Room(monkeypatch)


def test_the_same_waiting_build_is_proved_once_while_a_film_plays(room):
    first, steps = room.check()
    assert steps == ALL and first["state"] == "deferred"
    for _ in range(3):
        again, steps = room.check()
        assert steps == []
        assert again == first  # the page shows exactly the same thing
    assert not room.quits


def test_everything_is_proved_again_before_a_restart(room):
    room.check()
    room.check()
    room.busy = False
    status, steps = room.check()
    assert steps == [*ALL, "prepare", "claim"]
    assert room.quits == [TIP] and status["state"] == "restarting"


@pytest.mark.parametrize("change", [{"tip": NEWER}, {"running": "d" * 40, "baseline": "d" * 40}])
def test_a_changed_build_is_proved_in_full_even_while_watching(room, change):
    room.check()
    for name, value in change.items():
        setattr(room, name, value)
    assert room.check()[1] == ALL
    assert room.check()[1] == []


def test_a_moved_selected_build_repeats_the_restart_proof(room):
    room.check()
    room.baseline = "d" * 40
    assert room.check()[1] == ["settle", "proof"]
    assert room.check()[1] == []


def test_an_unreadable_room_counts_as_watching_and_never_restarts(room):
    room.check()
    room.busy = RuntimeError("probe")
    status, steps = room.check()
    assert steps == [] and status["casting"] is True and not room.quits


def test_a_failed_lookup_is_followed_by_a_full_check_of_the_build(room):
    room.check()
    room.tip = OSError("offline")
    assert room.check()[1] == []
    room.tip = TIP
    status, steps = room.check()
    assert steps == ["stage", "preflight", "classify"] and status["restart_scope"] == "core"
    assert room.check()[1] == []


def test_a_build_that_failed_its_check_is_tried_again_while_watching(room):
    room.inner._preflight = lambda _tip: room.calls.append("preflight") or False
    assert room.check()[1] == ["stage", "preflight"]
    assert room.check()[1] == ["stage", "preflight"]


def test_a_press_during_a_film_still_arms_the_restart(room):
    room.check()
    room.check()
    assert room.runner.apply()["armed"] is True
    assert not room.quits
    room.busy = False
    room.check()
    assert room.quits == [TIP]


def test_a_new_builds_source_check_runs_below_the_film(monkeypatch, tmp_path):
    import managed_probe
    monkeypatch.setattr(managed_probe, "entry_present", lambda _stage: True)
    lowered, ran = [], []
    monkeypatch.setattr(auto_update, "_lower", lambda cmd: lowered.append(cmd) or (["low", *cmd], {"creationflags": 4}))

    def run(cmd, **options):
        ran.append((cmd, options))
        return type("Done", (), {"returncode": 0})()

    assert auto_update.health_probe(tmp_path, env_ok=lambda _stage: True, run=run)
    assert len(lowered) == 1 and ran[0][0] == ["low", *lowered[0]]
    assert ran[0][1]["creationflags"] == 4 and ran[0][1]["cwd"] == str(tmp_path)
