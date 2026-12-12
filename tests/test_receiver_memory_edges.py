"""Boundary pins for receiver_memory: identity/codec digests, retention limits, strict file
validation (with quarantine), the advice rules, summary counts, forget and the CLI."""
import contextlib
import hashlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import receiver_memory as rm  # noqa: E402

T0 = 10_000_000.0


def D(i):
    return f"{i:064x}"


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _memory(tmp_path, now=T0):
    clock = [now]
    return rm.ReceiverMemory(tmp_path / "m.json", clock=lambda: clock[0]), clock


def _doc(receivers, schema=1):
    return json.dumps({"schema": schema, "receivers": receivers})


def _row(mode="direct", ok=False, at=T0):
    return {"mode": mode, "ok": ok, "at": at}


def _quarantined(path, text):
    path.write_text(text)
    memory = rm.ReceiverMemory(path, clock=lambda: T0)
    memory.summary()
    return not path.exists()


def test_receiver_key_hashes_a_lowercased_uuid_or_a_normalised_endpoint():
    assert rm.receiver_key(uuid="ABC-1") == _sha("uuid:abc-1")
    assert rm.receiver_key(host="0:0:0:0:0:0:0:1", port=1) == _sha("endpoint:::1:1")
    assert rm.receiver_key(host="1.2.3.4", port=65535) == _sha("endpoint:1.2.3.4:65535")
    assert rm.receiver_key(uuid="a" * 128) and rm.receiver_key(uuid="a" * 128) == _sha("uuid:" + "a" * 128)
    for bad in ("a" * 129, "a_b", "a b"):
        with pytest.raises(ValueError):
            rm.receiver_key(uuid=bad)


def test_receiver_key_rejects_bad_hosts_and_ports():
    for kwargs in ({"host": "1.2.3.4"}, {"host": "1.2.3.4", "port": 0},
                   {"host": "1.2.3.4", "port": 65536}, {"host": "1.2.3.4", "port": True},
                   {"host": "1.2.3.4", "port": "80"}, {"host": "tv.local", "port": 80}, {}):
        with pytest.raises(ValueError):
            rm.receiver_key(**kwargs)
    assert rm.receiver_key(host="1.2.3.4", port=1)


def test_codec_signature_is_a_lowercase_digest_of_bounded_descriptors():
    got = rm.codec_signature(container="MP4", video="H264", audio="AAC")
    assert got == _sha("mp4|h264|none|none|aac|none")
    got = rm.codec_signature(container="a", video="b", profile="c", level="d", audio="e", subtitle="f")
    assert got == _sha("a|b|c|d|e|f")
    assert rm.codec_signature(container="a" * 48, video="x_.+-", audio="y")
    for bad in ("a" * 49, "", "a b", "a/b", 5, None):
        with pytest.raises(ValueError):
            rm.codec_signature(container=bad, video="v", audio="a")


def test_media_signature_cleans_probe_facts_and_never_accepts_a_path():
    media = SimpleNamespace(vcodec=" H264 ", vprofile="High", vlevel=None, pix_fmt="YUV420P",
                            acodec="AAC")
    want = rm.codec_signature(container="mp4", video="h264", profile="high", level="yuv420p",
                              audio="aac", subtitle="none")
    assert rm.media_signature(media, container="mp4", subtitle_kind="none") == want
    media.vlevel = "4.1"
    want = rm.codec_signature(container="mp4", video="h264", profile="high", level="4.1",
                              audio="aac", subtitle="burn")
    assert rm.media_signature(media, container="mp4", subtitle_kind="burn") == want
    odd = SimpleNamespace(vcodec="a b!c+d", acodec="x" * 80)
    want = rm.codec_signature(container="mp4", video="a_b_c+d", profile="none", level="none",
                              audio="x" * 48, subtitle="sidecar")
    assert rm.media_signature(odd, container="mp4", subtitle_kind="sidecar") == want
    plain = rm.media_signature(SimpleNamespace(), container="mp4", subtitle_kind="embedded")
    assert plain == rm.codec_signature(container="mp4", video="none", audio="none", subtitle="embedded")
    assert rm.media_signature(SimpleNamespace(vprofile="Main"), container="mp4",
                              subtitle_kind="none") != rm.media_signature(
        SimpleNamespace(), container="mp4", subtitle_kind="none")
    assert rm.media_signature(SimpleNamespace(acodec="ac3"), container="mp4",
                              subtitle_kind="none") != rm.media_signature(
        SimpleNamespace(), container="mp4", subtitle_kind="none")
    for bad_media in (SimpleNamespace(vcodec="a/b"), SimpleNamespace(acodec="a\\b"),
                      SimpleNamespace(vprofile="/x"), SimpleNamespace(vlevel="x\\")):
        with pytest.raises(ValueError):
            rm.media_signature(bad_media, container="mp4", subtitle_kind="none")
    for container, kind in (("bad/", "none"), ("", "none"), ("mp4", "x"), ("mp4", "")):
        with pytest.raises(ValueError):
            rm.media_signature(SimpleNamespace(), container=container, subtitle_kind=kind)


def test_should_try_direct_only_skips_an_eligible_cast_with_hls_advice(tmp_path):
    class Memory:
        def __init__(self, advice):
            self.value = advice

        def advice(self, key, signature):
            return self.value

    assert rm.should_try_direct(False, Memory(None), "k", "s") is False
    assert rm.should_try_direct(False, Memory(None), "", "s") is False
    assert rm.should_try_direct(True, Memory("hls"), "", "s") is True       # no key, no learning
    assert rm.should_try_direct(True, Memory("hls"), "k", "s") is False
    assert rm.should_try_direct(True, Memory("direct"), "k", "s") is True
    assert rm.should_try_direct(True, Memory(None), "k", "s") is True


def test_outcomes_older_than_ninety_days_or_from_the_future_are_dropped(tmp_path):
    memory, clock = _memory(tmp_path)
    assert memory.record(D(1), D(2), "direct", False)
    assert memory.summary()["receivers"] == 1
    clock[0] = T0 + rm.MAX_AGE_SECONDS
    assert memory.summary()["receivers"] == 1                    # exactly the limit is kept
    clock[0] = T0 + rm.MAX_AGE_SECONDS + 1
    assert memory.summary()["receivers"] == 0
    clock[0] = T0 - 1
    assert memory.summary()["receivers"] == 0                    # from the future
    clock[0] = T0
    assert memory.summary()["receivers"] == 1                    # an outcome at exactly now
    assert rm.MAX_AGE_SECONDS == 90 * 24 * 3600


def test_each_signature_keeps_only_its_eight_newest_outcomes(tmp_path):
    memory, clock = _memory(tmp_path)
    for i in range(10):
        clock[0] = T0 + i
        assert memory.record(D(1), D(2), "direct", i % 2 == 0)
    rows = json.loads(memory.path.read_text())["receivers"][D(1)][D(2)]
    assert [row["at"] for row in rows] == [T0 + i for i in range(2, 10)]
    text = memory.path.read_text()
    assert ", " not in text and ": " not in text                   # compact and sorted
    assert rm.MAX_OUTCOMES == 8


def test_a_receiver_keeps_its_fifty_most_recently_used_signatures(tmp_path):
    memory, clock = _memory(tmp_path)
    for i in range(51):
        clock[0] = T0 + i
        memory.record(D(1), D(100 + i), "direct", True)
    signatures = json.loads(memory.path.read_text())["receivers"][D(1)]
    assert len(signatures) == 50 and D(100) not in signatures and D(101) in signatures
    clock[0] = T0 + 60
    memory.record(D(1), D(101), "direct", True)                    # refresh the oldest survivor
    clock[0] = T0 + 61
    memory.record(D(1), D(999), "direct", True)
    signatures = json.loads(memory.path.read_text())["receivers"][D(1)]
    assert D(101) in signatures and D(102) not in signatures and len(signatures) == 50


def test_only_the_two_hundred_most_recent_receivers_are_kept(tmp_path):
    memory, clock = _memory(tmp_path)
    for i in range(200):
        clock[0] = T0 + i
        memory.record(D(1000 + i), D(1), "direct", True)
    clock[0] = T0 + 300                                            # receiver 1000 gets fresh use
    memory.record(D(1000), D(2), "direct", True)
    clock[0] = T0 + 301
    memory.record(D(5000), D(1), "direct", True)
    receivers = json.loads(memory.path.read_text())["receivers"]
    assert len(receivers) == 200
    assert D(1000) in receivers and D(5000) in receivers and D(1001) not in receivers


def test_record_validates_its_inputs_and_the_clock(tmp_path):
    memory, clock = _memory(tmp_path)
    for args in ((D(1)[:-1], D(2), "direct", True), (D(1), "G" * 64, "direct", True),
                 (D(10).upper(), D(2), "direct", True), (D(1), D(10).upper(), "direct", True),
                 (D(1), D(2), "dash", True), (D(1), D(2), "direct", 1), (D(1), D(2), "direct", None)):
        with pytest.raises(ValueError):
            memory.record(*args)
    with pytest.raises(ValueError):
        memory.record(D(1), "z", "direct", True)
    with pytest.raises(ValueError):
        memory.record("z", D(2), "direct", True)
    for bad in (float("nan"), float("inf"), -1.0):
        clock[0] = bad
        with pytest.raises(ValueError):
            memory.record(D(1), D(2), "direct", True)
    clock[0] = 0.0
    assert memory.record(D(1), D(2), "hls", True) is True


def test_record_prunes_stale_state_and_reports_a_failed_write(tmp_path):
    memory, clock = _memory(tmp_path)
    memory.record(D(7), D(8), "direct", False)
    clock[0] = T0 + rm.MAX_AGE_SECONDS + 5
    memory.record(D(1), D(2), "direct", True)
    assert list(json.loads(memory.path.read_text())["receivers"]) == [D(1)]
    blocked = rm.ReceiverMemory(tmp_path / "file" / "m.json", clock=lambda: T0)
    (tmp_path / "file").write_text("x")
    assert blocked.record(D(1), D(2), "direct", True) is False


def test_the_state_directory_is_private(tmp_path):
    memory = rm.ReceiverMemory(tmp_path / "a" / "b" / "m.json", clock=lambda: T0)
    assert memory.record(D(1), D(2), "direct", True)
    assert (tmp_path / "a" / "b").stat().st_mode & 0o077 == 0


def _valid(**over):
    row = _row()
    return {D(1): {D(2): [row]}, **over}


def test_a_well_formed_file_is_kept_and_counted(tmp_path):
    path = tmp_path / "m.json"
    path.write_text(_doc({D(1): {D(2): [_row(at=0)]}}))
    assert not _quarantined(path, _doc({D(1): {D(2): [_row(at=0)]}}))
    path.write_text(_doc({D(1): {D(2): [_row(at=T0)]}}))
    assert rm.ReceiverMemory(path, clock=lambda: T0).summary() == {
        "receivers": 1, "codec_signatures": 1, "direct_failures": 1}
    assert path.exists()


def test_every_malformed_file_is_set_aside_not_deleted(tmp_path):
    ok_row = _row()
    cases = {
        "not json": "{",
        "list root": "[]",
        "string schema": json.dumps({"schema": "1", "receivers": {}}),
        "bool schema": json.dumps({"schema": True, "receivers": {}}),
        "wrong schema": _doc({}, schema=2),
        "receivers list": json.dumps({"schema": 1, "receivers": []}),
        "no receivers": json.dumps({"schema": 1}),
        "bad receiver key": _doc({"x": {D(2): [ok_row]}}),
        "upper receiver key": _doc({D(10).upper().replace("A", "A"): {D(2): [ok_row]}}),
        "receiver value list": _doc({D(1): []}),
        "bad signature key": _doc({D(1): {"x": [ok_row]}}),
        "outcomes not list": _doc({D(1): {D(2): {}}}),
        "nine outcomes": _doc({D(1): {D(2): [ok_row] * 9}}),
        "item not dict": _doc({D(1): {D(2): [5]}}),
        "bad mode": _doc({D(1): {D(2): [_row(mode="x")]}}),
        "ok not bool": _doc({D(1): {D(2): [_row(ok=1)]}}),
        "ok string": _doc({D(1): {D(2): [_row(ok="yes")]}}),
        "at string": _doc({D(1): {D(2): [_row(at="1")]}}),
        "at bool": _doc({D(1): {D(2): [_row(at=True)]}}),
        "at nan": '{"schema":1,"receivers":{"%s":{"%s":[{"mode":"hls","ok":true,"at":NaN}]}}}' % (D(1), D(2)),
        "at inf": '{"schema":1,"receivers":{"%s":{"%s":[{"mode":"hls","ok":true,"at":Infinity}]}}}' % (D(1), D(2)),
        "at negative": _doc({D(1): {D(2): [_row(at=-1)]}}),
        "missing at": _doc({D(1): {D(2): [{"mode": "hls", "ok": True}]}}),
        "too deep": "[" * 200000,
        "too many receivers": _doc({D(i): {} for i in range(201)}),
        "too many signatures": _doc({D(1): {D(i): [ok_row] for i in range(51)}}),
    }
    for name, text in cases.items():
        path = tmp_path / (name.replace(" ", "_") + ".json")
        assert _quarantined(path, text), name
        assert path.with_name(path.name + ".corrupt").exists(), name


def test_files_at_the_capacity_limits_are_accepted(tmp_path):
    ok_row = _row()
    path = tmp_path / "a.json"
    assert not _quarantined(path, _doc({D(i): {} for i in range(200)}))
    path = tmp_path / "b.json"
    assert not _quarantined(path, _doc({D(1): {D(i): [ok_row] for i in range(50)}}))
    path = tmp_path / "c.json"
    assert not _quarantined(path, _doc({D(1): {D(2): [ok_row] * 8}}))
    path = tmp_path / "d.json"
    assert not _quarantined(path, _doc({D(1): {D(2): [_row(mode="hls", ok=True, at=0.5)]}}))


def test_the_file_size_cap_is_exact(tmp_path):
    CAP = 8 * 1024 * 1024
    base = _doc({D(1): {D(2): [_row()]}})
    path = tmp_path / "ok.json"
    path.write_bytes(base.encode() + b" " * (CAP - len(base)))
    assert path.stat().st_size == CAP
    assert not _quarantined(path, path.read_text())
    big = tmp_path / "big.json"
    big.write_bytes(base.encode() + b" " * (CAP + 1 - len(base)))
    memory = rm.ReceiverMemory(big, clock=lambda: T0)
    memory.summary()
    assert not big.exists() and big.with_name("big.json.corrupt").exists()


def test_an_unreadable_path_is_not_evidence_and_is_not_set_aside(tmp_path):
    folder = tmp_path / "dir.json"
    folder.mkdir()
    memory = rm.ReceiverMemory(folder, clock=lambda: T0)
    assert memory.summary()["receivers"] == 0 and folder.is_dir()
    assert not folder.with_name("dir.json.corrupt").exists()
    assert rm.ReceiverMemory(tmp_path / "missing.json", clock=lambda: T0).summary()["receivers"] == 0


def _history(tmp_path, rows):
    memory, clock = _memory(tmp_path)
    for index, (mode, ok) in enumerate(rows):
        clock[0] = T0 + index
        memory.record(D(1), D(2), mode, ok)
    clock[0] = T0 + len(rows)
    return memory, clock


def test_advice_rules(tmp_path):
    cases = {
        "one failure": ([("direct", False)], None),
        "two failures": ([("direct", False)] * 2, "hls"),
        "ok then two failures": ([("direct", True)] + [("direct", False)] * 2, "hls"),
        "failure then ok": ([("direct", False), ("direct", True)], None),
        "ok then failure": ([("direct", True), ("direct", False)], None),
        "hls failures are not evidence": ([("hls", False)] * 3, None),
        "hls between failures is ignored": ([("direct", False), ("hls", True), ("direct", False)], "hls"),
        "two successes": ([("direct", True)] * 2, None),
        "three successes": ([("direct", True)] * 3, "direct"),
        "failure then three successes": ([("direct", False)] + [("direct", True)] * 3, "direct"),
        "failure then two successes": ([("direct", False)] + [("direct", True)] * 2, None),
        "mixed last three": ([("direct", True), ("direct", False), ("direct", True)], None),
        "hls success is not direct evidence": ([("direct", True)] * 2 + [("hls", True)], None),
    }
    for name, (rows, want) in cases.items():
        memory, _ = _history(tmp_path / name.replace(" ", "_"), rows)
        assert memory.advice(D(1), D(2)) == want, name


def test_a_direct_failure_stops_counting_after_a_day(tmp_path):
    memory, clock = _history(tmp_path, [("direct", False)] * 2)
    first = T0
    clock[0] = first + rm.DIRECT_FAILURE_AGE_SECONDS - 1
    assert memory.advice(D(1), D(2)) == "hls"
    clock[0] = first + rm.DIRECT_FAILURE_AGE_SECONDS
    assert memory.advice(D(1), D(2)) is None
    clock[0] = first + rm.DIRECT_FAILURE_AGE_SECONDS + 3600
    assert memory.advice(D(1), D(2)) is None
    assert rm.DIRECT_FAILURE_AGE_SECONDS == 24 * 3600


def test_advice_needs_two_valid_digests_and_the_same_receiver(tmp_path):
    memory, _ = _history(tmp_path, [("direct", False)] * 2)
    assert memory.advice(D(1), D(2)) == "hls"
    assert memory.advice("x", D(2)) is None and memory.advice(D(1), "x") is None
    assert memory.advice(D(9), D(2)) is None and memory.advice(D(1), D(9)) is None
    assert memory.advice(5, D(2)) is None


def test_explanations(tmp_path):
    hls, _ = _history(tmp_path / "a", [("direct", False)] * 2)
    assert hls.explanation(D(1), D(2)) == "Using HLS because direct play failed twice on this receiver."
    ok, _ = _history(tmp_path / "b", [("direct", True)] * 3)
    assert ok.explanation(D(1), D(2)) == (
        "Preferring direct play because it succeeded three times on this receiver.")
    none, _ = _history(tmp_path / "c", [])
    assert none.explanation(D(1), D(2)) == "No reliable receiver playback preference has been learned."


def test_summary_counts_receivers_signatures_and_direct_failures_only(tmp_path):
    memory, clock = _memory(tmp_path)
    memory.record(D(1), D(2), "direct", False)
    memory.record(D(1), D(2), "direct", True)
    memory.record(D(1), D(3), "hls", False)
    memory.record(D(4), D(2), "direct", False)
    assert memory.summary() == {"receivers": 2, "codec_signatures": 3, "direct_failures": 2}
    clock[0] = T0 + rm.MAX_AGE_SECONDS + 1
    assert memory.summary() == {"receivers": 0, "codec_signatures": 0, "direct_failures": 0}


def test_forget_removes_one_receiver_only(tmp_path):
    memory, _ = _memory(tmp_path)
    memory.record(D(1), D(2), "direct", False)
    memory.record(D(3), D(2), "direct", False)
    assert memory.forget("x") is False and memory.forget(D(9)) is False
    assert memory.forget(D(1)) is True
    assert list(json.loads(memory.path.read_text())["receivers"]) == [D(3)]
    assert memory.forget(D(1)) is False


def _cli(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = rm.main(argv)
    return code, out.getvalue().strip()


def test_the_forget_cli(tmp_path):
    path = tmp_path / "m.json"
    memory = rm.ReceiverMemory(path, clock=lambda: T0)
    memory.record(rm.receiver_key(uuid="abc"), D(2), "direct", False)
    memory.record(rm.receiver_key(host="1.2.3.4", port=8009), D(2), "direct", False)
    memory.record(rm.receiver_key(host="1.2.3.4", port=9000), D(2), "direct", False)
    store_arg = ["--store", str(path)]
    assert _cli(["--uuid", "abc", *store_arg]) == (0, "Learned preferences for that receiver were cleared.")
    assert _cli(["--uuid", "abc", *store_arg]) == (0, "No learned preferences for that receiver were found.")
    assert _cli(["--host", "1.2.3.4", *store_arg])[1].startswith("Learned")      # default port 8009
    assert _cli(["--host", "1.2.3.4", *store_arg])[1].startswith("No learned")
    assert _cli(["--host", "1.2.3.4", "--port", "9000", *store_arg])[1].startswith("Learned")
    with pytest.raises(SystemExit):
        rm.main(["--host", "tv.local", *store_arg])
    with pytest.raises(SystemExit):
        rm.main(["--host", "1.2.3.4", "--uuid", "a", *store_arg])
