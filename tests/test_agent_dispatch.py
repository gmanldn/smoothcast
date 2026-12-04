"""#2433: dispatch skips landed and owner-only tickets and says why."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_dispatch as d


def log(*records):
    return "".join(f"{sha}\x1f{ts}\x1f{body}\x1e\n" for sha, ts, body in records)


def comment(body, when):
    return {"body": body, "created_at": when}


def test_parse_log_separates_closers_from_refs():
    closers, refs = d.parse_log(log(("a" * 40, 200, "fix: x\n\nFixes #7"),
                                    ("b" * 40, 300, "slice (Refs #8)")))
    assert closers == {7: (200.0, "a" * 10)}
    assert refs == {8: 300.0}


def test_refs_alone_never_marks_landed():
    assert d.assess(8, set(), [], d.parse_log(log(("b" * 40, 300, "Refs #8")))[0]) is None


def test_fixes_commit_newer_than_handover_is_landed_older_is_not():
    closers = {7: (200.0, "abc")}
    old = [comment("Handover: more", "1970-01-01T00:01:00Z")]   # t=60 < 200
    new = [comment("Handover: more", "1970-01-01T00:10:00Z")]   # t=600 > 200
    assert d.assess(7, set(), old, closers).bucket == "landed"
    assert d.assess(7, set(), new, closers) is None


def test_owner_labels_and_hardware_handover_are_owner_bucket():
    for label in ("needs-human", "awaiting-verification", "verify-close"):
        assert d.assess(1, {label}, [], {}).bucket == "owner"
    v = d.assess(2, set(), [comment("Handover: only hardware check on a real receiver remains",
                                    "2026-01-01T00:00:00Z")], {})
    assert v.bucket == "owner" and "hardware" in v.evidence


def test_latest_handover_wins():
    cs = [comment("Handover: needs the owner", "2026-01-01T00:00:00Z"),
          comment("Handover: implement the parser slice", "2026-01-02T00:00:00Z")]
    assert d.assess(3, set(), cs, {}) is None
