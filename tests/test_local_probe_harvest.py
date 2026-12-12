"""Automatic direct probe harvest uses the same queue index and no decoder."""
import pytest

from local_probe_harvest import LocalProbeHarvester, file_identity
from media_index import MediaIndexStore, run_probe


def probe(duration="120"):
    return {"format": {"duration": duration, "size": "12"},
            "streams": [{"codec_type": "video", "codec_name": "hevc", "width": 1920}]}


def test_successful_direct_probe_is_reusable_and_coalesced(tmp_path):
    path = tmp_path / "film.mkv"
    path.write_bytes(b"a" * 12)
    index = MediaIndexStore(tmp_path / "index")
    work, hashes = [], []
    harvester = LocalProbeHarvester(index=index, submit=lambda fn: work.append(fn) or True,
                                   key_of=lambda p: hashes.append(p) or "qh:example")
    identity = file_identity(path)
    harvester.observe(path, identity, probe())
    harvester.observe(path, identity, probe())
    assert len(work) == 1 and not hashes
    work.pop()()
    assert len(hashes) == 1 and index.get("qh:example").duration == 120
    assert index.get_facts("qh:example")["streams"][0]["codec_name"] == "hevc"
    harvester.observe(path, identity, probe())
    assert not work


def test_replaced_file_does_not_inherit_probe(tmp_path):
    path = tmp_path / "film.mkv"
    path.write_bytes(b"a" * 12)
    work, hashes = [], []
    index = MediaIndexStore(tmp_path / "index")
    harvester = LocalProbeHarvester(index=index, submit=lambda fn: work.append(fn) or True,
                                   key_of=lambda p: hashes.append(p) or "qh:example")
    harvester.observe(path, file_identity(path), probe())
    path.write_bytes(b"changed")
    work.pop()()
    assert not hashes  # stale evidence must not even hash the replacement file
    assert index.get("qh:example") is None and not index.get_facts("qh:example")


def test_unknown_duration_harvested_without_inventing_timeline(tmp_path):
    index = MediaIndexStore(tmp_path)
    assert run_probe("example", runner=lambda p, cancel: probe("N/A"),
                     index=index, key="qh:example") is None
    assert index.get("qh:example") is None
    assert index.get_facts("qh:example")["size"] == 12
    summary = run_probe("example", runner=lambda p, cancel: probe())
    assert index.put("qh:example", summary)
    assert index.put_facts("qh:example", {"size": 99})
    assert index.get("qh:example") == summary
    index.delete("qh:example")
    assert not index.get_facts("qh:example")


def test_expired_or_cancelled_queued_harvest_can_retry(tmp_path):
    from concurrent.futures import Future

    path = tmp_path / "film.mkv"
    path.write_bytes(b"a" * 12)
    index = MediaIndexStore(tmp_path / "index")
    pending = []

    def submit(fn):
        future = Future()
        pending.append((fn, future))
        return future

    harvester = LocalProbeHarvester(index=index, submit=submit, key_of=lambda p: "qh:example")
    identity = file_identity(path)
    harvester.observe(path, identity, probe())
    harvester.observe(path, identity, probe())
    assert len(pending) == 1
    pending.pop()[1].cancel()
    harvester.observe(path, identity, probe())
    assert len(pending) == 1
    pending.pop()[1].set_result(None)  # deadline expired before invocation
    harvester.observe(path, identity, probe())
    fn, future = pending.pop()
    fn()
    future.set_result(None)
    assert index.get("qh:example").duration == 120
    harvester.observe(path, identity, probe())
    assert not pending


def test_harvest_failure_logs_coded_diagnostic_and_clears_pending(tmp_path, monkeypatch):
    import error_log

    path = tmp_path / "film.mkv"
    path.write_bytes(b"a" * 12)
    logged = []
    monkeypatch.setattr(error_log, "log_throttled",
                        lambda key, msg, *, code, interval=60.0: logged.append((key, code)))
    harvester = LocalProbeHarvester(index=MediaIndexStore(tmp_path / "index"),
                                   submit=lambda _fn: (_ for _ in ()).throw(RuntimeError("boom")),
                                   key_of=lambda _p: "qh:example")
    identity = file_identity(path)
    harvester.observe(path, identity, probe())
    assert logged == [("knowledge.harvest", "knowledge.harvest_failed")]
    assert identity not in harvester._pending


def test_partial_probe_can_upgrade_to_finite_timeline_without_rehashing_duplicates(tmp_path):
    path = tmp_path / "movie.mkv"
    path.write_bytes(b"x" * 12)
    index = MediaIndexStore(tmp_path / "index")
    work, hashes = [], []
    harvester = LocalProbeHarvester(index=index, submit=lambda fn: work.append(fn) or True,
                                   key_of=lambda p: hashes.append(p) or "qh:example")
    identity = file_identity(path)
    harvester.observe(path, identity, probe("N/A"))
    assert len(work) == 1
    work.pop()()
    assert index.get("qh:example") is None
    assert index.get_facts("qh:example")["size"] == 12
    harvester.observe(path, identity, probe("N/A"))
    assert not work and len(hashes) == 1
    harvester.observe(path, identity, probe())
    assert len(work) == 1
    work.pop()()
    reopened = MediaIndexStore(index.root)
    assert reopened.get("qh:example").duration == 120
    assert reopened.get_facts("qh:example")["streams"][0]["codec_name"] == "hevc"
    harvester.observe(path, identity, probe("N/A"))
    harvester.observe(path, identity, probe())
    assert not work and len(hashes) == 1


def test_file_replaced_during_hash_cannot_inherit_probe(tmp_path):
    path = tmp_path / "movie.mkv"
    path.write_bytes(b"a" * 12)
    work = []
    index = MediaIndexStore(tmp_path / "index")

    def replace_during_hash(name):
        name.write_bytes(b"different bytes")
        return "qh:example"

    harvester = LocalProbeHarvester(index=index, submit=lambda fn: work.append(fn) or True,
                                   key_of=replace_during_hash)
    identity = file_identity(path)
    harvester.observe(path, identity, probe())
    work.pop()()
    assert index.get("qh:example") is None
    assert not index.get_facts("qh:example")
    assert identity not in harvester._pending and identity not in harvester._recent


@pytest.mark.parametrize("partial_first", [True, False])
def test_finite_summary_retains_complementary_partial_facts(tmp_path, partial_first):
    index = MediaIndexStore(tmp_path)
    key = "qh:example"
    summary = run_probe("example", runner=lambda p, cancel: {
        "format": {"duration": "120", "size": "12", "tags": {"title": "Measured title"}},
        "streams": [{"index": 0, "codec_type": "video", "codec_name": "hevc"}],
    })
    partial = {"size": 99, "bit_rate": 1000000, "tags": {"title": "Conflicting title", "genre": "Drama"},
               "streams": [{"index": 0, "codec_type": "audio", "codec_name": "aac"}]}
    if partial_first:
        assert index.put_facts(key, partial)
        assert index.put(key, summary)
    else:
        assert index.put(key, summary)
        assert index.put_facts(key, partial)
    assert index.put_facts(key, {"format_name": "matroska", "tags": {"artist": "Performer"}})
    reopened = MediaIndexStore(tmp_path)
    assert reopened.get(key) == summary
    assert reopened.get_facts(key) == {
        "size": 12, "bit_rate": 1000000, "format_name": "matroska",
        "tags": {"title": "Measured title", "genre": "Drama", "artist": "Performer"},
        "streams": [{"index": 0, "codec_type": "video", "codec_name": "hevc"}],
    }
    sidecar = index._facts_file(key)
    before = sidecar.stat().st_mtime_ns
    assert index.put_facts(key, partial)
    assert sidecar.stat().st_mtime_ns == before


def test_partial_facts_accumulate_without_inventing_tracks_or_accepting_bad_schema(tmp_path):
    index = MediaIndexStore(tmp_path)
    key = "qh:example"
    assert index.put_facts(key, {"size": 12, "tags": {"title": "Film"}})
    assert index.put_facts(key, {"bit_rate": 8000, "tags": {"genre": "Drama", "title": "Other"},
                                 "streams": [{"codec_type": "video", "codec_name": "hevc"}]})
    assert index.get(key) is None
    assert index.get_facts(key) == {
        "size": 12, "bit_rate": 8000, "tags": {"title": "Film", "genre": "Drama"},
        "streams": [{"codec_type": "video", "codec_name": "hevc"}],
    }
    index._facts_file(key).write_text('{"schema":999,"facts":{"size":999}}', encoding="utf-8")
    assert index.get_facts(key) == {}
    index._facts_file(key).write_text('{broken', encoding="utf-8")
    assert index.get_facts(key) == {}
    assert index.put_facts(key, {"size": 12})
    assert index.get_facts(key) == {"size": 12}


@pytest.mark.parametrize("duration", ["120", "N/A"])
def test_richer_probe_updates_recognised_media_without_rehash(tmp_path, duration):
    path = tmp_path / "film.mkv"
    path.write_bytes(b"a" * 12)
    index = MediaIndexStore(tmp_path / "index")
    work, hashes = [], []
    harvester = LocalProbeHarvester(index=index, submit=lambda fn: work.append(fn) or True,
                                   key_of=lambda p: hashes.append(p) or "qh:example")
    identity = file_identity(path)
    initial = probe(duration)
    initial["format"]["tags"] = {"title": "Example"}
    harvester.observe(path, identity, initial)
    work.pop()()
    later = probe("N/A")
    later["format"]["tags"] = {"genre": "Drama"}
    later["format"]["bit_rate"] = "123456"
    harvester.observe(path, identity, later)
    assert len(work) == 1
    work.pop()()
    assert len(hashes) == 1
    reopened = MediaIndexStore(index.root)
    known = reopened.get_facts("qh:example")
    assert known["tags"] == {"title": "Example", "genre": "Drama"}
    assert known["bit_rate"] == 123456
    timeline = reopened.get("qh:example")
    assert (timeline.duration if timeline else None) == (120 if duration == "120" else None)
    for observation in (initial, later, initial, later):
        harvester.observe(path, identity, observation)
    assert not work and len(hashes) == 1


def test_cached_content_key_is_not_reused_after_file_replacement(tmp_path):
    path = tmp_path / "film.mkv"
    path.write_bytes(b"a" * 12)
    index = MediaIndexStore(tmp_path / "index")
    work, hashes = [], []

    def key_of(p):
        hashes.append(p.read_bytes())
        return "qh:old" if hashes[-1] == b"a" * 12 else "qh:new"

    harvester = LocalProbeHarvester(index=index, submit=lambda fn: work.append(fn) or True,
                                   key_of=key_of)
    identity = file_identity(path)
    harvester.observe(path, identity, probe())
    work.pop()()
    richer = probe("N/A")
    richer["format"]["tags"] = {"genre": "Drama"}
    harvester.observe(path, identity, richer)
    assert len(work) == 1
    path.write_bytes(b"b" * 13)
    work.pop()()
    assert "tags" not in index.get_facts("qh:old")
    assert index.get_facts("qh:new") == {}
    harvester.observe(path, file_identity(path), richer)
    work.pop()()
    assert hashes == [b"a" * 12, b"b" * 13]
    assert index.get_facts("qh:new")["tags"] == {"genre": "Drama"}


def test_failed_richer_save_does_not_mark_evidence_known(tmp_path, monkeypatch):
    path = tmp_path / "film.mkv"
    path.write_bytes(b"a" * 12)
    index = MediaIndexStore(tmp_path / "index")
    work, hashes = [], []
    harvester = LocalProbeHarvester(index=index, submit=lambda fn: work.append(fn) or True,
                                   key_of=lambda p: hashes.append(p) or "qh:example")
    identity = file_identity(path)
    harvester.observe(path, identity, probe())
    work.pop()()
    richer = probe("N/A")
    richer["format"]["tags"] = {"genre": "Drama"}
    real_put = index.put_facts
    monkeypatch.setattr(index, "put_facts", lambda *_: False)
    harvester.observe(path, identity, richer)
    work.pop()()
    assert "tags" not in index.get_facts("qh:example")
    monkeypatch.setattr(index, "put_facts", real_put)
    harvester.observe(path, identity, richer)
    assert len(work) == 1
    work.pop()()
    assert index.get_facts("qh:example")["tags"] == {"genre": "Drama"}
    assert len(hashes) == 1


@pytest.mark.parametrize("initial_duration", ["120", "N/A"])
def test_novel_finite_probe_preserves_established_timeline(tmp_path, initial_duration):
    path = tmp_path / "film.mkv"
    path.write_bytes(b"a" * 12)
    index = MediaIndexStore(tmp_path / "index")
    work, hashes = [], []
    harvester = LocalProbeHarvester(index=index, submit=lambda fn: work.append(fn) or True,
                                   key_of=lambda p: hashes.append(p) or "qh:example")
    identity = file_identity(path)
    first = probe(initial_duration)
    first["format"]["tags"] = {"title": "Example"}
    initial_finite = probe("120")
    initial_finite["format"]["start_time"] = "2"
    initial_finite["chapters"] = [{"start_time": "2", "end_time": "62", "tags": {"title": "Opening"}}]
    if initial_duration == "120":
        first.update(initial_finite)
        first["format"]["tags"] = {"title": "Example"}
    harvester.observe(path, identity, first)
    work.pop()()
    if initial_duration == "N/A":
        harvester.observe(path, identity, initial_finite)
        work.pop()()
    before = index.get("qh:example")
    assert before.duration == 120 and before.start == 2
    conflicting = probe("999")
    conflicting["format"]["start_time"] = "7"
    conflicting["format"]["tags"] = {"genre": "Drama"}
    conflicting["chapters"] = [{"start_time": "7", "end_time": "999", "tags": {"title": "Wrong"}}]
    harvester.observe(path, identity, conflicting)
    assert len(work) == 1
    work.pop()()
    reopened = MediaIndexStore(index.root)
    assert reopened.get("qh:example") == before
    assert reopened.get_facts("qh:example")["tags"] == {"title": "Example", "genre": "Drama"}
    harvester.observe(path, identity, conflicting)
    assert not work and len(hashes) == 1


def test_novel_finite_probe_recovers_evicted_timeline(tmp_path):
    path = tmp_path / "film.mkv"
    path.write_bytes(b"a" * 12)
    index = MediaIndexStore(tmp_path / "index")
    work, hashes = [], []
    harvester = LocalProbeHarvester(index=index, submit=lambda fn: work.append(fn) or True,
                                   key_of=lambda p: hashes.append(p) or "qh:example")
    identity = file_identity(path)
    harvester.observe(path, identity, probe())
    work.pop()()
    index.delete("qh:example")
    later = probe("125")
    later["format"]["tags"] = {"genre": "Drama"}
    harvester.observe(path, identity, later)
    assert len(work) == 1
    work.pop()()
    assert index.get("qh:example").duration == 125
    assert index.get_facts("qh:example")["tags"] == {"genre": "Drama"}
    assert len(hashes) == 1
