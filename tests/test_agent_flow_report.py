"""#2343: the agent-flow report ranks contention without network access."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_flow_report as report


def pr(number, branch, files, created="2026-12-03T00:00:00Z", merged="2026-12-03T00:01:00Z"):
    return {"number": number, "headRefName": branch, "createdAt": created, "mergedAt": merged,
            "files": [{"path": p} for p in files]}


def test_ranks_files_and_tickets_and_separates_the_version_bump():
    prs = [pr(1, "sc/issue-5-ab", ["src/version.py", "src/a.py"]),
           pr(2, "sc/issue-5-cd", ["src/version.py", "src/a.py", "src/b.py"]),
           pr(3, "sc/issue-9-ef", ["src/version.py"], merged="2026-12-03T00:10:00Z")]
    s = report.summarize(prs)
    assert s["version_file_prs"] == 3 and s["prs"] == 3
    assert s["hot_files"][0] == ("src/a.py", 2)
    assert ("src/version.py", 3) not in s["hot_files"]
    assert s["hot_tickets"][0] == (5, 2)
    assert s["merge_seconds"] == {"median": 60.0, "p90": 600.0, "max": 600.0}


def test_empty_and_malformed_rows_do_not_crash_and_render_text():
    s = report.summarize([{"headRefName": None, "files": None}, {}])
    assert s["merge_seconds"]["median"] is None
    assert "merged PRs" in report.render(s)
