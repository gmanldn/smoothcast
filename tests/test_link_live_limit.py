"""#10113: a running torrent download takes the new limit when the cast's buffer changes."""
import os
from types import SimpleNamespace

import pytest

import link_acquisition as acquisition
import torrent_bandwidth
from test_link_acquisition import _info, _torrent

THIN, FULL = str(torrent_bandwidth.WARM_FLOOR_BPS), torrent_bandwidth.DEFAULT_DOWNLOAD_LIMIT


def buffer(seconds):
    return {"throughput_bps": 0, "buffer_s": seconds, "playback_bps": 0}


def test_live_limit_waits_between_relaunches_and_only_for_a_change():
    now, ahead = [100.0], [90]
    live = torrent_bandwidth.LiveLimit(lambda: buffer(ahead[0]), clock=lambda: now[0])
    assert live.launch() == FULL
    ahead[0] = 4
    now[0] += torrent_bandwidth.RELAUNCH_MIN_S - 1
    assert not live.due()  # too soon to give up the peers again
    now[0] += 1
    assert live.due()
    assert live.launch() == THIN and not live.due()
    ahead[0] = 90
    now[0] += torrent_bandwidth.RELAUNCH_MIN_S
    assert live.due() and live.launch() == FULL
    now[0] += 1000
    assert not live.due()  # nothing changed
    assert not torrent_bandwidth.LiveLimit(None, clock=lambda: now[0]).due()


# Stands in for aria2c. Each download launch appends its arguments to ../launches; the first
# two then hang (writing the control file unless told not to), the third completes.
WORKER = r"""#!/bin/sh
case "$*" in *--bt-metadata-only=true*) cp "$META" "$HASH.torrent"; exit 0;; esac
[ -n "$NO_CONTROL" ] || : > payload/demo.mp4.aria2
echo "$*" >> launches
[ "$(wc -l < launches)" -ge "${FINISH_AT:-3}" ] && { printf testdata > payload/demo.mp4; rm -f payload/demo.mp4.aria2; exit 0; }
exec sleep 30
"""


@pytest.fixture
def download(tmp_path, monkeypatch):
    if os.name != "posix":
        pytest.skip("shell worker")
    root, digest, _info_bytes = _torrent(_info())
    (tmp_path / "meta").write_bytes(root)
    for name, body in (("launcher", '#!/bin/sh\nexec "$@"\n'), ("aria2c", WORKER)):
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o700)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("META", str(tmp_path / "meta"))
    monkeypatch.setenv("HASH", digest)
    monkeypatch.setattr(torrent_bandwidth, "RELAUNCH_MIN_S", 0)
    monkeypatch.setattr(acquisition, "START_RESERVE", 0)
    monkeypatch.setattr(acquisition, "FREE_RESERVE", 0)
    provider = acquisition.CommandProvider(("magnet",))
    provider.launcher = str(tmp_path / "launcher")
    provider.tools["magnet"] = str(tmp_path / "aria2c")
    provider.probe = "/trusted/ffprobe"
    monkeypatch.setattr(provider, "_isolation_verified", lambda kind: True)
    monkeypatch.setattr(acquisition.media_probe_runner, "_ffprobe_cancellable", lambda *a, **k:
                        SimpleNamespace(returncode=0, stdout='{"streams": [{"codec_type": "video"}]}'))
    source = acquisition.parse_link("magnet:?xt=urn:btih:" + digest)

    def run(playback):
        provider.playback_state = playback
        path = provider.acquire(source, work, lambda stage: None, lambda *a: None, lambda: False)
        assert path.read_bytes() == b"testdata"
        return [(dict(arg.split("=", 1) for arg in line.split() if "=" in arg))
                for line in (work / "launches").read_text().splitlines()]

    return run, work


def launched(work):
    log = work / "launches"
    return len(log.read_text().splitlines()) if log.exists() else 0


@pytest.mark.parametrize("control", [True, False], ids=["resumes", "no-control-file-yet"])
def test_download_restarts_at_the_new_limit_and_resumes(download, monkeypatch, control):
    run, work = download
    if not control:
        monkeypatch.setenv("NO_CONTROL", "1")

    def playback():  # healthy, then thin once the first worker runs, then recovered
        # Each change waits for the worker to have logged, so the order does not depend on load.
        return buffer(4 if launched(work) == 1 else 90)

    launches = run(playback)
    assert [a["--max-overall-download-limit"] for a in launches] == [FULL, THIN, FULL]
    again = "false" if control else "true"  # rehash only when there is nothing to resume from
    assert [a["--check-integrity"] for a in launches] == ["true", again, again]


def test_the_download_starts_at_the_limit_current_after_the_metadata_resolved(download, monkeypatch):
    run, work = download
    monkeypatch.setenv("FINISH_AT", "1")

    def resolved():
        return any(work.glob("*.torrent"))

    assert [a["--max-overall-download-limit"]
            for a in run(lambda: buffer(4 if resolved() else 90))] == [THIN]


def test_a_failing_playback_probe_never_fails_the_download(download, monkeypatch):
    run, work = download
    monkeypatch.setenv("FINISH_AT", "1")
    monkeypatch.setattr(torrent_bandwidth.LiveLimit, "due", lambda self: 1 / 0)
    assert len(run(lambda: buffer(90))) == 1


def test_download_without_playback_telemetry_is_never_restarted(download, monkeypatch):
    run, _work = download
    monkeypatch.setenv("FINISH_AT", "1")
    assert [a["--max-overall-download-limit"] for a in run(None)] == [FULL]
