"""HTTP-level locked-room refusal and the web UI message (#2840, #2882, #2818)."""
import json
import shutil
import subprocess

import pytest

import participant_panel
import portal
from test_portal import PIN, PortalRig, decode


@pytest.fixture
def rig(tmp_path):
    value = PortalRig()
    value.server.guest_policy_path = tmp_path / "room_policy.json"
    yield value
    value.close()


def _login(rig, name="Guest"):
    return rig.request("POST", "/api/login", {"pin": PIN, "name": name},
                       origin=f"http://{rig.host}")


@pytest.mark.parametrize("text", ['{"locked": true}', "not json"])
def test_locked_or_corrupt_policy_login_is_403_with_the_message(rig, monkeypatch, text):
    monkeypatch.setattr(rig.server, "is_host_client", lambda _client: False)
    rig.server.guest_policy_path.write_text(text)
    status, body, headers = _login(rig)
    payload = decode(body)
    assert status == 403 and "Set-Cookie" not in headers
    assert payload["code"] == "room.locked"
    assert payload["error"] == participant_panel.GuestRefused.message
    assert rig.server.room.snapshot(None)["participants"] == []


def test_unlocked_guest_and_locked_host_still_join(rig, monkeypatch):
    monkeypatch.setattr(rig.server, "is_host_client", lambda _client: False)
    assert _login(rig)[0] == 200
    rig.server.guest_policy_path.write_text(json.dumps({"locked": True}))
    monkeypatch.setattr(rig.server, "is_host_client", lambda _client: True)
    assert _login(rig, "Host")[0] == 200


def test_web_login_shows_the_refusal_message_not_a_generic_error():
    if not shutil.which("node"):
        pytest.skip("Node.js required to run the page script")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("async function post(")
    depth, i = 0, script.index("{", start)
    while True:
        depth += script[i] == "{"
        depth -= script[i] == "}"
        i += 1
        if depth == 0:
            break
    message = participant_panel.GuestRefused.message
    harness = f"""
const assert=require("node:assert/strict");
let csrf="",stalePage=false,rateDelayUntil=0;const clientHeaders={{}};
function showUpdateNotice(){{}}
async function fetch(){{return {{ok:false,status:403,headers:{{get:()=>null}},
  json:async()=>({json.dumps({"ok": False, "code": "room.locked", "error": message})})}}}}
{script[start:i]}
post("/api/login",{{pin:"",name:"Gill"}}).then(()=>assert.fail("must reject"),
  e=>assert.equal(e.message,{json.dumps(message)}));
"""
    subprocess.run(["node", "-"], input=harness, check=True, text=True, timeout=30)
    assert 'catch(err){showError("error",err.message)' in script  # login form shows it
