"""Fast host-identity category tests; no listener, DNS, browser or actual interface."""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
from types import SimpleNamespace as NS

import pytest

import lan_interfaces
import portal
from portal_page_js import JS
from portal_url_contract import SVG_NAMESPACE, assert_no_literal_http_destination


@pytest.fixture
def network(monkeypatch):
    def row(address, family=socket.AF_INET):
        return NS(address=address, family=family)

    addresses = {
        "Ethernet": [row("192.168.1.5"), row("fd12::5", socket.AF_INET6)],
        "Wi-Fi": [row("192.168.1.7"), row("fe80::7%wlan0", socket.AF_INET6)],
        "old": [row("192.168.1.8")],
        "unknown": [row("192.168.1.10")],
        "loop": [row("127.0.0.2")],
    }
    states = {"Ethernet": NS(isup=True), "Wi-Fi": NS(isup=True),
              "old": NS(isup=False), "loop": NS(isup=True)}
    monkeypatch.setattr(lan_interfaces, "_load_psutil",
                        lambda: NS(net_if_addrs=lambda: addresses, net_if_stats=lambda: states))
    return addresses, states


@pytest.mark.parametrize("peer,expected", [
    ("192.168.1.5", True), ("192.168.1.7", True),
    ("::ffff:192.168.1.7", True), ("fd12::5", True),
    ("192.168.1.8", False), ("192.168.1.9", False),
    ("192.168.1.10", False), ("fe80::7%wlan0", False),
    ("fd12::6", False), ("smoothcast.local", False),
    ("127.0.0.2", False), ("127.0.0.1", True), ("::1", True),
    ("0.0.0.0", False), ("224.0.0.1", False), ("not-an-ip", False),
])
def test_host_identity_category(network, peer, expected):
    server = NS(server_address=("192.168.1.5", 666))
    assert portal._PortalHTTPServer.is_host_client(server, peer) is expected


def test_host_identity_does_not_reuse_removed_or_down_address(network):
    addresses, states = network
    server = NS(server_address=("192.168.1.5", 666))
    check = portal._PortalHTTPServer.is_host_client
    assert check(server, "192.168.1.7")
    states["Wi-Fi"].isup = False
    assert not check(server, "192.168.1.7")
    states["Wi-Fi"].isup = True
    addresses["Wi-Fi"] = []
    assert not check(server, "192.168.1.7")


def test_interface_failure_cannot_grant_host_and_known_bound_still_works(monkeypatch):
    def unavailable():
        raise OSError("enumeration denied")
    monkeypatch.setattr(lan_interfaces, "_load_psutil",
                        lambda: NS(net_if_addrs=unavailable, net_if_stats=lambda: {}))
    server = NS(server_address=("192.168.1.5", 666))
    check = portal._PortalHTTPServer.is_host_client
    assert not check(server, "192.168.1.7")
    assert check(server, "192.168.1.5")
    monkeypatch.setattr(lan_interfaces, "_load_psutil", lambda: None)
    assert not check(server, "192.168.1.7")
    assert check(server, "127.0.0.1")
    assert not check(NS(server_address=("0.0.0.0", 666)), "127.0.0.1")


def test_ipv6_mirror_is_host_even_if_primary_binds_ipv4_loopback():
    assert portal._PortalHTTPServer.is_host_client(
        NS(server_address=("127.0.0.1", 666)), "::1")


HARNESS = r"""
const SESSION_RESTORE_RETRY_MS=[500,1000,2000,3000];
let PIN_REQUIRED=false,stalePage=false,lastRestoreEpoch="",replies=[],requests=[],joined=[],lost=false;
function setTimeout(fn){fn()}
function reloadForChangedBuild(){return false}
function matchingBuild(){return true}
function enterRoom(d){joined.push(d)}
async function fetchSession(){
  const data=replies.shift();if(!data)throw Error("offline");
  return {response:{status:200,ok:true},data}
}
async function post(path,body){
  requests.push([path,body]);if(lost)throw Error("lost reply");
  return host;
}
const guest={ok:true,csrf:"guest-csrf",participant:{name:"Owner"},local_host:true,room:{can_rename:false}};
const host={...guest,csrf:"fresh-csrf",room:{can_rename:true}};
"""

CHECKS = r"""
(async()=>{
 const out=[];
 for(const c of [
  {name:"local",data:guest},
  {name:"remote",data:{...guest,local_host:false}},
  {name:"PIN",data:guest,pin:true},
  {name:"already host",data:host},
  {name:"lost reply",data:guest,lost:true,next:host},
  {name:"failed login",data:guest,lost:true,next:guest}
 ]){
   PIN_REQUIRED=!!c.pin;lost=!!c.lost;requests=[];joined=[];
   replies=[c.data,...(c.next?[c.next]:[])];
   const restored=await restoreSession();
   out.push({name:c.name,restored,requests,joined:joined.map(j=>j.csrf)});
 }
 console.log(JSON.stringify(out));
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_local_session_recovery_category_reuses_same_origin_and_fresh_csrf():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js unavailable; browser recovery contract unverified")
    start = JS.index("  async function restoreSession(){")
    source = JS[start:JS.index("  function restore(){", start)]
    result = subprocess.run([node, "-"], input=HARNESS + source + CHECKS,
                            text=True, capture_output=True, check=True, timeout=10)
    login = [["/api/login", {"pin": "", "name": "Owner"}]]
    assert json.loads(result.stdout) == [
        {"name": "local", "restored": True, "requests": login, "joined": ["fresh-csrf"]},
        {"name": "remote", "restored": True, "requests": [], "joined": ["guest-csrf"]},
        {"name": "PIN", "restored": True, "requests": [], "joined": ["guest-csrf"]},
        {"name": "already host", "restored": True, "requests": [], "joined": ["fresh-csrf"]},
        {"name": "lost reply", "restored": True, "requests": login, "joined": ["fresh-csrf"]},
        {"name": "failed login", "restored": True, "requests": login, "joined": ["guest-csrf"]},
    ]


@pytest.fixture(scope="module")
def assembled_room():
    return portal._page().decode("utf-8")


def test_same_origin_room_has_no_literal_http_destination(assembled_room):
    assert_no_literal_http_destination(assembled_room)
    assert 'id="recoveryDirect"' in assembled_room


@pytest.mark.parametrize("injection", [
    '<script>link.href="http://127.0.0.1"+(location.port?":"+location.port:"")+"/#advancedPanel";</script>',
    '<img src="http://example.invalid/pixel">',
    '<script>fetch("http://example.invalid/")</script>',
    '<a href="HTTP://example.invalid/">external</a>',
    '<svg xmlns="http://example.invalid/">',
])
def test_current_url_contract_rejects_legacy_redirect_and_external_literals(assembled_room, injection):
    assert_no_literal_http_destination(assembled_room)
    with pytest.raises(AssertionError, match="literal HTTP destination"):
        assert_no_literal_http_destination(assembled_room + injection)


def test_only_the_exact_svg_namespace_is_exempt():
    assert_no_literal_http_destination(f"<svg {SVG_NAMESPACE}></svg>")
    with pytest.raises(AssertionError, match="literal HTTP destination"):
        assert_no_literal_http_destination(f'<svg {SVG_NAMESPACE}></svg><a href="http://www.w3.org/2000/svg">')


@pytest.mark.parametrize("rows,state", [
    (None, NS(isup=True)),
    (42, NS(isup=True)),
    ("192.168.1.5", NS(isup=True)),
    ({"address": "192.168.1.5"}, NS(isup=True)),
    ([NS(address="192.168.1.5", family=socket.AF_INET)], NS(isup="true")),
    ([NS(address="192.168.1.5", family=socket.AF_INET)], NS(isup=1)),
    ([NS(address="192.168.1.5", family=socket.AF_INET)], None),
    ([NS(address="192.168.1.5", family=None)], NS(isup=True)),
])
def test_malformed_interface_evidence_never_grants_host(rows, state):
    assert not lan_interfaces.owns_live_peer_address(
        "192.168.1.5", interface_addrs=lambda: {"bad": rows},
        interface_stats=lambda: {"bad": state})


def test_bad_interface_does_not_hide_independent_valid_interface():
    row = NS(address="192.168.1.5", family=socket.AF_INET)
    assert lan_interfaces.owns_live_peer_address(
        "192.168.1.5", interface_addrs=lambda: {"bad": None, "good": [row]},
        interface_stats=lambda: {"bad": NS(isup=True), "good": NS(isup=True)})


@pytest.mark.parametrize("peer", ["smoothcast.local", "fe80::1%eth0", "127.0.0.2",
                                  "0.0.0.0", "::", "224.0.0.1"])
def test_invalid_exact_peer_is_denied_before_enumeration(peer, monkeypatch):
    def forbidden():
        raise AssertionError("invalid peer must not enumerate interfaces")
    monkeypatch.setattr(lan_interfaces, "_load_psutil", forbidden)
    assert not lan_interfaces.owns_live_peer_address(peer)


def test_invalid_enumeration_result_fails_closed():
    def unavailable():
        raise TypeError("malformed interface result")
    assert not lan_interfaces.owns_live_peer_address(
        "192.168.1.5", interface_addrs=unavailable, interface_stats=lambda: {})
