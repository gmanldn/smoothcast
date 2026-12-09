"""Promotion replay is advisory and safely resumable."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import replay_promotion_notices as replay  # noqa: E402

SHA, PREVIOUS = "a" * 40, "b" * 40
REPO = "gmanldn/smoothcast"


def test_resume_and_dedupe_after_partial_failure(monkeypatch):
    monkeypatch.setattr(replay, "promotion_record", lambda *a: (SHA, PREVIOUS, 10, 2))
    monkeypatch.setattr(replay.pt, "git", lambda *a:
                        "MAJOR = 2\nMINOR = 6\nPATCH = 783" if a[0] == "show"
                        else " ".join(f"#{n}" for n in range(1, 206)))
    monkeypatch.setattr(replay.time, "sleep", lambda _: None)
    monkeypatch.setattr(replay, "BATCH_LIMIT", 110)
    monkeypatch.setattr(replay, "REQUEST_LIMIT", 1000)
    monkeypatch.setattr(replay.Budget, "__init__", lambda self, call: (
        setattr(self, "call", call), setattr(self, "clock", lambda: 0),
        setattr(self, "pause", lambda _: None), setattr(self, "remaining", 1000),
        setattr(self, "deadline", 1)) and None)
    records = {999: [], 1: [{"author_association": "OWNER",
                             "body": replay.pt.tested_marker(1, SHA)}]}
    fail = {105}

    def api(path, method="GET", payload=None, ok_missing=False):
        parts = path.split("/")
        number = int(parts[4])
        if method == "POST":
            if number in fail:
                raise replay.pt.PromoteError("temporary write failure")
            records.setdefault(number, []).append({"author_association": "OWNER", **payload})
            return {}
        if "comments?" in path:
            return records.get(number, [])
        return {"state": "closed" if number == 2 else "open",
                **({"pull_request": {}} if number == 3 else {})}

    assert replay.replay(REPO, 999, call=api) == 1
    assert "last=104" in records[999][-1]["body"]
    fail.clear()
    assert replay.replay(REPO, 999, call=api) == 0
    assert "last=205" in records[999][-1]["body"]
    assert all(len(records[n]) == 1 for n in [1, *range(4, 206)])
    assert 2 not in records and 3 not in records
    assert replay.replay(REPO, 999, call=api) == 0
    assert len(records[999]) == 2


def test_comment_pages_are_complete_or_fail_closed(monkeypatch):
    monkeypatch.setattr(replay, "PAGE_LIMIT", 2)
    seen = []
    def api(path):
        seen.append(path)
        return [{}] * 100
    with pytest.raises(replay.pt.PromoteError, match="pagination budget"):
        list(replay.comments(REPO, 1, api))
    assert seen[-1].endswith("page=2")


@pytest.mark.parametrize("merged,strict,job_success", [
    (False, True, True), (True, False, True), (True, True, False),
])
def test_refuse_unproven_promotion(monkeypatch, merged, strict, job_success):
    monkeypatch.setattr(replay.pt, "remote_tip", lambda _: SHA)
    monkeypatch.setattr(replay.pt, "is_ancestor", lambda *_: True)
    body = (
        f"- Tested commit: `{SHA}` (v2.6.783)\n"
        f"- Previous test: `{PREVIOUS}` (v2.6.778)\n"
        f"- Evidence: https://github.com/{REPO}/actions/runs/10\n"
        "- browser: **success**\n- regressions: **success**\n"
        "- verify: **success**\n"
        f"- strict-release: **{'success' if strict else 'failure'}**\n"
    )
    pr = {"number": 999, "merged": merged, "author_association": "OWNER", "body": body,
          "head": {"sha": SHA, "ref": replay.pt.promote_branch(SHA), "repo": {"full_name": REPO}},
          "base": {"sha": PREVIOUS, "ref": "test", "repo": {"full_name": REPO}}}
    meta = {"id": 10, "head_sha": SHA, "head_branch": "develop", "status": "completed",
            "conclusion": "success", "path": ".github/workflows/qualify-test.yml", "run_attempt": 2}
    jobs = {"total_count": 2, "jobs": [
        {"name": "Strict release qualification verdict", "conclusion": "success"},
        {"name": "Promote test or record red", "conclusion": "success" if job_success else "skipped"},
    ]}
    def api(path):
        return jobs if "/jobs?" in path else meta if "/runs/" in path else pr
    with pytest.raises(replay.pt.PromoteError):
        replay.promotion_record(REPO, 999, api)
