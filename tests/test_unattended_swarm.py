"""The proof that nobody has to set up magnet downloads must itself press nothing (#10789). Offline."""
from pathlib import Path
import re
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import unattended_swarm as proof  # noqa: E402

TEXT = (ROOT / "scripts" / "ci" / "unattended_swarm.py").read_text(encoding="utf-8")


def test_nothing_in_the_proof_sets_downloads_up():
    code = TEXT.split('"""', 2)[2]
    assert not re.search(r"--link-check|--setup-peer|link_setup\"|portal_link_magnet|set_up\(", code.replace('.get("link_setup")', ""))


class Host(proof.Unattended):
    """The room's answers without an app."""

    def __init__(self, offered):
        self.offered, self.asked, self.shown = offered, 0, []
        self.room = self

    def state(self):
        self.asked += 1
        return {"link_capabilities": self.offered[min(self.asked, len(self.offered)) - 1], "link_magnet_setup": "failed"}

    def why(self):
        return "a plain sentence"

    def log(self):
        return ""


def test_downloads_count_as_ready_only_with_youtube_beside_them(monkeypatch):
    monkeypatch.setattr(proof.time, "sleep", lambda _seconds: None)
    both = {"magnet": True, "youtube": True}
    host = Host([{}, {"magnet": True, "youtube": False}, {"magnet": False, "youtube": True}, both])
    host.ready()
    assert host.asked == 4 and [row["setup"] for row in host.shown] == ["failed"]
    with pytest.raises(proof.LifecycleError, match="a plain sentence"):
        Host([{"magnet": True}]).ready(0)


def test_the_source_proof_runs_on_a_plain_debian_without_hiding_a_failure():
    text = (ROOT / ".github/workflows/unattended-downloads.yml").read_text(encoding="utf-8")
    job = yaml.safe_load(text)["jobs"]["source"]
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    assert "debian:13" in commands and "unattended_swarm.py" in commands and "|| true" not in commands
    assert "continue-on-error" not in text and not re.search(r"install[^\n]*(slirp4netns|bubblewrap)", commands)
