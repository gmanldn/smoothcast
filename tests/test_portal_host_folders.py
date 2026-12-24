"""Host-only folder browser and folder settings for the web Settings pane (#2094)."""
from __future__ import annotations

import os
import threading
from types import SimpleNamespace

import pytest

import portal_host_folders as hf
import portal_repoint
from portal_errors import PortalRequestError


@pytest.fixture
def home(tmp_path, monkeypatch):
    base = tmp_path / "home"
    (base / "Films" / "Action").mkdir(parents=True)
    (base / "Music").mkdir()
    (base / ".secret").mkdir()
    (base / "notes.txt").write_text("x")
    monkeypatch.setattr(hf.paths, "home", lambda: base)
    monkeypatch.setattr(hf, "_MOUNT_ROOTS", ())
    return base.resolve()


def test_browse_lists_only_visible_folders_inside_roots(home):
    top = hf.browse(None)
    real_home = os.path.realpath(home)  # Windows temp dirs use 8.3 short names
    assert top["path"] == real_home
    if os.name != "nt":  # on Windows the home sits under a drive root, which is itself a root
        assert top["parent"] is None
    assert [f["name"] for f in top["folders"]] == ["Films", "Music"]
    inner = hf.browse(str(home / "Films"))
    assert inner["parent"] == real_home and [f["name"] for f in inner["folders"]] == ["Action"]


def test_browse_refuses_outside_roots_files_and_links(home, tmp_path):
    import sys

    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        os.symlink(outside, home / "escape")
        linked = True
    except (OSError, NotImplementedError):  # Windows without symlink privilege
        linked = False
    bad_paths = ["relative", str(home / "notes.txt"), "", "a\0b", 7]
    if sys.platform != "win32":  # on Windows every drive root is a browsable root
        bad_paths += [str(outside), "/etc"]
    for bad in bad_paths:
        with pytest.raises(hf.FolderError):
            hf.resolve_allowed(bad)
    if linked and sys.platform != "win32":
        assert "escape" not in [f["name"] for f in hf.browse(None)["folders"]]
        with pytest.raises(hf.FolderError):
            hf.resolve_allowed(str(home / "escape"))


@pytest.fixture(autouse=True)
def reset_indexer_notice(monkeypatch):
    import portal_host_folders
    monkeypatch.setattr(portal_host_folders, "_INDEXER_FAILED", False)


@pytest.fixture(autouse=True)
def inline_repoint(monkeypatch):
    """Run the off-reply-path indexer re-point inline so tests stay deterministic."""
    monkeypatch.setattr(hf._Repoint, "_spawn", staticmethod(lambda target: target()))


class _Server:
    def __init__(self, host=True):
        self.host = host

    def session_key_is_host(self, key):
        return self.host


def _window(home, host=True):
    saved = []
    changed = []
    w = SimpleNamespace(cfg={}, _portal=SimpleNamespace(server=_Server(host)),
                        on_library_folders_changed=changed.append)
    return w, saved, changed


def _call(w, **payload):
    return hf.apply(w, {"_portal_auth_key": "k", **payload})


def test_library_folder_lifecycle(home, monkeypatch):
    import config_persistence
    saves = []
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: saves.append(dict(cfg)))
    w, _, changed = _window(home)
    state = _call(w, op="library_add", path=str(home / "Films"), label="Movies", kind="video")
    (folder,) = state["library"]
    assert folder["label"] == "Movies" and folder["kind"] == "video" and folder["shared"] is True
    state = _call(w, op="library_update", id=folder["id"], shared=False, label="Cinema")
    assert state["library"][0]["shared"] is False and state["library"][0]["label"] == "Cinema"
    state = _call(w, op="library_remove", id=folder["id"])
    assert state["library"] == [] and len(changed) == 3 and len(saves) == 3
    with pytest.raises(PortalRequestError) as gone:
        _call(w, op="library_remove", id=folder["id"])
    assert gone.value.status == 400


def test_library_rejects_home_itself_outside_paths_and_bad_share_flag(home, monkeypatch):
    import config_persistence
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    w, _, _ = _window(home)
    for path in (str(home), "/etc"):
        with pytest.raises(PortalRequestError) as refused:
            _call(w, op="library_add", path=path)
        assert refused.value.status == 400
    state = _call(w, op="library_add", path=str(home / "Music"))
    with pytest.raises(PortalRequestError):
        _call(w, op="library_update", id=state["library"][0]["id"], shared="yes")


def test_subtitle_search_folders_add_and_remove(home, monkeypatch):
    import config_persistence
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    w, _, _ = _window(home)
    state = _call(w, op="subtitle_add", path=str(home / "Music"))
    assert state["subtitle"] == [str(home / "Music")]
    assert _call(w, op="subtitle_add", path=str(home / "Music"))["subtitle"] == [str(home / "Music")]
    assert _call(w, op="subtitle_remove", path=str(home / "Music"))["subtitle"] == []


def test_storage_folder_set_and_reset(home, monkeypatch):
    import config_persistence
    import storage_folder
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    monkeypatch.setattr(storage_folder, "configured", lambda root, **kw: None)
    w, _, _ = _window(home)
    _call(w, op="storage_set", path=str(home / "Music"))
    assert w.cfg[storage_folder.CONFIG_KEY] == str(home / "Music")
    _call(w, op="storage_reset")
    assert storage_folder.CONFIG_KEY not in w.cfg


def test_screenshot_folder_set_and_reset_are_confined_and_report_default(home, monkeypatch):
    import config_persistence
    import storage_folder
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    monkeypatch.setattr(storage_folder, "configured", lambda root, **kw: None)
    monkeypatch.setattr(hf.Path, "home", classmethod(lambda cls: home))
    w, _, _ = _window(home)
    initial = _call(w, op="state")
    assert initial["screenshot"] == {"custom": False, "path": str(home / "Pictures")}
    saved = _call(w, op="screenshot_set", path=str(home / "Music"))
    assert w.cfg["screenshot_dir"] == str(home / "Music")
    assert saved["screenshot"] == {"custom": True, "path": str(home / "Music")}
    with pytest.raises(PortalRequestError) as refused:
        _call(w, op="screenshot_set", path="/etc")
    assert refused.value.status == 400
    reset = _call(w, op="screenshot_reset")
    assert "screenshot_dir" not in w.cfg
    assert reset["screenshot"] == {"custom": False, "path": str(home / "Pictures")}


def test_guest_cannot_read_or_change_screenshot_folder(home):
    guest, _, _ = _window(home, host=False)
    with pytest.raises(PortalRequestError) as hidden:
        _call(guest, op="state")
    assert hidden.value.status == 403
    with pytest.raises(PortalRequestError) as refused:
        _call(guest, op="screenshot_set", path=str(home / "Music"))
    assert refused.value.status == 403
    assert guest.cfg == {}


def test_screenshot_destination_controls_are_in_the_host_folders_panel():
    from portal_host_folders_panel import panel_html
    html = panel_html()
    for ident in ("hostScreenshotFolderCurrent", "hostScreenshotFolderChoose",
                  "hostScreenshotFolderReset"):
        assert ident in html
    assert 'op:"screenshot_set"' in html and 'op:"screenshot_reset"' in html


def test_guest_and_unknown_operations_are_refused_without_mutation(home):
    guest, _, _ = _window(home, host=False)
    with pytest.raises(PortalRequestError) as denied:
        _call(guest, op="library_add", path=str(home / "Films"))
    assert denied.value.status == 403 and guest.cfg == {}
    host, _, _ = _window(home)
    with pytest.raises(PortalRequestError) as unknown:
        _call(host, op="format_disk")
    assert unknown.value.status == 400 and host.cfg == {}
    anonymous = SimpleNamespace(cfg={}, _portal=None)
    with pytest.raises(PortalRequestError):
        hf.apply(anonymous, {"op": "state"})


def test_subtitle_file_pick_is_confined_and_clearable(home, monkeypatch, tmp_path):
    import config_persistence
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    # Exercise confinement against an explicit root set, independently of
    # Windows' legitimate host-only whole-drive browsing policy.
    monkeypatch.setattr(hf, "roots", lambda: [home])
    good = home / "Films" / "movie.en.srt"
    good.write_text("1")
    (home / "Films" / "movie.mkv").write_text("x")
    outside = tmp_path / "other.srt"
    outside.write_text("1")
    listing = hf.browse(str(home / "Films"), files=True)
    assert [f["name"] for f in listing["files"]] == ["movie.en.srt"]
    assert hf.browse(str(home / "Films"))["files"] == []
    w, _, _ = _window(home)
    state = _call(w, op="subtitle_file", path=str(good))
    assert w.cfg["subs"] == "pick" and state["subtitle_file"] == str(good)
    for bad in (str(outside), str(home / "Films" / "movie.mkv"), str(home / "missing.srt"), "rel.srt"):
        with pytest.raises(PortalRequestError) as refused:
            _call(w, op="subtitle_file", path=bad)
        assert refused.value.status == 400
    assert _call(w, op="subtitle_file_clear")["subtitle_file"] == "" and w.cfg["subs"] == "auto"


def test_lip_sync_buttons_are_served_with_the_player_scripts():
    import settings_catalog
    html = settings_catalog.web_overview_html()
    for ident in ("audioDelayEarlier", "audioDelayLater", "audioDelayReset"):
        assert ident in html
    assert '"audio_delay"' in html and "can_adjust_audio_delay" in html


@pytest.mark.parametrize("bad", ["/\ud800", "/home/\ud800x", "/a\0b", "rel/\ud800", "/" + "a" * 3000])
def test_hostile_request_paths_refuse_cleanly(home, bad):
    """Fuzz-style: NUL, lone surrogates, relative and oversized paths never escape as non-FolderError (#702)."""
    for fn in (hf.resolve_allowed, hf.resolve_playlist_file, hf.resolve_subtitle_file, hf.browse):
        with pytest.raises(hf.FolderError):
            fn(bad)


def test_traversal_and_symlink_escape_refused(home, tmp_path, monkeypatch):
    monkeypatch.setattr(hf, "roots", lambda: [home])
    outside = tmp_path / "outside"
    outside.mkdir()
    link = home / "Films" / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        # A Windows junction needs no developer-mode symlink privilege.
        import subprocess
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                       capture_output=True, check=True, timeout=10)
    try:
        with pytest.raises(hf.FolderError):
            hf.resolve_allowed(str(link))
        assert all(e["name"] != "link" for e in hf.browse(str(home / "Films"))["folders"])
    finally:
        if os.name == "nt" and not link.is_symlink():
            link.rmdir()
        else:
            link.unlink()
    with pytest.raises(hf.FolderError):
        hf.resolve_allowed(str(home / "Films" / ".." / ".." / "outside"))


def test_storage_choose_rejects_nul_and_surrogate_paths(tmp_path):
    import storage_folder
    for bad in ("/tmp/a\0b", "/tmp/\ud800x"):
        assert not storage_folder.choose(bad, app_root=tmp_path).ok


def test_library_add_replies_before_slow_indexer_repoint_runs(home, monkeypatch):
    """#3466/#3756: a slow first indexer attach must not delay the reply into a false 503."""
    import config_persistence
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    queued = []
    monkeypatch.setattr(hf._Repoint, "_spawn", staticmethod(queued.append))
    w, _, changed = _window(home)
    state = _call(w, op="library_add", path=str(home / "Films"), label="Movies")
    assert [f["label"] for f in state["library"]] == ["Movies"]
    assert changed == [] and len(queued) == 1  # indexer work deferred, config already saved
    _call(w, op="library_add", path=str(home / "Music"))
    assert len(queued) == 1  # coalesced onto the one pending drain
    queued[0]()
    assert len(changed) == 1 and [f.label for f in changed[0]] == ["Movies", "Music"]  # latest wins


def test_library_repoint_transient_failure_retries_without_terminal_log(home, monkeypatch):
    import config_persistence
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    logged = []
    monkeypatch.setattr(portal_repoint.error_log, "log", lambda *a, **k: logged.append(k.get("code")))
    calls = []

    def flaky(folders):
        calls.append(len(folders))
        if len(calls) == 1:
            raise RuntimeError("boom")

    w, _, _ = _window(home)
    w.on_library_folders_changed = flaky
    _call(w, op="library_add", path=str(home / "Films"))
    _call(w, op="library_add", path=str(home / "Music"))
    assert calls == [1, 1, 2] and logged == []
    assert hf.state({})["indexer"]["failed"] is False  # the later re-point recovered (#5579)


def test_library_repoint_failure_is_reported_in_folder_state(home, monkeypatch):
    import config_persistence
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    monkeypatch.setattr(portal_repoint.error_log, "log", lambda *a, **k: None)
    monkeypatch.setattr(hf, "_INDEXER_FAILED", False)

    def broken(folders):
        raise RuntimeError("boom")

    w, _, _ = _window(home)
    w.on_library_folders_changed = broken
    state = _call(w, op="library_add", path=str(home / "Films"))
    assert state["indexer"]["failed"] is True and "restart" in state["indexer"]["message"].lower()


def test_library_add_retry_of_applied_folder_is_success(home, monkeypatch):
    import config_persistence
    saves = []
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: saves.append(1))
    w, _, changed = _window(home)
    first = _call(w, op="library_add", path=str(home / "Films"), label="Movies")
    again = _call(w, op="library_add", path=str(home / "Films"), label="Movies")
    assert again["library"] == first["library"] and len(saves) == 1 and len(changed) == 1
    with pytest.raises(PortalRequestError):  # a different folder inside it is still refused
        _call(w, op="library_add", path=str(home / "Films" / "Action"))


def test_repoint_runs_on_the_shared_task_runtime_and_a_closed_runtime_frees_the_slot(home, monkeypatch):
    import task_runtime
    monkeypatch.undo()  # drop the autouse inline spawn: exercise the real runtime path
    logged = []
    monkeypatch.setattr(portal_repoint.error_log, "log", lambda *a, **k: logged.append(k.get("code")))
    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    ran, started = [], threading.Event()
    repoint = hf._Repoint(hf.report_indexer)

    def notify(folders):
        ran.append(folders)
        started.set()

    repoint.submit(notify, ["a"])
    # Shutdown cancels queued work rather than draining it: wait for the drain to
    # be running, then shutdown waits for it to finish.
    assert started.wait(10)
    assert runtime.shutdown(budget=5.0) and ran == [["a"]]
    repoint.submit(lambda folders: ran.append(folders), ["b"])  # closed runtime: dropped and logged
    assert ran == [["a"]] and logged == ["runtime.background_job_failed"]
    assert repoint._running is False


@pytest.mark.parametrize("cancel", ["shutdown", "scope"])
def test_a_repoint_cancelled_before_it_starts_frees_the_slot_and_is_logged(home, monkeypatch, cancel):
    """A cancelled drain used to leave ``_running`` set, silently ignoring every later edit (#9066)."""
    import task_runtime
    monkeypatch.undo()  # drop the autouse inline spawn: exercise the real runtime path
    logged = []
    monkeypatch.setattr(portal_repoint.error_log, "log", lambda *a, **k: logged.append(k.get("code")))
    runtime = task_runtime.Runtime(limits={"disk": 1})
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    release, busy = threading.Event(), threading.Event()
    blocker = runtime.submit("disk", runtime.scope(), lambda _scope: (busy.set(), release.wait(10)))
    assert busy.wait(10)
    scopes, new_scope = [], runtime.scope
    monkeypatch.setattr(runtime, "scope", lambda **kw: scopes.append(new_scope(**kw)) or scopes[-1])
    ran = []
    repoint = hf._Repoint(hf.report_indexer)
    repoint.submit(ran.append, ["a"])  # queued behind the blocker
    if cancel == "shutdown":
        runtime.shutdown(budget=0.0)  # cancels the queued future: it never runs
    else:
        scopes[0].cancel()  # the future runs, but the task is refused before the drain
    release.set()
    blocker.result(10)
    if cancel == "scope":  # one worker, FIFO: this runs after the refused drain finished
        runtime.submit("disk", new_scope(), lambda _scope: None).result(10)
    assert ran == [] and repoint._running is False and repoint._pending is None
    assert logged.count("runtime.background_job_failed") == 1
    repoint.submit(ran.append, ["b"])
    if cancel == "scope":
        runtime.submit("disk", new_scope(), lambda _scope: None).result(10)
        assert ran == [["b"]]
    else:
        assert logged.count("runtime.background_job_failed") == 2
    runtime.shutdown()


def test_repoint_failure_is_retried_a_bounded_number_of_times_then_stops(monkeypatch):
    monkeypatch.setattr(portal_repoint.error_log, "log", lambda *a, **k: None)
    calls = []

    def always(folders):
        calls.append(folders)
        raise RuntimeError("boom")

    repoint = hf._Repoint(hf.report_indexer)
    repoint.submit(always, ["a"], spawn=lambda target: target())
    assert len(calls) == 1 + hf._Repoint.RETRIES
    assert repoint._running is False and repoint._pending is None


def test_repoint_retry_succeeds_and_a_newer_edit_supersedes_the_retry(monkeypatch):
    monkeypatch.setattr(portal_repoint.error_log, "log", lambda *a, **k: None)
    seen = []
    repoint = hf._Repoint(hf.report_indexer)

    def fails_once_then_newer_edit(folders):
        seen.append(folders)
        if folders == ["old"]:
            repoint._pending = (fails_once_then_newer_edit, ["new"])  # edit arrived meanwhile
            raise RuntimeError("boom")

    repoint.submit(fails_once_then_newer_edit, ["old"], spawn=lambda target: target())
    assert seen == [["old"], ["new"]]  # the stale retry never replaces the newer folders


def test_repoint_success_runs_once_without_retry():
    seen = []
    repoint = hf._Repoint(hf.report_indexer)
    repoint.submit(lambda f: seen.append(f), ["a"], spawn=lambda target: target())
    assert seen == [["a"]]


def test_repoint_reports_terminal_outcomes_through_injected_callback(monkeypatch):
    monkeypatch.setattr(portal_repoint.error_log, "log", lambda *a, **k: None)
    outcomes = []
    repoint = hf._Repoint(outcomes.append)

    def broken(_folders):
        raise RuntimeError("indexer failed")

    def inline(target):
        target()

    repoint.submit(broken, ["a"], spawn=inline)
    assert outcomes == [True]
    repoint.submit(lambda _folders: None, ["b"], spawn=inline)
    assert outcomes == [True, False]
    repoint._abandon(RuntimeError("runtime closed"))
    assert outcomes == [True, False, True]
