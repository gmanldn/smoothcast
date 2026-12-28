import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import auto_update as A  # noqa: E402

TIP = "a" * 40
GOOD = dict(installed=True, enabled=True, running_commit="b" * 40, staged_commit=TIP,
            primaries=1, playback=False, handoff_ok=False, transfers=False, qualified=True)


def gate(**kw):
    return A.decide_flip(**{**GOOD, **kw})[0]


def test_flip_gate_allows_only_when_safe():
    # #2438: a running GUI is never bounced automatically, even when a handoff is possible.
    assert gate() == "wait"
    assert gate(playback=True, handoff_ok=True) == "wait"
    assert gate(playback=True, handoff_ok=False) == "wait"
    assert "press Update" in A.decide_flip(**GOOD)[1]
    assert gate(transfers=True) == "wait" and gate(transfers=None) == "wait"
    assert gate(primaries=2) == "wait"
    assert gate(primaries=0) == "start" and gate(primaries=0, playback=True) == "wait"
    for key, val in (("installed", False), ("enabled", False), ("staged_commit", None),
                     ("staged_commit", "b" * 40)):
        assert gate(**{key: val}) == "none"


SETTLE = dict(restart_scope="none", scope_against=GOOD["running_commit"])


def test_settle_only_for_the_all_true_row_and_ignores_process_facts():
    assert gate(**SETTLE) == "settle"
    assert gate(**SETTLE, primaries=2, playback=True) == "settle"
    assert gate(**SETTLE, primaries=0) == "settle"


@pytest.mark.parametrize("kw", [
    dict(qualified=False), dict(transfers=None), dict(transfers=True), dict(installed=False),
    dict(enabled=False), dict(restart_scope="core"), dict(restart_scope=None),
    dict(restart_scope={"scope": "none"}), dict(restart_scope="None"), dict(scope_against=None),
    dict(scope_against="c" * 40), dict(running_commit=None, scope_against=None),
    dict(pending_transaction=True), dict(install_lock_held=True), dict(pending_transaction=None),
])
def test_settle_falls_through_unchanged_on_any_missing_fact(kw):
    got = A.decide_flip(**{**GOOD, **SETTLE, **kw})
    assert got[0] != "settle"
    base = {k: v for k, v in kw.items() if k in GOOD}
    assert got == A.decide_flip(**{**GOOD, **base})


def test_flip_gate_requires_exact_sha_green_verdict():
    assert gate(qualified=False) == "wait"
    assert gate(qualified=False, primaries=0) == "wait"      # never install unqualified code
    assert "regression verdict" in A.decide_flip(**{**GOOD, "qualified": False})[1]


def test_cadence_is_30_seconds_with_bounded_backoff():
    assert A.INTERVAL_S == 30.0
    assert A.next_delay(0, rng=lambda: 0) == 30
    assert A.next_delay(0, rng=lambda: 1) == 33
    assert A.next_delay(1, rng=lambda: 0) == 60
    assert A.next_delay(1, rng=lambda: 1) == 63
    assert A.next_delay(10, rng=lambda: 0) == 3600       # 30 * 2**7 clamps to MAX_BACKOFF_S
    assert A.next_delay(99, rng=lambda: 1) == 3603       # capped at 3600 plus jitter


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_automatic_update_requires_explicit_consent_and_fails_closed(tmp_path, monkeypatch):
    config_root = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_root))
    config = config_root / "cast-control" / "config.json"
    assert not A.setting_enabled(tmp_path / "app")
    config.parent.mkdir(parents=True)
    config.write_text('{"auto_update_installed": false}', encoding="utf-8")
    assert not A.setting_enabled(tmp_path / "app")
    config.write_text('{"auto_update_installed": true}', encoding="utf-8")
    assert A.setting_enabled(tmp_path / "app")
    config.write_text('{"auto_update_installed": true, "update_channel": "main"}', encoding="utf-8")
    assert not A.setting_enabled(tmp_path / "app")
    config.write_text('{"auto_update_installed": true, "update_channel": "develop"}', encoding="utf-8")
    assert A.setting_enabled(tmp_path / "app")
    config.write_text("broken", encoding="utf-8")
    assert not A.setting_enabled(tmp_path / "app")


def _fake(outputs):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        out = outputs(cmd)
        if isinstance(out, Exception):
            raise out
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
    run.calls = calls
    return run


def test_latest_tip_accepts_only_exact_develop_answer():
    ok = _fake(lambda c: f"{TIP}\trefs/heads/develop\n")
    assert A.latest_tip(run=ok) == TIP
    assert A.latest_tip(run=_fake(lambda c: f"{TIP}\trefs/heads/other")) is None
    assert A.latest_tip(run=_fake(lambda c: "nonsense")) is None
    assert A.latest_tip(run=_fake(lambda c: subprocess.TimeoutExpired("git", 1))) is None


@pytest.mark.parametrize("shim", [False, True], ids=["nice", "macos-shim"])
def test_latest_tip_uses_https_when_git_unavailable(monkeypatch, shim):
    import managed_fetch

    if shim:
        monkeypatch.setattr(A.sys, "platform", "darwin")
    monkeypatch.setattr(A, "_lower", lambda cmd: (["nice", "-n", "10", *cmd], {}))
    monkeypatch.setattr(managed_fetch, "latest_tip", lambda: TIP)
    stderr = "xcode-select: error: invalid active developer path" if shim else ""
    status = 1 if shim else 127
    run = _fake(lambda cmd: subprocess.CalledProcessError(status, cmd, stderr=stderr))

    assert A.latest_tip(run=run) == TIP
    assert A.latest_tip(origin="https://example.test/other.git", run=run) is None


def _runs(**changes):
    run = {"head_sha": TIP, "status": "completed", "conclusion": "success"}
    run.update(changes)
    return {"workflow_runs": [run]}


def test_regression_verdict_requires_exact_sha_completed_success():
    seen = []

    def fetch(url):
        seen.append(url)
        return _runs()

    assert A.qualified_regression(TIP, fetch=fetch)
    assert f"head_sha={TIP}" in seen[0] and A.REGRESSION_WORKFLOW in seen[0]
    assert A.qualified_regression(TIP, fetch=lambda _: {"workflow_runs": [_runs()["workflow_runs"][0]] * 2})


def test_regression_verdict_never_qualifies_unproven_builds():
    for payload in (_runs(conclusion="failure"), _runs(conclusion="cancelled"),
                    _runs(conclusion="timed_out"), _runs(status="queued", conclusion=None),
                    _runs(head_sha="c" * 40), {"workflow_runs": []},
                    {"workflow_runs": "nope"}, {}):
        assert not A.qualified_regression(TIP, fetch=lambda _url, p=payload: p)
    mixed = {"workflow_runs": [_runs()["workflow_runs"][0], _runs(conclusion="failure")["workflow_runs"][0]]}
    assert not A.qualified_regression(TIP, fetch=lambda _url: mixed)

    def offline(_url):
        raise OSError("offline")

    assert not A.qualified_regression(TIP, fetch=offline)
    assert not A.qualified_regression("not-a-sha", fetch=lambda _url: _runs())


def test_health_probe_requires_parseable_sources_and_usable_runtime(tmp_path):
    stage = tmp_path / "stage"
    (stage / "src").mkdir(parents=True)
    (stage / "setup").mkdir()
    (stage / "src" / "cast_control.py").write_text("pass\n", encoding="utf-8")
    (stage / "sc.py").write_text("pass\n", encoding="utf-8")
    calls = []

    class Done:
        returncode = 0

    def run(cmd, **kw):
        calls.append((cmd, kw))
        return Done()

    assert A.health_probe(stage, env_ok=lambda _p: True, run=run)
    assert A.health_probe(stage, env_ok=lambda _p: False, run=run) is False
    assert "ast.parse" in " ".join(calls[0][0]) and calls[0][1]["cwd"] == str(stage)
    assert not A.health_probe(stage, env_ok=lambda _p: True,
                              run=lambda *a, **k: type("D", (), {"returncode": 1})())

    def boom(*_a, **_k):
        raise OSError("no interpreter")

    assert not A.health_probe(stage, env_ok=lambda _p: True, run=boom)
    (stage / "src" / "cast_control.py").unlink()
    assert not A.health_probe(stage, env_ok=lambda _p: True, run=run)


def _install_tree(root, rev):
    (root / "src").mkdir(parents=True)
    (root / "setup").mkdir()
    (root / "src" / ".smoothcast-build").write_text(rev + "\n2026-01-01 1200\n", encoding="ascii")
    (root / "src" / "app.py").write_text("old\n", encoding="utf-8")
    (root / "setup" / "bootstrap.py").write_text("", encoding="utf-8")
    (root / "pyproject.toml").write_text('[project]\nname = "smoothcast"\n', encoding="utf-8")
    (root / "sc.py").write_text("old\n", encoding="utf-8")
    return root


def test_snapshot_and_restore_reprove_the_previous_revision(tmp_path):
    previous = "b" * 40
    installed = _install_tree(tmp_path / "app", previous)
    snapshot = A.snapshot_install(installed, tmp_path / "cache", log=lambda _m: None)
    assert snapshot == tmp_path / "cache" / "rollback" / previous
    assert A.snapshot_install(installed, tmp_path / "cache", log=lambda _m: None) == snapshot
    (installed / "src" / ".smoothcast-build").write_text(TIP + "\n", encoding="ascii")
    (installed / "src" / "app.py").write_text("new\n", encoding="utf-8")
    assert A.restore_install(installed, snapshot, previous, log=lambda _m: None)
    assert (installed / "src" / ".smoothcast-build").read_text(encoding="ascii").splitlines()[0] == previous
    assert (installed / "src" / "app.py").read_text(encoding="utf-8") == "old\n"


def _snap(tmp_path, previous="b" * 40):
    installed = _install_tree(tmp_path / "app", previous)
    return installed, A.snapshot_install(installed, tmp_path / "cache", log=lambda _m: None)


def test_restore_refuses_a_corrupted_snapshot(tmp_path):
    previous = "b" * 40
    installed, snapshot = _snap(tmp_path)
    (snapshot / "src" / "app.py").write_text("truncated\n", encoding="utf-8")   # marker still proves the revision
    (installed / "src" / "app.py").write_text("new\n", encoding="utf-8")
    logs = []
    assert A.restore_install(installed, snapshot, previous, log=logs.append) is False
    assert (installed / "src" / "app.py").read_text(encoding="utf-8") == "new\n" and logs


def test_reused_snapshot_is_reverified_and_rebuilt_when_damaged(tmp_path):
    previous = "b" * 40
    installed, snapshot = _snap(tmp_path)
    (snapshot / "sc.py").write_text("damaged\n", encoding="utf-8")
    again = A.snapshot_install(installed, tmp_path / "cache", log=lambda _m: None)
    assert again == snapshot and (snapshot / "sc.py").read_text(encoding="utf-8") == "old\n"
    assert A.restore_install(installed, again, previous, log=lambda _m: None)


def test_snapshot_without_a_digest_is_not_trusted(tmp_path):
    previous = "b" * 40
    installed, snapshot = _snap(tmp_path)
    (snapshot / A.SNAPSHOT_DIGEST).unlink()
    assert A.restore_install(installed, snapshot, previous, log=lambda _m: None) is False


def test_existing_digestless_snapshot_is_rebuilt_without_a_gap(tmp_path, monkeypatch):
    previous = "b" * 40
    installed, snapshot = _snap(tmp_path)
    (snapshot / A.SNAPSHOT_DIGEST).unlink()          # a copy made before digests existed
    seen = []
    real_rename = Path.rename

    def watching(self, target):
        seen.append(any((snapshot.parent / n).is_dir() for n in os.listdir(snapshot.parent)
                        if n == previous or n.startswith(".snapshot-old-")))
        return real_rename(self, target)
    monkeypatch.setattr(Path, "rename", watching)
    again = A.snapshot_install(installed, tmp_path / "cache", log=lambda _m: None)
    monkeypatch.undo()
    assert seen and all(seen)                         # a rollback copy existed before every rename
    assert again == snapshot and A._snapshot_intact(snapshot, previous)
    assert A.restore_install(installed, snapshot, previous, log=lambda _m: None)
    assert not [p for p in snapshot.parent.iterdir() if p.name.startswith(".snapshot-")]


def test_leaked_snapshot_temp_dir_never_evicts_a_real_snapshot(tmp_path):
    root = tmp_path / "rollback"
    for index, name in enumerate(("a" * 40, "b" * 40)):
        (root / name).mkdir(parents=True)
        os.utime(root / name, (1000 + index, 1000 + index))
    leaked = root / ".snapshot-abc"
    leaked.mkdir()
    os.utime(leaked, (5000, 5000))               # newest of all
    A._prune_snapshots(root, now=5001)
    assert (root / ("a" * 40)).is_dir() and (root / ("b" * 40)).is_dir() and leaked.is_dir()
    A._prune_snapshots(root, now=5000 + A.STALE_SNAPSHOT_TEMP_S + 1)
    assert not leaked.exists() and (root / ("a" * 40)).is_dir()


def test_future_stamped_snapshots_never_evict_the_fresh_rollback_copy(tmp_path):
    root = tmp_path / "rollback"
    for index, name in enumerate(("a" * 40, "b" * 40, "c" * 40)):
        (root / name).mkdir(parents=True)
        os.utime(root / name, (9000 + index, 9000 + index))   # made while the clock ran ahead
    fresh = root / ("d" * 40)
    fresh.mkdir()
    os.utime(fresh, (1000, 1000))
    leaked = root / ".snapshot-future"
    leaked.mkdir()
    os.utime(leaked, (90000, 90000))
    A._prune_snapshots(root, now=1001, protect=fresh)
    assert fresh.is_dir() and len([p for p in root.iterdir() if not p.name.startswith(".")]) == 2
    A._prune_snapshots(root, now=90000 - A.STALE_SNAPSHOT_TEMP_S - 1, protect=fresh)
    assert not leaked.exists() and fresh.is_dir()


def test_prune_stays_bounded(tmp_path):
    root = tmp_path / "rollback"
    for index in range(6):
        (root / f"{index:040d}").mkdir(parents=True)
        os.utime(root / f"{index:040d}", (1000 + index, 1000 + index))
    A._prune_snapshots(root)
    assert sorted(p.name for p in root.iterdir()) == [f"{4:040d}", f"{5:040d}"]


def test_snapshot_requires_a_proven_revision(tmp_path):
    (tmp_path / "app" / "src").mkdir(parents=True)
    assert A.snapshot_install(tmp_path / "app", tmp_path / "cache", log=lambda _m: None) is None


def test_unconfirmed_activation_restores_the_previous_sources(tmp_path, monkeypatch):
    import types
    previous = "b" * 40
    installed = _install_tree(tmp_path / "app", previous)
    snapshot = A.snapshot_install(installed, tmp_path / "cache", log=lambda _m: None)
    (installed / "src" / ".smoothcast-build").write_text(TIP + "\n", encoding="ascii")
    (installed / "src" / "app.py").write_text("new\n", encoding="utf-8")
    results = iter([False, True])
    calls = []
    fake_launch = types.ModuleType("launch")
    fake_launch.gui_instances = lambda **_k: []
    monkeypatch.setitem(sys.modules, "launch", fake_launch)
    monkeypatch.setattr(A, "await_live_build", lambda *_a, **_k: next(results))
    monkeypatch.setattr(A, "relaunch", lambda target: calls.append(target))
    assert A._verify_or_rollback(installed, TIP, previous, snapshot, log=lambda _m: None) is False
    assert calls == [installed]
    assert (installed / "src" / ".smoothcast-build").read_text(encoding="ascii").splitlines()[0] == previous
    assert (installed / "src" / "app.py").read_text(encoding="utf-8") == "old\n"


def test_unconfirmed_activation_is_not_restored_under_a_live_process(tmp_path, monkeypatch):
    import pytest
    import types
    previous = "b" * 40
    installed = _install_tree(tmp_path / "app", previous)
    snapshot = A.snapshot_install(installed, tmp_path / "cache", log=lambda _m: None)
    (installed / "src" / ".smoothcast-build").write_text(TIP + "\n", encoding="ascii")
    fake_launch = types.ModuleType("launch")
    fake_launch.gui_instances = lambda **_k: [123]
    monkeypatch.setitem(sys.modules, "launch", fake_launch)
    monkeypatch.setattr(A, "await_live_build", lambda *_a, **_k: False)
    monkeypatch.setattr(A, "relaunch", lambda _target: pytest.fail("must not relaunch"))
    assert A._verify_or_rollback(installed, TIP, previous, snapshot, log=lambda _m: None) is False
    assert (installed / "src" / ".smoothcast-build").read_text(encoding="ascii").splitlines()[0] == TIP


def test_stage_candidate_refuses_foreign_origin_and_bad_sha(tmp_path):
    for origin, tip in (("https://evil.example/x.git", TIP), (A.ORIGIN, "xyz")):
        try:
            A.stage_candidate(tmp_path, tip, origin=origin, run=_fake(lambda c: ""))
        except A.StageError:
            continue
        raise AssertionError("expected StageError")
    assert list(tmp_path.iterdir()) == []


def _clone_runner(head, sig="N"):
    def out(cmd):
        if "clone" in cmd:
            Path(cmd[-1]).mkdir(parents=True)
            return ""
        if "rev-parse" in cmd or "rev-list" in cmd:
            return head
        if "log" in cmd:
            return sig
        return ""
    return _fake(out)


def test_stage_candidate_accepts_unsigned_exact_sha(tmp_path):
    path = A.stage_candidate(tmp_path, TIP, run=_clone_runner(TIP))
    assert path == tmp_path / TIP[:12] and path.is_dir()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".stage-")]   # scratch cleaned


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_stage_metadata_tracks_only_the_current_stage(tmp_path):
    A.stage_candidate(tmp_path, TIP, run=_clone_runner(TIP))
    marker = tmp_path / "staged.json"
    state = json.loads(marker.read_text(encoding="utf-8"))
    assert state["commit"] == TIP and "qualified" not in state
    assert marker.stat().st_mode & 0o777 == 0o600
    A.record_verdict(tmp_path, "c" * 40, True)
    assert "qualified" not in json.loads(marker.read_text(encoding="utf-8"))
    A.record_verdict(tmp_path, TIP, False, now=123)
    state = json.loads(marker.read_text(encoding="utf-8"))
    assert state["qualified"] is False and state["checked_at"] == 123
    A.record_verdict(tmp_path, TIP, True, now=456)
    assert json.loads(marker.read_text(encoding="utf-8"))["qualified"] is True
    A.stage_candidate(tmp_path, TIP, run=_clone_runner(TIP))
    assert json.loads(marker.read_text(encoding="utf-8"))["qualified"] is True


def test_stage_candidate_rejects_moved_head_and_bad_signature(tmp_path):
    for runner in (_clone_runner("c" * 40), _clone_runner(TIP, sig="B"), _clone_runner(TIP, sig="R")):
        try:
            A.stage_candidate(tmp_path, TIP, run=runner)
        except A.StageError:
            assert not (tmp_path / TIP[:12]).exists()
            continue
        raise AssertionError("expected StageError")


def test_prune_keeps_newest_two(tmp_path):
    for i, name in enumerate("abc"):
        d = tmp_path / name
        d.mkdir()
        os.utime(d, (1000 + i, 1000 + i))
    A.prune(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["b", "c"]


@pytest.mark.skipif(os.name == "nt", reason="symlink timestamps (utime follow_symlinks) are POSIX-only")
def test_prune_sweeps_stale_scratch_of_every_kind_but_keeps_fresh_and_symlinks(tmp_path):
    now = time.time()
    stale = [".fetch-old", ".stage-old", ".cache-rebuild-old", ".cache-rebuild-future"]
    for name in stale + [".cache-rebuild-fresh", ".stage-future-fresh"]:
        (tmp_path / name).mkdir()
    for name in stale[:3]:
        os.utime(tmp_path / name, (now - 7200, now - 7200))
    os.utime(tmp_path / ".cache-rebuild-future", (now + 86400, now + 86400))
    elsewhere = tmp_path.parent / (tmp_path.name + "-elsewhere")
    elsewhere.mkdir()
    (elsewhere / "keep").write_text("x")
    os.symlink(elsewhere, tmp_path / ".cache-rebuild-link")
    os.utime(tmp_path / ".cache-rebuild-link", (now - 7200, now - 7200), follow_symlinks=False)
    (tmp_path / ".cache.git").mkdir()
    A.prune(tmp_path, now=now)
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == sorted([".cache-rebuild-fresh", ".stage-future-fresh", ".cache-rebuild-link", ".cache.git"])
    assert (elsewhere / "keep").is_file()


def test_transfers_busy_uses_recent_partial_files(tmp_path):
    assert A.transfers_busy([tmp_path]) is False
    assert A.transfers_busy([tmp_path / "missing"]) is False
    part = tmp_path / "x.partial"
    part.write_bytes(b"1")
    assert A.transfers_busy([tmp_path]) is True
    old = time.time() - 3600
    os.utime(part, (old, old))
    assert A.transfers_busy([tmp_path]) is False
    (tmp_path / ".y.upload.tmp").write_bytes(b"1")
    assert A.transfers_busy([tmp_path]) is True


# ---- run_once ---------------------------------------------------------------------------

def _cycle(tmp_path, *, tip=TIP, facts=None, stage_error=False, enabled=True, verdict=True, probe=True):
    log, events = [], []
    f = dict(running_commit="b" * 40, primaries=0, playback=False, handoff_ok=False, transfers=False)
    f.update(facts or {})

    def stage(root, t):
        if stage_error:
            raise A.StageError("boom")
        events.append(("stage", t))
        return root / t[:12]

    action = A.run_once(tmp_path, stage_root=tmp_path / "stage", facts=lambda i: f,
                        flip=lambda s, t: events.append(("flip", t)) or True,
                        apply=lambda s, t: events.append(("apply", t)) or True,
                        tip_fn=lambda: tip, stage_fn=stage, verdict_fn=lambda _sha: verdict,
                        probe_fn=lambda _stage: probe, log=log.append, enabled=enabled)
    return action, events, log


def test_cycle_names_the_blocking_pid_and_profile_when_deferring(tmp_path):
    blocker = {"blocker_pid": 4242, "blocker_profile": "default"}
    action, _, log = _cycle(tmp_path, facts=dict(primaries=2, blocker=blocker))
    assert action == "wait"
    assert any("more than one SmoothCast is running (pid 4242, profile default)" in m for m in log)


def test_cycle_installs_when_nothing_runs_and_stages_first(tmp_path):
    action, events, _ = _cycle(tmp_path)
    assert action == "start" and [e[0] for e in events] == ["stage", "apply"]


def test_cycle_never_bounces_a_running_gui(tmp_path):
    # #2438: with SmoothCast open the cycle stages and waits for the user's Update press.
    action, events, log = _cycle(tmp_path, facts={"primaries": 1})
    assert action == "wait" and [e[0] for e in events] == ["stage"]
    assert any("press Update" in line for line in log)


def test_cycle_never_activates_without_exact_sha_green(tmp_path):
    action, events, log = _cycle(tmp_path, verdict=False)
    assert action == "wait" and [e[0] for e in events] == ["stage"]
    assert any("regression verdict" in line for line in log)
    action, events, _ = _cycle(tmp_path, verdict=False, facts={"primaries": 0})
    assert action == "wait" and [e[0] for e in events] == ["stage"]


def test_cycle_never_activates_a_stage_that_fails_the_health_probe(tmp_path):
    action, events, log = _cycle(tmp_path, probe=False)
    assert action == "wait" and [e[0] for e in events] == ["stage"]
    assert any("health probe" in line for line in log)
    action, events, _ = _cycle(tmp_path, probe=False, facts={"primaries": 0})
    assert action == "wait" and [e[0] for e in events] == ["stage"]


def test_cycle_stages_but_never_flips_when_busy(tmp_path):
    for facts in ({"transfers": True}, {"transfers": None}, {"playback": True}, {"primaries": 2}):
        action, events, _ = _cycle(tmp_path, facts=facts)
        assert action == "wait" and [e[0] for e in events] == ["stage"]


def test_cycle_starts_install_when_nothing_runs(tmp_path):
    action, events, _ = _cycle(tmp_path, facts={"primaries": 0})
    assert action == "start" and events[-1][0] == "apply"


def test_cycle_is_quiet_offline_current_failed_stage_or_disabled(tmp_path):
    assert _cycle(tmp_path, tip=None)[:2] == ("none", [])
    assert _cycle(tmp_path, tip="b" * 40)[:2] == ("none", [])
    assert _cycle(tmp_path, stage_error=True)[0] == "none"
    action, events, _ = _cycle(tmp_path, enabled=False)
    assert action == "none" and events == []


def test_cycle_does_not_retry_a_rolled_back_tip_until_develop_advances(tmp_path):
    failed = {"activation_state": "rolled_back", "activation_target": TIP}
    action, events, log = _cycle(tmp_path, facts=failed)
    assert action == "none" and events == []
    assert any("waiting for a newer revision" in line for line in log)

    action, events, _ = _cycle(tmp_path, tip="c" * 40, facts=failed)
    assert action == "start" and [event[0] for event in events] == ["stage", "apply"]


def test_disabled_consent_skips_host_facts_and_network_check(tmp_path):
    calls = []
    result = A.run_once(
        tmp_path, stage_root=tmp_path / "stage",
        facts=lambda _installed: calls.append("facts"),
        flip=lambda *_: calls.append("flip"),
        apply=lambda *_: calls.append("apply"),
        tip_fn=lambda: calls.append("tip"),
        stage_fn=lambda *_: calls.append("stage"),
        log=lambda _message: None, enabled=False,
    )
    assert result == "none"
    assert calls == []


def test_cycle_skips_source_checkouts(tmp_path):
    (tmp_path / ".git").mkdir()
    assert _cycle(tmp_path)[:2] == ("none", [])


# ---- wiring ---------------------------------------------------------------------------------

@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_unit_files_are_five_minute_oneshot_that_does_not_kill_children(tmp_path):
    units = A.unit_files(tmp_path, "/usr/bin/python3")
    service, timer = units["smoothcast-update.service"], units["smoothcast-update.timer"]
    assert "Type=oneshot" in service and "KillMode=process" in service
    assert "TimeoutStartSec=3600" in service
    assert f"WorkingDirectory={tmp_path}" in service
    assert "Environment=PYTHONPATH=setup:src" in service
    assert f'ExecStart="/usr/bin/python3" "{tmp_path}/setup/auto_update.py" --run' in service
    assert "OnUnitInactiveSec=30s" in timer and "WantedBy=timers.target" in timer
    assert "OnUnitActiveSec=" not in timer
    assert "OnBootSec=30s" in timer and "RandomizedDelaySec=3s" in timer
    assert "AccuracySec=1s" in timer


def test_systemd_path_arguments_escape_unit_syntax():
    assert A._unit_quote('Smooth Cast % "quoted" \\ path') == (
        '"Smooth Cast %% \\"quoted\\" \\\\ path"')
    try:
        A._unit_quote("bad\npath")
    except ValueError as exc:
        assert "control line breaks" in str(exc)
    else:
        raise AssertionError("line breaks must not inject systemd unit directives")
    assert A._unit_path('/tmp/Smooth Cast % "quoted" \\ path') == (
        r'/tmp/Smooth\x20Cast\x20%%\x20\x22quoted\x22\x20\x5c\x20path')


def test_install_timer_writes_units_and_enables_via_systemctl(tmp_path):
    calls = []
    def run(cmd, **kw):
        assert kw["check"] is True and kw["timeout"] == 30
        calls.append(cmd)

    written = A.install_timer(tmp_path / "app", home=tmp_path / "cfg", python="py", run=run)
    assert sorted(p.name for p in written) == ["smoothcast-update.service", "smoothcast-update.timer"]
    assert all(p.is_file() for p in written)
    assert calls == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", "smoothcast-update.timer"],
        ["systemctl", "--user", "is-enabled", "--quiet", "smoothcast-update.timer"],
        ["systemctl", "--user", "is-active", "--quiet", "smoothcast-update.timer"],
    ]
    assert not [p for p in (tmp_path / "cfg").rglob("*.tmp")]


def test_install_timer_never_reports_success_when_systemd_fails(tmp_path):
    import pytest
    for command in ("daemon-reload", "enable", "is-enabled", "is-active"):
        for error in (subprocess.CalledProcessError(1, command),
                      subprocess.TimeoutExpired(command, 30), FileNotFoundError()):
            calls = []

            def run(cmd, **kw):
                assert kw["check"] is True
                calls.append(cmd[2])
                if cmd[2] == command:
                    raise error

            with pytest.raises(OSError, match=f"systemctl --user {command} failed"):
                A.install_timer(tmp_path / "app", home=tmp_path / "cfg", python="py", run=run)
            assert calls[-1] == command


def test_install_timer_write_only_does_not_contact_systemd(tmp_path):
    import pytest
    written = A.install_timer(tmp_path / "app", home=tmp_path / "cfg", python="py", enable=False,
                              run=lambda *_a, **_k: pytest.fail("unexpected systemctl"))
    assert len(written) == 2


def test_install_timer_cli_returns_failure_without_traceback(monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "linux")

    def failed(_installed):
        raise OSError("systemctl --user enable failed (exit 1)")

    monkeypatch.setattr(A, "install_timer", failed)
    assert A.main(["--install-timer"]) == 1
    captured = capsys.readouterr()
    assert "timer not verified" in captured.err
    assert "enabled and active" not in captured.out


def test_maybe_refresh_timer_rewrites_old_units_exactly_once(tmp_path):
    if not sys.platform.startswith("linux"):
        return
    installed, home = tmp_path / "app", tmp_path / "cfg"
    unit_dir = home / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    for name in ("smoothcast-update.service", "smoothcast-update.timer"):
        (unit_dir / name).write_text("old units\n", encoding="utf-8")
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)

    assert A.maybe_refresh_timer(installed, home=home, python="py", run=run) is True
    assert "OnUnitInactiveSec=30s" in (unit_dir / "smoothcast-update.timer").read_text(encoding="utf-8")
    assert calls == [["systemctl", "--user", "daemon-reload"]]
    # A second pass finds identical text: no write and no daemon-reload.
    calls.clear()
    assert A.maybe_refresh_timer(installed, home=home, python="py", run=run) is False
    assert calls == []


def test_maybe_refresh_timer_survives_missing_systemd(tmp_path):
    if not sys.platform.startswith("linux"):
        return

    def run(_cmd, **_kw):
        raise FileNotFoundError("systemctl")

    assert A.maybe_refresh_timer(tmp_path / "app", home=tmp_path / "cfg", python="py", run=run) is True
    timer = (tmp_path / "cfg" / "systemd" / "user" / "smoothcast-update.timer").read_text(encoding="utf-8")
    assert "OnUnitInactiveSec=30s" in timer


def test_run_once_refreshes_units_for_an_installed_node(tmp_path):
    called = []
    result = A.run_once(tmp_path, stage_root=tmp_path / "stage",
                        facts=lambda _i: {"running_commit": TIP, "primaries": 0},
                        tip_fn=lambda: TIP, flip=lambda *_a: True, apply=lambda *_a: True,
                        refresh_units=lambda: called.append(True), log=lambda *_a: None)
    assert result == "none"
    assert called == [True]


def test_run_once_never_refreshes_units_for_a_source_checkout(tmp_path):
    (tmp_path / ".git").mkdir()
    called = []
    result = A.run_once(tmp_path, stage_root=tmp_path / "stage",
                        facts=lambda _i: {}, tip_fn=lambda: None,
                        flip=lambda *_a: True, apply=lambda *_a: True,
                        refresh_units=lambda: called.append(True), log=lambda *_a: None)
    assert result == "none"
    assert called == []


def test_main_off_linux_or_without_flags_is_harmless(capsys):
    assert A.main([]) == 0


def test_ready_fd_and_ready_notify_stay_mutually_exclusive(capsys):
    # Enforced by hand since the all-SUPPRESSed group crashed --help on Python 3.10.
    with pytest.raises(SystemExit) as exit_info:
        A.main(["--ready-fd", "3", "--ready-notify"])
    assert exit_info.value.code == 2
    assert "argument --ready-notify: not allowed with argument --ready-fd" in capsys.readouterr().err


def test_help_prints_wrapped_usage_and_hides_the_readiness_flags(monkeypatch, capsys):
    # A narrow terminal forces usage wrapping, the path that asserted in argparse <= 3.11 (#3600).
    monkeypatch.setenv("COLUMNS", "40")
    with pytest.raises(SystemExit) as exit_info:
        A.main(["--help"])
    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith("usage:") and "--install-timer" in out
    assert "--ready-fd" not in out and "--ready-notify" not in out


def _fake_world(monkeypatch, tmp_path, pids):
    import types
    state = {"pids": list(pids), "intent": [], "events": []}
    launch = types.SimpleNamespace(gui_instances=lambda **kw: list(state["pids"]))
    paths = types.SimpleNamespace(cache_dir=lambda: tmp_path)
    intent = types.SimpleNamespace(write=lambda cache, pid: state["intent"].append(("write", pid)),
                                   clear=lambda cache: state["intent"].append(("clear",)))
    for name, mod in (("launch", launch), ("paths", paths), ("restart_intent", intent)):
        monkeypatch.setitem(sys.modules, name, mod)
    return state


def test_handoff_installs_then_relaunches_when_primary_quits(monkeypatch, tmp_path):
    st = _fake_world(monkeypatch, tmp_path, [111])

    def quit_app():
        st["pids"].clear()
        return True
    ok = A.handoff_and_install(tmp_path, tmp_path / "s", TIP, quit_app=quit_app, sleep=lambda s: None,
                               install=lambda i, s, t: st["events"].append("install") or True,
                               launch_app=lambda i: st["events"].append("launch"), log=lambda m: None)
    assert ok and st["events"] == ["install", "launch"] and st["intent"] == [("write", 111)]


def test_handoff_leaves_everything_untouched_when_primary_stays(monkeypatch, tmp_path):
    st = _fake_world(monkeypatch, tmp_path, [111])
    ok = A.handoff_and_install(tmp_path, tmp_path / "s", TIP, quit_app=lambda: True, timeout=0.0,
                               sleep=lambda s: None, install=lambda *a: st["events"].append("install"),
                               launch_app=lambda i: st["events"].append("launch"), log=lambda m: None)
    assert not ok and st["events"] == [] and st["intent"][-1] == ("clear",)


def test_handoff_refuses_when_not_exactly_one_primary(monkeypatch, tmp_path):
    for pids in ([], [1, 2]):
        st = _fake_world(monkeypatch, tmp_path, pids)
        assert not A.handoff_and_install(tmp_path, tmp_path / "s", TIP, quit_app=lambda: True,
                                         install=lambda *a: True, launch_app=lambda i: None)
        assert st["intent"] == []


def test_failed_install_still_relaunches_previous_build(monkeypatch, tmp_path):
    st = _fake_world(monkeypatch, tmp_path, [111])

    def quit_app():
        st["pids"].clear()
        return True
    ok = A.handoff_and_install(tmp_path, tmp_path / "s", TIP, quit_app=quit_app, sleep=lambda s: None,
                               install=lambda *a: False, launch_app=lambda i: st["events"].append("launch"),
                               log=lambda m: None)
    assert not ok and st["events"] == ["launch"]


@pytest.mark.parametrize("step", ["install", "restore", "launch"])
def test_unexpected_failure_after_quit_still_relaunches_previous_build(monkeypatch, tmp_path, step):
    """After the old primary exited, a non-OSError at any step must not leave the node down (#5559)."""
    import types
    st = _fake_world(monkeypatch, tmp_path, [111])
    monkeypatch.setitem(sys.modules, "checkout_refresh",
                        types.SimpleNamespace(installed_revision=lambda _root: "b" * 40))
    snap = tmp_path / "snap"
    monkeypatch.setattr(A, "snapshot_install", lambda *a, **k: snap)
    monkeypatch.setattr(A, "prepare_generation", lambda *a, **k: True)
    monkeypatch.setattr(A, "target_name", lambda: None)

    def restore(*a, **k):
        st["events"].append("restore")
        if step == "restore":
            raise RuntimeError("boom")
        return True

    monkeypatch.setattr(A, "restore_install", restore)

    def install(*a):
        st["events"].append("install")
        if step in ("install", "restore"):
            if step == "restore":
                return False
            raise RuntimeError("boom")
        return True

    def launch(_root):
        st["events"].append("launch")
        if step == "launch":
            raise RuntimeError("boom")

    def quit_app():
        st["pids"].clear()
        return True

    ok = A.handoff_and_install(tmp_path, tmp_path / "s", TIP, quit_app=quit_app, sleep=lambda s: None,
                               install=install, launch_app=launch, log=lambda m: None)
    assert not ok
    assert "install" in st["events"]
    if step == "install":
        assert st["events"] == ["install", "restore", "launch"]
    if step == "restore":
        assert st["events"] == ["install", "restore"]   # contained; no launch over unproven sources


@pytest.mark.parametrize("step", ["snapshot", "prepare", "quit"])
def test_unexpected_failure_before_exit_leaves_running_node_untouched(monkeypatch, tmp_path, step):
    import types
    st = _fake_world(monkeypatch, tmp_path, [111])
    monkeypatch.setitem(sys.modules, "checkout_refresh",
                        types.SimpleNamespace(installed_revision=lambda _root: "b" * 40))

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(A, "snapshot_install", boom if step == "snapshot" else (lambda *a, **k: tmp_path))
    monkeypatch.setattr(A, "prepare_generation", boom if step == "prepare" else (lambda *a, **k: True))
    ok = A.handoff_and_install(tmp_path, tmp_path / "s", TIP, quit_app=boom if step == "quit" else (lambda: True),
                               timeout=0.0, sleep=lambda s: None,
                               install=None if step == "prepare" else (lambda *a: st["events"].append("install") or True),
                               launch_app=lambda i: st["events"].append("launch"), log=lambda m: None)
    assert not ok and st["events"] == []
    assert not st["intent"] or st["intent"][-1] == ("clear",)


def _slow_world(monkeypatch, tmp_path, *, confirm_at, primaries=(111,), selected=(111,)):
    import types
    import version
    clock = {"t": 0.0}
    fake = types.ModuleType("launch")
    fake.gui_instances = lambda **_k: list(primaries)
    monkeypatch.setitem(sys.modules, "launch", fake)
    monkeypatch.setattr(A, "installation_primaries", lambda _i: list(selected))
    monkeypatch.setattr(version, "live_revision",
                        lambda *a: TIP if clock["t"] >= confirm_at else None)
    import paths
    monkeypatch.setattr(paths, "cache_dir", lambda: tmp_path)
    return clock


def _await(clock, tmp_path, progress):
    def sleep(seconds):
        clock["t"] += seconds + 4.5          # coarse steps keep the test fast
    return A.await_live_build(tmp_path, TIP, timeout=60.0, sleep=sleep, log=lambda m: None,
                              clock=lambda: clock["t"], progress=progress)


def test_slow_start_that_keeps_working_is_confirmed_not_rolled_back(monkeypatch, tmp_path):
    clock = _slow_world(monkeypatch, tmp_path, confirm_at=150.0)
    assert _await(clock, tmp_path, progress=lambda pid: int(clock["t"]))


def test_stalled_start_gives_up_after_the_stall_window(monkeypatch, tmp_path):
    clock = _slow_world(monkeypatch, tmp_path, confirm_at=10_000.0)
    assert not _await(clock, tmp_path, progress=lambda pid: 7)       # CPU never advances
    assert clock["t"] < 60.0 + A.SLOW_START_STALL_S + 10


def test_working_but_never_confirming_start_stops_at_the_hard_cap(monkeypatch, tmp_path):
    clock = _slow_world(monkeypatch, tmp_path, confirm_at=10_000.0)
    assert not _await(clock, tmp_path, progress=lambda pid: int(clock["t"]))
    assert 300.0 <= clock["t"] < 320.0


def test_no_selected_primary_is_not_extended(monkeypatch, tmp_path):
    clock = _slow_world(monkeypatch, tmp_path, confirm_at=150.0, primaries=(), selected=(111,))
    assert not _await(clock, tmp_path, progress=lambda pid: int(clock["t"]))
    assert clock["t"] < 70.0


# ---- installed-node apply helper ----------------------------------------------------------

def _stage_dir(tmp_path):
    (tmp_path / TIP[:12]).mkdir()
    return tmp_path


def test_apply_waits_for_gui_exit_then_installs_and_relaunches(tmp_path):
    alive = iter([True, True, False])
    ev = []
    ok = A.apply_staged(tmp_path / "app", TIP, wait_pid=42, stage_root=_stage_dir(tmp_path),
                        alive=lambda p: next(alive), sleep=lambda s: None,
                        install=lambda i, s, t: ev.append("install") or True,
                        launch_app=lambda i: ev.append("launch"), probe_fn=lambda _s: True,
                        require_ci=False, log=lambda m: None)
    assert ok and ev == ["install", "launch"]


def test_apply_leaves_everything_alone_if_gui_never_exits(tmp_path):
    ev = []
    ok = A.apply_staged(tmp_path / "app", TIP, wait_pid=42, stage_root=_stage_dir(tmp_path), wait_s=0.0,
                        alive=lambda p: True, sleep=lambda s: None,
                        install=lambda *a: ev.append("install"), launch_app=lambda i: ev.append("launch"),
                        probe_fn=lambda _s: True, log=lambda m: None)
    assert not ok and ev == []


def test_apply_refuses_unqualified_build_before_touching_the_gui(tmp_path):
    ev = []
    stage_root = _stage_dir(tmp_path)

    def boom(_sha):
        raise OSError("offline")

    for verdict in (lambda _sha: False, boom):
        ok = A.apply_staged(tmp_path / "app", TIP, wait_pid=42, stage_root=stage_root,
                            alive=lambda p: ev.append("alive") or False, sleep=lambda s: None,
                            install=lambda *a: ev.append("install"), launch_app=lambda i: ev.append("launch"),
                            verdict_fn=verdict, probe_fn=lambda _s: True, log=lambda m: None)
        assert not ok and ev == []


def test_apply_refuses_unhealthy_build_before_touching_the_gui(tmp_path):
    ev = []
    ok = A.apply_staged(tmp_path / "app", TIP, wait_pid=42, stage_root=_stage_dir(tmp_path),
                        alive=lambda p: ev.append("alive") or False, sleep=lambda s: None,
                        install=lambda *a: ev.append("install"), launch_app=lambda i: ev.append("launch"),
                        probe_fn=lambda _stage: False, log=lambda m: None)
    assert not ok and ev == []


def test_apply_rejects_bad_sha_and_missing_stage_and_relaunches_after_failed_install(tmp_path):
    assert not A.apply_staged(tmp_path, "nope", stage_root=tmp_path, log=lambda m: None)
    assert not A.apply_staged(tmp_path, TIP, stage_root=tmp_path / "none", log=lambda m: None)
    ev = []
    ok = A.apply_staged(tmp_path / "app", TIP, stage_root=_stage_dir(tmp_path), install=lambda *a: False,
                        launch_app=lambda i: ev.append("launch"), probe_fn=lambda _s: True,
                        require_ci=False,
                        log=lambda m: None)
    assert not ok and ev == ["launch"]


def test_pid_alive_sees_this_process_and_a_dead_one():
    assert A.pid_alive(os.getpid())
    assert not A.pid_alive(2 ** 22 + 12345)


def test_forward_only_guard_blocks_downgrade_and_allows_unknown(tmp_path):
    ok = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")    # noqa: E731
    bad = lambda cmd, **kw: (_ for _ in ()).throw(subprocess.CalledProcessError(1, cmd))   # noqa: E731
    assert A.is_forward(tmp_path, None, TIP, run=bad)
    assert A.is_forward(tmp_path, "b" * 40, TIP, run=ok)
    assert not A.is_forward(tmp_path, "b" * 40, TIP, run=bad)


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_install_build_runs_bootstrap_with_install_dir_and_verifies(monkeypatch, tmp_path):
    import types
    seen = {}
    monkeypatch.setitem(sys.modules, "checkout_refresh", types.SimpleNamespace(
        installed_revision=lambda root: TIP if seen.get("ran") else "b" * 40))
    monkeypatch.setattr(A, "is_forward", lambda *a, **k: True)

    def run(cmd, **kw):
        seen["cmd"], seen["ran"] = cmd, True
        return subprocess.CompletedProcess(cmd, 0)
    assert A.install_build(tmp_path / "app", tmp_path / "stage", TIP, run=run)
    cmd = [c for c in seen["cmd"] if c not in ("-n", "10") and not c.endswith("/nice")]
    assert cmd[1].endswith("stage/setup/bootstrap.py")
    assert ["--yes", "--no-shortcuts", "--install-dir", str(tmp_path / "app")] == cmd[4:8]


@pytest.mark.parametrize("pin_state", ["pinned", "malformed", "unreadable", "empty"])
def test_install_build_preserves_shared_runtime_while_playback_pin_exists(
        monkeypatch, tmp_path, pin_state):
    import managed_retire

    installed = tmp_path / "app"
    pins = installed / managed_retire.PIN_DIRECTORY
    pins.mkdir(parents=True)
    if pin_state == "pinned":
        (pins / ("b" * 40)).touch()
    elif pin_state == "malformed":
        (pins / "bad-pin").touch()
    elif pin_state == "unreadable":
        def unreadable(_):
            raise PermissionError("pin directory unavailable")
        monkeypatch.setattr(managed_retire, "pinned_generations", unreadable)

    import checkout_refresh
    calls, messages = [], []
    monkeypatch.setattr(A, "target_name", lambda: "linux")
    monkeypatch.setattr(A, "is_forward", lambda *a: True)
    monkeypatch.setattr(checkout_refresh, "installed_revision",
                        lambda _: TIP if calls else "b" * 40)

    def bootstrap(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    ok = A.install_build(installed, tmp_path / "stage", TIP,
                         run=bootstrap, log=messages.append)
    assert ok is (pin_state == "empty")
    assert bool(calls) is ok
    if not ok:
        assert any("deferred" in line for line in messages)


def test_pinned_runtime_does_not_block_already_installed_noop(monkeypatch, tmp_path):
    import checkout_refresh
    import managed_retire

    pins = tmp_path / managed_retire.PIN_DIRECTORY
    pins.mkdir()
    (pins / ("b" * 40)).touch()
    monkeypatch.setattr(A, "target_name", lambda: "linux")
    monkeypatch.setattr(checkout_refresh, "installed_revision", lambda _: TIP)
    assert A.install_build(tmp_path, tmp_path / "stage", TIP,
                           run=lambda *a, **k: pytest.fail("no bootstrap for current build"))


def test_background_work_runs_below_normal_priority():
    cmd, extra = A._lower(["git", "x"])
    if os.name == "nt":
        assert extra == {"creationflags": 0x00004000}
    else:
        assert cmd[-2:] == ["git", "x"] and ("-n" in cmd or cmd == ["git", "x"]) and "preexec_fn" not in extra


# Regression: the service must not confuse files on disk with the live primary.
def test_current_disk_does_not_hide_stale_running_build(tmp_path):
    action, events, _ = _cycle(tmp_path, facts={"installed_commit": TIP})
    assert action == "start" and events[-1] == ("apply", TIP)


def test_unknown_live_identity_is_not_reported_current(tmp_path):
    action, events, _ = _cycle(tmp_path, facts={"running_commit": None, "installed_commit": TIP})
    assert action == "start" and events[-1] == ("apply", TIP)


def test_quit_timeout_clears_intent_and_never_installs(monkeypatch, tmp_path):
    st = _fake_world(monkeypatch, tmp_path, [111])

    def quit_app():
        raise subprocess.TimeoutExpired("quit", 5)

    assert not A.handoff_and_install(tmp_path, tmp_path / "s", TIP, quit_app=quit_app, timeout=0,
                                     install=lambda *a: st["events"].append("install"),
                                     launch_app=lambda i: st["events"].append("launch"))
    assert st["events"] == []
    assert st["intent"] == [("write", 111), ("clear",)]


def test_dbus_quit_targets_unique_owner_and_checks_pid(monkeypatch):
    import types
    monkeypatch.setitem(sys.modules, "launch", types.SimpleNamespace(
        app_identity=lambda: ("local.cast-control", "/local/cast_control")))
    run = _fake(lambda cmd: "(':1.42',)\n" if "org.freedesktop.DBus.GetNameOwner" in cmd
                else "(uint32 111,)\n" if "org.freedesktop.DBus.GetConnectionUnixProcessID" in cmd
                else "()")
    assert A.request_primary_quit(111, run=run)
    assert run.calls[-1][-4:] == ["org.gtk.Actions.Activate", "quit", "[]", "{}"]
    assert ":1.42" in run.calls[-1]
    assert not A.request_primary_quit(112, run=run)
    assert run.calls[-1][-2:] == ["org.freedesktop.DBus.GetConnectionUnixProcessID", ":1.42"]


def test_live_build_receipt_is_bound_to_pid_birth_and_install(tmp_path):
    import pytest
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux /proc identity contract")
    import version
    proc = tmp_path / "proc"
    (proc / "sys/kernel/random").mkdir(parents=True)
    (proc / "sys/kernel/random/boot_id").write_text("boot-one")
    (proc / "111").mkdir()
    stat = proc / "111/stat"
    stat.write_text("111 (name with ) spaces) S " + "0 " * 18 + "1234")
    cache, root = tmp_path / "cache", tmp_path / "install"
    assert version.publish_live_revision(cache, root=root, revision=TIP, pid=111, proc=proc)
    assert version.live_revision(cache, 111, root, proc=proc) == TIP
    assert version.live_revision(cache, 111, root / "other", proc=proc) is None
    assert version.live_revision(cache, 112, root, proc=proc) is None
    stat.write_text("111 (name) S " + "0 " * 18 + "5678")
    assert version.live_revision(cache, 111, root, proc=proc) is None


def test_gather_facts_uses_live_receipt_not_disk(monkeypatch, tmp_path):
    import types
    import version
    disk, running = TIP, "b" * 40
    monkeypatch.setitem(sys.modules, "checkout_refresh", types.SimpleNamespace(
        installed_revision=lambda root: disk))
    monkeypatch.setitem(sys.modules, "launch", types.SimpleNamespace(gui_instances=lambda **kw: [111]))
    monkeypatch.setitem(sys.modules, "paths", types.SimpleNamespace(cache_dir=lambda: tmp_path))
    monkeypatch.setattr(version, "live_revision", lambda *a: running)
    monkeypatch.setitem(sys.modules, "portal_uploads", types.SimpleNamespace(default_upload_root=lambda: tmp_path))
    assert A.gather_facts(tmp_path)["running_commit"] == running
    monkeypatch.setitem(sys.modules, "launch", types.SimpleNamespace(gui_instances=lambda **kw: []))
    assert A.gather_facts(tmp_path)["running_commit"] == disk


def test_already_installed_tip_does_not_reinstall(monkeypatch, tmp_path):
    import types
    monkeypatch.setitem(sys.modules, "checkout_refresh", types.SimpleNamespace(
        installed_revision=lambda root: TIP))
    def forbidden(*a, **kw):
        raise AssertionError("must not reinstall the current disk build")
    monkeypatch.setattr(A, "target_name", lambda: "linux")
    assert A.install_build(tmp_path, tmp_path / "stage", TIP, run=forbidden)


def test_activation_requires_exact_live_ack(monkeypatch, tmp_path):
    import version
    st = _fake_world(monkeypatch, tmp_path, [111])
    current = {"revision": "b" * 40}
    monkeypatch.setattr(version, "live_revision", lambda *a: current["revision"])
    assert not A.await_live_build(tmp_path, TIP, timeout=0)
    current["revision"] = TIP
    assert A.await_live_build(tmp_path, TIP, timeout=0)
    st["pids"].append(222)
    assert not A.await_live_build(tmp_path, TIP, timeout=0)


def test_stage_reuse_rejects_modified_checkout_without_deleting_it(tmp_path):
    stage = tmp_path / TIP[:12]
    stage.mkdir()
    keep = stage / "keep"
    keep.write_text("changed", encoding="utf-8")
    runner = _fake(lambda cmd: TIP if "rev-parse" in cmd else
                   " M keep" if "status" in cmd else "N")
    import pytest
    with pytest.raises(A.StageError, match="local changes"):
        A.stage_candidate(tmp_path, TIP, run=runner)
    assert keep.read_text(encoding="utf-8") == "changed"
    assert not any("clone" in cmd for cmd in runner.calls)


def test_new_stage_does_not_borrow_download_cache_objects(tmp_path):
    runner = _clone_runner(TIP)
    A.stage_candidate(tmp_path, TIP, run=runner)
    clone = next(cmd for cmd in runner.calls if "clone" in cmd and "--bare" not in cmd)
    assert "--shared" not in clone


def test_cycle_rechecks_live_safety_after_staging(tmp_path):
    import pytest
    initial = dict(running_commit="b" * 40, primaries=1, playback=False,
                   handoff_ok=False, transfers=False)
    for change in ({"playback": True}, {"transfers": True}, {"primaries": 2},
                   {"transfers": None}):
        current = initial.copy()

        def stage(root, tip):
            current.update(change)
            return root / tip[:12]

        action = A.run_once(
            tmp_path, stage_root=tmp_path / "stage", facts=lambda _: current.copy(),
            flip=lambda *_: pytest.fail("unsafe flip"),
            apply=lambda *_: pytest.fail("unsafe install"),
            tip_fn=lambda: TIP, stage_fn=stage, verdict_fn=lambda _: True,
            probe_fn=lambda _stage: True, log=lambda _: None)
        assert action == "wait"


def test_cycle_does_not_flip_if_another_update_finished_during_download(tmp_path):
    import pytest
    state = dict(running_commit="b" * 40, primaries=1, playback=False,
                 handoff_ok=False, transfers=False)

    def stage(root, tip):
        state["running_commit"] = tip
        return root / tip[:12]

    assert A.run_once(
        tmp_path, stage_root=tmp_path / "stage", facts=lambda _: state.copy(),
        flip=lambda *_: pytest.fail("duplicate flip"),
        apply=lambda *_: pytest.fail("duplicate install"),
        tip_fn=lambda: TIP, stage_fn=stage, probe_fn=lambda _stage: True,
        log=lambda _: None) == "none"



def test_timer_health_probe_uses_installed_venv_when_stage_has_none(tmp_path, monkeypatch):
    import managed_probe
    stage = tmp_path / "stage"
    (stage / "src").mkdir(parents=True)
    (stage / "src" / "cast_control.py").write_text("pass\n", encoding="utf-8")
    installed = tmp_path / "installed"
    runtime = installed / ".venv" / "bin" / "python"
    runtime.parent.mkdir(parents=True)
    runtime.touch()
    seen = []

    def probe(candidate, *, fallback_python=None):
        seen.append((candidate, fallback_python))
        return fallback_python == runtime

    monkeypatch.setattr(managed_probe, "default_probe", probe)
    assert A.health_probe(stage, installed=installed,
                          run=lambda *a, **k: subprocess.CompletedProcess(a, 0))
    assert seen == [(stage, runtime)]
    runtime.unlink()
    assert not A.health_probe(stage, installed=installed,
                              run=lambda *a, **k: subprocess.CompletedProcess(a, 0))


def test_latest_qualified_tip_prefers_newest_green_first_parent(tmp_path, monkeypatch):
    installed, green, pending, failed, side = ("a" * 40, "b" * 40, "c" * 40, "d" * 40, "e" * 40)
    monkeypatch.setattr(A, "_sync_cache", lambda *args: tmp_path)
    monkeypatch.setattr(A, "_first_parent_history",
                        lambda *args: [failed, pending, green, installed])
    monkeypatch.setattr(A, "is_forward", lambda *args, **kw: args[1:] == (installed, green))
    payload = {"workflow_runs": [
        {"head_sha": sha, "status": "completed", "conclusion": "success"}
        for sha in (side, green)]}
    assert A.latest_qualified_tip(tmp_path, installed, tip_fn=lambda: failed,
                                 verdict_fn=lambda sha: sha == green,
                                 fetch=lambda _: payload) == green
    # A historical success hint is not itself a current verdict.
    assert A.latest_qualified_tip(tmp_path, installed, tip_fn=lambda: failed,
                                 verdict_fn=lambda _: False,
                                 fetch=lambda _: payload) == failed


def test_latest_qualified_tip_does_not_choose_older_or_divergent_release(tmp_path, monkeypatch):
    installed, older, tip = "a" * 40, "b" * 40, "c" * 40
    monkeypatch.setattr(A, "_sync_cache", lambda *args: tmp_path)
    monkeypatch.setattr(A, "_first_parent_history", lambda *args: [tip, installed, older])
    payload = {"workflow_runs": [{"head_sha": older, "status": "completed", "conclusion": "success"}]}
    assert A.latest_qualified_tip(tmp_path, installed, tip_fn=lambda: tip,
                                 verdict_fn=lambda sha: sha == older,
                                 fetch=lambda _: payload) == tip


def test_latest_qualified_tip_uses_https_history_when_nice_reports_missing_git(tmp_path, monkeypatch):
    import managed_fetch

    installed, green, pending = "b" * 40, "c" * 40, "d" * 40
    cache = tmp_path / ".cache.git"
    cache.mkdir()
    marker = cache / "HEAD"
    marker.write_text("ref: refs/heads/develop\n", encoding="utf-8")
    monkeypatch.setattr(A, "_lower", lambda cmd: (["nice", "-n", "10", *cmd], {}))
    monkeypatch.setattr(managed_fetch, "recent_history", lambda _: [pending, green, installed])
    monkeypatch.setattr(managed_fetch, "is_forward", lambda *revs: revs == (installed, green))
    run = _fake(lambda cmd: subprocess.CalledProcessError(127, cmd))

    assert A.latest_qualified_tip(tmp_path, installed, tip_fn=lambda: pending,
                                 verdict_fn=lambda sha: sha == green,
                                 fetch=lambda _: _runs(head_sha=green), run=run) == green
    assert marker.is_file()
    assert len(run.calls) == 1


def test_stage_can_pin_recent_first_parent_when_develop_advances(tmp_path):
    newer = "c" * 40

    def out(cmd):
        if "clone" in cmd:
            Path(cmd[-1]).mkdir(parents=True)
        if "rev-list" in cmd:
            return newer + "\n" + TIP
        if "rev-parse" in cmd:
            return TIP
        if "log" in cmd:
            return "N"
        return ""

    path = A.stage_candidate(tmp_path, TIP, run=_fake(out))
    assert path == tmp_path / TIP[:12]


def test_handoff_does_not_quit_when_rollback_snapshot_fails(monkeypatch, tmp_path):
    import types
    st = _fake_world(monkeypatch, tmp_path, [111])
    monkeypatch.setitem(sys.modules, "checkout_refresh", types.SimpleNamespace(
        installed_revision=lambda _root: "b" * 40))
    monkeypatch.setattr(A, "snapshot_install", lambda *a, **kw: None)
    assert not A.handoff_and_install(
        tmp_path, tmp_path / "s", TIP,
        quit_app=lambda: st["events"].append("quit"),
        install=lambda *a: st["events"].append("install"),
        launch_app=lambda _i: st["events"].append("launch"), log=lambda _m: None)
    assert st["events"] == [] and st["intent"] == [] and st["pids"] == [111]


def test_validate_staged_requires_known_revision_and_forward_ancestry(tmp_path, monkeypatch):
    installed = "b" * 40
    checks = []
    monkeypatch.setattr(A, "_verify_stage", lambda stage, tip, run: checks.append((stage, tip)))
    monkeypatch.setattr(A, "is_forward", lambda *a, **kw: False)
    assert not A.validate_staged(tmp_path, TIP, None)
    assert not checks
    assert not A.validate_staged(tmp_path, TIP, installed)
    assert checks == [(tmp_path, TIP)]
    monkeypatch.setattr(A, "is_forward", lambda *a, **kw: True)
    monkeypatch.setattr(A, "revision_version", lambda *a, **kw: (2, 3, 100))
    assert A.validate_staged(tmp_path, TIP, installed)


def test_apply_refuses_changed_stage_before_waiting(tmp_path):
    ev = []
    assert not A.apply_staged(tmp_path / "app", TIP, wait_pid=42,
                              stage_root=_stage_dir(tmp_path), probe_fn=lambda _: True,
                              validate_fn=lambda *_: False,
                              alive=lambda _: ev.append("wait") or False,
                              install=lambda *_: ev.append("install"),
                              launch_app=lambda _: ev.append("launch"))
    assert not ev


def test_update_lock_is_distinct_from_copy_lock_and_released(tmp_path):
    import install_location
    import pytest
    root = tmp_path / "app"
    with install_location.update_lock(root):
        with pytest.raises(install_location.InstallBusy):
            with install_location.update_lock(root):
                pass
        with install_location._transaction_lock(root):
            pass
    with install_location.update_lock(root):
        pass


def test_helper_acknowledges_only_after_preflight(tmp_path):
    ev = []
    assert not A.apply_staged(tmp_path / "app", TIP, wait_pid=42,
                              stage_root=_stage_dir(tmp_path),
                              probe_fn=lambda _: True, validate_fn=lambda *_: False,
                              ready=lambda: ev.append("ready"),
                              alive=lambda _: ev.append("wait") or False)
    assert not ev


def test_helper_acknowledges_before_waiting(tmp_path):
    ev = []
    assert A.apply_staged(tmp_path / "app", TIP, wait_pid=42,
                          stage_root=_stage_dir(tmp_path), probe_fn=lambda _: True,
                          ready=lambda: ev.append("ready"),
                          alive=lambda _: ev.append("wait") or False,
                          install=lambda *_: ev.append("install") or True,
                          launch_app=lambda _: ev.append("launch"), require_ci=False)
    assert ev == ["ready", "wait", "install", "launch"]


def test_cycle_rechecks_activity_after_verdict_and_final_validation(tmp_path):
    import pytest
    for slow_check in ("verdict", "validation"):
        for activity in ({"playback": True}, {"transfers": True}, {"primaries": 2}):
            state = dict(running_commit="b" * 40, primaries=1, playback=False,
                         handoff_ok=False, transfers=False)

            def check(which):
                if slow_check == which:
                    state.update(activity)
                return True

            assert A.run_once(
                tmp_path, stage_root=tmp_path / "stage", facts=lambda _: state.copy(),
                flip=lambda *_: pytest.fail("unsafe flip"),
                apply=lambda *_: pytest.fail("unsafe install"),
                tip_fn=lambda: TIP, stage_fn=lambda root, tip: root / tip[:12],
                verdict_fn=lambda _: check("verdict"), probe_fn=lambda _: True,
                validate_fn=lambda *_: check("validation"), log=lambda _: None) == "wait"


def test_failed_candidate_spawn_recovers_previous_sources(tmp_path, monkeypatch):
    import types
    previous = "b" * 40
    installed = _install_tree(tmp_path / "app", previous)
    snapshot = A.snapshot_install(installed, tmp_path / "cache")
    (installed / "src" / ".smoothcast-build").write_text(TIP + "\n", encoding="ascii")
    (installed / "src" / "app.py").write_text("new\n", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "launch", types.SimpleNamespace(gui_instances=lambda **_: []))
    monkeypatch.setattr(A, "target_name", lambda: "linux")
    calls = []

    def spawn(root):
        calls.append(root)
        if len(calls) == 1:
            raise OSError("spawn failed")

    monkeypatch.setattr(A, "relaunch", spawn)
    monkeypatch.setattr(A, "await_live_build", lambda _root, sha, **_: sha == previous)
    assert not A._launch_after_install(installed, TIP, previous, snapshot, True, None)
    assert calls == [installed, installed]
    assert (installed / "src" / "app.py").read_text(encoding="utf-8") == "old\n"
    assert A._snapshot_revision(installed) == previous


def test_failed_rollback_spawn_reports_failure_without_raising(tmp_path, monkeypatch):
    import types
    previous = "b" * 40
    installed = _install_tree(tmp_path / "app", previous)
    snapshot = A.snapshot_install(installed, tmp_path / "cache")
    (installed / "src" / ".smoothcast-build").write_text(TIP + "\n", encoding="ascii")
    monkeypatch.setitem(sys.modules, "launch", types.SimpleNamespace(gui_instances=lambda **_: []))
    monkeypatch.setattr(A, "await_live_build", lambda *a, **kw: False)

    def fail(_root):
        raise OSError("spawn failed")

    monkeypatch.setattr(A, "relaunch", fail)
    messages = []
    assert not A._verify_or_rollback(installed, TIP, previous, snapshot, log=messages.append)
    assert A._snapshot_revision(installed) == previous
    assert any("relaunch failed" in message for message in messages)


def test_failed_install_restores_sources_before_launch(tmp_path, monkeypatch):
    import types
    previous = "b" * 40
    installed = _install_tree(tmp_path / "app", previous)
    snapshot = A.snapshot_install(installed, tmp_path / "cache")
    (installed / "src" / ".smoothcast-build").write_text(TIP + "\n", encoding="ascii")
    (installed / "src" / "app.py").write_text("partial\n", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "launch", types.SimpleNamespace(gui_instances=lambda **_: []))
    calls = []

    def launch(root):
        calls.append(A._snapshot_revision(root))
        assert (root / "src" / "app.py").read_text(encoding="utf-8") == "old\n"

    assert not A._launch_after_install(installed, TIP, previous, snapshot, False, launch)
    assert calls == [previous]


def test_failed_install_does_not_launch_if_restoration_fails(tmp_path, monkeypatch):
    import types
    monkeypatch.setitem(sys.modules, "launch", types.SimpleNamespace(gui_instances=lambda **_: []))
    monkeypatch.setattr(A, "restore_install", lambda *a, **kw: False)
    calls = []
    assert not A._launch_after_install(tmp_path, TIP, "b" * 40, tmp_path / "snapshot",
                                       False, calls.append)
    assert not calls


def test_idle_install_failure_restores_without_launch(tmp_path, monkeypatch):
    import types
    previous = "b" * 40
    installed = _install_tree(tmp_path / "app", previous)
    monkeypatch.setitem(sys.modules, "launch", types.SimpleNamespace(gui_instances=lambda **_: []))
    monkeypatch.setitem(sys.modules, "paths", types.SimpleNamespace(cache_dir=lambda: tmp_path / "cache"))

    def fail(root, stage, tip, **kw):
        (root / "src" / "app.py").write_text("partial\n", encoding="utf-8")
        (root / "src" / ".smoothcast-build").write_text(tip + "\n", encoding="ascii")
        return False

    monkeypatch.setattr(A, "install_build", fail)
    assert not A.install_idle(installed, tmp_path / "stage", TIP)
    assert A._snapshot_revision(installed) == previous
    assert (installed / "src" / "app.py").read_text(encoding="utf-8") == "old\n"


def test_idle_install_defers_if_primary_starts_during_snapshot(tmp_path, monkeypatch):
    import types
    import pytest
    installed = _install_tree(tmp_path / "app", "b" * 40)
    pids = iter([[], [123]])
    monkeypatch.setitem(sys.modules, "launch", types.SimpleNamespace(gui_instances=lambda **_: next(pids)))
    monkeypatch.setitem(sys.modules, "paths", types.SimpleNamespace(cache_dir=lambda: tmp_path / "cache"))
    monkeypatch.setattr(A, "install_build", lambda *a, **kw: pytest.fail("live primary"))
    assert not A.install_idle(installed, tmp_path / "stage", TIP)


def test_manual_apply_defers_if_replacement_primary_is_running(tmp_path):
    import pytest
    assert not A.apply_staged(
        tmp_path / "app", TIP, wait_pid=42, stage_root=_stage_dir(tmp_path),
        probe_fn=lambda _: True, alive=lambda _: False, primaries=lambda: [43],
        install=lambda *_: pytest.fail("must not install under replacement primary"),
        launch_app=lambda _: pytest.fail("must not launch"))


def test_manual_apply_defers_if_process_discovery_fails(tmp_path):
    import pytest

    def unknown():
        raise OSError("process discovery failed")

    assert not A.apply_staged(
        tmp_path / "app", TIP, wait_pid=42, stage_root=_stage_dir(tmp_path),
        probe_fn=lambda _: True, alive=lambda _: False, primaries=unknown,
        install=lambda *_: pytest.fail("must not install with unknown process state"),
        launch_app=lambda _: pytest.fail("must not launch"))


# ---- managed generations in the installer path (#581) ---------------------------------------

_ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1"}


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false", *args],
                          check=True, capture_output=True, text=True, env=_ENV)


def _candidate_repo(tmp_path):
    repo = tmp_path / "candidate"
    repo.mkdir()
    (repo / "src").mkdir()
    (repo / "src" / "cast_control.py").write_text("# app\n", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "develop")
    # Match the updater's isolated Git configuration on Windows and POSIX.
    # Python text writes may contain CRLF on Windows; the local policy must
    # be identical when committing and when verifying the clean staged tree.
    _git(repo, "config", "--local", "core.autocrlf", "false")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "one")
    return repo, _git(repo, "rev-parse", "HEAD").stdout.strip()


def _managed_install(tmp_path):
    import managed_probe
    assert managed_probe is not None
    installed = tmp_path / "installed"
    installed.mkdir(mode=0o700)
    runtime = installed / ".venv" / "bin" / "python"
    runtime.parent.mkdir(parents=True)
    runtime.write_bytes(b"#!/bin/sh\nexit 0\n")
    return installed, runtime


def _green_probe(monkeypatch):
    import managed_probe
    monkeypatch.setattr(managed_probe, "default_probe", lambda _release, **_kw: True)


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_install_generation_stages_and_activates_on_the_shared_runtime(tmp_path, monkeypatch):
    import managed_activation
    repo, tip = _candidate_repo(tmp_path)
    installed, runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    assert A.install_generation(installed, repo, tip, log=lambda _m: None)
    release = installed / "releases" / tip
    assert (release / "src" / "cast_control.py").is_file()
    active = managed_activation.read_active(installed)
    assert active["current"] == tip and active["runtime"]["python"] == str(runtime)
    assert not (installed / "src").exists()  # the flat tree is never touched


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_install_generation_preserves_flat_install_and_user_state(tmp_path, monkeypatch):
    import managed_activation

    repo, tip = _candidate_repo(tmp_path)
    installed, runtime = _managed_install(tmp_path)
    # Model an existing A installation and user data before staging candidate B.
    flat_source = installed / "src"
    flat_source.mkdir()
    (flat_source / "cast_control.py").write_bytes(b"# running build A\n")
    (flat_source / ".smoothcast-build").write_text("a" * 40 + "\n", encoding="ascii")
    user_state = tmp_path / "user-state" / "settings.json"
    user_state.parent.mkdir()
    user_state.write_bytes(b'{"volume": 0.4, "queue": ["private"]}\n')
    flat_before = {path.relative_to(flat_source): path.read_bytes()
                   for path in flat_source.rglob("*") if path.is_file()}
    runtime_before = runtime.read_bytes()
    user_state_before = user_state.read_bytes()
    _green_probe(monkeypatch)

    assert A.install_generation(installed, repo, tip, log=lambda _m: None)

    release = installed / "releases" / tip
    assert (release / "src" / "cast_control.py").read_bytes() == b"# app\n"
    assert (release / "src" / ".smoothcast-build").read_text().splitlines()[0] == tip
    assert {path.relative_to(flat_source): path.read_bytes()
            for path in flat_source.rglob("*") if path.is_file()} == flat_before
    assert runtime.read_bytes() == runtime_before
    assert user_state.read_bytes() == user_state_before
    active = managed_activation.read_active(installed)
    assert active["current"] == tip
    assert active["runtime"]["python"] == str(runtime)


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_install_generation_is_idempotent_for_the_active_generation(tmp_path, monkeypatch):
    import managed_activation
    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    assert A.install_generation(installed, repo, tip, log=lambda _m: None)
    before = managed_activation.read_active(installed)
    assert A.install_generation(installed, repo, tip, log=lambda _m: None)
    assert managed_activation.read_active(installed) == before  # no second switch


def test_install_generation_refuses_without_a_runtime(tmp_path):
    repo, tip = _candidate_repo(tmp_path)
    installed = tmp_path / "installed"
    installed.mkdir(mode=0o700)
    assert not A.install_generation(installed, repo, tip, log=lambda _m: None)
    assert not (installed / "releases").exists()


def test_install_update_uses_the_bootstrap_installer_when_managed_refuses(tmp_path, monkeypatch):
    import managed_probe
    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    monkeypatch.setattr(managed_probe, "default_probe", lambda _release, **_kw: False)
    calls = []
    monkeypatch.setattr(A, "install_build", lambda i, s, t, **kw: calls.append(t) or True)
    assert A.install_update(installed, repo, tip, log=lambda _m: None)
    assert calls == [tip]
    assert not (installed / "active.json").exists()  # the refused switch never happened


def test_install_update_falls_back_when_managed_raises(tmp_path, monkeypatch):
    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)

    def boom(*_a, **_kw):
        raise RuntimeError("managed exploded")

    monkeypatch.setattr(A, "install_generation", boom)
    calls = []
    monkeypatch.setattr(A, "install_build", lambda i, s, t, **kw: calls.append(t) or True)
    assert A.install_update(installed, repo, tip, log=lambda _m: None)
    assert calls == [tip]


def test_install_update_keeps_the_flat_build_when_already_current(tmp_path, monkeypatch):
    import pytest
    tip = "a" * 40
    installed = tmp_path / "installed"
    (installed / "src").mkdir(parents=True)
    (installed / "src" / ".smoothcast-build").write_text(tip + "\n", encoding="ascii")
    monkeypatch.setattr(A, "install_generation",
                        lambda *a, **kw: pytest.fail("already flat-current"))
    assert A.install_update(installed, tmp_path / "stage", tip, log=lambda _m: None)


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_managed_running_commit_and_launched_app(tmp_path, monkeypatch):
    repo, tip = _candidate_repo(tmp_path)
    installed, runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    assert A.managed_running_commit(installed) is None
    assert A.launched_app(installed) == installed / "src" / "cast_control.py"
    assert A.install_generation(installed, repo, tip, log=lambda _m: None)
    assert A.managed_running_commit(installed) == tip
    assert A.launched_app(installed) == installed / "releases" / tip / "src" / "cast_control.py"
    runtime.write_bytes(b"#!/bin/sh\n# replaced\n")  # a moved/replaced runtime means the flat tree
    assert A.managed_running_commit(installed) is None
    assert A.launched_app(installed) == installed / "src" / "cast_control.py"


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_gather_facts_reports_the_managed_generation_when_idle(tmp_path, monkeypatch):
    import types
    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    assert A.install_generation(installed, repo, tip, log=lambda _m: None)
    monkeypatch.setitem(sys.modules, "launch",
                        types.SimpleNamespace(gui_instances=lambda **kw: []))
    monkeypatch.setitem(sys.modules, "paths",
                        types.SimpleNamespace(cache_dir=lambda: tmp_path / "cache"))
    monkeypatch.setitem(sys.modules, "portal_uploads",
                        types.SimpleNamespace(default_upload_root=lambda: tmp_path))
    monkeypatch.setitem(sys.modules, "checkout_refresh",
                        types.SimpleNamespace(installed_revision=lambda root: None))
    facts = A.gather_facts(installed)
    assert facts["running_commit"] == tip and facts["primaries"] == 0


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_failed_managed_switch_is_rolled_back_explicitly(tmp_path, monkeypatch):
    import types
    import managed_activation
    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    assert A.install_generation(installed, repo, tip, log=lambda _m: None)
    assert managed_activation.read_active(installed)["current"] == tip
    events = []
    monkeypatch.setattr(A, "await_live_build", lambda *a, **kw: False)
    monkeypatch.setattr(A, "relaunch", lambda i: events.append("relaunch"))
    monkeypatch.setitem(sys.modules, "launch", types.SimpleNamespace(gui_instances=lambda **kw: []))
    assert A._verify_or_rollback(installed, tip, previous=None, snapshot=None,
                                 log=lambda _m: None) is False
    assert events == ["relaunch"]
    assert managed_activation.read_active(installed)["current"] is None  # back to the flat install
    assert managed_activation.pending_transaction(installed) is None


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_rollback_managed_switch_ignores_other_commits(tmp_path, monkeypatch):
    import managed_activation
    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    assert A.install_generation(installed, repo, tip, log=lambda _m: None)
    assert A.rollback_managed_switch(installed, "b" * 40, log=lambda _m: None) is False
    assert managed_activation.read_active(installed)["current"] == tip
    assert A.rollback_managed_switch(installed, tip, log=lambda _m: None) is True
    assert managed_activation.read_active(installed)["current"] is None


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_failed_managed_switch_keeps_state_when_a_node_is_running(tmp_path, monkeypatch):
    import types
    import managed_activation
    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    assert A.install_generation(installed, repo, tip, log=lambda _m: None)
    monkeypatch.setattr(A, "await_live_build", lambda *a, **kw: False)
    monkeypatch.setitem(sys.modules, "launch", types.SimpleNamespace(gui_instances=lambda **kw: [123]))
    assert A._verify_or_rollback(installed, tip, previous=None, snapshot=None,
                                 log=lambda _m: None) is False
    assert managed_activation.read_active(installed)["current"] == tip  # may still confirm late
    assert managed_activation.pending_transaction(installed) is not None


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_defer_managed_switch_requires_the_next_primary_to_acknowledge(tmp_path, monkeypatch):
    """The installer cannot stand in for the new primary's health receipt."""
    import managed_activation
    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    assert A.install_generation(installed, repo, tip, log=lambda _m: None)
    assert managed_activation.read_active(installed)["current"] == tip
    assert A.defer_managed_switch(installed, tip, log=lambda _m: None) is True
    assert managed_activation._load_journal(installed)["state"] == "awaiting_launch"

    # An idle install remains pending, not falsely acknowledged or rolled back.
    future = time.time() + 10_000
    assert managed_activation.recover(installed, clock=lambda: future) == "awaiting_launch"
    assert managed_activation.read_active(installed)["current"] == tip


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_defer_managed_switch_ignores_other_commits(tmp_path, monkeypatch):
    import managed_activation
    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    assert A.install_generation(installed, repo, tip, log=lambda _m: None)
    assert A.defer_managed_switch(installed, "b" * 40, log=lambda _m: None) is False
    assert managed_activation._load_journal(installed)["state"] == "switched"


def test_defer_managed_switch_is_a_noop_without_a_pending_switch(tmp_path):
    installed = tmp_path / "installed"
    installed.mkdir()
    assert A.defer_managed_switch(installed, "a" * 40, log=lambda _m: None) is None


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_idle_install_waits_for_a_primary_before_commit(tmp_path, monkeypatch):
    import types
    import managed_activation
    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    # The relaunch is the daemon's job (covered elsewhere); this test only pins the commit wait.
    monkeypatch.setattr(A, "relaunch_after_update", lambda *a, **k: True)
    monkeypatch.setitem(sys.modules, "launch", types.SimpleNamespace(gui_instances=lambda **kw: []))
    monkeypatch.setitem(sys.modules, "paths", types.SimpleNamespace(cache_dir=lambda: tmp_path / "cache"))
    monkeypatch.setitem(sys.modules, "checkout_refresh",
                        types.SimpleNamespace(installed_revision=lambda _root: None))
    assert A.install_idle(installed, repo, tip, log=lambda _m: None) is True
    assert managed_activation.read_active(installed)["current"] == tip
    assert managed_activation._load_journal(installed)["state"] == "awaiting_launch"
    future = time.time() + 10_000
    assert managed_activation.recover(installed, clock=lambda: future) == "awaiting_launch"
    journal = managed_activation.pending_transaction(installed)
    managed_activation.adopt_for_launch(installed, journal["txn"], tip,
                                        clock=lambda: future)
    managed_activation.acknowledge(installed, journal["txn"], tip, clock=lambda: future)
    assert managed_activation.read_active(installed)["current"] == tip


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_daemon_started_during_idle_switch_keeps_the_switch_pending(tmp_path, monkeypatch):
    """#9351: a daemon started mid-switch is the old build; no relaunch is claimed."""
    import types
    import managed_activation
    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    daemon, launched, lines = [], [], []
    monkeypatch.setitem(sys.modules, "launch",
                        types.SimpleNamespace(gui_instances=lambda **_kw: list(daemon)))
    monkeypatch.setitem(sys.modules, "paths", types.SimpleNamespace(cache_dir=lambda: tmp_path / "cache"))
    monkeypatch.setitem(sys.modules, "checkout_refresh",
                        types.SimpleNamespace(installed_revision=lambda _root: None))
    monkeypatch.setattr(A, "relaunch", lambda *_a, **_k: launched.append(1))
    monkeypatch.setattr(A, "reap_stale_launchers", lambda *_a, **_k: [])
    monkeypatch.setattr(A, "_launcher_pids", lambda *_a, **_k: [])
    real_install = A.install_update

    def install_while_daemon_starts(*a, **k):
        daemon.append(4_000_001)  # above pid_max: never a real process
        return real_install(*a, **k)

    monkeypatch.setattr(A, "install_update", install_while_daemon_starts)
    assert A.install_idle(installed, repo, tip, log=lines.append) is True
    assert not launched
    assert "relaunch" not in "\n".join(lines) and "restart it" in lines[-1]
    assert managed_activation.activation_outcome(installed) == ("awaiting_launch", tip)

    daemon.clear()  # once it has quit, the pending generation still comes up
    assert A.resume_pending_launch(installed, tip, log=lines.append) is True
    assert launched == [1]


def test_second_managed_update_targets_running_generation(monkeypatch, tmp_path):
    """The first managed switch leaves the original flat executable in place."""
    import types

    st = _fake_world(monkeypatch, tmp_path, [111])
    active = "b" * 40
    selected = tmp_path / "releases" / active / "src" / "cast_control.py"
    monkeypatch.setattr(A, "managed_running_commit", lambda _root: active)
    monkeypatch.setitem(sys.modules, "launch", types.SimpleNamespace(
        gui_instances=lambda **kw: list(st["pids"])
        if kw.get("all_installations") or kw.get("target") == selected else []))
    monkeypatch.setitem(sys.modules, "checkout_refresh", types.SimpleNamespace(
        installed_revision=lambda _root: None))

    def quit_app():
        st["events"].append("quit")
        st["pids"].clear()
        return True

    assert A.handoff_and_install(
        tmp_path, tmp_path / "stage", TIP, quit_app=quit_app,
        install=lambda *args: st["events"].append("install") or True,
        launch_app=lambda _root: st["events"].append("launch"), log=lambda _m: None)
    assert st["events"] == ["quit", "install", "launch"]


def test_update_baseline_prefers_selected_generation_over_flat_fallback(monkeypatch, tmp_path):
    import types

    flat = "a" * 40
    active = "b" * 40
    monkeypatch.setitem(sys.modules, "checkout_refresh", types.SimpleNamespace(
        installed_revision=lambda _root: flat))
    monkeypatch.setattr(A, "managed_running_commit", lambda _root: active)
    assert A.selected_revision(tmp_path) == active
    monkeypatch.setattr(A, "managed_running_commit", lambda _root: None)
    assert A.selected_revision(tmp_path) == flat


def test_timer_dispatches_verified_generation_with_original_install_root(tmp_path, monkeypatch):
    installed = tmp_path / "installed"
    active = "b" * 40
    release = installed / "releases" / active
    runner = release / "setup" / "auto_update.py"
    runner.parent.mkdir(parents=True)
    runner.touch()
    monkeypatch.setattr(A, "__file__", str(installed / "setup" / "auto_update.py"))
    monkeypatch.setattr(A, "managed_running_commit", lambda _root: active)
    calls = []
    A.dispatch_managed_timer(installed, execve=lambda *args: calls.append(args))
    exe, argv, env = calls.pop()
    assert exe == sys.executable
    assert argv == [exe, str(runner), "--run", "--installed", str(installed)]
    assert env["PYTHONPATH"].split(os.pathsep) == [str(release / "setup"), str(release / "src")]
    monkeypatch.setattr(A, "__file__", str(runner))
    A.dispatch_managed_timer(installed, execve=lambda *args: calls.append(args))
    assert not calls


def test_timer_without_verified_generation_remains_on_flat_updater(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "__file__", str(tmp_path / "setup" / "auto_update.py"))
    monkeypatch.setattr(A, "managed_running_commit", lambda _root: None)
    calls = []
    A.dispatch_managed_timer(tmp_path, execve=lambda *args: calls.append(args))
    assert not calls


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_prepare_generation_does_not_switch_active_reference(tmp_path, monkeypatch):
    import managed_activation

    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    warmed = []
    monkeypatch.setattr(A, "warm_bytecode", lambda root, sha, **_k: warmed.append((root, sha)))
    assert A.prepare_generation(installed, repo, tip)
    assert warmed == [(installed, tip)]                   # new generation is precompiled (#2426)
    assert (installed / "releases" / tip / "stage-manifest.json").is_file()
    assert not (installed / "active.json").exists()
    assert A.prepare_generation(installed, repo, tip)
    assert not (installed / "active.json").exists()
    assert A.install_generation(installed, repo, tip)
    assert managed_activation.read_active(installed)["current"] == tip


@pytest.mark.parametrize("result", ["timeout", "malformed"])
def test_prepare_generation_distinguishes_busy_git_from_invalid_provenance(
        tmp_path, monkeypatch, result):
    import managed_source

    timeouts = []

    def git(args, *, timeout, **_kwargs):
        timeouts.append(timeout)
        if result == "timeout":
            raise subprocess.TimeoutExpired(args, timeout)
        return subprocess.CompletedProcess(args, 0, stdout="invalid commit date")

    monkeypatch.setattr(managed_source.subprocess, "run", git)
    logs = []
    installed = tmp_path / "install"
    assert not A.prepare_generation(installed, tmp_path / "stage", TIP, log=logs.append)
    assert not (installed / "releases").exists()
    assert not (installed / "active.json").exists()
    assert len(logs) == 1
    if result == "timeout":
        assert timeouts == [30, 90, 180]
        assert "machine busy" in logs[0]
        assert "retry later" in logs[0]
        assert "could not be verified" not in logs[0]
    else:
        assert timeouts == [30]
        assert "candidate commit date could not be verified" in logs[0]


def test_failed_preparation_never_acknowledges_restart(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(A, "prepare_generation",
                        lambda *args, **kw: events.append("prepare") or False)
    assert not A.apply_staged(
        tmp_path / "app", TIP, wait_pid=42, stage_root=_stage_dir(tmp_path),
        probe_fn=lambda _: True, require_ci=False,
        ready=lambda: events.append("ready"),
        alive=lambda _: events.append("wait") or False)
    assert events == ["prepare"]


def test_managed_preparation_precedes_automatic_quit(tmp_path, monkeypatch):
    st = _fake_world(monkeypatch, tmp_path, [111])
    monkeypatch.setattr(A, "prepare_generation",
                        lambda *args, **kw: st["events"].append("prepare") or False)
    assert not A.handoff_and_install(
        tmp_path, tmp_path / "stage", TIP,
        quit_app=lambda: st["events"].append("quit") or True)
    assert st["events"] == ["prepare"]
    assert not st["intent"]


def test_relaunch_drops_outgoing_generation_environment(tmp_path, monkeypatch):
    import launch
    monkeypatch.setattr(launch, "systemd_service_cgroup", lambda pid: None)
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    for name in ("PYTHONPATH", "PYTHONHOME", "SMOOTHCAST_ACTIVATION_READY",
                 "SMOOTHCAST_LAUNCH_SOURCE", "SMOOTHCAST_HANDOFF",
                 "SMOOTHCAST_LATEST_DEVELOP_TIP"):
        monkeypatch.setenv(name, "/obsolete-release")
    monkeypatch.setenv("DISPLAY", ":9")
    calls = []
    monkeypatch.setattr(A.subprocess, "Popen",
                        lambda args, **kw: calls.append((args, kw)))
    A.relaunch(tmp_path)
    args, kw = calls[0]
    assert args == [sys.executable, str(tmp_path / "sc.py"), "--web-daemon", "--minimised"]
    assert kw["cwd"] == str(tmp_path)
    assert kw["env"]["SMOOTHCAST_UPDATE_APPLIED"] == "1"
    assert kw["env"]["DISPLAY"] == ":9"
    assert not any(name in kw["env"] for name in (
        "PYTHONPATH", "PYTHONHOME", "SMOOTHCAST_ACTIVATION_READY",
        "SMOOTHCAST_LAUNCH_SOURCE", "SMOOTHCAST_HANDOFF",
        "SMOOTHCAST_LATEST_DEVELOP_TIP"))


def test_automatic_cycle_does_not_retry_exact_rolled_back_build(tmp_path):
    import json
    import managed_activation

    journal = tmp_path / managed_activation.JOURNAL
    journal.write_text(json.dumps({
        "txn": "testrollback", "state": "rolled_back", "to": TIP,
        "from": None, "prev_before": None,
        "runtime": None, "runtime_before": None,
    }), encoding="utf-8")
    for _ in range(2):
        action, events, messages = _cycle(tmp_path)
        assert action == "wait" and events == []
        assert any("rollback" in message for message in messages)
    action, events, _ = _cycle(tmp_path, tip="c" * 40)
    assert action == "start" and [event[0] for event in events] == ["stage", "apply"]


def test_automatic_cycle_defers_if_activation_journal_is_corrupt(tmp_path):
    import managed_activation

    (tmp_path / managed_activation.JOURNAL).write_text("{broken", encoding="utf-8")
    action, events, messages = _cycle(tmp_path)
    assert action == "wait" and events == []
    assert any("unreadable activation state" in message for message in messages)


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_managed_refusal_never_falls_back_to_flat_copy(tmp_path, monkeypatch):
    import managed_activation

    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    assert A.install_generation(installed, repo, tip)
    calls = []
    monkeypatch.setattr(A, "install_generation", lambda *a, **kw: False)
    monkeypatch.setattr(A, "install_build", lambda *a, **kw: calls.append(a) or True)
    assert not A.install_update(installed, repo, "b" * 40)
    assert not calls
    assert managed_activation.read_active(installed)["current"] == tip


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_managed_activation_error_cannot_trigger_flat_copy(tmp_path, monkeypatch):
    import managed_activation

    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    assert A.install_generation(installed, repo, tip)

    def fail(*args, **kwargs):
        raise RuntimeError("activation failed")

    calls = []
    monkeypatch.setattr(A, "install_generation", fail)
    monkeypatch.setattr(A, "install_build", lambda *a, **kw: calls.append(a) or True)
    assert not A.install_update(installed, repo, "b" * 40)
    assert not calls
    assert managed_activation.read_active(installed)["current"] == tip


def test_installation_primaries_accepts_a_flat_tree_primary(tmp_path, monkeypatch):
    """#1874: a primary that started before the switch keeps the flat entry, and
    must still be recognised as this installation's app."""
    import launch

    flat = str((tmp_path / "src" / "cast_control.py").resolve())
    monkeypatch.setattr(A, "managed_running_commit", lambda _i: "c" * 40)
    monkeypatch.setattr(launch, "gui_instances",
                        lambda target=None, **_kw: [4321] if str(target) == flat else [])
    assert A.installation_primaries(tmp_path) == [4321]


def test_installation_primaries_accepts_the_generation_primary(tmp_path, monkeypatch):
    import launch

    release = str((tmp_path / "releases" / ("c" * 40) / "src" / "cast_control.py").resolve())
    monkeypatch.setattr(A, "managed_running_commit", lambda _i: "c" * 40)
    monkeypatch.setattr(launch, "gui_instances",
                        lambda target=None, **_kw: [999] if str(target) == release else [])
    assert A.installation_primaries(tmp_path) == [999]


def test_installation_primaries_ignores_another_installation(tmp_path, monkeypatch):
    import launch

    monkeypatch.setattr(A, "managed_running_commit", lambda _i: None)
    monkeypatch.setattr(launch, "gui_instances",
                        lambda target=None, **_kw: [5] if str(target).startswith("/elsewhere") else [])
    assert A.installation_primaries(tmp_path) == []


def test_idle_update_relaunches_the_activated_app(tmp_path, monkeypatch):
    """#1863: an idle activation must come back by itself, not wait for a human."""
    import launch

    installed = tmp_path / "installed"
    monkeypatch.setattr(launch, "gui_instances", lambda **_kw: [])
    monkeypatch.setattr(A, "install_update", lambda *a, **kw: True)
    monkeypatch.setattr(A, "defer_managed_switch", lambda *a, **kw: True)
    calls = []
    monkeypatch.setattr(A, "relaunch_after_update", lambda i, **kw: calls.append(i) or True)
    assert A.install_idle(installed, tmp_path / "stage", "b" * 40, log=lambda _m: None)
    assert calls == [installed]


def test_relaunch_does_not_need_a_desktop_session(tmp_path, monkeypatch):
    launched, reaped = [], []
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(A, "relaunch", lambda i: launched.append(i))
    monkeypatch.setattr(A, "reap_stale_launchers", lambda i, **kw: reaped.append(i) or [])
    assert A.relaunch_after_update(tmp_path, log=lambda _m: None) is True
    assert launched == [tmp_path] and reaped == [tmp_path]


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_launcher_scan_matches_only_this_installation(tmp_path):
    installed = tmp_path / "app"
    (installed / "setup").mkdir(parents=True)
    other = tmp_path / "other"
    proc_root = tmp_path / "proc"
    proc_root.mkdir()

    def fake_process(pid: int, script, extra: bool = False):
        entry = proc_root / str(pid)
        entry.mkdir()
        argv = [b"/usr/bin/python3", str(script).encode()]
        if extra:
            argv.append(b"--clean")
        (entry / "cmdline").write_bytes(b"\0".join(argv) + b"\0")

    fake_process(4242, installed / "sc.py", extra=True)     # this installation, with an argument
    fake_process(4243, installed / "setup" / "launch.py")   # its fallback entry point
    fake_process(4244, other / "sc.py")                     # a different installation
    fake_process(4245, installed / "setup" / "auto_update.py")
    assert sorted(A._launcher_pids(installed, proc_root=proc_root)) == [4242, 4243]


def test_stale_launchers_are_never_reaped_while_a_primary_runs(tmp_path, monkeypatch):
    import launch

    killed = []
    monkeypatch.setattr(launch, "gui_instances", lambda **_kw: [101])
    monkeypatch.setattr(A.os, "kill", lambda pid, sig: killed.append(pid))
    assert A.reap_stale_launchers(tmp_path, log=lambda _m: None) == []
    assert killed == []


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_unverifiable_active_generation_allows_the_flat_repair(tmp_path, monkeypatch):
    """#1805: an active.json that names a generation the launcher cannot run must
    not deadlock the updater; the flat tree is then the live build, so a flat
    repair is the safe, correct action (previously refused forever)."""
    import managed_activation

    repo, tip = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    assert A.install_generation(installed, repo, tip)
    # The selected generation stops verifying; the launcher ignores it and runs
    # the flat tree, so the updater must be free to repair the flat tree.
    (installed / "releases" / tip / "leftover.txt").write_text("stray\n", encoding="utf-8")
    assert A.managed_running_commit(installed) is None
    assert managed_activation.read_active(installed)["current"] == tip
    # The real node had already settled its switch (journal terminal/rolled_back),
    # so there is no open transaction to protect; hold that fixed here.
    monkeypatch.setattr(managed_activation, "pending_transaction", lambda _root: None)
    monkeypatch.setattr(A, "install_generation", lambda *a, **kw: False)
    calls = []
    monkeypatch.setattr(A, "install_build", lambda i, s, t, **kw: calls.append(t) or True)
    assert A.install_update(installed, repo, "b" * 40, log=lambda _m: None)
    assert calls == ["b" * 40]


def test_staged_version_ignores_conflicting_global_line_ending_policy(tmp_path, monkeypatch):
    config = tmp_path / "user-gitconfig"
    config.write_text("[core]\n    autocrlf = true\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    repo, _ = _candidate_repo(tmp_path)
    source = repo / "src" / "version.py"
    source.write_bytes(b"MAJOR = 2\r\nMINOR = 3\r\nPATCH = 999\r\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "before")
    before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    source.write_bytes(b"MAJOR = 2\r\nMINOR = 4\r\nPATCH = 0\r\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "higher")
    higher = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert _git(repo, "config", "--local", "--get", "core.autocrlf").stdout.strip() == "false"
    assert A._git("status", "--porcelain", cwd=repo) == ""
    assert A.revision_version(repo, before) == (2, 3, 999)
    assert A.revision_version(repo, higher) == (2, 4, 0)
    assert A.validate_staged(repo, higher, before)
    source.write_bytes(b"MAJOR = 2\r\nMINOR = 4\r\nPATCH = 1\r\n")
    assert not A.validate_staged(repo, higher, before)


def test_exact_forward_revision_must_not_regress_semver(tmp_path):
    repo, _ = _candidate_repo(tmp_path)
    source = repo / "src" / "version.py"

    def commit_version(major, minor, patch):
        source.write_text(f"MAJOR = {major}\nMINOR = {minor}\nPATCH = {patch}\n",
                          encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", f"version {major}.{minor}.{patch}")
        return _git(repo, "rev-parse", "HEAD").stdout.strip()

    before = commit_version(2, 3, 999)
    lower = commit_version(2, 3, 998)
    assert A.is_forward(repo, before, lower)
    assert not A.validate_staged(repo, lower, before)
    higher = commit_version(2, 4, 0)
    assert A.validate_staged(repo, higher, before)
    (repo / "src" / "cast_control.py").write_text("# changed\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "same version forward build")
    equal = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert A.validate_staged(repo, equal, higher)
    source.write_text("MAJOR = 3\nMINOR = 0\nPATCH = -1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "malformed version")
    malformed = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert not A.validate_staged(repo, malformed, equal)


def test_remote_discovery_does_not_use_callers_repository(tmp_path, monkeypatch):
    checkout = tmp_path / "developer-checkout"
    checkout.mkdir()
    monkeypatch.chdir(checkout)
    monkeypatch.setenv("GIT_DIR", str(checkout / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(checkout))
    seen = []

    def run(cmd, **kwargs):
        isolated = Path(cmd[cmd.index("-C") + 1])
        assert isolated.is_dir() and isolated != checkout
        assert Path(kwargs["cwd"]) == isolated
        assert "GIT_DIR" not in kwargs["env"]
        assert "GIT_WORK_TREE" not in kwargs["env"]
        assert A.ORIGIN in cmd
        seen.append(isolated)
        return subprocess.CompletedProcess(cmd, 0, stdout=f"{TIP}\trefs/heads/develop", stderr="")

    assert A.latest_tip(run=run) == TIP
    assert len(seen) == 1 and not seen[0].exists()


def test_existing_cache_fetch_uses_official_url(tmp_path):
    cache = tmp_path / ".cache.git"
    cache.mkdir()
    (cache / "HEAD").write_text("ref: refs/heads/develop\n")
    run = _fake(lambda _cmd: "")
    assert A._sync_cache(tmp_path, A.ORIGIN, run) == cache
    assert len(run.calls) == 1
    cmd = run.calls[0]
    assert cmd[cmd.index("fetch") + 3] == A.ORIGIN
    assert "+refs/heads/develop:refs/heads/develop" in cmd


def test_failed_cache_rebuild_keeps_the_existing_cache(tmp_path):
    cache = tmp_path / ".cache.git"
    cache.mkdir()
    (cache / "HEAD").write_text("ref: refs/heads/develop\n")
    (cache / "objects-marker").write_text("kept")
    offline = subprocess.CalledProcessError(128, ["git"], stderr="unable to access")
    run = _fake(lambda _cmd: offline)
    with pytest.raises(subprocess.CalledProcessError):
        A._sync_cache(tmp_path, A.ORIGIN, run)
    assert (cache / "objects-marker").read_text() == "kept"
    assert [p.name for p in tmp_path.iterdir()] == [".cache.git"]


def test_successful_cache_rebuild_replaces_a_damaged_cache(tmp_path):
    cache = tmp_path / ".cache.git"
    cache.mkdir()
    (cache / "HEAD").write_text("ref: refs/heads/develop\n")
    (cache / "damaged").write_text("x")

    def run(cmd, **kw):
        if "fetch" in cmd:
            raise subprocess.CalledProcessError(128, cmd, stderr="corrupt")
        target = Path(cmd[-1])
        target.mkdir(parents=True)
        (target / "HEAD").write_text("ref: refs/heads/develop\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    assert A._sync_cache(tmp_path, A.ORIGIN, run) == cache
    assert (cache / "HEAD").is_file() and not (cache / "damaged").exists()
    assert [p.name for p in tmp_path.iterdir()] == [".cache.git"]


def test_failed_cache_publication_restores_previous(tmp_path, monkeypatch):
    cache = tmp_path / ".cache.git"
    cache.mkdir()
    (cache / "HEAD").write_text("old")
    (cache / "objects-marker").write_bytes(b"original objects")
    real_replace = A.os.replace

    def run(cmd, **kw):
        if "fetch" in cmd:
            raise subprocess.CalledProcessError(128, cmd, stderr="corrupt")
        target = Path(cmd[-1])
        target.mkdir(parents=True)
        (target / "HEAD").write_text("new")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def fail_publish(src, dst):
        if Path(src).name == "repo" and Path(dst) == cache:
            raise OSError("publication refused")
        return real_replace(src, dst)

    monkeypatch.setattr(A.os, "replace", fail_publish)
    with pytest.raises(OSError):
        A._sync_cache(tmp_path, A.ORIGIN, run)
    assert (cache / "objects-marker").read_bytes() == b"original objects"
    assert (cache / "HEAD").read_text() == "old"
    assert list(tmp_path.iterdir()) == [cache]


def test_interrupted_cache_swap_recovers_before_fetch(tmp_path):
    cache = tmp_path / ".cache.git"
    previous = tmp_path / ".cache-previous.git"
    previous.mkdir()
    (previous / "HEAD").write_text("old")
    (previous / "objects-marker").write_text("original")
    run = _fake(lambda _cmd: "")
    assert A._sync_cache(tmp_path, A.ORIGIN, run) == cache
    assert (cache / "objects-marker").read_text() == "original"
    assert len(run.calls) == 1 and "fetch" in run.calls[0]
    assert not previous.exists()


def test_failed_publish_and_restore_preserve_recovery_copy(tmp_path, monkeypatch):
    cache = tmp_path / ".cache.git"
    previous = tmp_path / ".cache-previous.git"
    cache.mkdir()
    (cache / "HEAD").write_text("old")
    real_replace = A.os.replace

    def run(cmd, **kw):
        if "fetch" in cmd:
            raise subprocess.CalledProcessError(128, cmd, stderr="corrupt")
        target = Path(cmd[-1])
        target.mkdir(parents=True)
        (target / "HEAD").write_text("new")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def fail_both(src, dst):
        if Path(dst) == cache:
            raise OSError("replacement refused")
        return real_replace(src, dst)

    with monkeypatch.context() as patcher:
        patcher.setattr(A.os, "replace", fail_both)
        with pytest.raises(OSError):
            A._sync_cache(tmp_path, A.ORIGIN, run)
    assert not cache.exists()
    assert (previous / "HEAD").read_text() == "old"
    assert list(tmp_path.iterdir()) == [previous]
    assert A._sync_cache(tmp_path, A.ORIGIN, _fake(lambda _cmd: "")) == cache
    assert (cache / "HEAD").read_text() == "old"


def test_completed_cache_swap_keeps_backup_until_fetch_succeeds(tmp_path):
    cache = tmp_path / ".cache.git"
    previous = tmp_path / ".cache-previous.git"
    for path, marker in ((cache, "new"), (previous, "old")):
        path.mkdir()
        (path / "HEAD").write_text(marker)
    offline = subprocess.CalledProcessError(128, ["git"], stderr="offline")
    run = _fake(lambda _cmd: offline)
    with pytest.raises(A.StageError, match="previous cache retained"):
        A._sync_cache(tmp_path, A.ORIGIN, run)
    assert (cache / "HEAD").read_text() == "new"
    assert (previous / "HEAD").read_text() == "old"
    assert len(run.calls) == 1
    assert A._sync_cache(tmp_path, A.ORIGIN, _fake(lambda _cmd: "")) == cache
    assert not previous.exists()


def test_develop_update_policy_ignores_release_candidate_ci(tmp_path, monkeypatch):
    installed = tmp_path / "install"
    stage = tmp_path / "stage"
    running, latest = "a" * 40, "c" * 40
    calls = []

    def forbidden(*args, **kwargs):
        pytest.fail("installed updates must not read release qualification")

    monkeypatch.setattr(A, "latest_qualified_tip", forbidden)
    monkeypatch.setattr(A, "qualified_regression", forbidden)
    monkeypatch.setattr(A, "latest_tip", lambda: calls.append("develop") or latest)
    assert A.update_tip(installed, stage, running) == latest
    assert A.update_eligible(installed, latest)
    assert not A.update_eligible(installed, "test")
    assert not A.setting_requires_ci(installed)
    assert calls == ["develop"]


def test_develop_update_policy_rejects_unavailable_tip(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "latest_tip", lambda: None)
    assert A.update_tip(tmp_path, tmp_path, None) is None


def test_develop_update_policy_legacy_config_cannot_restore_ci_wait(tmp_path, monkeypatch):
    import paths
    monkeypatch.setattr(paths, "config_dir", lambda: tmp_path)
    (tmp_path / A.CI_POLICY_FILE).write_text('{"require_hosted_ci": true}', encoding="utf-8")
    assert A.setting_requires_ci(tmp_path) is False


def test_develop_update_policy_does_not_delegate_to_old_generation(tmp_path, monkeypatch):
    old = "a" * 40
    runner = tmp_path / "releases" / old / "setup" / "auto_update.py"
    runner.parent.mkdir(parents=True)
    runner.write_text("def setting_requires_ci(): pass\\nrequire_ci=require_ci\\n", encoding="utf-8")
    monkeypatch.setattr(A, "managed_running_commit", lambda root: old)
    assert not A.managed_updater_supports_local_policy(tmp_path)
    runner.write_text('DEVELOP_UPDATE_POLICY = "official-develop-local-validation-v1"\\nrequire_ci=require_ci\\n',
                      encoding="utf-8")
    assert A.managed_updater_supports_local_policy(tmp_path)


def test_installed_button_uses_shared_update_policy():
    source = (Path(__file__).resolve().parents[1] / "src" / "portal_update_runner.py").read_text(
        encoding="utf-8")
    assert "auto_update.update_tip(install_root, stage_root, version.RUNNING_REVISION)" in source
    assert "auto_update.update_eligible(install_root, tip)" in source


def test_manual_apply_outcome_records_preflight_refusal(tmp_path):
    phases = []
    assert not A.apply_staged(tmp_path, TIP, stage_root=tmp_path / "stage",
                              verdict_fn=lambda _: False, outcome=phases.append)
    assert phases == ["checking", "qualification_refused"]
    phases.clear()
    assert not A.apply_staged(tmp_path, TIP, stage_root=tmp_path / "stage",
                              require_ci=False, outcome=phases.append)
    assert phases == ["checking", "missing_stage"]


def test_manual_apply_outcome_survives_process_exit(tmp_path, monkeypatch):
    import paths
    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path / "private")
    A.record_apply_outcome(TIP, "ready")
    A.record_apply_outcome(TIP, "quit_timeout")
    path = tmp_path / "private" / "last-manual-update.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    assert set(record) == {"schema", "target", "phase", "at"}
    assert record["target"] == TIP and record["phase"] == "quit_timeout"
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
    A.record_apply_outcome("bad", "checking")
    assert json.loads(path.read_text(encoding="utf-8")) == record
    A.record_apply_outcome(TIP, "install_failed", "a" * 40)    # pre-attempt build (#2417)
    assert json.loads(path.read_text(encoding="utf-8"))["from"] == "a" * 40
    A.record_apply_outcome(TIP, "install_failed", "not-a-sha")
    assert "from" not in json.loads(path.read_text(encoding="utf-8"))


def test_notify_readiness_requires_socket(monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    import pytest
    with pytest.raises(OSError, match="readiness socket"):
        A.signal_systemd_ready()


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_notify_readiness_sends_from_helper(monkeypatch):
    import socket
    from unittest.mock import MagicMock

    notifier = MagicMock()
    notifier.__enter__.return_value = notifier
    monkeypatch.setenv("NOTIFY_SOCKET", "@test-ready")
    monkeypatch.setattr(socket, "socket", lambda *a: notifier)
    A.signal_systemd_ready()
    notifier.connect.assert_called_once_with("\0test-ready")
    notifier.sendall.assert_called_once_with(b"READY=1")


def test_pending_idle_activation_retries_before_remote_discovery(tmp_path):
    calls = []
    facts = {"activation_state": "awaiting_launch", "activation_target": TIP,
             "running_commit": TIP, "primaries": 0}

    def forbidden(*args):
        raise AssertionError("must not stage or activate a second generation")

    result = A.run_once(
        tmp_path, stage_root=tmp_path / "stage", facts=lambda _: facts,
        tip_fn=forbidden, stage_fn=forbidden, flip=forbidden, apply=forbidden,
        resume_launch=lambda root, tip: calls.append((root, tip)) or True)
    assert result == "start" and calls == [(tmp_path, TIP)]


def test_pending_idle_activation_waits_if_relaunch_is_unavailable(tmp_path):
    facts = {"activation_state": "awaiting_launch", "activation_target": TIP,
             "running_commit": TIP, "primaries": 0}
    assert A.run_once(
        tmp_path, stage_root=tmp_path / "stage", facts=lambda _: facts,
        flip=lambda *_: False, apply=lambda *_: False,
        resume_launch=lambda *_: False, tip_fn=lambda: TIP) == "wait"


def test_pending_launch_checks_exact_generation_and_does_not_reap(tmp_path, monkeypatch):
    import launch
    import managed_activation

    calls = []
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [])
    monkeypatch.setattr(managed_activation, "pending_transaction",
                        lambda root: {"state": "awaiting_launch", "to": TIP})
    monkeypatch.setattr(managed_activation, "_lease_live", lambda *a: False)
    monkeypatch.setattr(A, "managed_running_commit", lambda root: TIP)
    monkeypatch.setattr(A, "_launcher_pids", lambda root: [])
    monkeypatch.setattr(A, "relaunch", lambda root: calls.append(root))
    assert not A.resume_pending_launch(tmp_path, "b" * 40)
    assert A.resume_pending_launch(tmp_path, TIP)
    assert calls == [tmp_path]
    monkeypatch.setattr(A, "_launcher_pids", lambda root: [123])
    assert not A.resume_pending_launch(tmp_path, TIP)
    monkeypatch.setattr(A, "_launcher_pids", lambda root: [])
    monkeypatch.setattr(managed_activation, "_lease_live", lambda *a: True)
    assert not A.resume_pending_launch(tmp_path, TIP)
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [456])
    assert not A.resume_pending_launch(tmp_path, TIP)
    assert calls == [tmp_path]


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_managed_selection_preserves_verified_previous_generation(tmp_path, monkeypatch):
    import managed_activation

    repo, first = _candidate_repo(tmp_path)
    installed, _runtime = _managed_install(tmp_path)
    _green_probe(monkeypatch)
    assert A.install_generation(installed, repo, first)
    journal = managed_activation.pending_transaction(installed)
    managed_activation.acknowledge(installed, journal["txn"], first)
    (repo / "src" / "cast_control.py").write_text("# second release\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "second release")
    second = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert A.install_generation(installed, repo, second)
    assert A.managed_running_commit(installed) == second
    (installed / "releases" / second / "leftover.txt").write_text("unexpected")
    assert A.managed_running_commit(installed) == first
    assert A.selected_revision(installed) == first
    assert A.launched_app(installed) == installed / "releases" / first / "src" / "cast_control.py"


def test_running_previous_primary_is_recognised_even_when_current_selected(tmp_path, monkeypatch):
    import launch
    import managed_activation

    current, previous = "b" * 40, "c" * 40
    old_path = tmp_path / "releases" / previous / "src" / "cast_control.py"
    monkeypatch.setattr(A, "managed_running_commit", lambda root: current)
    monkeypatch.setattr(managed_activation, "read_active",
                        lambda root: {"current": current, "previous": previous})
    monkeypatch.setattr(launch, "gui_instances",
                        lambda **kw: [4321] if kw.get("target") == old_path else [])
    assert A.installation_primaries(tmp_path) == [4321]


def test_relaunch_isolates_entire_successor_from_update_service(tmp_path, monkeypatch):
    import launch

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(launch, "systemd_service_cgroup",
                        lambda pid: "/user.slice/user-1000.slice/app.slice/smoothcast-update-apply.service")
    monkeypatch.setattr(launch.shutil, "which", lambda name: "/usr/bin/systemd-run")
    for key in ("NOTIFY_SOCKET", "WATCHDOG_PID", "WATCHDOG_USEC", "INVOCATION_ID"):
        monkeypatch.setenv(key, "old-service")
    monkeypatch.setenv("DISPLAY", ":9")
    calls = []
    monkeypatch.setattr(A.subprocess, "Popen",
                        lambda args, **kw: calls.append((args, kw)))
    A.relaunch(tmp_path)
    args, kw = calls[0]
    assert args == ["systemd-run", "--user", "--scope", "--quiet", "--",
                    sys.executable, str(tmp_path / "sc.py"), "--web-daemon", "--minimised"]
    assert kw["env"]["DISPLAY"] == ":9"
    assert kw["env"]["SMOOTHCAST_UPDATE_APPLIED"] == "1"
    assert not any(k in kw["env"] for k in
                   ("NOTIFY_SOCKET", "WATCHDOG_PID", "WATCHDOG_USEC", "INVOCATION_ID"))


def test_notifying_helper_refuses_unisolated_successor(tmp_path, monkeypatch):
    import launch
    import pytest

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("NOTIFY_SOCKET", "/test/notify")
    monkeypatch.setattr(launch, "desktop_command", lambda command: command)
    monkeypatch.setattr(A.subprocess, "Popen",
                        lambda *a, **kw: pytest.fail("unisolated successor"))
    with pytest.raises(OSError, match="cannot isolate successor"):
        A.relaunch(tmp_path)


# -- warm first launch: precompile a prepared generation (#2426) --------------

def _release_with_runtime(tmp_path, *, runtime=True):
    installed = tmp_path / "install"
    tip = "e" * 40
    src = installed / "releases" / tip / "src"
    src.mkdir(parents=True)
    (src / "cast_control.py").write_text("VALUE = 1\n", encoding="utf-8")
    if runtime:
        python = installed / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
    return installed, tip, src


@pytest.mark.skipif(os.name == "nt", reason="POSIX priority and session flags")
def test_warm_bytecode_spawns_a_detached_low_priority_compile_into_the_shared_prefix(tmp_path):
    installed, tip, src = _release_with_runtime(tmp_path)
    calls = []
    assert A.warm_bytecode(installed, tip, cache_root=tmp_path / "cache",
                           spawn=lambda cmd, **kw: calls.append((cmd, kw)))
    (cmd, options), = calls
    assert cmd[-4:] == ["-m", "compileall", "-q", str(src.resolve())]
    assert f"pycache_prefix={tmp_path / 'cache' / 'bytecode'}" in cmd
    assert str(installed / ".venv" / "bin" / "python") in cmd
    if A.shutil.which("nice"):
        assert cmd[:3] == ["nice", "-n", "19"]
    assert options["start_new_session"] is True and options["stdout"] == subprocess.DEVNULL


def test_warm_bytecode_skips_without_a_runtime_and_never_raises(tmp_path):
    installed, tip, _src = _release_with_runtime(tmp_path, runtime=False)
    calls = []
    assert not A.warm_bytecode(installed, tip, cache_root=tmp_path / "cache",
                               spawn=lambda *a, **k: calls.append(a))
    assert calls == []
    installed, tip, _src = _release_with_runtime(tmp_path / "other")

    def refuse(*_a, **_k):
        raise OSError("no fork")
    assert not A.warm_bytecode(installed, tip, cache_root=tmp_path / "cache", spawn=refuse)


@pytest.mark.skipif(os.name == "nt", reason="POSIX priority and session flags")
def test_warm_bytecode_matches_what_the_launched_app_reads(tmp_path):
    """End to end: the compiled file is where the app's pycache_prefix looks; release stays clean."""
    import importlib.util
    installed, tip, src = _release_with_runtime(tmp_path)
    cache = tmp_path / "cache"

    def run_and_wait(cmd, **kw):
        kw.pop("start_new_session", None)
        subprocess.run(cmd, check=True, timeout=120, **kw)
    assert A.warm_bytecode(installed, tip, cache_root=cache, spawn=run_and_wait)
    prefix = str(cache / "bytecode")
    saved = sys.pycache_prefix
    try:
        sys.pycache_prefix = prefix
        expected = Path(importlib.util.cache_from_source(str((src / "cast_control.py").resolve())))
    finally:
        sys.pycache_prefix = saved
    assert expected.is_file()
    assert not list((installed / "releases" / tip).rglob("__pycache__"))


# ---- hostile local state must read as absent, never abort a cycle (#580) ----------------------

@pytest.mark.skipif(os.name == "nt", reason="POSIX special files")
@pytest.mark.parametrize("payload", [
    b"\xff\xfe not utf-8", b"[" * 200000 + b"]" * 200000, b"x" * (A.MAX_JSON_BYTES + 1),
    b"[1, 2]", b"NaN",
])
def test_hostile_stage_state_reads_as_empty(tmp_path, payload):
    (tmp_path / "staged.json").write_bytes(payload)
    assert A._stage_state(tmp_path) == {}
    A.record_verdict(tmp_path, TIP, True)         # must not raise either


@pytest.mark.skipif(os.name == "nt", reason="POSIX special files")
def test_stage_state_ignores_special_files_and_reads_symlinked_regular_files(tmp_path):
    os.symlink("/dev/zero", tmp_path / "staged.json")
    assert A._stage_state(tmp_path) == {}
    (tmp_path / "staged.json").unlink()
    os.mkfifo(tmp_path / "staged.json")
    assert A._stage_state(tmp_path) == {}         # a FIFO must not block the cycle
    (tmp_path / "staged.json").unlink()
    real = tmp_path / "real.json"
    real.write_text('{"commit": "abc"}', encoding="utf-8")
    os.symlink(real, tmp_path / "staged.json")
    assert A._stage_state(tmp_path) == {"commit": "abc"}


@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
@pytest.mark.parametrize("payload", [b"\xff\xfe", b"[" * 200000 + b"]" * 200000,
                                     b" " * (A.MAX_JSON_BYTES + 1)])
def test_hostile_config_files_fail_closed_without_raising(tmp_path, monkeypatch, payload):
    config_root = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_root))
    folder = config_root / "cast-control"
    folder.mkdir(parents=True)
    (folder / "config.json").write_bytes(payload)
    assert A.setting_enabled(tmp_path / "app") is False
    assert A.setting_requires_ci(tmp_path / "app") is False
    (folder / "config.json").write_text('{"auto_update_installed": true}', encoding="utf-8")
    (folder / A.CI_POLICY_FILE).write_bytes(payload)
    assert A.setting_enabled(tmp_path / "app") is True
    assert A.setting_requires_ci(tmp_path / "app") is False     # obsolete policy cannot gate develop updates
    (folder / A.CI_POLICY_FILE).write_text('{"require_hosted_ci": false}', encoding="utf-8")
    assert A.setting_requires_ci(tmp_path / "app") is False


def test_validate_staged_refuses_undecodable_archive_version(tmp_path, monkeypatch):
    installed = "b" * 40
    monkeypatch.setattr(A, "_verify_stage", lambda *a, **k: None)
    monkeypatch.setattr(A, "is_forward", lambda *a, **k: True)
    import managed_fetch
    monkeypatch.setattr(managed_fetch, "is_archive_stage", lambda stage: True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "version.py").write_bytes(b"MAJOR = \xff\xfe\n")
    assert A.validate_staged(tmp_path, TIP, installed) is False


def _marker_root(tmp_path):
    (tmp_path / "src").mkdir()
    return tmp_path, tmp_path / "src" / ".smoothcast-build"


def test_build_marker_regular_and_symlink_work(tmp_path):
    root, marker = _marker_root(tmp_path)
    sha = "a" * 40
    real = tmp_path / "real-marker"
    real.write_text(sha + "\n", encoding="ascii")
    marker.symlink_to(real)
    assert A._snapshot_revision(root) == sha


def _hostile_pipe_marker(marker, monkeypatch):
    if hasattr(os, "mkfifo"):
        os.mkfifo(marker)
    else:
        # Native Windows has no filesystem FIFO. Exercise the identical
        # nonregular-descriptor rejection with a real anonymous pipe.
        # Seed a valid-looking marker and close the writer: a regressed
        # reader would wrongly accept it, but cannot hang the test.
        import stat
        read_fd, write_fd = os.pipe()
        try:
            os.write(write_fd, b"a" * 40 + b"\n")
        finally:
            os.close(write_fd)
        original_open = os.open
        def open_marker(path, flags, *args, **kwargs):
            if Path(path) == marker:
                return os.dup(read_fd)
            return original_open(path, flags, *args, **kwargs)
        assert stat.S_ISFIFO(os.fstat(read_fd).st_mode)
        monkeypatch.setattr(A.os, "open", open_marker)
        return (read_fd,)
    return ()


@pytest.mark.parametrize("kind", ["fifo", "zero", "huge", "nonascii", "dir"])
def test_build_marker_hostile_reads_as_absent(tmp_path, kind, monkeypatch):
    root, marker = _marker_root(tmp_path)
    handles = ()
    if kind == "fifo":
        handles = _hostile_pipe_marker(marker, monkeypatch)
    elif kind == "zero":
        if not Path("/dev/zero").exists():
            pytest.skip("no /dev/zero")
        marker.symlink_to("/dev/zero")
    elif kind == "huge":
        marker.write_bytes(("a" * 40 + "\n").encode() + b"x" * (A.MAX_MARKER_BYTES + 10))
    elif kind == "nonascii":
        marker.write_bytes(b"\xff\xfe" + b"a" * 40)
    else:
        marker.mkdir()
    try:
        assert A._snapshot_revision(root) is None
    finally:
        for fd in handles:
            os.close(fd)


def test_restore_install_refuses_fifo_marker(tmp_path, monkeypatch):
    snap, marker = _marker_root(tmp_path / "snap") if (tmp_path / "snap").mkdir() is None else (None, None)
    handles = _hostile_pipe_marker(marker, monkeypatch)
    logs = []
    try:
        assert A.restore_install(tmp_path / "inst", snap, "a" * 40, log=logs.append) is False
        assert logs
    finally:
        for fd in handles:
            os.close(fd)


def _snapshot_with_digest(tmp_path):
    root = tmp_path / "snapshot"
    source = root / "src"
    source.mkdir(parents=True)
    (source / ".smoothcast-build").write_text("a" * 40 + "\n", encoding="ascii")
    (source / "app.py").write_text("snapshot\n", encoding="utf-8")
    digest = A._snapshot_digest(root)
    assert digest is not None
    marker = root / A.SNAPSHOT_DIGEST
    marker.write_text(digest + "\n", encoding="ascii")
    return root, marker


def test_snapshot_digest_accepts_a_valid_marker(tmp_path):
    root, _marker = _snapshot_with_digest(tmp_path)
    assert A._snapshot_intact(root, "a" * 40)


@pytest.mark.parametrize("kind", ["fifo", "zero", "huge", "nonascii", "dir"])
def test_snapshot_digest_hostile_reads_are_untrusted(tmp_path, monkeypatch, kind):
    root, marker = _snapshot_with_digest(tmp_path)
    handles = ()
    if kind == "fifo":
        marker.unlink()
        handles = _hostile_pipe_marker(marker, monkeypatch)
    elif kind == "zero":
        if not Path("/dev/zero").exists():
            pytest.skip("no /dev/zero")
        marker.unlink()
        marker.symlink_to("/dev/zero")
    elif kind == "huge":
        marker.write_bytes(b"a" * (A.MAX_SNAPSHOT_DIGEST_BYTES + 1))
    elif kind == "nonascii":
        marker.write_bytes(b"\xff" * 64)
    else:
        marker.unlink()
        marker.mkdir()
    try:
        assert not A._snapshot_intact(root, "a" * 40)
    finally:
        for fd in handles:
            os.close(fd)



@pytest.mark.skipif(os.name == "nt", reason="managed-generation updater is a POSIX/systemd flow")
def test_prepare_generation_stages_a_https_archive_stage_without_git(tmp_path):
    """An installed copy stages from the pinned HTTPS archive, which has no Git history (#2834)."""
    import managed_activation
    import managed_fetch

    tip = "a" * 40
    stage = tmp_path / "stage" / tip[:12]
    (stage / "src").mkdir(parents=True)
    (stage / "src" / "version.py").write_text("X = 1\n", encoding="utf-8")
    (stage / "README.md").write_text("hi\n", encoding="utf-8")
    (stage / managed_fetch.MARKER).write_text(f"{tip}\n2026-12-03 100000\n", encoding="utf-8")
    assert managed_fetch.is_archive_stage(stage)
    installed = tmp_path / "inst"
    installed.mkdir(mode=0o700)
    logs = []
    assert A.prepare_generation(installed, stage, tip, log=logs.append), logs
    managed_activation.verify_release(installed, tip)
    release = installed / "releases" / tip
    assert (release / "README.md").read_text(encoding="utf-8") == "hi\n"
    assert (release / "src" / ".smoothcast-build").read_text(encoding="utf-8") == f"{tip}\n2026-12-03 100000\n"
    stage_other = tmp_path / "stage" / "bbbbbbbbbbbb"      # marker naming another commit is refused
    (stage_other / "src").mkdir(parents=True)
    (stage_other / managed_fetch.MARKER).write_text("c" * 40 + "\n", encoding="utf-8")
    assert not A.prepare_generation(installed, stage_other, "b" * 40, log=logs.append)
    assert "does not match" in logs[-1]


def test_manual_lock_retries_only_acquisition(tmp_path, monkeypatch):
    from contextlib import contextmanager
    import install_location

    attempts = []
    now = [0.0]

    @contextmanager
    def lock(_):
        attempts.append(1)
        if len(attempts) < 3:
            raise install_location.InstallBusy("timer busy")
        yield

    monkeypatch.setattr(install_location, "update_lock", lock)
    with A.manual_update_lock(tmp_path, clock=lambda: now[0],
                              sleep=lambda delay: now.__setitem__(0, now[0] + delay)):
        assert len(attempts) == 3
    assert now[0] == 0.5
    with pytest.raises(install_location.InstallBusy):
        with A.manual_update_lock(tmp_path, clock=lambda: now[0]):
            raise install_location.InstallBusy("body failure")
    assert len(attempts) == 4


@pytest.mark.parametrize("bad_job", [None, "Regressions / Regression suite (windows-2025)",
                                    "Regressions / Exact-SHA regression verdict",
                                    "Promote test or record red"])
def test_deferred_push_accepts_only_real_exact_batch_qualification(bad_job):
    jobs = [{"name": name, "conclusion": "skipped" if name == bad_job else "success"}
            for name in A.BATCH_JOB_NAMES]
    jobs.append({"name": "Regressions / Regression suite (isolated GTK)", "conclusion": "skipped"})
    def fetch(url):
        if "/jobs?" in url:
            return {"jobs": jobs, "total_count": len(jobs)}
        if A.BATCH_WORKFLOW in url:
            return _runs(id=123, head_branch="develop", event="schedule")
        return _runs(conclusion="failure")
    assert A.qualified_regression(TIP, fetch=fetch) is (bad_job is None)


def test_green_idle_batch_is_not_deployment_evidence():
    def fetch(url):
        if "/jobs?" in url:
            return {"jobs": [{"name": "Plan qualification", "conclusion": "success"}],
                    "total_count": 1}
        if A.BATCH_WORKFLOW in url:
            return _runs(id=123, head_branch="develop", event="schedule")
        return _runs(conclusion="failure")
    assert not A.qualified_regression(TIP, fetch=fetch)



def test_unattended_update_successor_remains_daemon_and_quiet(tmp_path, monkeypatch):
    import launch

    monkeypatch.setenv("SMOOTHCAST_LAUNCH", "daemon")
    monkeypatch.setenv("SMOOTHCAST_NO_BROWSER", "1")
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    monkeypatch.setattr(launch, "systemd_service_cgroup", lambda pid: None)
    calls = []
    monkeypatch.setattr(A.subprocess, "Popen", lambda args, **kw: calls.append((args, kw)))
    A.relaunch(tmp_path, quiet=False)
    args, kw = calls[0]
    assert args == [sys.executable, str(tmp_path / "sc.py"), "--web-daemon", "--minimised"]
    assert kw["env"]["SMOOTHCAST_LAUNCH"] == "daemon"
    assert kw["env"]["SMOOTHCAST_NO_BROWSER"] == "1"


def test_batch_verdict_independent_of_legacy_api_and_advisory_job():
    """Non-gating browser evidence must not veto a complete mandatory verdict."""
    jobs = [{"name": name, "conclusion": "success"} for name in A.BATCH_JOB_NAMES]
    jobs.append({"name": "Browser journeys (advisory evidence)", "conclusion": "failure"})

    def fetch(url):
        if "/jobs?" in url:
            return {"jobs": jobs, "total_count": len(jobs)}
        if A.BATCH_WORKFLOW in url:
            return _runs(id=123, head_branch="develop", event="schedule")
        raise OSError("legacy endpoint unavailable")

    assert A.qualified_regression(TIP, fetch=fetch)
    jobs[0]["conclusion"] = "failure"
    assert not A.qualified_regression(TIP, fetch=fetch)
    jobs[0]["conclusion"] = "skipped"
    assert not A.qualified_regression(TIP, fetch=fetch)
    jobs[0]["conclusion"] = "success"
    jobs.append({"name": "Verify / Type check (mypy)", "conclusion": "failure"})
    assert not A.qualified_regression(TIP, fetch=fetch)


def test_batch_candidate_discovery_survives_legacy_endpoint_failure(tmp_path, monkeypatch):
    installed, green, pending = "b" * 40, "c" * 40, "d" * 40
    monkeypatch.setattr(A, "_sync_cache", lambda *args: tmp_path)
    monkeypatch.setattr(A, "_first_parent_history", lambda *args: [pending, green, installed])
    monkeypatch.setattr(A, "is_forward", lambda *args, **kwargs: args[1:] == (installed, green))

    def fetch(url):
        if A.BATCH_WORKFLOW in url:
            return _runs(head_sha=green, id=123, head_branch="develop", event="schedule")
        raise OSError("legacy endpoint unavailable")

    assert A.latest_qualified_tip(tmp_path, installed, tip_fn=lambda: pending,
                                 verdict_fn=lambda sha: sha == green, fetch=fetch) == green
    assert A.latest_qualified_tip(tmp_path, installed, tip_fn=lambda: pending,
                                 verdict_fn=lambda _: False, fetch=fetch) == pending


def test_installer_text_matches_update_interval():
    bootstrap = (Path(A.__file__).parent / "bootstrap.py").read_text(encoding="utf-8")
    seconds = int(A.INTERVAL_S)
    assert f"checking develop about every {seconds} seconds" in bootstrap


@pytest.mark.parametrize("qualified,transfers,primaries,expected", [
    (True, False, 1, "settle"), (False, False, 1, "wait"),
    (True, True, 1, "wait"), (True, None, 1, "wait"),
    (True, False, 2, "wait"),
    # Equal to 1, but not an exact integer count (#8916).
    (True, False, True, "wait"), (True, False, 1.0, "wait"),
])
def test_run_once_dispatches_only_qualified_non_disruptive_candidate(
        tmp_path, monkeypatch, qualified, transfers, primaries, expected):
    monkeypatch.setattr(A, "prune", lambda *a, **k: None)
    monkeypatch.setattr(A, "retire_old_releases", lambda *a: None)
    calls = []
    result = A.run_once(tmp_path, stage_root=tmp_path / "stage",
        facts=lambda _: {"running_commit": "b" * 40, "primaries": primaries,
                         "playback": True, "transfers": transfers},
        tip_fn=lambda: TIP, stage_fn=lambda *_: tmp_path / "stage",
        probe_fn=lambda _: True, verdict_fn=lambda _: qualified,
        validate_fn=lambda *_: True, settle_fn=lambda *_: calls.append("settle") or True,
        flip=lambda *_: pytest.fail("must not hand off"), apply=lambda *_: pytest.fail("must not restart"))
    assert result == expected
    assert calls == (["settle"] if expected == "settle" else [])




@pytest.mark.parametrize("field", ["running_commit", "applied_commit"])
@pytest.mark.parametrize("phase", ["download", "validation", "cached"])
@pytest.mark.parametrize("already_applied", [False, True])
def test_cycle_fences_generation_changes_before_any_activation(
        tmp_path, monkeypatch, field, phase, already_applied):
    monkeypatch.setattr(A, "prune", lambda *a, **k: None)
    monkeypatch.setattr(A, "retire_old_releases", lambda *a: None)
    monkeypatch.setattr(A, "automatic_retry_blocked", lambda *_: False)
    state = dict(running_commit="b" * 40, applied_commit="b" * 40,
                 primaries=1, playback=False, handoff_ok=False, transfers=False)
    samples = []
    calls = []

    def facts(_):
        samples.append(None)
        if phase == "cached" and len(samples) == 2:
            state[field] = TIP if already_applied else "c" * 40
        return state.copy()

    def stage(root, tip):
        if phase == "download":
            state[field] = TIP if already_applied else "c" * 40
        return root / tip[:12]

    def validate(*_):
        calls.append("validate")
        if phase == "validation":
            state[field] = TIP if already_applied else "c" * 40
        return True

    monkeypatch.setattr(A, "_precheck_fresh", lambda *_: phase == "cached")
    def unexpected(*_):
        pytest.fail("stale or already applied generation reached activation")

    result = A.run_once(tmp_path, stage_root=tmp_path / "stage", facts=facts,
                        tip_fn=lambda: TIP, stage_fn=stage, require_ci=False,
                        probe_fn=lambda _: True, validate_fn=validate,
                        settle_fn=unexpected, flip=unexpected, apply=unexpected,
                        ownership_fn=lambda _: True, log=lambda _: None)
    assert result == ("none" if already_applied else "wait")
    assert calls == ([] if phase == "cached" else ["validate"])


def test_already_silently_applied_tip_does_not_stage_again(tmp_path):
    assert A.run_once(tmp_path, stage_root=tmp_path / "stage",
        facts=lambda _: {"running_commit": "b" * 40, "applied_commit": TIP},
        tip_fn=lambda: TIP, stage_fn=lambda *_: pytest.fail("must not stage"),
        flip=lambda *_: False, apply=lambda *_: False) == "none"


@pytest.mark.parametrize("service_owner", [False, True], ids=["timer", "persistent"])
@pytest.mark.parametrize("changed", [None, "scope", "transfer", "identity", "runtime", "consent", "proof"])
def test_silent_generation_real_wiring_fences(tmp_path, monkeypatch, changed, service_owner):
    import types
    import managed_activation as ma
    loaded, candidate = "b" * 40, TIP
    identity = (os.getpid() if service_owner else 42, "boot:99", loaded)
    runtime = tmp_path / "python"
    options = {"service_owner": service_owner}
    if service_owner:
        import install_location
        import portal_uploads
        monkeypatch.setenv("SMOOTHCAST_PNODE_STAGE_OWNER", "1")
        monkeypatch.setattr(install_location, "boot_service_registered", lambda _: True)
        monkeypatch.setattr(portal_uploads, "default_upload_root", lambda: tmp_path)
        monkeypatch.setattr(A, "transfers_busy", lambda _: changed == "transfer")

    active = {"current": loaded, "runtime": {"python": str(runtime)}}
    state = {"selected": loaded, "outcome": ("acked", loaded), "receipts": [], "calls": []}
    monkeypatch.setattr(A, "setting_enabled", lambda _: changed != "consent")
    samples = []

    def primary(_root, *, include_self=False):
        assert include_self == service_owner
        samples.append(None)
        if service_owner and changed == "identity" and len(samples) > 1:
            return None
        return identity

    monkeypatch.setattr(A, "_silent_primary", primary)
    monkeypatch.setattr(A, "scope_for_stage", lambda *_: {
        "scope": "core" if changed == "scope" else "none", "scope_for": candidate,
        "scope_against": state["selected"]})
    monkeypatch.setattr(A, "validate_staged", lambda *_: True)
    monkeypatch.setattr(A, "prepare_generation", lambda *a, **k: True)
    monkeypatch.setattr(A, "gather_facts", lambda _: {
        "transfers": changed == "transfer", "primaries": 1,
        "running_commit": candidate if changed == "identity" else loaded})
    monkeypatch.setattr(ma, "read_active", lambda _: {**active, "current": state["selected"]})
    monkeypatch.setattr(ma, "runtime_matches", lambda *_: changed != "runtime")
    monkeypatch.setattr(ma, "runtime_reference", lambda *_: active["runtime"])
    monkeypatch.setattr(ma, "generation_shadowed", lambda _: False)
    monkeypatch.setattr(ma, "pending_transaction", lambda _: None)
    monkeypatch.setattr(ma, "activation_outcome", lambda _: state["outcome"])
    monkeypatch.setattr(ma, "_equivalent_release", lambda *_: changed != "proof")
    def activate(_root, tip, *, probe, runtime, equivalent_to):
        assert equivalent_to == state["selected"]
        if not probe(tmp_path):
            raise ma.ActivationError("proof refused")
        state["calls"].append(tip)
        state["selected"], state["outcome"] = tip, ("settled", tip)
    monkeypatch.setattr(ma, "activate", activate)
    monkeypatch.setitem(sys.modules, "managed_probe", types.SimpleNamespace(
        install_runtime=lambda _: runtime, default_probe=lambda *a, **k: True))
    monkeypatch.setitem(sys.modules, "paths", types.SimpleNamespace(cache_dir=lambda: tmp_path))
    monkeypatch.setitem(sys.modules, "applied_identity", types.SimpleNamespace(
        record=lambda *a, **k: state["receipts"].append(k["applied"]) or True))
    assert A.settle_generation(tmp_path, tmp_path, candidate, **options) is (changed is None)
    assert state["calls"] == ([candidate] if changed is None else [])
    assert state["receipts"] == state["calls"]
    if changed is None:
        # A second update still uses the original loaded build for proof.
        next_tip = "c" * 40
        candidate = next_tip
        assert A.settle_generation(tmp_path, tmp_path, next_tip, **options)
        assert state["receipts"] == [TIP, next_tip]
        assert A.settle_generation(tmp_path, tmp_path, next_tip, **options)  # receipt recovery only
        assert state["calls"] == [TIP, next_tip]


@pytest.mark.parametrize("valid", ["current", "previous", "flat"])
def test_restart_scope_tree_matches_verified_launch_selection(tmp_path, monkeypatch, valid):
    import checkout_refresh
    import managed_activation as ma
    import managed_probe
    import managed_startup

    current, previous, flat = "a" * 40, "b" * 40, "c" * 40
    for commit in (current, previous):
        (tmp_path / "releases" / commit).mkdir(parents=True)
    monkeypatch.setattr(checkout_refresh, "installed_revision", lambda _: flat)
    monkeypatch.setattr(managed_startup, "activated", lambda _: True)
    monkeypatch.setattr(ma, "generation_shadowed", lambda _: False)
    monkeypatch.setattr(ma, "read_active", lambda _: {
        "current": current, "previous": previous, "runtime": {"python": "fake"}})
    monkeypatch.setattr(ma, "runtime_matches", lambda *_: True)
    monkeypatch.setattr(managed_probe, "entry_present", lambda _: True)
    expected = {"current": current, "previous": previous, "flat": flat}[valid]

    def verify(_root, commit):
        if commit != expected:
            raise ma.ActivationError("unverified generation")

    monkeypatch.setattr(ma, "verify_release", verify)
    expected_tree = tmp_path if valid == "flat" else tmp_path / "releases" / expected
    assert A.selected_revision(tmp_path) == expected
    assert A._running_tree(tmp_path) == (expected_tree, expected)


@pytest.mark.parametrize("code_change", [False, True])
def test_flat_restart_proof_ignores_only_install_owned_history(tmp_path, monkeypatch, code_change):
    import checkout_refresh
    import install_location
    import managed_activation as ma
    import managed_generations as mg
    import version

    old, tip = "a" * 40, "b" * 40
    installed, stage = tmp_path / "installed", tmp_path / "stage"
    for root, patch in ((installed, 10), (stage, 11)):
        (root / "src").mkdir(parents=True)
        (root / "src" / "version.py").write_text(
            f"MAJOR = 2\nMINOR = 6\nPATCH = {patch}\n", encoding="utf-8")
        (root / "src" / "live.py").write_text(
            "value = 2\n" if root == stage and code_change else "value = 1\n",
            encoding="utf-8")

    historical = installed / "releases" / ("c" * 40) / "src"
    historical.mkdir(parents=True)
    (historical / "old.py").write_bytes(b"x" * 2048)
    for name in (ma.ACTIVE, ma.JOURNAL, ma.LEASE, ma.MARKER,
                 install_location.BOOT_SERVICE_MARKER):
        (installed / name).write_text("install bookkeeping", encoding="utf-8")

    monkeypatch.setattr(mg, "MAX_FILE_BYTES", 1024)
    monkeypatch.setattr(A, "managed_running_commit", lambda _: None)
    monkeypatch.setattr(checkout_refresh, "installed_revision", lambda _: old)
    monkeypatch.setattr(A, "_stage_commit", lambda _: tip)
    monkeypatch.setattr(version, "RUNNING_REVISION", old)

    assert A._tree_manifest(installed)[1] == "oversized"
    scope = A.scope_for_stage(installed, stage)
    assert scope["scope_against"] == old and scope["scope_for"] == tip
    assert scope["reason"] == ("loaded_path_changed" if code_change else "non_loaded_only")
    assert A.service_restart_proof(installed, stage, tip) is code_change

    # Only the reserved top-level management namespace is excluded.
    nested = installed / "src" / "releases"
    nested.mkdir()
    (nested / "live.py").write_bytes(b"x" * 2048)
    assert A.scope_for_stage(installed, stage)["reason"] == "oversized"
    assert not A.service_restart_proof(installed, stage, tip)
    (nested / "live.py").unlink()

    # A candidate/export must still hash all its ordinary files.
    candidate = stage / "releases"
    candidate.mkdir()
    (candidate / "unexpected.py").write_bytes(b"x" * 2048)
    assert A._tree_manifest(stage)[1] == "oversized"
    assert not A.service_restart_proof(installed, stage, tip)


def test_flat_restart_proof_with_history_above_real_change_count_limit(tmp_path, monkeypatch):
    """gmini #4897: valid historical files are not changes to the live build."""
    import checkout_refresh
    import restart_scope
    import version

    old, tip = "a" * 40, "b" * 40
    installed, stage = tmp_path / "installed", tmp_path / "stage"
    for root, value in ((installed, 1), (stage, 2)):
        (root / "src").mkdir(parents=True)
        (root / "src" / "live.py").write_text(f"value = {value}\n", encoding="utf-8")
    history = installed / "releases" / ("c" * 40) / "src"
    history.mkdir(parents=True)
    # Each file is tiny and valid; the real classifier count limit is exceeded.
    for index in range(restart_scope.MAX_CHANGED_PATHS + 1):
        (history / f"retired_{index}.py").write_bytes(b"x = 1\n")
    monkeypatch.setattr(A, "managed_running_commit", lambda _: None)
    monkeypatch.setattr(checkout_refresh, "installed_revision", lambda _: old)
    monkeypatch.setattr(A, "_stage_commit", lambda _: tip)
    monkeypatch.setattr(version, "RUNNING_REVISION", old)

    before, before_error = A._tree_manifest(installed)
    after, after_error = A._tree_manifest(stage)
    assert before_error is None and after_error is None
    original = restart_scope.classify(before, after, read_old=lambda _: None,
                                      read_new=lambda _: None)
    assert original.reason == "oversized"
    assert original.total_changed == restart_scope.MAX_CHANGED_PATHS + 2

    scope = A.scope_for_stage(installed, stage)
    assert scope["reason"] == "loaded_path_changed"
    assert scope["total_changed"] == 1
    assert scope["core_paths"] == ["src/live.py"]
    assert A.service_restart_proof(installed, stage, tip)

    # Do not lower integrity standards for a genuinely oversized live diff.
    # Move the history into an ordinary source namespace instead.
    history.rename(installed / "src" / "retired")
    assert A.scope_for_stage(installed, stage)["reason"] == "oversized"
    assert not A.service_restart_proof(installed, stage, tip)


def test_git_stage_ancestry_ignores_dirty_invoking_repo_and_git_environment(tmp_path, monkeypatch):
    stage, old = _candidate_repo(tmp_path)
    (stage / "src" / "version.py").write_text("MAJOR = 2\nMINOR = 6\nPATCH = 1\n", encoding="utf-8")
    _git(stage, "add", "-A")
    _git(stage, "commit", "-qm", "first version")
    old = _git(stage, "rev-parse", "HEAD").stdout.strip()
    (stage / "src" / "version.py").write_text("MAJOR = 2\nMINOR = 6\nPATCH = 2\n", encoding="utf-8")
    _git(stage, "add", "-A")
    _git(stage, "commit", "-qm", "update")
    tip = _git(stage, "rev-parse", "HEAD").stdout.strip()

    developer_parent = tmp_path / "developer"
    developer_parent.mkdir()
    checkout, _ = _candidate_repo(developer_parent)
    # Both fixtures commit byte-identical content under the same fixed identity,
    # so their first commits can share one SHA and make this "unrelated" checkout
    # an ancestor of the stage after all. Commit a developer-only file first so
    # ``dev_head`` provably exists only in the unrelated repository.
    (checkout / "developer-only.txt").write_text("local\n", encoding="utf-8")
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-qm", "developer only")
    dev_head = _git(checkout, "rev-parse", "HEAD").stdout.strip()
    dirty = checkout / "src" / "cast_control.py"
    dirty.write_text("# uncommitted developer work\n", encoding="utf-8")
    before = _git(checkout, "status", "--porcelain").stdout
    monkeypatch.chdir(checkout)
    monkeypatch.setenv("GIT_DIR", str(checkout / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(checkout))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.bare")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")

    assert A.validate_staged(stage, tip, old)
    assert not A.is_forward(stage, tip, old)
    assert not A.is_forward(stage, dev_head, tip)
    # Even a temporary directory nested in the caller repo must not discover it.
    nested = checkout / "temporary"
    nested.mkdir()
    with pytest.raises(subprocess.CalledProcessError):
        A._git("rev-parse", "--show-toplevel", cwd=nested)
    assert _git(checkout, "rev-parse", "HEAD").stdout.strip() == dev_head
    assert _git(checkout, "status", "--porcelain").stdout == before
    assert dirty.read_text(encoding="utf-8") == "# uncommitted developer work\n"


def test_archive_ancestry_recovers_using_only_private_official_history(tmp_path, monkeypatch):
    import managed_fetch

    repo, old = _candidate_repo(tmp_path)
    (repo / "src" / "version.py").write_text("MAJOR = 2\nMINOR = 6\nPATCH = 2\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "forward")
    tip = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "checkout", "-qb", "side", old)
    (repo / "side.txt").write_text("not develop", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "diverged")
    side = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "checkout", "-q", "develop")

    root = tmp_path / "updater-cache"
    stage = root / tip[:12]
    (stage / "src").mkdir(parents=True)
    (stage / managed_fetch.MARKER).write_text(tip + "\n", encoding="ascii")
    (stage / "src" / "version.py").write_text("MAJOR = 2\nMINOR = 6\nPATCH = 2\n", encoding="utf-8")
    mirror = root / ".cache.git"
    syncs, rest = [], []

    def sync(stage_root, origin, run):
        assert stage_root == root and origin == A.ORIGIN
        syncs.append(origin)
        if not mirror.exists():
            _git(repo, "clone", "--quiet", "--bare", str(repo), str(mirror))
        return mirror

    def api(base, candidate):
        rest.append((base, candidate))
        return False  # quota exhausted or bounded history incomplete

    monkeypatch.setattr(A, "_sync_cache", sync)
    monkeypatch.setattr(managed_fetch, "is_forward", api)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo))
    assert A.validate_staged(stage, tip, old)
    assert syncs == [A.ORIGIN] and rest == [(old, tip)]
    # Immutable graph evidence is reused by later checks and the supervisor.
    assert A.validate_staged(stage, tip, old)
    assert A.official_ancestor(root, stage, old, tip)
    assert syncs == [A.ORIGIN] and rest == [(old, tip)]
    assert not A.is_forward(stage, tip, old)
    assert not A.is_forward(stage, side, tip)
    assert not A.official_ancestor(root, stage, old, side)  # off develop
    assert not A.is_forward(stage, "junk", tip)
    # Dirty developer files are never an input to the cache proof.
    (repo / "src" / "version.py").write_text("dirty", encoding="utf-8")
    assert A.validate_staged(stage, tip, old)


def test_boot_owner_never_registers_legacy_timer(tmp_path, monkeypatch, capsys):
    import install_location
    import pytest
    root, home = tmp_path / "app", tmp_path / "cfg"
    root.mkdir()
    (root / install_location.BOOT_SERVICE_MARKER).write_text("registration")
    for enable in (False, True):
        assert A.install_timer(root, home=home, enable=enable,
                               run=lambda *_a, **_k: pytest.fail("unexpected systemctl")) == []
    assert not home.exists()
    monkeypatch.setattr(sys, "platform", "linux")
    assert A.main(["--install-timer", "--installed", str(root)]) == 0
    assert "legacy timer not installed" in capsys.readouterr().out


@pytest.mark.parametrize("side", ["installed", "stage"])
@pytest.mark.parametrize("failure", [PermissionError, FileNotFoundError])
def test_restart_proof_refuses_incomplete_tree_and_recovers(tmp_path, monkeypatch, side, failure):
    """A scandir error after valid source bytes is not a complete manifest."""
    import version

    old, tip = "b" * 40, "a" * 40
    installed, stage = tmp_path / "installed", tmp_path / "cache" / tip[:12]
    for root, revision, value in ((installed, old, 1), (stage, tip, 2)):
        (root / "src" / "late").mkdir(parents=True)
        (root / "src" / ".smoothcast-build").write_text(revision + "\n", encoding="ascii")
        (root / "src" / "main.py").write_text(f"value = {value}\n", encoding="utf-8")
        (root / "src" / "late" / "worker.py").write_text("value = 3\n", encoding="utf-8")
    (stage.parent / "staged.json").write_text(json.dumps({"commit": tip}), encoding="utf-8")
    monkeypatch.setattr(A, "managed_running_commit", lambda _: None)
    monkeypatch.setattr(version, "RUNNING_REVISION", old)
    bad = (installed if side == "installed" else stage) / "src" / "late"
    scandir = os.scandir

    def refusing(path):
        if Path(path) == bad:
            raise failure("synthetic unreadable directory")
        return scandir(path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", refusing)
        assert A._tree_manifest(installed if side == "installed" else stage) == ({}, "unreadable")
        assert not A.service_restart_proof(installed, stage, tip)
    assert A.service_restart_proof(installed, stage, tip)


def test_latest_qualified_tip_swallows_only_the_real_fetch_error(tmp_path, monkeypatch):
    import managed_fetch

    installed, green, pending = "b" * 40, "c" * 40, "d" * 40
    monkeypatch.setattr(A, "_sync_cache", lambda *args: (_ for _ in ()).throw(FileNotFoundError("git")))

    def kwargs():
        return dict(tip_fn=lambda: pending, verdict_fn=lambda sha: False,
                    fetch=lambda _: _runs(head_sha=green))

    def failing(error):
        def history(_limit):
            raise error
        return history

    monkeypatch.setattr(managed_fetch, "recent_history", failing(managed_fetch.FetchError("offline")))
    assert A.latest_qualified_tip(tmp_path, installed, **kwargs()) == pending
    # A different class that merely shares the name is not a history fetch failure.
    lookalike = type("FetchError", (RuntimeError,), {})("unrelated")
    monkeypatch.setattr(managed_fetch, "recent_history", failing(lookalike))
    with pytest.raises(RuntimeError, match="unrelated"):
        A.latest_qualified_tip(tmp_path, installed, **kwargs())


@pytest.mark.parametrize("uncertain", [
    {"playback": None}, {"playback": 0}, {"playback": ""}, {"playback": []},
    {"primaries": False}, {"primaries": 0.0}, {"primaries": None},
    {"primaries": -1}, {"primaries": "0"},
])
def test_automatic_install_requires_positive_idle_evidence(tmp_path, uncertain):
    inputs = {"primaries": 0, "playback": False, **uncertain}
    assert gate(**inputs) == "wait"
    action, events, _ = _cycle(tmp_path, facts=inputs)
    assert action == "wait" and [event[0] for event in events] == ["stage"]


def test_verified_non_disruptive_settlement_does_not_require_idle_facts():
    assert gate(**SETTLE, primaries=None, playback=None) == "settle"
    assert gate(primaries=0, playback=False) == "start"


@pytest.mark.parametrize("primaries", [False, 0.0, None, "0"])
def test_pending_launch_does_not_accept_malformed_process_count(tmp_path, primaries):
    facts = {"activation_state": "awaiting_launch", "activation_target": TIP,
             "running_commit": TIP, "primaries": primaries}
    assert A.run_once(
        tmp_path, stage_root=tmp_path / "stage", facts=lambda _: facts,
        flip=lambda *_: pytest.fail("must not flip"), apply=lambda *_: pytest.fail("must not apply"),
        resume_launch=lambda *_: pytest.fail("unknown process count"),
        tip_fn=lambda: TIP) == "none"
