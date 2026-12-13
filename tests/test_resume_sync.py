"""resume.delta peer message: tombstones travel with rows and hostile input stays bounded (#5764)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import person_resume as pr
import resume_sync as rs


def test_round_trip_converges_and_forgotten_resident_is_not_resurrected():
    a, b = pr.ResumeStore("A"), pr.ResumeStore("B")
    a.record("sam", "film", 600, 6000, 10)
    a.record("mum", "film", 700, 6000, 11)
    assert rs.apply_message(b, rs.build_message(a)) == 2
    b.forget_resident("sam", now=20)
    assert rs.apply_message(a, rs.build_message(b)) == 1     # tombstone only
    assert a.get("sam", "film") is None and a.get("mum", "film")["pos"] == 700
    assert rs.apply_message(b, rs.build_message(a)) == 0     # stale rows never come back


def test_message_is_json_and_bounded():
    a = pr.ResumeStore("A")
    for i in range(rs.MAX_MESSAGE_ROWS + 50):
        a.record("sam", f"f{i}", 600, 6000, 100 + i)
    msg = rs.build_message(a)
    assert msg["type"] == rs.TYPE and len(msg["records"]) <= rs.MAX_MESSAGE_ROWS
    json.dumps(msg)
    assert len(rs.build_message(a, since=10**9)["records"]) == 0


def test_hostile_messages_are_ignored_without_raising():
    b = pr.ResumeStore("B")
    for bad in (None, [], "x", {"type": "other"}, {"type": rs.TYPE, "records": "no", "forgotten": []},
                {"type": rs.TYPE, "records": [1, None, {"resident": "s"}], "forgotten": {"s": "nan"}}):
        assert rs.apply_message(b, bad) == 0
    assert b.records == {} and b.forgotten == {}
