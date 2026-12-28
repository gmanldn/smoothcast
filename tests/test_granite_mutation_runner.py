"""Granite 1: inexpensive evidence checks and a real isolated runner smoke."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import reliability_mutations as rm  # noqa: E402


def test_named_selection_is_exact_and_default_keeps_full_catalogue():
    assert rm.select_mutations(None) == rm.MUTATIONS
    names = ["runway-round-down", "update-unknown-peer-idle"]
    assert [m.name for m in rm.select_mutations(names)] == names
    for invalid in (["runway"], [names[0], names[0]]):
        with pytest.raises(ValueError):
            rm.select_mutations(invalid)


@pytest.mark.parametrize("classname,name,valid", [
    ("tests.test_example", "test_selected", True),
    ("test_example", "test_selected[case]", True),
    ("tests.test_other", "test_selected", False),
    ("tests.test_example", "test_selected_extra", False),
    ("tests.test_example", "test_selected[bad", False),
])
def test_junit_must_match_selected_function(tmp_path, classname, name, valid):
    report = tmp_path / "junit.xml"
    report.write_text(f'<testsuite><testcase classname="{classname}" name="{name}"/></testsuite>',
                      encoding="utf-8")
    if valid:
        assert rm.evidence(report, "tests/test_example.py::test_selected") == {(classname, name): "passed"}
    else:
        with pytest.raises(ValueError, match="unselected"):
            rm.evidence(report, "tests/test_example.py::test_selected")


@pytest.mark.skipif(shutil.which("git") is None, reason="disposable Git worktree smoke needs Git")
def test_real_worktree_smoke_distinguishes_kill_survival_and_invalid(tmp_path, monkeypatch, capfd):
    # No installed SmoothCast, external network or receivers: a tiny disposable Git repository.
    root = tmp_path / "repo"
    root.mkdir()
    (root / "src").mkdir()
    (root / "tests").mkdir()
    # The mutation subprocess loads its evidence wrapper from the committed tree.
    wrapper = root / "scripts" / "ci" / "mutation_pytest.py"
    wrapper.parent.mkdir(parents=True)
    shutil.copyfile(Path(rm.__file__).with_name("mutation_pytest.py"), wrapper)
    source = root / "src" / "example.py"
    original = "def answer():\n    return 1\n\nunused = 0\n"
    source.write_text(original, encoding="utf-8")
    (root / "tests" / "test_example.py").write_text(
        "from example import answer\n\ndef test_selected():\n    assert answer() == 1\n", encoding="utf-8")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, text=True, timeout=10)

    git("init", "--template=")
    git("add", ".")
    git("-c", "user.name=Granite", "-c", "user.email=granite@example.invalid",
        "commit", "--no-gpg-sign", "-m", "fixture")
    before = git("worktree", "list", "--porcelain")
    selector = "tests/test_example.py::test_selected"
    mutations = (
        rm.Mutation("kill", "src/example.py", "return 1", "return 2", selector),
        rm.Mutation("survive", "src/example.py", "unused = 0", "unused = 1", selector),
        rm.Mutation("missing", "src/missing.py", "return 1", "return 2", selector),
    )
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    assert rm.run(root, mutations) == 1
    output = capfd.readouterr().out
    assert "kill: killed" in output and "survive: survived" in output and "missing: invalid" in output
    assert "Mutation score: 1/3" in output
    assert source.read_text(encoding="utf-8") == original
    assert git("status", "--porcelain") == ""
    assert git("worktree", "list", "--porcelain") == before
