"""Watchdog evidence must not confuse an unrelated crash with a completed suite."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import native_watchdog_probe as probe  # noqa: E402
from native_watchdog_probe import verify  # noqa: E402

HUNG = '<testcase classname="test_watchdog" name="test_a_hang"><failure/></testcase>'
PASS = '<testcase classname="test_watchdog" name="test_z_survives"/>'


def report(tmp_path, *cases):
    path = tmp_path / "report.xml"
    path.write_text("<testsuites><testsuite>" + "".join(cases) + "</testsuite></testsuites>",
                    encoding="utf-8")
    return path


def test_watchdog_accepts_only_attributed_failure_and_surviving_pass(tmp_path):
    verify(report(tmp_path, HUNG, PASS), 1)


@pytest.mark.parametrize("cases", [
    [HUNG],
    [PASS],
    [HUNG, PASS, PASS],
    [HUNG.replace("<failure/>", "<skipped/>"), PASS],
    [HUNG.replace("<failure/>", ""), PASS],
    [HUNG.replace("test_a_hang", "test_a_hang_unrelated"), PASS],
    [HUNG.replace("test_watchdog", "test_other"), PASS],
    [HUNG, PASS.replace("/>", "><failure/></testcase>")],
    [HUNG, PASS.replace("/>", "><skipped/></testcase>")],
    [HUNG, PASS.replace("test_z_survives", "test_z_survives_unrelated")],
    [HUNG.replace("<failure/>", "<failure/><skipped/>"), PASS],
])
def test_watchdog_rejects_partial_ambiguous_or_unrelated_cases(tmp_path, cases):
    with pytest.raises(RuntimeError, match="attributed failure"):
        verify(report(tmp_path, *cases), 1)


@pytest.mark.parametrize("code", [0, 2, 3, 4, 5, -9])
def test_watchdog_refuses_nonordinary_test_exit(tmp_path, code):
    with pytest.raises(RuntimeError, match="expected test failure"):
        verify(report(tmp_path, HUNG, PASS), code)


def test_watchdog_refuses_missing_or_corrupt_report(tmp_path):
    path = tmp_path / "report.xml"
    with pytest.raises(RuntimeError, match="missing or malformed"):
        verify(path, 1)
    path.write_text("<testsuite>", encoding="utf-8")
    with pytest.raises(RuntimeError, match="missing or malformed"):
        verify(path, 1)



@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinked temporary directory")
def test_watchdog_uses_one_physical_root_for_all_pytest_paths(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    physical = tmp_path / "physical"
    physical.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(physical, target_is_directory=True)
    monkeypatch.setattr(probe.tempfile, "TemporaryDirectory", lambda **kw: nullcontext(str(alias)))

    def run(command, **kwargs):
        root = physical.resolve()
        assert kwargs["cwd"] == root
        assert command[command.index("-c") + 1] == str(root / "pytest.ini")
        assert f"--rootdir={root}" in command
        assert command[-1] == str(root / "test_watchdog.py")
        assert f"--junitxml={root / 'watchdog.xml'}" in command
        assert "--timeout-method=thread" in command
        (root / "watchdog.xml").write_text(
            "<testsuites><testsuite>" + HUNG + PASS + "</testsuite></testsuites>",
            encoding="utf-8")
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(probe.subprocess, "run", run)
    probe.main()
