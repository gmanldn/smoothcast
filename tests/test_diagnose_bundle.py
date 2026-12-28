import json
import os

import attempt_log
import diagnose_bundle as db


def test_bundle_contains_versions_and_attempts_without_paths_or_tokens(tmp_path):
    a = attempt_log.begin(tmp_path, argv=["ffmpeg", "-i", "/home/alice/Films/x.mkv"], plan_reason="software")
    a.write("ffmpeg.log", "failed reading /home/alice/Films/x.mkv token=SECRET1")
    a.finish("failed", "exit 1")
    out = db.write_bundle(tmp_path, tmp_path / "out" / "diag.json", app_version="2.3.0",
                          capabilities={"hw": "vaapi at /dev/dri/renderD129 pin=123456"})
    text = out.read_text()
    data = json.loads(text)
    assert data["app_version"] == "2.3.0" and len(data["attempts"]) == 1
    for secret in ("alice", "SECRET1", "123456"):
        assert secret not in text


def test_empty_root_still_writes_a_valid_bundle(tmp_path):
    out = db.write_bundle(tmp_path / "none", tmp_path / "d.json")
    assert json.loads(out.read_text())["attempts"] == {}


def test_latency_summary_and_buckets_are_included_when_supplied(tmp_path):
    import latency_stats
    stats = latency_stats.Stats()
    for ms in (3, 40, 900):
        stats.record("portal.request", ms)
    data = json.loads(db.write_bundle(tmp_path, tmp_path / "d.json", latency=stats).read_text())
    assert data["latency"]["summary"]["portal.request"]["count"] == 3
    assert data["latency"]["bounds_ms"] == list(latency_stats.BOUNDS_MS)


def test_latency_defaults_to_empty(tmp_path):
    assert json.loads(db.write_bundle(tmp_path, tmp_path / "d.json").read_text())["latency"] == {}


def test_write_default_names_file_and_redacts(tmp_path):
    root = tmp_path / "cache"
    a = attempt_log.begin(root, argv=["ffmpeg", "-i", "/home/sam/secret.mkv"], plan_reason="x", correlation_id="c1")
    a.write("stderr.txt", "open /home/sam/secret.mkv")
    out = db.write_default(root, tmp_path / "home", now=123)
    assert out.name == "smoothcast-diagnostics-123.json"
    assert "secret.mkv" not in out.read_text()


def test_activity_history_is_included_and_redacted(tmp_path):
    out = db.write_bundle(tmp_path, tmp_path / "d.json", activity=[
        {"event_type": "cast_start", "details": {"note": "/home/alice/secret.mkv"}}])
    data = json.loads(out.read_text())
    assert data["activity"][0]["event_type"] == "cast_start"
    assert "alice" not in out.read_text()


def test_activity_defaults_to_empty(tmp_path):
    assert json.loads(db.write_bundle(tmp_path, tmp_path / "d.json").read_text())["activity"] == []


def test_activity_summary_is_included_and_defaults_to_empty(tmp_path):
    default = json.loads(db.write_bundle(tmp_path, tmp_path / "d.json").read_text())
    assert default["activity_summary"] == {"total": 0, "by_type": {}}
    supplied = json.loads(db.write_bundle(
        tmp_path, tmp_path / "e.json",
        activity_summary={"total": 3, "by_type": {"cast_start": 3}}).read_text())
    assert supplied["activity_summary"] == {"total": 3, "by_type": {"cast_start": 3}}


def test_write_bundle_is_atomic_owner_only_and_leaves_no_temp(tmp_path):
    dest = tmp_path / "out" / "diag.json"
    dest.parent.mkdir()
    dest.write_text("old")
    db.write_bundle(tmp_path, dest)
    assert json.loads(dest.read_text())["attempts"] == {}
    if os.name != "nt":  # Windows has no POSIX mode bits; the per-user profile ACL is the boundary
        assert dest.stat().st_mode & 0o077 == 0
    assert [p.name for p in dest.parent.iterdir()] == ["diag.json"]


def test_write_bundle_failure_keeps_old_file_and_leaves_no_temp(tmp_path, monkeypatch):
    dest = tmp_path / "diag.json"
    dest.write_text("old")
    monkeypatch.setattr(db.store, "_replace", lambda *a: (_ for _ in ()).throw(OSError("boom")))
    try:
        db.write_bundle(tmp_path, dest)
    except OSError:
        pass
    assert dest.read_text() == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["diag.json"]


def test_activity_summary_values_are_redacted(tmp_path):
    out = db.write_bundle(tmp_path, tmp_path / "d.json", activity_summary={
        "total": 1, "by_type": {"cast_start": 1},
        "last_error": "open /home/alice/secret.mkv token=SECRET1"})
    text = out.read_text()
    assert json.loads(text)["activity_summary"]["total"] == 1
    for secret in ("alice", "SECRET1"):
        assert secret not in text


def test_bundle_and_activity_exclude_cookies_urls_and_media_urls(tmp_path):
    """#5145: synthetic cookie, URL and watch-history strings never reach the saved bundle."""
    a = attempt_log.begin(tmp_path, argv=["ffmpeg", "-i", "http://192.168.1.5:8080/media/Private%20Film.mkv?x=1"],
                          plan_reason="software")
    a.write("stderr.txt", "Cookie: sid=COOKIESECRET1; Set-Cookie: a=COOKIESECRET2\n"
                          "GET https://cdn.example.com/watch/SECRETTITLE.m3u8 failed")
    a.finish("failed", "exit 1")
    out = db.write_bundle(tmp_path, tmp_path / "d.json", activity=[
        {"event_type": "cast_start", "details": {"url": "http://nas.local/Shows/SECRETTITLE/s01e01.mkv",
                                                 "cookie": "Cookie: sid=COOKIESECRET3"}}])
    text = out.read_text()
    for secret in ("COOKIESECRET1", "COOKIESECRET2", "COOKIESECRET3", "Private", "SECRETTITLE", "192.168.1.5", "nas.local"):
        assert secret not in text


def test_preview_text_matches_the_same_redaction(tmp_path):
    import diagnostics_preview
    a = attempt_log.begin(tmp_path, argv=["ffmpeg"], plan_reason="x")
    a.write("stderr.txt", "fetch http://host.local/Private%20Film.mkv cookie=COOKIESECRET9")
    a.finish("failed", "exit 1")
    text = diagnostics_preview.preview_default(tmp_path)["text"]
    assert "Private" not in text and "COOKIESECRET9" not in text and "host.local" not in text


def test_failing_activity_store_does_not_break_the_bundle(tmp_path, monkeypatch):
    import install_store
    def boom(*a, **k): raise RuntimeError("store down /home/u/x")
    monkeypatch.setattr(install_store, "recent_activity", boom)
    out = db.write_default(tmp_path, tmp_path / "home", now=5)
    assert json.loads(out.read_text())["activity"] == []


def test_recent_control_commands_ride_along_redacted_and_bounded(tmp_path):
    import command_trace
    with command_trace.scope("portal", "seek", command_id="/home/alice/x.mkv",
                             client_id="guest token=SECRET1") as record:
        command_trace.stage("receiver_failed", code=502)
    out = db.write_bundle(tmp_path, tmp_path / "d.json")
    rows = json.loads(out.read_text())["command_traces"]
    assert len(rows) <= command_trace.MAX_EXPORT
    row = next(r for r in rows if r["id"] == record.id)
    assert (row["source"], row["action"], row["outcome"]) == ("portal", "seek", "failed")
    assert row["started_at"] > 0 and row["stages"][-1]["stage"] == "completed"
    assert "alice" not in out.read_text() and "SECRET1" not in out.read_text()


def test_unavailable_command_ring_never_blocks_the_bundle(tmp_path, monkeypatch):
    import command_trace

    def broken():
        raise RuntimeError("ring unavailable")

    monkeypatch.setattr(command_trace, "recent", broken)
    assert json.loads(db.write_bundle(tmp_path, tmp_path / "d.json").read_text())["command_traces"] == []
