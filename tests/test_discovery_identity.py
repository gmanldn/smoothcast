"""Receiver UUID/name reconciliation contracts (P0 SC-008).

Runs real scan/selection handlers through GTK-free fakes. No mDNS traffic,
Chromecast commands or desktop windows.
"""
from __future__ import annotations

from pathlib import Path
import sys
from threading import Event, Thread
import textwrap
from types import SimpleNamespace
from unittest import mock
from concurrent.futures import Future, ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from gui_source import main_window_methods, requires_gui_modules
import castctl
import cast_targets
import dlna
import errors
from settings import TargetSettings
from async_jobs import UserFacingError


def device(name, uuid, host="192.168.1.40"):
    return castctl.Device(name=name, host=host, uuid=uuid)


class Model:
    def __init__(self, names):
        self.names = names

    def get_string(self, index):
        return self.names[index]

    def get_n_items(self):
        return len(self.names)


class Dropdown:
    def __init__(self):
        self.model = Model([])
        self.selected = 0

    def set_model(self, model):
        self.model = model

    def get_model(self):
        return self.model

    def set_selected(self, selected):
        self.selected = selected

    def get_selected(self):
        return self.selected


class Entry:
    def __init__(self, text):
        self.text = text

    def get_text(self):
        return self.text

    def set_text(self, value):
        self.text = value


def window(name="Old TV", uuid="uuid-a"):
    methods = main_window_methods()
    queued = {}

    def capture_work(work, **kwargs):
        queued.update(work=work, **kwargs)

    source = "class Discovery:\n" + "\n\n".join(
        textwrap.indent(textwrap.dedent(methods[method]), "    ")
        for method in ("scan_devices", "_scan_done", "_scan_failed", "_on_device_selected",
                       "_add_cast_target", "_device_host")
    )
    saved = []

    class Scope:
        def cancel(self):
            pass

    class Runtime:
        def scope(self, **_kwargs):
            return Scope()

        def submit(self, _kind, scope, work):
            future = Future()

            def run():
                if future.set_running_or_notify_cancel():
                    try:
                        future.set_result(work(scope))
                    except BaseException as exc:
                        future.set_exception(exc)

            Thread(target=run, daemon=True).start()
            return future

    namespace = {
        "Gtk": SimpleNamespace(
            StringList=SimpleNamespace(new=lambda names: Model(list(names))),
            INVALID_LIST_POSITION=2 ** 32 - 1,
        ),
        "GLib": SimpleNamespace(source_remove=lambda _: None),
        "owner_loop": SimpleNamespace(source_remove=lambda _: None, idle_add=lambda fn, *a: fn(*a)),
        "castctl": castctl,
        "cast_targets": cast_targets,
        "dlna": dlna,
        "errors": errors,
        "TargetSettings": TargetSettings,
        "UserFacingError": UserFacingError,
        "Async": SimpleNamespace(run=capture_work),
        "task_runtime": SimpleNamespace(shared=Runtime),
        "ThreadPoolExecutor": ThreadPoolExecutor,
        "save_config": lambda cfg: saved.append(dict(cfg)),
    }
    exec(compile(source, "<discovery>", "exec"), namespace)

    class FakeWindow(namespace["Discovery"]):
        def __init__(self):
            self.cfg = {"device": name, "device_uuid": uuid, "cast_targets": []}
            self.devices = []
            self.dlna_devices = []
            self._dlna_by_key = {}
            self.device_dropdown = Dropdown()
            self.device_detail = mock.Mock()
            self.title_widget = mock.Mock()
            self.cast_ip_entry = Entry("192.168.1.100")
            self._volume_job = None
            self._volume_target = None
            self._syncing = False
            self.session = None
            self.device_state = "IDLE"
            self.busy = False
            self._cast_starting = False
            self.external = False
            self.toasts = []
            self.polls = 0
            self.badges = []
            self.scan_busy = False
            self._scan_again = False
            self._closing = False
            self.queued_work = queued

        def toast(self, message, *, error=False):
            self.toasts.append(message)

        def _poll_device(self):
            self.polls += 1

        def _dlna_renderer(self, device=None):
            return None

        def _device(self):
            return self.cfg["device"]

        def _set_device_badge(self, name, kind=None):
            self.badges.append(name)

    return FakeWindow(), saved


@requires_gui_modules("cast_discovery.py")
def test_discovery_starts_both_protocols_before_waiting_and_keeps_partial_success():
    w, _ = window()
    old_cast = device("Old TV", "uuid-a")
    old_dlna = SimpleNamespace(key="DLNA · Old Renderer", model="Old", host="192.168.1.10")
    new_dlna = SimpleNamespace(key="DLNA · New Renderer", model="New", host="192.168.1.11")
    w.devices = [old_cast]
    w.dlna_devices = [old_dlna]
    both_entered = Event()
    release = Event()
    entered = set()

    def scanner(name, result=None, failure=None):
        def run():
            entered.add(name)
            if len(entered) == 2:
                both_entered.set()
            assert release.wait(2), "discovery scanners were not released"
            if failure is not None:
                raise failure
            return result
        return run

    with mock.patch.object(castctl, "scan", side_effect=scanner(
            "cast", failure=RuntimeError("Cast unavailable"))), \
            mock.patch.object(dlna, "discover", side_effect=scanner("dlna", [new_dlna])):
        w.scan_devices()
        assert w.scan_busy
        with ThreadPoolExecutor(max_workers=1) as worker:
            result_future = worker.submit(w.queued_work["work"])
            assert both_entered.wait(1), "the second protocol did not start before the first completed"
            release.set()
            cast_result, dlna_result = result_future.result(timeout=2)

    assert cast_result is None
    assert dlna_result == [new_dlna]
    w._scan_done((cast_result, dlna_result))
    assert w.devices == [old_cast]
    assert w.dlna_devices == [new_dlna]


def test_unique_uuid_resolves_only_one_physical_receiver():
    one = device("Living Room", "id-a")
    assert castctl.uniquely_named_device("id-a", [one]) is one
    assert castctl.uniquely_named_device("", [one]) is None
    assert castctl.uniquely_named_device("id-missing", [one]) is None
    assert castctl.uniquely_named_device("id-a", [one, device("Bedroom", "id-a")]) is None
    assert castctl.uniquely_named_device("id-a", [one, device("Living Room", "id-b")]) is None


@requires_gui_modules("cast_discovery.py")
def test_idle_scan_recovers_renamed_device_and_persists_user_selection():
    w, saves = window()
    w._volume_job = 41  # pending write for previous receiver
    w._volume_target = "Old TV"
    w._scan_done([device("New TV", "uuid-a")])
    assert w.cfg["device"] == "New TV"
    assert w.cfg["device_uuid"] == "uuid-a"
    assert w.device_dropdown.get_model().names == ["New TV"]
    assert w.device_dropdown.get_selected() == 0
    assert len(saves) == 1
    assert w._volume_job is None and w._volume_target is None
    assert w.polls == 1  # status is queried on the new target
    assert "Reconnected renamed Cast receiver" in w.toasts[0]


@requires_gui_modules("cast_discovery.py")
def test_identical_scans_preserve_dropdown_model_and_refresh_status():
    w, _ = window()
    snapshot = [device("Old TV", "uuid-a"), device("Bedroom", "uuid-b")]
    with mock.patch.object(w.device_dropdown, "set_model",
                           wraps=w.device_dropdown.set_model) as install:
        w._scan_done(snapshot)
        original = w.device_dropdown.get_model()
        with mock.patch.object(w.device_dropdown, "set_selected",
                               wraps=w.device_dropdown.set_selected) as select:
            w._scan_done(snapshot)
            w._scan_done(snapshot)
            assert select.call_count == 0
        assert install.call_count == 1
        assert w.device_dropdown.get_model() is original
        assert w.badges.count("FOUND ON LAN") == 3
        w._scan_done([device("New TV", "uuid-a"), snapshot[1]])
        assert install.call_count == 2
        assert w.cfg["device_uuid"] == "uuid-a"
        assert w.device_dropdown.get_model().get_string(
            w.device_dropdown.get_selected()) == "New TV"


@requires_gui_modules("cast_discovery.py")
def test_same_names_with_changed_selection_reuses_dropdown_model():
    w, _ = window()
    snapshot = [device("Old TV", "uuid-a"), device("Bedroom", "uuid-b")]
    w._scan_done(snapshot)
    original = w.device_dropdown.get_model()
    w.cfg.update(device="Bedroom", device_uuid="uuid-b")
    w._scan_done(snapshot)
    assert w.device_dropdown.get_model() is original
    assert original.get_string(w.device_dropdown.get_selected()) == "Bedroom"


@requires_gui_modules("cast_discovery.py")
def test_reused_name_migrates_only_to_saved_uuid_not_the_impostor():
    w, saves = window(name="Living Room", uuid="uuid-a")
    w._scan_done([
        device("Living Room", "uuid-b", "192.168.1.41"),
        device("Kitchen", "uuid-a", "192.168.1.42"),
    ])
    assert w.cfg["device"] == "Kitchen"
    assert len(saves) == 1


@requires_gui_modules("cast_discovery.py")
def test_ambiguous_or_missing_uuid_never_silently_retargets():
    """INV-001: Ambiguous or missing UUID never retargets a selected receiver."""
    for found in (
        [],
        [device("New TV", "")],
        [device("New TV", "uuid-a"), device("New TV", "uuid-b")],
        [device("New TV", "uuid-a"), device("Other TV", "uuid-a")],
    ):
        w, saves = window()
        w._scan_done(found)
        assert w.cfg["device"] == "Old TV"
        assert saves == []


@requires_gui_modules("cast_discovery.py")
def test_busy_or_owned_receiver_never_retargets_from_late_scan():
    for field in ("session", "busy", "_cast_starting", "external"):
        w, saves = window()
        setattr(w, field, object() if field == "session" else True)
        w._scan_done([device("Renamed TV", "uuid-a")])
        assert w.cfg["device"] == "Old TV"
        assert saves == []


@requires_gui_modules("cast_discovery.py")
def test_old_config_learns_uuid_only_from_unique_current_name():
    w, saves = window(name="Living Room", uuid="")
    w._scan_done([device("Living Room", "uuid-a")])
    assert w.cfg["device_uuid"] == "uuid-a"
    assert len(saves) == 1
    ambiguous, changes = window(name="Living Room", uuid="")
    ambiguous._scan_done([device("Living Room", "uuid-a"),
                          device("Living Room", "uuid-b")])
    assert ambiguous.cfg["device_uuid"] == ""
    assert not changes


@requires_gui_modules("cast_discovery.py")
def test_explicit_selection_updates_uuid_and_manual_target_clears_it():
    w, saves = window(name="Old TV", uuid="uuid-a")
    w._scan_done([device("Old TV", "uuid-a"), device("Bedroom", "uuid-b")])
    w.device_dropdown.set_selected(1)
    w._on_device_selected(w.device_dropdown, None)
    assert w.cfg["device"] == "Bedroom"
    assert w.cfg["device_uuid"] == "uuid-b"
    assert saves[-1]["device_uuid"] == "uuid-b"
    w._add_cast_target()
    assert w.cfg["device"] == "192.168.1.100"
    assert w.cfg["device_uuid"] == ""
    assert saves[-1]["device_uuid"] == ""


@requires_gui_modules("cast_discovery.py")
def test_discovered_host_requires_one_current_name_match():
    w, _ = window(name="Living Room", uuid="")
    w.devices = [device("Living Room", "uuid-a", "192.168.1.41")]
    assert w._device_host("Living Room") == "192.168.1.41"

    # An incomplete mDNS refresh must not fall back to a cached address.
    w.devices = [device("Living Room", "uuid-a", "")]
    assert w._device_host("Living Room") is None

    # Duplicate friendly names are indistinguishable in the name-based UI.
    w.devices = [
        device("Living Room", "uuid-a", "192.168.1.41"),
        device("Living Room", "uuid-b", "192.168.1.42"),
    ]
    assert w._device_host("Living Room") is None

    # A failed refresh retains the last known targets (#210); the independent
    # status query decides reachability, and the selection is preserved.
    w.devices = [device("Living Room", "uuid-a", "192.168.1.41")]
    w._scan_failed("network unavailable")
    assert w.cfg["device"] == "Living Room"
    assert w._device_host("Living Room") == "192.168.1.41"


@requires_gui_modules("cast_discovery.py")
def test_queued_refresh_publishes_scan_a_before_scan_b():
    """A completed scan's result is published before a queued refresh starts,
    even when refresh is requested repeatedly while the scan is in flight."""
    w, _ = window()
    scan_starts = []
    events = [Event(), Event()]

    def fake_cast_scan():
        scan_starts.append(True)
        idx = len(scan_starts) - 1
        events[idx].wait(2)
        return [device("TV A", "uuid-a")] if idx == 0 else [device("TV B", "uuid-b")]

    def fake_dlna_discover():
        return None

    with mock.patch.object(castctl, "scan", side_effect=fake_cast_scan), \
            mock.patch.object(dlna, "discover", side_effect=fake_dlna_discover):
        # Start scan A
        w.scan_devices()
        assert w.scan_busy
        assert not w._scan_again

        # Queue 10 refreshes while scan A is in flight
        for _ in range(10):
            w.scan_devices()
        assert w._scan_again

        # Complete scan A: run the work, then invoke the done callback
        events[0].set()
        result_a = w.queued_work["work"]()
        w.queued_work["done"](result_a)

        # Scan A's results are published before scan B starts
        assert w.devices[0].name == "TV A"
        assert w.devices[0].uuid == "uuid-a"
        assert w.device_dropdown.get_model().names == ["TV A"]
        assert w.scan_busy  # scan B is now in flight
        assert not w._scan_again
        assert len(scan_starts) == 1  # scan A started, scan B's scan not yet called

        # Complete scan B
        events[1].set()
        result_b = w.queued_work["work"]()
        w.queued_work["done"](result_b)

        # Scan B's results are published
        assert w.devices[0].name == "TV B"
        assert w.devices[0].uuid == "uuid-b"
        # select_index inserts the saved device ("TV A") at position 0
        assert w.device_dropdown.get_model().names == ["TV A", "TV B"]
        assert not w.scan_busy
        assert len(scan_starts) == 2  # both scans started


@requires_gui_modules("cast_discovery.py")
def test_late_completion_after_close_does_not_update_ui():
    """A late scan completion after the window is closing makes zero UI updates."""
    w, _ = window()
    event = Event()

    def fake_cast_scan():
        event.wait(2)
        return [device("Late TV", "uuid-late")]

    def fake_dlna_discover():
        return None

    with mock.patch.object(castctl, "scan", side_effect=fake_cast_scan), \
            mock.patch.object(dlna, "discover", side_effect=fake_dlna_discover):
        w.scan_devices()
        assert w.scan_busy

        # Close while scan is in flight
        w._closing = True

        # Complete scan — should not update UI
        event.set()
        result = w.queued_work["work"]()
        w.queued_work["done"](result)

        assert not w.scan_busy
        assert w.devices == []
        assert w.device_dropdown.get_model().names == []
        assert w.badges == []
