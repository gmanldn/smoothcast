"""Single-owner arbitration between the daemon and the GTK app (#2007). No GUI, no bus."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import local_api_transport  # noqa: E402
import owner_arbitration as oa  # noqa: E402
import sc_core_daemon  # noqa: E402



@pytest.fixture(autouse=True)
def _release_held(short_ipc_path, tmp_path):
    # Both temporary roots must outlive all kernel ownership handles.
    # Windows refuses to unlink a held lock; POSIX can mask that leak.
    yield
    while oa._held:
        oa.release(oa._held.pop())


@pytest.fixture
def sock(short_ipc_path):
    return short_ipc_path / "smoothcast" / "core.sock"


def test_paths_are_siblings_of_the_socket(sock):
    assert oa.core_lock_path(sock).name == "core.sock.lock"
    assert oa.gtk_lock_path(sock) == sock.with_name("gtk.lock")


def test_nothing_running_means_both_may_start(sock):
    assert not oa.gtk_owns(sock) and not oa.core_owns(sock)
    assert oa.claim_gtk(sock) is True


def test_gtk_refuses_while_core_is_live_and_holds_nothing(sock):
    server = local_api_transport.LocalApiServer(sock, lambda c, a: None)
    server.start()
    try:
        assert oa.core_owns(sock)
        assert oa.claim_gtk(sock) is False
        assert oa._held == []
        assert not oa.gtk_owns(sock)  # the refused GTK left no lock behind
    finally:
        server.close()
    assert oa.claim_gtk(sock) is True  # core gone: lock is not stale


def test_owner_release_allows_lock_file_removal(sock, profile):
    assert oa.claim_gtk(sock, profile)
    assert oa.gtk_owns(sock)
    while oa._held:
        oa.release(oa._held.pop())
    assert not oa.gtk_owns(sock)
    oa.gtk_lock_path(sock).unlink()
    oa.owner_lock_path(profile).unlink()
    assert oa.claim_gtk(sock, profile)


def test_core_sees_a_live_gtk_owner(sock):
    assert oa.claim_gtk(sock) is True
    assert oa.gtk_owns(sock)


def test_second_gtk_is_not_refused_by_the_first(sock):
    assert oa.claim_gtk(sock) is True
    # A forwarded instance sees a busy GTK lock; only a live core may refuse it.
    assert oa.claim_gtk(sock) is True


def test_daemon_run_refuses_when_gtk_owns_and_never_starts_core(sock, monkeypatch, capsys):
    assert oa.claim_gtk(sock) is True
    started: list[int] = []
    monkeypatch.setattr(sc_core_daemon.sc_core.ScCore, "start", lambda self: started.append(1))
    assert sc_core_daemon.run(sock) == sc_core_daemon.ALREADY_RUNNING
    assert started == []
    assert "app is already running" in capsys.readouterr().err
    assert not sock.exists()  # the refused daemon released its socket and lock
    assert not oa.core_owns(sock)


def test_daemon_runs_when_no_gtk_and_blocks_a_later_gtk(sock, monkeypatch):
    import threading
    stop = threading.Event()
    seen: list[bool] = []

    def start(self):
        seen.append(oa.claim_gtk(sock))
        stop.set()

    monkeypatch.setattr(sc_core_daemon.sc_core.ScCore, "start", start)
    monkeypatch.delenv("SMOOTHCAST_PORTAL_BIND", raising=False)
    assert sc_core_daemon.run(sock, stop) == 0
    assert seen == [False]


def test_socket_path_unchanged_by_the_move(tmp_path):
    assert sc_core_daemon.socket_path is oa.socket_path
    if sys.platform == "win32":
        local = tmp_path / "Local"
        env = {"LOCALAPPDATA": str(local), "XDG_RUNTIME_DIR": "/ignored"}
        assert oa.socket_path(env) == local / "cast-control" / "runtime" / "core.sock"
    else:
        assert oa.socket_path({"XDG_RUNTIME_DIR": "/run/user/7"}) == Path("/run/user/7/smoothcast/core.sock")
        long = oa.socket_path({"XDG_RUNTIME_DIR": "/x" * 80})
        assert str(long).startswith("/tmp/smoothcast-")


def _gtk_launch(monkeypatch, claimed: bool) -> tuple[int, list[str]]:
    """Run ``cast_control.main`` with a fake app and arbitration; return its status and
    the order in which the owner claim and the app construction happened."""
    import types
    cast_control = pytest.importorskip("cast_control")
    events: list[str] = []

    def claim_gtk() -> bool:
        events.append("claim")
        return claimed

    class App:
        fatal = False

        def __init__(self, **_kw):
            events.append("app")

        def run(self, _argv):
            return 0

    runtime = types.SimpleNamespace(scope=lambda **kw: None, submit=lambda *a: None)
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setattr(sys, "argv", ["cast_control.py"])
    monkeypatch.setattr(cast_control.demo_mode, "active", lambda: False)
    monkeypatch.setattr(cast_control.owner_arbitration, "claim_gtk", claim_gtk)
    monkeypatch.setattr(cast_control.task_runtime, "shared", lambda: runtime)
    monkeypatch.setattr(cast_control, "CastControlApp", App)
    return cast_control.main(), events


def test_gtk_start_path_refuses_before_building_the_app_while_another_owner_is_live(
        monkeypatch, capsys):
    status, events = _gtk_launch(monkeypatch, claimed=False)
    assert status == 3 and events == ["claim"]  # the app is never constructed
    assert oa.REFUSE_GTK in capsys.readouterr().err


def test_gtk_start_path_claims_ownership_before_the_app_is_built(monkeypatch):
    status, events = _gtk_launch(monkeypatch, claimed=True)
    assert status == 0 and events == ["claim", "app"]


# -- per-profile owner lock: an owner in another runtime dir, same profile ------------------

@pytest.fixture
def profile(tmp_path):
    return tmp_path / "config" / "cast-control"


def test_owner_lock_lives_in_the_profile_not_the_runtime_dir(profile, monkeypatch, tmp_path):
    assert oa.owner_lock_path(profile) == profile / "owner.lock"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    config = "roaming" if sys.platform == "win32" else "cfg"
    expected = tmp_path / config / "cast-control" / "owner.lock"
    assert oa.owner_lock_path() == expected
    assert oa.socket_path().parent != expected.parent
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "other-run"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "other-local"))
    assert oa.owner_lock_path() == expected


def test_owner_lock_is_exclusive_and_released_on_close(profile):
    fd = oa.claim_owner(profile)
    assert fd is not None
    try:
        with pytest.raises(oa.AlreadyRunning):
            oa.claim_owner(profile)
    finally:
        oa.release(fd)
    oa.release(oa.claim_owner(profile))  # not stale once released


def test_gtk_in_another_runtime_dir_refuses_while_the_profile_is_owned(tmp_path, profile):
    fd = oa.claim_owner(profile)  # e.g. a daemon started from another session
    try:
        assert oa.claim_gtk(tmp_path / "other" / "smoothcast" / "core.sock", profile) is False
        assert oa._held == []
        assert not oa.gtk_owns(tmp_path / "other" / "smoothcast" / "core.sock")
    finally:
        oa.release(fd)
    assert oa.claim_gtk(tmp_path / "other" / "smoothcast" / "core.sock", profile) is True


def test_gtk_owner_holds_the_profile_and_a_forwarded_gtk_is_not_refused(sock, profile):
    assert oa.claim_gtk(sock, profile) is True
    with pytest.raises(oa.AlreadyRunning):
        oa.claim_owner(profile)
    assert oa.claim_gtk(sock, profile) is True  # secondary instance: GApplication forwards


def _run_daemon_until_started(sock, monkeypatch, receiver="127.0.0.1:9"):
    import threading
    stop = threading.Event()
    attached: list[bool] = []
    owner_seen: list = []

    def start(self):
        attached.append(owner_seen[0].has_receiver)
        stop.set()

    import headless_owner
    real_owner = headless_owner.HeadlessOwner

    def make_owner(*args, **kwargs):
        owner_seen.append(real_owner(*args, **kwargs))
        return owner_seen[0]

    monkeypatch.setattr(headless_owner, "HeadlessOwner", make_owner)
    monkeypatch.setattr(sc_core_daemon.sc_core.ScCore, "start", start)
    monkeypatch.delenv("SMOOTHCAST_PORTAL_BIND", raising=False)
    monkeypatch.setenv("SMOOTHCAST_RECEIVER", receiver)
    assert sc_core_daemon.run(sock, stop) == 0
    return attached


def test_daemon_attaches_and_releases_the_profile_owner_lock(sock, monkeypatch):
    assert _run_daemon_until_started(sock, monkeypatch) == [True]
    oa.release(oa.claim_owner())  # released when the daemon stopped


def _record_checkpoint(monkeypatch) -> list[str]:
    touched: list[str] = []
    cls = sc_core_daemon.headless_state.QueueCheckpoint
    monkeypatch.setattr(cls, "restore", lambda self: touched.append("restore"))
    monkeypatch.setattr(cls, "save", lambda self: touched.append("save"))
    return touched


def test_daemon_with_another_runtime_dir_owner_stays_up_without_a_receiver(
        sock, monkeypatch, capsys):
    touched = _record_checkpoint(monkeypatch)
    fd = oa.claim_owner()  # the profile's receivers and queue are already owned elsewhere
    try:
        assert _run_daemon_until_started(sock, monkeypatch) == [False]
    finally:
        oa.release(fd)
    assert touched == [], "a non-owner must never read or overwrite the profile checkpoint"
    assert "owns this profile's receivers" in capsys.readouterr().err


def test_profile_owner_daemon_restores_and_saves_the_checkpoint(sock, monkeypatch):
    touched = _record_checkpoint(monkeypatch)
    assert _run_daemon_until_started(sock, monkeypatch) == [True]
    assert touched[0] == "restore" and "save" in touched
