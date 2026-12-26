"""Update details panel (#5487): host copy, the route field and the page script.

No browser, no update service and no receiver: pure functions and an isolated
Node harness.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import portal
import portal_page_update_details_js as page
import portal_update_details as details
import portal_update_status

IDENTITY = {"label": "v2.7.231 · 8e6fda8", "version": "2.7.231", "revision": "8e6fda83cda6"}
WAITING = "Waiting for active room work to finish; playback is not interrupted."


def rows(result):
    return dict(result["rows"])


# -- host copy -------------------------------------------------------------------------
@pytest.mark.parametrize("state", ["idle", "checking", "current", "paused", "unavailable", "", None, 7])
def test_routine_states_explain_nothing(state):
    assert details.details({"state": state}, identity=IDENTITY, can_start=True) is None


@pytest.mark.parametrize("snapshot", [None, "deferred", [], 3, {}])
def test_malformed_snapshots_explain_nothing(snapshot):
    assert details.details(snapshot, identity=IDENTITY, can_start=True) is None


@pytest.mark.parametrize("state", sorted(details._SHOWN))
@pytest.mark.parametrize("can_start", [True, False])
def test_every_shown_state_has_the_four_rows_in_order(state, can_start):
    result = details.details({"state": state}, identity=IDENTITY, can_start=can_start)
    assert [label for label, _value in result["rows"]] == ["Installed", "New version", "Status", "Next"]
    assert all(isinstance(value, str) and value.strip() for _label, value in result["rows"])
    assert result["state"] == state and result["headline"] and result["tone"] in ("warn", "busy", "bad")
    assert result["key"].startswith(state + "|")


def test_every_shown_state_is_a_known_runner_state():
    assert set(details._SHOWN) <= set(portal_update_status._STATES)
    assert set(details._SHOWN) == set(details._HEADLINE) == set(details._TONE)


def test_waiting_for_playback_says_which_version_why_and_what_next():
    result = details.details(
        {"state": "deferred", "casting": True, "needs_restart": True, "candidate_label": "2.7.232",
         "target_version": "ignored", "behind": 3, "message": WAITING},
        identity=IDENTITY, can_start=True)
    assert result["headline"] == "Update ready, waiting to install" and result["tone"] == "warn"
    shown = rows(result)
    assert shown["Installed"] == "v2.7.231 · 8e6fda8"
    assert shown["New version"] == "2.7.232 · 3 changes newer"
    assert shown["Status"] == WAITING
    assert "as soon as playback and transfers finish" in shown["Next"]
    assert "Nothing playing is interrupted" in shown["Next"]


@pytest.mark.parametrize("extra, expected", [
    ({"needs_restart": False, "casting": True}, "Nothing restarts and playback continues"),
    ({"needs_restart": True, "bounce_blocked": "not_wired", "casting": True}, "Needs attention on the SmoothCast computer"),
    ({"needs_restart": True, "casting": False, "bounce_blocked": "uptime"}, "restarts by itself when it is safe"),
    ({"needs_restart": True}, "restarts by itself when it is safe"),
])
def test_deferred_next_step_follows_the_reported_reason(extra, expected):
    result = details.details({"state": "deferred", **extra}, identity=IDENTITY, can_start=True)
    assert expected in rows(result)["Next"]


def test_an_idle_room_is_never_told_playback_is_holding_the_update():
    result = details.details({"state": "deferred", "needs_restart": True, "casting": False},
                             identity=IDENTITY, can_start=True)
    assert "playback" not in rows(result)["Next"].lower()


@pytest.mark.parametrize("snapshot, can_start, expected", [
    ({"state": "available"}, True, "Press Update to install now"),
    ({"state": "available"}, False, "on its own computer"),
    ({"state": "available", "restart_scope": "none"}, True, "Nothing restarts"),
    ({"state": "available", "restart_scope": "none"}, False, "Nothing restarts"),
    ({"state": "failed"}, True, "Check again to retry"),
    ({"state": "failed"}, False, "Retry from the SmoothCast computer"),
    ({"state": "blocked"}, True, "until this is resolved"),
    ({"state": "restarting"}, False, "reconnects by itself"),
    ({"state": "updating"}, False, "being installed"),
    ({"state": "waiting"}, False, "passes verification"),
])
def test_next_step_matches_state_and_who_is_looking(snapshot, can_start, expected):
    assert expected in rows(details.details(snapshot, identity=IDENTITY, can_start=can_start))["Next"]


def test_a_viewer_who_cannot_install_is_never_told_to_press_update():
    for state in details._SHOWN:
        text = rows(details.details({"state": state}, identity=IDENTITY, can_start=False))["Next"]
        assert "Press Update" not in text and "Check again" not in text, state


@pytest.mark.parametrize("snapshot, expected", [
    ({"candidate_label": " 2.7.232   (Amber) "}, "2.7.232 (Amber)"),
    ({"target_version": "2.7.232"}, "2.7.232"),
    ({"latest_revision": "ABCDEF0123456789"}, "build abcdef0"),
    ({"latest_revision": "not-a-sha"}, "Not reported yet"),
    ({}, "Not reported yet"),
    ({"target_version": "2.7.232", "behind": 1}, "2.7.232 · 1 change newer"),
    ({"target_version": "2.7.232", "behind": 0}, "2.7.232"),
    ({"target_version": "2.7.232", "behind": -4}, "2.7.232"),
    ({"target_version": "2.7.232", "behind": True}, "2.7.232"),
    ({"target_version": "2.7.232", "behind": "9"}, "2.7.232"),
])
def test_new_version_uses_the_best_identity_reported_and_never_invents_one(snapshot, expected):
    result = details.details({"state": "deferred", **snapshot}, identity=IDENTITY, can_start=True)
    assert rows(result)["New version"] == expected


@pytest.mark.parametrize("identity, expected", [
    ({"label": "v2.7.231 · 8e6fda8"}, "v2.7.231 · 8e6fda8"),
    ({"version": "2.7.231", "revision": "8e6fda83cda6"}, "2.7.231 (build 8e6fda8)"),
    ({"version": "2.7.231", "revision": "zzz"}, "2.7.231"),
    ({"revision": "8e6fda83cda6"}, "build 8e6fda8"),
    ({}, "Not reported"), (None, "Not reported"), ("2.7.231", "Not reported"),
])
def test_installed_row_degrades_without_guessing(identity, expected):
    assert rows(details.details({"state": "failed"}, identity=identity, can_start=True))["Installed"] == expected


def test_status_is_the_runners_own_message_cleaned_and_bounded():
    result = details.details({"state": "failed", "message": "  Verification\n failed.  " + "x" * 400},
                             identity=IDENTITY, can_start=True)
    status = rows(result)["Status"]
    assert status.startswith("Verification failed. x") and len(status) == 240
    assert rows(details.details({"state": "failed", "message": 5}, identity=IDENTITY, can_start=True))[
        "Status"] == "Update did not finish"


@pytest.mark.parametrize("state", sorted(details._SHOWN))
@pytest.mark.parametrize("can_start", [True, False])
def test_summary_is_the_next_step_for_the_collapsed_strip(state, can_start):
    result = details.details({"state": state}, identity=IDENTITY, can_start=can_start)
    assert result["summary"] == rows(result)["Next"] and len(result["summary"]) <= 300


def test_key_changes_with_state_or_candidate_but_not_with_the_reason():
    base = {"state": "deferred", "target_version": "2.7.232", "casting": True, "bounce_blocked": "uptime"}
    key = details.details(base, identity=IDENTITY, can_start=True)["key"]
    same = details.details({**base, "casting": False, "bounce_blocked": "admission_busy", "message": "x"},
                           identity={"label": "other"}, can_start=False)["key"]
    assert key == same
    assert details.details({**base, "target_version": "2.7.233"}, identity=IDENTITY, can_start=True)["key"] != key
    assert details.details({**base, "state": "restarting"}, identity=IDENTITY, can_start=True)["key"] != key


def test_details_are_json_and_fit_the_page_contract():
    for state in details._SHOWN:
        result = details.details({"state": state, "message": "m" * 999, "candidate_label": "c" * 999},
                                 identity={"label": "l" * 999}, can_start=True)
        assert json.loads(json.dumps(result)) == result
        assert len(result["headline"]) <= 160 and len(result["rows"]) <= 6
        assert all(len(text) <= 300 for row in result["rows"] for text in row)


# -- route -----------------------------------------------------------------------------
def _get(monkeypatch, snapshot, *, address="192.168.1.9"):
    import applied_identity
    import portal_host_maintenance as hm
    import portal_update_http as http
    import portal_update_install
    import runtime_staleness
    monkeypatch.setattr(runtime_staleness, "status", lambda: {"stale": False})
    monkeypatch.setattr(hm, "release_notes", lambda: [])
    monkeypatch.setattr(hm, "link_setup_status", lambda: {})
    monkeypatch.setattr(applied_identity, "public_identity", lambda: dict(IDENTITY))
    monkeypatch.setattr(portal_update_install, "install_status", lambda *_a, **_k: {})
    monkeypatch.setattr(portal_update_status, "start_first_check", lambda *_a, **_k: False)
    monkeypatch.setattr(http, "_config", lambda _handler: {})
    sent = []
    handler = SimpleNamespace(
        server=SimpleNamespace(update_runner=SimpleNamespace(snapshot=lambda: dict(snapshot))),
        client_address=(address, 1), _authorized=lambda *a, **k: True,
        _throttle=lambda *a, **k: False, _body=lambda: {},
        _send=lambda status, payload: sent.append((status, payload)), _error=sent.append)
    assert http.route(handler, "GET", "/api/update")
    assert sent[0][0] == 200
    return sent[0][1]


def test_route_publishes_details_for_a_waiting_update(monkeypatch):
    payload = _get(monkeypatch, {"state": "deferred", "casting": True, "needs_restart": True,
                                 "target_version": "2.7.232", "message": WAITING})
    shown = rows(payload["details"])
    assert shown["Installed"] == IDENTITY["label"] and shown["New version"] == "2.7.232"
    assert shown["Status"] == WAITING
    assert payload["state"] == "deferred" and payload["display_identity"] == IDENTITY


def test_route_publishes_no_details_when_up_to_date(monkeypatch):
    assert _get(monkeypatch, {"state": "current"})["details"] is None


def test_route_tailors_the_next_step_to_who_may_install(monkeypatch):
    guest = _get(monkeypatch, {"state": "available"}, address="192.168.1.9")
    host = _get(monkeypatch, {"state": "available"}, address="127.0.0.1")
    assert guest["can_start"] is False and "on its own computer" in rows(guest["details"])["Next"]
    assert host["can_start"] is True and "Press Update" in rows(host["details"])["Next"]


# -- page ------------------------------------------------------------------------------
def test_page_ships_the_panel_script_and_styles_once():
    assert portal._HTML.count(page.JS.strip()) == 1
    import ui_scale
    assert portal._HTML.count(ui_scale.snap_css(page.CSS.strip())) == 1  # served on the one page scale (#9854)
    import portal_page_js
    import portal_page_update_js
    # The panel must be listening before the update control reads its first status.
    assert portal_page_js.JS.index(page.JS) < portal_page_js.JS.index(portal_page_update_js.JS)


def test_panel_script_only_reads_and_renders_text():
    script = page.JS
    for forbidden in ("fetch(", "post(", "innerHTML", "insertAdjacentHTML", "setInterval", "setTimeout",
                      "XMLHttpRequest", "localStorage", "sessionStorage", "document.write"):
        assert forbidden not in script, forbidden


def test_tooltip_uses_shared_tokens_and_never_participates_in_page_layout():
    css = page.CSS
    assert "position:fixed" in css
    assert ".update-details[hidden]{display:none}" in css
    assert "max-height:" in css and "overflow:auto" in css
    assert "@media(forced-colors:active)" in css
    assert "var(--sc-radius-md)" in css


HARNESS = r"""
const assert=require("node:assert/strict");
class El{
  constructor(tag){this.tag=tag;this.children=[];this.dataset={};this.attrs={};this.style={};this.hidden=false;this.textContent="";this.title="";this.className="";this.writes=0}
  append(...nodes){this.children.push(...nodes)}
  replaceChildren(...nodes){this.children=nodes;this.writes++}
  setAttribute(name,value){this.attrs[name]=value}
  removeAttribute(name){delete this.attrs[name]}
  addEventListener(event,fn){this["on"+event]=fn}
  after(node){placed.push(node)}
  contains(node){return this===node||this.children.some(child=>child.contains(node))}
  getBoundingClientRect(){return {bottom:60,right:1000}}
}
let placed=[];
const anchor=new El("p"),btn=new El("button");btn.title="Update ready";
const document={getElementById:id=>id==="updateStatus"?anchor:id==="updateBtn"?btn:null,createElement:tag=>new El(tag),addEventListener(event,fn){this["on"+event]=fn}};
const window={innerWidth:1024,innerHeight:768,addEventListener(event,fn){this["on"+event]=fn}};
let clock=new Date(2026,11,10,23,5,9).getTime();
Date.now=()=>clock;
const D=(state,version,extra={})=>({ok:true,state,details:{key:state+"|"+version,state,tone:"warn",headline:"Update ready, waiting to install",
  summary:"Installs by itself.",
  rows:[["Installed","v2.7.231"],["New version",version],["Status","Waiting for playback."],["Next","Installs by itself."]],...extra}});
const push=(d,at=clock)=>{window.scUpdateSnapshot={at,d}};
SCRIPT
const panel=placed[0],[title,summary,list,seen]=panel.children;
const text=()=>list.children.map(n=>n.tag+":"+n.textContent);
const enter=()=>btn.onpointerenter({pointerType:"mouse"});
const leave=()=>btn.onpointerleave({relatedTarget:null});
"""


def _node(scenario: str, *, prelude: str = "") -> None:
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    script = HARNESS.replace("SCRIPT", prelude + page.JS) + scenario
    result = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_ready_and_failed_snapshots_never_open_tooltip_automatically():
    _node(r"""
assert.equal(placed.length,1);
assert.equal(panel.id,"updateDetails");assert.equal(panel.hidden,true);
assert.equal(panel.attrs.role,"tooltip");
push(D("deferred","2.7.232"));assert.equal(panel.hidden,true);
assert.equal(btn.attrs["aria-describedby"],panel.id);
push(D("failed","2.7.232",{tone:"bad"}));assert.equal(panel.hidden,true);
enter();assert.equal(panel.hidden,false);assert.equal(panel.dataset.tone,"bad");
assert.deepEqual(text(),["dt:Installed","dd:v2.7.231","dt:New version","dd:2.7.232","dt:Status","dd:Waiting for playback.","dt:Next","dd:Installs by itself."]);
assert.equal(seen.textContent,"Status read at 23:05:09");
assert.equal(btn.title,"","no overlapping native tooltip");
leave();assert.equal(panel.hidden,true);assert.equal(btn.title,"Update ready");
""")


def test_tooltip_is_hoverable_keyboard_dismissible_and_survives_same_state_refresh():
    _node(r"""
push(D("deferred","2.7.232"));enter();
assert.equal(panel.hidden,false);
btn.onpointerleave({relatedTarget:panel});panel.onpointerenter();
assert.equal(panel.hidden,false,"pointer may enter the tooltip");
panel.onpointerleave({relatedTarget:null});assert.equal(panel.hidden,true);
btn.onfocus();assert.equal(panel.hidden,false);
document.onkeydown({key:"Escape"});assert.equal(panel.hidden,true);
clock+=5000;push(D("deferred","2.7.232"));assert.equal(panel.hidden,true);
btn.onblur();btn.onfocus();assert.equal(panel.hidden,false);
btn.onblur();assert.equal(panel.hidden,true);
""")


def test_tooltip_updates_without_rebuilding_rows_and_clears_stale_status():
    _node(r"""
push(D("deferred","2.7.232"));enter();
assert.equal(list.writes,1);
clock+=5000;btn.title="Fresh host message";push(D("deferred","2.7.232"));
assert.equal(list.writes,1);assert.equal(seen.textContent,"Status read at 23:05:14");
assert.equal(btn.title,"");
leave();assert.equal(btn.title,"Fresh host message");
enter();const changed=D("deferred","2.7.233");push(changed);
assert.equal(list.writes,2);assert.equal(list.children[3].textContent,"2.7.233");
push({ok:true,state:"current",details:null});assert.equal(panel.hidden,true);
assert.equal(btn.attrs["aria-describedby"],undefined);
""")


def test_tooltip_rejects_invalid_snapshots_and_renders_text_only():
    _node(r"""
const good=D("deferred","2.7.232");
for(const bad of [null,undefined,"x",{},{ok:false,details:good.details},{ok:true},{ok:true,details:"text"},
  {ok:true,details:{...good.details,key:7}},{ok:true,details:{...good.details,headline:"h".repeat(161)}},
  {ok:true,details:{...good.details,rows:[]}},{ok:true,details:{...good.details,rows:"rows"}},
  {ok:true,details:{...good.details,rows:[["only-one"]]}},{ok:true,details:{...good.details,rows:[["a",{}]]}},
  {ok:true,details:{...good.details,rows:[["a","b".repeat(301)]]}}, {ok:true,details:{...good.details,rows:Array(7).fill(["a","b"])}}]){
  push(good);enter();assert.equal(panel.hidden,false);
  push(bad);assert.equal(panel.hidden,true);
  leave();
}
push(D("deferred","<img src=x onerror=alert(1)>",{summary:"<b>soon</b>"}));enter();
assert.equal(list.children[3].textContent,"<img src=x onerror=alert(1)>");
assert.equal(summary.textContent,"<b>soon</b>");
""")


def test_preloaded_status_does_not_open_tooltip():
    _node(r"""
assert.equal(panel.hidden,true);
enter();assert.equal(title.textContent,"Update ready, waiting to install");
""", prelude='window.scUpdateSnapshot={at:clock,d:D("deferred","2.7.232")};')


def test_no_update_button_or_status_line_leaves_the_update_control_alone():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    script = (HARNESS.split("SCRIPT", 1)[0] + "document.getElementById=()=>null;" + page.JS + r"""
assert.equal(placed.length,0);
window.scUpdateSnapshot={at:1,d:{ok:true}};
assert.deepEqual(window.scUpdateSnapshot,{at:1,d:{ok:true}});
""")
    result = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("state", ["available", "deferred"])
@pytest.mark.parametrize("failed,checking", [(True, False), (False, True), (True, True)])
@pytest.mark.parametrize("host", [False, True])
def test_candidate_details_prioritise_discovery_fence_over_activation(state, failed, checking, host):
    result = details.details({"state": state, "target_version": "2.8.0",
                              "discovery_failed": failed, "rechecking": checking,
                              "needs_restart": False, "restart_scope": "none",
                              "message": "Restart when playback finishes."},
                             identity=IDENTITY, can_start=host)
    shown = rows(result)
    assert shown["New version"] == "2.8.0"
    assert "check" in (result["headline"] + shown["Status"] + shown["Next"]).lower()
    assert "restart" not in shown["Status"].lower()
    assert "restarts" not in shown["Next"].lower()
    assert "Press Update" not in shown["Next"]
    assert "automatically" not in shown["Next"].lower()
    assert result["tone"] == ("busy" if checking else "warn")
