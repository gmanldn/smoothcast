"""The acquisition worker reports the playable prefix while a torrent downloads (#2364)."""
from __future__ import annotations

from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import link_acquisition as la  # noqa: E402
import torrent_frontier as tf  # noqa: E402


def blob(bitfield: bytes, total=8000):
    return (struct.pack(">HII", 1, 1, 20) + b"\x01" * 20
            + struct.pack(">IQQI", 1000, total, 0, len(bitfield)) + bitfield + struct.pack(">I", 0))


def test_read_playable_reports_prefix_and_tail(tmp_path):
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(blob(bytes([0b11100001])))
    assert tf.read_playable(control, 0, 8000, 1000) == (3000, True)


def test_read_playable_is_safe_for_missing_garbage_and_symlink(tmp_path):
    assert tf.read_playable(tmp_path / "none.aria2", 0, 8000, 1000) == (0, False)
    bad = tmp_path / "bad.aria2"
    bad.write_bytes(b"\x00" * 10)
    assert tf.read_playable(bad, 0, 8000, 1000) == (0, False)
    good = tmp_path / "good.aria2"
    good.write_bytes(blob(b"\xff"))
    link = tmp_path / "link.aria2"
    link.symlink_to(good)
    assert tf.read_playable(link, 0, 8000, 1000) == (0, False)


def test_selected_file_offset_counts_the_files_before_it():
    def bencode_info(files):
        return (b"d5:filesl" + b"".join(b"d6:lengthi%de4:pathl%d:%see" % (n, len(name), name)
                for name, n in files) + b"e4:name1:t12:piece lengthi16384e6:pieces%d:%se"
                % (20 * -(-sum(n for _, n in files) // 16384),
                   b"x" * (20 * -(-sum(n for _, n in files) // 16384))))
    import hashlib
    info = bencode_info([(b"a.txt", 100), (b"movie.mkv", 40000)])
    data = b"d4:info" + info + b"e"
    media = la.inspect_torrent(data, hashlib.sha1(info).hexdigest())
    assert media.offset == 100 and media.size == 40000 and media.relative.name == "movie.mkv"


def test_frontier_is_clamped_and_published_in_the_job_snapshot(tmp_path):
    jobs = la.LinkJobs(tmp_path, object(), lambda owner, path: None, lambda owner: True)
    try:
        job = la._Job(id="a" * 24, owner="o", request="r", source=la.Source("magnet", "0" * 40))
        jobs._jobs[job.id] = job
        jobs._frontier(job, 5000, True)
        jobs._frontier(job, -1, True)           # ignored
        jobs._frontier(job, 10 ** 15, True)     # ignored: above the download limit
        jobs._frontier(job, 6000, "yes")        # ignored: not a bool
        row = jobs.snapshot("o")[0]
        assert row["playable"] == 5000 and row["tail_ready"] is True
    finally:
        jobs.close()


def test_verified_movie_duration_is_available_with_missing_media_pieces():
    import hashlib

    def box(kind, payload):
        return struct.pack(">I4s", 8 + len(payload), kind) + payload

    header = box(b"mvhd", b"\0" * 12 + struct.pack(">II", 1000, 123456) + b"\0" * 80)
    data = box(b"mdat", b"x" * (4096 - 8)) + box(b"moov", header)
    length = 512
    hashes = b"".join(hashlib.sha1(data[p:p+length]).digest()
                      for p in range(0, len(data), length))
    media = la.TorrentMedia(b"", Path("movie.mp4"), 1, len(data), 0, length, len(data), hashes)
    reads = []

    def read(pos, size):
        reads.append((pos, size))
        return data[pos:pos+size] if pos in (0, 4096) else b"\0" * size

    assert la.verified_container_duration(media, read) == 123.456
    assert reads == [(0, 512), (4096, len(data) - 4096)]
    assert la.verified_container_duration(media, lambda p, n: b"\0" * n) is None
    assert la.verified_container_duration(media, read, budget=512) is None
    shared = la.TorrentMedia(b"", Path("movie.mp4"), 2, len(data) - 1, 1,
                             length, len(data), hashes)
    assert la.verified_container_duration(shared, read) is None


def test_duration_observation_is_fenced_to_current_downloading_job(tmp_path):
    jobs = la.LinkJobs(tmp_path, object(), lambda owner, path: None, lambda owner: True)
    try:
        job = la._Job(id="a" * 24, owner="o", request="r",
                      source=la.Source("magnet", "0" * 40), stage="downloading")
        jobs._jobs[job.id] = job
        for value in (None, True, -1, float("nan"), float("inf"), la.MAX_SECONDS * 48 + 1):
            jobs._early_duration(job, value)
        assert jobs.snapshot("o")[0]["container_duration"] is None
        jobs._early_duration(job, 123.456)
        assert jobs.snapshot("o")[0]["container_duration"] == 123.456
        job.cancel.set()
        jobs._early_duration(job, 99)
        assert jobs.snapshot("o")[0]["container_duration"] == 123.456
        job.cancel.clear()
        job.stage = "ready"
        jobs._early_duration(job, 99)
        assert jobs.snapshot("o")[0]["container_duration"] == 123.456
    finally:
        jobs.close()


def test_verified_matroska_duration_without_media_payload():
    import hashlib

    def element(kind, payload):
        return bytes.fromhex(kind) + bytes([0x80 | len(payload)]) + payload

    header = element("1a45dfa3", element("4282", b"matroska"))
    info = element("1549a966", element("4489", struct.pack(">d", 125000)))
    data = header + bytes.fromhex("18538067ff") + info + b"x" * 8192
    length = 512
    hashes = b"".join(hashlib.sha1(data[p:p + length]).digest()
                      for p in range(0, len(data), length))
    media = la.TorrentMedia(b"", Path("movie.mkv"), 1, len(data), 0, length, len(data), hashes)
    reads = []

    def read(pos, size):
        reads.append((pos, size))
        return data[pos:pos + size] if pos == 0 else None

    assert la.verified_container_duration(media, read) == 125
    assert reads == [(0, 512)]
    assert la.verified_container_duration(media, lambda p, n: b"\0" * n) is None
