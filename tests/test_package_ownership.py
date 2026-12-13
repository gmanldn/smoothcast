"""A dpkg-owned install must never be modified by the source updater (#5165). Injected runner; no dpkg."""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import package_ownership as po


def runner(returncode=0, stdout="smoothcast: /usr/lib/smoothcast/SmoothCast\n", raises=None):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        if raises:
            raise raises
        return subprocess.CompletedProcess(argv, returncode, stdout, "")
    run.calls = calls
    return run


def test_system_prefix_install_owned_by_smoothcast_is_package_managed():
    run = runner()
    assert po.package_managed(Path("/usr/lib/smoothcast"), run=run) is True
    argv, kw = run.calls[0]
    assert argv[:2] == ["dpkg", "-S"] and kw["timeout"] <= 10 and "shell" not in kw


def test_user_owned_tree_never_asks_dpkg_and_is_not_managed(tmp_path):
    run = runner()
    assert po.package_managed(tmp_path / ".local/opt/smoothcast", run=run) is False
    assert run.calls == []


def test_unowned_system_path_is_not_managed_but_unknown_fails_closed():
    assert po.package_managed(Path("/usr/lib/smoothcast"), run=runner(returncode=1, stdout="")) is False
    for err in (FileNotFoundError(), subprocess.TimeoutExpired("dpkg", 5), OSError("denied")):
        assert po.package_managed(Path("/usr/lib/smoothcast"), run=runner(raises=err)) is None


def test_other_package_owning_the_path_still_counts_as_package_managed():
    run = runner(stdout="other-pkg: /usr/lib/smoothcast\n")
    assert po.package_managed(Path("/usr/lib/smoothcast"), run=run) is True


def test_source_update_allowed_only_when_clearly_not_package_managed(tmp_path):
    assert po.source_update_allowed(tmp_path / "x", run=runner()) is True
    assert po.source_update_allowed(Path("/usr/lib/smoothcast"), run=runner()) is False
    assert po.source_update_allowed(Path("/usr/lib/smoothcast"), run=runner(raises=OSError())) is False


def test_notice_is_truthful_and_leaves_the_privileged_step_to_the_user():
    text = po.update_notice("2.8.2")
    assert "2.8.2" in text and "will not change it itself" in text and "sudo apt install smoothcast" in text
