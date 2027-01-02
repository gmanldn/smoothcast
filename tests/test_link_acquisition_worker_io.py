"""#588 worker handling: vanishing temp files and a failing progress callback."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import link_acquisition as la


def test_tree_bytes_tolerates_entries_removed_mid_walk(tmp_path, monkeypatch):
    (tmp_path / "keep.mp4").write_bytes(b"x" * 10)
    (tmp_path / "gone.part").write_bytes(b"y" * 5)
    real = Path.lstat

    def lstat(self, *a, **kw):
        if self.name == "gone.part":
            raise FileNotFoundError(self.name)
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "lstat", lstat)
    assert la._tree_bytes(tmp_path) == 10


def _provider():
    provider = object.__new__(la.CommandProvider)
    provider.launcher = sys.executable
    return provider


@pytest.mark.skipif(os.name != "posix", reason="process group semantics")
def test_run_keeps_draining_when_progress_callback_raises(tmp_path, monkeypatch):
    # _run refuses to start unless more than START_RESERVE (3 GiB) is free; that check is
    # product behaviour with its own tests. Fake the probe so this drain test never depends
    # on how full the host's temp filesystem is (#3492).
    roomy = SimpleNamespace(total=64 * 1024**3, used=0, free=64 * 1024**3)
    monkeypatch.setattr(la.shutil, "disk_usage", lambda _path: roomy)
    script = tmp_path / "worker.py"
    # Far more output than a pipe buffer holds: a stalled reader would block it.
    script.write_text(
        "import sys\n"
        "for i in range(3000):\n"
        "    print('SC_PROGRESS', i, 9999, 'x' * 100, flush=True)\n")
    seen = []

    def progress(done, total):
        seen.append(done)
        raise RuntimeError("ui gone")

    workdir = tmp_path / "w"
    workdir.mkdir()
    started = time.monotonic()
    _provider()._run(script, [], workdir, lambda: False, progress, time.monotonic() + 20)
    assert time.monotonic() - started < 15
    assert len(seen) > 1


def _worker(tmp_path, monkeypatch, free, body="pass"):
    monkeypatch.setattr(la.shutil, "disk_usage", lambda _path: SimpleNamespace(free=free()))
    script = tmp_path / "worker.py"
    script.write_text(body)
    workdir = tmp_path / "w"
    workdir.mkdir()
    return lambda seconds=20.0, **kw: _provider()._run(
        script, [], workdir, lambda: False, lambda *_: None, time.monotonic() + seconds, **kw)


def test_a_download_of_any_size_starts_when_it_fits_the_free_space(tmp_path, monkeypatch):
    gib = 1024**3
    run = _worker(tmp_path, monkeypatch, lambda: 43 * gib)
    run(needed=40 * gib)   # far over the old 2 GiB limit, and exactly 3 GiB is left
    with pytest.raises(la.LinkError, match=r"not enough space .*\(42\.9 GB\)") as refused:
        run(needed=40 * gib + 1)
    assert str(refused.value).endswith("Free some space: it needs 46.2 GB free to start.")   # 46.17, never rounded down
    assert refused.value.status == 507


def test_no_download_starts_on_a_nearly_full_disk(tmp_path, monkeypatch):
    run = _worker(tmp_path, monkeypatch, lambda: la.START_RESERVE)
    with pytest.raises(la.LinkError, match=r"not enough space .* it needs 3\.3 GB free to start"):   # of an unknown size
        run()


@pytest.mark.parametrize("free,status,words", [
    (13, 507, r"\(20\.0 GB\)\. Free some space: it needs 23\.3 GB free to start\."), (64, 413, "larger than its allowance")])
def test_a_video_that_yt_dlp_leaves_out_for_its_size_says_why(tmp_path, monkeypatch, free, status, words):
    """yt-dlp names the size only then, and ends as if nothing were wrong."""
    said = "[download] File is larger than max-filesize (20000000000 bytes > 10737418240 bytes). Aborting."
    run = _worker(tmp_path, monkeypatch, lambda: free * 1024**3, f"print({said!r})")
    with pytest.raises(la.LinkError, match=words) as refused:
        run()
    assert refused.value.status == status


def test_a_running_download_stops_when_the_disk_fills(tmp_path, monkeypatch):
    readings = iter([64 * 1024**3])
    run = _worker(tmp_path, monkeypatch, lambda: next(readings, la.FREE_RESERVE - 1), "import time; time.sleep(30)")
    started = time.monotonic()
    with pytest.raises(la.LinkError, match="ran out of space"):
        run()
    assert time.monotonic() - started < 15


def test_a_large_file_earns_time_from_the_size_the_worker_reports(tmp_path, monkeypatch):
    assert la.job_seconds(1) == la.job_seconds(la.SIZED_BYTES) == la.MAX_SECONDS
    assert la.job_seconds(10 * la.SIZED_BYTES) == 10 * la.MAX_SECONDS
    assert la.job_seconds(la.MAX_BYTES) == la.MAX_JOB_SECONDS
    talk = "import time; print('SC_PROGRESS 1 %d', flush=True); time.sleep(3)"
    run = _worker(tmp_path, monkeypatch, lambda: 64 * 1024**3, talk % (20 * 1024**3))
    run(1.5)   # outlives its first allowance because 20 GiB is on its way
    silent = tmp_path / "silent"
    silent.mkdir()
    run = _worker(silent, monkeypatch, lambda: 64 * 1024**3, "import time; time.sleep(30)")
    with pytest.raises(la.LinkError, match="took too long"):
        run(1.5)


@pytest.mark.parametrize("launcher", ["link_sandbox_bwrap.py", "link_sandbox_peer.py"])
def test_the_sandbox_never_stops_a_job_the_supervisor_would_allow(launcher):
    import re
    source = (Path(la.__file__).parents[1] / "scripts" / launcher).read_text(encoding="utf-8")
    size, cpu = (re.search(rf"RLIMIT_{name}, \(([^,]+), ([^)]+)\)", source).groups() for name in ("FSIZE", "CPU"))
    assert size == ("1 << 40",) * 2 and la.MAX_BYTES == 1 << 40
    assert cpu == ("43200",) * 2 and la.MAX_JOB_SECONDS == 43200


def test_failed_queue_delivery_is_logged_with_a_code(tmp_path, monkeypatch):
    """A deliver() that raises still ends delivery_uncertain, but is now diagnosable (#588)."""
    import error_log
    logged = []
    monkeypatch.setattr(error_log, "log", lambda message, **kw: logged.append((message, kw["code"])))

    class Provider:
        def acquire(self, source, directory, stage, progress, cancelled):
            path = directory / "a.mp4"
            path.write_bytes(b"x" * 10)
            return path

    def deliver(owner, path):
        raise RuntimeError("queue refused")

    jobs = la.LinkJobs(tmp_path, Provider(), deliver, lambda owner: True)
    jobs._enqueue("o", la.parse_link("https://www.youtube.com/watch?v=dQw4w9WgXcQ"), "r")
    worker = jobs._worker
    worker.join(10)
    row = jobs.snapshot("o")[0]
    assert row["stage"] == "delivery_uncertain"
    assert logged == [("[site:link_delivery] Link download queue delivery failed", "runtime.background_job_failed")]
    jobs.close()


def test_the_torrent_engine_s_own_counts_reach_the_row_beside_its_bytes(tmp_path, monkeypatch):
    lines = ("[#2089b0 0B/0B CN:3 SD:0 DL:0B]", "[#2089b0 500B/1000B(50%) CN:25 SD:18 DL:100B ETA:5s]",
             "[#2089b0 600B/1000B(60%) CN:0 SD:0 DL:0B]", "SC_PROGRESS 700 1000")
    bytes_seen, peers_seen = [], []
    monkeypatch.setattr(la.shutil, "disk_usage", lambda _path: SimpleNamespace(free=64 * 1024**3))
    script = tmp_path / "worker.py"
    script.write_text("".join(f"print({line!r}, flush=True)\n" for line in lines))
    workdir = tmp_path / "w"
    workdir.mkdir()
    _provider()._run(script, [], workdir, lambda: False, lambda *seen: bytes_seen.append(seen),
                     time.monotonic() + 20, peers=lambda *seen: peers_seen.append(seen))
    assert peers_seen == [(3, 0), (25, 18), (0, 0)]
    assert bytes_seen == [(0, 0), (500, 1000), (600, 1000), (700, 1000)]
