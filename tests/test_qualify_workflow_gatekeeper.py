"""Structure of the promotion gatekeeper wiring in qualify-test.yml."""
from __future__ import annotations

from pathlib import Path

import subprocess
import os
import shutil

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "qualify-test.yml"
DOC = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
JOBS = DOC["jobs"]
DOC_ON = DOC.get("on") or DOC[True]
LANES = ("browser-shards", "browser-journeys", "regressions", "verify", "strict-release")


def _qualification_bash(*, windows=None, git=None, environ=None):
    """Use Git for Windows' Bash, never the Windows WSL launcher."""
    windows = os.name == "nt" if windows is None else windows
    if not windows:
        return "bash"
    git = shutil.which("git") if git is None else git
    environ = os.environ if environ is None else environ
    roots = list(Path(git).parents) if git else []
    roots.extend(Path(environ[key]) / "Git"
                 for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)")
                 if environ.get(key))
    for root in roots:
        candidate = root / "bin" / "bash.exe"
        if candidate.is_file() and (root / "cmd" / "git.exe").is_file():
            return str(candidate)
    raise AssertionError("Git for Windows Bash is required for the real release gatekeeper tests")


def test_windows_qualification_bash_uses_git_install_not_wsl(tmp_path):
    root = tmp_path / "Git"
    (root / "cmd").mkdir(parents=True)
    (root / "bin").mkdir()
    git = root / "cmd" / "git.exe"
    bash = root / "bin" / "bash.exe"
    git.touch()
    bash.touch()
    assert _qualification_bash(windows=True, git=str(git), environ={}) == str(bash)
    assert _qualification_bash(windows=False) == "bash"
    bash.unlink()
    with pytest.raises(AssertionError, match="Git for Windows Bash"):
        _qualification_bash(windows=True, git=str(git), environ={})


def steps(job):
    return JOBS[job]["steps"]


def test_plan_reserves_after_planning_and_gates_every_lane_on_the_reservation():
    ids = [s.get("id") for s in steps("plan")]
    assert ids.index("reserve") > ids.index("plan")
    assert JOBS["plan"]["outputs"]["qualify"] == "${{ steps.reserve.outputs.qualify }}"
    reserve = next(s for s in steps("plan") if s.get("id") == "reserve")
    assert "promotion_github.py" in reserve["run"] and " admit " in reserve["run"]
    assert reserve["env"]["GH_TOKEN"] == "${{ github.token }}"
    perms = JOBS["plan"]["permissions"]
    assert perms["issues"] == "write" and perms["contents"] == "read"


def test_reservation_precedes_every_lane_by_dependency():
    for lane in ("browser-shards", "regressions", "verify"):
        assert "plan" in (JOBS[lane]["needs"] if isinstance(JOBS[lane]["needs"], list) else [JOBS[lane]["needs"]])
        assert "needs.plan.outputs.qualify == 'true'" in JOBS[lane]["if"]


def test_held_admission_never_marks_qualify_true():
    reserve = next(s for s in steps("plan") if s.get("id") == "reserve")
    run = reserve["run"]
    assert "qualify=false" in run and "admitted=true" in run


def test_gatekeeper_runs_even_when_cancelled_after_every_lane_and_promotion():
    job = JOBS["gatekeeper"]
    for need in ("plan", *LANES[1:], "promote", "report-incomplete"):
        assert need in job["needs"]
    cond = " ".join(job["if"].split())
    assert "always()" in cond and "!cancelled()" not in cond
    assert "needs.plan.outputs.qualify == 'true'" in cond
    assert job["permissions"]["issues"] == "write"
    text = yaml.dump(job["steps"])
    assert "conclude" in text and "--lane" in text and "red-recorded" in text
    assert "--no-blocker-ticket" in text
    assert "continue-on-error" not in job


def test_next_cycle_waits_for_the_gatekeeper_and_is_not_timer_driven():
    assert set(DOC_ON) == {"workflow_dispatch"}
    assert "continue-qualification" not in JOBS
    assert JOBS["plan"]["if"].count("github.event_name == 'workflow_dispatch'") == 1
    assert "inputs.continuation != true" in JOBS["plan"]["if"]
    assert "promote" in JOBS["gatekeeper"]["needs"]
    assert "retry" not in JOBS["gatekeeper"]["name"].lower()
    assert "expire" not in yaml.dump(JOBS["gatekeeper"]).lower()
    assert not any(job.get("permissions", {}).get("actions") == "write"
                   for job in JOBS.values())
    assert "gh workflow run qualify-test.yml" not in yaml.dump(JOBS)
    assert DOC_ON["workflow_dispatch"]["inputs"]["continuation"]["default"] is False


# ---------------------------------------------- durable state, flags, recovery

def promote_step():
    return next(s for s in steps("promote") if s.get("id") == "promote")


def test_promote_pulls_state_first_and_pushes_always_after():
    ids = [s.get("name", "") for s in steps("promote")]
    pull = next(i for i, n in enumerate(ids) if "Pull durable promotion state" in n)
    push = next(i for i, n in enumerate(ids) if "Push durable promotion state" in n)
    promote = next(i for i, s in enumerate(steps("promote")) if s.get("id") == "promote")
    reopen = next(i for i, s in enumerate(steps("promote")) if s.get("id") == "reopen")
    assert pull < promote < reopen < push
    assert steps("promote")[push]["if"].startswith("always()")  # never skipped by a red promote
    assert JOBS["promote"]["permissions"]["issues"] == "write"
    assert "contents: write" not in WORKFLOW.read_text(encoding="utf-8")


def test_promote_passes_exact_sha_flags_and_builds():
    run = promote_step()["run"]
    for flag in ("--decision-store", "--promotion-state", "--build"):
        assert flag in run
    assert "promotion-state.json" in yaml.dump(JOBS["promote"]) and "decisions.json" in yaml.dump(JOBS["promote"])
    assert "promoted" in JOBS["promote"]["outputs"] and "resolved_ticket" in JOBS["promote"]["outputs"]
    assert "candidate_created" in JOBS["promote"]["outputs"]


def test_reopen_runs_only_after_confirmed_promotion_and_tolerates_wait():
    reopen = next(s for s in steps("promote") if s.get("id") == "reopen")
    assert "steps.promote.outputs.promoted == 'true'" in reopen["if"]
    run = reopen["run"]
    assert "promotion_cycle.py reopen" in run and "--test-tip" in run and "--develop" in run
    assert "10)" in run or "= 10" in run  # exit 10 is wait, not failure


def test_recovery_is_owner_dispatched_through_the_same_state():
    inputs = DOC_ON["workflow_dispatch"]["inputs"]
    assert inputs["recovery_mode"]["options"] == ["none", "fix", "infra_retry"]
    ids = [s.get("id") for s in steps("plan")]
    assert ids.index("recover") < ids.index("reserve")
    rec = next(s for s in steps("plan") if s.get("id") == "recover")
    assert "promotion_cycle.py recover" in rec["run"] and "--authorised-by" in rec["run"]
    assert "promotion_github.py" in rec["run"] and " pull " in rec["run"] and " push " in rec["run"]
    assert "inputs.recovery_mode" in rec["if"]


def _recover_runs(mode, qualify="true"):
    """Evaluate the recover step's `if` for a given recovery_mode input value."""
    cond = next(s for s in steps("plan") if s.get("id") == "recover")["if"]
    expr = cond.replace("inputs.recovery_mode", repr(mode)).replace(
        "steps.plan.outputs.qualify", repr(qualify)).replace("&&", " and ").replace("||", " or ")
    return bool(eval(expr, {"__builtins__": {}}))


def test_recovery_step_never_runs_without_an_owner_selected_mode():
    """push and schedule runs have no inputs: an empty mode made the step run and fail the plan job."""
    assert _recover_runs("") is False
    assert _recover_runs("none") is False
    assert _recover_runs("fix") is True
    assert _recover_runs("infra_retry") is True
    assert _recover_runs("fix", qualify="false") is False


@pytest.mark.parametrize("event,continuation,expected", [
    ("workflow_dispatch", False, True),
    ("workflow_dispatch", True, False),
    ("push", False, False),
    ("schedule", False, False),
    ("workflow_run", False, False),
    ("pull_request", False, False),
    ("repository_dispatch", False, False),
])
def test_admission_condition_rejects_automatic_events_and_retired_continuations(
        event, continuation, expected):
    condition = JOBS["plan"]["if"]
    expression = (condition.replace("github.run_attempt", "1").replace("github.repository", repr("gmanldn/smoothcast"))
                  .replace("github.event_name", repr(event))
                  .replace("inputs.continuation", repr(continuation))
                  .replace("!= true", "!= True").replace("&&", " and ").replace("||", " or "))
    assert bool(eval(expression, {"__builtins__": {}})) is expected


def test_explicit_dispatch_preserves_all_qualification_lanes():
    assert set(LANES) <= set(JOBS)
    assert JOBS["regressions"]["with"]["full"] is True
    assert JOBS["verify"]["with"]["lane"] == "full"
    assert JOBS["browser-shards"]["strategy"]["matrix"]["shard"] == list(range(1, 9))
    assert DOC["concurrency"]["cancel-in-progress"] is False
    assert DOC["concurrency"]["queue"] == "max"
    assert {"regressions", "verify", "browser-journeys", "strict-release", "promote"} <= set(
        JOBS["gatekeeper"]["needs"])


def test_every_qualification_job_rejects_replayed_admission():
    # A failed-job rerun can reuse a successful plan's output. Guard each job,
    # not merely the plan; no prior admission may start another attempt.
    for name, job in JOBS.items():
        assert job["if"].startswith("github.run_attempt == 1 &&"), name


@pytest.mark.parametrize("actor,trigger,owner,mode,seed,confirmed,expected", [
    ("gmanldn", "gmanldn", "gmanldn", "fix", "false", "false", 0),
    ("gmanldn", "gmanldn", "gmanldn", "infra_retry", "false", "true", 0),
    ("agent", "agent", "gmanldn", "fix", "false", "false", 1),
    ("gmanldn", "agent", "gmanldn", "fix", "false", "false", 1),
    ("agent", "agent", "gmanldn", "none", "true", "false", 1),
    ("agent", "agent", "gmanldn", "none", "false", "true", 1),
    ("agent", "agent", "gmanldn", "none", "false", "false", 0),
    ("", "", "", "fix", "false", "false", 1),
    ("ci-evidence", "ci-evidence", "gmanldn", "fix", "false", "false", 1),
])
def test_privileged_dispatch_authenticates_trusted_actor(
        actor, trigger, owner, mode, seed, confirmed, expected):
    plan = steps("plan")
    auth = next(s for s in plan if s.get("name") == "Authenticate privileged dispatch")
    assert plan.index(auth) < next(i for i, s in enumerate(plan) if "uses" in s)
    assert plan.index(auth) < next(i for i, s in enumerate(plan) if s.get("id") == "recover")
    assert auth["env"]["ACTOR"] == "${{ github.actor }}"
    assert auth["env"]["TRIGGERING_ACTOR"] == "${{ github.triggering_actor }}"
    assert auth["env"]["OWNER"] == "${{ github.repository_owner }}"
    env = dict(os.environ, ACTOR=actor, TRIGGERING_ACTOR=trigger, OWNER=owner,
               RECOVERY_MODE=mode, SEED_BASELINE=seed, CONFIRMED_INFRASTRUCTURE=confirmed,
               REQUESTED_VERSION="", EXPECTED_SHA="")
    result = subprocess.run([_qualification_bash(), "-c", auth["run"]], env=env, capture_output=True,
                            text=True, timeout=5, check=False)
    assert result.returncode == expected, (result.stdout, result.stderr)


@pytest.mark.parametrize("actor,version,sha,expected", [
    ("gmanldn", "2.8.0", "a" * 40, 0),
    ("agent", "2.8.0", "a" * 40, 1),
    ("agent", "", "a" * 40, 1),
])
def test_version_request_is_owner_only(actor, version, sha, expected):
    auth = next(s for s in steps("plan") if s.get("name") == "Authenticate privileged dispatch")
    env = dict(os.environ, ACTOR=actor, TRIGGERING_ACTOR=actor, OWNER="gmanldn",
               RECOVERY_MODE="none", SEED_BASELINE="false", CONFIRMED_INFRASTRUCTURE="false",
               REQUESTED_VERSION=version, EXPECTED_SHA=sha)
    result = subprocess.run([_qualification_bash(), "-c", auth["run"]], env=env, capture_output=True,
                            text=True, timeout=5, check=False)
    assert result.returncode == expected, (result.stdout, result.stderr)


@pytest.mark.parametrize("version,expected_sha,event_sha,ref,tree_sha,tree_version,remote_sha,expected", [
    ("", "", "", "", "", "", "", 0),
    ("2.8.0", "a"*40, "a"*40, "refs/heads/develop", "a"*40, "2.8.0", "a"*40, 0),
    ("2.8.0", "", "a"*40, "refs/heads/develop", "a"*40, "2.8.0", "a"*40, 1),
    ("", "a"*40, "a"*40, "refs/heads/develop", "a"*40, "2.8.0", "a"*40, 1),
    ("2.8.0", "a"*40, "b"*40, "refs/heads/develop", "b"*40, "2.8.0", "a"*40, 1),
    ("2.8.0", "a"*40, "a"*40, "refs/heads/feature", "a"*40, "2.8.0", "a"*40, 1),
    ("2.8.0", "a"*40, "a"*40, "refs/heads/develop", "b"*40, "2.8.0", "a"*40, 1),
    ("2.8.0", "a"*40, "a"*40, "refs/heads/develop", "a"*40, "2.8.1", "a"*40, 1),
    ("2.8", "a"*40, "a"*40, "refs/heads/develop", "a"*40, "2.8", "a"*40, 1),
    ("2.8.0", "a"*40, "a"*40, "refs/heads/develop", "a"*40, "2.8.0", "b"*40, 1),
    ("2.8.0", "a"*40, "a"*40, "refs/heads/develop", "a"*40, "2.8.0", "", 1),
])
def test_explicit_version_request_pins_sha_and_version_before_reservation(
        version, expected_sha, event_sha, ref, tree_sha, tree_version, remote_sha, expected):
    plan = steps("plan")
    verify = next(s for s in plan if s.get("name") == "Verify explicit version request before admission")
    assert plan.index(verify) < next(i for i, s in enumerate(plan) if s.get("id") == "plan")
    env = dict(os.environ, REQUESTED_VERSION=version, EXPECTED_SHA=expected_sha,
               GITHUB_SHA=event_sha, GITHUB_REF=ref, TREE_SHA=tree_sha,
               TREE_VERSION=tree_version, REMOTE_SHA=remote_sha)
    prefix = r'''git() {
  case "$1" in
    rev-parse) printf '%s\n' "$TREE_SHA" ;;
    ls-remote) printf '%s\trefs/heads/develop\n' "$REMOTE_SHA" ;;
    *) return 1 ;;
  esac
}
python3() { printf '%s\n' "$TREE_VERSION"; }
'''
    result = subprocess.run([_qualification_bash(), "-c", prefix + verify["run"]], env=env,
                            capture_output=True, text=True, timeout=5, check=False)
    assert result.returncode == expected, (result.stdout, result.stderr)


def test_explicit_version_request_refuses_remote_develop_movement(tmp_path):
    verify = next(s for s in steps("plan") if s.get("name") == "Verify explicit version request before admission")
    origin = tmp_path / "origin"
    origin.mkdir()

    def git(*args, cwd=tmp_path):
        return subprocess.check_output(["git", *args], cwd=cwd, text=True, stderr=subprocess.PIPE).strip()

    git("init", "-q", "-b", "develop", cwd=origin)
    git("config", "user.name", "Fixture", cwd=origin)
    git("config", "user.email", "fixture@example.invalid", cwd=origin)
    git("commit", "--allow-empty", "-qm", "first", cwd=origin)
    checkout = tmp_path / "checkout"
    git("clone", "-q", str(origin), str(checkout))
    sha = git("rev-parse", "HEAD", cwd=checkout)
    env = dict(os.environ, REQUESTED_VERSION="2.8.0", EXPECTED_SHA=sha,
               GITHUB_SHA=sha, GITHUB_REF="refs/heads/develop")
    # Use real Git objects and refs; only the version reader is substituted.
    script = "python3() { printf '2.8.0\\n'; }\n" + verify["run"]

    def run():
        return subprocess.run([_qualification_bash(), "-c", script], cwd=checkout, env=env,
                              capture_output=True, text=True, timeout=5, check=False)

    initial = run()
    assert initial.returncode == 0, (initial.stdout, initial.stderr)
    git("commit", "--allow-empty", "-qm", "advance", cwd=origin)
    assert run().returncode == 1
    assert git("rev-parse", "HEAD", cwd=checkout) == sha
    git("remote", "remove", "origin", cwd=checkout)
    assert run().returncode != 0

def test_explicit_version_request_forces_strict_promotion():
    assert "inputs.requested_version != ''" in promote_step()["env"]["STRICT"]
    assert '[ "$series" = "2.8" ]' in promote_step()["run"]
    assert set(DOC_ON) == {"workflow_dispatch"}
