"""Missing registered installations must not silently attach to portable owners."""
from contextlib import nullcontext
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def entry(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "setup"))
    spec = importlib.util.spec_from_file_location("missing_install_sc", ROOT / "sc.py")
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    import install_location
    import explicit_launch
    pointer = tmp_path / "install-location"
    missing = tmp_path / "missing"
    pointer.write_text(str(missing))
    monkeypatch.setattr(install_location, "config_path", lambda *_, **__: pointer)
    monkeypatch.setattr(install_location, "default_directory", lambda *_, **__: missing)
    monkeypatch.setattr(sc, "_target", lambda: "linux")
    monkeypatch.setattr(sc, "_wait_install_idle", Mock())
    monkeypatch.setattr(sc, "_launch_installed", Mock(return_value=0))
    monkeypatch.setattr(sc, "_bootstrap", Mock())
    monkeypatch.setattr(sc, "_run_portable_cache", Mock())
    monkeypatch.setattr(explicit_launch, "repair_missing", Mock(return_value=0))
    monkeypatch.setitem(sys.modules, "launch", Mock())
    for key in ("SMOOTHCAST_TEST_CONTEXT", "SMOOTHCAST_HANDOFF", "SMOOTHCAST_UPDATE_APPLIED"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(sys, "path", list(sys.path))
    return sc, missing, explicit_launch


def test_missing_root_routes_to_repair_not_portable(entry):
    sc, missing, explicit_launch = entry
    assert sc.main([]) == 0
    explicit_launch.repair_missing.assert_called_once_with(missing, "linux", ROOT)
    sc._launch_installed.assert_called_once_with(missing, ["--web-daemon"], updated=True)
    sc._run_portable_cache.assert_not_called()
    sc._bootstrap.assert_not_called()


def test_missing_clean_uses_full_operator_reinstall_and_never_falls_back(entry, monkeypatch):
    sc, _, explicit_launch = entry
    install = Mock(return_value=1)
    monkeypatch.setitem(sys.modules, "operator_install", SimpleNamespace(run=install))
    assert sc.main(["--clean"]) == 1
    install.assert_called_once_with("linux", ROOT, clean=True, launch_args=["--web-daemon"])
    explicit_launch.repair_missing.assert_not_called()
    sc._launch_installed.assert_not_called()
    sc._run_portable_cache.assert_not_called()
    sys.modules["launch"].gui_instances.assert_not_called()


def test_uninstalled_legacy_default_is_not_recreated(entry, monkeypatch):
    sc, missing, _ = entry
    import install_location
    pointer = install_location.config_path("linux")
    pointer.write_text(str(missing.parent / "SmoothCast"))
    monkeypatch.setattr(install_location, "default_directory", lambda *_: missing.parent / "smoothcast")
    assert sc._missing_registered_root("linux") is None


@pytest.mark.parametrize("args", [["--version"], ["--boot"]])
def test_queries_and_boot_cannot_repair(entry, args):
    sc, _, explicit_launch = entry
    assert sc.main(args) == 1
    explicit_launch.repair_missing.assert_not_called()
    sc._launch_installed.assert_not_called()


@pytest.mark.parametrize("eligible, install_error, expected", [
    (True, False, ["verify", "install", "stop"]),
    (False, False, ["verify"]),
    (True, True, ["verify", "install"]),
])
def test_repair_preserves_live_owner_until_verified_install(monkeypatch, tmp_path,
                                                          eligible, install_error, expected):
    monkeypatch.syspath_prepend(str(ROOT / "setup"))
    import explicit_launch
    stage = tmp_path / "stage"
    stage.mkdir()
    missing = tmp_path / "missing"
    tip = "a" * 40
    seen = []
    cache = SimpleNamespace(enabled=lambda: True, default_cache_root=lambda _: stage,
                            resolve=lambda *_: SimpleNamespace(source="fresh", sha=tip, tree=stage))
    updater = SimpleNamespace(update_eligible=lambda *_: eligible, selected_revision=lambda _: tip)
    locations = SimpleNamespace(update_lock=lambda _: nullcontext())
    fetch = SimpleNamespace(verify_stage=lambda *_: seen.append("verify"))
    for name, mod in (("portable_cache", cache), ("auto_update", updater),
                      ("install_location", locations), ("managed_fetch", fetch)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delenv("SMOOTHCAST_LATEST_DEVELOP_TIP", raising=False)

    def install(*_):
        seen.append("install")
        if install_error:
            raise RuntimeError("test installer failed")

    monkeypatch.setattr(explicit_launch, "_install", install)
    monkeypatch.setattr(explicit_launch, "_stop", lambda *_: seen.append("stop") or True)
    assert explicit_launch.repair_missing(missing, "linux", ROOT) == (0 if eligible and not install_error else 1)
    assert seen == expected
