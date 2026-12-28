"""#10137: a YouTube download yields to a thin cast buffer, running or new."""
import os
from types import SimpleNamespace

import pytest

import link_acquisition as acquisition
import torrent_bandwidth
from test_link_live_limit import THIN, buffer, launched

# Stands in for yt-dlp: logs its arguments, keeps a .part file, hangs until the last launch.
WORKER = r"""#!/bin/sh
[ -f demo.mp4.part ] && resumed=resumed || resumed=fresh
: >> demo.mp4.part
echo "$resumed $*" >> launches
[ "$(wc -l < launches)" -ge "${FINISH_AT:-3}" ] && { printf testdata > demo.mp4; exit 0; }
exec sleep 30
"""


@pytest.fixture
def download(tmp_path, monkeypatch):
    if os.name != "posix":
        pytest.skip("shell worker")
    for name, body in (("launcher", '#!/bin/sh\nexec "$@"\n'), ("yt-dlp", WORKER)):
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o700)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(torrent_bandwidth, "RELAUNCH_MIN_S", 0)
    monkeypatch.setattr(acquisition, "START_RESERVE", 0)
    monkeypatch.setattr(acquisition, "FREE_RESERVE", 0)
    provider = acquisition.CommandProvider(("youtube",))
    provider.launcher = str(tmp_path / "launcher")
    provider.tools["youtube"] = str(tmp_path / "yt-dlp")
    provider.probe = "/trusted/ffprobe"
    monkeypatch.setattr(provider, "_isolation_verified", lambda kind: True)
    monkeypatch.setattr(acquisition.media_probe_runner, "_ffprobe_cancellable", lambda *a, **k:
                        SimpleNamespace(returncode=0, stdout='{"streams": [{"codec_type": "video"}]}'))
    source = acquisition.parse_link("https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def run(playback):
        provider.playback_state = playback
        path = provider.acquire(source, work, lambda stage: None, lambda *a: None, lambda: False)
        assert path.read_bytes() == b"testdata"
        return [line.split() for line in (work / "launches").read_text().splitlines()]

    return run, work


def rate(words):
    return words[words.index("--limit-rate") + 1] if "--limit-rate" in words else None


def test_running_download_follows_the_buffer_and_resumes(download):
    run, work = download

    def playback():  # healthy, then thin once the first worker runs, then recovered
        return buffer(4 if launched(work) == 1 else 90)

    launches = run(playback)
    assert [rate(words) for words in launches] == [None, THIN, None]
    assert [words[0] for words in launches] == ["fresh", "resumed", "resumed"]


def test_new_download_starts_limited_on_a_thin_buffer(download, monkeypatch):
    run, _work = download
    monkeypatch.setenv("FINISH_AT", "1")
    assert [rate(words) for words in run(lambda: buffer(4))] == [THIN]


@pytest.mark.parametrize("playback", [None, lambda: None, lambda: buffer(90)],
                         ids=["unwired", "no-reading", "healthy"])
def test_download_stays_unlimited(download, monkeypatch, playback):
    run, _work = download
    monkeypatch.setenv("FINISH_AT", "1")
    assert [rate(words) for words in run(playback)] == [None]


def test_a_failing_playback_probe_never_fails_the_download(download, monkeypatch):
    run, _work = download
    monkeypatch.setenv("FINISH_AT", "1")
    monkeypatch.setattr(torrent_bandwidth.LiveLimit, "due", lambda self: 1 / 0)
    assert len(run(lambda: buffer(90))) == 1
