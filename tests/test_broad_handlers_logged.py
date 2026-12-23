"""Broad handlers added since the #694 ratchet log a catalogued code instead of passing (#3448)."""
from types import SimpleNamespace

import pytest

import cast_host
import error_log
import errors
import lifecycle_core
import mpris_service
import update_installed


@pytest.fixture
def logged(monkeypatch):
    calls = []
    monkeypatch.setattr(error_log, "log_throttled",
                        lambda key, message, *, code, interval=60.0: calls.append(code))
    monkeypatch.setattr(error_log, "log",
                        lambda message, *, exc_info=False, code=None: calls.append(code))
    return calls


def test_codes_are_catalogued():
    for code in ("runtime.background_job_failed", "cast.backend_cleanup_failed",
                 "runtime.mpris_close_failed"):
        assert code in errors.CATALOGUE


def test_bad_view_subscriber_is_logged_and_the_next_one_still_runs(logged):
    sink = cast_host.RecordingSink()
    seen = []

    def broken(kind, data):
        raise RuntimeError("bad subscriber")

    sink.subscribe(broken)
    sink.subscribe(lambda kind, data: seen.append(kind))
    sink.emit("toast", text="hi")
    assert seen == ["toast"]
    assert logged == ["runtime.background_job_failed"]


def test_stale_monitor_that_fails_to_stop_is_logged_and_still_cleared(logged):
    class Monitor:
        def stop(self):
            raise OSError("socket gone")

    host = SimpleNamespace(monitor=Monitor(), _preview_generation=0,
                           tracker=SimpleNamespace(clear=lambda: None))
    lifecycle_core.flush_stale_state(host)
    assert host.monitor is None and host.queue == []
    assert logged == ["cast.backend_cleanup_failed"]


def test_mpris_stop_logs_a_failed_close_and_still_withdraws(logged, monkeypatch):
    class Bus:
        def close(self):
            raise RuntimeError("loop closed")

    monkeypatch.setattr(mpris_service, "_ACTIVE", (object(), Bus()))
    mpris_service.stop()
    assert mpris_service._ACTIVE is None
    assert logged == ["runtime.mpris_close_failed"]
    mpris_service.stop()  # safe to call twice
    assert logged == ["runtime.mpris_close_failed"]


def test_mpris_note_still_logs_through_the_throttled_logger(logged):
    mpris_service._note("no session bus")
    assert logged == [mpris_service._LOG]


def test_update_start_failure_is_reported_with_its_code(logged, monkeypatch):
    monkeypatch.setattr(update_installed, "_read_receipt", lambda path: None)
    assert update_installed._report_start_failure(None, "tip", None, 0) is None
    assert logged == ["app.update_helper_failed"]


def test_a_failing_logger_never_blocks_the_update_refusal(monkeypatch):
    def broken_log(message, *, exc_info=False, code=None):
        raise OSError("disk full")

    monkeypatch.setattr(update_installed, "_read_receipt", lambda path: None)
    monkeypatch.setattr(error_log, "log", broken_log)  # the real log_throttled guards it
    assert update_installed._report_start_failure(None, "tip", None, 0) is None
