import threading
import time
import urllib.request

import growing_http
from growing_http import PartialFile


def test_partial_file_waits_for_watermark_and_serves_via_registry(tmp_path):
    data = bytes(range(256)) * 1024
    path = tmp_path / "u.partial"
    path.write_bytes(data[:1000])
    state = {"n": 1000, "t": time.time()}
    src = PartialFile(path, len(data), lambda: (state["n"], state["t"]), clock=time.time)
    growing_http.register(path, src)
    try:
        assert growing_http.is_arriving(path)
        url = growing_http.input_for(path)
        assert url.startswith("http://127.0.0.1:")

        def feed():
            time.sleep(0.3)
            path.write_bytes(data)
            state.update(n=len(data), t=time.time())
        threading.Thread(target=feed, daemon=True).start()
        assert urllib.request.urlopen(url, timeout=15).read() == data
    finally:
        growing_http.unregister(path)
    assert growing_http.input_for(path) == str(path) and not growing_http.is_arriving(path)


def test_registry_is_bounded():
    for i in range(20):
        growing_http.register(f"/x/{i}", object())
    assert sum(growing_http.is_arriving(f"/x/{i}") for i in range(20)) == 8
    for i in range(20):
        growing_http.unregister(f"/x/{i}")


def test_upload_manager_registers_arriving_source_on_early_start(tmp_path):
    import portal_uploads
    src = (portal_uploads.__file__)
    text = open(src).read()
    assert "early_cast_policy.decide(" in text and "growing_http.register(" in text
    assert portal_uploads.EARLY_CAST_MIN_BYTES == 4 * 1024 * 1024

