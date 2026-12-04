"""Cover lookup for the web live pane (#3254): parsing, local-only lookup, the bridge and /api/cover."""
from __future__ import annotations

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
        assert post({"cover_id": token})[0] == 404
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
