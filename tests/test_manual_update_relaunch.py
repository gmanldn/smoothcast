"""A user-pressed Upgrade & Restart brings the new build up visibly; timer updates stay quiet."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "setup"), str(ROOT / "src")]
import auto_update as A  # noqa: E402

TIP = "a" * 40


def test_relaunch_is_minimised_only_when_quiet(tmp_path, monkeypatch):
    import launch
    monkeypatch.setattr(launch, "desktop_command", lambda command: command)
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    calls = []
    monkeypatch.setattr(A.subprocess, "Popen", lambda args, **kw: calls.append(args))
    A.relaunch(tmp_path)
    A.relaunch(tmp_path, quiet=False)
    assert calls[0][-1] == "--minimised"
    assert "--minimised" not in calls[1] and calls[1][-1].endswith("sc.py")


def test_launch_after_install_defaults_quiet_and_honours_visible(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(A, "relaunch", lambda root, **kw: calls.append(kw))
    monkeypatch.setattr(A, "target_name", lambda: "macos")
    assert A._launch_after_install(tmp_path, TIP, None, None, True, None)
    assert A._launch_after_install(tmp_path, TIP, None, None, True, None, quiet=False)
    assert calls == [{}, {"quiet": False}]


def test_manual_apply_asks_for_a_visible_window(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(A, "_launch_after_install", lambda *a, **kw: seen.update(kw) or True)
    stage_root = tmp_path / "stage"
    (stage_root / TIP[:12]).mkdir(parents=True)
    assert A.apply_staged(tmp_path / "app", TIP, stage_root=stage_root, probe_fn=lambda _s: True,
                          require_ci=False, install=lambda *a: True, log=lambda _m: None)
    assert seen["quiet"] is False
