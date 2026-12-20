"""Focused check output must not disguise missing tests or failed checks."""
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_check as check


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_good.py").write_text("def test_ok(): pass\n")
    monkeypatch.setattr(check.agent, "ROOT", tmp_path)
    log = tmp_path / "private.log"

    def save(kind, output):
        log.write_text(output)
        return log

    monkeypatch.setattr(check.agent, "private_log_path", save)
    return log


def test_targets_reject_options_globs_missing_duplicate_and_escape(workspace, tmp_path):
    root = workspace.parent
    for paths in ([], ["--collect-only"], ["tests/*.py"], ["tests/../test_good.py"],
                  ["tests/test_missing.py"], ["tests/test_good.py"] * 2):
        with pytest.raises(ValueError):
            check.targets(paths, root)
    assert check.targets(["tests/test_good.py"], root) == ["tests/test_good.py"]


def test_symlink_outside_checkout_is_rejected(workspace, tmp_path):
    outside = tmp_path.parent / "test_outside.py"
    outside.write_text("def test_outside(): pass\n")
    try:
        (workspace.parent / "tests/test_link.py").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")
    with pytest.raises(ValueError):
        check.targets(["tests/test_link.py"], workspace.parent)


def test_plain_success_only():
    assert check.plain_success("..... [100%]\n5 passed in 0.20s\n")
    for output in ("...s [100%]\n3 passed, 1 skipped in 1s\n",
                   "1 passed in 0.01s\nwarning\n", "warning\n1 passed in 0.01s\n",
                   "no tests ran in 0.01s\n", "unexpected\n2 passed in 1s\n"):
        assert not check.plain_success(output)


def test_long_success_compact_with_exact_private_output(workspace, monkeypatch, capsys):
    output = ("." * 70 + " [ 10%]\n") * 10 + "700 passed in 1.25s\n"

    def run(command, timeout):
        assert command[1:] == ["-m", "pytest", "-q", "-p", "no:cacheprovider",
                               "tests/test_good.py"]
        assert timeout == 90
        return subprocess.CompletedProcess(command, 0, output, ""), ""

    monkeypatch.setattr(check.agent, "run_headless_check", run)
    assert check.main(["tests/test_good.py"]) == 0
    report = capsys.readouterr().out
    assert "700 passed" in report and len(report) < len(output)
    assert workspace.read_text() == output


@pytest.mark.parametrize("code,output,stderr", [
    (1, "FAILED tests/test_good.py::test_ok\n" + "noise\n" * 300, "traceback\n"),
    (0, "." * 600 + "\n1 passed, 1 skipped in 1s\n", ""),
    (0, "." * 600 + "\n1 passed in 1s\n", "warning\n"),
    (5, "no tests ran\n", ""),
    (-15, "interrupted\n", ""),
])
def test_failure_skip_warning_and_signal_not_compacted(workspace, monkeypatch, capsys,
                                                       code, output, stderr):
    monkeypatch.setattr(check.agent, "run_headless_check",
                        lambda *a, **k: (subprocess.CompletedProcess([], code, output, stderr), ""))
    assert check.main(["tests/test_good.py"]) == (code if code >= 0 else 128 - code)
    assert output + stderr in capsys.readouterr().out
    assert workspace.read_text() == output + stderr


def test_missing_log_means_no_omission(workspace, monkeypatch, capsys):
    output = "." * 600 + "\n600 passed in 1s\n"
    monkeypatch.setattr(check.agent, "run_headless_check",
                        lambda *a, **k: (subprocess.CompletedProcess([], 0, output, ""), ""))
    monkeypatch.setattr(check.agent, "private_log_path", lambda *a: None)
    assert check.main(["tests/test_good.py"]) == 0
    captured = capsys.readouterr()
    assert output in captured.out
    assert "no output compacted" in captured.err


def test_no_permit_or_timeout_is_unverified(workspace, monkeypatch, capsys):
    monkeypatch.setattr(check.agent, "run_headless_check",
                        lambda *a, **k: (None, "shared budget unavailable"))
    assert check.main(["tests/test_good.py"]) == 2
    assert "UNVERIFIED" in capsys.readouterr().err
    assert not workspace.exists()
