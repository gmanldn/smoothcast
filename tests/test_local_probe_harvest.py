"""Automatic direct probe harvest uses the same queue index and no decoder."""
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
    assert not work and len(hashes) == 2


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
