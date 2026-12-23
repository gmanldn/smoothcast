"""Force clean regression tests: mock all systemd calls; no real processes."""
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import clean_recovery


def test_stop_queues_stop_before_forced_signal():
    calls = []
    def ctl(*args):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout="inactive", stderr="")
    clean_recovery._stop_unit("smoothcast-core.service", ctl=ctl)
    assert calls == [
        ("stop", "--no-block", "smoothcast-core.service"),
        ("kill", "--kill-whom=all", "--signal=SIGKILL", "smoothcast-core.service"),
        ("show", "--property=ActiveState", "--value", "smoothcast-core.service"),
    ]


def test_stop_timer_does_not_signal():
    calls = []
    def ctl(*args):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout="inactive", stderr="")
    clean_recovery._stop_unit("smoothcast-update.timer", ctl=ctl)
    assert not any(call[0] == "kill" for call in calls)


def test_writer_paths_are_exact_and_include_managed_release(tmp_path):
    root = tmp_path / "smoothcast"
    release = root / "releases" / ("a" * 40)
    release.mkdir(parents=True)
    (root / "releases" / "unrelated").mkdir()
    paths = clean_recovery.writer_scripts((root,))
    assert root / "setup/auto_update.py" in paths
    assert release / "setup/auto_update.py" in paths
    assert all("unrelated" not in p.parts for p in paths)


def test_unknown_unit_refused_before_any_systemctl(tmp_path, monkeypatch):
    user = tmp_path / "systemd" / "user"
    user.mkdir(parents=True)
    (user / "smoothcast-update.service").write_text("[Service]\nExecStart=/bin/sleep 900\n")
    monkeypatch.setattr(clean_recovery.install_location, "xdg_config_home", lambda: tmp_path)
    monkeypatch.setattr(clean_recovery, "_stop_unit", lambda *a: pytest.fail("unverified unit"))
    with pytest.raises(RuntimeError, match="Unrecognised"):
        clean_recovery.quiesce_units("linux", (tmp_path / "smoothcast",))
