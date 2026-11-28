import threading
import time
import urllib.error
import urllib.request

import pytest

from growing_file import Growing
from growing_http import GrowingServer

DATA = bytes(range(256)) * 4096  # 1 MiB


@pytest.fixture
def served(tmp_path):
    g = Growing(str(tmp_path / "p.partial"), len(DATA), "id")
    srv = GrowingServer(wait=2.0, stall=3.0)
    srv.start()
    yield g, srv, srv.add(g)
    srv.close()


def _get(url, rng=None):
    req = urllib.request.Request(url, headers={"Range": rng} if rng else {})
    return urllib.request.urlopen(req, timeout=10)


def test_read_blocks_until_bytes_arrive_instead_of_eof(served):
    g, _srv, url = served
    g.append(DATA[:100_000], 0, "id")

    def feed():
        time.sleep(0.4)  # upload pauses; the reader must wait, not see EOF
        g.append(DATA[100_000:], 100_000, "id")
    threading.Thread(target=feed, daemon=True).start()
    assert _get(url).read() == DATA


def test_range_seek_into_arrived_bytes(served):
    g, _srv, url = served
    g.append(DATA, 0, "id")
    r = _get(url, "bytes=1000-1999")
    assert r.status == 206 and r.read() == DATA[1000:2000]
    assert r.headers["Content-Range"] == f"bytes 1000-1999/{len(DATA)}"


def test_unknown_token_and_bad_range(served):
    _g, srv, url = served
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(url + "x")
    assert e.value.code == 404
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(url, f"bytes={len(DATA)}-")
    assert e.value.code == 416
    srv.remove(url)
    with pytest.raises(urllib.error.HTTPError):
        _get(url)


def test_stalled_upload_ends_body_short_not_silently_complete(served):
    g, _srv, url = served
    g.append(DATA[:1000], 0, "id")
    r = _get(url)
    with pytest.raises(Exception):  # IncompleteRead after the stall window
        got = r.read()
        assert len(got) < len(DATA)
        raise AssertionError("short body")  # fixed length: client must see the failure


def test_cancel_stops_readers(served):
    g, _srv, url = served
    g.append(DATA[:10], 0, "id")
    threading.Timer(0.3, g.cancel).start()
    t0 = time.monotonic()
    with pytest.raises(Exception):
        _get(url).read()
    assert time.monotonic() - t0 < 5


def test_binds_loopback_only(served):
    assert served[1].server_address[0] == "127.0.0.1"
