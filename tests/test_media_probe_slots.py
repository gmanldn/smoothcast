"""#10331: media checks share a few probe slots, and starting playback has its own."""
from __future__ import annotations

import contextlib
import io
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import link_acquisition
import media_probe_runner as mpr
import media_probe_slots as slots_module
import portal_uploads
import queue_crawl
import streamer

EMPTY = subprocess.CompletedProcess([], 0, '{"streams": [{"codec_type": "audio"}], "format": {"duration": "1"}}', "")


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
    yield gate
    gate.open.set()


def _start(call, *args, **kwargs):
    box = SimpleNamespace(value=None, error=None)

    def run():
        try:
            box.value = call(*args, **kwargs)
        except Exception as error:  # noqa: BLE001 - handed to the test
            box.error = error
    box.thread = threading.Thread(target=run, daemon=True)
    box.thread.start()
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
