"""Small top-right update button (#3987): states, glow, auto roll-over, cast wait."""
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import portal_page_css
import portal_page_js
import update_js_slice
import portal_update_runner


@pytest.fixture
def gate(monkeypatch):
    import update_admission
    shared = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", shared)
    return shared


def _runner(busy, calls, *, clock=None, scope=None):
    snap = {"state": "available"} if scope is None else {"state": "available", "restart_scope": scope}
    inner = SimpleNamespace(tip="c" * 40, check=lambda: None, snapshot=lambda: dict(snap))
    kw = {"clock": clock} if clock else {"min_uptime": 0}
    return portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=busy, bounce=lambda tip: calls.append(tip) or True,
        quit_app=lambda: calls.append("quit"), **kw)


def test_equivalent_update_during_cast_publishes_receipt_without_bounce(gate):
    calls, applied = [], []
    tip = "c" * 40
    inner = SimpleNamespace(
        tip=tip, check=lambda: None,
        snapshot=lambda: {"state": "current" if applied else "available"},
    )

    def settle(candidate):
        assert candidate == tip
        applied.append(candidate)
        return True

    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=lambda: True,
        bounce=lambda _: calls.append("bounce"), quit_app=lambda: calls.append("quit"),
        prepare=lambda _: calls.append("prepare"), settle=settle,
    )
    for _ in range(2):
        assert runner.check()["state"] == "current"
    assert applied == [tip] and calls == []


@pytest.mark.parametrize("error", [False, True])
def test_failed_silent_proof_cannot_restart_an_active_cast(gate, error):
    calls = []
    runner = _runner(lambda: True, calls)

    def settle(tip):
        calls.append(("proof", tip))
        if error:
            raise OSError("proof unavailable")
        return False

    runner._settle = settle
    assert runner.check()["state"] == "deferred"
    assert runner.apply()["restarted"] is False
    assert calls == [("proof", runner.runner.tip)] * 2


def test_persistent_check_cannot_replace_candidate_during_preparation(gate):
    import threading

    first, second = "a" * 40, "b" * 40
    calls, results, errors = [], [], []
    preparing, continue_install = threading.Event(), threading.Event()
    inner = SimpleNamespace(tip=None, snapshot=lambda: {"state": "available"})

    def discover():
        inner.tip = first if inner.tip is None else second
        calls.append(("discover", inner.tip))

    def prepare(tip):
        calls.append(("prepare", tip))
        preparing.set()
        assert continue_install.wait(5)
        return True

    inner.check = discover
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=lambda: False, min_uptime=0, prepare=prepare,
        bounce=lambda tip: calls.append(("bounce", tip)) or True,
        quit_app=lambda: calls.append(("quit", None)),
    )

    def background():
        try:
            results.append(runner.check())
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=background)
    worker.start()
    try:
        assert preparing.wait(5)
        runner.check()
        assert runner.apply()["restarted"] is False
        assert inner.tip == first
    finally:
        continue_install.set()
        worker.join(5)
    assert not worker.is_alive() and not errors
    assert results[0]["state"] == "restarting"
    assert calls == [("discover", first), ("prepare", first), ("bounce", first), ("quit", None)]


def test_idle_host_rolls_over_without_any_click(gate):
    calls = []
    runner = _runner(lambda: False, calls)
    assert runner.check()["state"] == "restarting"  # no apply() call was needed
    assert calls == ["c" * 40, "quit"]
    assert runner.snapshot()["needs_restart"] is True


def _prepared_runner(busy, calls, prepare):
    inner = SimpleNamespace(tip="c" * 40, check=lambda: None, snapshot=lambda: {"state": "available"})
    return portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=busy, bounce=lambda tip: calls.append("bounce") or True,
        quit_app=lambda: calls.append("quit"), min_uptime=0, prepare=prepare)


def test_preparation_runs_before_the_bounce_while_the_old_daemon_serves(gate):
    calls = []
    runner = _prepared_runner(lambda: False, calls, lambda tip: calls.append("prepare") or True)
    assert runner.check()["state"] == "restarting"
    assert calls == ["prepare", "bounce", "quit"]


def test_failed_preparation_never_bounces_and_retries_later(gate):
    calls, ok = [], [False]
    runner = _prepared_runner(lambda: False, calls, lambda tip: calls.append("prepare") or ok[0])
    assert runner.check()["state"] == "deferred"
    assert calls == ["prepare"]  # no bounce, no quit
    ok[0] = True
    assert runner.check()["state"] == "restarting"
    assert calls == ["prepare", "prepare", "bounce", "quit"]


def test_preparation_is_idle_only_and_done_once_per_candidate(gate):
    calls, busy = [], [True]
    runner = _prepared_runner(lambda: busy[0], calls, lambda tip: calls.append("prepare") or True)
    runner.check()
    assert calls == []  # casting: no preparation work competes with playback, no bounce
    busy[0] = False
    runner.check()
    assert calls == ["prepare", "bounce", "quit"]


def test_preparation_error_is_contained(gate):
    calls = []

    def boom(tip):
        raise RuntimeError("disk")
    runner = _prepared_runner(lambda: False, calls, boom)
    assert runner.check()["state"] == "deferred" and calls == []


def test_casting_waits_and_reports_casting(gate):
    calls, busy = [], [True]
    runner = _runner(lambda: busy[0], calls)
    snap = runner.check()
    assert snap["state"] == "deferred" and snap["casting"] is True and snap["needs_restart"] is True
    assert snap["auto_restart"] is True
    result = runner.apply(confirmed=True)  # the click never interrupts a live cast (#3989 pending)
    assert result["restarted"] is False and result["armed"] is True and not calls
    assert "playback is not interrupted" in result["message"]
    assert runner.snapshot()["restart_armed"] is True
    busy[0] = False
    assert runner.check()["state"] == "restarting"  # the armed restart needs no second click
    assert calls == ["c" * 40, "quit"]


def test_unreadable_busy_probe_counts_as_casting(gate):
    def broken():
        raise RuntimeError("probe failed")
    calls = []
    runner = _runner(broken, calls)
    snap = runner.check()
    assert snap["state"] == "deferred" and snap["casting"] is True and not calls


def test_two_minute_spacing_holds_for_clicks_too(gate):
    now, calls = [0.0], []
    runner = _runner(lambda: False, calls, clock=lambda: now[0])
    now[0] = 119.0
    assert runner.check()["state"] == "deferred" and runner.snapshot()["casting"] is False
    assert runner.apply()["restarted"] is False and not calls
    now[0] = 120.0
    assert runner.check()["state"] == "restarting"


def test_no_restart_scope_and_other_states_report_no_restart(gate):
    runner = _runner(lambda: True, [], scope="none")
    assert runner.check()["needs_restart"] is False
    current = portal_update_runner.PersistentStageRunner(
        SimpleNamespace(snapshot=lambda: {"state": "current"}, check=lambda: None), lambda: True)
    assert current.snapshot()["needs_restart"] is False and current.snapshot()["casting"] is False


# Retain historical test identity for CI2; owner superseded the orange shell/glow.
def test_glow_uses_warn_token_and_honours_motion_and_contrast():
    css = portal_page_css.CSS
    assert "scUpdateGlow" not in css
    assert '#appBar #updateBtn[data-status-tone="warn"]::after' in css
    assert "width:11.25rem;max-width:100%;min-width:44px" in css
    assert "#appBar{--masthead-action-h:48px}" in css
    assert ("#appBar :is(#homeButton,#projectHeaderEdit,#projectHeaderSelect,#updateBtn)"
            "{box-sizing:border-box;height:var(--masthead-action-h);min-height:var(--masthead-action-h);"
            "max-height:var(--masthead-action-h)}") in css
    assert "#appBar #updateBtn:focus-visible{outline:3px solid var(--button-focus)" in css
    assert "#appBar #updateBtn::before{content:attr(data-build)}" in css
    assert "#appBar #updateBtn::after{content:attr(data-status-detail)}" in css


HARNESS = """
const assert=require("node:assert/strict");
const attrs={};
const btn={hidden:true,disabled:false,dataset:{},addEventListener(_e,fn){this.click=fn},
  setAttribute(k,v){attrs[k]=v},removeAttribute(k){delete attrs[k]}};
const line={hidden:true,dataset:{}};
const dashboard={hidden:true},login={hidden:true};
const document={hidden:false,getElementById:id=>id==="updateBtn"?btn:id==="dashboard"?dashboard:id==="login"?login:line,addEventListener(){}};
const events=[];
const window={addEventListener(){},scSaveDrafts(){events.push("drafts")},scBootShow(){events.push("splash")},
  scBootReady(){events.push("ready")}},clientHeaders={};
let csrf="paired",stalePage=false;
const reloadForChangedBuild=()=>false,showError=()=>{};
let payload=null,applied=null,sent=[];
const fetch=async()=>({ok:true,json:async()=>payload});
const post=async(path,body)=>{sent.push(body);if(applied instanceof Error)throw applied;return applied};
let waits=0,back=null;
async function scReloadWhenBack(callback){waits++;back=callback}
const setInterval=()=>1,clearInterval=()=>{};
let now=100000;Date.now=()=>now;
BLOCK
const base={ok:true,can_start:true,home:{state:"current",headline:"Up to date",action:"check"}};
async function tick(extra){payload={...base,...extra};now+=60001;window.updateTick();await new Promise(setImmediate)}
(async()=>{
  // idle: small and quiet
  await tick({state:"current"});
  assert.equal(btn.textContent,"Up to date");
  assert.equal(btn.dataset.updateReady,undefined);
  // ready, nothing casting: orange, no click needed, no splash yet
  await tick({state:"deferred",needs_restart:true,casting:false,home:{state:"deferred",headline:"Update prepared",action:"check"}});
  assert.equal(btn.hidden,false);
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.dataset.updateReady,"ready");
  assert.match(attrs["aria-label"],/^Update ready\\. Update prepared$/);
  assert.deepEqual(sent,[]);
  assert.deepEqual(events,[]);
  // Persistent scheduling stays safe: an explicit recheck never applies or bounces.
  await tick({state:"deferred",needs_restart:true,casting:true,auto_restart:true,home:{state:"deferred",headline:"Update prepared"}});
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.hidden,false);
  assert.equal(btn.disabled,false);
  assert.equal(line.hidden,true);
  applied={ok:true};
  await btn.click();
  assert.deepEqual(sent,[{action:"check"}]);
  assert.deepEqual(events,[]);
  sent.length=0;
  // A legacy runner can still be asked to schedule the update.
  await tick({state:"deferred",needs_restart:true,casting:true,home:{state:"deferred",headline:"Update prepared",action:"check"}});
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.dataset.updateReady,"cast");
  assert.match(attrs["aria-label"],/^Update ready\\. Update prepared$/);
  assert.deepEqual(sent,[]);
  // a click during the cast arms the restart instead: no bounce, no splash, short message
  applied={ok:true,restarted:false,armed:true,message:"Restart armed: it happens automatically when casting stops."};
  payload={...base,state:"deferred",needs_restart:true,casting:true,restart_armed:true,home:{state:"deferred",headline:"Update prepared",action:"check"}};
  await btn.click();
  assert.deepEqual(sent,[{}]);
  assert.deepEqual(events,[]);
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.hidden,false);
  assert.equal(btn.disabled,false);
  assert.equal(btn.dataset.updateAction,"check");
  assert.ok(attrs["aria-label"].includes("Update ready"));
  assert.equal(line.hidden,true);
  // An explicitly requested non-supervisor restart still saves drafts.
  await tick({state:"available",can_update:true});
  applied={ok:true,restarted:true,message:"Restarting SmoothCast for the update…"};
  await btn.click();
  assert.deepEqual(events,["drafts","splash"]);
  assert.equal(waits,1);
  // restarting (automatic roll-over seen by another open page): splash once, no click
  await tick({state:"restarting",needs_restart:true,casting:false,home:{state:"restarting",headline:"Restarting",busy:true}});
  assert.equal(btn.textContent,"Restarting…");
  assert.equal(btn.disabled,true);
  assert.match(attrs["aria-label"],/^Restarting…\\. /);
  assert.deepEqual(events,["drafts","splash"]);
  assert.equal(waits,1);
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def _block():
    js = portal_page_js.JS
    start = js.index('(function(){\n  const btn=document.getElementById("updateBtn")')
    return update_js_slice.with_rollover(js, js[start:js.index("\n})();", start) + len("\n})();")])


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_button_states_in_isolated_javascript():
    harness = HARNESS.replace("BLOCK", _block())
    result = subprocess.run(["node", "-"], input=harness, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_restarting_page_shows_splash_without_click():
    harness = HARNESS.replace("BLOCK", _block()).split("(async()=>{")[0] + """
(async()=>{
  await tick({state:"restarting",needs_restart:true,casting:false,home:{state:"restarting",headline:"Restarting",busy:true}});
  assert.deepEqual(sent,[]);
  assert.deepEqual(events,["drafts","splash"]);
  assert.equal(waits,1);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-"], input=harness, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr



@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
@pytest.mark.parametrize("surface", ["room", "login"])
def test_update_wait_keeps_existing_usable_surface_visible(surface):
    harness = HARNESS.replace("BLOCK", _block()).split("(async()=>{")[0] + """
(async()=>{
  if(SURFACE==="room"){dashboard.hidden=false}
  else {login.hidden=false}  // a sign-in shown with a session: usable, so no splash (no session never reads /api/update)
  await tick({state:"restarting",needs_restart:true,casting:false,home:{state:"restarting",headline:"Restarting",busy:true}});
  assert.deepEqual(events,["drafts"]);
  assert.equal(waits,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SURFACE", '"' + surface + '"')
    result = subprocess.run(["node", "-"], input=harness, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_preparation_happens_once_per_candidate_even_if_the_bounce_is_refused(gate):
    calls = []
    inner = SimpleNamespace(tip="c" * 40, check=lambda: None, snapshot=lambda: {"state": "available"})
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=lambda: False, bounce=lambda tip: calls.append("bounce") and False,
        quit_app=lambda: calls.append("quit"), min_uptime=0, prepare=lambda tip: calls.append("prepare") or True)
    runner.check()
    runner.check()
    assert calls.count("bounce") == 2 and "quit" not in calls  # refused bounces never quit
    assert calls.count("prepare") == 1  # not re-run (and re-probed) on every check


def test_preparation_runs_during_the_minimum_uptime_wait_but_the_bounce_waits(gate):
    calls, now = [], [0.0]
    inner = SimpleNamespace(tip="c" * 40, check=lambda: None, snapshot=lambda: {"state": "available"})
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=lambda: False, bounce=lambda tip: calls.append("bounce") or True,
        quit_app=lambda: calls.append("quit"), clock=lambda: now[0], prepare=lambda tip: calls.append("prepare") or True)
    runner.check()
    assert "bounce" not in calls and "quit" not in calls  # uptime floor still holds
    assert calls == ["prepare"]  # the slow work is already done before the window opens
    now[0] = 500.0
    runner.check()
    assert calls == ["prepare", "bounce", "quit"]


def test_settle_failure_is_recorded_and_restart_is_refused(gate, monkeypatch):
    import error_log
    logged, calls = [], []
    monkeypatch.setattr(error_log, "log_throttled",
                        lambda key, message, *, code, interval=60.0: logged.append((key, code)))
    runner = _runner(lambda: False, calls)

    def settle(tip):
        raise OSError("proof unavailable")

    runner._settle = settle
    assert runner._advance() is False
    assert logged == [("update_settle", "app.update_prepare_failed")]
    assert calls == []  # an unavailable proof cannot authorise a bounce


@pytest.mark.parametrize("proof", [False, None, 1, "core"])
def test_unproven_restart_never_falls_through_even_when_idle(gate, proof):
    calls = []
    runner = _runner(lambda: False, calls)
    runner._settle = lambda _: False
    runner._restart_required = lambda _: proof
    runner._prepare = lambda _: calls.append("prepare") or True
    assert runner.check()["state"] == "deferred"
    assert runner.apply()["restarted"] is False
    assert calls == []
    assert gate.reserve(lambda: False)
    gate.release()


def test_failed_equivalent_settlement_does_not_bounce_when_idle(gate):
    calls = []
    runner = _runner(lambda: False, calls, scope="none")
    runner._settle = lambda _: False
    assert runner.check()["state"] == "deferred"
    assert runner.apply()["restarted"] is False
    assert calls == []


def test_positive_restart_proof_allows_automatic_idle_bounce(gate):
    calls = []
    runner = _runner(lambda: False, calls)
    runner._settle = lambda _: False
    runner._restart_required = lambda tip: tip == "c" * 40
    assert runner.check()["state"] == "restarting"
    assert calls == ["c" * 40, "quit"]


@pytest.mark.parametrize("during", ["settle", "classify", "prepare", "admission"])
def test_superseded_candidate_cannot_reuse_preparation(gate, during):
    calls = []
    old, new = "c" * 40, "d" * 40
    runner = _runner(lambda: False, calls)

    def supersede():
        runner.runner.tip = new
        return True

    def step(name, result):
        def run(tip):
            assert tip == old
            if name == during:
                supersede()
            return result
        return run

    runner._settle = step("settle", False)
    runner._restart_required = step("classify", True)
    runner._prepare = step("prepare", True)
    if during == "admission":
        def busy():
            if runner._prepared == (old, None):
                supersede()
            return False
        runner._busy = busy
    assert runner.check()["state"] == "deferred"
    assert runner.runner.tip == new and not calls
    assert gate.reserve(lambda: False)
    gate.release()


def test_check_and_apply_share_the_same_nonblocking_activation_fence(gate):
    import threading

    calls, failures = [], []
    entered, release = threading.Event(), threading.Event()
    runner = _runner(lambda: False, calls)

    def settle(tip):
        entered.set()
        assert release.wait(5)
        return False

    def discover():
        calls.append("check")

    runner._settle = settle
    runner.runner.check = discover

    def cycle():
        try:
            runner.check()
        except BaseException as exc:
            failures.append(exc)

    worker = threading.Thread(target=cycle)
    worker.start()
    try:
        assert entered.wait(5)
        assert runner.check()["state"] == "deferred"
        assert runner.apply()["restarted"] is False
        assert calls == ["check"]
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive() and not failures
    assert calls == ["check", "c" * 40, "quit"]


@pytest.mark.parametrize("busy_value", [None, 0, "", [], {}])
def test_unknown_activity_never_grants_idle_admission(gate, busy_value):
    calls = []
    runner = _runner(lambda: busy_value, calls)
    assert runner.check()["casting"] is True
    assert not calls


def test_failed_proof_exception_never_bounces_idle_daemon(gate):
    calls = []
    runner = _runner(lambda: False, calls)

    def failed(_):
        raise OSError("proof unavailable")

    runner._settle = failed
    assert runner.check()["state"] == "deferred"
    assert not calls
    assert gate.reserve(lambda: False)
    gate.release()


def test_baseline_changes_during_preparation_require_new_receipt(gate):
    baseline, calls = ["a" * 40], []
    runner = _runner(lambda: False, calls)
    runner._baseline = lambda: baseline[0]

    def prepare(tip):
        calls.append("prepare")
        baseline[0] = "b" * 40
        return True

    runner._prepare = prepare
    assert runner.check()["state"] == "deferred"
    assert calls == ["prepare"]
    runner._prepare = lambda tip: calls.append("prepare") or True
    assert runner.check()["state"] == "restarting"
    assert calls == ["prepare", "prepare", "c" * 40, "quit"]


def test_baseline_changes_during_scope_proof_cannot_authorise_bounce(gate):
    baseline, calls = ["a" * 40], []
    runner = _runner(lambda: False, calls)
    runner._baseline = lambda: baseline[0]

    def prove(tip):
        baseline[0] = "b" * 40
        return True

    runner._restart_required = prove
    runner._prepare = lambda tip: calls.append("prepare") or True
    assert runner.check()["state"] == "deferred"
    assert not calls
    assert gate.reserve(lambda: False)
    gate.release()


@pytest.mark.skipif(not shutil.which("node"), reason="Node is needed for the update client contract")
def test_update_status_healthy_fast_and_http_failure_backoff():
    prefix = HARNESS.split("BLOCK", 1)[0]
    prefix = prefix.replace(
        "const fetch=async()=>({ok:true,json:async()=>payload});",
        "let reads=0,healthy=true;const fetch=async path=>{if(path==='/api/update')reads++;"
        "return {ok:healthy,json:async()=>payload}};")
    check = r"""
const base={ok:true,can_start:true,state:"current",home:{state:"current",action:"check"}};
payload=base;
async function tick(ms){now+=ms;window.updateTick();await new Promise(setImmediate)}
(async()=>{
  await tick(0);assert.equal(reads,1);
  await tick(4999);assert.equal(reads,1);
  await tick(1);assert.equal(reads,2);
  healthy=false;
  await tick(5000);assert.equal(reads,3);
  await tick(19999);assert.equal(reads,3);
  await tick(1);assert.equal(reads,4);
  await tick(39999);assert.equal(reads,4);
  healthy=true;
  await tick(1);assert.equal(reads,5);
  await tick(4999);assert.equal(reads,5);
  await tick(1);assert.equal(reads,6);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", prefix + _block() + check],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_ambiguous_update_response_and_unverified_rollover_are_not_success():
    """A successful HTTP request is not evidence that a new build started (#4804)."""
    prefix = HARNESS.split("BLOCK", 1)[0]
    script = r"""
const base={ok:true,can_start:true,home:{state:"available",headline:"Update ready"}};
async function tick(extra){payload={...base,...extra};now+=60001;window.updateTick();await new Promise(setImmediate)}
(async()=>{
  for(const reply of [{ok:true},{ok:true,restarted:false},{ok:true,restarted:"true"},{ok:false,restarted:true}]){
    await tick({state:"available",can_update:true});
    applied=reply;
    await btn.click();
    assert.equal(waits,0);
    assert.deepEqual(events,[]);
    assert.equal(btn.disabled,false);
  }
  await tick({state:"available",can_update:true});
  applied={ok:true,restarted:true};
  await btn.click();
  assert.equal(waits,1);
  assert.deepEqual(events,["drafts","splash"]);
  payload={...base,state:"restarting",home:{state:"restarting",headline:"Restarting",busy:true}};
  assert.equal(typeof back,"function");
  back();
  await new Promise(setImmediate);
  assert.equal(btn.textContent,"Restart not verified");
  await tick({state:"restarting",home:{state:"restarting",headline:"Restarting",busy:true}});
  assert.equal(waits,1,"same unverified restart must not replay the splash");
  assert.deepEqual(events,["drafts","splash","ready"]);
  await tick({state:"available",can_update:true});
  assert.equal(btn.disabled,false);
  await btn.click();
  assert.equal(waits,2,"a newly admitted attempt can roll over");
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-"], input=prefix + _block() + script,
                            text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr

@pytest.mark.skipif(not shutil.which("node"), reason="Node is needed for the update client contract")
def test_refresh_reconciles_new_session_without_click_or_public_poll_delay():
    prefix = HARNESS.split("BLOCK", 1)[0].replace(
        'let csrf="paired",stalePage=false;', 'let csrf=null,stalePage=false;').replace(
        "const fetch=async()=>({ok:true,json:async()=>payload});",
        """const reads=[];let finishPublic;
const fetch=async path=>{
  reads.push(path);
  if(path==="/api/config")return new Promise(resolve=>{finishPublic=resolve});
  return {ok:true,json:async()=>payload};
};""")
    script = r"""
(async()=>{
  payload={ok:true,state:"current",can_start:true,home:{state:"current",action:"check"}};
  window.updateTick();
  assert.deepEqual(reads,["/api/config"]);
  csrf="paired";
  window.updateTick();
  assert.deepEqual(reads,["/api/config"],"single-flight preserved");
  finishPublic({ok:false});
  await new Promise(setImmediate);
  assert.deepEqual(reads,["/api/config","/api/update"]);
  assert.equal(btn.dataset.updateState,"current");
  assert.deepEqual(sent,[],"refresh must not POST an update command");
  now+=4999;window.updateTick();await new Promise(setImmediate);
  assert.equal(reads.length,2);
  now++;window.updateTick();await new Promise(setImmediate);
  assert.equal(reads.length,3);
  csrf="new-session";window.updateTick();await new Promise(setImmediate);
  assert.equal(reads.length,4,"new session bypasses old cadence");
  assert.deepEqual(sent,[]);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-"], input=prefix + _block() + script,
                            text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr

@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_manual_check_is_visibly_acknowledged_then_shows_the_result():
    """Clicking "Check for updates" must not look like a no-op (#3987).

    When the host is already current the label used to snap straight back with
    no visible change, so a click appeared to do nothing. The pending label now
    holds for its bounded window and the settled result is shown beneath it.
    """
    prefix = HARNESS.split("BLOCK", 1)[0]
    script = r"""
const base={ok:true,can_start:true,home:{state:"current",headline:"Up to date",action:"check"}};
async function tick(extra){payload={...base,...extra};now+=60001;window.updateTick();await new Promise(setImmediate)}
(async()=>{
  // Up to date and idle: the control invites a check and is clickable.
  await tick({state:"current"});
  assert.equal(btn.textContent,"Up to date");
  assert.equal(btn.disabled,false);
  // The click is acknowledged before the request (and its refresh) can answer.
  applied={ok:true};
  const click=btn.click();
  assert.equal(btn.textContent,"Checking updates…");
  assert.equal(btn.disabled,true);
  await click;
  assert.deepEqual(sent,[{action:"check"}]);
  // The settled result stays visible instead of snapping back to the idle label.
  assert.equal(btn.textContent,"Checking updates…");
  assert.equal(btn.disabled,true);
  assert.equal(btn.dataset.statusDetail,undefined);
  assert.doesNotMatch(btn.title,/up to date|restart|reboot/i);
  // Only once the bounded window ends does the control return to its idle label.
  await tick({state:"current"});
  assert.equal(btn.textContent,"Up to date");
  assert.equal(btn.disabled,false);
  assert.equal(btn.dataset.statusDetail,undefined);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-"], input=prefix + _block() + script,
                            text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_queued_recheck_acknowledges_the_click_instead_of_looking_dead():
    """The prepared-update recheck must show it did something (#3987).

    "Update ready" fires a real manual check, but the label used to be
    re-set to the same words before the request could paint, so a click on the
    control the host sees after every prepared update looked like a no-op.
    """
    prefix = HARNESS.split("BLOCK", 1)[0]
    script = r"""
const base={ok:true,can_start:true,home:{state:"deferred",headline:"Update prepared",action:"check"}};
async function tick(extra){payload={...base,...extra};now+=60001;window.updateTick();await new Promise(setImmediate)}
(async()=>{
  const queued={state:"deferred",needs_restart:true,auto_restart:true};
  await tick(queued);
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.dataset.updateReady,"queued");
  assert.equal(btn.disabled,false);
  // The click is acknowledged before the request resolves.
  applied={ok:true};
  const click=btn.click();
  assert.equal(btn.textContent,"Checking updates…");
  assert.equal(btn.disabled,true);
  await click;
  // Still a recheck command, never an apply, and the acknowledgement is held.
  assert.deepEqual(sent,[{action:"check"}]);
  assert.equal(btn.textContent,"Checking updates…");
  assert.equal(btn.disabled,true);
  assert.equal(btn.dataset.updateReady,"queued");
  // The queued label returns once the bounded window ends.
  await tick(queued);
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.disabled,false);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-"], input=prefix + _block() + script,
                            text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr



@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_joined_room_stays_visible_across_automatic_restart_observation():
    harness = HARNESS.replace("BLOCK", _block()).split("(async()=>{")[0] + r"""
(async()=>{
  dashboard.hidden=false;
  await tick({state:"restarting",needs_restart:true,home:{state:"restarting",headline:"Restarting",busy:true}});
  assert.deepEqual(events,["drafts"]);
  assert.equal(waits,1);
  assert.equal(btn.textContent,"Restarting…");
  await tick({state:"restarting",needs_restart:true,home:{state:"restarting",headline:"Restarting",busy:true}});
  assert.equal(waits,1);
  assert.deepEqual(events,["drafts"]);
  payload={...base,state:"current"};
  back();await new Promise(setImmediate);
  assert.deepEqual(events,["drafts"]);
  assert.equal(btn.textContent,"Up to date");
  assert.equal(dashboard.hidden,false);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-"], input=harness, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_joined_manual_restart_observation_keeps_room_visible():
    harness = HARNESS.replace("BLOCK", _block()).split("(async()=>{")[0] + r"""
(async()=>{
  dashboard.hidden=false;
  await tick({state:"available",can_update:true});
  applied={ok:true,restarted:true,message:"Restarting SmoothCast"};
  await btn.click();
  assert.deepEqual(events,["drafts"]);
  assert.equal(waits,1);
  assert.equal(dashboard.hidden,false);
  assert.equal(btn.textContent,"Restarting…");
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-"], input=harness, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_delayed_update_command_response_is_bound_to_room_session():
    js = portal_page_js.JS
    start = js.index("async function post(path,body){")
    block = js[start:js.index("\nconst keepScreenOn=", start)]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="old",stalePage=false,clientHeaders={},notices=0,calls=0,resolveBody;
const STALE_PAGE_COPY="stale",FAILED_REQUEST_COPY="failed",showUpdateNotice=()=>notices++;
const fetch=async()=>{calls++;return {ok:true,status:200,json:()=>new Promise(resolve=>{resolveBody=resolve})}};
BLOCK
(async()=>{
  let p=post("/api/update",{});await Promise.resolve();
  csrf="new";resolveBody({ok:true,restarted:true});
  await assert.rejects(p,/earlier room session/);
  p=post("/api/update",{});await Promise.resolve();
  stalePage=true;resolveBody({code:"client_reload_required"});
  await assert.rejects(p,/earlier room session/);
  assert.equal(notices,0);
  stalePage=false;p=post("/api/update",{});await Promise.resolve();
  resolveBody({ok:true,restarted:true});
  assert.equal((await p).restarted,true);
  assert.equal(calls,3,"never replay an update POST");
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("BLOCK", block)
    subprocess.run(["node", "-e", harness], check=True, timeout=10)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_queued_label_states_status_and_keeps_the_recheck_in_the_tooltip():
    """An update that installs by itself must not read as a step still owed.

    The header said "Update ready — recheck" throughout a rollover (owner
    report, 2026-12-11). The label now only states what is happening; the manual
    check stays available and is named in the tooltip and accessible name.
    """
    prefix = HARNESS.split("BLOCK", 1)[0]
    script = r"""
const base={ok:true,home:{state:"deferred",headline:"Update prepared",action:"check"}};
async function tick(extra){payload={...base,...extra};now+=60001;window.updateTick();await new Promise(setImmediate)}
(async()=>{
  const queued={state:"deferred",needs_restart:true,auto_restart:true,message:"Checking that a restart is safe."};
  for(const extra of [{},{needs_restart:false},{bounce_blocked:"restart_unproven"}]){
    await tick({...queued,...extra,can_start:true});
    assert.ok(!/recheck/i.test(btn.textContent),btn.textContent);
    assert.equal(btn.dataset.updateAction,"check");
    assert.equal(btn.dataset.updateHint,"Press to check again now");
    assert.ok(btn.title.endsWith("Press to check again now"),btn.title);
  }
  // Only open pages hold it (#9009): the press must apply, not merely check again.
  await tick({...queued,bounce_blocked:"page_open",can_start:true});
  assert.equal(btn.dataset.updateAction,undefined);
  assert.equal(btn.dataset.updateHint,"Press to restart now");
  assert.equal(btn.disabled,false);
  // A guest cannot check, so nothing invites them to.
  await tick({...queued,can_start:false});
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.dataset.updateHint,undefined);
  assert.ok(!btn.title.includes("Press to check"),btn.title);
  // The hint never outlives the queued state.
  await tick({...queued,can_start:true});
  await tick({state:"restarting",can_start:true});
  assert.equal(btn.dataset.updateHint,undefined);
  assert.ok(!btn.title.includes("Press to check"),btn.title);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-"], input=prefix + _block() + script,
                            text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node is needed for the update client contract")
def test_pending_page_refresh_owns_header_and_never_posts_an_update():
    """A compatible or stale page's manual refresh is not a host install command."""
    harness = HARNESS.replace("BLOCK", _block()).split("(async()=>{")[0] + r"""
(async()=>{
  await tick({state:"current",display_identity:{label:"2.8.1 - Old"}});
  const identity=btn.dataset.build;
  let reloadRequests=0;
  window.scRequestPageReload=()=>reloadRequests++;
  btn.dataset.pageRollPending="1";btn.textContent="Refresh pending";
  btn.dataset.statusDetail="When ready";btn.hidden=false;btn.disabled=false;
  await tick({state:"available",can_update:true,display_identity:{label:"2.8.2 - New"}});
  assert.equal(btn.textContent,"Refresh pending");
  assert.equal(btn.dataset.build,identity);
  assert.equal(btn.dataset.statusDetail,"When ready");
  await btn.click();
  assert.equal(reloadRequests,1);assert.deepEqual(sent,[]);
  stalePage=true;
  await btn.click();
  assert.equal(reloadRequests,2);assert.deepEqual(sent,[]);
  btn.disabled=true;
  await btn.click();
  assert.equal(reloadRequests,2);assert.deepEqual(sent,[]);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-"], input=harness, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
