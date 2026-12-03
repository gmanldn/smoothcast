import json

import error_banner
import store
import store_notice


def test_future_set_aside_becomes_catalogued_banner(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "QUARANTINED", [])
    monkeypatch.setattr(store, "FUTURE_SET_ASIDE", [])
    assert store_notice.set_aside_failure() is None
    (tmp_path / "new.json").write_text(json.dumps({"_schema": 99}))
    assert store.Store(tmp_path / "new.json", schema=1).read() == {}
    failure = store_notice.set_aside_failure()
    assert failure.code == "app.store_future_schema" and "new.json" in failure.message
    banner = error_banner.build(failure)
    assert banner.code == "app.store_future_schema" and banner.steps
    assert str(tmp_path) not in failure.message


def test_corrupt_only_uses_corrupt_banner(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "QUARANTINED", [])
    monkeypatch.setattr(store, "FUTURE_SET_ASIDE", [])
    (tmp_path / "bad.json").write_text("{nope")
    store.Store(tmp_path / "bad.json", schema=1).read()
    failure = store_notice.set_aside_failure()
    assert failure and failure.code == "app.store_corrupt_set_aside" and store.set_aside_notice()


def test_announce_uses_banner_for_future_and_corrupt(tmp_path, monkeypatch):
    import types
    import sys
    shown = []
    fake = types.SimpleNamespace(present=lambda w, f: shown.append(f.code))
    monkeypatch.setitem(sys.modules, "error_banner_ui", fake)
    toasts = []
    window = types.SimpleNamespace(toast=lambda t, error=False: toasts.append(t))
    monkeypatch.setattr(store, "QUARANTINED", ["bad.json"])
    monkeypatch.setattr(store, "FUTURE_SET_ASIDE", [])
    store_notice.announce(window)
    assert shown == ["app.store_corrupt_set_aside"] and not toasts
    monkeypatch.setattr(store, "FUTURE_SET_ASIDE", ["new.json"])
    store_notice.announce(window)
    assert shown[-1] == "app.store_future_schema" and not toasts
