"""DeviceDiscoveryController status/targeting behaviour without GTK (#691)."""
from __future__ import annotations

import ast
import pathlib
import time
from types import SimpleNamespace

SRC = pathlib.Path(__file__).parents[1] / "src" / "cast_discovery.py"


def make(device="TV", renderers=None, watch=False, devices=None, cfg=None):
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    ran = []
    queries = []

    class FakeAsync:
        @staticmethod
        def run(work, done=None, failed=None, **_kw):
            ran.append((work, done, failed))

    fake_cast = SimpleNamespace(
        watch_status=lambda *a: watch,
        info=lambda d: queries.append(("cast", d)) or {"state": "PLAYING"},
        unique_discovered_host=lambda d, devs: devs.get(d),
    )
    fake_dlna = SimpleNamespace(info=lambda r: queries.append(("dlna", r.host)) or {"state": "PLAYING"},
                                Renderer=object)
    mutations = set()
    fake_trace = SimpleNamespace(receiver_mutation_after=lambda target, started:
                                 target in mutations)
    ns = {"castctl": fake_cast, "dlna": fake_dlna, "Async": FakeAsync,
          "command_trace": fake_trace, "time": time,
          "GLib": SimpleNamespace(idle_add=None)}
    exec(compile(ast.fix_missing_locations(ast.Module([cls], [])), str(SRC), "exec"), ns)  # noqa: S102
    log = []
    w = SimpleNamespace(
        cfg={"device": device, **(cfg or {})}, _dlna_by_key=renderers or {},
        devices=devices or {}, poll_busy=False, scan_busy=True, device_info={"x": 1},
        device_state="PLAYING", device_detail=SimpleNamespace(set_text=lambda t: log.append(("detail", t))),
        _set_device_badge=lambda *a: log.append(("badge", a)),
        toast=lambda m, error=False: log.append(("toast", m, error)),
        _refresh_controls=lambda: log.append("refresh"),
        _console=lambda m: log.append(("console", m)),
        _poll_done=lambda info: log.append(("done", info)),
        _poll_failed=lambda m: log.append(("failed", m)),
        _room_service=SimpleNamespace(
            observe_receiver_status=lambda target, info: log.append(("room-status", target, info))),
    )
    ctl = ns["DeviceDiscoveryController"](w)
    ctl._test_mutations = mutations
    for name in ("_device", "_dlna_renderer", "_poll_device", "_device_host",
                 "_volume_control_available", "_poll_failed", "_observe_room_status"):
        setattr(w, name, getattr(ctl, name))
    return ctl, w, log, ran, queries


def test_failed_scan_keeps_targets_and_says_so():
    ctl, w, log, *_ = make()
    ctl._scan_failed("no route")
    assert w.scan_busy is False
    assert ("badge", ("SCAN FAILED", "offline")) in log
    assert ("toast", "no route", True) in log
    assert any(e[0] == "detail" and "retained" in e[1] for e in log if isinstance(e, tuple))


def test_poll_failure_marks_offline_and_refreshes():
    ctl, w, log, *_ = make()
    w.poll_busy = True
    ctl._poll_failed("timeout")
    assert (w.poll_busy, w.device_info, w.device_state) == (False, None, "OFFLINE")
    assert ("badge", ("OFFLINE", "offline")) in log and "refresh" in log


def test_dlna_without_renderer_is_never_sent_to_catt():
    ctl, w, log, ran, queries = make(device="DLNA · Lounge")
    assert w._poll_device() is True
    assert ("done", None) in log and not ran and not queries


def test_late_status_for_old_receiver_is_dropped_not_applied():
    ctl, w, log, ran, _ = make(device="TV")
    w._poll_device()
    (work, done, failed), = ran
    w.cfg["device"] = "Other"
    ran.clear()
    done({"state": "PLAYING"})
    assert ("done", {"state": "PLAYING"}) not in log
    assert len(ran) == 1 and w.poll_busy is True  # re-polled for the new receiver


def test_status_for_current_receiver_is_applied():
    ctl, w, log, ran, _ = make(device="TV")
    w._poll_device()
    (_, done, _f), = ran
    done({"state": "IDLE"})
    assert ("done", {"state": "IDLE"}) in log


def test_inflight_status_after_stop_is_discarded_for_same_receiver():
    ctl, w, log, ran, _ = make(device="TV")
    ctl._poll_device()
    (_, done, _failed), = ran
    ctl._test_mutations.add("TV")
    done({"state": "PLAYING"})
    assert ("done", {"state": "PLAYING"}) not in log
    assert w.poll_busy is False


def test_selected_receiver_observations_feed_the_room_store():
    ctl, _w, log, *_ = make(device="TV")
    info = {"player_state": "PLAYING", "current_time": 4.0}
    ctl._observe_room_status(info)
    assert ("room-status", "TV", info) in log


def test_pushed_status_skips_polling():
    ctl, w, log, ran, _ = make(watch=True)
    assert w._poll_device() is True and not ran and not w.poll_busy


def test_volume_needs_rendering_control_on_dlna_only():
    cast = make(device="TV")[0]
    assert cast._volume_control_available() is True
    quiet = make(device="DLNA · A", renderers={"DLNA · A": SimpleNamespace(host="h")})[0]
    assert quiet._volume_control_available() is False
    loud = make(device="DLNA · A", renderers={
        "DLNA · A": SimpleNamespace(host="h", supports_rendering_control=True)})[0]
    assert loud._volume_control_available() is True


def test_device_host_resolution_order():
    ctl, w, *_ = make(renderers={"R": SimpleNamespace(host="10.0.0.5")},
                      cfg={"cast_targets": ["192.168.1.9"]}, devices={"Den": "10.0.0.7"})
    assert ctl._device_host("R") == "10.0.0.5"
    assert ctl._device_host("192.168.1.9") == "192.168.1.9"
    assert ctl._device_host("Den") == "10.0.0.7"
