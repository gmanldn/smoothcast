"""Owner's first-run join screen (#3421): copy only, chosen by the same check login() uses."""
from __future__ import annotations

import re
import shutil
import subprocess

import pytest

import js_slice
import portal
import portal_host_welcome as welcome
import portal_page_lean
from test_portal import PIN, PortalRig

JARGON = re.compile(r"\b(receivers?|hosts?|acquisitions?|acquire|worker|chunk|offset|advertised)\b", re.I)


@pytest.fixture
def rig():
    value = PortalRig()
    yield value
    value.close()


def _page(rig):
    status, body, headers = rig.request("GET", "/")
    assert status == 200 and headers.get("Cache-Control") == "no-store"
    return body.decode("utf-8")


def test_browser_on_this_computer_gets_the_owner_screen(rig, monkeypatch):
    monkeypatch.setattr(welcome, "suggested_name", lambda: "Sam")
    monkeypatch.setattr(rig.server, "pin_required", False)  # the default open house
    assert rig.server.is_host_client("127.0.0.1")  # the rig binds loopback: real check, not patched
    html = _page(rig)
    assert f'<h2 id="joinTitle">{welcome.HOST_TITLE}</h2>' in html
    assert f'<p class="eyebrow">{welcome.HOST_EYEBROW}</p>' in html
    assert welcome.HOST_INTRO in html and welcome.INTRO not in html
    assert '<input id="name" name="name" maxlength="40" value="Sam"' in html
    assert 'const HOST_CLIENT="1"==="1"' in html
    assert "__HOST_CLIENT__" not in html


def test_other_devices_get_the_unchanged_guest_page(rig, monkeypatch):
    monkeypatch.setattr(rig.server, "pin_required", False)
    monkeypatch.setattr(rig.server, "is_host_client", lambda _client: False)
    html = _page(rig)
    expected = portal_page_lean.without_comments(  # as it is sent
        portal._page(room_name=rig.server.room.name, pin_required=rig.server.pin_required)).decode()
    assert html == expected
    assert '<h2 id="joinTitle">Join the house</h2>' in html and welcome.INTRO in html
    # The JS keeps the owner title as a literal for room renders; the served heading must be the guest one.
    assert f'<h2 id="joinTitle">{welcome.HOST_TITLE}</h2>' not in html and welcome.HOST_INTRO not in html
    assert re.search(r'<input id="name"[^>]*value=', html) is None
    assert 'const HOST_CLIENT="0"==="1"' in html
    # Only the flag differs from what the owner's browser gets.
    owner = portal._page(room_name=rig.server.room.name, pin_required=rig.server.pin_required,
                         host_client=True).decode()
    assert owner != html


def test_with_a_house_pin_the_owner_keeps_the_pin_form(rig):
    """This page cannot show the owner the PIN, so it must not pretend they can skip it."""
    assert rig.server.pin_required and rig.server.is_host_client("127.0.0.1")
    html = _page(rig)
    assert html == portal_page_lean.without_comments(portal._page(room_name=rig.server.room.name, pin_required=True)).decode()
    assert f'<h2 id="joinTitle">{welcome.HOST_TITLE}</h2>' not in html and 'const HOST_CLIENT="0"==="1"' in html


def test_the_owner_screen_grants_nothing_login_still_checks_the_pin(rig):
    assert rig.server.is_host_client("127.0.0.1")
    origin = f"http://{rig.host}"
    status, _body, headers = rig.request("POST", "/api/login", {"pin": "000000", "name": "Sam"}, origin=origin)
    assert status == 401 and "Set-Cookie" not in headers
    status, _body, headers = rig.request("POST", "/api/login", {"pin": PIN, "name": "Sam"}, origin=origin)
    assert status == 200 and "Set-Cookie" in headers


def test_suggested_name_is_escaped_into_the_value_attribute():
    html = welcome.apply('<input id="name" name="name" maxlength="40" placeholder="x">',
                         host_client=True, name='"><script>x</script>')
    assert "<script>" not in html
    assert 'value="&quot;&gt;&lt;script&gt;x&lt;/script&gt;"' in html


@pytest.mark.parametrize(("user", "gecos", "expected"), [
    ("sam", "Sam Owner,,,", "Sam"),            # first name only: the surname is never prefilled
    ("sam", "  Sam   Owner  ", "Sam"),
    ("sam", "", ""),                          # a login name is not a real name: leave it blank
    ("", "", ""),
    ("sam", "X" * 60, "X" * 40),
])
def test_suggested_name_is_the_first_name_or_blank(user, gecos, expected):
    assert welcome.suggested_name(user=user, gecos=gecos) == expected


def test_blank_suggestion_leaves_the_name_for_the_owner_to_type():
    html = welcome.apply('<input id="name" name="name" maxlength="40" placeholder="x">', host_client=True, name="")
    assert "value=" not in html


def test_owner_copy_uses_plain_words():
    for text in (welcome.HOST_EYEBROW, welcome.HOST_TITLE, welcome.HOST_INTRO):
        assert not JARGON.search(text), text
    js = portal._page(host_client=True, pin_required=False).decode()
    assert "You are on the computer that runs SmoothCast." in js and '"Open SmoothCast"' in js


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
@pytest.mark.parametrize("owner", [True, False])
def test_join_copy_survives_room_renders_for_the_owner_only(owner):
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    join = js_slice.functions(script, "configureOpenJoin")
    identity = script[script.index("function renderRoomIdentity(room){"):script.index("function renderRoom(room){")]
    harness = (
        "const assert=require('node:assert/strict');\n"
        f"const HOST_CLIENT={'true' if owner else 'false'};\n"
        "const window={};\n"
        "const el={pinRow:{hidden:false},pin:{required:true,value:''},loginHint:{textContent:''},"
        "joinTitle:{textContent:''},homeHeading:{textContent:''}};\n"
        "const $=id=>el[id],loginButton={textContent:''},document={activeElement:null};\n")
    title = welcome.HOST_TITLE if owner else "Join Lounge"
    button = "Open SmoothCast" if owner else "Join"
    scenario = (
        "configureOpenJoin();renderRoomIdentity({name:'Lounge'});\n"
        f"assert.equal(el.joinTitle.textContent,{title!r});\n"
        f"assert.equal(loginButton.textContent,{button!r});\n")
    subprocess.run(["node", "-"], input=harness + join + identity + scenario, text=True, check=True, timeout=30)
