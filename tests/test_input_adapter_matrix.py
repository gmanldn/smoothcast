from input_adapter_matrix import (
    DISC, GAP, LIVE, SUPPORTED, UNKNOWN, classify_input, parity_counts,
)


def test_supported_http_and_hls_live():
    assert classify_input("https://x/a.mp4").status == SUPPORTED
    c = classify_input("https://x/a.m3u8")
    assert (c.status, c.semantics) == (SUPPORTED, LIVE)


def test_gaps_are_explicit_not_silent():
    for loc in ("rtsp://h/s", "udp://@239.0.0.1:1234", "dvd:///dev/sr0",
                "v4l2:///dev/video0", "smb://h/s/f.mkv", "list.m3u", "a.iso"):
        assert classify_input(loc).status == GAP, loc
    assert classify_input("dvd://").semantics == DISC


def test_unknown_and_empty_never_pass():
    assert classify_input("").status == UNKNOWN
    assert classify_input("weird://x").status == UNKNOWN


def test_parity_counts():
    c = parity_counts(["/a.mp4", "rtsp://h", "weird://x"])
    assert c == {"supported": 1, "gap": 1, "excluded": 0, "unknown": 1}
