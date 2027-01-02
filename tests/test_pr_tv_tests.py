"""A PR that breaks the code that watches the TV is held before it merges (#10658)."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts" / "ci")]
import hold_ledger
import pr_ratchets
import pr_tv_tests

WATCH = "src/receiver_watch.py"
TEST = '''from pathlib import Path


def test_the_end_is_seen():
    assert "broken" not in (Path(__file__).parents[1] / "src/receiver_watch.py").read_text()
'''


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def _commit(repo: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "step", "--allow-empty")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    # The hermetic HOME hides user-site packages from the child pytest.
    monkeypatch.setenv("PYTHONPATH", str(Path(pytest.__file__).resolve().parents[1]))
    monkeypatch.setenv("SMOOTHCAST_PERMIT_HELD", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "t")
    return repo


LISTED = {pr_tv_tests.LIST: "# list\nsrc/receiver_*.py\ntests/test_watch.py\n", "tests/test_watch.py": TEST}


def _check(repo: Path, base: str) -> int:
    return pr_tv_tests.check(repo, base, runner=pr_ratchets.run_tests)  # no xdist needed here


def test_a_new_failure_holds_the_pr_and_the_queue_can_name_it(repo, capsys):
    base = _commit(repo, {**LISTED, WATCH: "fine"})
    _commit(repo, {WATCH: "broken"})
    assert _check(repo, base) == 1
    named = [m[1] for line in capsys.readouterr().out.splitlines() if (m := hold_ledger._NEW_HIT.search(line))]
    assert named == ["tests/test_watch.py::test_the_end_is_seen"]


def test_green_and_already_red_on_develop_do_not_hold(repo, capsys):
    base = _commit(repo, {**LISTED, WATCH: "fine"})
    _commit(repo, {WATCH: "fine too"})
    assert _check(repo, base) == 0
    red = _commit(repo, {WATCH: "broken"})
    _commit(repo, {"src/receiver_other.py": ""})
    capsys.readouterr()
    assert _check(repo, red) == 0
    assert "already red on develop" in capsys.readouterr().out


def test_a_pr_cannot_take_its_test_or_its_file_off_the_list(repo):
    base = _commit(repo, {**LISTED, WATCH: "fine"})
    _commit(repo, {WATCH: "broken", pr_tv_tests.LIST: "src/other.py\n"})
    assert WATCH in pr_tv_tests.touched(repo, base)
    assert _check(repo, base) == 1


def test_the_pr_that_brings_the_list_runs_it_and_no_list_at_all_holds(repo):
    bare = _commit(repo, {WATCH: "fine"})
    assert _check(repo, bare) == 1
    _commit(repo, LISTED)
    assert pr_tv_tests.touched(repo, bare) == ["tests/test_watch.py", pr_tv_tests.LIST]
    assert _check(repo, bare) == 0


def test_a_run_over_its_limit_holds(repo):
    base = _commit(repo, {**LISTED, WATCH: "fine"})

    def slow(tree, files):
        raise subprocess.TimeoutExpired("pytest", 180.0)
    assert pr_tv_tests.check(repo, base, runner=slow) == pr_ratchets.UNVERIFIED


@pytest.mark.parametrize("change, run", [
    ({WATCH: "two"}, True), ({"src/receiver_new.py": ""}, True), ({"tests/test_watch.py": TEST + "#"}, True),
    ({"src/portal.py": ""}, False), ({"docs/receiver_watch.md": ""}, False)])
def test_only_tv_code_starts_the_tests(repo, monkeypatch, capsys, change, run):
    base = _commit(repo, {**LISTED, WATCH: "one"})
    _commit(repo, change)
    monkeypatch.chdir(repo)
    assert pr_tv_tests.main(["--base", base, "--touched"]) == 0
    assert capsys.readouterr().out == f"run={str(run).lower()}\n"


def test_moving_the_file_away_still_counts(repo):
    base = _commit(repo, {**LISTED, WATCH: "one"})
    _git(repo, "mv", WATCH, "src/elsewhere.py")
    _commit(repo, {})
    assert pr_tv_tests.touched(repo, base) == [WATCH]


def test_every_line_of_the_real_list_names_something():
    lines = pr_ratchets.listed((ROOT / pr_tv_tests.LIST).read_text(encoding="utf-8"))
    assert [line for line in lines if not list(ROOT.glob(line))] == []
    assert {"tests/test_tv_quiet_end.py", "tests/test_receiver_watch.py", "tests/test_pychromecast_backend.py",
            "src/receiver_*.py", "src/cast_receiver_*.py", "src/pychromecast_backend.py",
            "src/headless_owner_status.py", "src/headless_pace.py"} <= set(lines)


def _steps(workflow: str, job: str) -> dict[str, dict]:
    yaml = pytest.importorskip("yaml")
    text = (ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8")
    return {step.get("name", step.get("uses", "")): step for step in yaml.safe_load(text)["jobs"][job]["steps"]}


def test_it_runs_in_the_job_the_coordinator_waits_for_even_after_another_red_step():
    steps = _steps("pr-identity.yml", "ratchets")
    select = steps["Does this PR touch the code that talks to the TV?"]
    assert "pr_tv_tests.py" in select["run"] and "--touched" in select["run"]
    assert (select["id"], select["if"]) == ("tv", "${{ !cancelled() }}")
    hold = steps["Hold the PR on a new TV-test failure"]
    assert hold["if"] == "${{ !cancelled() && steps.tv.outputs.run == 'true' }}"
    assert "pr_tv_tests.py" in hold["run"]
    assert "continue-on-error" not in select and "continue-on-error" not in hold


def test_the_daily_check_runs_its_tests_without_a_verdict_and_still_ends_red():
    steps = _steps("deferred-health.yml", "nightly")
    verdict = steps["Publish exact develop CI verdict"]
    assert "continue-on-error" not in verdict and 'exit "$result"' in verdict["run"]
    assert steps["Install headless diagnostics"]["if"] == "${{ !cancelled() }}"
    for name in ("Fast static safeguards", "Outcome scoreboard is current",
                 "Representative security and reliability regressions"):
        assert steps[name]["if"] == "${{ !cancelled() && steps.install.outcome == 'success' }}"
        assert "continue-on-error" not in steps[name]
    for test in ("test_tv_quiet_end", "test_receiver_watch", "test_pychromecast_backend"):
        assert f"tests/{test}.py" in steps["Representative security and reliability regressions"]["run"]
