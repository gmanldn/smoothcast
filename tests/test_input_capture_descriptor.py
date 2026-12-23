from src.input_capture_descriptor import describe_capture_input as d


def test_requires_consent():
    r = d("v4l2:///dev/video0", platform="linux")
    assert not r.ok and "consent" in r.reason


def test_v4l2_ok_live_nonseekable():
    r = d("v4l2:///dev/video0", platform="linux", consent=True)
    assert r.ok and r.descriptor.device == "/dev/video0"
    assert r.descriptor.live and not r.descriptor.seekable


def test_platform_gating():
    assert not d("dshow://Cam", platform="linux", consent=True).ok
    assert d("dshow://Cam", platform="win32", consent=True).ok
    assert not d("v4l2:///dev/video0", platform="darwin", consent=True).ok


def test_screen_rules():
    assert d("screen://", platform="darwin", consent=True).descriptor.kind == "screen"
    assert not d("screen://0", platform="linux", consent=True).ok


def test_rejects_bad_input():
    assert not d("v4l2:///etc/passwd", platform="linux", consent=True).ok
    assert not d("v4l2:///dev/video0?x=1", platform="linux", consent=True).ok
    assert not d("http://x/", platform="linux", consent=True).ok
    assert not d("", platform="linux", consent=True).ok
    assert not d("dshow://", platform="win32", consent=True).ok
