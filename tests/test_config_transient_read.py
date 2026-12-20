"""A transient Windows read error must not make a config save refuse (#2142)."""
from __future__ import annotations


import config_control


def _flaky_read(monkeypatch, failures: int) -> list[int]:
    real = config_control._read_bounded_text
    calls = [0]

    def read_bounded(path, *args, **kwargs):
        if path.name == "config.json" and calls[0] < failures:
            calls[0] += 1
            raise PermissionError(13, "sharing violation")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(config_control, "_read_bounded_text", read_bounded)
    return calls


def test_a_transient_permission_error_is_retried_then_read(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text('{"a": 1}\n', encoding="utf-8")
    monkeypatch.setattr(config_control, "_RETRY_TRANSIENT_READS", True)
    calls = _flaky_read(monkeypatch, failures=3)
    assert config_control._read_object(path) == {"a": 1}
    assert calls[0] == 3


def test_a_persistent_permission_error_still_reads_as_unreadable(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text('{"a": 1}\n', encoding="utf-8")
    monkeypatch.setattr(config_control, "_RETRY_TRANSIENT_READS", False)
    calls = _flaky_read(monkeypatch, failures=10)
    assert config_control._read_object(path) is None
    assert calls[0] == 1, "POSIX must not retry (and so never delays) a real denial"
