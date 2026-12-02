"""Provider failures are durable and isolated; persisted origins are not trusted."""
import pytest

import link_acquisition as acquisition
import magnet_sources


def test_backoff_persists_and_is_provider_specific(tmp_path):
    now = [1000.0]
    path = tmp_path / "sources.json"
    registry = magnet_sources.Registry(path, clock=lambda: now[0])
    assert registry.ready("archive")
    assert registry.record("archive", success=False)
    restarted = magnet_sources.Registry(path, clock=lambda: now[0])
    assert not restarted.ready("archive")
    assert restarted.ready("webtorrent")
    now[0] += 30
    assert restarted.ready("archive")
    assert restarted.record("archive", success=False)
    now[0] += 59
    assert not restarted.ready("archive")
    now[0] += 1
    assert restarted.ready("archive")
    assert restarted.record("archive", success=True)
    assert restarted.ready("archive")
    row = restarted.store.read()["archive"]
    assert row["failures"] == 0 and row["last_success"] == now[0]


def test_reviewed_origin_change_resets_failure_and_keeps_history(tmp_path, monkeypatch):
    registry = magnet_sources.Registry(tmp_path / "sources.json", clock=lambda: 1000.0)
    assert registry.record("archive", success=False)
    monkeypatch.setitem(magnet_sources.ORIGINS, "archive", "https://new.example")
    assert registry.ready("archive")
    assert registry.record("archive", success=True)
    row = registry.store.read()["archive"]
    assert row["origin"] == "https://new.example"
    assert row["previous_origins"] == ["https://archive.org"]
    assert row["failures"] == 0


def test_cooling_provider_does_not_block_healthy_result(tmp_path, monkeypatch):
    registry = magnet_sources.Registry(tmp_path / "sources.json", clock=lambda: 1000.0)
    registry.record("archive", success=False)
    row = {"id": "a" * 40, "title": "Sintel"}
    monkeypatch.setattr(acquisition, "_webtorrent_results", lambda *_: [row])

    def must_not_call(*_):
        pytest.fail("cooling provider was called")

    monkeypatch.setattr(acquisition, "_archive_search_results", must_not_call)
    assert acquisition._archive_search_command(
        "launcher", "curl", "Sintel", lambda: False, registry=registry) == [row]
    assert registry.store.read()["webtorrent"]["last_success"] == 1000.0
    assert not registry.ready("archive")
