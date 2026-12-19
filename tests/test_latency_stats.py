import json

from src import latency_stats as L


def test_buckets_and_percentiles_never_underreport():
    s = L.Stats()
    for ms in [0.5, 3, 3, 40, 40, 40, 40, 900, 900, 20000]:
        assert s.record("portal.request", ms)
    assert s.percentile("portal.request", 50) == 50.0
    assert s.percentile("portal.request", 95) == 30000.0
    assert s.percentile("missing", 50) is None
    assert s.summary()["portal.request"] == {"count": 10, "p50": 50.0, "p95": 30000.0, "p99": 30000.0}


def test_over_range_sample_is_infinite_not_dropped():
    s = L.Stats()
    s.record("startup", 99999)
    assert s.percentile("startup", 99) == float("inf")


def test_summary_reports_an_overflow_percentile_as_json_safe_above_ms():
    # An overflow percentile is inf, and json.dumps writes that as the invalid
    # token Infinity, which a browser JSON.parse rejects. The diagnose bundle
    # carries this summary, so name the bound instead of lying about the value.
    s = L.Stats()
    s.record("startup", 99999)
    summary = s.summary()["startup"]
    assert summary["p99"] == {"above_ms": L.BOUNDS_MS[-1]}
    text = json.dumps(summary)
    assert "Infinity" not in text and json.loads(text) == summary


def test_bad_names_and_values_are_refused_and_metrics_bounded():
    s = L.Stats()
    for bad in [("", 1), ("Bad Name", 1), ("a" * 60, 1), ("ok", -1), ("ok", float("nan")), ("ok", True), ("ok", "5"), (None, 1)]:
        assert not s.record(*bad)
    for i in range(L.MAX_METRICS):
        assert s.record(f"m{i}", 1)
    assert not s.record("one_too_many", 1) and len(s.snapshot()["metrics"]) == L.MAX_METRICS


def test_timer_uses_injected_clock():
    t = iter([10.0, 10.25])
    s = L.Stats(clock=lambda: next(t))
    with s.timer("shutdown"):
        pass
    assert s.percentile("shutdown", 50) == 250.0


def test_snapshot_round_trips_through_json_and_merges():
    a = L.Stats()
    a.record("startup", 100)
    b = L.Stats()
    b.record("startup", 100)
    b.restore(json.loads(json.dumps(a.snapshot())))
    assert b.summary()["startup"]["count"] == 2


def test_restore_ignores_foreign_or_corrupt_data():
    s = L.Stats()
    s.restore({"bounds_ms": [1], "metrics": {"x": [1, 2]}})
    s.restore({"bounds_ms": list(L.BOUNDS_MS), "metrics": {"x": [1, 2], "y": ["a"] * 15, "Bad": [0] * 15}})
    s.restore("junk")
    assert s.snapshot()["metrics"] == {}


def test_correlation_ids():
    cid = L.new_correlation_id()
    assert L.valid_correlation_id(cid) and len(cid) == 12
    assert L.new_correlation_id(lambda: "abcdef012345") == "abcdef012345"
    assert not any(L.valid_correlation_id(x) for x in ("", "ABCDEF012345", "short", None, "abcdef01234g"))


def test_save_then_load_round_trips_and_bad_files_give_empty(tmp_path):
    s = L.Stats()
    s.record("portal.request", 12)
    assert L.save(s, tmp_path) is True
    assert L.load(tmp_path).summary()["portal.request"]["count"] == 1
    (tmp_path / L.FILE_NAME).write_text("{not json")
    assert L.load(tmp_path).summary() == {}
    assert L.load(tmp_path / "missing").summary() == {}
    assert L.save(s, tmp_path / "missing") is False


def test_shared_is_one_instance():
    assert L.shared() is L.shared()


def test_record_shutdown_accumulates_across_runs(tmp_path):
    report = {"total_ms": 120.0, "steps": [{"name": "portal", "ms": 40.0}, {"name": "Bad Name!", "ms": 5}, "junk"]}
    assert L.record_shutdown(report, tmp_path)
    assert L.record_shutdown(report, tmp_path)
    summary = L.load(tmp_path).summary()
    assert summary["app.shutdown"]["count"] == 2 and summary["shutdown.portal"]["count"] == 2
    assert not any("bad" in name for name in summary)


def test_record_shutdown_reports_unwritable_directory(tmp_path):
    assert L.record_shutdown({"total_ms": 1.0}, tmp_path / "missing") is False


def test_record_shutdown_folds_in_shared_samples(tmp_path):
    shared = L.shared()
    before = sum(shared.snapshot()["metrics"].get("portal.request", [0]))
    shared.record("portal.request", 7)
    assert L.record_shutdown({"total_ms": 5, "steps": []}, tmp_path)
    saved = L.load(tmp_path).snapshot()["metrics"]["portal.request"]
    assert sum(saved) >= before + 1


def test_portal_request_latency_excludes_keepalive_idle_gap(monkeypatch):
    import http.client
    import threading
    import time
    from http.server import ThreadingHTTPServer

    from src import portal

    stats = L.Stats()
    monkeypatch.setattr(portal.latency_stats, "_SHARED", stats)

    class H(portal._Handler):
        def do_GET(self):  # noqa: N802
            self._send(200, {"ok": True})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        for _ in range(2):
            c.request("GET", "/x")
            c.getresponse().read()
            time.sleep(0.4)
        c.close()
        time.sleep(0.2)
    finally:
        srv.shutdown()
        srv.server_close()
    assert stats.summary()["portal.request"]["count"] == 2
    assert stats.percentile("portal.request", 99) < 250.0


def test_mesh_sse_is_recorded_as_portal_stream_not_request(monkeypatch):
    import http.client
    import threading
    import time
    from http.server import ThreadingHTTPServer

    from src import portal, portal_mesh_http

    stats = L.Stats()
    monkeypatch.setattr(portal.latency_stats, "_SHARED", stats)

    class Stream:
        closed = False
        key = "k"

        def poll(self):
            self.closed = True  # one frame, then the stream ends
            return [b"data: {}\n\n"]

        def wait(self, _timeout):
            return True

        def close(self):
            self.closed = True

    class H(portal._Handler):
        def do_GET(self):  # noqa: N802
            self.server.session_key_active = lambda _key: True
            portal_mesh_http._serve(self, Stream())

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        c.request("GET", "/x")
        resp = c.getresponse()
        resp.read()
        c.close()
        deadline = time.monotonic() + 3
        while not stats.summary().get("portal.stream") and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        srv.shutdown()
        srv.server_close()
    summary = stats.summary()
    assert summary.get("portal.stream", {}).get("count") == 1
    assert not summary.get("portal.request")
