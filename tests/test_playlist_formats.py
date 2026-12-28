"""Playlists written by other players load: file:// entries, backslashes, legacy text, PLS, XSPF."""
from __future__ import annotations

import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import exporters
import playlist_control
import portal_host_folders


@pytest.fixture
def tree(tmp_path):
    names = ["Music/Album/a b.mp3", "Music/Café #1.mp3", "Music/Привет.flac", "Films/100% Wolf.mkv"]
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    return tmp_path.resolve(), [str(tmp_path.resolve() / name) for name in names]


def _load(folder: Path, name: str, data: bytes | str):
    path = folder / name
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return playlist_control.load_playlist(path)


def test_vlc_file_urls_are_local_paths(tree):
    # Reproducer: every entry of a VLC-saved M3U was skipped as "a URL".
    folder, files = tree
    body = "#EXTM3U\n" + "".join(f"#EXTINF:1,x\n{Path(item).as_uri()}\n" for item in files)
    assert _load(folder, "vlc.m3u", body) == (files, 0)
    assert "%20" in body and "%23" in body and "%25" in body  # really percent-encoded


def test_file_url_host_must_be_local_and_other_schemes_are_skipped(tree):
    folder, files = tree
    local = Path(files[0]).as_uri()
    body = "\n".join([local.replace("file:///", "file://localhost/"), local.replace("file:///", "FILE:///"),
                      local.replace("file:///", "file://fileserver/"), "http://example.com/a.mp3",
                      "smb://nas/share/a.mp3", "rtsp://camera/stream"]) + "\n"
    assert _load(folder, "mixed.m3u", body) == ([files[0]], 4)


@pytest.mark.skipif(os.sep != "/", reason="backslash is the native separator on Windows")
def test_windows_relative_paths_load_on_other_systems(tree):
    folder, files = tree
    drive = folder / "C:" / "Users" / "me"  # an absolute Windows path is never made relative
    drive.mkdir(parents=True)
    (drive / "x.mp3").write_bytes(b"x")
    body = "#EXTM3U\r\nMusic\\Album\\a b.mp3\r\n.\\Music\\Café #1.mp3\r\nC:\\Users\\me\\x.mp3\r\nMusic\\missing.mp3\r\n"
    assert _load(folder, "win.m3u8", body) == (files[:2], 2)


@pytest.mark.skipif(os.sep != "/", reason="a backslash cannot be in a Windows file name")
def test_a_real_file_with_a_backslash_in_its_name_wins_over_the_guess(tree):
    folder, _files = tree
    odd = folder / "Music\\Album\\a b.mp3"
    odd.write_bytes(b"x")
    assert _load(folder, "odd.m3u", "Music\\Album\\a b.mp3\n") == ([str(odd)], 0)


@pytest.mark.parametrize("codec,index", [("cp1252", 1), ("cp1251", 2), ("utf-16", 2), ("utf-8-sig", 1)])
def test_legacy_and_wide_text_playlists_are_decoded(tree, codec, index):
    # Reproducer: a Windows-1252 .m3u failed with "'utf-8' codec can't decode byte 0xe9".
    folder, files = tree
    relative = os.path.relpath(files[index], folder)
    body = f"#EXTM3U\n#EXTINF:1,{Path(relative).stem}\n{relative}\n"
    assert _load(folder, "legacy.m3u", body.encode(codec)) == ([files[index]], 0)


def test_pls_entries_load_in_order_by_suffix_or_header(tree):
    folder, files = tree
    body = ("[playlist]\r\nNumberOfEntries=3\r\nFile1=Music/Album/a b.mp3\r\nTitle1=A = B\r\nLength1=-1\r\n"
            f"file2 = {Path(files[3]).as_uri()}\r\nFile3=http://radio.example/stream\r\nVersion=2\r\n")
    assert _load(folder, "radio.pls", body) == ([files[0], files[3]], 1)
    assert _load(folder, "renamed.m3u", body) == ([files[0], files[3]], 1)


def test_xspf_locations_load_and_are_unescaped(tree):
    folder, files = tree
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n<playlist version="1" xmlns="http://xspf.org/ns/0/">'
            "<trackList>"
            f"<track><location>{Path(files[0]).as_uri()}</location><title>one</title></track>"
            "<track><location>Music/Caf%C3%A9%20%231.mp3</location></track>"
            "<track><LOCATION >Films/100%25%20Wolf.mkv</LOCATION ></track>"
            "<track><location>https://example.com/a&amp;b.mp3</location></track>"
            "<track><location></location></track>"
            "</trackList></playlist>")
    assert _load(folder, "vlc.xspf", body) == ([files[0], files[1], files[3]], 1)
    assert _load(folder, "renamed.m3u", body) == ([files[0], files[1], files[3]], 1)


def test_the_exported_queue_xspf_loads_back_in_order(tree):
    folder, files = tree
    order = [files[2], files[0], files[3], files[1]]
    assert _load(folder, "queue.xspf", exporters.xspf_text(order)) == (order, 0)


def test_xspf_entity_bomb_is_inert_text(tree):
    folder, files = tree
    bomb = ('<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "' + "ha" * 1000 + '">'
            + "".join(f'<!ENTITY {chr(98 + n)} "{("&" + chr(97 + n) + ";") * 30}">' for n in range(8))
            + f"]><playlist><trackList><track><location>&i;</location></track>"
            f"<track><location>{Path(files[0]).as_uri()}</location></track></trackList></playlist>")
    assert _load(folder, "bomb.xspf", bomb) == ([files[0]], 1)


def test_established_m3u_rules_still_hold(tree, monkeypatch):
    folder, files = tree
    body = "#EXTM3U\n# note\n\nMusic/Album/a b.mp3\n  Music/Album/a b.mp3\t\nMusic/missing.mp3\n<not xml>.mp3\n"
    assert _load(folder, "plain.m3u8", body) == ([files[0]], 2)
    monkeypatch.setattr(playlist_control, "MAX_ENTRIES", 1)
    assert _load(folder, "capped.m3u", "Music/Album/a b.mp3\nMusic/Café #1.mp3\n") == ([files[0]], 1)
    big = folder / "big.m3u"
    big.write_bytes(b"#" * (4 * 1024 * 1024 + 1))
    with pytest.raises(playlist_control.PlaylistError, match="too large"):
        playlist_control.load_playlist(big)
    with pytest.raises(playlist_control.PlaylistError, match="Cannot read"):
        playlist_control.load_playlist(folder / "absent.m3u")


def test_importing_a_playlist_does_not_load_the_http_stack():
    import subprocess
    code = ("import sys; sys.path.insert(0, 'src'); import playlist_control; "
            "print('urllib.request' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                         capture_output=True, text=True, timeout=60, check=True).stdout.strip()
    assert out == "False"


def test_the_host_picker_accepts_the_new_formats(tree, monkeypatch):
    folder, _files = tree
    monkeypatch.setattr(portal_host_folders, "roots", lambda: [folder])
    for name in ("a.pls", "b.XSPF", "c.m3u"):
        (folder / name).write_text("x")
        assert portal_host_folders.resolve_playlist_file(str(folder / name)) == folder / name
    (folder / "d.txt").write_text("x")
    with pytest.raises(portal_host_folders.FolderError, match=r"\.pls or \.xspf"):
        portal_host_folders.resolve_playlist_file(str(folder / "d.txt"))
