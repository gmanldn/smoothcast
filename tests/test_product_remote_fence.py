"""No test may reach the real ``gh`` or a real Git remote, even from code that swallows errors (#10306)."""
import os
import subprocess
import sys

import conftest
import product_remote_fence as fence
import pytest

DIR = os.path.dirname(fence._NOTES)


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def clone(tmp_path):
    """A repository whose `origin` is a local path and whose `real` remote is not."""
    git(tmp_path, "init", "-q", "--bare", "up.git")
    git(tmp_path, "clone", "-q", "up.git", "work")
    git(tmp_path / "work", "remote", "add", "real", "https://github.invalid/owner/repo.git")
    return tmp_path / "work"


def refused(*argv, **kw):
    """The call never starts, and leaves the note that fails a test which swallowed the error."""
    assert fence.take_hits(DIR) == [], "refusals from before this test that nothing reported"
    with pytest.raises(fence.RealRemoteCall, match="must supply a fake"):
        subprocess.run(argv, capture_output=True, **kw)
    hits = fence.take_hits(DIR)
    assert len(hits) == 1, hits
    return True


@pytest.mark.parametrize("argv", [("gh", "api", "user"), ("/usr/bin/gh", "pr", "list"), ("gh.exe", "issue", "view", "1")])
def test_the_real_gh_is_refused(argv):
    assert refused(*argv)


@pytest.mark.parametrize("argv", [
    ("fetch", "-q", "real"), ("push", "real", "HEAD:refs/heads/x"), ("push", "--force-with-lease=x:1", "real", "x"),
    ("ls-remote", "real", "refs/heads/x"), ("pull", "real", "x"), ("fetch", "--depth", "1", "real"),
    ("fetch", "--all"), ("-c", "a.b=c", "fetch", "real"), ("push", "--repo", "real"),
    ("clone", "https://github.invalid/a/b.git", "x"), ("clone", "git@github.invalid:a/b.git"),
    ("ls-remote", "ssh://git@github.invalid/a/b"), ("fetch", "https://localhost.github.invalid/a")])
def test_a_network_git_command_on_a_real_remote_is_refused(clone, argv):
    assert refused("git", *argv, cwd=clone)


@pytest.mark.parametrize("wrapper", [
    ("nice", "-n", "10"), ("/usr/bin/nice", "-n10"), ("nice", "--adjustment=10"), ("nice", "--adjustment", "10"), ("nice", "-10"), ("nice",),
    ("nice", "-n", "19", "ionice", "-c", "3"), ("ionice", "-c2", "-n", "7", "--"), ("taskset", "-c", "0,1", "nice", "-n", "10")])
def test_a_priority_wrapper_does_not_hide_the_command(clone, wrapper):
    """The updater runs ``nice -n 10 git ...``, which the fence once took for a program called nice (#10528)."""
    assert refused(*wrapper, "git", "-C", str(clone), "fetch", "-q", "real")
    assert refused(*wrapper, "git", "clone", "https://github.invalid/a/b.git", "x", cwd=clone)
    assert refused(*wrapper, "gh", "api", "user")
    for free in (("git", "-C", str(clone), "fetch", "-q", "origin"), ("git", "log", "--grep", "fetch"),
                 ("echo", "git", "clone", "https://github.invalid/a/b.git"), ("python3", "gh"), ()):
        assert fence.refusal([*wrapper, *free], cwd=clone) is None


def test_the_remote_is_read_from_the_repository_the_command_names(clone, tmp_path):
    git(clone, "remote", "set-url", "origin", "https://github.invalid/owner/repo.git")
    assert refused("git", "-C", str(clone), "fetch", "-q", cwd=tmp_path)
    git(clone, "remote", "set-url", "origin", str(tmp_path / "up.git"))
    git(clone, "remote", "set-url", "--push", "origin", "https://github.invalid/owner/repo.git")
    git(clone, "fetch", "-q")
    assert refused("git", "push", "origin", "HEAD", cwd=clone)


def test_local_remotes_and_ordinary_git_stay_free(clone):
    git(clone, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "push the fetch")
    git(clone, "push", "-q", "origin", "HEAD:refs/heads/x")
    git(clone, "fetch", "-q")
    git(clone, "ls-remote", (clone.parent / "up.git").as_uri())
    assert "push the fetch" in git(clone, "log", "-1", "--format=%s", "--grep", "fetch")
    assert not fence.take_hits(DIR)


@pytest.mark.skipif(os.name != "posix", reason="the fake is a POSIX script")
def test_a_fake_gh_in_a_temporary_directory_is_allowed(tmp_path, monkeypatch):
    fake = tmp_path / "gh"
    fake.write_text("#!/bin/sh\necho fake\n")
    fake.chmod(0o755)
    assert subprocess.run([str(fake), "api"], capture_output=True, text=True).stdout == "fake\n"
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    assert subprocess.run(["gh", "api"], capture_output=True, text=True).stdout == "fake\n"


def test_a_python_child_is_fenced_and_its_refusal_is_noted():
    code = ("import subprocess\ntry:\n subprocess.run(['gh', 'api', 'user'])\n"
            "except Exception as error:\n print(type(error).__name__)\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "RealRemoteCall"
    assert fence.take_hits(DIR) == ["gh api user"]


def test_agent_helpers_are_refused_when_nothing_is_faked(monkeypatch):
    monkeypatch.syspath_prepend(os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts"))
    import agent
    import agent_repair
    for call in (lambda: agent.gh("repos/x/y/issues/1"), lambda: agent.gh_cli("issue", "view", "1")):
        with pytest.raises((fence.RealRemoteCall, SystemExit)):  # some helpers exit on any failure
            call()
        assert fence.take_hits(DIR)
    try:
        agent_repair.start_held_repair(agent)
    except fence.RealRemoteCall:
        pass
    assert fence.take_hits(DIR)


def test_the_check_after_every_test_reads_the_notes_the_fence_writes():
    """A module importing ``tests.conftest`` ran conftest twice, so whole runs checked a folder nothing wrote to."""
    assert DIR == os.path.dirname(fence._NOTES) == str(conftest._FENCE_DIR)
    assert "tests.conftest" not in sys.modules


def test_a_swallowed_refusal_still_fails_the_test(tmp_path):
    """Runs a small suite under this conftest: the test body passes, the fence fails it."""
    body = "import subprocess\ndef test_quiet():\n    try:\n        subprocess.run(['gh', 'api', 'user'])\n    except Exception:\n        pass\n"
    here, site = os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.dirname(pytest.__file__))
    (tmp_path / "test_quiet.py").write_text(body)
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "conftest", "-p", "no:cacheprovider",
                           "--rootdir", str(tmp_path), str(tmp_path / "test_quiet.py")], cwd=tmp_path, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": os.pathsep.join([here, site, os.environ["PYTHONPATH"]])})
    assert "1 passed" in done.stdout and "1 error" in done.stdout, done.stdout + done.stderr
    assert "reached for the real product remote without a fake: gh api user" in done.stdout
