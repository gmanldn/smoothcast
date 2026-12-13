"""A package-owned install is never touched by the source updater cycle (#6969, #5165)."""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import auto_update as A


def _cycle(tmp_path, ownership_fn, monkeypatch):
    calls, logs = [], []
    monkeypatch.setattr(A, "retire_old_releases", lambda root: calls.append("retire"))
    result = A.run_once(
        tmp_path, stage_root=tmp_path / "stage",
        facts=lambda _i: calls.append("facts") or {},
        flip=lambda *_: calls.append("flip"), apply=lambda *_: calls.append("apply"),
        tip_fn=lambda: calls.append("tip"), stage_fn=lambda *_: calls.append("stage"),
        ownership_fn=ownership_fn, log=logs.append)
    return result, calls, logs


def test_package_owned_install_does_nothing_and_says_why(tmp_path, monkeypatch):
    result, calls, logs = _cycle(tmp_path, lambda root: False, monkeypatch)
    assert result == "none"
    assert calls == []          # no retire, facts, network, staging or install
    assert any("apt" in line and "sudo apt update" in line for line in logs)


def test_allowed_install_proceeds_to_the_normal_cycle(tmp_path, monkeypatch):
    result, calls, _ = _cycle(tmp_path, lambda root: True, monkeypatch)
    assert calls[:2] == ["retire", "facts"]


def test_fake_dpkg_unknown_blocks_and_not_owned_allows(tmp_path):
    po = __import__("package_ownership")

    def dpkg(code):
        return lambda *a, **k: subprocess.CompletedProcess(a, code, "", "")

    root = Path("/usr/lib/smoothcast")
    assert not po.source_update_allowed(root, run=dpkg(0))
    assert not po.source_update_allowed(root, run=dpkg(2))     # unknown fails closed
    assert po.source_update_allowed(root, run=dpkg(1))


def test_missing_ownership_module_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "package_ownership", None)   # import raises ImportError
    with __import__("pytest").raises(ImportError):
        A._source_update_allowed(tmp_path)
    monkeypatch.setattr(A, "retire_old_releases", lambda root: (_ for _ in ()).throw(AssertionError("ran")))
    with __import__("pytest").raises(ImportError):
        A.run_once(tmp_path, stage_root=tmp_path / "s", facts=lambda _i: {}, flip=None, apply=None,
                   tip_fn=lambda: None, log=lambda _m: None)
