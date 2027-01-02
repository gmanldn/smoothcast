"""Waiting updates install together, at most once every 30 minutes (#10845).

The real daemon wiring (``build_runner``), claim and receipt with a fake clock, build
and service: no sleeps, network, service, receiver or GUI.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import auto_update as updater
import install_location
import managed_activation
import portal_update_runner
import portal_update_status
import update_admission
import update_installed
import update_managed
import version
from test_portal_update_button_3987 import HARNESS, _block

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux user service")

MINUTE = 60
START = 1_800_000_000


def build(number: int) -> str:
    return f"{number:040x}"


class House:
    """One computer: its clock, its receipt on disk and the build its service runs."""

    def __init__(self, monkeypatch, root: Path, box: dict[str, House]):
        box["house"] = self
        self.root, self.patch = root, monkeypatch
        self.now = float(START)
        self.tip = self.running = self.selected = build(1)
        self.casting = self.settles = self.page = self.stuck = False
        self.installs: list[tuple[int, str]] = []
        self.runner = None
        self.start_service()

    @property
    def receipt(self) -> Path:
        return self.root / "service-bounce.json"

    def leave(self):
        """The daemon goes away for the update; the supervisor decides what runs next."""
        if self.stuck:
            raise RuntimeError("Playback started")
        self.installs.append((round((self.now - START) / MINUTE), self.tip))

    def start_service(self, running: str | None = None):
        """A new service process: nothing but the disk survives."""
        if running is not None:
            self.running = self.selected = running
        self.patch.setattr(version, "RUNNING_REVISION", self.running)
        self.patch.setattr(update_admission, "shared", update_admission.Admission())
        self.runner = portal_update_runner.build_runner(
            {}, root=self.root, busy=lambda: self.casting, quit_app=self.leave,
            idle_only=True, page_open=lambda: self.page)
        assert isinstance(self.runner, portal_update_runner.PersistentStageRunner)

    def merge(self, number: int):
        self.tip = build(number)

    def check_for(self, minutes: int):
        """The two-minute check, for this long or until the service leaves."""
        before = len(self.installs)
        for _ in range(minutes // 2):
            self.now += 2 * MINUTE
            self.runner.check()
            if len(self.installs) > before:
                return

    def install_first(self):
        """An automatic installation at minute 2 that took effect."""
        self.merge(2)
        self.check_for(2)
        assert self.installs == [(2, build(2))]
        self.start_service(build(2))


@pytest.fixture
def house(monkeypatch, tmp_path):
    box: dict[str, House] = {}
    monkeypatch.setattr(updater, "setting_enabled", lambda _: True)
    monkeypatch.setattr(updater, "service_stage_root", lambda: tmp_path)
    monkeypatch.setattr(updater, "_stage_state", lambda _: {"commit": box["house"].tip})
    monkeypatch.setattr(updater, "selected_revision", lambda _: box["house"].selected)
    monkeypatch.setattr(updater, "managed_running_commit", lambda _: box["house"].selected)
    monkeypatch.setattr(updater, "settle_generation", lambda *a, **k: box["house"].settles)
    monkeypatch.setattr(updater, "service_restart_proof", lambda *a: True)
    monkeypatch.setattr(updater, "prepare_service_candidate", lambda *a, **k: True)
    monkeypatch.setattr(updater, "automatic_retry_blocked", lambda *a: False)
    monkeypatch.setattr(managed_activation, "pending_transaction", lambda _: None)
    monkeypatch.setattr(updater.time, "time", lambda: box["house"].now)
    monkeypatch.setattr(install_location, "boot_service_registered", lambda _: True)
    monkeypatch.setenv("SMOOTHCAST_PNODE_STAGE_OWNER", "1")

    class Staged:
        """A verified newest build; what differs from the running one is an update."""
        tip = property(lambda self: box["house"].tip)

        def check(self):
            return None

        def snapshot(self):
            return {"state": "current" if self.tip == box["house"].running else "available"}

    monkeypatch.setattr(update_installed, "InstalledRunner", lambda *a, **k: Staged())
    modules = {"auto_update": updater, "install_location": install_location}
    monkeypatch.setattr(update_managed, "_load_setup_module", lambda root, name, *rest: modules[name])
    init = portal_update_runner.PersistentStageRunner.__init__
    monkeypatch.setattr(portal_update_runner.PersistentStageRunner, "__init__",
                        lambda self, *a, **k: init(self, *a, **{**k, "clock": lambda: box["house"].now}))
    return House(monkeypatch, tmp_path, box)


def test_updates_that_arrive_within_30_minutes_install_together_as_the_newest(house):
    house.install_first()
    for number in range(3, 17):  # a merge before every check
        house.merge(number)
        house.check_for(2)
        shown = house.runner.snapshot()
        assert (shown["state"], shown["bounce_blocked"]) == ("deferred", "grouped")
        assert "30 minutes" in shown["message"]
    assert len(house.installs) == 1
    house.merge(17)
    house.check_for(2)
    assert house.installs[1:] == [(32, build(17))]


@pytest.mark.parametrize("running", [2, 3], ids=["same build", "waiting build taken by the restart"])
def test_another_restart_does_not_shorten_the_wait(house, running):
    house.install_first()
    house.merge(3)
    house.check_for(10)
    house.start_service(build(running))
    house.merge(4)
    house.check_for(40)
    assert house.installs[1:] == [(32, build(4))]


def test_a_press_installs_at_once_and_does_not_move_the_30_minutes(house):
    house.install_first()
    house.merge(3)
    house.check_for(8)
    assert len(house.installs) == 1
    assert house.runner.apply()["restarted"] is True
    assert house.installs[1:] == [(10, build(3))]
    house.start_service(build(3))
    house.merge(4)
    house.check_for(40)
    assert house.installs[2:] == [(32, build(4))]


def test_a_press_that_could_not_restart_keeps_the_30_minutes(house):
    house.install_first()
    house.merge(3)
    house.check_for(8)
    house.stuck = True
    assert house.runner.apply()["restarted"] is False
    house.stuck, house.runner._armed = False, False
    house.check_for(40)
    assert house.installs[1:] == [(32, build(3))]


def test_a_press_during_a_cast_installs_when_it_ends(house):
    house.install_first()
    house.merge(3)
    house.casting = True
    house.check_for(6)
    assert house.runner.apply()["armed"] is True
    house.casting = False
    house.check_for(2)
    assert house.installs[1:] == [(10, build(3))]


def test_a_failed_update_does_not_delay_the_next_one(house):
    house.merge(2)
    house.check_for(2)
    house.start_service(build(1))  # refused or rolled back: the old build runs again
    house.merge(3)
    house.check_for(2)
    assert house.installs == [(2, build(2)), (4, build(3))]


def test_a_failed_update_after_one_without_a_restart_does_not_delay_the_next(house):
    house.selected = build(2)  # applied without a restart: selected, while build 1 stays loaded
    house.merge(3)
    house.check_for(2)
    house.start_service(build(2))  # build 3 was refused; the service starts the selected build
    house.merge(4)
    house.check_for(2)
    assert house.installs == [(2, build(3)), (4, build(4))]


def test_a_failed_press_does_not_bring_an_older_failure_back(house):
    house.merge(2)
    house.check_for(2)
    house.start_service(build(1))
    house.merge(3)
    house.now += 2 * MINUTE
    assert house.runner.apply()["restarted"] is True
    house.start_service(build(3))
    house.merge(4)
    house.check_for(2)
    assert house.installs[2:] == [(6, build(4))]


def test_a_repair_of_the_selected_build_is_not_delayed(house):
    house.install_first()
    house.merge(3)
    house.selected = build(3)  # already selected, but the service still runs the old build
    house.check_for(2)
    assert house.installs[1:] == [(4, build(3))]


@pytest.mark.parametrize("text", [
    None, "", "[]", "{", '{"automatic": 5}', '{"automatic": {"at": "soon", "from": "x"}}',
    '{"automatic": {"at": true, "from": []}}', '{"automatic": {"at": 1800000000}}',
    '{"automatic": {"at": 1800000000, "from": "x"}}',
    json.dumps({"commit": build(1), "at": START - 200, "pid": 1}),
], ids=str)
def test_a_first_start_or_an_unusable_record_does_not_delay(house, text):
    if text is not None:
        house.receipt.write_text(text, encoding="utf-8")
    house.merge(2)
    house.check_for(2)
    assert house.installs == [(2, build(2))]


@pytest.mark.parametrize("jump", [-400 * 86400, -3600, 400 * 86400], ids=["far back", "an hour back", "far ahead"])
def test_a_clock_that_jumps_never_blocks_updates(house, jump):
    house.install_first()
    house.merge(3)
    house.check_for(4)
    house.now += jump
    house.runner._started = house.now - 10 * MINUTE  # uptime uses a clock that cannot jump
    house.check_for(2)
    assert [tip for _, tip in house.installs[1:]] == [build(3)]


def test_a_cast_still_holds_a_due_update(house):
    house.install_first()
    house.merge(3)
    house.casting = True
    house.check_for(60)
    assert len(house.installs) == 1
    house.casting = False
    house.check_for(2)
    assert house.installs[1:] == [(64, build(3))]


def test_an_open_page_gets_its_hour_and_not_30_minutes_more(house):
    house.install_first()
    house.merge(3)
    house.page = True
    house.check_for(120)
    assert house.installs[1:] == [(64, build(3))]


def test_an_update_without_a_restart_is_applied_at_once(house):
    house.install_first()
    house.merge(3)
    house.settles = True
    house.check_for(2)
    assert house.runner.snapshot().get("bounce_blocked") != "grouped"
    assert len(house.installs) == 1


def test_an_unreadable_record_check_does_not_block(house, monkeypatch):
    house.install_first()
    monkeypatch.setattr(updater, "automatic_install_waits", lambda *a: 1 / 0)
    house.merge(3)
    house.check_for(2)
    assert house.installs[1:] == [(4, build(3))]


def test_a_grouped_update_does_not_ask_the_update_server_every_ten_seconds(monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)  # the interval itself is under test; the runner is a fake
    now = [1000.0]
    jobs = SimpleNamespace(scope=lambda **k: None, submit=lambda *a: SimpleNamespace(done=lambda: True))
    runner = SimpleNamespace(check=lambda: None)
    snapshot = {"state": "deferred", "casting": False, "bounce_blocked": "grouped"}

    def ask():
        return portal_update_status.request_check(runner, snapshot, clock=lambda: now[0], runtime=jobs)

    assert ask() == "scheduled"
    now[0] += 29
    assert ask() == "backoff"
    now[0] += 1
    assert ask() == "scheduled"


PAGE = r"""
const grouped={ok:true,can_start:true,state:"deferred",needs_restart:true,auto_restart:true,casting:false,
  bounce_blocked:"grouped",message:"Updates install together, at most once every 30 minutes.",
  home:{state:"deferred",headline:"Update prepared",action:"check"}};
async function tick(extra){payload={...grouped,...extra};now+=60001;window.updateTick();await new Promise(setImmediate)}
(async()=>{
  await tick({});
  assert.equal(btn.hidden,false);
  assert.equal(btn.textContent,"Restart now");
  assert.equal(btn.disabled,false);
  assert.equal(btn.dataset.statusDetail,"Waiting up to 30 min");
  await tick({can_start:false});
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.disabled,true);
  await tick({});
  applied={ok:true,restarted:false,armed:true,message:"Waiting."};
  await btn.click();
  assert.deepEqual(sent,[{}]);  // the press installs; it is not one more check
})().catch(e=>{console.error(e);process.exitCode=1});
"""


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_the_page_shows_the_waiting_update_and_its_button_installs_it():
    result = subprocess.run(["node", "-"], input=HARNESS.split("BLOCK", 1)[0] + _block() + PAGE,
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
