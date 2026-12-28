"""Host lock/unlock control (#2887, #2882) through the GTK-free seam (#2007)."""
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import cast_host
import participant_panel
import portal_host_core
import portal_room_lock


@pytest.fixture
def host(tmp_path, monkeypatch):
    import ui_async
    monkeypatch.setattr(ui_async, "_dispatcher", None)  # restored after the test
    monkeypatch.setattr("config_persistence.save_config", lambda cfg: None)
    server = SimpleNamespace(guest_policy_path=tmp_path / "room_policy.json")
    toasts = []

    def inline(work, done=None, failed=None, **_kw):
        try:
            result = work()
        except Exception as exc:  # noqa: BLE001 - mirrors the job runner
            failed and failed(str(exc))
        else:
            done and done(result)
        return True

    monkeypatch.setattr(portal_host_core.Async, "run", staticmethod(inline))
    window = cast_host.HeadlessHost(sink=cast_host.RecordingSink(), cfg={
        "device": "Fake", "recents": [], "keep_streaming": False, "subs": "off",
        "autonext": True, "loop": False, "loop_all": False})
    window._portal = SimpleNamespace(server=server)
    monkeypatch.setattr(window, "toast", lambda text, error=False: toasts.append((text, error)))
    return window, server, toasts


def _shown(window):
    """The last lock state the host pushed to its view (None before any)."""
    return window.ui.snapshot()["last"].get("room_lock", {}).get("locked")


def test_toggle_locks_then_unlocks_and_updates_the_view(host):
    window, server, toasts = host
    window._portal_toggle_lock()
    assert participant_panel.Policy(server.guest_policy_path).locked is True
    assert _shown(window) is True
    window._portal_toggle_lock()
    assert participant_panel.Policy(server.guest_policy_path).locked is False
    assert _shown(window) is False
    assert [error for _, error in toasts] == [False, False]


def test_read_reflects_lock_written_elsewhere(host):
    _window, server, _ = host
    portal_room_lock.write_lock(server, True)  # e.g. the web toggle
    seen = []
    assert portal_host_core.read_room_lock(server, seen.append)
    assert seen == [True]


def test_corrupt_policy_fails_closed_and_unlock_recovers(host):
    window, server, _ = host
    server.guest_policy_path.write_text("{not json")
    seen = []
    portal_host_core.read_room_lock(server, seen.append)
    assert seen == [True]  # corrupt policy fails closed
    window._portal_toggle_lock()
    assert portal_room_lock.is_locked(server) is False


def test_no_portal_toasts_error_and_changes_nothing(host):
    window, server, toasts = host
    window._portal = None
    window._portal_toggle_lock()
    assert toasts == [("The shared room is not running", True)]
    assert _shown(window) is None
    assert not server.guest_policy_path.exists()


def test_write_failure_reports_and_leaves_the_view_alone(host, monkeypatch):
    window, _server, toasts = host

    def boom(_server):
        raise OSError("disk")

    monkeypatch.setattr(portal_room_lock, "toggle", boom)
    window._portal_toggle_lock()
    assert toasts == [("Could not change the room lock. Try again.", True)]
    assert _shown(window) is None


def test_rejected_job_reports_and_writes_nothing(host, monkeypatch):
    window, server, toasts = host
    monkeypatch.setattr(portal_host_core.Async, "run", staticmethod(lambda *a, **k: False))
    window._portal_toggle_lock()
    assert toasts[-1][1] is True
    assert _shown(window) is None
    assert not server.guest_policy_path.exists()


def test_lock_status_is_not_requested_after_the_session_expires():
    """The page clears its token on expiry; a status read then is only ever a 403."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    panel = portal_room_lock._PANEL
    script = panel.split('<script type="text/javascript">', 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
const nodes={},posts=[],ticks=[];
const document={hidden:false,getElementById:id=>nodes[id]||(nodes[id]={hidden:false,addEventListener(){},setAttribute(){}})};
const post=async path=>{posts.push(path);return {locked:false}};
const setInterval=fn=>ticks.push(fn);
let csrf="",lastRoom={can_rename:true};
"""
    checks = r"""
(async()=>{
  await ticks[0]();assert.deepEqual(posts,[]);
  csrf="rejoined";await ticks[0]();assert.deepEqual(posts,["/api/room/access"]);
})().catch(error=>{console.error(error);process.exit(1)});
"""
    done = subprocess.run([node, "-"], input=harness + script + checks, text=True, timeout=60)
    assert done.returncode == 0
