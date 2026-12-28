"""A frozen (MSI) build never runs git, setup or an updater, even beside a hostile .git (#533)."""
from __future__ import annotations

from pathlib import Path
import sys
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cli  # noqa: E402
import update_action  # noqa: E402
import version  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def test_frozen_build_gets_an_inert_runner_that_cannot_apply():
    with mock.patch.object(sys, "frozen", True, create=True):
        runner = update_action.frozen_runner("develop")
    assert isinstance(runner, update_action.UnavailableRunner)
    assert runner.snapshot()["can_update"] is False
    assert runner.apply(confirmed=True)["ok"] is False


def test_source_checkout_is_unaffected():
    with mock.patch.object(sys, "frozen", False, create=True):
        assert update_action.frozen_runner("develop") is None


def test_source_runner_never_spawns_git_when_frozen_with_a_hostile_nested_git(tmp_path):
    (tmp_path / ".git").mkdir()
    calls = []
    runner = update_action.UpdateRunner(tmp_path, git=lambda *a, **k: calls.append(a) or "true")
    with mock.patch.object(sys, "frozen", True, create=True), \
            mock.patch("subprocess.run", side_effect=AssertionError("spawned a process")):
        state, why = runner._eligible()
    assert state == "current" and "installer" in why and calls == []


def _frozen_cli(flag, capsys):
    with mock.patch.object(sys, "frozen", True, create=True), \
            mock.patch.object(sys, "argv", ["SmoothCastCLI", flag]), \
            mock.patch.object(version, "read_checkout_revision",
                              side_effect=AssertionError("read a neighbouring .git")), \
            mock.patch("subprocess.run", side_effect=AssertionError("spawned a process")), \
            mock.patch("subprocess.Popen", side_effect=AssertionError("spawned a process")):
        assert cli.main() == 0
    return capsys.readouterr().out.strip()


def test_frozen_version_and_build_id_report_semver_without_git_or_a_neighbouring_checkout(capsys):
    # The test checkout itself has a .git beside src/: the hostile nested case.
    assert (ROOT / ".git").exists()
    for flag in ("--version", "-V", "--build-id"):
        assert _frozen_cli(flag, capsys) == f"SmoothCast {version.label()}"


def test_source_build_id_still_names_the_checkout_revision(capsys):
    sha = "a" * 40
    with mock.patch.object(sys, "frozen", False, create=True), \
            mock.patch.object(sys, "argv", ["smoothcast", "--build-id"]), \
            mock.patch.object(version, "read_checkout_revision", return_value=sha):
        assert cli.main() == 0
    assert capsys.readouterr().out.strip() == f"SmoothCast {version.label()}+g{sha[:12]}"


def test_frozen_payload_ships_no_source_installer_and_src_never_runs_the_shortcut_manager():
    spec = (ROOT / "packaging" / "SmoothCast.spec").read_text(encoding="utf-8")
    assert '"setup"' not in spec and "bootstrap" not in spec and "shortcuts" not in spec
    users = [path.name for path in sorted((ROOT / "src").glob("*.py"))
             if "shortcuts.py" in path.read_text(encoding="utf-8")]
    assert users == []                 # the MSI owns the only Start Menu registration (#531)


def test_a_bundle_names_the_commit_baked_into_it_and_nothing_else(tmp_path, capsys):
    sha = "c" * 40
    (tmp_path / "build_commit.txt").write_text(sha + "\n", encoding="ascii")
    with mock.patch.object(sys, "_MEIPASS", str(tmp_path), create=True):
        for flag in ("--version", "--build-id"):
            assert _frozen_cli(flag, capsys) == f"SmoothCast {version.label()}+g{sha[:12]}"
        (tmp_path / "build_commit.txt").write_text("not a commit", encoding="ascii")
        assert _frozen_cli("--version", capsys) == f"SmoothCast {version.label()}"
