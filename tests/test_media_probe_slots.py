"""#10331: media checks share a few probe slots, and starting playback has its own."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cast_receiver_port
import dlna
import dlna_receiver_port
import errors
import headless_owner
import library_folders
import library_index
import library_index_v2
import link_acquisition
import media_probe_runner as mpr
import media_probe_slots as slots_module
import media_tools
import portal_cover
import portal_uploads
import queue_crawl
import queue_metadata
import screenshot
import streamer

EMPTY = subprocess.CompletedProcess([], 0, '{"streams": [{"codec_type": "audio"}], "format": {"duration": "1"}}', "")


_STARTED: list[threading.Thread] = []


class Gate:
    """Stands in for ffprobe: each run is counted and lasts until the gate opens."""

    def __init__(self) -> None:
        self.open, self.running, self.names, self._lock = threading.Event(), 0, [], threading.Lock()

    def __call__(self, args, *_args):
        with self._lock:
            self.running += 1
            self.names.append(args[-1])
        self.open.wait(20)
        with self._lock:
            self.running -= 1
        return EMPTY

    def reaches(self, count: int, within: float = 5) -> bool:
        limit = time.monotonic() + within
        while len(self.names) < count and time.monotonic() < limit:
            time.sleep(0.01)
        return len(self.names) >= count


@pytest.fixture
def gate(monkeypatch):
    gate = Gate()
    monkeypatch.setattr(mpr, "_run_bounded", gate)
    _STARTED.clear()
    yield gate
    gate.open.set()
    for thread in _STARTED:  # a probe still waiting for a slot must not run into the next test
        thread.join(5)
        assert not thread.is_alive()


def _start(call, *args, **kwargs):
    box = SimpleNamespace(value=None, error=None)

    def run():
        try:
            box.value = call(*args, **kwargs)
        except Exception as error:  # noqa: BLE001 - handed to the test
            box.error = error
    box.thread = threading.Thread(target=run, daemon=True)
    box.thread.start()
    _STARTED.append(box.thread)
    return box


def _background(name="file", **kwargs):
    return _start(mpr.in_background, mpr._ffprobe_cancellable, ["ffprobe", name], threading.Event(), **kwargs)


def _all_free() -> bool:
    slots = [slots_module._BACKGROUND_SLOTS, slots_module._BACKGROUND_SLOTS, slots_module._PLAYBACK_SLOT]
    taken = [slot for slot in slots if slot.acquire(blocking=False)]
    for slot in taken:
        slot.release()
    return len(taken) == 3


def test_a_third_background_probe_waits_for_a_slot(gate):
    rows = [_background(str(n)) for n in range(3)]
    assert gate.reaches(2)
    assert not gate.reaches(3, within=0.3) and gate.running == 2
    gate.open.set()
    for row in rows:
        row.thread.join(5)
        assert row.value is EMPTY
    assert len(gate.names) == 3 and _all_free()


def test_playback_starts_while_both_background_slots_are_busy(gate):
    for n in range(3):
        _background(str(n))
    assert gate.reaches(2)
    play = _start(mpr._ffprobe_cancellable, ["ffprobe", "play"], threading.Event())
    assert gate.reaches(3) and gate.names[-1] == "play"
    gate.open.set()
    play.thread.join(5)
    assert play.value is EMPTY


def test_only_one_playback_probe_runs_at_once(gate):
    for n in range(2):
        _start(mpr._ffprobe_cancellable, ["ffprobe", str(n)], threading.Event())
    assert gate.reaches(1)
    assert not gate.reaches(2, within=0.3)


def test_playing_a_file_never_waits_for_its_own_queued_background_check(gate, tmp_path):
    film = tmp_path / "film.mkv"
    film.write_bytes(b"film")
    for n in range(2):
        _background(str(n))
    assert gate.reaches(2)
    queued = _start(mpr.in_background, streamer.ffprobe, film)
    queued.thread.join(0.2)
    assert queued.thread.is_alive() and len(gate.names) == 2
    _start(streamer.ffprobe, film)
    assert gate.reaches(3) and gate.names[-1] == str(film)


def test_waiting_ends_with_try_again_and_stop_ends_it_at_once(gate):
    for n in range(2):
        _background(str(n))
    assert gate.reaches(2)
    row = _background("late", wait=0.1)
    row.thread.join(5)
    assert isinstance(row.error, mpr.ProbeBusy) and "Try again" in str(row.error)
    assert row.error.code == "media.probe_busy" and str(row.error) != mpr.UNREADABLE
    stop = threading.Event()
    row = _background("stopped", wait=30, stop=stop)
    stop.set()
    row.thread.join(2)
    assert not row.thread.is_alive() and type(row.error) is mpr.StreamError
    assert len(gate.names) == 2


def test_waiting_does_not_use_up_the_probes_own_time(monkeypatch):
    seen = []
    monkeypatch.setattr(mpr, "_run_bounded", lambda _args, _cancel, timeout, *_: seen.append(timeout) or EMPTY)
    with mpr._slot(slots_module._BACKGROUND_SLOTS, 1, None), _other_thread_holds(slots_module._BACKGROUND_SLOTS, 0.4):
        row = _background("late", timeout=7)
        row.thread.join(5)
    assert row.value is EMPTY and seen == [7]


class _other_thread_holds:
    def __init__(self, slots, seconds):
        self.slots, self.seconds = slots, seconds

    def __enter__(self):
        assert self.slots.acquire(timeout=1)
        threading.Timer(self.seconds, self.slots.release).start()

    def __exit__(self, *_exc):
        return None


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("path", ["ok", "nonzero", "timeout", "cancel", "output", "missing"])
def test_every_exit_gives_the_slot_back(background, path):
    cancel = threading.Event()
    args, options, expected = {
        "ok": (_python("print('{}')"), {}, None),
        "nonzero": (_python("raise SystemExit(3)"), {}, None),
        "timeout": (_python("import time;time.sleep(30)"), {"timeout": 0.3}, mpr.StreamPreparationError),
        "cancel": (_python("import time;time.sleep(30)"), {}, mpr.StreamError),
        "output": (_python("print('x'*100000)"), {"max_stdout": 1000}, mpr.StreamPreparationError),
        "missing": (["/nonexistent/ffprobe"], {}, (OSError, mpr.StreamError)),
    }[path]
    if path == "cancel":
        threading.Timer(0.3, cancel.set).start()
    for _ in range(3):  # more runs than slots
        with pytest.raises(expected) if expected else contextlib.nullcontext() as caught:
            if background:
                mpr.in_background(mpr._ffprobe_cancellable, args, cancel, stop=cancel, **options)
            else:
                mpr._ffprobe_cancellable(args, cancel, **options)
        assert expected is None or not isinstance(caught.value, mpr.ProbeBusy)
        assert _all_free()


def _busy(*_args, **_kwargs):
    raise mpr.ProbeBusy(mpr.BUSY, code="media.probe_busy")


def test_a_busy_host_keeps_the_upload_and_the_retry_succeeds(tmp_path, monkeypatch):
    store = portal_uploads.UploadManager(tmp_path / "uploads")
    row = store.create("owner", "song.mp3", 4, queue_only=True)
    store.append("owner", row["id"], "bytes 0-3/4", 4, io.BytesIO(b"song"))
    real = mpr.in_background
    monkeypatch.setattr(mpr, "in_background", _busy)
    with pytest.raises(portal_uploads.UploadError) as refused:
        store.finalize("owner", row["id"], queue_only=True)
    assert refused.value.status == 503 and str(refused.value) == mpr.BUSY
    monkeypatch.setattr(mpr, "in_background", real)
    monkeypatch.setattr(streamer, "ffprobe", lambda path: SimpleNamespace(
        duration=1.0, audio_streams=[1], has_video=False, is_audio_only=True))
    path, _name, _dispatch = store.finalize("owner", row["id"], queue_only=True)
    assert path.read_bytes() == b"song"


def test_a_busy_host_leaves_the_queue_check_waiting_and_the_download_is_not_called_unreadable(tmp_path, monkeypatch):
    monkeypatch.setattr(mpr, "in_background", _busy)
    crawl = queue_crawl.QueueCrawler.__new__(queue_crawl.QueueCrawler)
    crawl.store, crawl._probe, crawl._allowed = SimpleNamespace(get=lambda _key: None), object(), lambda: True
    job = queue_crawl.Job(path="film")
    job.key = "key"
    crawl._work(job)
    assert job.state == "waiting"
    runner = SimpleNamespace(launcher="launcher", probe="ffprobe")
    with pytest.raises(link_acquisition.LinkError) as refused:
        link_acquisition.CommandProvider._verify_media(runner, tmp_path / "film", tmp_path, lambda: False)
    assert refused.value.status == 503 and str(refused.value) == mpr.BUSY


def test_a_busy_host_leaves_queued_cover_art_waiting(monkeypatch):
    monkeypatch.setattr(mpr, "in_background", _busy)
    crawl = queue_crawl.QueueCrawler.__new__(queue_crawl.QueueCrawler)
    crawl.store, crawl._probe, crawl._allowed = SimpleNamespace(get=lambda _key: None), object(), lambda: True
    crawl._prepare = crawl._on_change = None
    job = queue_crawl.Job(path="film")
    job.key = "key"
    crawl._work(job)
    assert job.state == "waiting"
    crawl.store = SimpleNamespace(get=lambda _key: SimpleNamespace(video_stream=None))
    crawl._prepare, job.state = _busy, "queued"          # its cover art met a busy host
    crawl._work(job)
    assert (job.state, job.prepared) == ("waiting", False)


@pytest.fixture
def all_busy(monkeypatch):
    """Both background slots are taken, and callers with a limit give up soon."""
    real = mpr.in_background
    monkeypatch.setattr(mpr, "in_background", lambda *args, wait=0.1, **kwargs: real(
        *args, wait=wait if wait == float("inf") else 0.1, **kwargs))
    monkeypatch.setattr(link_acquisition, "_VERIFY_WAIT", 0.1, raising=False)
    monkeypatch.setattr(media_tools, "find_media_tool", lambda name: name)
    monkeypatch.setattr(media_tools, "resolve_media_tool", lambda name: name)
    held = [slots_module._BACKGROUND_SLOTS] * 2
    for slot in held:
        assert slot.acquire(timeout=1)

    def free():
        while held:
            held.pop().release()
    yield free
    free()


class _Downloads(link_acquisition.CommandProvider):
    """The real check of a finished download, without the download."""

    def __init__(self):
        super().__init__(("magnet", "youtube"))
        self.launcher, self.probe, self.file = "launcher", "ffprobe", None

    def capabilities(self):
        return {"youtube": True, "magnet": True}

    def acquire(self, _source, directory, stage, _progress, cancelled, **_options):
        self.file = directory / "film.mp4"
        self.file.write_bytes(b"film")
        stage("verifying")
        self._verify_media(self.file, directory, cancelled)
        return self.file


def _download(tmp_path):
    provider, delivered = _Downloads(), []
    jobs = link_acquisition.LinkJobs(tmp_path, provider, lambda _owner, path: delivered.append(path), lambda _owner: True)
    return provider, delivered, jobs, jobs.submit("owner", "https://youtu.be/abcdefghijk", "request-0001")


def _until(check, seconds=5.0) -> bool:
    limit = time.monotonic() + seconds
    while not check() and time.monotonic() < limit:
        time.sleep(0.01)
    return check()


def _stage(jobs) -> str:
    return jobs.snapshot("owner")[0]["stage"]


def test_a_finished_download_waits_out_a_busy_host_and_completes(tmp_path, all_busy, monkeypatch):
    monkeypatch.setattr(mpr, "_run_bounded", lambda *_args: EMPTY)
    provider, delivered, jobs, _job = _download(tmp_path)
    try:
        assert _until(lambda: _stage(jobs) == "verifying")
        assert not _until(lambda: _stage(jobs) != "verifying", 0.6)      # well past the shortened limit
        assert provider.file.read_bytes() == b"film" and not delivered
        all_busy()
        assert _until(lambda: _stage(jobs) == "ready"), jobs.snapshot("owner")
        assert delivered == [provider.file] and provider.file.read_bytes() == b"film"
    finally:
        jobs.close()


def test_cancel_ends_a_downloads_wait_for_a_busy_host(tmp_path, all_busy):
    _provider, delivered, jobs, job = _download(tmp_path)
    try:
        assert _until(lambda: _stage(jobs) == "verifying")
        jobs.cancel("owner", job)
        assert _until(lambda: _stage(jobs) == "cancelled", 2), jobs.snapshot("owner")
        assert not delivered
    finally:
        jobs.close()


FILM = subprocess.CompletedProcess([], 0, json.dumps({
    "format": {"duration": "60"}, "streams": [
        {"index": 0, "codec_type": "audio", "codec_name": "aac", "tags": {"language": "fra"}}]}), "")


def test_a_busy_host_does_not_mark_a_library_file_unreadable(tmp_path, all_busy, monkeypatch):
    monkeypatch.setattr(mpr, "_run_bounded", lambda *_args: FILM)
    films, db = tmp_path / "films", tmp_path / "v1.sqlite"
    films.mkdir()
    (films / "film.mkv").write_bytes(b"film")
    library_index.scan(films, db, probe=True)
    assert library_index.list_media(db)[0]["metadata"] == {}
    all_busy()
    assert library_index.scan(films, db, probe=True)["probed"] == 1
    assert library_index.list_media(db)[0]["metadata"]["streams"]


def test_a_busy_host_leaves_a_library_film_for_the_next_scan(tmp_path, all_busy, monkeypatch):
    monkeypatch.setattr(mpr, "_run_bounded", lambda *_args: FILM)
    films = tmp_path / "films"
    films.mkdir()
    (films / "film.mkv").write_bytes(b"film")
    folder = library_folders.LibraryFolder("f1", str(films), "Films")
    index = library_index_v2.LibraryIndexer(tmp_path / "v2.sqlite")
    index._folders = [folder]
    try:
        assert index.scan_folder(folder)["added"] == 0 and index.count() == 0
        all_busy()
        assert index.scan_folder(folder)["added"] == 1
        assert index.snapshot_page(None)[0][0]["langs"] == "fra"
    finally:
        index.stop()


def test_a_busy_host_leaves_a_queue_length_unknown_not_zero():
    def probe(path):
        if path == "busy":
            _busy()
        return 60.0
    assert queue_metadata.inspect(("busy", "film"), probe) == {"film": 60.0}


def test_a_busy_host_is_not_remembered_as_no_artwork(tmp_path, all_busy):
    song = tmp_path / "song.mp3"
    song.write_bytes(b"song")
    with pytest.raises(mpr.ProbeBusy):
        screenshot.cover_art(song)
    looks = []

    def embedded(_path):
        looks.append(1)
        return _busy() if len(looks) == 1 else b"\xff\xd8\xff" + b"x" * 40 + b"\xff\xd9"
    cover = portal_cover.Cover(song, "Song", None, True, True)
    bridge = portal_cover.CoverBridge(lambda work: work(), resolve=lambda c: portal_cover.find_art(c, embedded=embedded))
    bridge.publish(cover)
    bridge._retry_at = 0.0                               # the short pause before the next try is over
    assert bridge.request(bridge.publish(cover)), "the picture was given up after one busy look"
    assert len(looks) == 2


@pytest.mark.parametrize("wrote", ["import sys\nwhile True: sys.stdout.write('x' * 65536)\n",
                                   "raise SystemExit(1)\n"], ids=["output limit", "probe gave up"])
def test_a_download_refused_by_the_check_ends_once_and_leaves_no_file(tmp_path, monkeypatch, wrote):
    """#10331: the real check, the real limits and the real job; only the program checked is small."""
    script = tmp_path / "check.py"
    script.write_text(wrote)
    monkeypatch.setattr(link_acquisition, "_VERIFY_OUTPUT", 64 * 1024)
    provider, delivered = _Downloads(), []
    provider.launcher, provider.probe = sys.executable, str(script)
    jobs = link_acquisition.LinkJobs(tmp_path / "jobs", provider, lambda _owner, path: delivered.append(path),
                                     lambda _owner: True)
    try:
        job = jobs.submit("owner", "https://youtu.be/abcdefghijk", "request-0001")
        assert _until(lambda: _stage(jobs) == "failed", 15), jobs.snapshot("owner")
        [row] = jobs.snapshot("owner")
        assert row["error"] in ("The acquired media could not be verified.",
                                "The acquired file has no readable audio or video stream.")
        assert str(tmp_path) not in row["error"] and not delivered
        assert provider.file is not None and not (tmp_path / "jobs" / job).exists()
        assert _all_free()
    finally:
        jobs.close()


@pytest.mark.parametrize("wrote, code", [("while True: print('x' * 65536)", "media.probe_limit"),
                                         ("raise SystemExit(1)", "media.probe_failed")])
@pytest.mark.parametrize("receiver", ["cast", "dlna"])
def test_casting_a_file_the_probe_refuses_says_so_and_never_blames_the_tv(tmp_path, monkeypatch, receiver, wrote, code):
    """#8238: the TV was never asked, so the room hears about the file, in the catalogue's own words."""
    monkeypatch.setattr(media_tools, "limited_probe", lambda _args: [sys.executable, "-c", wrote])
    monkeypatch.setattr(mpr, "MAX_STDOUT_BYTES", 64 * 1024)
    asked = []
    if receiver == "cast":
        port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
        monkeypatch.setattr(port, "_connect", lambda: asked.append("connect"))
    else:
        monkeypatch.setattr(dlna, "negotiate_media_type", lambda _renderer: "video/mp4")
        port = dlna_receiver_port.DlnaReceiverPort(
            SimpleNamespace(host="127.0.0.1", key="TV"), session_factory=lambda: asked.append("session"))
    owner = headless_owner.HeadlessOwner(port=port)
    film = tmp_path / "film.mp4"
    film.write_bytes(b"film")
    assert owner.handle("play", {"media": str(film)})["accepted"] is False
    assert owner.last_error == errors.CATALOGUE[code].message
    assert owner.snapshot()["playback"]["owner"] is None and not asked
    assert film.exists() and _all_free()
