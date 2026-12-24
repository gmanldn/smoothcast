"""Headless receiver discovery and selection: injected scan source, no LAN (#2007, #3239)."""
import threading
from types import SimpleNamespace

import pytest

import cast_contract
import headless_discovery as hd
import headless_owner
import headless_portal as hp
import portal_host_receivers as phr
from portal_errors import PortalRequestError

TV = cast_contract.Device("Living Room", "192.168.1.20", 8009, "Chromecast", "Google", "u-1")
KEY = "k" * 64


class FakePort:
    def __init__(self, address, load_ok=True):
        self.name, self.closed, self.load_ok = address, False, load_ok

    def load(self, media):
        return self.load_ok

    def pause(self): return True
    def resume(self): return True
    def stop(self): return True
    def seek(self, position): return True
    def set_volume(self, level): return True
    def close(self): self.closed = True

    def view(self):
        return {"host": self.name.rpartition(":")[0], "state": "UNKNOWN", "has_info": False,
                "active": False}


def sync_run(work, done, failed, domain=""):
    try:
        result = work()
    except Exception as exc:  # noqa: BLE001
        failed(str(exc))
        return
    done(result)


def make(devices=((TV,), ()), cfg=None, **kw):
    cfg = {"device": "", "device_uuid": ""} if cfg is None else cfg
    saved = []
    owner = headless_owner.HeadlessOwner()
    ports = []

    def factory(address):
        ports.append(FakePort(address))
        return ports[-1]

    d = hd.ReceiverDirectory(owner, cfg, lambda c: saved.append(dict(c)),
                             scan_source=lambda: (list(devices[0]), list(devices[1])),
                             port_factory=factory, run=sync_run, **kw)
    return d, owner, cfg, saved, ports


def test_scan_publishes_rows_and_dlna_is_selectable_by_its_catalogue_key():
    import dlna
    renderer = dlna.Renderer("Bedroom TV", "192.168.1.30", "", "", "")
    d, owner, cfg, saved, ports = make(devices=((TV,), (renderer,)))
    d.refresh()
    rows = d.rows()
    assert [r["kind"] for r in rows] == ["cast", "dlna"]
    assert rows[0]["selectable"] and rows[1]["selectable"]
    d.select(rows[1]["id"])
    assert [p.name for p in ports] == [renderer.key] and d.rows()[1]["selected"] is True


def test_select_switches_owner_and_persists_choice():
    d, owner, cfg, saved, ports = make()
    d.refresh()
    assert d.select("cast:192.168.1.20:8009") == {"selected": "Living Room"}
    assert owner.snapshot()["receiver"] == "192.168.1.20:8009"
    assert saved[-1]["device"] == "Living Room" and saved[-1]["device_uuid"] == "u-1"
    assert d.rows()[0]["selected"] is True
    other = cast_contract.Device("Den", "192.168.1.21", 8009, uuid="u-2")
    d._cast.append(other)
    d.select("cast:192.168.1.21:8009")
    assert ports[0].closed and not ports[1].closed


def test_unknown_receiver_is_404_and_switch_refused_while_casting():
    d, owner, *_ = make()
    d.refresh()
    with pytest.raises(PortalRequestError) as err:
        d.select("cast:1.2.3.4:8009")
    assert err.value.status == 404
    d.select("cast:192.168.1.20:8009")
    assert owner.handle("play", {"media": "/m/a.wav"})["accepted"]
    d._cast.append(cast_contract.Device("Den", "192.168.1.21", 8009))
    with pytest.raises(PortalRequestError) as err:
        d.select("cast:192.168.1.21:8009")
    assert err.value.status == 409
    assert owner.snapshot()["receiver"] == "192.168.1.20:8009"


def test_failed_scan_keeps_last_rows_and_never_raises():
    calls = []

    def source():
        calls.append(1)
        if len(calls) > 1:
            raise OSError("no network")
        return [TV], []

    d, *_ = make()
    d._source = source
    d.refresh()
    d.refresh()
    assert len(d.rows()) == 1 and d.scan_busy is False


def test_restore_by_uuid_after_scan_and_by_saved_ipv4_without_scan():
    d, owner, *_ = make(cfg={"device": "Renamed", "device_uuid": "u-1"})
    d.restore()
    assert owner.snapshot()["receiver"] == "192.168.1.20:8009"
    d, owner, *_ = make(devices=((), ()), cfg={"device": "192.168.1.40", "device_uuid": ""})
    d.restore()
    assert owner.snapshot()["receiver"] == "192.168.1.40:8009"
    d, owner, *_ = make(cfg={"device": "Nope", "device_uuid": ""})
    d.restore()
    assert not owner.has_receiver


def test_refresh_queues_one_scan_and_runs_off_thread(isolated_headless_runtime):
    gate, started, completed = threading.Event(), threading.Event(), threading.Event()
    seen = []
    caller = threading.get_ident()

    def source():
        started.set()
        gate.wait(5)
        seen.append(threading.get_ident())
        return [TV], []

    d, *_ = make()
    d._source, d._run = source, hd._background
    d._on_change = lambda: completed.set() if not d.scan_busy else None
    try:
        for _ in range(3):
            d.refresh()  # returns immediately while blocked
        assert started.wait(5) and d.scan_busy
        gate.set()
        assert completed.wait(15), (seen, isolated_headless_runtime.errors)
        assert len(seen) == 2 and all(tid != caller for tid in seen)
        assert not d.scan_busy and d.rows()[0]["name"] == "Living Room"
    finally:
        gate.set()
        d.close()


def test_env_source_is_hermetic_under_test_context(tmp_path):
    assert hd.scan_source_from_env({"SMOOTHCAST_TEST_CONTEXT": "1"})() == ([], [])
    fixture = tmp_path / "f.json"
    fixture.write_text('{"cast":[{"name":"TV","host":"127.0.0.1","port":9}]}')
    cast, dlna_rows = hd.scan_source_from_env(
        {"SMOOTHCAST_TEST_CONTEXT": "1", "SMOOTHCAST_DISCOVERY_FIXTURE": str(fixture)})()
    assert cast[0].port == 9 and dlna_rows == []


def host(**kw):
    return hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={"device": "", "device_uuid": ""},
                                 save=lambda c: None, **kw)


def test_status_publishes_receivers_and_host_ops_select_through_apply(isolated_headless_runtime):
    h = host(scan_source=lambda: ([TV], []), port_factory=lambda a: FakePort(a))
    h._portal = SimpleNamespace(server=SimpleNamespace(session_key_has_capability=lambda k, cap: k == KEY, session_key_active=lambda k: True))
    assert h.status()["receivers"] == []
    out = h._portal_handle("host_receivers", {"op": "scan", "_portal_auth_key": KEY})
    assert out == {"scanning": True}
    for _ in range(750):
        if h.status()["receivers"]:
            break
        threading.Event().wait(0.02)
    assert h.status()["receivers"], isolated_headless_runtime.errors
    assert h.status()["receivers"][0]["name"] == "Living Room"
    h._portal_handle("host_receivers", {"op": "select", "id": "cast:192.168.1.20:8009",
                                        "_portal_auth_key": KEY})
    assert h.status()["receiver"] == "Living Room"
    assert h.owner.snapshot()["receiver"] == "192.168.1.20:8009"
    with pytest.raises(PortalRequestError) as err:
        h._portal_handle("host_receivers", {"op": "select", "id": "x", "_portal_auth_key": "g" * 64})
    assert err.value.status == 403


def test_add_receiver_by_ip_switches_the_owner_and_refuses_during_a_cast(monkeypatch):
    import config_persistence
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    h = host(port_factory=lambda a: FakePort(a))
    h._portal = SimpleNamespace(server=SimpleNamespace(session_key_has_capability=lambda k, cap: k == KEY, session_key_active=lambda k: True))
    h._portal_handle("host_receivers", {"op": "add", "address": "192.168.1.40", "_portal_auth_key": KEY})
    assert h.status()["receiver"] == "192.168.1.40:8009"
    h.owner.handle("play", {"media": "/m/a.wav"})
    with pytest.raises(PortalRequestError) as err:
        h._portal_handle("host_receivers", {"op": "add", "address": "192.168.1.41", "_portal_auth_key": KEY})
    assert err.value.status == 409


def test_gtk_window_without_directory_rejects_list(monkeypatch):
    w = SimpleNamespace(_portal=SimpleNamespace(server=SimpleNamespace(session_key_has_capability=lambda k, cap: True)))
    with pytest.raises(PortalRequestError) as err:
        phr.apply(w, {"op": "list", "_portal_auth_key": KEY})
    assert err.value.status == 400


def test_discovered_returns_raw_rows_as_copies():
    import dlna
    renderer = dlna.Renderer("Bedroom TV", "192.168.1.30", "", "", "")
    d, *_ = make(devices=((TV,), (renderer,)))
    assert d.discovered() == ([], [])
    d.refresh()
    cast, dlna_rows = d.discovered()
    assert cast == [TV] and dlna_rows == [renderer]
    cast.clear()
    assert d.discovered()[0] == [TV]


def test_every_host_receivers_op_is_handled_under_the_daemon(monkeypatch):
    """add, scan, check, check_film and clear_activity used to answer 400 Unsupported action."""
    import config_persistence
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    h = host(port_factory=lambda a: FakePort(a))
    server = SimpleNamespace(session_key_has_capability=lambda k, cap: k == KEY, session_key_active=lambda k: True,
                             activity_feed=None)
    h._portal = SimpleNamespace(server=server)

    def op(name, **fields):
        return h._portal_handle("host_receivers", {"op": name, "_portal_auth_key": KEY, **fields})

    assert op("scan") == {"scanning": True}
    assert op("add", address="192.168.1.40") == {"added": "192.168.1.40"}
    assert op("check") == {"check_host": "192.168.1.40"}
    assert op("clear_activity") == {"cleared": True}
    with pytest.raises(PortalRequestError) as err:
        op("check_film")
    assert err.value.status == 400 and "film" in str(err.value)
    with pytest.raises(PortalRequestError) as err:
        op("bogus")
    assert err.value.status == 400


def test_receiver_switch_reserves_owner_until_previous_port_is_retired():
    d, owner, cfg, saved, ports = make()
    d.refresh()
    d.select("cast:192.168.1.20:8009")
    d._cast.append(cast_contract.Device("Den", "192.168.1.21", 8009))
    seen = []

    def retire():
        seen.append(owner.handle("play", {"media": "a"}))
        seen.append(owner.attach(FakePort("unexpected:8009")))
        ports[0].closed = True

    ports[0].close = retire
    d.select("cast:192.168.1.21:8009")
    assert seen == [{"accepted": False, "reason": "no_receiver_owner", "command": "play"}, False]
    assert ports[0].closed
    assert owner.snapshot()["receiver"] == "192.168.1.21:8009"
    assert cfg["device"] == saved[-1]["device"] == "Den"


def test_pending_load_refuses_receiver_switch_without_persisting():
    d, owner, cfg, saved, ports = make()
    d.refresh()
    d.select("cast:192.168.1.20:8009")
    d._cast.append(cast_contract.Device("Den", "192.168.1.21", 8009))
    work = []
    owner._spawn = work.append
    owner.handle("play", {"media": "a"})
    with pytest.raises(PortalRequestError) as err:
        d.select("cast:192.168.1.21:8009")
    assert err.value.status == 409
    assert owner.snapshot()["receiver"] == "192.168.1.20:8009"
    assert cfg["device"] == "Living Room" and len(saved) == 1
    assert not ports[0].closed and ports[1].closed and len(work) == 1
    work.pop()()


def test_detach_during_receiver_cleanup_cancels_replacement():
    d, owner, cfg, saved, ports = make()
    d.refresh()
    d.select("cast:192.168.1.20:8009")
    d._cast.append(cast_contract.Device("Den", "192.168.1.21", 8009))
    ports[0].close = owner.detach
    with pytest.raises(PortalRequestError) as err:
        d.select("cast:192.168.1.21:8009")
    assert err.value.status == 409
    assert not owner.has_receiver
    assert cfg["device"] == "Living Room" and len(saved) == 1
    assert ports[1].closed


@pytest.mark.parametrize("manual", [True, False])
def test_rejected_restore_retires_only_candidate_without_stop(monkeypatch, manual):
    cfg = {"device": "192.168.1.40" if manual else "Living Room",
           "device_uuid": "" if manual else "u-1"}
    d, owner, _, saved, ports = make(devices=((), ()) if manual else ((TV,), ()), cfg=cfg)
    winner = FakePort("192.168.1.99:8009")
    real_attach = owner.attach
    retired = []

    def lose_race(candidate):
        assert real_attach(winner)
        return False

    factory = d._port_factory

    def make_candidate(address):
        candidate = factory(address)
        candidate.close_idle = lambda: retired.append(candidate.name)
        candidate.close = lambda: pytest.fail("rejected candidate must not send STOP")
        return candidate

    monkeypatch.setattr(owner, "attach", lose_race)
    d._port_factory = make_candidate
    d.restore()
    assert retired == [ports[0].name]
    assert owner.snapshot()["receiver"] == winner.name
    assert not winner.closed and not saved


def test_saved_dlna_receiver_is_rebound_by_name_after_a_scan():
    import dlna
    renderer = dlna.Renderer("Bedroom TV", "192.168.1.30", "", "", "")
    d, owner, cfg, saved, ports = make(devices=((), (renderer,)),
                                       cfg={"device": "Bedroom TV", "device_uuid": ""})
    d.refresh()
    assert [p.name for p in ports] == [renderer.key] and owner.has_receiver


def test_attached_receiver_does_not_skip_initial_catalogue():
    d, owner, *_ = make()
    owner.attach(FakePort("192.168.1.99:8009"))
    d.restore()
    assert d.rows()[0]["name"] == "Living Room"
    assert owner.snapshot()["receiver"] == "192.168.1.99:8009"


def test_automatic_refresh_adds_late_targets_and_ages_out_empty_scans():
    now = [1000.0]
    scans = [([], []), ([TV], []), ([], []), ([], [])]
    d, *_ = make(clock=lambda: now[0])
    d._source = lambda: scans.pop(0)
    d.restore()
    assert d.rows() == []
    d.refresh_if_stale()
    assert len(scans) == 3
    now[0] += hd.STALE_AFTER
    d.refresh_if_stale()
    assert d.rows()[0]["name"] == "Living Room"
    now[0] += hd.STALE_AFTER
    d.refresh_if_stale()
    assert d.rows()[0]["name"] == "Living Room"
    now[0] += hd.EMPTY_GRACE
    d.refresh_if_stale()
    assert d.rows() == []
    d.close()
    d.refresh()
    assert scans == []


def test_periodic_worker_recovers_late_receiver_and_cancels(monkeypatch):
    import task_runtime
    now = [1000.0]
    callbacks = []
    scans = [([], []), ([TV], [])]
    d, *_ = make(clock=lambda: now[0])
    d._source = lambda: scans.pop(0)

    class Scope:
        cancelled = False
        ticks = 0

        def cancel(self):
            self.cancelled = True

        def wait(self, seconds):
            self.ticks += 1
            now[0] += hd.STALE_AFTER
            return self.cancelled or self.ticks > 1

    runtime = SimpleNamespace(scope=Scope,
                              spawn_daemon=lambda name, scope, fn: callbacks.append((scope, fn)) or object())
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    d.restore()
    d.start_periodic()
    d.start_periodic()
    assert len(callbacks) == 1
    scope, tick = callbacks[0]
    tick(scope)
    assert d.rows()[0]["name"] == "Living Room"
    d.close()
    assert scope.cancelled


def test_automatic_refresh_never_queues_while_busy():
    d, *_ = make()
    d.scan_busy = True
    d.refresh_if_stale()
    assert not d._scan_again
    d.refresh()
    assert d._scan_again


def test_default_source_uses_active_cast_backend_not_private_passive_probe(monkeypatch):
    import castctl
    import dlna
    import device_discovery_core

    monkeypatch.setattr(castctl, "scan", lambda timeout: [TV])
    monkeypatch.setattr(castctl, "_passive_cast_scan",
                        lambda *_: pytest.fail("bypassed configured Cast backend"))
    monkeypatch.setattr(dlna, "discover", lambda: [])
    monkeypatch.setattr(device_discovery_core, "scan_receivers",
                        lambda cast_scan, dlna_scan, runtime: (cast_scan(), dlna_scan()))
    assert hd.default_scan_source()() == ([TV], [])


def test_malformed_scan_releases_reservation_and_preserves_targets():
    d, *_ = make()
    d.refresh()
    assert d.rows()[0]["name"] == "Living Room"
    for bad in (([TV], [object()]), (None,), [object()], None):
        d._source = lambda bad=bad: bad
        d.refresh()
        assert not d.scan_busy
        assert d.rows()[0]["name"] == "Living Room"
    replacement = cast_contract.Device("New TV", "192.168.1.21", 8009)
    d._source = lambda: ([replacement], [])
    d.refresh()
    assert not d.scan_busy
    assert d.rows()[0]["name"] == "New TV"


def test_invalid_scan_still_services_one_queued_refresh():
    d, *_ = make()
    jobs = []
    d._run = lambda work, done, failed, domain: jobs.append(done)
    d.refresh()
    d.refresh()
    assert len(jobs) == 1
    jobs[0](([object()], []))
    assert len(jobs) == 2 and d.scan_busy
    jobs[1](([TV], []))
    assert not d.scan_busy and d.rows()[0]["name"] == "Living Room"


def test_saved_manual_targets_survive_empty_discovery_without_advertising():
    cfg = {"device": "192.168.1.40", "device_uuid": "",
           "cast_targets": ["192.168.1.40", "192.168.1.41", "127.0.0.1", "169.254.1.2",
                            "8.8.8.8", "224.0.0.1", "192.168.1.41"]}
    d, owner, *_ = make(devices=((), ()), cfg=cfg)
    d.restore()
    assert [row["id"] for row in d.rows()] == ["cast:192.168.1.40:8009", "cast:192.168.1.41:8009"]
    assert d.rows()[0]["selected"] and "not confirmed" in d.rows()[0]["note"]
    assert d.discovered() == ([], [])
    assert d.select("cast:192.168.1.41:8009") == {"selected": "192.168.1.41"}
    assert owner.snapshot()["receiver"] == "192.168.1.41:8009"
    with pytest.raises(PortalRequestError) as err:
        d.select("cast:192.168.1.42:8009")
    assert err.value.status == 404


def test_discovered_receiver_supersedes_manual_row_without_duplicate():
    d, *_ = make(cfg={"device": "", "device_uuid": "",
                      "cast_targets": ["192.168.1.20"]})
    d.refresh()
    assert len(d.rows()) == 1
    assert d.rows()[0]["name"] == "Living Room" and "note" not in d.rows()[0]


def test_saved_uuid_never_falls_back_to_different_same_named_receiver():
    d, owner, *_ = make(cfg={"device": "Living Room", "device_uuid": "missing"})
    d.restore()
    assert not owner.has_receiver
    renamed = cast_contract.Device("Renamed", "192.168.1.21", 8009, uuid="missing")
    d._source = lambda: ([TV, renamed], [])
    d.refresh()
    assert owner.snapshot()["receiver"] == "192.168.1.21:8009"


def test_saved_device_address_is_a_manual_row_only_without_a_bound_uuid():
    d, *_ = make(devices=((), ()), cfg={"device": "192.168.1.50", "device_uuid": ""})
    d.restore()
    assert [row["id"] for row in d.rows()] == ["cast:192.168.1.50:8009"]
    bound, *_ = make(devices=((), ()), cfg={"device": "192.168.1.50", "device_uuid": "u-9"})
    bound.restore()
    assert bound.rows() == []


def test_manual_selection_persists_address_with_no_uuid():
    cfg = {"device": "", "device_uuid": "stale-uuid", "cast_targets": ["192.168.1.40"]}
    d, owner, cfg, saved, _ports = make(devices=((), ()), cfg=cfg)
    assert d.select("cast:192.168.1.40:8009") == {"selected": "192.168.1.40"}
    assert saved[-1]["device"] == "192.168.1.40" and saved[-1]["device_uuid"] == ""
    assert owner.snapshot()["receiver"] == "192.168.1.40:8009"


def test_empty_scans_never_extend_the_grace_for_a_missing_receiver():
    now = [1000.0]
    scans = [([TV], []), ([], []), ([], []), ([], [])]
    d, *_ = make(clock=lambda: now[0])
    d._source = lambda: scans.pop(0)
    d.refresh()
    assert d.rows()[0]["name"] == "Living Room"
    for _ in range(2):
        now[0] += hd.STALE_AFTER
        d.refresh_if_stale()
        assert d.rows()[0]["name"] == "Living Room"
    now[0] += hd.STALE_AFTER  # EMPTY_GRACE after the last sighting
    d.refresh_if_stale()
    assert d.rows() == []


def test_failed_protocol_scans_are_not_evidence_for_or_against_a_receiver():
    now = [1000.0]
    scans = [([TV], []), (None, []), (None, []), (None, []), (None, []), ([], [])]
    d, *_ = make(clock=lambda: now[0])
    d._source = lambda: scans.pop(0)
    d.refresh()
    for _ in range(4):
        now[0] += hd.STALE_AFTER
        d.refresh_if_stale()
        assert d.rows()[0]["name"] == "Living Room"  # outage keeps the last rows
    now[0] += hd.STALE_AFTER
    d.refresh_if_stale()  # first real empty answer, long after the last sighting
    assert d.rows() == []


@pytest.mark.parametrize("late", ["success", "failure"])
def test_old_scan_callback_cannot_release_or_replace_new_reservation(late):
    d, *_ = make()
    jobs = []
    d._run = lambda work, done, failed, domain: jobs.append((done, failed))
    d.refresh()
    d.refresh()
    assert len(jobs) == 1
    jobs[0][0](([TV], []))
    assert len(jobs) == 2 and d.scan_busy
    newer = cast_contract.Device("New TV", "192.168.1.21", 8009)
    if late == "success":
        jobs[0][0](([newer], []))
    else:
        jobs[0][1]("late failure")
    assert d.scan_busy and len(jobs) == 2
    assert d.rows()[0]["name"] == "Living Room"
    jobs[1][0](([newer], []))
    jobs[0][0](([TV], []))
    assert not d.scan_busy and d.rows()[0]["name"] == "New TV"


def test_dispatch_exception_after_callback_cannot_complete_next_scan():
    d, *_ = make()
    jobs = []

    def dispatch(work, done, failed, domain):
        jobs.append((done, failed))
        if len(jobs) == 1:
            d.refresh()
            done(([TV], []))
            raise RuntimeError("dispatch raised after delivery")

    d._run = dispatch
    d.refresh()
    assert len(jobs) == 2 and d.scan_busy
    jobs[1][0](([TV], []))
    assert not d.scan_busy


@pytest.mark.parametrize("late", ["success", "failure"])
def test_close_invalidates_pending_discovery_and_queued_refresh(late):
    d, *_ = make()
    jobs = []
    published = []
    d._on_change = lambda: published.append(True)
    d._run = lambda work, done, failed, domain: jobs.append((done, failed))
    d.refresh()
    d.refresh()
    d.close()
    assert not d.scan_busy
    if late == "success":
        jobs[0][0](([TV], []))
    else:
        jobs[0][1]("late failure")
    d.refresh()
    assert len(jobs) == 1 and d.rows() == [] and not published


@pytest.mark.parametrize("manual", [True, False])
@pytest.mark.parametrize("invalidate", ["close", "identity"])
def test_restore_rechecks_saved_identity_and_lifetime_after_port_creation(manual, invalidate):
    cfg = {"device": "192.168.1.40" if manual else "Living Room",
           "device_uuid": "" if manual else "u-1"}
    d, owner, _, saved, ports = make(devices=((), ()) if manual else ((TV,), ()), cfg=cfg)
    factory = d._port_factory
    retired = []

    def make_candidate(address):
        candidate = factory(address)
        candidate.close_idle = lambda: retired.append(candidate.name)
        candidate.close = lambda: pytest.fail("unattached candidate must not send STOP")
        if invalidate == "close":
            d.close()
        else:
            cfg.update(device="Different receiver", device_uuid="u-other")
        return candidate

    d._port_factory = make_candidate
    d.restore()
    assert len(ports) == 1
    assert retired == [ports[0].name]
    assert not owner.has_receiver and not saved


def test_restore_after_directory_close_does_not_construct_manual_receiver():
    d, owner, _, saved, ports = make(
        devices=((), ()), cfg={"device": "192.168.1.40", "device_uuid": ""})
    d.close()
    d.restore()
    assert not ports and not owner.has_receiver and not saved


def test_default_view_offers_one_same_named_replacement_without_binding_it():
    d, owner, cfg, saved, _ = make(cfg={"device": "Living Room", "device_uuid": "old-chromecast"})
    d.restore()
    view = d.view()["receiver_default"]
    assert view["state"] == "missing" and view["name"] == "Living Room"
    assert view["candidate"]["id"] == f"cast:{TV.host}:{TV.port}"
    assert not owner.has_receiver and cfg["device_uuid"] == "old-chromecast"
    d.select(view["candidate"]["id"])
    assert d.view()["receiver_default"]["state"] == "bound"
    assert cfg["device_uuid"] == TV.uuid


def test_default_view_has_no_candidate_when_ambiguous_or_unset():
    twin = cast_contract.Device("Living Room", "192.168.1.99", 8009, "Google TV Streamer", "Google", "u-9")
    d, owner, *_ = make(devices=((TV, twin), ()), cfg={"device": "Living Room", "device_uuid": "old"})
    d.restore()
    assert d.view()["receiver_default"] == {"state": "missing", "name": "Living Room", "candidate": None}
    d, *_ = make(cfg={"device": "", "device_uuid": ""})
    assert d.view()["receiver_default"] == {"state": "none", "name": ""}


def test_renamed_receiver_shows_and_saves_its_new_friendly_name_after_a_scan():
    d, owner, cfg, saved, _ = make(cfg={"device": "Living Room TV", "device_uuid": TV.uuid})
    d.refresh()
    assert owner.has_receiver
    assert d.view()["receiver_default"] == {"state": "bound", "name": TV.name}
    assert cfg["device"] == TV.name and cfg["device_uuid"] == TV.uuid
