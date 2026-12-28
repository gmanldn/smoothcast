"""Audit signals must detect shortcuts without penalising unchanged debt."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import review_tripwires as review


@pytest.mark.parametrize("before,after,expected", [
    ("def test_a():\n assert value == 1\n", "", {"test-removed"}),
    ("class TestA:\n def test_a(self):\n  assert value\n", "class TestB:\n def test_a(self):\n  assert value\n", {"test-removed"}),
    ("def test_a():\n assert x\n assert y\n", "def test_a():\n assert x\n", {"assertion-count-reduced"}),
    ("def test_a():\n assert x\n", "def test_a():\n assert True\n", {"tautological-assertion"}),
    ("def test_a():\n assert x == y\n", "def test_a():\n assert x == x\n", {"tautological-assertion"}),
    ("def test_a():\n assert x\n", "@pytest.mark.xfail\ndef test_a():\n assert x\n", {"test-disabled"}),
    ("@pytest.mark.parametrize('kind', ['old'])\ndef test_a():\n assert x\n",
     "@pytest.mark.parametrize('kind', ['new'])\ndef test_a():\n assert x\n",
     {"test-parameterization-changed"}),
    ("def test_a():\n assert x\n", "def test_a():\n pytest.skip('later')\n assert x\n", {"test-disabled"}),
    ("def test_a():\n assert x\n", "@SKIP_UNLESS_PERF\ndef test_a():\n assert x\n", {"test-disabled"}),
    ("class TestA:\n def test_a(self):\n  assert x\n", "@pytest.mark.skip\nclass TestA:\n def test_a(self):\n  assert x\n", {"test-disabled"}),
    ("def test_a():\n assert x\n", "def test_a():\n assert x\ndef test_a():\n assert x\n", {"test-scope-shadowed"}),
    ("def test_a():\n with pytest.raises(ValueError): work()\n", "def test_a():\n work()\n", {"assertion-count-reduced"}),
    ("def test_a():\n assert x\n", "def test_a():\n # comment\n assert x\n", set()),
    ("def test_a():\n assert x\n", "def test_a():\n assert x\n assert y\n", set()),
    ("def test_a():\n assert True\n", "\n\ndef test_a():\n assert True\n", set()),
])
def test_test_drift(before, after, expected):
    assert {kind for kind, _ in review.compare("tests/test_a.py", before, after)} == expected


@pytest.mark.parametrize("before,after,expected", [
    ("def f():\n return perform()\n", "def f():\n return True\n", {"constant-success-replacement"}),
    ("", "def f():\n try: perform()\n except Exception: return True\n", {"exception-success"}),
    ("", "def f():\n try: perform()\n except (OSError, Exception): return {'ok': True}\n", {"exception-success"}),
    ("", "def f():\n try: perform()\n except Exception: return 200, {}\n", {"exception-success"}),
    ("", "def f():\n try: perform()\n except: pass\n", {"broad-silence"}),
    ("", "def f():\n try: perform()\n except OSError: return False\n", set()),
    ("", "def f():\n try: perform()\n finally: return True\n", {"finally-return"}),
    ("", "def f():\n try: perform()\n except Exception: raise\n", set()),
    ("", "def f():\n try: perform()\n except Exception:\n  def g(): return True\n  raise\n", set()),
    ("def f():\n try: perform()\n except Exception: pass\n", "\n\ndef f():\n try: perform()\n except Exception: pass\n", set()),
])
def test_shortcut_signals(before, after, expected):
    assert {kind for kind, _ in review.compare("src/a.py", before, after)} == expected


def test_real_git_audit_is_revision_bound_and_never_imports_candidate(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    src = tmp_path / "src"
    src.mkdir()
    path = src / "a.py"
    path.write_text("raise RuntimeError('do not import')\ndef f(): return work()\n")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    path.write_text("raise RuntimeError('do not import')\ndef f(): return True\n")
    git("commit", "-qam", "change")
    head = git("rev-parse", "HEAD")
    path.write_text("def f(): return work()\n")  # dirty worktree must not mask committed change
    assert review.audit(tmp_path, base, head) == [("src/a.py", "constant-success-replacement", "f")]
    command = [sys.executable, str(Path(review.__file__).resolve()), "--root", str(tmp_path),
               "--base", base, "--head", head]
    result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0 and "REVIEW" in result.stdout
    strict = subprocess.run(command + ["--strict"], capture_output=True, text=True, timeout=20)
    assert strict.returncode == 1
    with pytest.raises(ValueError):
        review.audit(tmp_path, head, base)


def test_static_node_inventory_finds_functions_and_test_class_methods(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    path = tmp_path / "tests/test_inventory.py"
    path.parent.mkdir(parents=True)
    path.write_text("def test_direct(): pass\nclass TestCast:\n def test_method(self): pass\n")
    git("add", ".")
    git("commit", "-qm", "inventory")
    head = git("rev-parse", "HEAD")
    nodes, params = review.test_inventory(tmp_path, head, ["tests/test_inventory.py"])
    assert nodes == {"tests/test_inventory.py::test_direct",
                     "tests/test_inventory.py::TestCast::test_method"}
    assert params == {node: () for node in nodes}
