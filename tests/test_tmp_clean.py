"""agent.py tmp-clean: lists first, removes only repo-owned, idle, unheld dirs (hermetic)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))

import tmp_clean  # noqa: E402

NOW = 1_800_000_000.0
OLD = NOW - 10 * 3600


def _mk(path: Path, age: float = OLD, size: int = 4096) -> Path:
    path.mkdir(parents=True)
    (path / "f").write_bytes(b"x" * size)
    for p in (path / "f", path):
        os.utime(p, (age, age))
    return path


def _tree(tmp_path: Path) -> dict[str, Path]:
    t = {
        "run": _mk(tmp_path / "pytest-of-me" / "pytest-7"),
        "sbx": _mk(tmp_path / "sc-e2e-abc123"),
        "base": _mk(tmp_path / "sc-base-xyz"),
        "fresh": _mk(tmp_path / "sc-e2e-fresh", age=NOW - 60),
        "other_user": _mk(tmp_path / "pytest-of-someone" / "pytest-1"),
        "unknown": _mk(tmp_path / "my-precious-data"),
        "named_wrong": _mk(tmp_path / "pytest-of-me" / "keepme"),
        "held": _mk(tmp_path / "sc-e2e-held"),
    }
    (tmp_path / "pytest-of-me" / "pytest-current").symlink_to(t["run"])
    (tmp_path / "sc-e2e-link").symlink_to(t["unknown"])
    return t


def _scan(tmp_path, held=()):
    return tmp_clean.scan(tmp_path, user="me", now=NOW, held=set(held))


def test_allocated_bytes_handles_posix_sparse_and_windows_stat_shapes():
    from types import SimpleNamespace

    assert tmp_clean._allocated_bytes(SimpleNamespace(st_blocks=8, st_size=100)) == 4096
    assert tmp_clean._allocated_bytes(SimpleNamespace(st_blocks=0, st_size=100)) == 0
    assert tmp_clean._allocated_bytes(SimpleNamespace(st_size=100)) == 100


def test_in_use_respects_native_path_components(tmp_path):
    root = tmp_path / "sc-e2e-held"
    assert tmp_clean.in_use(root, {str(root)})
    assert tmp_clean.in_use(root, {str(root / "nested" / "file")})
    assert not tmp_clean.in_use(root, {str(root.with_name(root.name + "2") / "file")})
    if os.name == "nt":
        assert tmp_clean.in_use(root, {str(root / "file").upper().replace("\\", "/")})


def test_scan_lists_only_old_repo_owned_unheld_dirs(tmp_path):
    t = _tree(tmp_path)
    got = {c.path for c in _scan(tmp_path, {str(t["held"] / "f")})}
    assert got == {t["run"], t["sbx"], t["base"]}


def test_scan_ignores_dirs_owned_by_another_uid(tmp_path):
    _tree(tmp_path)
    assert _scan(tmp_path) and tmp_clean.scan(
        tmp_path, user="me", now=NOW, held=set(), uid=tmp_path.stat().st_uid + 1) == []


def test_a_fresh_child_keeps_an_old_looking_run_alive(tmp_path):
    run = _mk(tmp_path / "pytest-of-me" / "pytest-9")
    (run / "popen-gw0").mkdir()  # created just now by a live worker
    assert tmp_clean.scan(tmp_path, user="me", held=set()) == []


def test_dry_run_removes_nothing_and_apply_removes_only_listed(tmp_path):
    t = _tree(tmp_path)
    cands = _scan(tmp_path)
    assert tmp_clean.clean(cands, apply=False) == []
    assert all(p.exists() for p in t.values())
    done = tmp_clean.clean(cands, apply=True, held_now=lambda: set())
    assert {c.path for c in done} == {t["run"], t["sbx"], t["base"], t["held"]}
    for key in ("fresh", "other_user", "unknown", "named_wrong"):
        assert t[key].exists(), key


def test_apply_rechecks_open_handles_and_refuses_without_proc(tmp_path):
    t = _tree(tmp_path)
    cands = _scan(tmp_path)
    assert tmp_clean.clean(cands, apply=True, held_now=lambda: {str(t["sbx"])}) != []
    assert t["sbx"].exists()
    assert tmp_clean.clean(cands, apply=True, held_now=lambda: None) == []


def test_open_paths_reads_fd_and_cwd_links_from_a_fake_proc(tmp_path):
    proc = tmp_path / "proc"
    (proc / "42" / "fd").mkdir(parents=True)
    (proc / "42" / "fd" / "3").symlink_to("/tmp/sc-e2e-a/log")
    (proc / "42" / "cwd").symlink_to("/tmp/sc-base-b")
    (proc / "self").mkdir()
    assert tmp_clean.open_paths(str(proc)) == {"/tmp/sc-e2e-a/log", "/tmp/sc-base-b"}
    assert tmp_clean.open_paths(str(tmp_path / "missing")) is None


def test_disk_hint_names_top_consumers_and_the_exact_command(tmp_path):
    _mk(tmp_path / "big", size=300_000)
    _mk(tmp_path / "small", size=10)
    hint = tmp_clean.disk_hint(tmp_path)
    assert hint.index("big") < hint.index("small")
    assert "python3 scripts/agent.py tmp-clean" in hint and "--apply" in hint


def test_coordinator_stand_down_reason_carries_the_hint(tmp_path, monkeypatch):
    import integration_queue
    monkeypatch.setenv("SMOOTHCAST_TMPDIR", str(tmp_path))
    _mk(tmp_path / "hog", size=5000)
    reason = integration_queue.pressure(
        meminfo=str(tmp_path / "nomem"), load=lambda: (0.0, 0.0, 0.0),
        disk=lambda _p: type("U", (), {"free": 1024})())
    assert reason.startswith("temp disk below 1024 MiB at " + str(tmp_path))
    assert "root disk has" in reason and "agent.py tmp-clean" in reason


def test_pytest_keeps_only_failed_tmp_paths():
    import pytest
    tomllib = pytest.importorskip("tomllib")
    root = Path(__file__).resolve().parents[1]
    cfg = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["pytest"]["ini_options"]
    assert cfg["tmp_path_retention_policy"] == "failed"


def test_tmp_clean_scans_the_configured_base_and_system_tmp(tmp_path, monkeypatch):
    base = tmp_path / "disk"
    base.mkdir()
    monkeypatch.setenv("SMOOTHCAST_TMPDIR", str(base))
    roots = tmp_clean.temp_roots()
    assert roots[0] == base and len(set(roots)) == len(roots)


@pytest.fixture
def ratchets(tmp_path):
    """A repo whose killed ratchet runs left registered comparison worktrees (#10547)."""
    def git(cwd, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=a@b.c", *args], cwd=cwd,
                              capture_output=True, text=True, check=True).stdout.strip()

    repo, scratch = tmp_path / "repo", tmp_path / "scratch"
    repo.mkdir()
    scratch.mkdir()
    git(repo, "init", "-q")
    (repo / "f").write_text("x")
    git(repo, "add", "f")
    git(repo, "commit", "-qm", "one")
    git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")

    def leftover(name, age=OLD, owner=repo):
        path = scratch / name
        path.mkdir()
        git(owner, "worktree", "add", "--detach", "-q", str(path / "tree"))
        for p in (path / "tree", path):
            os.utime(p, (age, age))
        return path

    return SimpleNamespace(repo=repo, scratch=scratch, git=git, leftover=leftover)


def _ratchet_scan(r, held=()):
    return tmp_clean.scan(r.scratch, user="me", now=NOW, held=set(held), repo=r.repo)


def test_only_our_old_unheld_ratchet_worktrees_are_listed(ratchets, tmp_path):
    r = ratchets
    old = r.leftover("sc-ratchet-base-aaaaaaaa")
    r.leftover("sc-ratchet-base-freshone", age=NOW - 60)
    held = r.leftover("sc-ratchet-base-heldheld")
    _mk(r.scratch / "sc-ratchet-base-notours_")  # right name, not a worktree of this repo
    other = tmp_path / "other"
    r.git(tmp_path, "clone", "-q", str(r.repo), str(other))
    r.leftover("sc-ratchet-base-otherone", owner=other)
    extra = r.leftover("sc-ratchet-base-extraaaa")
    (extra / "notes").write_text("mine")
    for p in (extra / "notes", extra):
        os.utime(p, (OLD, OLD))
    got = _ratchet_scan(r, {str(held / "tree" / "f")})
    assert [(c.path, c.kind) for c in got] == [(old, tmp_clean.RATCHET)]


def test_listing_leaves_ratchet_worktrees_and_apply_removes_them_through_git(ratchets):
    r = ratchets
    old = r.leftover("sc-ratchet-base-aaaaaaaa")
    cands = _ratchet_scan(r)
    assert tmp_clean.clean(cands, apply=False, repo=r.repo) == [] and (old / "tree" / "f").exists()
    assert tmp_clean.clean(cands, apply=True, held_now=lambda: {str(old / "tree")}, repo=r.repo) == []
    assert (old / "tree" / "f").exists()
    assert tmp_clean.clean(cands, apply=True, held_now=lambda: set(), repo=r.repo) == cands
    assert not old.exists()
    assert "sc-ratchet-base" not in r.git(r.repo, "worktree", "list")


@pytest.mark.parametrize("change", ["edited", "untracked", "committed", "locked"])
def test_apply_refuses_a_ratchet_worktree_somebody_changed(ratchets, capsys, change):
    r = ratchets
    old = r.leftover("sc-ratchet-base-aaaaaaaa")
    cands = _ratchet_scan(r)
    tree = old / "tree"
    if change == "locked":
        r.git(r.repo, "worktree", "lock", str(tree))
    else:
        (tree / ("new" if change == "untracked" else "f")).write_text("work")
    if change == "committed":
        r.git(tree, "commit", "-qam", "work")
    assert tmp_clean.clean(cands, apply=True, held_now=lambda: set(), repo=r.repo) == []
    assert (tree / "f").exists() and f"kept {old}" in capsys.readouterr().out
