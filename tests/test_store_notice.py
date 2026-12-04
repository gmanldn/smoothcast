import json
import shutil
import subprocess

import pytest

import error_banner
import store
import store_notice


def test_future_set_aside_becomes_catalogued_banner(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "QUARANTINED", [])
    monkeypatch.setattr(store, "FUTURE_SET_ASIDE", [])
    assert store_notice.set_aside_failure() is None
    (tmp_path / "new.json").write_text(json.dumps({"_schema": 99}))
    assert store.Store(tmp_path / "new.json", schema=1).read() == {}
    failure = store_notice.set_aside_failure()
    assert failure.code == "app.store_future_schema" and "new.json" in failure.message
    banner = error_banner.build(failure)
    assert banner.code == "app.store_future_schema" and banner.steps
    assert str(tmp_path) not in failure.message


def test_corrupt_only_uses_corrupt_banner(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "QUARANTINED", [])
    monkeypatch.setattr(store, "FUTURE_SET_ASIDE", [])
    (tmp_path / "bad.json").write_text("{nope")
    store.Store(tmp_path / "bad.json", schema=1).read()
    failure = store_notice.set_aside_failure()
    assert failure and failure.code == "app.store_corrupt_set_aside" and store.set_aside_notice()


class _Handler:
    def __init__(self, host=True):
        from types import SimpleNamespace
        self.server = SimpleNamespace(session_key_is_host=lambda key: host,
                                      _session_key=lambda token: "k")
        self.sent, self.errors = [], []

    def _cookie_token(self): return "t"
    def _send(self, status, payload): self.sent.append((status, payload))
    def _error(self, status, message): self.errors.append((status, message))


def test_host_room_banner_carries_catalogued_copy_only(tmp_path, monkeypatch):
    """The web banner replaces the desktop toast for set-aside records (#3384)."""
    import portal_host_store_notice as notice
    monkeypatch.setattr(store, "QUARANTINED", [])
    monkeypatch.setattr(store, "FUTURE_SET_ASIDE", [])
    handler = _Handler()
    notice.store_notice_response(handler)
    assert handler.sent == [(200, {"ok": True, "notice": None})]
    (tmp_path / "new.json").write_text(json.dumps({"_schema": 99}))
    store.Store(tmp_path / "new.json", schema=1).read()
    handler = _Handler()
    notice.store_notice_response(handler)
    (status, body), = handler.sent
    assert status == 200 and body["notice"]["code"] == "app.store_future_schema"
    assert "new.json" in body["notice"]["message"] and body["notice"]["steps"]
    assert str(tmp_path) not in json.dumps(body)


def test_guest_never_gets_the_set_aside_notice(monkeypatch):
    import portal_host_store_notice as notice
    monkeypatch.setattr(store, "QUARANTINED", ["bad.json"])
    handler = _Handler(host=False)
    notice.store_notice_response(handler)
    assert handler.errors == [(403, "Only the host computer can use this")] and not handler.sent


def test_banner_is_served_and_routed_without_gtk():
    import portal
    import portal_host_maintenance as hm
    for ident in ("hostStoreNotice", "hostStoreNoticeText", "hostStoreNoticeSteps", "hostStoreNoticeDismiss"):
        assert f'id="{ident}"' in portal._HTML
    assert 'post("/api/update",{action:"store_notice"})' in portal._HTML
    assert hm.ACTIONS["store_notice"] == "store_notice_response"
    from pathlib import Path
    assert "import error_banner_ui" not in Path(store_notice.__file__).read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_banner_script_shows_host_notice_as_text(tmp_path):
    import portal_host_store_notice as notice
    harness = """
const nodes={};const mk=id=>nodes[id]={id,hidden:true,textContent:"",children:[],parentNode:null,
  replaceChildren(...c){this.children=c},addEventListener(t,f){this.on=f}};
["hostStoreNotice","hostStoreNoticeText","hostStoreNoticeSteps","hostStoreNoticeDismiss","hostSettingsControls"].forEach(mk);
const homePanel=mk("homePanel");homePanel.parentNode={insertBefore(n,ref){n.moved=ref.id}};
nodes.hostSettingsControls.hidden=false;
const document={getElementById:id=>nodes[id]||null,createElement:()=>({textContent:""})};
class MutationObserver{observe(){}}
const calls=[];
async function post(url,body){calls.push(body.action);return {ok:true,notice:{code:"c",message:"<b>x</b> set aside",steps:["Step one"]}}}
""" + notice.SCRIPT + """
setTimeout(()=>{const n=nodes.hostStoreNotice;console.log(JSON.stringify({calls,hidden:n.hidden,moved:n.moved,
  text:nodes.hostStoreNoticeText.textContent,steps:nodes.hostStoreNoticeSteps.children.map(c=>c.textContent)}));
  nodes.hostStoreNoticeDismiss.on();console.log(n.hidden)},0);
"""
    path = tmp_path / "banner.js"
    path.write_text(harness, encoding="utf-8")
    out = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=30,
                         stdin=subprocess.DEVNULL, check=True).stdout.splitlines()
    assert json.loads(out[0]) == {"calls": ["store_notice"], "hidden": False, "moved": "homePanel",
                                  "text": "<b>x</b> set aside", "steps": ["Step one"]}
    assert out[1] == "true"
