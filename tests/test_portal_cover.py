"""Cover lookup for the web live pane (#3254): parsing, local-only lookup, the bridge and /api/cover."""
from __future__ import annotations

import json
import pathlib

import pytest

import portal_cover as pc
from test_portal import PortalRig

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16


@pytest.mark.parametrize("name,expected", [
    ("Heat.1995.1080p.BluRay.x264.mkv", ("Heat", 1995)),
    ("The Show S02E05 720p WEB-DL.mkv", ("The Show S02 E05", None)),
    ("Plain Name.mp4", ("Plain Name", None)),
    ("2001.A.Space.Odyssey.1968.mkv", ("2001 A Space Odyssey", 1968)),
])
def test_parse_title(name, expected):
    assert pc.parse_title(name) == expected


def test_find_art_prefers_sidecar_and_rejects_fakes_symlinks_and_oversize(tmp_path):
    movie = tmp_path / "Heat.1995.mkv"
    cover = pc.Cover(movie, "Heat", 1995, False, False)
    assert pc.find_art(cover) is None
    (tmp_path / "poster.jpg").write_bytes(b"not an image")
    assert pc.find_art(cover) is None  # sniffed, not trusted by extension
    (tmp_path / "folder.png").write_bytes(b"\xff" * 4)
    (tmp_path / "cover.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * (pc.MAX_ART_BYTES))
    assert pc.find_art(cover) is None  # oversize
    (tmp_path / "Heat.1995-poster.png").write_bytes(PNG)
    assert pc.find_art(cover) == pc.Art(PNG, "image/png")
    (tmp_path / "Heat.1995-poster.png").unlink()
    outside = tmp_path.parent / "secret.png"
    outside.write_bytes(PNG)
    (tmp_path / "poster.png").symlink_to(outside)
    assert pc.find_art(cover) is None  # never follows a link out of the folder


def test_embedded_art_only_for_audio_when_enabled(tmp_path):
    track = pc.Cover(tmp_path / "a.mp3", "a", None, True, True)
    assert pc.find_art(track, embedded=lambda _p: PNG) == pc.Art(PNG, "image/png")
    assert pc.find_art(track._replace(embedded=False), embedded=lambda _p: PNG) is None
    assert pc.find_art(track._replace(audio=False), embedded=lambda _p: PNG) is None
    assert pc.find_art(track, embedded=lambda _p: 1 / 0) is None  # a failing extractor is a miss


def test_bridge_is_lazy_generation_fenced_and_survives_resolver_errors(tmp_path):
    jobs = []
    bridge = pc.CoverBridge(jobs.append, resolve=lambda c: pc.Art(PNG, "image/png"))
    one = pc.Cover(tmp_path / "a.mkv", "a", None, False, False)
    token = bridge.publish(one)
    assert bridge.publish(one) == token and len(jobs) == 1  # same media: no second lookup
    assert bridge.request(token) is None  # still looking
    jobs.pop()()
    assert bridge.request(token) == pc.Art(PNG, "image/png")
    other = bridge.publish(one._replace(path=tmp_path / "b.mkv"))
    assert other != token and not bridge.current(token) and bridge.request(token) is None
    jobs.pop()()
    assert bridge.publish(None) is None and not bridge.current(other)
    broken = pc.CoverBridge(lambda work: work(), resolve=lambda _c: 1 / 0)
    assert broken.request(broken.publish(one)) is False  # a miss, not an error


def test_route_status_codes():
    rig = PortalRig()
    jobs = []
    bridge = rig.server.cover_bridge = pc.CoverBridge(jobs.append, resolve=lambda c: None)
    token = bridge.publish(pc.Cover(pathlib.Path("/m/a.mkv"), "a", None, False, False))
    try:
        cookie, csrf = _login(rig)

        def post(body):
            return rig.request("POST", "/api/cover", body, cookie=cookie, csrf=csrf,
                               origin=f"http://{rig.host}")
        assert post({"cover_id": token})[0] == 202
        jobs.pop()()
        status, body, _ = post({"cover_id": token})
        assert status == 404
        assert json.loads(body) == {"ok": False, "error": "No cover art"}
        assert post({"cover_id": "f" * 32})[0] == 409
        assert post({"cover_id": "short"})[0] == 400
        assert post({"cover_id": token, "path": "/etc/passwd"})[0] == 400
    finally:
        rig.server.shutdown()
        rig.server.server_close()


def _login(rig):
    from test_portal import login

    _status, data, cookie = login(rig)
    return cookie, data["csrf"]


def test_video_poster_fallback_is_lazy_and_sidecar_wins(tmp_path, monkeypatch):
    import screenshot
    calls = []
    jpeg = b"\xff\xd8\xff" + b"sample" + b"\xff\xd9"
    monkeypatch.setattr(screenshot, "poster_frame", lambda path: calls.append(path) or jpeg)
    cover = pc.Cover(tmp_path / "film.mp4", "Film", None, False, False)
    jobs = []
    bridge = pc.CoverBridge(jobs.append)
    token = bridge.publish(cover)
    assert not calls
    jobs.pop()()
    assert bridge.request(token) == pc.Art(jpeg, "image/jpeg")
    assert calls == [cover.path]
    assert bridge.publish(cover) == token and not jobs
    (tmp_path / "poster.png").write_bytes(PNG)
    assert pc.find_art(cover) == pc.Art(PNG, "image/png")
    assert calls == [cover.path]


def test_video_poster_filters_black_frames_and_bounds_decode(tmp_path, monkeypatch):
    import screenshot
    import subprocess
    path = tmp_path / "film.mp4"
    path.write_bytes(b"fixture")
    calls = []
    jpeg = b"\xff\xd8\xff" + b"fixture" + b"\xff\xd9"
    monkeypatch.setattr(screenshot.media_tools, "resolve_media_tool", lambda _: "ffmpeg")
    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout=jpeg)
    monkeypatch.setattr(screenshot.subprocess, "run", run)
    assert screenshot.poster_frame(path) == jpeg
    cmd, kwargs = calls[0]
    assert "blackframe=amount=0:threshold=32" in cmd[cmd.index("-vf") + 1]
    assert "value=85:function=less" in cmd[cmd.index("-vf") + 1]
    assert cmd[cmd.index("-map") + 1] == "0:V:0"
    assert cmd[cmd.index("-t") + 1] == "30" and kwargs["timeout"] <= 6
    assert cmd[cmd.index("-protocol_whitelist") + 1] == "file,pipe"
    monkeypatch.setattr(screenshot.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=b""))
    with pytest.raises(screenshot.CaptureError, match="No non-black frame"):
        screenshot.poster_frame(path)


def test_real_ffmpeg_nonblack_opening_fixture(tmp_path, monkeypatch):
    import shutil
    import subprocess
    import screenshot
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is not installed")
    monkeypatch.setattr(screenshot.media_tools, "resolve_media_tool", lambda _: ffmpeg)
    film = tmp_path / "opening.mkv"
    black = tmp_path / "black.mkv"
    common = [ffmpeg, "-hide_banner", "-loglevel", "error"]
    subprocess.run(common + [
        "-f", "lavfi", "-i", "color=black:s=160x90:r=10:d=2",
        "-f", "lavfi", "-i", "color=red:s=160x90:r=10:d=3",
        "-filter_complex", "[0:v]drawbox=x=0:y=43:w=iw:h=4:color=white:t=fill[line];[line][1:v]concat=n=2:v=1:a=0",
        "-c:v", "ffv1", str(film),
    ], check=True, timeout=10, capture_output=True)
    subprocess.run(common + [
        "-f", "lavfi", "-i", "color=black:s=160x90:r=10:d=2",
        "-c:v", "ffv1", str(black),
    ], check=True, timeout=10, capture_output=True)
    jpeg = screenshot.poster_frame(film)
    rgb = subprocess.run(common + [
        "-f", "image2pipe", "-i", "pipe:0", "-vf", "scale=1:1",
        "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
    ], input=jpeg, check=True, timeout=10, capture_output=True).stdout
    assert len(rgb) == 3 and rgb[0] > 200 and rgb[1] < 20 and rgb[2] < 20
    with pytest.raises(screenshot.CaptureError):
        screenshot.poster_frame(black)


@pytest.mark.parametrize("recover", [True, False])
def test_local_cover_admission_retries_are_bounded(tmp_path, monkeypatch, recover):
    now, calls, jobs = [0.0], [], []
    monkeypatch.setattr(pc.time, "monotonic", lambda: now[0])

    def start(work):
        calls.append(now[0])
        if not recover or len(calls) == 1:
            raise RuntimeError("temporary scheduler saturation")
        jobs.append(work)

    bridge = pc.CoverBridge(start, resolve=lambda _: pc.Art(PNG, "image/png"))
    cover = pc.Cover(tmp_path / "movie.mkv", "Movie", 2020, False, False)
    first = bridge.publish(cover)
    assert bridge.request(first) is False
    now[0] = 1.99
    assert bridge.publish(cover) == first and calls == [0.0]
    now[0] = 2.0
    second = bridge.publish(cover)
    assert second != first and not bridge.current(first)
    if recover:
        assert bridge.request(second) is None
        assert bridge.publish(cover) == second and len(jobs) == 1
        jobs.pop()()
        assert bridge.request(second) == pc.Art(PNG, "image/png")
        now[0] = 100.0
        assert bridge.publish(cover) == second and calls == [0.0, 2.0]
    else:
        now[0] = 4.0
        third = bridge.publish(cover)
        assert third != second and bridge.request(third) is False
        now[0] = 100.0
        assert bridge.publish(cover) == third and calls == [0.0, 2.0, 4.0]
        other = bridge.publish(cover._replace(path=tmp_path / "other.mkv"))
        assert other != third and not bridge.current(third)
        now[0] = 102.0
        assert bridge.publish(cover._replace(path=tmp_path / "other.mkv")) != other
        assert calls == [0.0, 2.0, 4.0, 100.0, 102.0]


def test_genuine_local_cover_miss_does_not_trigger_admission_retry(tmp_path, monkeypatch):
    now, jobs = [0.0], []
    monkeypatch.setattr(pc.time, "monotonic", lambda: now[0])
    bridge = pc.CoverBridge(jobs.append, resolve=lambda _: None)
    cover = pc.Cover(tmp_path / "movie.mkv", "Movie", 2020, False, False)
    token = bridge.publish(cover)
    jobs.pop()()
    assert bridge.request(token) is False
    now[0] = 100.0
    assert bridge.publish(cover) == token and not jobs
