"""#4014: "Upload and cast" reuses the requester's verified stored copy.

Headless loopback HTTP only: no GTK, no receiver.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import portal_upload_reuse
import portal_page_js
import portal_uploads
from test_portal import PortalRig, decode, login

DATA = bytes(range(256)) * 1031 + b"tail"  # > 192 KiB so all three samples differ
FP = portal_uploads.sampled_fingerprint


def _fingerprint(data: bytes, tmp_path: Path) -> str:
    path = tmp_path / "probe.bin"
    path.write_bytes(data)
    return FP(path, len(data))


@pytest.fixture
def rig(tmp_path):
    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    harness = PortalRig(uploads)
    harness.auth = _auth(harness, "Owner")
    harness.uploads = uploads
    yield harness
    harness.close()
    uploads.close()


def _auth(harness, name):
    _, result, cookie = login(harness, name=name)
    return {"cookie": cookie, "csrf": result["csrf"], "origin": f"http://{harness.host}"}


def start(rig, auth, *, name="film.mkv", size=len(DATA), fingerprint=None, queue=False):
    body = {"name": name, "size": size, "queue": queue}
    if fingerprint is not None:
        body["fingerprint"] = fingerprint
    status, raw, _ = rig.request("POST", "/api/uploads", body, **auth)
    return status, decode(raw)


def test_upload_provenance_uses_the_authenticated_session(rig, monkeypatch):
    monkeypatch.setattr(rig.server, "is_host_client", lambda _client: False)
    guest_auth = _auth(rig, "Guest")
    for auth, supplied, expected in ((rig.auth, True, False), (guest_auth, False, True)):
        body = {"name": "film.mkv", "size": 3, "queue": True, "guest_upload": supplied}
        status, raw, _ = rig.request("POST", "/api/uploads", body, **auth)
        assert status == 201
        assert rig.uploads._uploads[decode(raw)["id"]].guest_upload is expected


def upload_and_cast(rig, auth, data=DATA, name="film.mkv"):
    status, created = start(rig, auth, name=name, size=len(data))
    assert status == 201
    headers = {"Content-Range": f"bytes 0-{len(data) - 1}/{len(data)}"}
    assert rig.request("PUT", f"/api/uploads/{created['id']}", data, **auth,
                       extra_headers=headers, content_type="application/octet-stream")[0] == 200
    assert rig.request("POST", f"/api/uploads/{created['id']}/complete", {"queue": False}, **auth)[0] == 202
    return created["id"]


def casts(rig):
    return [(a, p) for a, p in rig.calls if a in ("cast_upload", "queue_add")]


def partials(rig):
    return sorted(rig.uploads.root.glob("*.partial"))


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js unavailable")
def test_python_fingerprint_matches_the_browser_v3_hash(tmp_path):
    source = portal_page_js.JS
    marker = "const UPLOAD_FINGERPRINT_BYTES=64*1024;"
    js = marker + source.split(marker, 1)[1].split("async function matchesPendingFile", 1)[0]
    samples = [b"x", bytes(range(256)) * 100, DATA, os.urandom(3 * 64 * 1024 + 17)]
    script = js + "\n(async()=>{const out=[];for(const hex of " + json.dumps(
        [s.hex() for s in samples]) + r"""){
  const data=Buffer.from(hex,"hex");
  const file={size:data.length,slice:(a,b)=>new Blob([data.subarray(a,b)])};
  out.push(await firstChunkHash(file,8*1024*1024));
}console.log(JSON.stringify(out));})().catch(e=>{console.error(e);process.exitCode=1});"""
    runner = tmp_path / "fingerprint.js"  # samples exceed the argv size limit
    runner.write_text(script, encoding="utf-8")
    result = subprocess.run(["node", str(runner)], capture_output=True, text=True,
                            timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [_fingerprint(s, tmp_path) for s in samples]


def test_match_sends_no_bytes_and_starts_the_cast(rig, tmp_path):
    first = upload_and_cast(rig, rig.auth)
    before = partials(rig)
    rig.calls.clear()
    status, body = start(rig, rig.auth, fingerprint=_fingerprint(DATA, tmp_path))
    assert status == 200 and body["existing"] == first and body["queue_only"] is False
    assert body["message"] == portal_upload_reuse.EXISTING_CAST_MESSAGE
    assert "id" not in body and "chunk_size" not in body  # nothing to transfer
    (action, payload), = casts(rig)
    assert action == "cast_upload" and payload["upload_id"] is None
    assert Path(payload["path"]).read_bytes() == DATA
    assert partials(rig) == before  # no new reservation was created
    # Casting the same file again is a new request, not a swallowed duplicate.
    assert start(rig, rig.auth, fingerprint=_fingerprint(DATA, tmp_path))[0] == 200
    assert len(casts(rig)) == 2


def test_queue_request_reuses_the_copy_as_an_up_next_addition(rig, tmp_path):
    upload_and_cast(rig, rig.auth)
    rig.calls.clear()
    status, body = start(rig, rig.auth, fingerprint=_fingerprint(DATA, tmp_path), queue=True)
    assert status == 200 and body["queue_only"] is True
    assert [a for a, _ in casts(rig)] == ["queue_add"]


@pytest.mark.parametrize("change", ["size", "fingerprint", "name", "malformed"])
def test_mismatch_uploads_normally(rig, tmp_path, change):
    upload_and_cast(rig, rig.auth)
    rig.calls.clear()
    fingerprint = _fingerprint(DATA, tmp_path)
    kwargs = {"fingerprint": fingerprint}
    if change == "size":
        kwargs["size"] = len(DATA) + 1
    elif change == "fingerprint":
        changed = bytearray(DATA)
        changed[len(DATA) // 2] ^= 1  # same name and size, different middle block
        kwargs["fingerprint"] = _fingerprint(bytes(changed), tmp_path)
        assert kwargs["fingerprint"] != fingerprint
    elif change == "name":
        kwargs["name"] = "other.mkv"
    else:
        kwargs["fingerprint"] = "../" + fingerprint
    status, body = start(rig, rig.auth, **kwargs)
    assert status == 201 and "existing" not in body and body["received"] == 0
    assert casts(rig) == []


def test_another_owners_file_is_never_matched(rig, tmp_path):
    upload_and_cast(rig, rig.auth)
    other = _auth(rig, "Other")
    rig.calls.clear()
    status, body = start(rig, other, fingerprint=_fingerprint(DATA, tmp_path))
    assert status == 201 and "existing" not in body
    assert casts(rig) == []


def test_batch_skips_only_the_matching_file(rig, tmp_path):
    upload_and_cast(rig, rig.auth)
    rig.calls.clear()
    new = DATA[::-1]
    matched = start(rig, rig.auth, fingerprint=_fingerprint(DATA, tmp_path))
    fresh = start(rig, rig.auth, name="second.mkv", size=len(new),
                  fingerprint=_fingerprint(new, tmp_path), queue=True)
    assert matched[0] == 200 and matched[1]["existing"]
    assert fresh[0] == 201 and "existing" not in fresh[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js unavailable")
def test_browser_existing_copy_advances_only_matching_batch_item():
    js = portal_page_js.JS
    start = js.index('if(typeof state.existing==="string"){')
    branch = js[start:js.index("const {id,chunk_size", start)]
    harness = r"""
const assert=require("node:assert/strict");
let batchIndex=0,batchAdded=0,queueOnly=false,pendingUpload=null;
const retired=[],sent=[],notes=[];
function monitorText(){} function fileUnits(n){return String(n)}
function transferEvent(){} function transferView(phase,received,size,note){assert.equal(phase,"deliver");assert.equal(received,size);notes.push(note)}
function retireLocalUpload(i){retired.push(i)}
const node={};const $=()=>node;
function showError(){} async function refresh(){}
const batch=[{existing:"saved",queue_only:true},{id:"new"}];
while(batchIndex<batch.length){
  const state=batch[batchIndex],file={size:5000};
""" + branch + r"""
  sent.push(state.id);batchIndex++;
}
assert.deepEqual(sent,["new"]);assert.deepEqual(retired,[0]);assert.equal(batchAdded,1);
assert.equal(pendingUpload,null);assert.match(notes[0],/added to Up Next/);
console.log("ok");
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True,
                            timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_modified_stored_copy_is_not_reused(rig, tmp_path):
    first = upload_and_cast(rig, rig.auth)
    path = next(p for p in rig.uploads.root.iterdir() if p.name.startswith(first) and p.suffix == ".mkv")
    path.write_bytes(DATA)  # same bytes, but no longer the identity whose SHA-256 was verified
    os.utime(path, ns=(1, 1))
    status, body = start(rig, rig.auth, fingerprint=_fingerprint(DATA, tmp_path))
    assert status == 201 and "existing" not in body


def test_recovered_receipt_is_rehashed_off_thread_before_reuse(tmp_path):
    root = tmp_path / "uploads"
    uploads = portal_uploads.UploadManager(root)
    upload_id = uploads.create("owner", "film.mkv", len(DATA))["id"]
    uploads.append("owner", upload_id, f"bytes 0-{len(DATA) - 1}/{len(DATA)}", len(DATA),
                   __import__("io").BytesIO(DATA))
    uploads.finalize("owner", upload_id, queue_only=False)
    uploads.finish_dispatch("owner", upload_id, accepted=True)
    meta = root / f"{upload_id}.upload.json"
    saved = json.loads(meta.read_text())
    assert saved["content"]["sha256"]  # identity cached next to the receipt
    del saved["content"]
    meta.write_text(json.dumps(saved))
    uploads.close()

    restarted = portal_uploads.UploadManager(root)
    try:
        fingerprint = _fingerprint(DATA, tmp_path)
        # Unverified in this process: upload normally and verify in the background.
        assert restarted.find_existing("owner", "film.mkv", len(DATA), fingerprint) is None
        assert restarted.wait_for_verification(10)
        match = restarted.find_existing("owner", "film.mkv", len(DATA), fingerprint)
        assert match is not None and match["id"] == upload_id
        assert "content" in json.loads(meta.read_text())
        assert restarted.find_existing("intruder", "film.mkv", len(DATA), fingerprint) is None
    finally:
        restarted.close()


def test_checksum_worker_coalesces_and_can_restart_after_drain(tmp_path, monkeypatch):
    import threading
    import task_runtime

    runtime = task_runtime.Runtime(limits={"disk": 1})
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    entered, release = threading.Event(), threading.Event()
    calls = []

    def verify(upload_id, scope):
        assert not scope.cancelled
        calls.append(upload_id)
        if upload_id == "first":
            entered.set()
            assert release.wait(5)

    monkeypatch.setattr(uploads, "_verify_stored", verify)
    try:
        uploads._schedule_verify("first")
        assert entered.wait(5)
        uploads._schedule_verify("first")
        uploads._schedule_verify("second")
        assert runtime.daemon_count == 1
        release.set()
        assert uploads.wait_for_verification(5)
        uploads._schedule_verify("third")
        assert uploads.wait_for_verification(5)
        assert calls == ["first", "second", "third"]
        assert not runtime.errors
    finally:
        release.set()
        uploads.close()
        assert runtime.shutdown(5)


def test_checksum_worker_rejected_admission_is_retryable(tmp_path, monkeypatch):
    import task_runtime

    runtime = task_runtime.Runtime(limits={"disk": 1})
    assert runtime.shutdown()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    calls = []
    monkeypatch.setattr(uploads, "_verify_stored", lambda upload_id, scope: calls.append(upload_id))
    try:
        uploads._schedule_verify("file")
        assert uploads.wait_for_verification(0)
        assert calls == []
        runtime = task_runtime.Runtime(limits={"disk": 1})
        uploads._schedule_verify("file")
        assert uploads.wait_for_verification(5)
        assert calls == ["file"]
        uploads.close()
        uploads._schedule_verify("ignored")
        assert uploads.wait_for_verification(0)
        assert calls == ["file"]
    finally:
        uploads.close()
        assert runtime.shutdown(5)


def test_checksum_worker_close_cancels_scope_without_waiting_for_hash(tmp_path, monkeypatch):
    import threading
    import task_runtime

    runtime = task_runtime.Runtime(limits={"disk": 1})
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    entered, release, cancelled = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def verify(upload_id, scope):
        calls.append(upload_id)
        entered.set()
        assert release.wait(5)
        if scope.cancelled:
            cancelled.set()

    monkeypatch.setattr(uploads, "_verify_stored", verify)
    try:
        uploads._schedule_verify("first")
        assert entered.wait(5)
        uploads._schedule_verify("pending")
        uploads.close()
        assert uploads.wait_for_verification(0)
        release.set()
        assert cancelled.wait(5)
        assert runtime.shutdown(5)
        assert calls == ["first"]
        assert not runtime.errors
    finally:
        release.set()
        uploads.close()
        runtime.shutdown(5)


def test_exact_digest_lookup_requires_durable_owned_content(tmp_path):
    import hashlib
    from io import BytesIO

    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    try:
        owner = "owner"
        uid = uploads.create(owner, "original.mkv", len(DATA))["id"]
        digest = hashlib.sha256(DATA).hexdigest()
        assert uploads.find_existing_by_digest(owner, len(DATA), digest) is None
        uploads.append(owner, uid, f"bytes 0-{len(DATA) - 1}/{len(DATA)}",
                       len(DATA), BytesIO(DATA))
        final, _, dispatch = uploads.finalize(owner, uid, queue_only=False)
        assert dispatch
        assert uploads.find_existing_by_digest(owner, len(DATA), digest) is None
        uploads.finish_dispatch(owner, uid, accepted=True)
        match = uploads.find_existing_by_digest(owner, len(DATA), digest)
        assert match == {"id": uid, "name": "original.mkv", "path": final,
                         "sha256": digest, "size": len(DATA)}
        assert final.read_bytes() == DATA
        before = uploads.status(owner, uid)
        assert uploads.find_existing_by_digest("another-owner", len(DATA), digest) is None
        assert uploads.find_existing_by_digest(owner, len(DATA) + 1, digest) is None
        assert uploads.find_existing_by_digest(owner, len(DATA), "0" * 64) is None
        assert uploads.find_existing_by_digest(owner, len(DATA), "invalid") is None
        assert uploads.status(owner, uid) == before
        os.utime(final, ns=(1, 1))
        assert uploads.find_existing_by_digest(owner, len(DATA), digest) is None
    finally:
        uploads.close()


def test_exact_digest_restart_requires_reverification_before_reuse(tmp_path, monkeypatch):
    import hashlib
    from io import BytesIO

    root = tmp_path / "uploads"
    digest = hashlib.sha256(DATA).hexdigest()
    original = portal_uploads.UploadManager(root)
    try:
        uid = original.create("owner", "original.mkv", len(DATA))["id"]
        original.append("owner", uid, f"bytes 0-{len(DATA) - 1}/{len(DATA)}",
                        len(DATA), BytesIO(DATA))
        original.finalize("owner", uid, queue_only=False)
        original.finish_dispatch("owner", uid, accepted=True)
        meta = root / f"{uid}.upload.json"
        saved = json.loads(meta.read_text())
        del saved["content"]
        meta.write_text(json.dumps(saved))
    finally:
        original.close()

    recovered = portal_uploads.UploadManager(root)
    try:
        queued = []
        schedule = recovered._schedule_verify
        monkeypatch.setattr(recovered, "_schedule_verify", queued.append)
        assert recovered.find_existing_by_digest("intruder", len(DATA), digest) is None
        assert recovered.find_existing_by_digest("owner", len(DATA), "0" * 64) is None
        assert queued == []
        assert recovered.find_existing_by_digest("owner", len(DATA), digest) is None
        assert queued == [uid]
        monkeypatch.setattr(recovered, "_schedule_verify", schedule)
        schedule(uid)
        assert recovered.wait_for_verification(10)
        match = recovered.find_existing_by_digest("owner", len(DATA), digest)
        assert match is not None and match["id"] == uid and match["sha256"] == digest
        assert match["path"].read_bytes() == DATA
        assert recovered.status("owner", uid)["receipt_saved"]
    finally:
        recovered.close()
