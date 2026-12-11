"""Upload-and-cast media is cached for the mesh only while it fits (#5547)."""
from pathlib import Path
from types import SimpleNamespace

import cache_policy
import config_control
import fingerprint
import house_fetch
import mesh_upload_cache as muc
import settings_catalog

GB = 1024 ** 3


def _upload(tmp_path: Path, data: bytes = b"film" * 1000, name: str = "a" * 32 + ".mkv") -> Path:
    root = tmp_path / "uploads"
    root.mkdir(exist_ok=True)
    path = root / name
    path.write_bytes(data)
    return path


def test_upload_is_cached_under_its_content_key(tmp_path):
    source, cache = _upload(tmp_path), tmp_path / "house"
    assert muc.store(source, cache, GB) == "cached"
    key = fingerprint.quick_hash(source)
    assert house_fetch.cached(cache, key, ".mkv").read_bytes() == source.read_bytes()
    assert muc.store(source, cache, GB) == "present"
    assert source.is_file()


def test_full_cache_skips_and_evicts_nothing(tmp_path):
    source, cache = _upload(tmp_path), tmp_path / "house"
    cache.mkdir()
    older = cache / ("0" * 32 + ".mp4")
    older.write_bytes(b"x" * 3000)
    assert muc.store(source, cache, 3000 + source.stat().st_size - 1) == "full"
    assert [p.name for p in cache.iterdir()] == [older.name]
    assert muc.store(source, cache, 0) == "full"
    assert muc.store(source, cache, 3000 + source.stat().st_size) == "cached"
    assert older.is_file()


def test_copy_fallback_respects_free_disk(tmp_path, monkeypatch):
    source, cache = _upload(tmp_path), tmp_path / "house"

    def no_link(*_a, **_k):
        raise OSError("cross-device")
    monkeypatch.setattr(muc.os, "link", no_link)
    low = lambda _p: SimpleNamespace(free=house_fetch.MIN_FREE_BYTES)  # noqa: E731
    assert muc.store(source, cache, GB, disk_usage=low) == "full"
    assert not list(cache.glob("*"))
    roomy = lambda _p: SimpleNamespace(free=10 * GB)  # noqa: E731
    assert muc.store(source, cache, GB, disk_usage=roomy) == "cached"
    assert house_fetch.cached(cache, fingerprint.quick_hash(source), ".mkv") is not None


def test_missing_source_is_unavailable(tmp_path):
    assert muc.store(tmp_path / "gone.mkv", tmp_path / "house", GB) == "unavailable"


def test_offer_runs_off_thread_and_forget_removes_the_copy(tmp_path):
    source, cache = _upload(tmp_path), tmp_path / "house"
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=cache))
    worker = muc.offer(server, source, limit=lambda: GB)
    worker.join(10)
    key = muc.key_of(source)
    assert house_fetch.cached(cache, key, ".mkv") is not None
    assert muc.forget(server, key) == 1
    assert not list(cache.glob("*")) and source.is_file()
    assert muc.forget(server, None) == 0 and muc.forget(server, "../x") == 0
    assert muc.offer(SimpleNamespace(), source) is None  # no mesh library: nothing to do


def test_mesh_cache_size_setting(tmp_path):
    cfg = tmp_path / "config.json"
    assert cache_policy.configured_mesh_cache_bytes(cfg) == 20 * GB
    cfg.write_text('{"mesh_cache_gb": 3}')
    assert cache_policy.configured_mesh_cache_bytes(cfg) == 3 * GB
    cfg.write_text('{"mesh_cache_gb": 0}')
    assert cache_policy.configured_mesh_cache_bytes(cfg) == 0
    for bad in ('{"mesh_cache_gb": -1}', '{"mesh_cache_gb": "big"}', '{"mesh_cache_gb": true}'):
        cfg.write_text(bad)
        assert cache_policy.configured_mesh_cache_bytes(cfg) == 20 * GB
    defaults = {"mesh_cache_gb": 20}
    assert config_control.sanitise_config({"mesh_cache_gb": 0}, defaults)["mesh_cache_gb"] == 0
    assert config_control.sanitise_config({"mesh_cache_gb": 10 ** 7}, defaults)["mesh_cache_gb"] == 20
    control = settings_catalog.HOST_CONTROLS["mesh_cache_gb"]
    assert control["title"] == "Mesh cache size (GB)" and control["default"] == 20


def test_unexpected_copy_failure_is_logged_with_a_code_and_releases_the_slot(tmp_path, monkeypatch):
    import error_log
    logged = []
    monkeypatch.setattr(error_log, "_THROTTLE", {})
    monkeypatch.setattr(error_log, "log", lambda msg, **kw: logged.append((msg, kw.get("code"))))
    source, cache = _upload(tmp_path), tmp_path / "house"
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=cache))

    def boom():
        raise RuntimeError("unexpected")

    worker = muc.offer(server, source, limit=boom)
    worker.join(10)
    assert [code for _msg, code in logged] == ["network.mesh_cleanup_failed"]
    assert not list(cache.glob("*")) and source.is_file()
    assert muc._waiting._value == muc.MAX_WAITING  # the waiting slot is not leaked
    again = muc.offer(server, source, limit=lambda: GB)
    again.join(10)
    assert house_fetch.cached(cache, muc.key_of(source), ".mkv") is not None
