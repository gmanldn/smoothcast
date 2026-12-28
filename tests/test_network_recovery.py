"""LAN migration is exercised with fake interfaces and an idle-shutdown fence."""
from types import SimpleNamespace
from threading import Event

import daemon_launch
import network_recovery as recovery
import portal_update_runner


OLD = "192.168.0.200"
NEW = "192.168.1.209"


def monitor(*snapshots):
    states = iter(snapshots)
    return recovery.MigrationMonitor(lambda: next(states))


def test_subnet_migration_requires_three_stable_samples():
    m = monitor(*[({NEW}, NEW)] * 3)
    assert m.observe(OLD) is None
    assert m.observe(OLD) is None
    assert m.observe(OLD) == NEW


def test_no_restart_on_network_loss_or_live_multihomed_binding():
    m = monitor(None, (set(), None), ({OLD, NEW}, NEW), ({OLD}, OLD))
    assert all(m.observe(OLD) is None for _ in range(4))


def test_flapping_candidate_resets_debounce():
    other = "10.0.0.7"
    m = monitor(({NEW}, NEW), ({NEW}, NEW), ({other}, other),
                ({NEW}, NEW), ({NEW}, NEW), ({NEW}, NEW))
    assert all(m.observe(OLD) is None for _ in range(5))
    assert m.observe(OLD) == NEW


def test_loopback_start_recovers_when_lan_arrives():
    m = monitor(*[({"127.0.0.1", NEW}, NEW)] * 3)
    assert m.observe("127.0.0.1") is None
    assert m.observe("127.0.0.1") is None
    assert m.observe("127.0.0.1") == NEW


def test_failed_enumeration_resets_stability():
    m = monitor(({NEW}, NEW), ({NEW}, NEW), None, ({NEW}, NEW))
    assert all(m.observe(OLD) is None for _ in range(4))


def test_launch_marks_only_automatic_managed_binding():
    managed = {"SMOOTHCAST_PNODE_STAGE_OWNER": "1"}
    auto = daemon_launch.launch_environment(managed, cfg={}, pick_ip=lambda: NEW)
    assert auto["SMOOTHCAST_AUTO_LAN_RECOVERY"] == "1"
    assert auto["SMOOTHCAST_PORTAL_BIND"] == NEW
    pinned = daemon_launch.launch_environment(
        {**managed, "SMOOTHCAST_PORTAL_BIND": OLD}, cfg={}, pick_ip=lambda: NEW)
    assert pinned["SMOOTHCAST_AUTO_LAN_RECOVERY"] == "0"
    assert pinned["SMOOTHCAST_PORTAL_BIND"] == OLD
    assert "SMOOTHCAST_AUTO_LAN_RECOVERY" not in daemon_launch.launch_environment(
        {}, cfg={}, pick_ip=lambda: NEW)


def test_test_context_disables_recovery(monkeypatch):
    monkeypatch.setattr(recovery.sys, "platform", "linux")
    env = {"SMOOTHCAST_PNODE_STAGE_OWNER": "1", "SMOOTHCAST_AUTO_LAN_RECOVERY": "1"}
    assert recovery.enabled(env)
    assert not recovery.enabled({**env, "SMOOTHCAST_TEST_CONTEXT": "1"})
    assert not recovery.enabled({**env, "SMOOTHCAST_AUTO_LAN_RECOVERY": "0"})
    assert not recovery.enabled({"SMOOTHCAST_AUTO_LAN_RECOVERY": "1"})


def test_recovery_waits_for_playback_external_cast_transfers_and_reservation(monkeypatch):
    flags = dict(play=True, external=True, transfer=True, reserve=False)
    reservations = []
    owner = SimpleNamespace(
        update_busy=lambda: flags["play"],
        external=SimpleNamespace(active=lambda: flags["external"]),
        reserve_idle_update_shutdown=lambda: reservations.append(1) or flags["reserve"])
    hosted = SimpleNamespace(server=SimpleNamespace(server_address=(OLD, 666)))
    monkeypatch.setattr(portal_update_runner, "room_transfers_active",
                        lambda _server: flags["transfer"])
    m = recovery.MigrationMonitor(lambda: ({NEW}, NEW))
    stop = Event()
    def check():
        return recovery.recover_if_idle(m, hosted, owner, stop)

    assert not check()
    assert not check()
    assert not check()
    flags["play"] = False
    assert not check()
    flags["external"] = False
    assert not check()
    assert not reservations
    flags["transfer"] = False
    assert not check()
    assert reservations == [1]
    flags["reserve"] = True
    assert check()
    assert stop.is_set()
    assert not check()
    assert reservations == [1, 1]
