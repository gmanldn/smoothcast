"""Simulated end-to-end install/update scenarios with fault injection (#3022, epic #3003).

Hermetic: fake release host, fake installs in temp dirs, sockets blocked, HOME/XDG redirected.
Each scenario is its own test; the whole module is budgeted well under 60 s.
Refs #3003, #2985, #3002.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import e2e_update_harness as h
from e2e_update_harness import Killed, FakeRelease, make_history

import auto_update
import installed_update
import managed_activation
import managed_fetch
import managed_generations


def _no_git(*_args, **_kwargs):
    raise FileNotFoundError("git")      # no git on this machine: the HTTPS path is the only path


class World:
    """One simulated machine: fake release host + fake managed install + private stage cache."""

    def __init__(self, tmp: Path, monkeypatch, *, commits: int = 1500, running_index: int = 100):
        self.tmp = tmp
        self.history = make_history(commits)
        self.running = self.history[running_index]
        self.web = FakeRelease(self.history)
        self.stage_root = tmp / "stage"
        self.git_fallbacks: list[str] = []
        monkeypatch.setattr(managed_fetch, "default_open", self.web)
        monkeypatch.setattr(auto_update, "stage_candidate", self._no_clone)
        self.root, self.runtime = h.build_install(tmp, self.running)
        self.logs: list[str] = []
        self.applied: list[tuple] = []

    def _no_clone(self, stage_root, tip, **_kw):
        self.git_fallbacks.append(tip)          # the git clone fallback would need the real network
        raise auto_update.StageError("git clone fallback is not available in the simulation")

    @property
    def tip(self) -> str:
        return self.web.tip

    def facts(self, _installed):
        return {"running_commit": self.running, "primaries": 0, "playback": False,
                "handoff_ok": False, "transfers": False, "activation_state": None,
                "activation_target": None}

    def cycle(self, *, validate: bool = True, apply=None) -> str:
        """One real ``run_once`` cycle through the real fetch/stage/validate code."""
        running = self.running

        def _apply(stage, tip):
            self.applied.append((stage, tip))
            return True

        return auto_update.run_once(
            self.root, stage_root=self.stage_root, facts=self.facts, flip=lambda s, t: False,
            apply=apply or _apply, tip_fn=lambda: auto_update.latest_tip(run=_no_git),
            verdict_fn=lambda sha: True, probe_fn=lambda stage: True,
            validate_fn=(lambda stage, tip: auto_update.validate_staged(stage, tip, running, run=_no_git))
            if validate else None,
            log=self.logs.append)

    def stage_dirs(self) -> list[str]:
        return sorted(p.name for p in self.stage_root.iterdir() if p.is_dir()) \
            if self.stage_root.exists() else []

    def active(self) -> dict:
        return managed_activation.read_active(self.root)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("SMOOTHCAST_LATEST_DEVELOP_TIP", raising=False)
    # process-wide caches would let one scenario's proofs and answers short-cut another's
    monkeypatch.setattr(auto_update, "_FORWARD_PROVEN", set())
    monkeypatch.setattr(auto_update, "_activation_refused", {})
    monkeypatch.setattr(managed_fetch, "_CACHE", type(managed_fetch._CACHE)())

    def blocked(*_a, **_k):
        raise AssertionError("real network use in a hermetic update test")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    return World(tmp_path, monkeypatch)


def _pages(web) -> list[str]:
    return [u for u in web.requests if "/commits?sha=" in u]


# ---- 1400-commit gap ------------------------------------------------------------------------

def test_1400_commit_gap_walks_bounded_pages_and_updates(world):
    assert len(world.history) - 1 - 100 == 1399
    assert world.cycle() == "start"
    assert [t for _s, t in world.applied] == [world.tip]
    assert world.web.compare_requests() == []             # never the unbounded compare answer
    pages = _pages(world.web)
    assert 1 <= len(pages) <= 15                          # 1400 commits / 100 per page
    assert all("per_page=100" in u for u in pages)
    assert max(world.web.sizes) < managed_fetch.MAX_PAGE_JSON
    assert world.active()["current"] == world.running     # applying is the caller's job; nothing else moved


def test_gap_beyond_the_walk_budget_fails_closed(tmp_path, monkeypatch):
    far = World(tmp_path, monkeypatch, commits=3300, running_index=50)
    assert far.cycle() == "wait"
    assert far.applied == []
    assert any("forward ancestry could not be verified" in m for m in far.logs)
    assert len(_pages(far.web)) <= managed_fetch.MAX_WALK_PAGES
    assert far.active()["current"] == far.running


# ---- oversized / hostile API answers ------------------------------------------------------------

def test_oversized_tip_answer_is_refused(world):
    world.web.fail("commits/develop", "oversize", size=managed_fetch.MAX_JSON + 10)
    assert world.cycle() == "none"
    assert world.applied == [] and world.stage_dirs() == []
    assert any("could not resolve develop" in m for m in world.logs)


def test_oversized_history_page_means_not_provably_forward(world):
    world.web.fail("/commits?sha=", "oversize")
    assert world.cycle() == "wait"
    assert world.applied == []
    assert max(world.web.sizes) < 4 * managed_fetch.MAX_PAGE_JSON     # the fake served it; the reader capped it


@pytest.mark.parametrize("kind", ["garbage", "wrong_commit"])
def test_hostile_answers_never_apply(world, kind):
    world.web.fail("commits/" + world.tip, kind) if kind == "wrong_commit" else world.web.fail("commits/develop", kind)
    assert world.cycle() in ("none", "wait")
    assert world.applied == []
    assert world.active()["current"] == world.running


# ---- offline / flaky network ----------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["offline", "429", "503", "500", "timeout"])
def test_offline_or_throttled_then_recovers(world, kind):
    world.web.fail("", kind, times=None)
    assert world.cycle() == "none"
    assert world.applied == [] and world.stage_dirs() == []
    assert world.active()["current"] == world.running
    world.web.clear_faults()
    assert world.cycle() == "start"                       # next cycle simply works


@pytest.mark.parametrize("kind", ["503", "429", "timeout", "reset", "truncate", "corrupt"])
def test_failed_archive_download_keeps_build_and_leaks_nothing(world, kind):
    world.web.fail("tar.gz/", kind, after=2000)
    assert world.cycle() == "none"
    assert world.applied == []
    assert [d for d in world.stage_dirs() if d.startswith(".")] == []     # no scratch left behind
    assert world.stage_dirs() == []
    assert world.git_fallbacks == [world.tip]             # the only fallback is the (unavailable) clone
    world.web.clear_faults()
    assert world.cycle() == "start"
    assert world.stage_dirs() == [world.tip[:12]]


# ---- corrupt local state ----------------------------------------------------------------------------

@pytest.mark.parametrize("junk", [b"{not json", b"\xff\xfe\x00", b"[]", b"7", b'{"commit": 5}',
                                  b"{" * 5000, b"x" * (2 * 1024 * 1024)])
def test_corrupt_staged_record_is_ignored_and_rewritten(world, junk):
    world.stage_root.mkdir()
    (world.stage_root / "staged.json").write_bytes(junk)
    assert world.cycle() == "start"
    state = auto_update._stage_state(world.stage_root)
    assert state.get("commit") == world.tip


def test_staged_record_as_a_directory_does_not_wedge_the_cycle(world):
    world.stage_root.mkdir()
    (world.stage_root / "staged.json").mkdir()
    assert world.cycle() == "start"


@pytest.mark.parametrize("junk", [b"{broken", b'{"current": 3}', b'{"current": "zz", "seq": 1}',
                                  b'{"current": null, "previous": null, "seq": -1}'])
def test_corrupt_active_json_is_never_clobbered_or_guessed(world, junk):
    (world.root / "active.json").write_bytes(junk)
    before = h.tree_digest(world.root)
    out = world.cycle(apply=lambda stage, tip: auto_update.install_update(
        world.root, stage, tip, log=world.logs.append))
    assert out in ("wait", "none")
    assert (world.root / "active.json").read_bytes() == junk
    assert h.tree_digest(world.root) == before                # releases and runtime untouched too


def test_corrupt_journal_blocks_unattended_activation(world):
    (world.root / "journal.json").write_text('{"txn": "!!", "state": "bogus"}', encoding="utf-8")
    assert world.cycle() == "wait"
    assert not [u for u in world.web.requests if "tar.gz" in u]     # decided before downloading anything
    assert world.applied == []


# ---- dirty checkout (portable route) ---------------------------------------------------------------------

def test_dirty_checkout_is_never_read_or_modified(world, monkeypatch):
    checkout = world.tmp / "checkout"
    (checkout / ".git").mkdir(parents=True)
    (checkout / ".git" / "HEAD").write_text("ref: refs/heads/feature\n", encoding="utf-8")
    (checkout / "sc.py").write_text("print('LOCALLY EDITED')\n", encoding="utf-8")
    (checkout / "src").mkdir()
    (checkout / "src" / "uncommitted.py").write_text("junk = 1\n", encoding="utf-8")
    before = h.tree_digest(checkout)
    monkeypatch.chdir(checkout)
    monkeypatch.setenv("SMOOTHCAST_LAUNCH_SOURCE", str(checkout))
    cache = world.tmp / "portable-cache"
    stage = managed_fetch.fetch_stage(cache, world.tip)
    assert managed_fetch.is_archive_stage(stage)
    assert (stage / "sc.py").read_bytes() == h.FILES["sc.py"]       # the release, not the local edit
    assert not (stage / "src" / "uncommitted.py").exists()
    assert h.tree_digest(checkout) == before


# ---- old broken installed updater ----------------------------------------------------------------

def _real_updater(world, body: str):
    (world.root / "setup" / "auto_update.py").write_text(body, encoding="utf-8")
    link = world.root / ".venv" / "bin" / "python"
    link.unlink()
    link.symlink_to(sys.executable)


# installed_update.refresh is a no-op by design without /proc (Linux-only boot updater).
@pytest.mark.skipif(not Path("/proc/self/cmdline").is_file(), reason="the boot updater dispatch is Linux-only")
@pytest.mark.parametrize("body,reason", [
    ("def broken(:\n", "exited 1"),                             # SyntaxError from an old release
    ("import no_such_module_ever\n", "exited 1"),
    ("raise SystemExit(7)\n", "exited 7"),
])
def test_broken_installed_updater_keeps_the_running_build(world, body, reason, monkeypatch, capsys):
    _real_updater(world, body)
    before = h.tree_digest(world.root)
    assert installed_update.refresh(world.root, "linux", lambda: []) == 0
    assert reason in capsys.readouterr().err
    assert world.active()["current"] == world.running
    assert h.tree_digest(world.root) == before
    status = Path(os.environ["XDG_CACHE_HOME"]) / "cast-control" / installed_update.STATUS_NAME
    if status.exists():
        assert '"kept"' in status.read_text(encoding="utf-8")


def test_stale_flat_updater_delegates_to_the_active_generation(world, monkeypatch):
    """Self-repair: the stable flat entry point hands each cycle to the verified release's updater."""
    fixed = world.root / "releases" / world.running / "setup" / "auto_update.py"
    assert fixed.is_file()
    (world.root / "setup" / "auto_update.py").write_text("def broken(:\n", encoding="utf-8")
    monkeypatch.setattr(auto_update, "__file__", str(world.root / "setup" / "auto_update.py"))
    seen = {}
    auto_update.dispatch_managed_timer(world.root, execve=lambda exe, argv, env: seen.update(
        argv=argv, path=env["PYTHONPATH"]))
    assert seen["argv"][1] == str(fixed.resolve())
    assert seen["path"].startswith(str(world.root.resolve() / "releases" / world.running / "setup"))


# ---- kill during staging ------------------------------------------------------------------------------------

def test_kill_during_download_leaves_only_aged_scratch_and_next_cycle_succeeds(world, monkeypatch):
    world.web.fail("tar.gz/", "reset", after=1500, exc=Killed("SIGKILL"), times=1)
    # a SIGKILL runs no finally blocks: emulate it by making the cleanup a no-op
    monkeypatch.setattr(managed_fetch, "shutil", types.SimpleNamespace(rmtree=lambda *a, **k: None))
    with pytest.raises(Killed):
        world.cycle()
    monkeypatch.undo()
    monkeypatch.setattr(managed_fetch, "default_open", world.web)
    monkeypatch.setattr(auto_update, "stage_candidate", world._no_clone)
    assert [d for d in world.stage_dirs() if d.startswith(".fetch-")]      # the orphan a kill leaves
    assert world.tip[:12] not in world.stage_dirs()                         # never a half stage under its name
    assert world.active()["current"] == world.running
    assert world.cycle() == "start"                                         # retry is clean
    managed_fetch.verify_stage(world.stage_root / world.tip[:12], world.tip)
    auto_update.prune(world.stage_root, now=time.time() + 2 * auto_update.ORPHAN_SCRATCH_AGE_S)
    assert [d for d in world.stage_dirs() if d.startswith(".")] == []       # orphan scratch is reaped


def test_half_written_stage_is_never_reused(world):
    half = world.stage_root / world.tip[:12]
    (half / "src").mkdir(parents=True)
    (half / "src" / "version.py").write_text("VERSION = '9.9.9'\n", encoding="utf-8")   # no marker
    with pytest.raises(managed_fetch.FetchError):
        managed_fetch.fetch_stage(world.stage_root, world.tip)


# ---- kill during activation -------------------------------------------------------------------------------------

def _staged_world(world):
    new = world.tip
    h.stage_generation(world.root, new, world.web.files_for(new), world.tmp)
    return new


def _activation_steps(world, new) -> list[str]:
    seen: list[str] = []
    managed_activation.activate(world.root, new, probe=lambda _r: True, runtime=world.runtime,
                                hook=h.record_steps(seen))
    return seen


def test_activation_hook_steps_are_the_known_set(world):
    new = _staged_world(world)
    assert len(_activation_steps(world, new)) == 15      # update STEPS when activation gains a step


@pytest.mark.parametrize("index", range(15))
def test_kill_at_every_activation_step_recovers_to_the_previous_generation(world, index):
    new = _staged_world(world)
    seen = 0

    def hook(_name):
        nonlocal seen
        seen += 1
        if seen == index + 1:
            raise Killed(f"step {index}")

    with pytest.raises(Killed):
        managed_activation.activate(world.root, new, probe=lambda _r: True, runtime=world.runtime,
                                    hook=hook)
    # a concurrent launcher must not steal the half-finished transaction inside its lease
    during = managed_activation.recover(world.root)
    # a kill before the new journal lands leaves the previous (terminal) transaction visible
    assert during in {"busy", "idle", "awaiting_launch"} | managed_activation.TERMINAL
    later = time.time() + managed_activation.DEFAULT_ACK_SECONDS + 60
    managed_activation.recover(world.root, clock=lambda: later)
    active = world.active()
    assert active["current"] == world.running            # never acknowledged -> previous build stays
    managed_activation.verify_release(world.root, world.running)
    managed_activation.verify_release(world.root, new)   # the staged generation itself is intact
    assert managed_activation.pending_transaction(world.root) is None
    lease = world.root / managed_activation.LEASE      # an expired lease may linger; it must never be live
    assert not lease.exists() or json.loads(lease.read_text())["expires"] <= later
    # and the update can simply be retried
    txn = managed_activation.activate(world.root, new, probe=lambda _r: True, runtime=world.runtime,
                                      clock=lambda: later)
    managed_activation.acknowledge(world.root, txn, new, clock=lambda: later)
    assert world.active()["current"] == new


def test_failed_probe_leaves_the_active_reference_untouched(world):
    new = _staged_world(world)
    with pytest.raises(managed_activation.ActivationError):
        managed_activation.activate(world.root, new, probe=lambda _r: False, runtime=world.runtime)
    assert world.active()["current"] == world.running
    assert managed_activation.activation_outcome(world.root)[0] in ("aborted", "rolled_back")


def test_unacknowledged_new_primary_is_rolled_back_and_not_retried(world):
    new = _staged_world(world)
    managed_activation.activate(world.root, new, probe=lambda _r: True, runtime=world.runtime)
    assert auto_update.rollback_managed_switch(world.root, new, log=world.logs.append) is True
    assert world.active()["current"] == world.running
    assert auto_update.automatic_retry_blocked(world.root, new) is True
    assert world.cycle() == "wait"                          # tip is the rolled-back build: no restart loop
    assert world.applied == []


# ---- full disk -----------------------------------------------------------------------------------------------------

def test_disk_full_while_staging_the_download(world, monkeypatch):
    monkeypatch.setattr(managed_fetch, "tempfile", types.SimpleNamespace(mkdtemp=h.no_space))
    assert world.cycle() == "none"
    assert world.applied == [] and world.active()["current"] == world.running
    monkeypatch.undo()


def test_disk_full_when_staging_a_generation_leaves_no_partial_release(world, monkeypatch):
    new = world.tip
    source = world.tmp / "src-tree"
    for name, data in world.web.files_for(new).items():
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_bytes(data)
    entries = {n: {"size": len(d), "sha256": h._digest(d)} for n, d in world.web.files_for(new).items()}
    monkeypatch.setattr(managed_generations.shutil, "disk_usage",
                        lambda _p: types.SimpleNamespace(total=1, used=1, free=10))
    with pytest.raises(managed_generations.StageError):
        managed_generations.stage_local_snapshot(world.root, source, new, entries)
    monkeypatch.undo()
    assert sorted(p.name for p in (world.root / "releases").iterdir()) == [world.running]
    assert world.active()["current"] == world.running


def test_disk_full_when_publishing_a_generation_removes_it(world, monkeypatch):
    new = world.tip
    source = world.tmp / "src-tree"
    for name, data in world.web.files_for(new).items():
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_bytes(data)
    entries = {n: {"size": len(d), "sha256": h._digest(d)} for n, d in world.web.files_for(new).items()}
    real = managed_generations._sync_dir
    calls = {"n": 0}

    def flaky(path):
        calls["n"] += 1
        if Path(path).name == "releases":                   # the publish step, after the rename
            raise OSError(28, "No space left on device")
        return real(path)

    monkeypatch.setattr(managed_generations, "_sync_dir", flaky)
    with pytest.raises(OSError):
        managed_generations.stage_local_snapshot(world.root, source, new, entries)
    monkeypatch.undo()
    assert sorted(p.name for p in (world.root / "releases").iterdir()) == [world.running]


def test_disk_full_when_persisting_the_switch_keeps_the_previous_generation(world, monkeypatch):
    new = _staged_world(world)
    real = managed_activation.os.replace

    def full(src, dst, *a, **k):
        if Path(dst).name == "active.json":
            raise OSError(28, "No space left on device")
        return real(src, dst, *a, **k)

    monkeypatch.setattr(managed_activation.os, "replace", full)
    with pytest.raises(managed_activation.ActivationError):
        managed_activation.activate(world.root, new, probe=lambda _r: True, runtime=world.runtime)
    monkeypatch.undo()
    assert world.active()["current"] == world.running
    assert not (world.root / managed_activation.LEASE).exists() or \
        managed_activation.recover(world.root, clock=lambda: time.time() + 1e4) is not None


# ---- permissions ------------------------------------------------------------------------------------------------------

@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions as a non-root user")
def test_unwritable_stage_root_is_a_quiet_no_op(world):
    world.stage_root.mkdir()
    world.stage_root.chmod(0o500)
    try:
        assert world.cycle() == "none"
    finally:
        world.stage_root.chmod(0o700)
    assert world.applied == [] and world.active()["current"] == world.running


# ---- forward-only ---------------------------------------------------------------------------------------------------------

def test_diverged_install_is_not_updated(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, commits=300, running_index=100)
    fork = make_history(40, seed="fork")
    world.running = fork[-1]                               # installed build is on another branch
    assert world.cycle() == "wait"
    assert world.applied == []
    assert any("forward ancestry" in m for m in world.logs)


def test_downgrade_is_refused(world):
    world.running = world.history[-1]                      # installed is the newest build...
    world.web.history = world.history[:-40]                # ...and develop's tip is older (force-pushed back)
    assert world.cycle() == "wait"
    assert world.applied == []
    assert managed_fetch.is_forward(world.history[-1], world.web.tip) is False


def test_forward_walk_is_reflexive_and_unknown_install_is_allowed(world):
    assert managed_fetch.is_forward(world.tip, world.tip) is True
    assert managed_fetch.is_forward(None, world.tip) is True


def test_clock_faults_are_rejected_before_any_state_changes(world):
    new = _staged_world(world)
    for bad in (float("nan"), float("inf")):
        with pytest.raises(managed_activation.ActivationError):
            managed_activation.activate(world.root, new, probe=lambda _r: True, runtime=world.runtime,
                                        clock=lambda b=bad: b)
    assert world.active()["current"] == world.running
    assert managed_activation.pending_transaction(world.root) is None


# ---- concurrent launchers ------------------------------------------------------------------------------------------------------

def test_concurrent_activations_are_serialised_by_the_lease(world):
    first = _staged_world(world)
    other = world.history[-2]
    h.stage_generation(world.root, other, world.web.files_for(other), world.tmp)
    inside, release = threading.Event(), threading.Event()
    result: dict = {}

    def slow_probe(_path):
        inside.set()
        assert release.wait(30)
        return True

    def first_launcher():
        try:
            result["txn"] = managed_activation.activate(world.root, first, probe=slow_probe,
                                                        runtime=world.runtime)
        except BaseException as exc:  # noqa: BLE001
            result["error"] = exc
            raise  # asserted absent below; also surfaces through the thread excepthook

    thread = threading.Thread(target=first_launcher)
    thread.start()
    try:
        assert inside.wait(30)
        with pytest.raises(managed_activation.ActivationError, match="lease"):
            managed_activation.activate(world.root, other, probe=lambda _r: True, runtime=world.runtime)
        assert managed_activation.recover(world.root) == "busy"
        assert world.active()["current"] == world.running      # the loser changed nothing
    finally:
        release.set()
        thread.join(30)
    assert "error" not in result, result
    assert world.active()["current"] == first


# ---- repeated retries do not leak ---------------------------------------------------------------------------------------------------

def test_repeated_failed_cycles_do_not_leak_stage_directories(world):
    for i in range(25):
        world.web.clear_faults()
        world.web.fail("tar.gz/", ["503", "reset", "truncate", "corrupt", "timeout"][i % 5], after=1000)
        assert world.cycle() == "none"
    assert world.stage_dirs() == []
    assert not [p for p in world.stage_root.rglob(".fetch-*")]


def test_repeated_successful_cycles_across_new_tips_stay_bounded(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, commits=400, running_index=10)
    full = list(world.history)
    for end in range(380, 400):
        world.web.history = full[:end]
        assert world.cycle(validate=False) == "start"
    assert len(world.stage_dirs()) <= auto_update.KEEP_STAGED + 1
    assert world.web.history[-1][:12] in world.stage_dirs()
