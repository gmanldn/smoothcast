"""#694: formerly silent broad excepts now log a catalogued code and still do not propagate."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cast_ui_timers
import entry_name
import error_log
import errors
import peer_discovery


def _capture(monkeypatch):
    logged = []
    monkeypatch.setattr(error_log, "log",
                        lambda msg, **kw: logged.append((msg, kw.get("code"), kw.get("exc_info"))))
    return logged


def test_log_throttled_rate_limits_per_key_and_never_raises(monkeypatch):
    logged = _capture(monkeypatch)
    monkeypatch.setattr(error_log, "_THROTTLE", {})
    for _ in range(5):
        try:
            raise RuntimeError("x")
        except RuntimeError:
            error_log.log_throttled("k", "boom", code="ui.timer_tick_failed")
    error_log.log_throttled("other", "boom2", code="ui.timer_tick_failed")
    assert [m for m, *_ in logged] == ["boom", "boom2"]

    def bad(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(error_log, "log", bad)
    monkeypatch.setattr(error_log, "_THROTTLE", {})
    error_log.log_throttled("k", "boom", code="ui.timer_tick_failed")  # must not raise


def test_timer_ticks_log_throttled_and_keep_running(monkeypatch):
    monkeypatch.setattr(error_log, "_THROTTLE", {})
    logged = _capture(monkeypatch)

    class Boom:
        def publish(self, _s):
            raise RuntimeError("publish")

        def __getattr__(self, _n):
            raise RuntimeError("attr")

    w = SimpleNamespace(_closing=False, _core_status=Boom(), session=None, external=False,
                        device_state="", _device=lambda: "",
                        get_mapped=lambda: (_ for _ in ()).throw(RuntimeError("map")))
    ctl = cast_ui_timers.UiTimerController(w)
    monkeypatch.setitem(sys.modules, "core_liveness",
                        SimpleNamespace(post_gui_beat=lambda: (_ for _ in ()).throw(RuntimeError("beat"))))
    for _ in range(3):
        assert ctl._publish_core_status() is True
        assert ctl._mesh_heartbeat_tick() is True
    assert len(logged) == 3 and {c for _, c, _ in logged} == {"ui.timer_tick_failed"}


class _Boom:
    def unregister_service(self, _i):
        raise RuntimeError("unreg")

    def close(self):
        raise RuntimeError("close")

    def cancel(self):
        raise RuntimeError("cancel")


def test_entry_name_release_logs_cleanup_failures(monkeypatch):
    logged = _capture(monkeypatch)
    name = entry_name.EntryName("127.0.0.1", 1)
    name._zc, name._info, name.name = _Boom(), object(), "smoothcast.local"
    name._release()
    assert [c for _, c, _ in logged] == ["discovery.cleanup_failed"] * 2
    assert name.name is None and name._zc is None


def test_peer_discovery_close_logs_cleanup_failures(monkeypatch):
    logged = _capture(monkeypatch)
    pd = object.__new__(peer_discovery.PeerDirectory)
    import threading
    pd._lock, pd._closed, pd._peers = threading.Lock(), False, {}
    pd._browser, pd._zc, pd._service, pd._owns_zeroconf = _Boom(), _Boom(), object(), True
    pd.close()
    assert [c for _, c, _ in logged] == ["discovery.cleanup_failed"] * 3
    assert pd._zc is None


def test_new_codes_are_catalogued():
    assert "ui.timer_tick_failed" in errors.CATALOGUE
    assert "discovery.cleanup_failed" in errors.CATALOGUE
