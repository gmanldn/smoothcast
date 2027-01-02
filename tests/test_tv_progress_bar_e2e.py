"""#10670: the TV is given the film's real length, so its own bar runs once from start to end.

A real daemon, encoder and HLS server on loopback; the fake TV reports the stream type it
was sent and the length listed by the playlist it read, which is what a TV draws from."""
from __future__ import annotations

import subprocess

import pytest

from test_headless_e2e_fakecast import LOAD_WAIT, Service, until

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group("headless_fakecast_journey")]
LENGTH = 130.0


def film(path, sound=("-f", "lavfi", "-i", "sine")):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=24", *sound,
         "-t", str(LENGTH), "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(path)],
        check=True, timeout=60)
    return path


def tv_says(service) -> dict:
    return service.receiver._media_status()


def drag_the_tvs_bar(tv, second: float) -> None:
    """The TV's remote: the player drops what it was fetching and waits for that place."""
    with tv._lock:
        tv._fetch_cancelled.set()
        tv._media_state, tv._current_time = "BUFFERING", second
    tv.emit_media_status(tv._media_status())


def test_the_tvs_bar_spans_the_film_and_can_be_dragged_past_what_is_encoded():
    service = Service()
    try:
        service.receiver.report_stream = True
        service.receiver.slow_segments(2.0)  # real time
        clip = film(service.sandbox.media / "film.mkv")
        service.spawn()
        assert service.ready(), service.stderr()
        service.play(clip)
        assert until(lambda: tv_says(service)["playerState"] == "PLAYING", LOAD_WAIT), service.failure()

        media = tv_says(service)["media"]
        assert media["streamType"] == "BUFFERED"
        assert media["duration"] == pytest.approx(LENGTH, abs=0.5)

        drag_the_tvs_bar(service.receiver, 100.0)
        assert until(lambda: len(service.calls("LOAD")) == 2, LOAD_WAIT), service.failure()
        assert service.calls("LOAD")[1]["currentTime"] == pytest.approx(100.0, abs=1.0)
        assert until(lambda: tv_says(service)["playerState"] == "PLAYING", LOAD_WAIT), service.failure()
        after = tv_says(service)  # the bar keeps its length and its place
        assert after["media"]["duration"] == pytest.approx(LENGTH, abs=0.5)
        assert 99.0 <= after["currentTime"] <= 125.0
        where = service.api("status")["result"]["room"]["playback"]
        assert where["status"] == "playing" and where["item"] == str(clip)

        kept = []
        def finished():
            kept.append(len(list(service.sandbox.root.rglob("segment-*.ts"))))
            return service.status()["room"]["playback"]["status"] == "idle"
        assert until(finished, 60.0, step=0.5), (tv_says(service), service.failure())
        assert not service.receiver.media_fetch_errors
        assert max(kept) <= 26, "only the window is kept on disk"
    finally:
        service.close()


def why(service) -> list[str]:
    """The refusals in the daemon's and the stream server's own logs, without addresses."""
    logs = [log for name in ("errors.log", "server.log") for log in service.sandbox.root.rglob(name)]
    return [line.split(" ", 2)[-1][:160] for log in logs for line in log.read_text("utf-8", "replace").splitlines()
            if '" 404' in line or "cast.playback_unconfirmed" in line or "did not confirm" in line]


def test_a_skip_plays_on_a_tv_that_reads_the_first_segment_before_it_jumps():
    """A real TV read segment 0 of the new stream first, never got it and never played."""
    service = Service()
    try:
        tv = service.receiver
        tv.report_stream = tv.probe_first = True
        tv.slow_segments(2.0)  # real time
        clip = film(service.sandbox.media / "film.mkv")
        service.spawn()
        assert service.ready(), service.stderr()
        service.play(clip)
        assert until(lambda: tv_says(service)["playerState"] == "PLAYING", LOAD_WAIT), service.failure()

        assert service.api("seek", {"position": 100.0})["ok"] is True
        assert until(lambda: len(service.calls("LOAD")) == 2, LOAD_WAIT), service.failure()
        assert service.calls("LOAD")[1]["currentTime"] == pytest.approx(100.0, abs=1.0)
        assert until(lambda: tv_says(service)["playerState"] == "PLAYING", LOAD_WAIT), (
            f"the TV never played after the skip; it read {tv.format_probes}; the app said {why(service)}")
        after = tv_says(service)
        assert after["media"]["duration"] == pytest.approx(LENGTH, abs=0.5)
        assert 99.0 <= after["currentTime"] <= 125.0
        assert not tv.media_fetch_errors
    finally:
        service.close()


@pytest.mark.parametrize(("sound", "skip_to", "until_second", "hears"), [
    pytest.param(("-itsoffset", "5", "-f", "lavfi", "-i", "sine"), None, 12.0, True, id="sound-starts-late"),
    pytest.param(("-f", "lavfi", "-t", "126.5", "-i", "sine"), 110.0, 129.0, True, id="sound-ends-early"),
    pytest.param((), 100.0, 106.0, False, id="no-sound"),
])
def test_a_film_with_missing_sound_plays_on_such_a_tv(sound, skip_to, until_second, hears):
    """The TV opens a sound track only if it is told of one, and then needs it in the first segment."""
    service = Service()
    try:
        tv = service.receiver
        tv.report_stream = tv.probe_first = True
        tv.slow_segments(2.0)
        clip = film(service.sandbox.media / "film.mkv", sound)
        service.spawn()
        assert service.ready(), service.stderr()
        service.play(clip)
        assert until(lambda: tv_says(service)["playerState"] == "PLAYING", LOAD_WAIT), service.failure()
        if skip_to is not None:
            assert service.api("seek", {"position": skip_to})["ok"] is True
            assert until(lambda: len(service.calls("LOAD")) == 2, LOAD_WAIT), service.failure()

        def reached():
            now = tv_says(service)
            return now["playerState"] == "PLAYING" and now["currentTime"] >= until_second
        assert until(reached, LOAD_WAIT), (
            f"stopped at {tv_says(service)['currentTime']}; errors {tv.media_fetch_errors}; it read "
            f"{tv.format_probes}; the app said {why(service)}")
        assert tv.sound_on is hears
    finally:
        service.close()
