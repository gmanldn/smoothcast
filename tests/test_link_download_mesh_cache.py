"""A finished link download joins the mesh cache like a finished upload (#9123)."""
import threading
from types import SimpleNamespace

import pytest

import cache_policy
import house_fetch
import link_acquisition
import mesh_upload_cache as muc

SOURCE = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
OWNER = "k" * 64


class Provider:
    """Writes one small file instead of running a downloader."""

    def __init__(self):
        self.acquired = 0

    def capabilities(self):
        return {"youtube": True, "magnet": False}

    def search_available(self):
        return False

    def magnet_search_available(self):
        return False

    def acquire(self, source, directory, stage, progress, cancelled, **_extra):
        self.acquired += 1
        path = directory / "film.mp4"
        path.write_bytes(b"film" * 1000)
        return path


@pytest.fixture
def workers(monkeypatch):
    """The cache copies started, so a test can wait for them."""
    started, real = [], muc.offer

    def offer(*args, **kwargs):
        started.append(real(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(muc, "offer", offer)
    monkeypatch.setattr(cache_policy, "configured_mesh_cache_bytes", lambda: 1024 ** 3)
    return started


def _server(tmp_path, refuse=False):
    dispatched = threading.Semaphore(0)

    def dispatch(_action, _payload):
        dispatched.release()
        if refuse:
            raise RuntimeError("queue refused")

    return SimpleNamespace(library_browser=SimpleNamespace(cache_dir=tmp_path / "house"),
                           dispatch=dispatch, dispatched=dispatched)


def _wait_ready(jobs, job_id):
    pause = threading.Event()
    for _ in range(500):
        stage = jobs._jobs[job_id].stage
        if stage in link_acquisition.TERMINAL:
            return stage
        pause.wait(0.02)
    raise AssertionError("download did not finish")


def test_finished_download_is_cached_and_is_not_fetched_again(tmp_path, workers):
    server, provider = _server(tmp_path), Provider()
    jobs = link_acquisition.LinkJobs(tmp_path / "links", provider, muc.link_delivery(server),
                                     lambda _key: True)
    try:
        first = jobs.submit(OWNER, SOURCE, "a" * 32)
        assert _wait_ready(jobs, first) == "ready"
        workers[0].join(10)
        (media,) = (tmp_path / "links").rglob("film.mp4")
        cached = house_fetch.cached(tmp_path / "house", muc.key_of(media), ".mp4")
        assert cached is not None and cached.read_bytes() == media.read_bytes()
        assert media.stat().st_nlink == 1  # copied: the retained download still verifies
        second = jobs.submit(OWNER, SOURCE, "b" * 32)
        assert _wait_ready(jobs, second) == "ready"
        assert provider.acquired == 1
        assert muc.forget(server, muc.key_of(media)) == 1
        assert media.is_file()
    finally:
        jobs.close()


def test_refused_queue_add_caches_nothing(tmp_path, workers):
    server = _server(tmp_path, refuse=True)
    media = tmp_path / "film.mp4"
    media.write_bytes(b"film")
    with pytest.raises(RuntimeError, match="queue refused"):
        muc.link_delivery(server)(OWNER, media)
    assert workers == [] and not (tmp_path / "house").exists()
