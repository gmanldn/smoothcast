"""Queue crawl scheduling and the queued-item-ready contract (#423, #2071).

Fakes only: inline submit, fake probe/decoder, fake clock/timer, fake load.
No ffmpeg, no browser, no threads beyond the inline admission.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import media_index  # noqa: E402
import queue_crawl  # noqa: E402
import still_index  # noqa: E402

JPEG = b"\xff\xd8" + b"x" * 20 + b"\xff\xd9"
N = len(still_index.plan(60.0)[1])      # stills planned for the 60 s fake media


class Env:
    def __init__(self, tmp_path, *, inline=True):
        self.tmp = tmp_path
        self.tasks, self.timers = [], []
        self.busy = self.loaded = False
        self.probes, self.decodes = [], []
        self.inline = inline
        self.make()

    def make(self):
        self.crawler = queue_crawl.QueueCrawler(
            self.submit, store=media_index.MediaIndexStore(self.tmp / "mi"),
            stills=still_index.StillStore(self.tmp / "st"),
            key_of=lambda p: "k_" + Path(p).stem, probe=self.probe,
            decoder=self.decode, busy=lambda: self.busy,
            load_ok=lambda: not self.loaded,
            later=lambda d, fn: self.timers.append(fn) or fn)

    def submit(self, work):
        if self.inline:
            work()
        else:
            self.tasks.append(work)
        return True

    def probe(self, path, *, cancel=None):
        self.probes.append(path)
        return media_index.MediaSummary(60.0, 0.5, 60.5, 0)

    def decode(self, path, stream, t):
        self.decodes.append((path, t))
        return JPEG

    def run_tasks(self):
        while self.tasks:
            self.tasks.pop(0)()


def test_queued_item_has_duration_and_stills_before_it_is_current(tmp_path):
    """Contract: by the time the item becomes current, the cast path and Live
    pane can read duration/start/end and an indexed still at any position."""
    env = Env(tmp_path)
    env.crawler.sync(["/m/a.mkv", "/m/b.mkv"], now_playing="/m/a.mkv")
    for path in ("/m/a.mkv", "/m/b.mkv"):
        status = env.crawler.status(path)
        assert status["state"] == "ready"
        assert (status["duration"], status["start"], status["end"]) == (60.0, 0.5, 60.5)
        assert status["stills"] == {"have": N, "total": N}
        assert env.crawler.summary(path).end == 60.5
        for position in (0, 7.3, 59.9):
            when, jpeg = env.crawler.still_near(path, position)
            assert abs(when - position) <= still_index.plan(60.0)[0] and jpeg == JPEG
    assert [p for p, _ in env.decodes][0] == "/m/b.mkv"      # next item first, playing last


def test_remove_cancels_pending_and_running(tmp_path):
    env = Env(tmp_path, inline=False)
    env.crawler.sync(["/m/a.mkv", "/m/b.mkv"])
    running = env.crawler._jobs["/m/a.mkv"]
    env.crawler.sync(["/m/b.mkv"])                           # a removed mid-flight
    assert running.cancel.is_set() and env.crawler.status("/m/a.mkv") is None
    assert len(env.tasks) == 1  # cancelled but not yet exited: still occupies its slot
    env.run_tasks()
    assert "/m/a.mkv" not in env.probes
    assert not any(p == "/m/a.mkv" for p, _ in env.decodes)
    assert env.crawler.status("/m/b.mkv")["state"] == "ready"


def test_restart_resumes_without_redoing_work(tmp_path):
    env = Env(tmp_path)
    env.crawler.sync(["/m/a.mkv"])
    probes, decodes = len(env.probes), len(env.decodes)
    env.make()                                               # "restart": fresh crawler, same disk
    env.crawler.sync(["/m/a.mkv"])
    assert (len(env.probes), len(env.decodes)) == (probes, decodes)
    assert env.crawler.status("/m/a.mkv")["state"] == "ready"


def test_partial_index_resumes_where_it_stopped(tmp_path):
    env = Env(tmp_path)
    calls = {"n": 0}

    def flaky_load():
        calls["n"] += 1
        return calls["n"] <= 3                                # load rises mid-crawl

    env.crawler._load_ok = flaky_load
    env.crawler.sync(["/m/a.mkv"])
    assert env.crawler.status("/m/a.mkv")["state"] == "waiting"
    done = len(env.decodes)
    assert 0 < done < N and env.timers                      # retry scheduled
    env.crawler._load_ok = lambda: True
    env.timers.pop()()
    assert env.crawler.status("/m/a.mkv")["state"] == "ready"
    assert len(env.decodes) == N                             # no frame decoded twice


def test_load_gate_blocks_start_and_retries(tmp_path):
    env = Env(tmp_path)
    env.loaded = True
    env.crawler.sync(["/m/a.mkv"])
    assert env.probes == [] and env.decodes == [] and len(env.timers) == 1
    assert env.crawler.status("/m/a.mkv")["state"] == "queued"
    env.loaded = False
    env.timers.pop()()
    assert env.crawler.status("/m/a.mkv")["state"] == "ready"


def test_never_while_cast_is_starting(tmp_path):
    env = Env(tmp_path)
    env.busy = True
    env.crawler.sync(["/m/a.mkv"])
    assert env.probes == [] and env.decodes == []
    env.busy = False
    env.timers.pop()()
    assert env.crawler.status("/m/a.mkv")["state"] == "ready"


def test_bounded_concurrency(tmp_path):
    env = Env(tmp_path, inline=False)
    env.crawler.sync(["/m/a.mkv", "/m/b.mkv", "/m/c.mkv"])
    assert len(env.tasks) == 1                                # one job at a time
    env.tasks.pop(0)()
    assert len(env.tasks) == 1                                # next starts when one ends


def test_failures_do_not_break_the_crawl(tmp_path):
    env = Env(tmp_path)
    env.crawler._probe = lambda p, *, cancel=None: (_ for _ in ()).throw(RuntimeError("x"))
    env.crawler.sync(["/m/a.mkv", "/m/b.mkv"])
    assert env.crawler.status("/m/a.mkv")["state"] == "failed"
    assert env.crawler.status("/m/b.mkv")["state"] == "failed"
    env.crawler._key_of = lambda p: None
    env.crawler.sync(["/m/c.mkv"])
    assert env.crawler.status("/m/c.mkv")["state"] == "failed"


def test_audio_only_has_duration_without_stills(tmp_path):
    env = Env(tmp_path)
    env.crawler._probe = lambda p, *, cancel=None: media_index.MediaSummary(30.0, 0.0, 30.0, None)
    env.crawler.sync(["/m/a.mp3"])
    assert env.crawler.status("/m/a.mp3")["state"] == "ready" and env.decodes == []


def test_host_load_ok_gate():
    mem = "MemAvailable:  2097152 kB\n"
    assert queue_crawl.host_load_ok(loadavg=lambda: (1.0, 0, 0), cpus=4, meminfo=lambda: mem)
    assert not queue_crawl.host_load_ok(loadavg=lambda: (28.0, 0, 0), cpus=4, meminfo=lambda: mem)
    assert not queue_crawl.host_load_ok(loadavg=lambda: (0.1, 0, 0), cpus=4,
                                        meminfo=lambda: "MemAvailable:  300000 kB\n")
    assert queue_crawl.host_load_ok(loadavg=lambda: (0.1, 0, 0), cpus=4, meminfo=lambda: "junk")


def test_host_syncs_only_when_queue_or_playing_changes():
    from types import SimpleNamespace

    import headless_portal

    calls = []
    host = SimpleNamespace(_queue_crawler=SimpleNamespace(sync=lambda *a: calls.append(a)),
                           _closing=False, queue=["/a", "/b"], now_playing=None, _crawl_last=None)
    sync = headless_portal.HeadlessPortalHost._crawl_sync
    sync(host)
    sync(host)
    assert calls == [(("/a", "/b"), None)]
    host.now_playing = "/a"
    sync(host)
    host.queue = ["/b"]
    sync(host)
    assert len(calls) == 3 and calls[-1] == (("/b",), "/a")
    host._closing = True
    host.queue = []
    sync(host)
    assert len(calls) == 3
    host._closing, host._queue_crawler = False, None
    sync(host)                                         # disabled crawler: no-op, no error
    host._queue_crawler = SimpleNamespace(sync=lambda *a: 1 / 0)
    host.queue = ["/z"]
    sync(host)                                         # a crawl failure never breaks status publishing


def test_status_fields_and_change_notifications(tmp_path):
    env = Env(tmp_path)
    changes = []
    env.crawler._on_change = lambda: changes.append(1)
    env.crawler.sync(["/m/a.mkv"])
    assert changes                                         # observers hear about progress
    assert env.crawler.known_key("/m/a.mkv") == "k_a" and env.crawler.known_key("/x") is None
    status = env.crawler.status("/m/a.mkv")
    assert set(status) == {"state", "duration", "start", "end", "stills"}
    assert "k_a" not in str(status) and "/m/" not in str(status)    # no key or path leaves the module
    env.crawler._on_change = lambda: 1 / 0
    env.crawler.sync(["/m/a.mkv", "/m/b.mkv"])                     # a failing observer is harmless
    assert env.crawler.status("/m/b.mkv")["state"] == "ready"


def test_preview_bridge_uses_crawl_index_without_decoding(tmp_path):
    from web_scrub_preview import Source
    import portal_preview

    store = still_index.StillStore(tmp_path)
    store.put("k", 10, JPEG, step=10.0, duration=100)
    started = []
    bridge = portal_preview.PreviewBridge(started.append, still_lookup=store.lookup)
    token = bridge.publish(Source("sid", tmp_path / "m.mkv", 100.0, 0, key="k"), allow_decode=True)
    frame = bridge.request(token, 12.0)
    assert frame.position == 10.0 and frame.jpeg == JPEG
    assert started == []
    assert bridge.request("stale-token", 12.0) is None
    assert bridge.request(token, 101.0) is None
    assert started == []


def test_platform_without_getloadavg_can_import_and_check_memory(monkeypatch):
    import os
    import runpy

    monkeypatch.delattr(os, "getloadavg", raising=False)
    check = runpy.run_path(queue_crawl.__file__)["host_load_ok"]
    assert check(meminfo=lambda: "MemAvailable:  2097152 kB\n")
    assert not check(meminfo=lambda: "MemAvailable:  300000 kB\n")


def test_explicit_worker_refusal_releases_slot_and_retries(tmp_path):
    env = Env(tmp_path, inline=False)
    env.crawler._submit = lambda _: False
    env.crawler.sync(["/m/a.mkv"])
    assert env.crawler._running == 0
    assert env.crawler.status("/m/a.mkv")["state"] == "queued"
    assert len(env.timers) == 1 and not env.tasks
    env.crawler._submit = env.submit
    env.timers.pop()()
    assert env.crawler._running == 1 and len(env.tasks) == 1
    env.run_tasks()
    assert env.crawler._running == 0
    assert env.crawler.status("/m/a.mkv")["state"] == "ready"


def test_worker_exception_releases_slot_and_close_fences_retry(tmp_path):
    env = Env(tmp_path, inline=False)
    def refused(_):
        raise RuntimeError("worker unavailable")
    env.crawler._submit = refused
    env.crawler.sync(["/m/a.mkv"])
    assert env.crawler._running == 0 and len(env.timers) == 1
    env.crawler.close()
    env.crawler._submit = env.submit
    env.timers.pop()()
    assert not env.tasks and env.crawler._running == 0


def test_remove_readd_cannot_exceed_concurrency(tmp_path):
    env = Env(tmp_path, inline=False)
    for _ in range(20):
        env.crawler.sync(["/m/a.mkv"])
        env.crawler.sync([])
    env.crawler.sync(["/m/a.mkv"])
    assert len(env.tasks) == 1 and env.crawler._running == 1
    env.run_tasks()
    assert env.probes == ["/m/a.mkv"]
    assert env.crawler._running == 0
    assert env.crawler.status("/m/a.mkv")["state"] == "ready"


def test_dedicated_worker_admission_uses_runtime(monkeypatch):
    import task_runtime
    from types import SimpleNamespace

    scope = object()
    calls = []
    def spawn(name, owner, work, **options):
        assert name == "queue-crawl" and owner is scope
        assert options == {"thread_name": "queue-crawl", "run_after_cancel": True}
        calls.append(work)
        return object()
    runtime = SimpleNamespace(scope=lambda: scope, spawn_daemon=spawn)
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    ran = []
    assert queue_crawl.thread_submit(lambda: ran.append(True)) is True
    assert not ran
    calls.pop()(scope)
    assert ran == [True]
    runtime.spawn_daemon = lambda *args, **kw: None
    assert queue_crawl.thread_submit(lambda: None) is False


def test_preparation_runs_after_probe_before_stills_and_only_once_per_job(tmp_path):
    env = Env(tmp_path)
    events = []
    env.crawler._prepare = lambda path, summary, cancelled: events.append(
        (path, summary.duration, cancelled(), len(env.decodes)))
    env.crawler.sync(["/m/a.mkv"])
    assert events == [("/m/a.mkv", 60.0, False, 0)]
    env.crawler.sync(["/m/a.mkv"])
    assert len(events) == 1 and env.crawler.status("/m/a.mkv")["state"] == "ready"


def test_removed_queued_item_never_prepares_art(tmp_path):
    env = Env(tmp_path, inline=False)
    events = []
    env.crawler._prepare = lambda *args: events.append(args)
    env.crawler.sync(["/m/a.mkv"])
    env.crawler.sync([])
    env.run_tasks()
    assert not events


def test_optional_preparation_failure_preserves_duration_and_stills(tmp_path):
    env = Env(tmp_path)
    env.crawler._prepare = lambda *args: 1 / 0
    env.crawler.sync(["/m/a.mkv"])
    assert env.crawler.status("/m/a.mkv")["state"] == "ready"
    assert len(env.decodes) == N
