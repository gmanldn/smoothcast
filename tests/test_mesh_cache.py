"""Persistent mesh metadata cache (#401)."""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import sys
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import mesh_cache as mc
import mesh_model as mm
import mesh_state as st

ME = "1" * 32
NOW = 1_800_000_000.0


class Wall:
    def __init__(self):
        self.t = NOW

    def __call__(self):
        return self.t


def rec(node, name="Peer", targets=(), **kw):
    return mm.NodeRecord(node_id=node * 32, boot_id="c" * 32, name=name, version="1.2.0",
                         capabilities=("room",), targets=tuple(targets), **kw)


def view(*records):
    return st.MeshView(1, ME, (rec("1"),) + tuple(records))


def tgt(i, state="ready", name=None):
    return mm.TargetObservation(f"tv-{i:04d}", "cast", name or f"TV {i}", state=state,
                                model="Chromecast", formats=("video/mp4",))


@pytest.fixture
def cache(tmp_path):
    wall = Wall()
    c = mc.MeshCache(tmp_path / "mesh" / "cache.sqlite", wall=wall).open()
    c.wall = wall
    yield c
    c.close()


def test_peers_and_targets_round_trip_as_cached(cache):
    cache.record_view(view(rec("a", "Study PC", targets=[tgt(1)]), rec("b", "Laptop")))
    loaded = cache.load()
    assert [p.name for p in loaded.peers] == ["Laptop", "Study PC"] or {p.name for p in loaded.peers} == {"Study PC", "Laptop"}
    assert all(p.cached for p in loaded.peers) and ME not in {p.node_id for p in loaded.peers}
    (target,) = loaded.targets
    assert target.name == "TV 1" and target.formats == ("video/mp4",) and target.cached
    assert target.reliability is None                     # too few samples yet


def test_warm_start_after_reopen_and_placeholder_records(tmp_path):
    path = tmp_path / "c.sqlite"
    first = mc.MeshCache(path).open()
    first.record_view(view(rec("a", "Study PC")))
    first.set_last_primary("a" * 32)
    first.close()
    second = mc.MeshCache(path).open()
    loaded = second.load()
    assert loaded.last_primary == "a" * 32
    placeholders = mc.cached_records(loaded, live_ids={"b" * 32})
    assert [r.name for r in placeholders] == ["Study PC"]
    assert mc.cached_records(loaded, live_ids={"a" * 32}) == []
    second.set_last_primary("short")                        # ignored
    assert second.load().last_primary == "a" * 32
    second.close()


def test_reliability_and_edge_history_accumulate(cache):
    for _ in range(4):
        cache.record_view(view(rec("a", targets=[tgt(1, "ready")])))
    cache.record_view(view(rec("a", targets=[tgt(1, "unreachable")])))
    assert cache.reliability("tv-0001") == pytest.approx(0.8)
    ratio, rtt = cache.edge_stats("a" * 32, "tv-0001")
    assert ratio == pytest.approx(0.8) and rtt is None
    assert cache.reliability("nope") is None and cache.edge_stats("x", "y") == (None, None)


def test_rtt_from_edges_is_kept(cache):
    record = rec("a", targets=[tgt(1)], edges=(mm.EdgeObservation("target", "tv-0001", 0, 12),))
    cache.record_view(view(record))
    assert cache.edge_stats("a" * 32, "tv-0001")[1] == 12


def test_ttl_expiry_on_open_and_prune(tmp_path):
    wall = Wall()
    c = mc.MeshCache(tmp_path / "c.sqlite", wall=wall).open()
    c.record_view(view(rec("a", targets=[tgt(1)])))
    wall.t += mc.PEER_TTL_S + 10
    c.record_view(view(rec("b", targets=[tgt(2)])))
    c._prune_locked()
    loaded = c.load()
    assert {p.name for p in loaded.peers} == {"Peer"} and len(loaded.peers) == 1
    assert {t.target_id for t in loaded.targets} == {"tv-0001", "tv-0002"}   # 30-day target TTL
    wall.t += mc.TARGET_TTL_S + 1
    c._prune_locked()
    assert c.counts() == {"peers": 0, "targets": 0, "edges": 0}
    c.close()


def test_lru_caps_evict_the_oldest(tmp_path, monkeypatch):
    monkeypatch.setattr(mc, "MAX_PEERS", 5)
    monkeypatch.setattr(mc, "MAX_TARGETS", 4)
    wall = Wall()
    c = mc.MeshCache(tmp_path / "c.sqlite", wall=wall).open()
    for index in range(10):
        wall.t += 1
        c.record_view(view(rec(f"{index:x}", f"P{index}", targets=[tgt(index)])))
    counts = c.counts()
    assert counts["peers"] == 5 and counts["targets"] == 4
    assert {p.name for p in c.load().peers} == {f"P{i}" for i in range(5, 10)}
    c.close()


def test_a_500_peer_fixture_loads_fast(tmp_path):
    c = mc.MeshCache(tmp_path / "c.sqlite").open()
    recs = [rec(f"{i:032x}"[0], f"P{i}") for i in range(1)]
    db = c._conn()
    now = int(time.time())
    db.executemany("INSERT INTO peers VALUES(?,?,?,?,?,?)",
                   [(f"{i:032x}", f"P{i}", "1.2.0", "room", now, now - i) for i in range(500)])
    db.commit()
    started = time.perf_counter()
    loaded = c.load()
    assert len(loaded.peers) == 500 and time.perf_counter() - started < 5.0  # sanity ceiling, not a latency budget (#699)
    assert recs
    c.close()


def test_secrets_names_addresses_and_paths_are_never_written(tmp_path):
    path = tmp_path / "c.sqlite"
    c = mc.MeshCache(path).open()
    secret = rec(
        "a", "Study PC", addresses=("10.77.66.55",),
        clients=(mm.ClientSummary("cl1", "screen", name="Sam-secret-phone"),),
        sources=(mm.SourceSummary("audio", 9, ("audio/secret-fmt",)),),
        targets=[tgt(1)])
    c.record_view(view(secret))
    c.close()
    blob = b"".join(p.read_bytes() for p in tmp_path.glob("c.sqlite*"))
    for needle in (b"10.77.66.55", b"Sam-secret-phone", b"audio/secret-fmt", b"cl1"):
        assert needle not in blob
    assert b"Study PC" in blob


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_files_are_private(tmp_path):
    c = mc.MeshCache(tmp_path / "d" / "c.sqlite").open()
    c.record_view(view(rec("a")))
    assert (tmp_path / "d").stat().st_mode & 0o777 == 0o700
    for f in (tmp_path / "d").glob("c.sqlite*"):
        assert f.stat().st_mode & 0o077 == 0, f
    c.close()


def test_corruption_is_quarantined_and_a_fresh_cache_starts(tmp_path):
    path = tmp_path / "c.sqlite"
    path.write_bytes(b"this is definitely not sqlite" * 100)
    c = mc.MeshCache(path).open()
    assert c.recovered and c.counts()["peers"] == 0
    assert list(tmp_path.glob("c.sqlite.corrupt-*"))
    c.record_view(view(rec("a")))
    assert c.counts()["peers"] == 1
    c.close()


def test_transient_lock_is_not_treated_as_corruption(tmp_path, monkeypatch):
    path = tmp_path / "c.sqlite"
    mc.MeshCache(path).open().close()
    before = path.read_bytes()

    def locked(self):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(mc.MeshCache, "_connect", locked)
    cache = mc.MeshCache(path)
    with pytest.raises(sqlite3.OperationalError):
        cache.open()
    assert not cache.recovered
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("c.sqlite.corrupt-*"))


@pytest.mark.parametrize("message", [
    "database or disk is full", "attempt to write a readonly database",
    "unable to open database file", "disk I/O error"])
def test_non_corruption_failures_keep_a_healthy_cache(tmp_path, monkeypatch, message):
    path = tmp_path / "c.sqlite"
    c = mc.MeshCache(path).open()
    c.record_view(view(rec("a")))
    c.close()
    real = mc.MeshCache._connect

    def failing(self):
        real(self).close()
        raise sqlite3.OperationalError(message)

    monkeypatch.setattr(mc.MeshCache, "_connect", failing)
    cache = mc.MeshCache(path)
    with pytest.raises(sqlite3.OperationalError):
        cache.open()
    assert not cache.recovered
    assert not list(tmp_path.glob("c.sqlite.corrupt-*"))
    monkeypatch.setattr(mc.MeshCache, "_connect", real)
    again = mc.MeshCache(path).open()
    assert not again.recovered and again.counts()["peers"] == 1
    again.close()


def test_quarantine_files_are_bounded(tmp_path):
    for stamp in range(5):
        (tmp_path / f"c.sqlite.corrupt-{stamp}").write_bytes(b"x")
    (tmp_path / "c.sqlite").write_bytes(b"garbage" * 50)
    mc.MeshCache(tmp_path / "c.sqlite").open().close()
    assert len(list(tmp_path.glob("c.sqlite.corrupt-*"))) <= mc.MAX_QUARANTINED


def test_a_cache_from_a_newer_version_is_set_aside(tmp_path):
    path = tmp_path / "c.sqlite"
    db = sqlite3.connect(path)
    db.execute(f"PRAGMA user_version={mc.SCHEMA_VERSION + 5}")
    db.execute("CREATE TABLE x(a)")
    db.commit()
    db.close()
    c = mc.MeshCache(path).open()
    assert c.recovered
    c.close()


def test_forget_network_removes_everything_and_cache_is_reusable(tmp_path):
    path = tmp_path / "c.sqlite"
    c = mc.MeshCache(path).open()
    c.record_view(view(rec("a", targets=[tgt(1)])))
    (tmp_path / "c.sqlite.corrupt-1").write_bytes(b"x")
    c.forget()
    assert not list(tmp_path.glob("c.sqlite*"))
    with pytest.raises(RuntimeError):
        c.counts()
    c.open()
    assert c.counts() == {"peers": 0, "targets": 0, "edges": 0}
    c.close()


def test_concurrent_writer_and_reader_threads_do_not_conflict(tmp_path):
    c = mc.MeshCache(tmp_path / "c.sqlite").open()
    errors = []

    def writer():
        try:
            for i in range(60):
                c.record_view(view(rec(f"{i % 15:x}", targets=[tgt(i % 20)])))
        except Exception as exc:
            errors.append(exc)

    def reader():
        try:
            for _ in range(60):
                c.load()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer), threading.Thread(target=reader),
               threading.Thread(target=reader)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert not errors
    c.close()
    c.close()


def test_known_target_ids(cache):
    cache.record_view(view(rec("a", targets=[tgt(1), tgt(2)])))
    assert cache.known_target_ids() == {"tv-0001", "tv-0002"}


def test_cache_writer_coalesces_bursts_and_closes_on_worker():
    entered, release, flushed = threading.Event(), threading.Event(), threading.Event()
    seen, primaries, errors, closed = [], [], [], []

    class SlowCache:
        def record_view(self, snapshot):
            seen.append(snapshot.generation)
            if len(seen) == 1:
                entered.set()
                release.wait(5)

        def set_last_primary(self, primary):
            primaries.append(primary)
            if primary == "b" * 32:
                flushed.set()

        def close(self):
            closed.append(threading.current_thread().name)

    writer = mc.CacheWriter(SlowCache(), errors.append)
    try:
        writer.submit(view=st.MeshView(0, ME, ()))
        assert entered.wait(2)
        for generation in range(1, 100):
            writer.submit(view=st.MeshView(generation, ME, ()), primary="a" * 32)
        writer.submit(primary="b" * 32)
        release.set()
        assert flushed.wait(2)
        assert seen == [0, 99]
        assert primaries == ["b" * 32]
        assert not errors
    finally:
        release.set()
        assert writer.stop(timeout=2)
    assert closed == ["smoothcast-mesh-cache"]


def test_cache_writer_stop_fences_pending_work():
    entered, release = threading.Event(), threading.Event()
    seen, closed, errors = [], [], []

    class SlowCache:
        def record_view(self, snapshot):
            seen.append(snapshot.generation)
            entered.set()
            release.wait(5)

        def close(self):
            closed.append(True)

    writer = mc.CacheWriter(SlowCache(), errors.append)
    try:
        writer.submit(view=st.MeshView(0, ME, ()))
        assert entered.wait(2)
        writer.submit(view=st.MeshView(1, ME, ()))
        assert not writer.stop(timeout=0)
        writer.submit(view=st.MeshView(2, ME, ()))
    finally:
        release.set()
        assert writer.stop(timeout=2)
    assert seen == [0] and closed == [True] and not errors


def test_cache_writer_is_cancelled_and_closed_by_task_runtime(monkeypatch):
    import task_runtime

    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    closed = threading.Event()
    errors = []

    class SlowCache:
        def close(self):
            closed.set()

    writer = mc.CacheWriter(SlowCache(), errors.append)
    assert runtime.daemon_count == 1
    assert runtime.shutdown(budget=1.0)
    assert closed.is_set()
    assert not writer.thread.is_alive()
    assert writer.stop(timeout=0)
    assert not errors


def test_control_timing_requires_enrolment_and_keeps_only_safe_fields(tmp_path, monkeypatch):
    import json
    import version

    db = tmp_path / "install-state.sqlite3"
    marker = tmp_path / "developer-telemetry.enabled"
    output = tmp_path / "control-timing.json"
    generation = "a" * 16
    lanes = ("urgent_wait", "normal_lateness", "urgent_run", "normal_run", "reader_run")
    timing = {
        "bucket_upper_ms": [10, 50, 100, 250],
        "pending": {"urgent": 1, "normal": 2, "private": "secret"},
        "histograms": {lane: {"counts": [1, 2, 3, 4, 5], "max_ms": 300,
                              "private": "secret"} for lane in lanes},
        "address": "10.77.66.55",
        "timer_admission": {"refused": 262145, "compacted": 2**53 - 1},
    }
    monkeypatch.setattr(version, "RUNNING_REVISION", "b" * 40)

    def forbidden():
        pytest.fail("unenrolled installation sampled timing")

    assert not mc.persist_control_timing(forbidden, generation, db_path=db)
    assert not output.exists()
    marker.touch()
    assert mc.persist_control_timing(lambda: timing, generation, db_path=db)
    raw = output.read_text()
    value = json.loads(raw)
    assert value["build_sha"] == "b" * 40
    assert value["generation"] == generation
    assert value["pending"] == {"urgent": 1, "normal": 2}
    assert value["timer_admission"] == timing["timer_admission"]
    assert set(value["histograms"]) == set(lanes)
    assert "secret" not in raw and "10.77.66.55" not in raw
    assert len(raw) < 4096

    timing["timer_admission"]["private"] = 1
    assert not mc.persist_control_timing(lambda: timing, generation, db_path=db)
    assert output.read_text() == raw
    del timing["timer_admission"]["private"]
    timing["histograms"]["urgent_wait"]["counts"][0] = True
    assert not mc.persist_control_timing(lambda: timing, generation, db_path=db)
    assert output.read_text() == raw
    timing["histograms"]["urgent_wait"]["counts"][0] = 9
    assert mc.persist_control_timing(lambda: timing, generation, db_path=db)
    assert json.loads(output.read_text())["histograms"]["urgent_wait"]["counts"][0] == 9
    marker.unlink()
    assert not mc.persist_control_timing(forbidden, generation, db_path=db)


def test_control_timing_sample_runs_on_existing_cache_worker():
    sampled = threading.Event()
    names, errors = [], []

    class Cache:
        def record_view(self, _view):
            pass

        def close(self):
            pass

    def sample():
        names.append(threading.current_thread().name)
        sampled.set()
        return True

    writer = mc.CacheWriter(Cache(), errors.append, sample_control=sample)
    try:
        writer.submit(view=st.MeshView(0, ME, ()))
        assert sampled.wait(2)
        assert names == ["smoothcast-mesh-cache"]
        assert not errors
    finally:
        assert writer.stop(timeout=2)


def test_control_timing_failure_does_not_kill_cache_worker():
    first_error = threading.Event()
    second_sample = threading.Event()
    errors, views = [], []
    calls = 0

    class Cache:
        def record_view(self, view):
            views.append(view.generation)

        def close(self):
            pass

    def sample():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("advisory timing write failed")
        second_sample.set()
        return True

    def on_error(exc):
        errors.append(exc)
        first_error.set()

    writer = mc.CacheWriter(Cache(), on_error, sample_control=sample)
    try:
        writer.submit(view=st.MeshView(1, ME, ()))
        assert first_error.wait(2)
        assert writer.thread.is_alive()
        writer.submit(view=st.MeshView(2, ME, ()))
        assert second_sample.wait(2)
        assert views == [1, 2]
        assert len(errors) == 1 and isinstance(errors[0], OSError)
    finally:
        assert writer.stop(timeout=2)


def test_mesh_cache_uses_named_background_busy_budget(tmp_path):
    """Topology cache waits at most the shared background budget (#5759)."""
    cache = mc.MeshCache(tmp_path / "mesh.db").open()
    try:
        assert cache._conn().execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    finally:
        cache.close()


def test_route_outcomes_persist_with_provenance_and_freshness(tmp_path):
    wall = Wall()
    path = tmp_path / "c.sqlite"
    c = mc.MeshCache(path, wall=wall).open()
    assert c.record_route_outcome("a" * 32, "tv-1", "direct", True, rtt_ms=12, source="probe")
    wall.t += 5
    assert c.record_route_outcome("a" * 32, "tv-1", "direct", False, source="playback")
    c.close()
    c = mc.MeshCache(path, wall=wall).open()
    (out,) = c.route_outcomes("tv-1")
    assert (out.ok_count, out.fail_count, out.rtt_ms, out.source) == (1, 1, 12, "playback")
    assert out.last_ok == int(NOW) and out.last_fail == int(NOW) + 5 and out.fresh
    wall.t += mc.ROUTE_FRESH_S + 10
    assert not c.route_outcomes("tv-1")[0].fresh
    c.close()


def test_route_outcomes_reject_guesses_and_oversized_input(cache):
    assert not cache.record_route_outcome("a" * 32, "tv-1", "direct", True, source="guess")
    assert not cache.record_route_outcome("a" * 32, "tv-1", "x" * 200, True)
    assert not cache.record_route_outcome("a" * 32, "", "direct", True)
    assert cache.record_route_outcome("a" * 32, "tv-1", "direct", True, rtt_ms=-5)
    assert cache.route_outcomes("tv-1")[0].rtt_ms is None
    assert cache.route_count() == 1


def test_route_outcomes_are_ttl_and_cap_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(mc, "MAX_ROUTES", 3)
    wall = Wall()
    c = mc.MeshCache(tmp_path / "c.sqlite", wall=wall).open()
    for index in range(6):
        wall.t += 1
        c.record_route_outcome("a" * 32, f"tv-{index}", "direct", True)
    assert c.route_count() == 3
    assert {o.target_id for i in range(6) for o in c.route_outcomes(f"tv-{i}")} == {
        "tv-3", "tv-4", "tv-5"}
    wall.t += mc.ROUTE_TTL_S + 10
    c._prune_locked()
    assert c.route_count() == 0
    c.close()


def test_route_outcomes_invalidate_and_forget(cache):
    cache.record_route_outcome("a" * 32, "tv-1", "direct", True)
    cache.record_route_outcome("b" * 32, "tv-1", "relay", True)
    cache.record_route_outcome("a" * 32, "tv-2", "direct", True)
    assert cache.invalidate_routes() == 0
    assert cache.invalidate_routes(node_id="b" * 32) == 1
    assert cache.invalidate_routes(target_id="tv-1") == 1
    assert cache.route_count() == 1
    path = cache.path
    cache.forget()
    assert not path.exists()
    reopened = mc.MeshCache(path).open()
    assert reopened.route_count() == 0
    reopened.close()


def test_route_identifier_length_boundary_and_type_are_enforced(cache):
    assert cache.record_route_outcome("a" * 32, "t" * 64, "r" * 64, True)
    assert not cache.record_route_outcome("a" * 32, "t" * 65, "direct", True)
    assert not cache.record_route_outcome("a" * 32, "tv-1", "r" * 65, True)
    assert not cache.record_route_outcome(b"node", "tv-1", "direct", True)
    assert not cache.record_route_outcome("a" * 32, 7, "direct", True)
    assert cache.route_count() == 1


@pytest.mark.parametrize("rtt,kept", [(0, 0), (2**31 - 1, 2**31 - 1), (2**31, None),
                                      (True, None), (1.5, None), (-1, None)])
def test_route_rtt_is_stored_only_as_a_bounded_integer(cache, rtt, kept):
    assert cache.record_route_outcome("a" * 32, "tv-1", "direct", True, rtt_ms=rtt)
    assert cache.route_outcomes("tv-1")[0].rtt_ms == kept


def test_a_later_sample_never_erases_the_last_success_failure_or_rtt(cache):
    node = "a" * 32
    cache.record_route_outcome(node, "tv-1", "direct", True, rtt_ms=20)
    cache.wall.t += 5
    cache.record_route_outcome(node, "tv-1", "direct", False)
    cache.wall.t += 5
    cache.record_route_outcome(node, "tv-1", "direct", True)
    cache.wall.t += 5
    cache.record_route_outcome(node, "tv-1", "direct", False)
    cache.wall.t += 5
    cache.record_route_outcome(node, "tv-1", "direct", True)
    (out,) = cache.route_outcomes("tv-1")
    assert (out.ok_count, out.fail_count, out.rtt_ms) == (3, 2, 20)
    assert (out.last_ok, out.last_fail) == (int(NOW) + 20, int(NOW) + 15)
    cache.wall.t += 5
    cache.record_route_outcome(node, "tv-1", "direct", False)
    (out,) = cache.route_outcomes("tv-1")
    assert (out.last_ok, out.last_fail) == (int(NOW) + 20, int(NOW) + 25)
