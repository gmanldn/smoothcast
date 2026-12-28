"""#3020: portable route runs latest develop from a private cache; the checkout is never touched."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import time
import urllib.error

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import managed_fetch as mf  # noqa: E402
import portable_cache as pc  # noqa: E402

TIP = "a" * 40
NEWER = "d" * 40
OLD = "b" * 40


def archive(sha):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in (("src/version.py", b"MAJOR = 2\nMINOR = 5\nPATCH = 9\n"), ("sc.py", b"print(1)\n")):
            info = tarfile.TarInfo(f"smoothcast-{sha}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class Net:
    def __init__(self, tip=TIP, history=None, delay=0.0):
        self.tip, self.delay, self.urls = tip, delay, []
        self.history = history if history is not None else [tip, OLD]

    def __call__(self, request, timeout=0):
        url = request.full_url
        self.urls.append(url)
        time.sleep(self.delay)
        if url.startswith("https://codeload.github.com/"):
            return io.BytesIO(archive(self.tip))
        if "&page=" in url:
            return io.BytesIO(json.dumps([{"sha": s} for s in self.history]).encode())
        return io.BytesIO(json.dumps({"sha": self.tip, "commit": {
            "committer": {"date": "2026-12-03T10:20:30Z"}, "verification": {"reason": "valid"}}}).encode())


def offline(request, timeout=0):
    raise urllib.error.URLError("offline")


def snapshot(root: Path):
    out = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        out[rel] = (hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "dir",
                    path.stat().st_mtime_ns)
    return out


def checkout(tmp_path, dirty):
    root = tmp_path / "checkout"
    (root / "src").mkdir(parents=True)
    (root / "sc.py").write_text("print('checkout')\n")
    (root / "src" / "mod.py").write_text("x = 1\n" if not dirty else "x = 'dirty edit'\n")
    if dirty:
        (root / "untracked.txt").write_text("wip")
    return root


def run(tmp_path, net, **kw):
    kw.setdefault("budget_s", 5)
    return pc.resolve(tmp_path / "cache", tmp_path / "checkout", opener=net, **kw)


def test_fresh_tip_runs_from_cache_and_checkout_is_byte_identical(tmp_path):
    for dirty in (False, True):
        sub = tmp_path / str(dirty)
        sub.mkdir()
        root = checkout(sub, dirty)
        before = snapshot(root)
        choice = pc.resolve(sub / "cache", root, opener=Net(), budget_s=5)
        assert choice.source == "fresh" and choice.sha == TIP
        assert choice.tree == sub / "cache" / "trees" / TIP[:12] and (choice.tree / "sc.py").is_file()
        assert snapshot(root) == before
        # offline afterwards: still the cache, still untouched
        again = pc.resolve(sub / "cache", root, opener=offline, budget_s=5)
        assert again.source == "cached" and again.tree == choice.tree and again.reason
        assert snapshot(root) == before


def test_offline_with_no_cache_runs_the_checkout_read_only_with_one_reason(tmp_path):
    root = checkout(tmp_path, True)
    before = snapshot(root)
    choice = run(tmp_path, offline)
    assert choice.source == "checkout" and choice.tree == root
    assert choice.reason and "\n" not in choice.reason and len(choice.reason) <= pc.MAX_REASON
    assert snapshot(root) == before
    assert not (tmp_path / "cache" / pc.STATE_NAME).exists()


def test_never_downgrades_to_a_tip_that_is_not_forward_of_the_last_run(tmp_path):
    checkout(tmp_path, False)
    assert run(tmp_path, Net(tip=TIP)).sha == TIP
    # the remote now answers a commit whose history does not contain the last run
    choice = run(tmp_path, Net(tip=NEWER, history=[NEWER, OLD]))
    assert choice.source == "cached" and choice.sha == TIP and "not newer" in choice.reason
    assert not (tmp_path / "cache" / "trees" / NEWER[:12]).exists()


def test_forward_tip_moves_on_and_remembers_previous(tmp_path):
    checkout(tmp_path, False)
    run(tmp_path, Net(tip=TIP))
    choice = run(tmp_path, Net(tip=NEWER, history=[NEWER, TIP]))
    assert choice.source == "fresh" and choice.sha == NEWER
    state = json.loads((tmp_path / "cache" / pc.STATE_NAME).read_text())
    assert state["sha"] == NEWER and state["previous"] == TIP


def test_slow_network_is_bounded_and_falls_back(tmp_path):
    checkout(tmp_path, False)
    run(tmp_path, Net())
    started = time.monotonic()
    choice = run(tmp_path, Net(tip=NEWER, history=[NEWER, TIP], delay=30.0), budget_s=0.2)
    assert time.monotonic() - started < 10.0   # an ignored budget costs the full 30 s
    assert choice.source == "cached" and choice.sha == TIP and "exceeded" in choice.reason


def test_corrupt_cached_tree_is_skipped(tmp_path):
    root = checkout(tmp_path, False)
    run(tmp_path, Net())
    (tmp_path / "cache" / "trees" / TIP[:12] / mf.MARKER).write_text(f"{OLD}\n2026-12-03 102030\n")
    choice = run(tmp_path, offline)
    assert choice.source == "checkout" and choice.tree == root


def test_missing_last_run_tree_falls_back_to_newest_sound_tree_not_older_than_it(tmp_path):
    checkout(tmp_path, False)
    run(tmp_path, Net())
    (tmp_path / "cache" / pc.STATE_NAME).write_text("{not json")
    assert run(tmp_path, offline).sha == TIP
    (tmp_path / "cache" / pc.STATE_NAME).write_text(json.dumps({"sha": NEWER, "date": "2027-01-01 000000"}))
    assert run(tmp_path, offline).source == "checkout"      # the only tree is older than the last run


def test_symlinked_or_foreign_tree_is_not_trusted(tmp_path):
    root = checkout(tmp_path, False)
    trees = tmp_path / "cache" / "trees"
    trees.mkdir(parents=True)
    (trees / TIP[:12]).symlink_to(root, target_is_directory=True)
    assert run(tmp_path, offline).source == "checkout"


def test_pruning_never_removes_the_tree_in_use_or_the_previous(tmp_path):
    checkout(tmp_path, False)
    shas = [f"{i:012x}" + "0" * 28 for i in range(0x100, 0x105)]
    history = []
    for sha in shas:
        history = [sha, *history]
        assert run(tmp_path, Net(tip=sha, history=history)).sha == sha
        for tree in (tmp_path / "cache" / "trees").iterdir():   # everything looks old and over budget
            os.utime(tree, (1.0, 1.0)) if tree.name != sha[:12] else None
    names = {p.name for p in (tmp_path / "cache" / "trees").iterdir()}
    assert shas[-1][:12] in names and shas[-2][:12] in names and len(names) <= 3


def test_pruning_failure_never_blocks_the_launch(tmp_path):
    checkout(tmp_path, False)

    def boom(*a, **k):
        raise RuntimeError("disk")
    assert run(tmp_path, Net(), prune=boom).source in ("fresh", "checkout")


def test_enabled_and_budget_knobs():
    assert pc.enabled({}) and not pc.enabled({pc.DISABLE_ENV: "0"}) and not pc.enabled({pc.IN_CACHE_ENV: "1"})
    assert pc.budget_seconds({}) == 20.0 and pc.budget_seconds({pc.BUDGET_ENV: "3"}) == 3.0
    assert pc.budget_seconds({pc.BUDGET_ENV: "x"}) == 20.0 and pc.budget_seconds({pc.BUDGET_ENV: "9999"}) == 20.0


def test_cache_root_per_platform(tmp_path):
    assert pc.default_cache_root("linux", home=tmp_path, env={}) == tmp_path / ".cache/smoothcast/portable"
    assert pc.default_cache_root("macos", home=tmp_path, env={}).parts[-3:] == ("Caches", "SmoothCast", "portable")
    assert pc.default_cache_root("windows", home=tmp_path, env={"LOCALAPPDATA": "C:/L"}) == Path("C:/L/SmoothCast/portable")


def _sc():
    import importlib
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    return importlib.import_module("sc")


def test_launcher_hands_off_to_the_cached_tree_without_touching_the_checkout(tmp_path, monkeypatch, capsys):
    sc = _sc()
    tree = tmp_path / "tree"
    tree.mkdir()
    calls = []
    monkeypatch.delenv(pc.IN_CACHE_ENV, raising=False)
    monkeypatch.delenv("SMOOTHCAST_HANDOFF", raising=False)
    monkeypatch.delenv(pc.DISABLE_ENV, raising=False)
    monkeypatch.setattr(pc, "resolve", lambda *a, **k: pc.Choice(tree, "cached", TIP, "could not reach GitHub"))
    monkeypatch.setattr(sc.subprocess, "call", lambda cmd, env=None: calls.append((cmd, env)) or 7)
    assert sc._run_portable_cache("linux", ["--x"]) == 7
    cmd, env = calls[0]
    assert cmd[1:] == [str(tree / "sc.py"), "--portable", "--x"] and env[pc.IN_CACHE_ENV] == str(tree)
    assert "last downloaded build" in capsys.readouterr().err


def test_launcher_falls_through_to_this_tree_on_checkout_choice_or_error(tmp_path, monkeypatch, capsys):
    sc = _sc()
    monkeypatch.delenv(pc.IN_CACHE_ENV, raising=False)
    monkeypatch.delenv("SMOOTHCAST_HANDOFF", raising=False)
    monkeypatch.setattr(sc.subprocess, "call", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(pc, "resolve", lambda *a, **k: pc.Choice(sc.ROOT, "checkout", None, "offline"))
    assert sc._run_portable_cache("linux", []) is None
    monkeypatch.setattr(pc, "resolve", lambda *a, **k: 1 / 0)
    assert sc._run_portable_cache("linux", []) is None
    monkeypatch.setenv(pc.IN_CACHE_ENV, "1")
    assert sc._run_portable_cache("linux", []) is None      # the child never re-resolves


def test_strict_install_has_independent_budget_and_no_portable_state_mutation(tmp_path, monkeypatch):
    monkeypatch.setenv(pc.BUDGET_ENV, "0.001")
    root = tmp_path / "cache"
    root.mkdir()
    state = root / pc.STATE_NAME
    state.write_text(json.dumps({"sha": NEWER, "date": "2099-01-01 000000"}))
    before = state.read_bytes()
    monkeypatch.setattr(pc, "_record_run", lambda *a, **k: pytest.fail("portable bookkeeping"))
    net = Net(delay=0.02)
    choice = pc.resolve_install(root, opener=net)
    assert choice.source == "fresh" and choice.sha == TIP
    assert state.read_bytes() == before
    assert not (root / pc.RUNNING_NAME).exists()
    assert not any("&page=" in url for url in net.urls)


def test_strict_install_never_falls_back_even_with_verified_cache(tmp_path):
    root = tmp_path / "cache"
    pc.resolve_install(root, opener=Net())
    with pytest.raises(mf.FetchError, match="URLError"):
        pc.resolve_install(root, opener=offline, budget_s=2)


def test_strict_install_timeout_reports_reason_and_never_returns_old_tree(tmp_path):
    root = tmp_path / "cache"
    pc.resolve_install(root, opener=Net())
    with pytest.raises(mf.FetchError, match="exceeded"):
        pc.resolve_install(root, opener=Net(delay=0.3), budget_s=0.01)


def test_strict_install_retries_transient_transport_once(tmp_path):
    net = Net()
    attempts = []
    def flaky(request, timeout=0):
        if not attempts:
            attempts.append(request.full_url)
            raise urllib.error.HTTPError(request.full_url, 503, "unavailable", {}, None)
        return net(request, timeout)
    assert pc.resolve_install(tmp_path / "cache", opener=flaky, budget_s=2).sha == TIP
    assert len(attempts) == 1
