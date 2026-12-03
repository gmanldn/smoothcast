import sys
import types

import pytest


def test_normal_launch_starts_the_activity_recorder(monkeypatch):
    # Cast/transcode events must be recorded on every launch, not only update activations (#2402).
    cast_control = pytest.importorskip("cast_control")
    calls = []
    store = types.SimpleNamespace(
        initialize=lambda: calls.append("initialize"),
        start_activity_recorder=lambda **kw: calls.append(("recorder", kw.get("after_drain"))))
    lifecycle = types.SimpleNamespace(_sample_developer_commands=object())
    monkeypatch.setitem(sys.modules, "install_store", store)
    monkeypatch.setitem(sys.modules, "cast_app_lifecycle", lifecycle)
    cast_control._initialize_install_store(None)
    assert calls == ["initialize", ("recorder", lifecycle._sample_developer_commands)]
