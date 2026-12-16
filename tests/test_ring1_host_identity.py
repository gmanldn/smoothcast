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


def test_created_session_preserves_the_trusted_host_role():
    import threading

    server = NS(
        _lock=threading.RLock(),
        _sessions={},
        _session_key=portal._PortalHTTPServer._session_key,
        _expire_sessions=lambda _now: None,
        clock=lambda: 0.0,
        room=NS(expire_inactive=lambda _now: None,
                join=lambda name, *, now: NS(id="participant")),
    )
    token, _csrf, _participant = portal._PortalHTTPServer.create_session(
        server, "Host", is_host=True)

    session = server._sessions[server._session_key(token)]
    assert session.is_host is True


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


@pytest.mark.parametrize("role", ["host", "house_guest", "view_only", "revoked", "anonymous"])
@pytest.mark.parametrize("op", ["list", "select", "scan", "add", "check", "clear_activity", "check_film", "unknown", []])
def test_receiver_operation_authority_at_execution_boundary(role, op, monkeypatch):
    import threading

    import config_persistence
    import portal_host_receivers as receivers
    from portal_errors import PortalRequestError
    import room_policy

    calls = []
    key = "a" * 64 if role != "anonymous" else None
    session = NS(participant_id="participant", is_host=role == "host")
    sessions = {} if role in ("anonymous", "revoked") else {key: session}
    def caps(participant, host=False):
        return set(room_policy.CAPABILITIES) if host else room_policy.capabilities_for(role)

    server = NS(_sessions=sessions, _lock=threading.RLock(), clock=lambda: 0,
                _expire_sessions=lambda now: None, participant_capabilities=caps)
    server.session_key_has_capability = lambda auth, cap: (
        portal._PortalHTTPServer.session_key_has_capability(server, auth, cap))
    selector = NS(OPS={"list", "select"}, apply=lambda op, payload: calls.append(op) or {"ok": True})
    w = NS(_portal=NS(server=server), receivers=selector, cfg={}, devices=[],
           scan_devices=lambda: calls.append("scan"),
           _scan_done=lambda devices: calls.append("scan_done"),
           _poll_device=lambda: calls.append("poll"))
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: calls.append("save"))
    monkeypatch.setattr(receivers.diagnostics, "run", lambda w, server, op: calls.append(op) or {"ok": True})
    body = {"op": op, "_portal_auth_key": key, "id": "known", "address": "192.168.1.42"}
    known = op in ("list", "select", "scan", "add", "check", "clear_activity", "check_film")
    allowed = (role == "host" or (role == "house_guest" and op in ("list", "select", "scan")))
    if not allowed or not known:
        with pytest.raises(PortalRequestError) as denied:
            receivers.apply(w, body)
        assert denied.value.status == (400 if allowed else 403)
        assert calls == [] and w.cfg == {}
    else:
        result = receivers.apply(w, body)
        assert isinstance(result, dict)
        assert calls == (["save", "scan_done", "poll"] if op == "add" else [op])


RECEIVER_GATE_CHECKS = r"""
const roles=[
 [null,true,true],
 [{can_rename:false,can_manage_receivers:true},false,true],
 [{can_rename:false,can_manage_receivers:false},true,true],
 [{can_rename:true,can_manage_receivers:true},false,false],
 [{can_rename:false,can_manage_receivers:true},false,true],
 [null,true,true],
];
const box={hidden:true},input={hidden:true},add={hidden:true};
const admin=Array.from({length:3},()=>({hidden:true}));
const document={getElementById:id=>admin[["hostReceiverCheck","hostActivityClear","hostFilmCheck"].indexOf(id)]};
let lastRoom=null;
"""


def test_receiver_visibility_follows_capability_and_never_promotes_guest():
    import portal_host_receivers as receivers

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js unavailable; receiver gate unverified")
    page = receivers.panel_html()
    start = page.index("function gate(){")
    gate = page[start:page.index("form.addEventListener", start)]
    checks = """
const output=[];
for(const [room] of roles){
 lastRoom=room;gate();
 output.push([box.hidden,[input,add,...admin].every(el=>el.hidden)]);
}
console.log(JSON.stringify(output));
"""
    result = subprocess.run([node, "-"], input=RECEIVER_GATE_CHECKS + gate + checks,
                            text=True, capture_output=True, check=True, timeout=10)
    assert json.loads(result.stdout) == [
        [True, True], [False, True], [True, True], [False, False], [False, True], [True, True]]


@pytest.mark.parametrize("phase", ["before", "first_error", "backoff", "response"])
def test_loopback_hls_cancellation_fences_network_attempts_and_evidence(monkeypatch, phase):
    """No socket, real time wait or receiver: exercise the actual HLS fetcher."""
    import threading
    from urllib.error import URLError
    from fakecast.media import HlsFetcher, MediaFetchError

    cancelled = threading.Event()
    calls = []
    waits = []
    fetcher = HlsFetcher(cancelled=cancelled)
    if phase == "before":
        cancelled.set()

    class Reply:
        status = 200
        headers = {"Content-Type": "video/mp2t"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, count):
            cancelled.set()
            return b"media"

    def open_resource(request, **kwargs):
        calls.append(request.full_url)
        if phase == "response":
            return Reply()
        if phase == "first_error":
            cancelled.set()
        raise URLError(ConnectionResetError(104, "synthetic reset"))

    def wait(delay):
        waits.append(delay)
        cancelled.set()
        return True

    monkeypatch.setattr(cancelled, "wait", wait)
    monkeypatch.setattr(fetcher, "_check_url", lambda url: ("loopback", "http://127.0.0.1"))
    monkeypatch.setattr(fetcher._opener, "open", open_resource)
    with pytest.raises(MediaFetchError, match="HLS fetch was cancelled"):
        fetcher._get("http://127.0.0.1/segment.ts")
    assert len(calls) == (0 if phase == "before" else 1)
    assert waits == ([0.25] if phase in ("first_error", "backoff") else [])
    assert fetcher.requests == [] and fetcher.bytes_received == 0
    assert fetcher.cors_origins == []


def test_uncancelled_hls_retry_keeps_exactly_one_attempt_budget(monkeypatch):
    import threading
    from urllib.error import URLError
    from fakecast.media import HlsFetcher, MediaFetchError

    cancelled = threading.Event()
    fetcher = HlsFetcher(cancelled=cancelled)
    attempts = []
    waits = []

    def refuse(request, **kwargs):
        attempts.append(request.full_url)
        raise URLError(ConnectionRefusedError(111, "private text"))

    def wait(delay):
        waits.append(delay)
        return False

    monkeypatch.setattr(cancelled, "wait", wait)
    monkeypatch.setattr(fetcher, "_check_url", lambda url: ("loopback", "http://127.0.0.1"))
    monkeypatch.setattr(fetcher._opener, "open", refuse)
    with pytest.raises(MediaFetchError, match="ConnectionRefusedError errno=111"):
        fetcher._get("http://127.0.0.1/segment.ts")
    assert len(attempts) == 2 and waits == [0.25]
    assert fetcher.requests == [] and fetcher.bytes_received == 0


@pytest.mark.parametrize("transition", ["direct", "same_hls", "media_stop", "receiver_stop",
                                        "crash", "reboot", "current"])
@pytest.mark.parametrize("outcome", ["ended", "failed"])
def test_fakecast_hls_evidence_belongs_only_to_current_load(monkeypatch, transition, outcome):
    """Drive real commands with a deterministic late callback; no sockets or threads."""
    from types import SimpleNamespace
    import threading
    from fakecast import receiver as module
    from fakecast.media import FetchResult, MediaFetchError

    receiver = module.FakeCastReceiver()
    client, request = object(), SimpleNamespace(namespace=module.NS_RECEIVER)
    sent, mirrored, workers = [], [], []
    monkeypatch.setattr(receiver, "_send", lambda c, r, n, data: sent.append(data))
    monkeypatch.setattr(receiver, "_broadcast_media_status", lambda c, status: mirrored.append(status))

    class DeferredWorker:
        def __init__(self, *, target, args, **kwargs):
            self.target, self.args = target, args

        def start(self):
            workers.append(self)

        def join(self, timeout):
            pass

    monkeypatch.setattr(module, "threading", SimpleNamespace(
        Thread=DeferredWorker, Event=threading.Event, current_thread=threading.current_thread))
    hls = "http://127.0.0.1/old.m3u8"

    def load(url):
        receiver._media_command(client, request, {"type": "LOAD", "media": {"contentId": url}})

    load(hls)
    old = receiver._fetch_cancelled
    assert len(workers) == 1 and not old.is_set()
    worker = workers[0]
    before = []

    class LateFetcher:
        def __init__(self, *, cancelled, **kwargs):
            assert cancelled is old

        def fetch(self, url, *, on_segment):
            assert url == hls
            if transition == "direct":
                load("http://127.0.0.1/new.mp4")
            elif transition == "same_hls":
                load(hls)
                assert len(workers) == 2
            elif transition == "media_stop":
                receiver._media_command(client, request, {"type": "STOP"})
            elif transition == "receiver_stop":
                receiver._receiver_command(client, request, {"type": "STOP"})
            elif transition == "crash":
                receiver.crash_on_commands.add("GET_STATUS")
                receiver._handle(client, request, {"type": "GET_STATUS"})
            elif transition == "reboot":
                receiver.reboot(delay=0)
                receiver._stopped.clear()  # a restarted listener clears only the global event
            before.extend((receiver._media_state, receiver._current_time, len(sent), len(mirrored)))
            on_segment(17.0, 1)
            if outcome == "failed":
                raise MediaFetchError("synthetic fetch failure")
            return FetchResult(17.0, 1, 1024, True, (), ())

        def failure_context(self):
            return "synthetic context"

    monkeypatch.setattr(module, "HlsFetcher", LateFetcher)
    worker.target(*worker.args)
    if transition != "current":
        assert old.is_set()
        assert [receiver._media_state, receiver._current_time, len(sent), len(mirrored)] == before
        assert receiver.media_fetch_results == [] and receiver.media_fetch_errors == []
    else:
        assert not old.is_set() and receiver._current_time == 17.0
        assert receiver._media_state == "IDLE"
        if outcome == "ended":
            assert len(receiver.media_fetch_results) == 1 and not receiver.media_fetch_errors
            assert sent[-1]["status"][0]["idleReason"] == "FINISHED"
            assert mirrored[-1]["currentTime"] == 17.0
        else:
            assert not receiver.media_fetch_results and len(receiver.media_fetch_errors) == 1
            assert sent[-1]["type"] == "LOAD_FAILED"


def test_virtual_cast_command_jitter_replays_independent_bounded_streams(monkeypatch):
    from types import SimpleNamespace
    from fakecast import receiver as module

    def trace(seed, interleave=False):
        receiver = module.FakeCastReceiver()
        receiver.jitter_commands(seed=seed, max_ms=20)
        waits = []
        monkeypatch.setattr(receiver._stopped, "wait", lambda seconds: waits.append(seconds) or False)
        monkeypatch.setattr(receiver, "_receiver_command", lambda *args: None)
        monkeypatch.setattr(receiver, "_send", lambda *args: None)
        values = []
        for _ in range(16):
            if interleave:
                receiver._handle(None, SimpleNamespace(namespace=module.NS_HEARTBEAT), {"type": "PING"})
            waits.clear()
            receiver._handle(None, SimpleNamespace(namespace=module.NS_RECEIVER), {"type": "GET_STATUS"})
            values.append(waits[0] if waits else 0.0)
        return values

    baseline = trace(7)
    assert all(0 <= delay <= 0.020 for delay in baseline)
    assert len(set(baseline)) > 1
    assert baseline == trace(7) == trace(7, interleave=True)
    assert baseline != trace(29)


def test_virtual_cast_jitter_is_opt_in_overridable_and_interruptible(monkeypatch):
    from types import SimpleNamespace
    from fakecast import receiver as module

    receiver = module.FakeCastReceiver()
    request = SimpleNamespace(namespace=module.NS_MEDIA)
    waits, dispatched = [], []
    monkeypatch.setattr(receiver._stopped, "wait", lambda seconds: waits.append(seconds) or False)
    monkeypatch.setattr(receiver, "_media_command", lambda c, r, data: dispatched.append(data["type"]))
    receiver._handle(None, request, {"type": "PLAY"})
    assert not waits and dispatched == ["PLAY"]
    receiver.jitter_commands(seed=7, max_ms=50)
    receiver.delay_command("PLAY", 0.0)
    receiver._handle(None, request, {"type": "PLAY"})
    receiver._handle(None, request, {"type": "UNKNOWN"})
    assert not waits and dispatched == ["PLAY", "PLAY", "UNKNOWN"]
    receiver.delay_command("PLAY", 0.012)
    receiver._handle(None, request, {"type": "PLAY"})
    assert waits == [0.012] and dispatched[-1] == "PLAY"
    monkeypatch.setattr(receiver._stopped, "wait", lambda seconds: True)
    receiver._handle(None, request, {"type": "PLAY"})
    assert len(dispatched) == 4  # interrupted wait did not dispatch a command
    receiver.command_delays.clear()
    receiver.jitter_commands(seed=7, max_ms=0)
    receiver._handle(None, request, {"type": "PLAY"})
    assert len(dispatched) == 5


@pytest.mark.parametrize("seed,max_ms", [(-1, 20), (2**64, 20), (True, 20),
                                         (1, -1), (1, 51), (1, 1.5), (1, True)])
def test_virtual_cast_jitter_rejects_unbounded_or_malformed_configuration(seed, max_ms):
    from fakecast import FakeCastReceiver

    receiver = FakeCastReceiver()
    with pytest.raises(ValueError, match="jitter"):
        receiver.jitter_commands(seed=seed, max_ms=max_ms)
