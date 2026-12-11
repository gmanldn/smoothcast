import http.client
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

from src import latency_stats as L
from src import portal, portal_route_label as R, portal_routing


def test_known_routes_map_to_labels():
    assert R.classify("GET", "/api/status") == "status"
    assert R.classify("GET", "/") == "page"
    assert R.classify("POST", "/api/action") == "action"
    assert R.classify("PUT", "/api/uploads/abc123") == "upload"
    assert R.classify("HEAD", "/api/libraries/xyz") == "search"
    assert R.classify("GET", "/api/status?token=secret") == "status"


@pytest.mark.parametrize("path", ["/nope", "/api/../etc/passwd", "/api/status/../x", "http://[bad", "\x00", "/" + "a" * 5000, ""])
def test_unknown_and_hostile_paths_are_other(path):
    assert R.classify("GET", path) == "other"


def test_bad_types_and_methods_are_other():
    assert R.classify(None, "/api/status") == "other"
    assert R.classify("GET", None) == "other"
    assert R.classify("BREW", "/api/status") == "other"


def test_label_set_bounded_and_covers_every_route():
    assert len(R.LABELS) <= 8
    seen = {R.classify(r.method, r.path + ("x" if r.prefix else "")) for r in portal_routing.ROUTES}
    assert seen <= R.LABELS
    assert "other" not in seen  # every table handler is mapped
    for label in R.LABELS:
        assert L._NAME.match(R.PREFIX + label)


def test_private_text_never_in_metric_name():
    stats = L.Stats()
    R.record(stats, "portal.request", "GET", "/api/media/secret-file.mp4?token=abc&ip=10.0.0.5", 5)
    names = set(stats.snapshot()["metrics"])
    assert names == {"portal.request", "portal.request.media"}
    stats2 = L.Stats()
    for i in range(200):
        R.record(stats2, "portal.request", "GET", f"/x{i}/{i}", 1)
    assert set(stats2.snapshot()["metrics"]) == {"portal.request", "portal.request.other"}


def test_stream_is_not_labelled():
    stats = L.Stats()
    R.record(stats, "portal.stream", "GET", "/api/mesh/events", 5)
    assert set(stats.snapshot()["metrics"]) == {"portal.stream"}


def test_timed_request_records_labelled_series(monkeypatch):
    stats = L.Stats()
    monkeypatch.setattr(portal.latency_stats, "_SHARED", stats)

    class H(portal._Handler):
        def do_GET(self):  # noqa: N802
            self._send(200, {"ok": True})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for path in ("/api/status?q=secret", "/unknown/zzz"):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            c.request("GET", path)
            c.getresponse().read()
            c.close()
        time.sleep(0.3)
    finally:
        srv.shutdown()
        srv.server_close()
    m = stats.summary()
    assert m["portal.request"]["count"] == 2
    assert m["portal.request.status"]["count"] == 1
    assert m["portal.request.other"]["count"] == 1


def _known_metric_names():
    """Series other code records into the shared Stats, enumerated from source."""
    import re
    from pathlib import Path

    from src import startup_timeline

    src = Path(__file__).resolve().parents[1] / "src"
    text = "\n".join(p.read_text(encoding="utf-8") for p in src.glob("*.py"))
    steps = set(re.findall(r"\bplan\.run\(\s*\"([a-z0-9_]+)\"", text))
    names = {"app.startup", "app.shutdown", "cli.command", "portal.request", "portal.stream"}
    names |= {"startup." + p for p in startup_timeline.PHASES}
    names |= {"shutdown." + s for s in steps}
    assert steps, "shutdown step discovery found nothing"
    return names


def test_labels_fit_shared_metric_cap_with_known_series():
    known = _known_metric_names()
    labelled = {R.PREFIX + label for label in R.LABELS}
    assert not known & labelled
    assert len(known | labelled) <= L.MAX_METRICS
