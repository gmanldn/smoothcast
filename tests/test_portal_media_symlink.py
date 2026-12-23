"""Shared media is never served through a link, even where O_NOFOLLOW does not exist (Windows)."""
import os

import pytest

import portal_media


def _link(tmp_path):
    secret = tmp_path / "secret.mp4"
    secret.write_bytes(b"private")
    link = tmp_path / "link.mp4"
    try:
        link.symlink_to(secret)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this host")
    return secret, link


def test_regular_file_opens_and_symlink_is_refused(tmp_path):
    secret, link = _link(tmp_path)
    handle, size = portal_media.open_regular(secret)
    handle.close()
    assert size == 7
    with pytest.raises(portal_media.MediaError) as refused:
        portal_media.open_regular(link)
    assert refused.value.status == 404


def test_symlink_is_refused_when_the_platform_has_no_nofollow_flag(tmp_path, monkeypatch):
    _secret, link = _link(tmp_path)
    monkeypatch.delattr(portal_media.os, "O_NOFOLLOW", raising=False)
    assert not hasattr(os, "O_NOFOLLOW")
    with pytest.raises(portal_media.MediaError) as refused:
        portal_media.open_regular(link)
    assert refused.value.status == 404


def test_regular_file_preserves_every_byte_and_binary_seek(tmp_path):
    """Windows CRT text mode must not translate CRLF or stop at byte 0x1a."""
    data = bytes(range(256)) * 8
    path = tmp_path / "binary.mp4"
    path.write_bytes(data)
    handle, size = portal_media.open_regular(path)
    with handle:
        assert size == len(data)
        assert handle.read() == data
        handle.seek(10)
        assert handle.read(32) == data[10:42]


def test_regular_file_requests_binary_descriptor_flag(tmp_path, monkeypatch):
    path = tmp_path / "media.mp4"
    path.write_bytes(b"\r\n\x1a")
    actual_open = os.open
    binary = getattr(os, "O_BINARY", 1 << 28)
    seen = []

    def capture(name, flags, *args, **kwargs):
        seen.append(flags)
        # Strip only the synthetic flag on platforms without O_BINARY.
        return actual_open(name, flags if native else flags & ~binary, *args, **kwargs)

    native = hasattr(os, "O_BINARY")
    monkeypatch.setattr(os, "O_BINARY", binary, raising=False)
    monkeypatch.setattr(os, "open", capture)
    handle, _ = portal_media.open_regular(path)
    with handle:
        assert handle.read() == b"\r\n\x1a"
    assert seen and seen[0] & binary
