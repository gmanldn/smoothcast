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
