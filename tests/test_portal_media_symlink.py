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
