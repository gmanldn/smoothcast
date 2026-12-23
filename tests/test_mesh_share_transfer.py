"""Direct Smart Share ticketing and durable receiver checkpoints."""
from __future__ import annotations

import hashlib
import http.client
from io import BytesIO
import json
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import browser_range_transport
import mesh_acquisition_transfer
import mesh_share_app
import mesh_share_app_transfer
import mesh_share_rpc
import mesh_share_revocation_cleanup
import mesh_share_revocation_delivery
import mesh_share_transfer as share
import portal_pool
import portal_routing
import portal_share_http
import portal_uploads
import share_ledger
import pytest


def test_share_ticket_is_bound_to_the_recipient_lan_address(tmp_path):
    source = tmp_path / "source.bin"
    payload = b"data"
    source.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    server = mesh_acquisition_transfer.TransferServer("127.0.0.1")
    try:
        sender = share.ShareSender(server)
        ticket = sender.issue("sharejob01", source, len(payload), digest, "a" * 32, "127.0.0.1")
        assert ticket["sha256"] == digest and ticket["recipient_node"] == "a" * 32
        assert server._tickets["sharejob01"][4] == "127.0.0.1"
        sender.revoke("sharejob01")
        assert "sharejob01" not in server._tickets
    finally:
        server.close()


def test_authenticated_share_rpc_carries_only_scoped_ticket_control():
    node = "d" * 32
    issued = []
    revoked = []
    media_revoked = []
    worker = mesh_share_rpc.ShareWorker(
        lambda token, recipient, address: issued.append((token, recipient, address)) or {
            "job": "sharejob04", "port": 3210, "token": "t" * 32, "size": 7,
            "sha256": "a" * 64, "recipient_node": recipient,
            "origin_upload_id": "upload04", "content_key": "a" * 64},
        lambda job, recipient: revoked.append((job, recipient)) or True,
        lambda origin, upload, key: media_revoked.append((origin, upload, key)) or True)
    coordinator = mesh_share_rpc.ShareCoordinator(
        lambda target, message: worker.handle(message, sender=node, sender_ip="10.0.0.8"))
    ticket = coordinator.ticket("source", "s" * 43, "r" * 24)
    assert ticket["recipient_node"] == node and ticket["sha256"] == "a" * 64
    assert issued == [("s" * 43, node, "10.0.0.8")]
    assert coordinator.revoke("source", ticket["job"], "q" * 24)
    assert revoked == [(ticket["job"], node)]
    assert coordinator.revoke_media("source", "upload_01", "b" * 64, "r" * 24)
    assert media_revoked == [(node, "upload_01", "b" * 64)]
    with pytest.raises(mesh_share_rpc.ShareWireError):
        mesh_share_rpc.parse({"v": 1, "t": "media_revoke", "upload": "../secret",
                              "content_key": "b" * 64, "request": "r" * 24})
    assert portal_routing.match("POST", "/api/share/pull").csrf is True
    assert portal_routing.match("GET", "/api/share/pull/" + "1" * 24).auth is True
    assert portal_routing.match("POST", "/api/share/pull/" + "1" * 24 + "/pause").csrf is True


def test_share_url_discovers_mesh_source_by_lan_host(tmp_path):
    share_node = mesh_share_app.ShareNode(SimpleNamespace(uploads=None), "127.0.0.1")
    try:
        class Bridge:
            def peer_for_address(self, address):
                return SimpleNamespace(node_id="a" * 32) if address == "10.0.0.7" else None

        share_node.bridge = Bridge()
        calls = []
        share_node.start_pull = lambda node, token: calls.append((node, token)) or {"id": "1" * 24}
        result = share_node.start_pull_url("http://10.0.0.7:8080/share/" + "s" * 43)
        assert result["id"] == "1" * 24
        assert calls == [("a" * 32, "s" * 43)]
        with pytest.raises(ValueError, match="local"):
            share_node.start_pull_url("https://example.com/share/" + "s" * 43)
    finally:
        share_node.close()


def test_direct_peer_receive_acknowledges_durable_chunks_then_publishes(tmp_path):
    payload = bytes(range(251)) * (share.CHUNK * 2 // 251 + 1)
    payload = payload[:share.CHUNK * 2 + 37]
    source = tmp_path / "source.tar"
    source.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    server = mesh_acquisition_transfer.TransferServer("127.0.0.1")
    try:
        ticket = share.ShareSender(server).issue(
            "sharejob02", source, len(payload), digest, "b" * 32, "127.0.0.1")
        acked = []
        receiver = share.ShareReceiver(tmp_path / "receiver", on_ack=lambda have, total: acked.append((have, total)))
        result = receiver.receive("127.0.0.1", ticket["port"], ticket["job"], ticket["token"],
                                  tmp_path / "pool" / "source.tar", size=len(payload), sha256=digest)
        assert result.read_bytes() == payload
        assert acked == [(share.CHUNK, len(payload)), (share.CHUNK * 2, len(payload)),
                         (len(payload), len(payload))]
        assert not list((tmp_path / "receiver").glob("*.part"))
    finally:
        server.close()


def test_peer_receive_resumes_from_last_fsynced_chunk(tmp_path):
    payload = b"r" * (share.CHUNK * 2 + 9)
    source = tmp_path / "source.bin"
    source.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    server = mesh_acquisition_transfer.TransferServer("127.0.0.1")
    try:
        ticket = share.ShareSender(server).issue(
            "sharejob03", source, len(payload), digest, "c" * 32, "127.0.0.1")
        real_connect = http.client.HTTPConnection
        calls = [0]

        def connect(host, port, *, timeout):
            calls[0] += 1
            inner = real_connect(host, port, timeout=timeout)
            if calls[0] != 1:
                return inner

            class BrokenResponse:
                def __init__(self, response):
                    self.response, self.read_so_far = response, 0

                def __getattr__(self, name):
                    return getattr(self.response, name)

                def getheader(self, name):
                    return self.response.getheader(name)

                def read(self, count):
                    allowed = share.CHUNK + 100 - self.read_so_far
                    if allowed <= 0:
                        return b""
                    block = self.response.read(min(count, allowed))
                    self.read_so_far += len(block)
                    return block

            class BrokenConnection:
                def request(self, *args, **kwargs):
                    inner.request(*args, **kwargs)

                def getresponse(self):
                    return BrokenResponse(inner.getresponse())

                def close(self):
                    inner.close()

            return BrokenConnection()

        dest = tmp_path / "pool" / "source.bin"
        first = share.ShareReceiver(tmp_path / "receiver", connect=connect)
        with pytest.raises(share.ShareTransferError, match="interrupted"):
            first.receive("127.0.0.1", ticket["port"], ticket["job"], ticket["token"],
                          dest, size=len(payload), sha256=digest)
        checkpoint = dest.with_suffix(dest.suffix + ".json")
        assert json.loads(checkpoint.read_text())["offset"] == share.CHUNK
        final = share.ShareReceiver(tmp_path / "receiver").receive(
            "127.0.0.1", ticket["port"], ticket["job"], ticket["token"],
            dest, size=len(payload), sha256=digest)
        assert final.read_bytes() == payload
    finally:
        server.close()


def test_peer_receive_pause_keeps_acknowledged_chunk_and_retries(tmp_path):
    payload = b"p" * (share.CHUNK * 2 + 3)
    digest = hashlib.sha256(payload).hexdigest()
    source = tmp_path / "source.bin"
    source.write_bytes(payload)
    server = mesh_acquisition_transfer.TransferServer("127.0.0.1")
    try:
        ticket = share.ShareSender(server).issue(
            "sharejob05", source, len(payload), digest, "e" * 32, "127.0.0.1")
        paused = threading.Event()
        receiver = share.ShareReceiver(tmp_path / "pause", on_ack=lambda have, _total:
                                       paused.set() if have == share.CHUNK else None)
        dest = tmp_path / "ready" / "source.bin"
        with pytest.raises(share.ShareTransferError, match="cancelled"):
            receiver.receive("127.0.0.1", ticket["port"], ticket["job"], ticket["token"], dest,
                             size=len(payload), sha256=digest, cancelled=paused.is_set)
        assert dest.with_name(dest.name + ".json").read_text()
        final = share.ShareReceiver(tmp_path / "pause").receive(
            "127.0.0.1", ticket["port"], ticket["job"], ticket["token"], dest,
            size=len(payload), sha256=digest)
        assert final.read_bytes() == payload
    finally:
        server.close()


def test_peer_receive_rejects_changed_source_sha_before_publish(tmp_path):
    payload = b"source bytes"
    source = tmp_path / "source.bin"
    source.write_bytes(payload)
    server = mesh_acquisition_transfer.TransferServer("127.0.0.1")
    try:
        ticket = share.ShareSender(server).issue(
            "sharejob06", source, len(payload), hashlib.sha256(payload).hexdigest(),
            "f" * 32, "127.0.0.1")
        destination = tmp_path / "pool" / "source.bin"
        with pytest.raises(share.ShareTransferError, match="SHA-256"):
            share.ShareReceiver(tmp_path / "in").receive(
                "127.0.0.1", ticket["port"], ticket["job"], ticket["token"], destination,
                size=len(payload), sha256="0" * 64)
        assert not destination.exists()
    finally:
        server.close()


def test_two_node_share_rpc_pulls_and_registers_verified_pool_entry(tmp_path):
    payload = b"arbitrary archive bytes" * 240000
    digest = hashlib.sha256(payload).hexdigest()
    source_uploads = portal_uploads.UploadManager(tmp_path / "source")
    dest_uploads = portal_uploads.UploadManager(tmp_path / "destination")
    dest_uploads._disk_usage = lambda _root: SimpleNamespace(free=1 << 50)
    source_server = SimpleNamespace(uploads=source_uploads)
    dest_server = SimpleNamespace(uploads=dest_uploads)
    source = dest = None
    try:
        created = source_uploads.create("source-owner", "bundle.tar", len(payload),
                                        storage_only=True, expected_sha256=digest)
        source_uploads.append("source-owner", created["id"],
                              f"bytes 0-{len(payload) - 1}/{len(payload)}", len(payload),
                              BytesIO(payload))
        source_uploads.finalize("source-owner", created["id"], storage_only=True)
        source_ledger = portal_pool.ledger_for(source_server)
        source_ledger.note_started(created["id"], "bundle.tar", len(payload), "Sender", "source-peer",
                                   storage_only=True, source_digest=digest)
        source_ledger.note_complete(created["id"])
        share_token = source_ledger.share_token(created["id"])
        source = mesh_share_app.ShareNode(source_server, "127.0.0.1")
        source_node, dest_node = "a" * 32, "b" * 32
        source.bridge = SimpleNamespace(local_node_id=lambda: source_node)

        class FakeBridge:
            def member(self, node):
                return SimpleNamespace(address="127.0.0.1") if node == source_node else None

            def local_node_id(self):
                return dest_node

            def send(self, _node, message):
                return source.worker.handle(message, sender=dest_node, sender_ip="127.0.0.1")

        dest = mesh_share_app.ShareNode(dest_server, "127.0.0.1")
        dest.bridge = FakeBridge()
        started = dest.start_pull(source_node, share_token)
        future = dest._pull_futures[started["id"]]
        future.result(timeout=20)
        progress = dest.pull_status(started["id"])
        assert progress["state"] == "complete" and progress["received"] == len(payload)
        rows, _asks = portal_pool._shared_rows(dest_server, "")
        received = next(row for row in rows if row["title"] == "bundle.tar")
        assert received["state"] == "ready" and received["kind"] == "other"
        entry = next(row for row in dest_server.share_ledger.entries()
                     if row["name"] == "bundle.tar")
        assert entry["peer_received"] is True
        assert source_server.share_ledger.entries()[0]["issued_to"] == [dest_node]
        assert (tmp_path / "destination" / f"{entry['storage_upload_id']}.tar").read_bytes() == payload
        assert not source._tickets
    finally:
        if dest is not None:
            dest.close()
        if source is not None:
            source.close()
        source_uploads.close()
        dest_uploads.close()


def test_two_node_share_rpc_pulls_and_revokes_verified_peer_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh_share_revocation_cleanup, "schedule", lambda _node: True)
    payload = b"arbitrary archive bytes" * 240000
    digest = hashlib.sha256(payload).hexdigest()
    source_uploads = portal_uploads.UploadManager(tmp_path / "source")
    dest_uploads = portal_uploads.UploadManager(tmp_path / "destination")
    dest_uploads._disk_usage = lambda _root: SimpleNamespace(free=1 << 50)
    source_server = SimpleNamespace(uploads=source_uploads)
    dest_server = SimpleNamespace(uploads=dest_uploads)
    source = dest = None
    try:
        created = source_uploads.create("source-owner", "bundle.tar", len(payload),
                                        storage_only=True, expected_sha256=digest)
        source_uploads.append("source-owner", created["id"],
                              f"bytes 0-{len(payload) - 1}/{len(payload)}", len(payload),
                              BytesIO(payload))
        source_uploads.finalize("source-owner", created["id"], storage_only=True)
        source_ledger = portal_pool.ledger_for(source_server)
        source_ledger.note_started(created["id"], "bundle.tar", len(payload), "Sender", "source-peer",
                                   storage_only=True, source_digest=digest)
        source_ledger.note_complete(created["id"])
        share_token = source_ledger.share_token(created["id"])
        source = mesh_share_app.ShareNode(source_server, "127.0.0.1")
        source_node, dest_node = "a" * 32, "b" * 32
        source.bridge = SimpleNamespace(local_node_id=lambda: source_node)

        class FakeBridge:
            def member(self, node):
                return SimpleNamespace(address="127.0.0.1") if node == source_node else None

            def local_node_id(self):
                return dest_node

            def send(self, _node, message):
                return source.worker.handle(message, sender=dest_node, sender_ip="127.0.0.1")

        dest = mesh_share_app.ShareNode(dest_server, "127.0.0.1")
        dest.bridge = FakeBridge()
        started = dest.start_pull(source_node, share_token)
        future = dest._pull_futures[started["id"]]
        future.result(timeout=20)
        progress = dest.pull_status(started["id"])
        assert progress["state"] == "complete" and progress["received"] == len(payload)
        rows, _asks = portal_pool._shared_rows(dest_server, "")
        received = next(row for row in rows if row["title"] == "bundle.tar")
        assert received["state"] == "ready" and received["kind"] == "other"
        entry = next(row for row in dest_server.share_ledger.entries()
                     if row["name"] == "bundle.tar")
        assert entry["peer_received"] is True
        assert source_server.share_ledger.entries()[0]["issued_to"] == [dest_node]
        peer_copy = tmp_path / "destination" / f"{entry['storage_upload_id']}.tar"
        assert peer_copy.read_bytes() == payload
        assert not source._tickets

        class OriginBridge:
            def local_node_id(self):
                return source_node

            def member(self, node):
                return SimpleNamespace(address="127.0.0.1") if node == dest_node else None

            def send(self, _node, message):
                return dest.worker.handle(message, sender=source_node, sender_ip="127.0.0.1")

        source.bridge = OriginBridge()
        source_entry = source_server.share_ledger.entries()[0]
        assert source_server.share_ledger.remove_with_revocation(
            share_ledger.entry_id(source_entry["upload_id"]), source_node, digest) == [dest_node]
        source_uploads.remove_room_media(source_entry["upload_id"], source_entry["name"])
        assert mesh_share_revocation_delivery.deliver(source) == 1
        assert source_server.share_ledger.pending_revocations(dest_node) == []
        assert dest_server.share_ledger.has_peer_revocation(source_node, source_entry["upload_id"], digest)
        assert portal_pool._shared_rows(dest_server, "")[0] == []
        assert mesh_share_revocation_cleanup.cleanup(dest) == 1
        assert not peer_copy.exists()
    finally:
        if dest is not None:
            dest.close()
        if source is not None:
            source.close()
        source_uploads.close()
        dest_uploads.close()


def test_resume_capacity_reserves_only_unreceived_bytes(tmp_path, monkeypatch):
    """A durable partial already occupies disk, so retry only needs its missing tail."""
    size, offset = 10_000, 8_000
    uploads = portal_uploads.UploadManager(tmp_path / "destination")
    uploads._disk_usage = lambda _root: SimpleNamespace(
        free=portal_uploads.MIN_FREE_BYTES + size - offset)
    server = SimpleNamespace(uploads=uploads)
    node_id, source_id, token = "b" * 32, "a" * 32, "s" * 43
    ticket = {"port": 1234, "job": "resumejob123", "token": "t" * 32,
              "name": "resume.bin", "size": size, "sha256": "0" * 64,
              "recipient_node": node_id, "origin_upload_id": "origin-upload",
              "content_key": "0" * 64}

    class FakeBridge:
        def member(self, node):
            return SimpleNamespace(address="127.0.0.1") if node == source_id else None

        def local_node_id(self):
            return node_id

        def send(self, _node, message):
            return {"ok": True, "verdict": "ticket", "request": message["request"], **ticket}

    class Runtime:
        def scope(self, **_kwargs):
            return object()

        def submit(self, *_args):
            return object()

    monkeypatch.setattr(share.ShareReceiver, "_load",
                        staticmethod(lambda *_args: {"offset": offset, "chunks": []}))
    monkeypatch.setattr(mesh_share_app_transfer.task_runtime, "shared", lambda: Runtime())
    node = object.__new__(mesh_share_app.ShareNode)
    node.portal_server = server
    node.bridge = FakeBridge()
    node._lock = threading.RLock()
    node._pulls = {}
    node._pull_futures = {}
    node._pull_cancel = {}
    node._pull_uploads = {}
    try:
        started = node.start_pull(source_id, token)
        assert started["state"] == "receiving"
    finally:
        uploads.close()


def test_not_local_owner_browser_source_pulls_directly_into_peer_pool(tmp_path):
    payload = b"browser-owned Not local content" * 18000
    digest = hashlib.sha256(payload).hexdigest()
    owner_key = "e" * 64
    source_server = SimpleNamespace(uploads=portal_uploads.UploadManager(tmp_path / "not-local"),
                                    browser_ranges=browser_range_transport.RangeRegistry(),
                                    _smart_share_sources={})
    dest_server = SimpleNamespace(uploads=portal_uploads.UploadManager(tmp_path / "receiver"))
    dest_server.uploads._disk_usage = lambda _root: SimpleNamespace(free=1 << 50)
    source_ledger = portal_pool.ledger_for(source_server)
    placeholder = source_ledger.note_not_local("camera-roll.bin", len(payload), digest,
                                               "Sender", "source-peer")
    token = source_ledger.share_token(placeholder)
    source = dest = None
    pump_stop = threading.Event()
    try:
        session = source_server.browser_ranges.create(owner_key, len(payload))
        source_server._smart_share_sources[placeholder] = (owner_key, session.id)
        source = mesh_share_app.ShareNode(source_server, "127.0.0.1")
        source_node, dest_node = "f" * 32, "9" * 32
        source.bridge = SimpleNamespace(local_node_id=lambda: source_node)

        class FakeBridge:
            def member(self, node):
                return SimpleNamespace(address="127.0.0.1") if node == source_node else None

            def local_node_id(self):
                return dest_node

            def send(self, _node, message):
                return source.worker.handle(message, sender=dest_node, sender_ip="127.0.0.1")

        def browser_pump():
            while not pump_stop.is_set():
                request = session.poll(owner_key)
                if request is None:
                    time.sleep(0.002)
                    continue
                block = payload[request["offset"]:request["offset"] + request["length"]]
                session.reply(owner_key, request["id"], block)

        pump = threading.Thread(target=browser_pump, daemon=True)
        pump.start()
        dest = mesh_share_app.ShareNode(dest_server, "127.0.0.1")
        dest.bridge = FakeBridge()
        started = dest.start_pull(source_node, token)
        dest._pull_futures[started["id"]].result(timeout=20)
        assert dest.pull_status(started["id"])["state"] == "complete"
        imported = next(row for row in dest_server.share_ledger.entries()
                        if row["name"] == "camera-roll.bin")
        assert imported["state"] == "complete" and imported["peer_received"] is True
        path = tmp_path / "receiver" / f"{imported['storage_upload_id']}.bin"
        assert path.read_bytes() == payload
        assert not source_server.browser_ranges.get(owner_key, session.id).source._cancelled
    finally:
        pump_stop.set()
        if dest is not None:
            dest.close()
        if source is not None:
            source.close()
        source_server.browser_ranges.close()
        source_server.uploads.close()
        dest_server.uploads.close()


def test_not_local_share_link_redirects_to_live_source_and_refuses_offline(tmp_path):
    payload = b"owner browser keeps this file" * 1000
    digest = hashlib.sha256(payload).hexdigest()
    owner_key = "1" * 64
    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    server = SimpleNamespace(uploads=uploads, browser_ranges=browser_range_transport.RangeRegistry(),
                             server_address=("127.0.0.1", 8080), _smart_share_sources={})
    source = None
    stop = threading.Event()
    try:
        ledger = portal_pool.ledger_for(server)
        upload_id = ledger.note_not_local("photo.bin", len(payload), digest, "Owner", "source")
        token = ledger.share_token(upload_id)
        session = server.browser_ranges.create(owner_key, len(payload))
        server._smart_share_sources[upload_id] = (owner_key, session.id)
        source = mesh_share_app.ShareNode(server, "127.0.0.1")
        server.mesh_share_node = source

        def browser_pump():
            while not stop.is_set():
                request = session.poll(owner_key)
                if request:
                    start = request["offset"]
                    session.reply(owner_key, request["id"], payload[start:start + request["length"]])
                else:
                    time.sleep(0.002)

        pump = threading.Thread(target=browser_pump, daemon=True)
        pump.start()

        class Handler:
            client_address = ("127.0.0.1", 43123)

            def __init__(self):
                self.server = server
                self.headers = {}
                self.sent = []

            def _error(self, status, message):
                self.sent.append(("error", status, message))

            def send_response(self, status):
                self.sent.append(("status", status))

            def send_header(self, name, value):
                self.sent.append((name.lower(), value))

            def end_headers(self):
                pass

        handler = Handler()
        assert portal_share_http.route(handler, "GET", "/share/" + token)
        location = dict((item[0], item[1]) for item in handler.sent
                        if len(item) == 2 and item[0] == "location")["location"]
        parts = urlsplit(location)
        conn = http.client.HTTPConnection("127.0.0.1", parts.port, timeout=5)
        try:
            conn.request("GET", parts.path)
            response = conn.getresponse()
            assert response.status == 200 and response.read() == payload
        finally:
            conn.close()

        server.browser_ranges.remove(session.id)
        handler = Handler()
        assert portal_share_http.route(handler, "GET", "/share/" + token)
        assert handler.sent == [("error", 503, "The original file source is offline. Ask its owner to reopen Smart Share or reselect it.")]
    finally:
        stop.set()
        if source is not None:
            source.close()
        server.browser_ranges.close()
        uploads.close()


def test_mobile_share_link_and_qr_open_same_direct_download():
    """The production Smart Share disk-full flow renders and opens its bearer link on a phone."""
    import base64
    import json
    import pytest
    from browser_journeys import OPT_IN, SKIP_REASON, Room, chromium
    import segno
    from io import BytesIO

    if not OPT_IN:
        pytest.skip(SKIP_REASON)
    room = Room([])
    token = "s" * 43
    url = room.origin + "/share/" + token
    qr_image = BytesIO()
    segno.make_qr(url, error="m").save(qr_image, kind="png", scale=4, border=4)
    qr = base64.b64encode(qr_image.getvalue()).decode("ascii")
    payload = b"mobile upload payload"
    calls = []
    try:
        with chromium() as browser:
            context = browser.new_context(viewport={"width": 360, "height": 740},
                                          has_touch=True, is_mobile=True, device_scale_factor=3,
                                          accept_downloads=True, service_workers="block")
            page = context.new_page()
            page.goto(room.origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Pixel")
            page.locator("#loginForm button").tap()
            page.locator("#playbackHeading").wait_for(state="attached")
            page.locator('nav a[href="#mediaPanel"]').tap()
            page.locator("#mediaPanel").wait_for(state="visible")

            def disk_full(route):
                calls.append((route.request.method, route.request.url))
                route.fulfill(status=507, content_type="application/json",
                              body='{"error":"No pool space is available.","code":"upload.disk_full"}')

            def create_share(route):
                calls.append((route.request.method, route.request.url, route.request.post_data_json))
                route.fulfill(status=201, content_type="application/json", body=(
                    '{"ok":true,"url":' + json.dumps(url) +
                    ',"qr_url":' + json.dumps(url + "/qr.png") +
                    ',"state":"not_local","source_id":"' + "n" * 32 + '"}'))

            page.route(room.origin + "/api/uploads", disk_full)
            page.route(room.origin + "/api/share", create_share)
            page.route(url + "/qr.png", lambda route: route.fulfill(
                status=200, content_type="image/png", body=base64.b64decode(qr)))
            page.route(url, lambda route: (calls.append(("GET", route.request.url)), route.fulfill(
                status=200, headers={"Content-Disposition": "attachment; filename=shared.bin",
                                    "Content-Type": "application/octet-stream"}, body=b"shared bytes")))

            page.locator("#smartUploadHeading").tap()
            with page.expect_file_chooser() as chooser:
                page.locator("#smartShareOpen").tap()
            chooser.value.set_files({"name": "shared.bin", "mimeType": "application/octet-stream",
                                     "buffer": payload})
            page.locator("#smartUploadStart").tap()
            anchor = page.locator("#smartShareLinks a")
            anchor.wait_for(state="visible")
            image = page.locator("#smartShareLinks img")
            image.wait_for(state="visible")
            assert image.get_attribute("src") == url + "/qr.png"
            page.wait_for_function("""() => { const img=document.querySelector('#smartShareLinks img');
              return img && img.complete && img.naturalWidth > 0 && img.naturalHeight > 0; }""")
            assert image.get_attribute("width") == "88"
            assert image.get_attribute("alt") == "QR code for shared.bin"
            assert anchor.get_attribute("href") == url
            with page.expect_download() as pending:
                anchor.tap()
            assert pending.value.suggested_filename == "shared.bin"
            assert calls[0][0:2] == ("POST", room.origin + "/api/uploads")
            assert calls[1][0:2] == ("POST", room.origin + "/api/share")
            body = calls[1][2]
            assert body["not_local"] is True and body["name"] == "shared.bin" and body["size"] == len(payload)
            assert calls[-1] == ("GET", url)
            context.close()
    finally:
        room.close()
