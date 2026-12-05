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
    work = []
    index = MediaIndexStore(tmp_path / "index")
    harvester = LocalProbeHarvester(index=index, submit=lambda fn: work.append(fn) or True,
                                   key_of=lambda p: "qh:example")
    harvester.observe(path, file_identity(path), probe())
    path.write_bytes(b"changed")
    work.pop()()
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
