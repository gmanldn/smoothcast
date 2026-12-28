"""Verified worker-to-host file transfer over real loopback HTTP (#589)."""
from __future__ import annotations

import hashlib
import os
import http.client

import mesh_acquisition_assignment as core
import mesh_acquisition_executor as executor
import mesh_acquisition_rpc as wire
import mesh_acquisition_transfer as transfer
import pytest

VIDEO = "abcdefghijk"
DATA = b"0123456789" * 5000
SHA = hashlib.sha256(DATA).hexdigest()
NODE = "worker-a"


@pytest.fixture
def server():
    srv = transfer.TransferServer("127.0.0.1")
    yield srv
    srv.close()


def served(server, tmp_path, data=DATA, job="job-00000001"):
    path = tmp_path / "src.mp4"
    path.write_bytes(data)
    return job, server.register(job, path, len(data)), path


def test_server_loop_is_owned_and_cancelled_on_close(server):
    thread = server._thread
    scope = server._server_scope
    assert thread.is_alive()
    assert not scope.cancelled
    server.close()
    assert scope.cancelled
    assert not thread.is_alive()


def test_fetch_downloads_verifies_and_publishes_atomically(server, tmp_path):
    job, token, _ = served(server, tmp_path)
    out = transfer.fetch("127.0.0.1", server.port, job, token, tmp_path / "in" / "x.mp4",
                         expect_size=len(DATA), expect_sha=SHA)
    assert out.read_bytes() == DATA and not list((tmp_path / "in").glob("*.part"))
    if os.name != "nt":  # POSIX permission bits do not exist on Windows
        assert (out.stat().st_mode & 0o777) == 0o600


def test_wrong_hash_or_size_is_never_published(server, tmp_path):
    job, token, _ = served(server, tmp_path)
    dest = tmp_path / "in" / "x.mp4"
    with pytest.raises(transfer.TransferError):
        transfer.fetch("127.0.0.1", server.port, job, token, dest,
                       expect_size=len(DATA), expect_sha="0" * 64)
    assert not dest.exists() and not list((tmp_path / "in").glob("*.part"))
    with pytest.raises(transfer.TransferError):
        transfer.fetch("127.0.0.1", server.port, job, token, dest,
                       expect_size=len(DATA) - 1, expect_sha=SHA)
    assert not dest.exists()


@pytest.mark.parametrize("bad", ["wrong-token-wrong-token", "x" * 24])
def test_wrong_token_unknown_job_and_revoked_tickets_get_404(server, tmp_path, bad):
    job, token, _ = served(server, tmp_path)
    for target in (f"/acq/{job}/{bad}", f"/acq/job-99999999/{token}", "/acq/../etc/passwd", "/"):
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        conn.request("GET", target)
        assert conn.getresponse().status == 404
        conn.close()
    server.revoke(job)
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
    conn.request("GET", f"/acq/{job}/{token}")
    assert conn.getresponse().status == 404
    conn.close()


def test_ticket_expires_and_file_swap_is_refused(tmp_path):
    now = [0.0]
    srv = transfer.TransferServer("127.0.0.1", clock=lambda: now[0])
    try:
        job, token, path = served(srv, tmp_path)
        path.write_bytes(b"short")  # file changed after verification
        with pytest.raises(transfer.TransferError):
            transfer.fetch("127.0.0.1", srv.port, job, token, tmp_path / "o.mp4",
                           expect_size=len(DATA), expect_sha=SHA, attempts=1)
        path.write_bytes(DATA)
        now[0] = transfer.TICKET_SECONDS + 1
        with pytest.raises(transfer.TransferError):
            transfer.fetch("127.0.0.1", srv.port, job, token, tmp_path / "o.mp4",
                           expect_size=len(DATA), expect_sha=SHA, attempts=1)
    finally:
        srv.close()


def test_resume_continues_from_a_partial_file(server, tmp_path):
    job, token, _ = served(server, tmp_path)
    dest = tmp_path / "in" / "x.mp4"
    dest.parent.mkdir()
    dest.with_name("x.mp4.part").write_bytes(DATA[:12345])
    out = transfer.fetch("127.0.0.1", server.port, job, token, dest,
                         expect_size=len(DATA), expect_sha=SHA)
    assert out.read_bytes() == DATA


def test_oversized_stream_is_cut_off(server, tmp_path):
    job, token, _ = served(server, tmp_path, data=DATA * 2)
    with pytest.raises(transfer.TransferError):
        transfer.fetch("127.0.0.1", server.port, job, token, tmp_path / "o.mp4",
                       expect_size=len(DATA), expect_sha=SHA, attempts=1)
    assert not (tmp_path / "o.mp4").exists()


def test_slow_sender_cannot_outlast_the_transfer_deadline(tmp_path):
    """A worker that trickles bytes must hit the deadline, not wait for 1 MiB."""
    import socket
    import threading

    release = threading.Event()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def trickle():
        conn, _ = listener.accept()
        with conn:
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(DATA)
                         + DATA[:10])
            release.wait(30)  # hold the body open: never completes a chunk

    thread = threading.Thread(target=trickle, daemon=True)
    thread.start()
    ticks = iter([0.0])
    dest = tmp_path / "s.mp4"
    try:
        with pytest.raises(transfer.TransferError, match="size or time bound"):
            transfer.fetch("127.0.0.1", listener.getsockname()[1], "job-00000001",
                           "t" * 24, dest, expect_size=len(DATA), expect_sha=SHA,
                           timeout=3.0, deadline=1.0, attempts=1,
                           clock=lambda: next(ticks, 1e9))
    finally:
        release.set()
        thread.join(5)
        listener.close()
    assert not dest.exists() and not dest.with_name("s.mp4.part").exists()


def test_non_lan_endpoint_is_refused_before_any_connection(tmp_path):
    with pytest.raises(transfer.TransferError):
        transfer.fetch("8.8.8.8", 80, "job-00000001", "t" * 24, tmp_path / "o.mp4",
                       expect_size=1, expect_sha=SHA)
    with pytest.raises(ValueError):
        transfer.TransferServer("8.8.8.8")


class Provider:
    def capabilities(self):
        return {"youtube": True}

    def acquire(self, source, directory, stage, progress, cancelled):
        stage("downloading")
        path = directory / "clip.mp4"
        path.write_bytes(DATA)
        return path


def rig(tmp_path, deliver=None, fetcher=None):
    srv = transfer.TransferServer("127.0.0.1")
    ledger = core.AssignmentLedger()
    delivered = []
    state = {}
    host = wire.HostCoordinator(ledger, lambda node, msg: state["worker"].handle(msg, sender="host"))
    ex = executor.RemoteExecutor(tmp_path / "w", Provider(),
                                 lambda sender, msg: {"ok": host.on_message(NODE, msg, 1.0)},
                                 server=srv, retry_wait=lambda s: None)
    worker = wire.WorkerService(ex.start, ex.stop, 1, ticket=ex.ticket)
    ex.bind(worker)
    state["worker"] = worker
    th = transfer.TransferHost(host, tmp_path / "host", lambda node: "127.0.0.1",
                               deliver or (lambda job, path: delivered.append((job, path))),
                               **({"fetcher": fetcher} if fetcher else {}))
    offers = [core.NodeOffer(NODE, trusted=True, live=True, opted_in=True, protocol=1,
                             providers=frozenset({"youtube"}), free_bytes=1 << 40, slots_free=1)]
    return srv, ledger, host, ex, th, offers, delivered


def test_end_to_end_worker_download_transfer_and_exactly_one_queue_add(tmp_path):
    srv, ledger, host, ex, th, offers, delivered = rig(tmp_path)
    try:
        job, _, outcome = host.submit("job-00000001", "youtube", VIDEO, offers, 10, 0.0)
        assert outcome == "accepted"
        ex.join()
        assert th.collect(job) == "queued"
        assert len(delivered) == 1 and delivered[0][1].read_bytes() == DATA
        assert th.collect(job) == "not_ready" and len(delivered) == 1  # replay: no second add
        assert ledger.jobs[job].state == "queued"
    finally:
        srv.close()


def test_failed_transfer_queues_nothing_and_can_be_retried(tmp_path):
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise transfer.TransferError("network dropped")
        return transfer.fetch(*args, **kwargs)

    srv, ledger, host, ex, th, offers, delivered = rig(tmp_path, fetcher=flaky)
    try:
        job, _, _ = host.submit("job-00000001", "youtube", VIDEO, offers, 10, 0.0)
        ex.join()
        assert th.collect(job) == "failed" and delivered == []
        assert ledger.jobs[job].state == "transfer" and not ledger.jobs[job].enqueued
        assert th.collect(job) == "queued" and len(delivered) == 1
    finally:
        srv.close()


def test_unreachable_worker_or_wrong_generation_gives_no_ticket(tmp_path):
    srv, ledger, host, ex, th, offers, delivered = rig(tmp_path)
    try:
        job, _, _ = host.submit("job-00000001", "youtube", VIDEO, offers, 10, 0.0)
        ex.join()
        assert ex.ticket(job, 99) is None
        th._address_of = lambda node: None
        assert th.collect(job) == "unavailable" and delivered == []
        assert th.collect("job-unknown01") == "not_ready"
    finally:
        srv.close()


@pytest.mark.parametrize("field,value", [("token", "café" * 6), ("token", "short"),
                                         ("token", "a b" * 8), ("size", 0), ("size", -5),
                                         ("size", 1 << 50)])
def test_hostile_ticket_reply_is_unavailable_and_never_fetched(tmp_path, field, value):
    fetched = []
    srv, ledger, host, ex, th, offers, delivered = rig(
        tmp_path, fetcher=lambda *a, **k: fetched.append(a))
    try:
        job, _, _ = host.submit("job-00000001", "youtube", VIDEO, offers, 10, 0.0)
        ex.join()
        real = host._send
        def tampered(node, msg):
            reply = dict(real(node, msg))
            if msg.get("t") == "ticket":
                reply[field] = value
            return reply
        host._send = tampered
        assert th.collect(job) == "unavailable" and fetched == [] and delivered == []
    finally:
        srv.close()


def test_fetch_survives_non_ascii_token_without_raising_value_error(server, tmp_path):
    with pytest.raises(transfer.TransferError):
        transfer.fetch("127.0.0.1", server.port, "job-00000001", "té" * 10, tmp_path / "out.mp4",
                       expect_size=10, expect_sha="0" * 64, attempts=1)
    assert not list(tmp_path.glob("*.part"))

@pytest.mark.parametrize("same_digest", [False, True])
def test_superseded_transfer_cannot_enqueue_or_revoke_new_worker(tmp_path, same_digest):
    ledger = core.AssignmentLedger()
    job = "job-00000001"
    ledger.create(job, core.source_key("youtube", VIDEO), 0.0)
    ledger.assign(job, "worker-a", 0.0)
    ledger.finished(job, "worker-a", 1, SHA, 1.0)
    calls, delivered, fetched = [], [], []
    replacement = DATA if same_digest else b"different verified media"
    replacement_sha = hashlib.sha256(replacement).hexdigest()

    def send(node, msg):
        calls.append((node, msg["t"], msg["gen"]))
        return {"ok": True, "port": 12345, "token": "t" * 24,
                "size": len(DATA if msg["gen"] == 1 else replacement), "ext": ".mp4"}

    def fetcher(host, port, jid, token, destination, *, expect_size, expect_sha):
        fetched.append((destination, expect_sha))
        if len(fetched) == 1:
            assert expect_sha == SHA
            destination.write_bytes(DATA)
            ledger.mark_ambiguous(job, "worker-a", 1)
            ledger.resolve_ambiguous(job, executor_confirmed_stopped=True)
            ledger.assign(job, "worker-b", 2.0)
            ledger.finished(job, "worker-b", 2, replacement_sha, 3.0)
        else:
            assert expect_sha == replacement_sha
            destination.write_bytes(replacement)
        return destination

    host = wire.HostCoordinator(ledger, send)
    collector = transfer.TransferHost(host, tmp_path, lambda node: "127.0.0.1",
                                      lambda jid, path: delivered.append(path), fetcher=fetcher)
    assert collector.collect(job) == "failed"
    assert not delivered and not fetched[0][0].exists()
    assert calls == [("worker-a", "ticket", 1)]
    assert ledger.jobs[job].state == "transfer" and not ledger.jobs[job].enqueued
    assert collector.collect(job) == "queued"
    assert len(delivered) == 1 and delivered[0].read_bytes() == replacement
    assert fetched[0][0] != fetched[1][0]
    assert calls[-2:] == [("worker-b", "ticket", 2), ("worker-b", "cancel", 2)]


def test_cancel_during_fetch_discards_verified_but_unaccepted_copy(tmp_path):
    ledger = core.AssignmentLedger()
    job = "job-00000001"
    ledger.create(job, core.source_key("youtube", VIDEO), 0.0)
    ledger.assign(job, NODE, 0.0)
    ledger.finished(job, NODE, 1, SHA, 1.0)
    calls, delivered = [], []

    def send(node, msg):
        calls.append(msg["t"])
        return {"ok": True, "port": 12345, "token": "t" * 24,
                "size": len(DATA), "ext": ".mp4"}

    def fetcher(host, port, jid, token, destination, **kwargs):
        destination.write_bytes(DATA)
        ledger.cancel(job)
        return destination

    collector = transfer.TransferHost(wire.HostCoordinator(ledger, send), tmp_path,
                                      lambda node: "127.0.0.1",
                                      lambda jid, path: delivered.append(path), fetcher=fetcher)
    assert collector.collect(job) == "not_ready"
    assert ledger.jobs[job].state == "cancelled"
    assert not delivered and not list(tmp_path.iterdir())
    assert calls == ["ticket"]


def test_overlapping_collection_cannot_touch_same_destination(tmp_path):
    ledger = core.AssignmentLedger()
    job = "job-00000001"
    ledger.create(job, core.source_key("youtube", VIDEO), 0.0)
    ledger.assign(job, NODE, 0.0)
    ledger.finished(job, NODE, 1, SHA, 1.0)
    calls, delivered = [], []

    def send(node, msg):
        calls.append(msg["t"])
        return {"ok": True, "port": 12345, "token": "t" * 24,
                "size": len(DATA), "ext": ".mp4"}

    def fetcher(host, port, jid, token, destination, **kwargs):
        assert collector.collect(job) == "not_ready"
        destination.write_bytes(DATA)
        return destination

    collector = transfer.TransferHost(wire.HostCoordinator(ledger, send), tmp_path,
                                      lambda node: "127.0.0.1",
                                      lambda jid, path: delivered.append(path), fetcher=fetcher)
    assert collector.collect(job) == "queued"
    assert len(delivered) == 1 and delivered[0].read_bytes() == DATA
    assert calls == ["ticket", "cancel"]
    assert not collector._collecting
    assert collector.collect(job) == "not_ready"


def test_background_rate_is_conservative_and_recovers():
    rate = transfer.background_rate
    mib = 1 << 20
    assert rate({}) == 2 * mib
    assert rate({"kind": "wired", "speed_mbps": 1000}) == 16 * mib
    assert rate({"kind": "wifi", "speed_mbps": 1000}) == 4 * mib
    assert rate({"kind": "wifi", "speed_mbps": 1000,
                 "wifi": {"quality_percent": 25}}) == mib
    assert rate({"kind": "wired", "speed_mbps": 1000,
                 "errors_per_s": 2}) == mib
    assert rate({"kind": "wired", "speed_mbps": 1000,
                 "errors_per_s": 0}) == 16 * mib
    assert rate({"kind": "wired", "speed_mbps": 10}) < mib


def test_shared_background_pacer_reserves_aggregate_budget():
    now = [100.0]
    waits = []
    pacer = transfer._BackgroundPacer(lambda: 1024,
                                      clock=lambda: now[0])
    def wait(seconds):
        waits.append(seconds)
        return False
    # Both callers see the same clock, as concurrent handlers can.
    assert pacer.admit(256, wait)
    assert pacer.admit(256, wait)
    assert waits == [0.25, 0.5]
    now[0] = 102
    assert pacer.admit(256, wait)
    assert waits[-1] == 0.25
    assert not pacer.admit(256, lambda seconds: True)


def test_background_server_paces_each_chunk(server, tmp_path, monkeypatch):
    data = b"x" * (transfer.SEND_CHUNK * 2 + 17)
    job, token, _ = served(server, tmp_path, data=data)
    calls = []
    monkeypatch.setattr(server._pacer, "admit",
                        lambda size, wait: calls.append(size) or True)
    dest = tmp_path / "paced.mp4"
    transfer.fetch("127.0.0.1", server.port, job, token, dest,
                   expect_size=len(data), expect_sha=hashlib.sha256(data).hexdigest())
    assert calls == [transfer.SEND_CHUNK, transfer.SEND_CHUNK, 17]
    assert dest.read_bytes() == data


def test_background_transfer_telemetry_counts_written_payload(server, tmp_path):
    initial = server.diagnostics()
    assert initial["active_transfers"] == initial["bytes_sent"] == 0
    job, token, _ = served(server, tmp_path)
    transfer.fetch("127.0.0.1", server.port, job, token, tmp_path / "telemetry.mp4",
                   expect_size=len(DATA), expect_sha=SHA)
    final = server.diagnostics()
    assert final["bytes_sent"] == len(DATA)
    assert final["rate_bytes_s"] > 0
    assert final["pacing_wait_s"] >= 0
    assert set(final) == {"active_transfers", "bytes_sent", "rate_bytes_s", "pacing_wait_s"}
    assert server.diagnostics()["bytes_sent"] == len(DATA)


def test_background_pacer_reports_rate_and_actual_wait():
    now = [100.0]
    pacer = transfer._BackgroundPacer(lambda: 1024, clock=lambda: now[0])
    def wait(delay):
        now[0] += delay
        return False
    assert pacer.admit(256, wait)
    assert pacer.diagnostics() == {"rate_bytes_s": 1024, "pacing_wait_s": 0.25}
    assert not pacer.admit(256, lambda _: True)
    assert pacer.diagnostics()["pacing_wait_s"] == 0.25


@pytest.mark.parametrize("replace", [False, True])
def test_revocation_during_pacing_stops_active_payload(server, tmp_path, monkeypatch, replace):
    job, token, path = served(server, tmp_path, data=b"x" * (transfer.SEND_CHUNK + 1))
    original = server._pacer.admit
    replacement = []
    def admit(size, wait):
        if replace:
            replacement.append(server.register(job, path, path.stat().st_size))
        else:
            server.revoke(job)
        return True

    monkeypatch.setattr(server._pacer, "admit", admit)
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
    try:
        conn.request("GET", f"/acq/{job}/{token}")
        response = conn.getresponse()
        assert response.status == 200
        assert response.read(1) == b""
    finally:
        conn.close()
    assert server.diagnostics()["bytes_sent"] == 0
    monkeypatch.setattr(server._pacer, "admit", original)
    if replace:
        data = path.read_bytes()
        dest = tmp_path / "replacement.mp4"
        transfer.fetch("127.0.0.1", server.port, job, replacement[0], dest,
                       expect_size=len(data), expect_sha=hashlib.sha256(data).hexdigest())
        assert dest.read_bytes() == data


def test_receiving_cancellation_discards_partial_and_stops_reading(server, tmp_path, monkeypatch):
    import threading
    data = b"x" * (transfer.SEND_CHUNK * 4)
    job, token, _ = served(server, tmp_path, data=data)
    cancelled = threading.Event()
    def admit(size, wait):
        cancelled.set()
        return True
    monkeypatch.setattr(server._pacer, "admit", admit)
    dest = tmp_path / "cancelled.mp4"
    with pytest.raises(transfer.TransferCancelled):
        transfer.fetch("127.0.0.1", server.port, job, token, dest,
                       expect_size=len(data), expect_sha=hashlib.sha256(data).hexdigest(),
                       cancelled=cancelled.is_set)
    assert not dest.exists()
    assert not dest.with_name(dest.name + ".part").exists()


def test_collection_cancellation_after_fetch_never_enqueues(tmp_path):
    import threading
    cancelled = threading.Event()
    ledger = core.AssignmentLedger()
    job = "job-00000001"
    ledger.create(job, core.source_key("youtube", VIDEO), 0.0)
    ledger.assign(job, NODE, 0.0)
    ledger.finished(job, NODE, 1, SHA, 1.0)
    def send(node, msg):
        return {"ok": True, "port": 12345, "token": "t" * 24,
                "size": len(DATA), "ext": ".mp4"}
    def fetcher(host, port, jid, token, destination, **kwargs):
        assert kwargs["cancelled"]() is False
        destination.write_bytes(DATA)
        cancelled.set()
        return destination
    collector = transfer.TransferHost(wire.HostCoordinator(ledger, send), tmp_path,
                                      lambda node: "127.0.0.1",
                                      lambda *a: pytest.fail("cancelled delivery"), fetcher=fetcher)
    assert collector.collect(job, cancelled=cancelled.is_set) == "cancelled"
    assert not ledger.jobs[job].enqueued
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("sample", [
    {}, {"kind": "wired", "speed_mbps": 1000},
    {"kind": "wifi", "speed_mbps": 100, "wifi": {"quality_percent": 25}},
])
def test_control_pressure_only_reduces_existing_background_allowance(sample):
    base = transfer.background_rate(sample)
    assert transfer.background_rate(sample, control_pressure=True) == max(1, base // 4)
    assert transfer.background_rate(sample, control_pressure=False) == base


def test_sender_paces_verified_transfer_using_attached_control_pressure(tmp_path, monkeypatch):
    sample = {"kind": "wired", "speed_mbps": 1000}
    monkeypatch.setattr(transfer.network_conditions.Sampler, "sample", lambda self, ip: sample)
    srv = transfer.TransferServer("127.0.0.1")
    pressure = [True]
    try:
        srv.set_control_pressure(lambda: pressure[0])
        job, token, _ = served(srv, tmp_path)
        dest = tmp_path / "pressured.mp4"
        transfer.fetch("127.0.0.1", srv.port, job, token, dest,
                       expect_size=len(DATA), expect_sha=SHA)
        assert dest.read_bytes() == DATA
        assert srv.diagnostics()["rate_bytes_s"] == 4 * (1 << 20)
        pressure[0] = False
        dest = tmp_path / "recovered.mp4"
        transfer.fetch("127.0.0.1", srv.port, job, token, dest,
                       expect_size=len(DATA), expect_sha=SHA)
        assert dest.read_bytes() == DATA
        assert srv.diagnostics()["rate_bytes_s"] == 16 * (1 << 20)
    finally:
        srv.close()


def _wait_for(predicate, seconds=5):
    import time
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_close_interrupts_pacing_wait_and_releases_active_transfer(server, tmp_path, monkeypatch):
    import threading
    data = b"x" * (transfer.SEND_CHUNK * 2)
    job, token, _ = served(server, tmp_path, data=data)
    # One byte per second: the second chunk would wait for hours unless close interrupts it.
    monkeypatch.setattr(server._pacer, "_rate", lambda: 1)
    entered = threading.Event()
    real_admit = server._pacer.admit

    def admit(size, wait):
        entered.set()
        return real_admit(size, wait)

    monkeypatch.setattr(server._pacer, "admit", admit)
    outcome = []

    def pull():
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
        try:
            conn.request("GET", f"/acq/{job}/{token}")
            outcome.append(len(conn.getresponse().read()))
        except (OSError, http.client.HTTPException):
            outcome.append(-1)
        finally:
            conn.close()

    thread = threading.Thread(target=pull, daemon=True)
    thread.start()
    assert entered.wait(5)
    server.close()
    thread.join(5)
    assert not thread.is_alive(), "close did not interrupt the pacing wait"
    assert outcome and outcome[0] < len(data)
    assert server.diagnostics()["active_transfers"] == 0


@pytest.mark.parametrize("failure", ["revoked", "client_gone"])
def test_active_transfer_count_is_released_on_every_exit(server, tmp_path, monkeypatch, failure):
    job, token, _ = served(server, tmp_path, data=b"x" * (transfer.SEND_CHUNK * 3))
    if failure == "revoked":
        monkeypatch.setattr(server._pacer, "admit",
                            lambda size, wait: server.revoke(job) or True)
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
    try:
        conn.request("GET", f"/acq/{job}/{token}")
        response = conn.getresponse()
        assert response.status == 200
        if failure == "client_gone":
            response.read(1)
    finally:
        conn.close()
    assert _wait_for(lambda: server.diagnostics()["active_transfers"] == 0)
