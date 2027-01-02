"""The job's folder stays the same folder from start to end, on every system (#10800)."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys
import time
from types import SimpleNamespace

import pytest

import link_acquisition as links

YOUTUBE = "https://www.youtube.com/watch?v=scFixture01"
MESSAGE = "The download failed, or the source is unavailable."


def link(place: Path, target: Path) -> None:
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(place))  # needs no rights that an ordinary user lacks
    else:
        place.symlink_to(target, target_is_directory=True)


def replace(folder: Path, other: Path) -> None:
    shutil.rmtree(folder)
    link(folder, other)


@pytest.fixture
def other(tmp_path):
    """A folder of the user's, with a file that looks like the film and one that does not."""
    folder = tmp_path / "other"
    folder.mkdir()
    (folder / "private.mp4").write_bytes(b"private")
    (folder / "notes.txt").write_bytes(b"notes")
    (folder / "folder").mkdir()
    return folder


def untouched(other: Path) -> bool:
    return (sorted(path.name for path in other.iterdir()) == ["folder", "notes.txt", "private.mp4"]
            and (other / "private.mp4").read_bytes() == b"private")


@pytest.fixture
def provider(tmp_path, monkeypatch):
    monkeypatch.setattr(links, "START_RESERVE", 0)
    monkeypatch.setattr(links, "FREE_RESERVE", 0)
    found = links.CommandProvider(("youtube",))
    found.launcher, found.tools["youtube"], found.probe = str(tmp_path / "launcher"), str(tmp_path / "yt-dlp"), "/trusted/ffprobe"
    monkeypatch.setattr(found, "capabilities", lambda: {"youtube": True})
    monkeypatch.setattr(links.media_probe_runner, "_ffprobe_cancellable", lambda *a, **k:
                        SimpleNamespace(returncode=0, stdout='{"streams": [{"codec_type": "video"}]}'))
    return found


def acquire(provider, folder):
    return provider.acquire(links.parse_link(YOUTUBE), folder, lambda _stage: None, lambda *_: None, lambda: False)


@pytest.mark.parametrize("fails", [True, False])
def test_a_tool_that_puts_a_link_there_ends_the_job(provider, tmp_path, other, monkeypatch, fails):
    """Whether it says that it failed, when the app would tidy up and try again, or that all is well."""
    folder, starts = tmp_path / "job", []
    folder.mkdir()

    def run(_tool, _args, directory, cancelled, *_rest, **_more):
        assert not cancelled()
        starts.append(directory)
        replace(directory, other)
        if fails:
            raise links.LinkError(502, MESSAGE)
    monkeypatch.setattr(provider, "_run", run)
    with pytest.raises(links.LinkError, match=MESSAGE):
        acquire(provider, folder)
    assert len(starts) == 1 and untouched(other)


def test_a_restart_for_another_speed_does_not_follow_a_link(provider, tmp_path, other, monkeypatch):
    folder, starts = tmp_path / "job", []
    folder.mkdir()
    real = provider._run

    def run(tool, args, directory, cancelled, progress, deadline, **more):
        starts.append(directory)
        if len(starts) == 1:
            replace(directory, other)
            raise links._Relaunch(deadline)
        return real(tool, args, directory, cancelled, progress, deadline)
    monkeypatch.setattr(provider, "_run", run)
    monkeypatch.setattr(links.subprocess, "Popen", lambda *_a, **_k: pytest.fail("a tool was started in another folder"))
    with pytest.raises(links.LinkError, match=MESSAGE):
        acquire(provider, folder)
    assert untouched(other)


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps a folder that a running program is in")
def test_a_running_tool_that_does_it_is_stopped(provider, tmp_path, other):
    folder, starts = tmp_path / "job", tmp_path / "starts"
    folder.mkdir()
    (tmp_path / "launcher").write_text('#!/bin/sh\nexec "$@"\n')
    (tmp_path / "yt-dlp").write_text(f'#!/bin/sh\necho x >> "{starts}"\ncd /\nrm -rf "{folder}"\nln -s "{other}" "{folder}"\nexec sleep 60\n')
    for name in ("launcher", "yt-dlp"):
        (tmp_path / name).chmod(0o700)
    began = time.monotonic()
    with pytest.raises(links.LinkError, match=MESSAGE):
        acquire(provider, folder)
    assert time.monotonic() - began < 30 and starts.read_text() == "x\n" and untouched(other)


def test_the_whole_job_ends_plainly_and_the_next_one_works(tmp_path, other):
    root, delivered = tmp_path / "jobs", []
    root.mkdir()

    class Provider:
        swap = True

        def capabilities(self):
            return {"youtube": True, "magnet": False}

        def acquire(self, _source, folder, stage, _progress, _cancelled):
            stage("downloading")
            if self.swap:
                replace(folder, other)
                return folder / "private.mp4"
            (folder / "film.mp4").write_bytes(b"film")
            return folder / "film.mp4"
    provider = Provider()
    jobs = links.LinkJobs(root, provider, lambda _owner, path: delivered.append(path), lambda _owner: True)

    def ended(number: int) -> dict:
        until = time.monotonic() + 10
        while time.monotonic() < until:
            done = [row for row in jobs.snapshot() if row["stage"] in ("failed", "ready")]
            if len(done) == number:
                return next(row for row in done if row["stage"] == ("failed" if number == 1 else "ready"))
            time.sleep(0.01)
        raise AssertionError(jobs.snapshot())
    try:
        jobs.submit("one", YOUTUBE, "request-number-1")
        assert ended(1)["error"] == MESSAGE and delivered == [] and untouched(other)
        assert not [path for path in root.iterdir() if links.JOB_ID.fullmatch(path.name)], "the link was left there"
        provider.swap = False
        jobs.submit("one", YOUTUBE.replace("01", "02"), "request-number-2")
        ended(2)
        assert [path.name for path in delivered] == ["film.mp4"]
    finally:
        jobs.close()


def test_another_real_folder_in_its_place_is_left_alone(tmp_path, other):
    folder = tmp_path / "job"
    folder.mkdir()
    same = links._same_folder(folder)
    same()
    folder.rename(tmp_path / "away")
    other.rename(folder)
    with pytest.raises(links.LinkError):
        same()
    links._remove_staging(folder, same)
    assert untouched(folder)


def test_a_link_from_the_start_is_never_a_jobs_folder(tmp_path, other):
    link(tmp_path / "job", other)
    with pytest.raises(links.LinkError):
        links._same_folder(tmp_path / "job")()


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows can do this without removing the folder")
def test_a_folder_that_became_a_junction_is_noticed(tmp_path, other):
    """A junction set on the folder itself keeps its numbers."""
    import _winapi
    folder = tmp_path / "job"
    folder.mkdir()
    same = links._same_folder(folder)
    folder.rmdir()
    _winapi.CreateJunction(str(other), str(folder))
    assert links._place(folder) == links._LINK
    with pytest.raises(links.LinkError):
        same()
    links._remove_staging(folder, same)
    assert not os.path.lexists(folder) and untouched(other)
