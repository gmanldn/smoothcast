"""#2342: the owner's develop only ever fast-forwards, never merges or rewrites."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent


def g(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def rig(tmp_path):
    origin, owner, other = tmp_path / "o.git", tmp_path / "owner", tmp_path / "other"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "develop", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(owner)], check=True, capture_output=True)
    g(owner, "checkout", "-q", "-B", "develop")
    (owner / "a.txt").write_text("1")
    g(owner, "add", ".")
    g(owner, "commit", "-qm", "one")
    g(owner, "push", "-q", "origin", "develop")
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True, capture_output=True)
    (other / "b.txt").write_text("2")
    g(other, "add", ".")
    g(other, "commit", "-qm", "two")
    g(other, "push", "-q", "origin", "develop")
    g(owner, "fetch", "-q", "origin")
    return owner


def test_clean_owner_behind_origin_fast_forwards(tmp_path):
    owner = rig(tmp_path)
    assert agent.sync_owner_checkout(owner) == "owner develop fast-forwarded"
    assert (owner / "b.txt").exists()
    assert agent.sync_owner_checkout(owner) == "owner develop already current"


def test_dirty_owner_is_left_alone(tmp_path):
    owner = rig(tmp_path)
    (owner / "a.txt").write_text("edited")
    assert "local changes" in agent.sync_owner_checkout(owner)
    assert not (owner / "b.txt").exists()


def test_local_only_commits_are_reported_not_moved(tmp_path):
    owner = rig(tmp_path)
    (owner / "c.txt").write_text("3")
    g(owner, "add", ".")
    g(owner, "commit", "-qm", "local")
    head = g(owner, "rev-parse", "HEAD")
    assert "1 local-only commit" in agent.sync_owner_checkout(owner)
    assert g(owner, "rev-parse", "HEAD") == head


def test_other_branch_is_left_alone(tmp_path):
    owner = rig(tmp_path)
    g(owner, "checkout", "-q", "-b", "topic")
    assert "not on develop" in agent.sync_owner_checkout(owner)
