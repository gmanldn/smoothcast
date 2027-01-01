"""Host-only diagnostics and release-notes routes (#2094)."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import portal_host_maintenance as hm


class _Handler:
    headers = {"Content-Type": "application/json"}

    def __init__(self, host=True):
        self.server = SimpleNamespace(session_key_is_host=lambda key: host,
                                      _session_key=lambda token: "k")
        self.sent = []
        self.errors = []

    def _authorized(self, *a, **k): return True
    def _throttle(self, *a, **k): return False
    def _cookie_token(self): return "t"
    def _send(self, status, payload): self.sent.append((status, payload))
    def _error(self, status, message): self.errors.append((status, message))


def test_guest_is_denied_diagnostics(monkeypatch):
    monkeypatch.setattr(hm, "write_diagnostics", lambda: (_ for _ in ()).throw(AssertionError("ran")))
    handler = _Handler(host=False)
    hm.diagnostics_response(handler)
    assert handler.errors == [(403, "Only the host computer can use this")] and not handler.sent


def test_host_diagnostics_reports_file_name_never_a_path(monkeypatch, tmp_path):
    import diagnose_bundle
    import paths
    saved = tmp_path / "smoothcast-diagnostics-1.json"
    monkeypatch.setattr(diagnose_bundle, "write_default", lambda root, dest: saved)
    monkeypatch.setattr(paths, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "home", lambda: tmp_path)
    handler = _Handler()
    hm.diagnostics_response(handler)
    (status, body), = handler.sent
    assert status == 200 and body["file"] == saved.name
    assert str(tmp_path) not in repr(body)


def test_diagnostics_write_failure_and_concurrency(monkeypatch, tmp_path):
    import diagnose_bundle
    import paths
    monkeypatch.setattr(paths, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "home", lambda: tmp_path)
    def boom(root, dest): raise OSError(13, "denied", "/secret/path")
    monkeypatch.setattr(diagnose_bundle, "write_default", boom)
    failed = hm.write_diagnostics()
    assert failed["status"] == 500 and "/secret" not in failed["error"]
    assert hm._write_lock.acquire(blocking=False)
    try:
        assert hm.write_diagnostics()["status"] == 409
    finally:
        hm._write_lock.release()


def test_first_status_read_starts_a_check_only_while_the_runner_is_idle(monkeypatch):
    import portal_update_http as http
    import task_runtime
    # The coalescer is bypassed under the suite-wide test context; this exercises it for real (#2285).
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    started = []

    class Runtime:
        def scope(self, **_kw): return "scope"
        def submit(self, lane, scope, fn, *a):
            started.append((lane, fn(None)))

    monkeypatch.setattr(task_runtime, "shared", lambda: Runtime())
    monkeypatch.setattr(hm, "release_notes", lambda: [])
    monkeypatch.setattr(hm, "link_setup_status", lambda: {})
    runs = []
    state = {"state": "idle"}

    class Runner:
        def snapshot(self): return dict(state)
        def check(self):
            runs.append(1)
            return {}

    class H(_Handler):
        client_address = ("192.168.1.9", 1)
        def __init__(self):
            super().__init__(False)
            self.server.update_runner = Runner()
        def _body(self): return {}

    assert http.route(H(), "GET", "/api/update") and len(runs) == 1
    state["state"] = "checking"
    assert http.route(H(), "GET", "/api/update") and len(runs) == 1, "a runner mid-check is not started again"


def test_update_route_serves_notes_and_routes_diagnostics(monkeypatch):
    import portal_update_http as http
    monkeypatch.setattr(hm, "release_notes", lambda: ["Faster seeks"])
    monkeypatch.setattr(hm, "write_diagnostics", lambda: {"ok": True, "status": 200, "file": "f.json"})

    class H(_Handler):
        client_address = ("192.168.1.9", 1)
        def __init__(self, body, host=True):
            super().__init__(host)
            self.server.update_runner = SimpleNamespace(snapshot=lambda: {"state": "idle"})
            self._b = body
        def _body(self): return self._b

    get = H({}, host=False)
    assert http.route(get, "GET", "/api/update")
    assert get.sent[0][1]["notes"] == ["Faster seeks"]
    # A paired guest sees the status in plain words but is never offered an action (#2285).
    home = get.sent[0][1]["home"]
    assert home["state"] == "idle" and home["headline"] and home["action"] is None
    # The host session (#3429 headless wiring) is offered the check.
    host_get = H({})
    assert http.route(host_get, "GET", "/api/update")
    assert host_get.sent[0][1]["home"]["action"] == "check"
    ok = H({"action": "diagnostics"})
    assert http.route(ok, "POST", "/api/update") and ok.sent == [(200, {"ok": True, "file": "f.json"})]
    denied = H({"action": "diagnostics"}, host=False)
    assert http.route(denied, "POST", "/api/update") and denied.errors[0][0] == 403


def test_update_route_carries_install_block_with_update_settings(monkeypatch):
    import portal_update_http as http
    monkeypatch.setattr(hm, "release_notes", lambda: [])
    monkeypatch.setattr(http, "_config", lambda handler: {
        "update_channel": "main", "check_release_updates": True})

    class H(_Handler):
        client_address = ("192.168.1.9", 1)
        def __init__(self):
            super().__init__(False)
            self.server.update_runner = SimpleNamespace(snapshot=lambda: {"state": "current"})
        def _body(self): return {}

    get = H()
    assert http.route(get, "GET", "/api/update")
    install = get.sent[0][1]["install"]
    assert install["settings"] == {"channel": "main", "check_release_updates": True,
                                   "channels": ["develop", "main"]}
    assert isinstance(install["available"], bool)
    if install["available"]:
        assert install["headline"] and isinstance(install["restart_needed"], bool)


def test_link_setup_is_host_only_single_flight_and_reports_without_paths(monkeypatch):
    import link_setup

    started = []
    monkeypatch.setattr(link_setup.link_provision, "unsupported_reason", lambda: "")
    monkeypatch.setattr(link_setup, "start_setup", lambda cb: started.append(cb))
    hm._link.update(state="idle", message="")
    guest = _Handler(host=False)
    hm.link_setup_response(guest)
    assert guest.errors[0][0] == 403 and not started
    host = _Handler()
    refreshed = []
    host.server.refresh_link_readiness = lambda: refreshed.append(True)
    hm.link_setup_response(host)
    assert host.sent == [(202, {"ok": True, "state": "running"})] and len(started) == 1
    assert refreshed == []
    again = _Handler()
    hm.link_setup_response(again)
    assert again.errors[0][0] == 409 and len(started) == 1
    started[0](True, "Qualified search tools: curl.")
    assert hm.link_setup_status()["state"] == "ok"
    assert refreshed == [True]
    hm._link.update(state="idle", message="")


def test_link_setup_unsupported_platform_is_refused(monkeypatch):
    import link_setup

    monkeypatch.setattr(link_setup.link_provision, "unsupported_reason", lambda: "bwrap is missing")
    hm._link.update(state="idle", message="")
    handler = _Handler()
    hm.link_setup_response(handler)
    assert handler.errors == [(409, "Not available here: bwrap is missing.")]


def test_console_is_host_only_redacted_bounded_and_coalesced(monkeypatch):
    import console_log
    log = console_log.ConsoleLog(clock=lambda: 1000.0)
    monkeypatch.setattr(console_log, "_SHARED", log)
    guest = _Handler(host=False)
    guest._body_cache = {}
    hm.console_response(guest)
    assert guest.errors == [(403, "Only the host computer can use this")] and not guest.sent
    log.add("Cast failed: [Errno 2] No such file: '/home/me/My Film.mkv' via http://192.168.1.5:8009/x?token=abc")
    log.add("Retry")
    log.add("Retry")
    for n in range(300):
        log.add(f"line {n}")
    host = _Handler()
    host._body_cache = {"since": "bad"}
    hm.console_response(host)
    (status, body), = host.sent
    assert status == 200 and len(body["lines"]) == console_log.VISIBLE_LINES
    assert body["lines"][-1]["text"].endswith("line 299")
    blob = repr(host.sent)
    assert "/home" not in blob and "My Film" not in blob and "192.168" not in blob and "token=abc" not in blob
    log2 = console_log.ConsoleLog()
    log2.add("Cast failed: [Errno 2] No such file: '/home/me/My Film.mkv' via http://192.168.1.5:8009/x?token=abc")
    text = log2.snapshot()["lines"][0]["text"]
    assert "/home" not in text and "192.168" not in text and "http" not in text and "abc" not in text
    assert "Preflight/cast ok" == console_log.redact("Preflight/cast ok")
    assert console_log.redact(r"Cannot open C:\Users\me\v.mkv failed") == "Cannot open [path]"
    assert console_log.redact("No such file: /home/me/My Videos/Film.mkv") == "No such file: [path]"


def test_console_repeats_coalesce_and_clear_bumps_revision():
    import console_log
    log = console_log.ConsoleLog(clock=lambda: 5.0)
    for _ in range(3):
        log.add("Retry")
    snap = log.snapshot()
    assert [(r["text"], r["count"]) for r in snap["lines"]] == [("Retry", 3)]
    assert console_log.format_line(snap["lines"][0]).endswith("Retry (x3)")
    log.clear()
    assert log.snapshot(snap["revision"])["lines"] == [] and log.snapshot()["revision"] > snap["revision"]


def test_panel_exposes_stable_console_ids_and_action_is_routed():
    html = hm.panel_html()
    for ident in ("hostConsole", "hostConsoleLog", "hostConsoleEmpty", "hostConsoleRefresh"):
        assert f'id="{ident}"' in html
    assert hm.ACTIONS["console"] == "console_response" and hasattr(hm, "console_response")


def test_signal_meter_is_host_only_clamped_and_goes_stale(monkeypatch):
    import signal_meter_log as sm
    now = [100.0]
    meter = sm.SignalMeter(clock=lambda: now[0])
    monkeypatch.setattr(sm, "_SHARED", meter)
    guest = _Handler(host=False)
    hm.signal_response(guest)
    assert guest.errors == [(403, "Only the host computer can use this")] and not guest.sent
    host = _Handler()
    hm.signal_response(host)
    assert host.sent[0][1]["active"] is False and host.sent[0][1]["levels"] is None
    sample = SimpleNamespace(in_l=-20.04, in_r=-18.0, out_l=-9.0, out_r=float("nan"), x=1)
    meter.publish(sample, "Local preview   Dialogue")
    snap = meter.snapshot()
    assert snap["active"] and snap["hint"] == "Local preview Dialogue"
    assert snap["levels"] == {"in_l": -20.0, "in_r": -18.0, "out_l": -9.0, "out_r": -60.0,
                              "master": -9.0, "gain": 9.0}
    meter.publish(SimpleNamespace(in_l=-99, in_r=-99, out_l=40, out_r=0), "")
    assert meter.snapshot()["levels"]["in_l"] == -60.0 and meter.snapshot()["levels"]["out_l"] == 6.0
    now[0] += sm.STALE_AFTER + 0.1
    assert meter.snapshot()["active"] is False and meter.snapshot()["hint"] == ""
    meter.publish(sample)
    meter.publish(None)
    assert meter.snapshot()["levels"] is None


def test_panel_exposes_signal_meter_and_action_is_routed():
    html = hm.panel_html()
    for ident in ("hostSignal", "hostSignalBars", "hostSignalHint"):
        assert f'id="{ident}"' in html
    assert hm.ACTIONS["signal"] == "signal_response"


def test_folders_and_playback_answer_civilly_when_the_owner_returns_no_mapping():
    """A non-mapping owner result is one polite 500, never an unhandled TypeError."""
    for answer in (hm.folders_response, hm.playback_response):
        handler = _Handler()
        handler._body_cache = {"op": "state"}
        handler.server.dispatch = lambda _op, _payload: "accepted"
        answer(handler)
        assert handler.sent == []
        assert handler.errors == [(500, "SmoothCast could not read that setting just now.")]


def test_a_loaded_playlist_drops_entries_outside_the_browsable_folders(tmp_path, monkeypatch):
    """Only files the host can browse reach the queue; the rest count as skipped (#9272)."""
    import portal_host_folders as hf
    home, elsewhere = tmp_path / "home", tmp_path / "elsewhere"
    home.mkdir()
    elsewhere.mkdir()
    monkeypatch.setattr(hf.paths, "home", lambda: home)
    monkeypatch.setattr(hf, "_MOUNT_ROOTS", ())
    if os.name == "nt":   # every existing drive is browsable there, so nothing would be outside
        monkeypatch.setattr(hf, "roots", lambda: [hf.Path(os.path.realpath(home))])
    inside, outside = home / "inside.mp4", elsewhere / "outside.mp4"
    inside.write_bytes(b"x")
    outside.write_bytes(b"x")
    entries = [inside, outside, home / "missing.mp4"]
    if os.name == "posix":   # a link inside home does not make its target browsable
        link = home / "linked"
        link.symlink_to(elsewhere, target_is_directory=True)
        (elsewhere / "second.mp4").write_bytes(b"x")
        entries.append(link / "second.mp4")
    playlist = home / "films.m3u8"
    playlist.write_text("\n".join(map(str, entries)) + "\n", encoding="utf-8")
    handler, sent = _Handler(), []
    handler._body_cache = {"op": "playlist_load", "path": str(playlist)}
    handler.server.dispatch = lambda op, payload: sent.append((op, payload)) or {"playlist": {}}
    hm.playback_response(handler)
    assert handler.errors == [] and handler.sent == [(200, {"ok": True, "playlist": {}})]
    (op, payload), = sent
    assert op == "host_playback" and payload["op"] == "playlist_load"
    assert [os.path.realpath(p) for p in payload["items"]] == [os.path.realpath(inside)]
    assert payload["skipped"] == len(entries) - 1


def test_folders_response_splats_a_mapping_and_keeps_owner_refusals():
    from portal_errors import PortalRequestError

    handler = _Handler()
    handler._body_cache = {"op": "state"}
    handler.server.dispatch = lambda _op, _payload: {"library": []}
    hm.folders_response(handler)
    assert handler.sent == [(200, {"ok": True, "library": []})]

    def refuse(_op, _payload):
        raise PortalRequestError(403, "Only the host computer can change folders")

    refused = _Handler()
    refused._body_cache = {"op": "library_add"}
    refused.server.dispatch = refuse
    hm.folders_response(refused)
    assert refused.sent == []
    assert refused.errors == [(403, "Only the host computer can change folders")]



def test_manual_check_route_reports_real_admission(monkeypatch):
    import portal_update_http as http
    import portal_update_status as status

    class H(_Handler):
        client_address = ("192.168.1.9", 1)
        def __init__(self, host=True):
            super().__init__(host)
            self.server.update_runner = SimpleNamespace(snapshot=lambda: {"state": "deferred"})
        def _body(self): return {"action": "check"}

    for admission, expected in (("scheduled", 202), ("in_progress", 202),
                                ("overdue", 409), ("ineligible", 409), ("unavailable", 503)):
        monkeypatch.setattr(status, "request_check", lambda *a, admission=admission, **k: admission)
        handler = H()
        assert http.route(handler, "POST", "/api/update")
        (code, body), = handler.sent
        assert code == expected and body["ok"] is (expected == 202)
        assert body["check_admission"] == admission
        if expected != 202:
            assert body["message"]
    def forbidden(*a, **k):
        raise AssertionError("guest attempted check")
    monkeypatch.setattr(status, "request_check", forbidden)
    guest = H(host=False)
    assert http.route(guest, "POST", "/api/update")
    assert guest.errors[0][0] == 403


def test_diagnostics_preview_is_host_only_bounded_and_redacted(monkeypatch, tmp_path):
    import attempt_log
    import diagnostics_preview
    import paths
    monkeypatch.setattr(paths, "cache_dir", lambda: tmp_path)
    a = attempt_log.begin(tmp_path, argv=["ffmpeg", "-i", "/home/zed/private.mkv"], plan_reason="x")
    a.write("stderr.txt", "open /home/zed/private.mkv token=SYNTHSECRET9")
    a.finish("failed", "exit 1")
    guest = _Handler(host=False)
    hm.diagnostics_preview_response(guest)
    assert guest.errors == [(403, "Only the host computer can use this")] and not guest.sent
    # The bundle size depends on the machine (a Windows runner's environment alone can pass the
    # default cap), so "not truncated" is asserted against a cap no bundle reaches.
    monkeypatch.setattr(diagnostics_preview, "PREVIEW_MAX_CHARS", 10_000_000)
    host = _Handler()
    hm.diagnostics_preview_response(host)
    (status, body), = host.sent
    assert status == 200 and body["truncated"] is False
    assert "zed" not in body["text"] and "SYNTHSECRET9" not in body["text"]
    assert not list(tmp_path.glob("smoothcast-diagnostics-*"))
    monkeypatch.setattr(diagnostics_preview, "PREVIEW_MAX_CHARS", 50)
    small = _Handler()
    hm.diagnostics_preview_response(small)
    assert len(small.sent[0][1]["text"]) == 50 and small.sent[0][1]["truncated"] is True


def test_diagnostics_preview_failure_hides_detail(monkeypatch, tmp_path):
    import diagnostics_preview
    import paths
    monkeypatch.setattr(paths, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(diagnostics_preview, "preview_default",
                        lambda root: (_ for _ in ()).throw(RuntimeError("/secret/path")))
    handler = _Handler()
    hm.diagnostics_preview_response(handler)
    assert handler.errors == [(500, "Could not prepare the diagnostics preview")]


def test_preview_route_rejects_guest_and_serves_host_through_update_route(monkeypatch):
    import portal_update_http as http
    monkeypatch.setattr(hm, "release_notes", lambda: [])
    import diagnostics_preview
    monkeypatch.setattr(diagnostics_preview, "preview_default", lambda root: {"text": "{}", "truncated": False})

    class H(_Handler):
        client_address = ("192.168.1.9", 1)
        def __init__(self, body, host=True):
            super().__init__(host)
            self.server.update_runner = SimpleNamespace(snapshot=lambda: {"state": "idle"})
            self._b = body
        def _body(self): return self._b

    denied = H({"action": "diagnostics_preview"}, host=False)
    assert http.route(denied, "POST", "/api/update") and denied.errors[0][0] == 403 and not denied.sent
    ok = H({"action": "diagnostics_preview"})
    assert http.route(ok, "POST", "/api/update") and ok.sent[0][0] == 200 and ok.sent[0][1]["text"] == "{}"


_PREVIEW_HARNESS = r"""
const assert=require("node:assert/strict");
const els={};
const mk=id=>{const e={id,hidden:id.endsWith("Text"),disabled:false,listeners:{},_t:"",innerHTML:undefined};
  Object.defineProperty(e,"textContent",{get(){return this._t},set(v){this._t=String(v)}});
  e.addEventListener=(n,f)=>{e.listeners[n]=f};return e};
for(const id of ["hostDiagnosticsPreview","hostDiagnosticsPreviewText","hostDiagnosticsPreviewNote"])els[id]=mk(id);
global.document={getElementById:id=>els[id]||null};
const calls=[];let reply,release;
global.post=(url,body)=>{calls.push([url,body]);return new Promise((ok,no)=>{release=()=>reply instanceof Error?no(reply):ok(reply)})};
__SCRIPT__
const b=els.hostDiagnosticsPreview,out=els.hostDiagnosticsPreviewText,note=els.hostDiagnosticsPreviewNote;
(async()=>{
  reply={text:"{\"a\": \"<b>x</b>\"}",truncated:true,note:"Media paths and tokens are removed."};
  const run=b.listeners.click();
  assert.equal(b.disabled,true,"disabled while the request is in flight");
  b.listeners.click();assert.equal(calls.length,1,"no second request while busy");
  release();await run;
  assert.deepEqual(calls[0],["/api/update",{action:"diagnostics_preview"}]);
  assert.equal(out.textContent,reply.text);assert.equal(out.hidden,false);assert.equal(out.innerHTML,undefined,"text only, never markup");
  assert.match(note.textContent,/Shortened/);assert.match(note.textContent,/tokens are removed/);assert.equal(b.disabled,false);
  reply={text:"short",truncated:false,note:"n"};
  const r2=b.listeners.click();release();await r2;
  assert.doesNotMatch(note.textContent,/Shortened/);
  reply=new Error("/home/me/secret/path failed");
  const r3=b.listeners.click();release();await r3;
  assert.equal(out.hidden,true);assert.equal(out.textContent,"");
  assert.equal(note.textContent,"Could not prepare the diagnostics preview.");assert.equal(b.disabled,false);
})().then(()=>console.log("OK"),e=>{console.error(e);process.exit(1)});
"""


def test_panel_has_a_preview_button_and_no_copy_or_download():
    import re
    html = hm.panel_html()
    for ident in ("hostDiagnosticsPreview", "hostDiagnosticsPreviewText", "hostDiagnosticsPreviewNote"):
        assert f'id="{ident}"' in html
    assert hm.PREVIEW_SCRIPT in html
    assert "__PREVIEW_SCRIPT__" not in html
    assert 'role="status"' in html.split('id="hostDiagnosticsPreviewNote"')[1][:60]
    block = html.split('<strong>Save diagnostics bundle</strong>')[1].split("</div>")[0] + hm.PREVIEW_SCRIPT
    assert not re.search(r"clipboard|download|Blob|createObjectURL|innerHTML", block, re.I)


def test_preview_button_posts_shows_text_only_and_reports_failure_plainly(tmp_path):
    import shutil
    import subprocess
    import pytest
    if not shutil.which("node"):
        pytest.skip("requires Node.js")
    script = tmp_path / "t.js"
    script.write_text(_PREVIEW_HARNESS.replace("__SCRIPT__", hm.PREVIEW_SCRIPT))
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "OK" in done.stdout


def test_peer_setup_is_explicit_host_only_and_single_flight(monkeypatch):
    import link_setup

    started = []
    monkeypatch.setattr(link_setup.link_provision, "unsupported_reason", lambda *, peer=False: "")
    monkeypatch.setattr(link_setup, "start_setup", lambda cb, *, peer=False: started.append((cb, peer)))
    hm._link.update(state="idle", message="")
    try:
        guest = _Handler(host=False)
        guest._body_cache = {"peer": True}
        hm.link_setup_response(guest)
        assert guest.errors[0][0] == 403 and not started
        host = _Handler()
        host._body_cache = {"peer": "true"}
        hm.link_setup_response(host)
        assert host.errors[0][0] == 400 and not started
        host._body_cache = {"peer": True}
        hm.link_setup_response(host)
        assert host.sent == [(202, {"ok": True, "state": "running"})]
        assert len(started) == 1 and started[0][1] is True
        again = _Handler()
        again._body_cache = {"peer": True}
        hm.link_setup_response(again)
        assert again.errors[0][0] == 409 and len(started) == 1
        started[0][0](False, "BitTorrent worker qualification incomplete: aria2c.")
        assert hm.link_setup_status()["state"] == "failed"
    finally:
        hm._link.update(state="idle", message="")


def test_peer_setup_missing_native_prerequisites_does_not_start(monkeypatch):
    import link_setup

    monkeypatch.setattr(link_setup.link_provision, "unsupported_reason",
                        lambda *, peer=False: "install slirp4netns" if peer else "")
    monkeypatch.setattr(link_setup, "start_setup", lambda *a, **k: (_ for _ in ()).throw(AssertionError("started")))
    handler = _Handler()
    handler._body_cache = {"peer": True}
    hm.link_setup_response(handler)
    assert handler.errors == [(409, "BitTorrent setup unavailable: install slirp4netns.")]


def test_peer_setup_success_reports_actual_room_readiness(monkeypatch):
    import link_setup

    started = []
    monkeypatch.setattr(link_setup.link_provision, "unsupported_reason", lambda *, peer=False: "")
    monkeypatch.setattr(link_setup, "start_setup", lambda cb, *, peer=False: started.append(cb))
    try:
        for kinds, capabilities, expected in (
            (("magnet",), {"magnet": True}, "available in this room"),
            (("magnet",), {"magnet": False}, "downloads are not available"),
            (("magnet",), None, "downloads are not available"),
            (("youtube",), {"magnet": False}, "Owner permission is off"),
            (None, None, "readiness could not be confirmed"),
        ):
            hm._link.update(state="idle", message="")
            host = _Handler()
            host._body_cache = {"peer": True}
            server = host.server
            server.link_readiness_provider = SimpleNamespace(kinds=kinds) if kinds is not None else None
            jobs = SimpleNamespace(capabilities=lambda capabilities=capabilities: capabilities) if capabilities is not None else None
            server.link_jobs = jobs
            refreshed = []
            server.refresh_link_readiness = lambda refreshed=refreshed: refreshed.append(True)
            hm.link_setup_response(host)
            assert host.sent == [(202, {"ok": True, "state": "running"})]
            started.pop()(True, "Isolation qualified.")
            status = hm.link_setup_status()
            assert status["state"] == "ok" and expected in status["message"]
            assert refreshed == [True] and server.link_jobs is jobs
            assert server.link_readiness_provider is None or server.link_readiness_provider.kinds == kinds
    finally:
        hm._link.update(state="idle", message="")


def test_peer_setup_checks_readiness_after_refresh_and_redacts_refresh_failure(monkeypatch):
    import link_setup

    started = []
    monkeypatch.setattr(link_setup.link_provision, "unsupported_reason", lambda *, peer=False: "")
    monkeypatch.setattr(link_setup, "start_setup", lambda cb, *, peer=False: started.append(cb))
    host = _Handler()
    host._body_cache = {"peer": True}
    server = host.server
    server.link_readiness_provider = SimpleNamespace(kinds=("magnet",))
    server.link_jobs = None
    try:
        hm._link.update(state="idle", message="")
        server.refresh_link_readiness = lambda: setattr(
            server, "link_jobs", SimpleNamespace(capabilities=lambda: {"magnet": True}))
        hm.link_setup_response(host)
        started.pop()(True, "Isolation qualified.")
        assert hm.link_setup_status()["message"] == "BitTorrent worker qualified and available in this room."

        def broken_refresh():
            raise RuntimeError("/private/host/path")

        server.refresh_link_readiness = broken_refresh
        hm.link_setup_response(host)
        started.pop()(True, "Isolation qualified.")
        status = hm.link_setup_status()
        assert status["state"] == "failed"
        assert status["message"] == "Isolation qualified but room worker refresh failed. Retry setup."
        assert "/private" not in status["message"]
    finally:
        hm._link.update(state="idle", message="")


def _finish_setup(monkeypatch, on_ready):
    import link_setup

    started = []
    monkeypatch.setattr(link_setup.link_provision, "unsupported_reason", lambda: "")
    monkeypatch.setattr(link_setup, "start_setup", lambda cb: started.append(cb))
    hm._link.update(state="idle", message="")
    assert hm.start_link_setup(on_ready)["status"] == 202
    started[0](True, "Qualified search tools: curl.")
    status = hm.link_setup_status()
    hm._link.update(state="idle", message="")
    return status


def test_link_setup_reports_actual_room_readiness(monkeypatch):
    import link_ubuntu_limit
    monkeypatch.setattr(link_ubuntu_limit, "namespace_block", lambda: "")  # hosted CI is Ubuntu
    for state, needle in (("ready", "can now download"), ("owner_off", "off in Settings"),
                          ("restart_needed", "Restart SmoothCast"), ("search_only", "search only")):
        status = _finish_setup(monkeypatch, lambda s=state: s)
        assert status["state"] == "ok" and needle in status["message"], state
    missing = _finish_setup(monkeypatch, None)
    assert missing["state"] == "ok" and "Restart SmoothCast" in missing["message"]

    def boom():
        raise RuntimeError("/secret/path")
    failed = _finish_setup(monkeypatch, boom)
    assert failed["state"] == "failed" and "secret" not in failed["message"]


def test_settings_name_missing_download_tools_before_any_setup_is_tried(monkeypatch):
    """An updated install said nothing here until the setup button was pressed (#9905)."""
    import link_diagnostics
    import link_provision
    import link_ubuntu_limit
    monkeypatch.setattr(link_ubuntu_limit, "namespace_block", lambda: "")
    monkeypatch.setattr(link_provision, "unsupported_reason", lambda: "")
    monkeypatch.setattr(link_diagnostics, "download_tools_notice", lambda: "Magnet downloads need aria2.")
    monkeypatch.setattr(hm, "_link", {"state": "idle", "message": ""})
    status = hm.link_setup_status()
    assert status["message"] == "Magnet downloads need aria2."
    assert status["state"] == "idle" and status["supported"] and status["peer_supported"]
    monkeypatch.setattr(link_diagnostics, "download_tools_notice", lambda: "")
    assert hm.link_setup_status()["message"] == ""


def test_ubuntu_that_refuses_downloads_is_not_offered_the_bittorrent_setup(monkeypatch):
    """The button, its refusal and the search result name one limit and no retry (#9905)."""
    import link_setup
    import link_ubuntu_limit
    provision = link_setup.link_provision

    monkeypatch.setattr(link_ubuntu_limit, "namespace_block", lambda: "downloads")
    monkeypatch.setattr(provision.sys, "platform", "linux")
    which = provision.shutil.which  # bubblewrap is here, so the limit is the only thing in the way
    monkeypatch.setattr(provision.shutil, "which",
                        lambda name, *a, **k: "/usr/bin/bwrap" if name == "bwrap" else which(name, *a, **k))
    monkeypatch.setattr(link_setup, "start_setup", lambda *a, **k: (_ for _ in ()).throw(AssertionError("started")))
    hm._link.update(state="idle", message="")
    limit = link_ubuntu_limit.namespace_block_text("downloads")
    status = hm.link_setup_status()
    assert status["peer_supported"] is False and status["message"].startswith("Ubuntu's AppArmor setting")
    assert hm.start_link_setup(peer=True)["error"] == f"BitTorrent setup unavailable: {limit}."
    for state in ("search_only", "ready"):
        status = _finish_setup(monkeypatch, lambda state=state: state)
        assert status["message"].endswith(limit + ".") and "retry" not in status["message"]
    assert "peerButton.disabled=linkButton.disabled||d.link_setup.peer_supported===false" in Path(hm.__file__).read_text(encoding="utf-8")
