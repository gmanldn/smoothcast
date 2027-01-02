"""Prefetch start/stop wiring (#8193 slice 4): fakes only, no threads, network, disk or receivers."""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import link_acquisition as acquisition
import link_worker_stand_in
import portal_service
import prefetch_loop
from prefetch_loop import PrefetchLoop

GIB = 1024 ** 3
LINK = "magnet:?xt=urn:btih:" + "a" * 40


class FakeScope:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class FakeRuntime:
    def __init__(self):
        self.spawned = []

    def scope(self):
        return FakeScope()

    def spawn_daemon(self, name, scope, fn, **kw):
        self.spawned.append((name, scope, fn))
        return object()


class FakeJobs:
    def __init__(self):
        self.rows, self.submitted, self.cancels = [], [], 0

    def snapshot(self):
        return list(self.rows)

    def submit_speculative(self, owner, value, cap):
        self.submitted.append((owner, value, cap))
        self.rows.append({"stage": "downloading"})
        return "job1"

    def cancel_speculative(self):
        self.cancels += 1
        self.rows.clear()
        return 1


class Rig:
    def __init__(self, consent=True):
        self.consent, self.jobs, self.runtime = consent, FakeJobs(), FakeRuntime()
        self.next = ("b.mp4", LINK)
        self.state = {"buffer_s": 60.0}
        self.now = 1000.0
        self.loop = PrefetchLoop(
            jobs=lambda: self.jobs, owner=lambda: "h" * 64, next_source=lambda: self.next,
            playback=lambda: self.state, consent=lambda: self.consent, disk_root=lambda: "/x",
            disk_usage=lambda root: SimpleNamespace(free=100 * GIB), runtime=self.runtime,
            clock=lambda: self.now)


def test_off_never_starts_a_loop():
    rig = Rig(consent=False)
    rig.loop.sync()
    assert rig.runtime.spawned == [] and not rig.loop.running


def test_on_starts_one_loop_and_one_speculative_job():
    rig = Rig()
    rig.loop.sync()
    rig.loop.sync()
    assert len(rig.runtime.spawned) == 1 and rig.loop.running
    rig.loop.step()
    rig.loop.step()
    assert len(rig.jobs.submitted) == 1
    owner, value, cap = rig.jobs.submitted[0]
    assert (owner, value) == ("h" * 64, LINK) and 0 < cap <= 100 * GIB


def test_toggle_off_stops_loop_and_loop_exit_cancels_speculative():
    rig = Rig()
    rig.loop.sync()
    rig.loop.step()
    scope = rig.runtime.spawned[0][1]
    rig.consent = False
    rig.loop.sync()
    assert scope.cancelled and not rig.loop.running
    rig.loop._cancel()  # what the daemon does as it exits
    assert rig.jobs.cancels == 1


def test_step_with_consent_off_cancels_active_job():
    rig = Rig()
    rig.loop.step()
    rig.consent = False
    rig.loop.step()
    assert rig.jobs.cancels == 1


def test_stall_cancels_and_does_not_restart():
    rig = Rig()
    rig.loop.step()
    rig.state = {"buffer_s": 1.0}
    rig.now += 100
    rig.loop.step()
    assert rig.jobs.cancels == 1
    rig.state = {"buffer_s": 60.0}
    rig.now += 100
    rig.loop.step()
    assert len(rig.jobs.submitted) == 1


def test_item_becoming_current_cancels():
    rig = Rig()
    rig.loop.step()
    rig.next = None
    rig.loop.step()
    assert rig.jobs.cancels == 1


def test_busy_lane_is_not_counted_as_tried():
    rig = Rig()
    rig.jobs.submit_speculative = lambda *a: None
    rig.loop.step()
    assert "b.mp4" not in rig.loop.scheduler.tried


def test_close_stops_loop_permanently():
    rig = Rig()
    rig.loop.sync()
    rig.loop.close()
    rig.loop.sync()
    assert not rig.loop.running and len(rig.runtime.spawned) == 1


def test_next_remote_item_picks_first_not_yet_local_after_current(tmp_path):
    local = tmp_path / "here.mp4"
    local.write_bytes(b"x")
    queue = ["cur", str(local), "later"]
    prov = {str(local): {"prefetch_link": LINK}, "later": {"prefetch_link": LINK}, "cur": {}}
    assert prefetch_loop.next_remote_item(queue, "cur", prov) == ("later", LINK)
    assert prefetch_loop.next_remote_item(queue, "cur", {}) is None


def test_portal_service_prefetch_follows_setting_and_closes_with_room():
    rig = Rig(consent=False)
    server = SimpleNamespace(link_jobs=rig.jobs, host_session_key=lambda: "h" * 64,
                             uploads=SimpleNamespace(root="/x"))
    portal = SimpleNamespace(server=server, thread=None, stop=lambda: None)
    svc = portal_service.PortalService(lambda: portal, prefetch_inputs={
        "next_source": lambda: rig.next, "playback": lambda: rig.state,
        "consent": lambda: rig.consent})
    svc.start()
    svc._prefetch._runtime = rig.runtime
    svc.prefetch_sync()
    assert rig.runtime.spawned == []
    rig.consent = True
    svc.prefetch_sync()
    assert len(rig.runtime.spawned) == 1
    loop = svc._prefetch
    svc.stop()
    assert rig.runtime.spawned[0][1].cancelled and not loop.running


def test_byte_cap_limits_youtube_download(monkeypatch, tmp_path):
    provider = acquisition.CommandProvider(("youtube",))
    provider.launcher, provider.tools["youtube"], provider.probe = "/t/sb", "/t/yt", "/t/ffprobe"
    monkeypatch.setattr(provider, "_isolation_verified", lambda kind: True)
    seen = []

    def fake_run(tool, args, directory, cancelled, progress, deadline, watch=None, needed=0,
                 retune=None, started=None, peers=None):
        seen.append(args[args.index("--max-filesize") + 1])
        (directory / "e.mp4").write_bytes(b"x")

    link_worker_stand_in.install(monkeypatch, provider, fake_run)
    monkeypatch.setattr(acquisition.media_probe_runner, "_ffprobe_cancellable", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout='{"streams": [{"codec_type": "audio"}, {"codec_type": "video"}]}'))
    source = acquisition.parse_link("https://youtu.be/abcdefghijk")
    provider.acquire(source, tmp_path, lambda s: None, lambda *a: None, lambda: False, byte_cap=1234)
    assert seen == ["1234"]
