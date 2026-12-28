"""Fast pre-upload existence check (#1244): every tier, forgery, guests, latency."""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import fingerprint
import portal_uploads
import upload_probe

KEY = "qh:" + "a" * 32
OTHER = "qh:" + "b" * 32


class FakeKeys:
    """Non-blocking path->key cache double; counts calls, never hashes."""

    def __init__(self, table=None):
        self.table, self.calls = dict(table or {}), 0

    def get(self, path):
        self.calls += 1
        return self.table.get(str(path))


class FakeUploads:
    def __init__(self, rows):
        self.rows = rows            # {(owner, size): [(id, path)]}

    def reusable(self, owner, size):
        return list(self.rows.get((owner, size), []))


class Clock:
    def __init__(self, step=0.0):
        self.now, self.step = 0.0, step

    def __call__(self):
        self.now += self.step
        return self.now


def make(tmp_path, **kw):
    return upload_probe.UploadProbe(clock=kw.pop("clock", Clock()), **kw)


def file(tmp_path, name, size):
    path = tmp_path / name
    path.write_bytes(b"x" * size)
    return path


def test_hit_in_own_upload_returns_id_only(tmp_path):
    path = file(tmp_path, "u.mkv", 10)
    probe = make(tmp_path, uploads=FakeUploads({("tok", 10): [("up1", path)]}),
                 keys=FakeKeys({str(path): KEY}))
    answer = probe.probe("tok", KEY, 10, can_read_library=True)
    assert answer == {"status": "have", "tier": "upload", "upload_id": "up1"}
    assert str(tmp_path) not in repr(answer)


def test_hit_local_library_and_size_must_match(tmp_path):
    path = file(tmp_path, "lib.mkv", 10)
    probe = make(tmp_path, resolve_local=lambda key: path if key == KEY else None)
    assert probe.probe("t", KEY, 10, can_read_library=True) == {
        "status": "have", "tier": "library", "key": KEY}
    assert probe.probe("t", KEY, 11, can_read_library=True) == {"status": "upload"}
    assert probe.probe("t", OTHER, 10, can_read_library=True) == {"status": "upload"}


def test_hit_verified_house_cache(tmp_path):
    cache = tmp_path / "house"
    cache.mkdir()
    (cache / ("a" * 32 + ".mkv")).write_bytes(b"y" * 7)
    (cache / ("b" * 32 + ".mkv.part")).write_bytes(b"y" * 7)      # partial copy never counts
    probe = make(tmp_path, cache_dir=lambda: cache)
    assert probe.probe("t", KEY, 7, can_read_library=True)["tier"] == "cache"
    assert probe.probe("t", OTHER, 7, can_read_library=True) == {"status": "upload"}
    assert probe.probe("t", KEY, 8, can_read_library=True) == {"status": "upload"}


def test_hit_on_mesh_peer_is_marked_last_known(tmp_path):
    probe = make(tmp_path, peers_with=lambda key: ["node-1"] if key == KEY else [])
    answer = probe.probe("t", KEY, 5, can_read_library=True)
    assert answer["tier"] == "mesh" and answer["last_known"] is True
    assert "node-1" not in repr(answer)                  # no peer identity or address


def test_receipt_without_bytes_is_seen_but_never_a_skip_handle(tmp_path):
    path = file(tmp_path, "u.mkv", 10)
    uploads = FakeUploads({("tok", 10): [("up1", path)]})
    keys = FakeKeys({str(path): KEY})
    probe = make(tmp_path, uploads=uploads, keys=keys)
    assert probe.probe("tok", KEY, 10, can_read_library=True)["tier"] == "upload"
    path.unlink()                                        # bytes evicted, receipt remains
    answer = probe.probe("tok", KEY, 10, can_read_library=True)
    assert answer == {"status": "seen", "tier": "receipt"}
    assert "upload_id" not in answer


def test_stale_cache_eviction_and_changed_upload_fall_back_to_upload(tmp_path):
    cache = tmp_path / "house"
    cache.mkdir()
    copy = cache / ("a" * 32 + ".mkv")
    copy.write_bytes(b"y" * 7)
    path = file(tmp_path, "u.mkv", 10)
    keys = FakeKeys({str(path): OTHER})                  # bytes now hash to a different key
    probe = make(tmp_path, cache_dir=lambda: cache, uploads=FakeUploads({("t", 10): [("u", path)]}),
                 keys=keys)
    assert probe.probe("t", KEY, 7, can_read_library=True)["tier"] == "cache"
    copy.unlink()                                        # evicted
    assert probe.probe("t", KEY, 7, can_read_library=True) == {"status": "upload"}
    assert probe.probe("t", KEY, 10, can_read_library=True) == {"status": "upload"}


def test_forged_fingerprint_for_another_owners_upload_is_a_miss(tmp_path):
    path = file(tmp_path, "u.mkv", 10)
    uploads = FakeUploads({("alice", 10): [("up1", path)]})
    probe = make(tmp_path, uploads=uploads, keys=FakeKeys({str(path): KEY}))
    assert probe.probe("mallory", KEY, 10, can_read_library=True) == {"status": "upload"}
    # A wrong claimed key for the owner's own file does not match either.
    assert probe.probe("alice", OTHER, 10, can_read_library=True) == {"status": "upload"}


def test_unhashed_upload_is_not_trusted_until_server_hashes_it(tmp_path):
    path = file(tmp_path, "u.mkv", 10)
    probe = make(tmp_path, uploads=FakeUploads({("t", 10): [("u", path)]}), keys=FakeKeys())
    assert probe.probe("t", KEY, 10, can_read_library=True) == {"status": "upload"}


def test_guest_without_library_access_only_sees_own_uploads(tmp_path):
    path = file(tmp_path, "lib.mkv", 10)
    probe = make(tmp_path, resolve_local=lambda key: path, peers_with=lambda key: ["n"])
    assert probe.probe("t", KEY, 10, can_read_library=False) == {"status": "upload"}


@pytest.mark.parametrize("key,size", [("nope", 5), (KEY, 0), (KEY, -1), (KEY, "5"), (KEY, True),
                                      (None, 5), ("qh:" + "A" * 32, 5)])
def test_malformed_claims_are_rejected(tmp_path, key, size):
    with pytest.raises(upload_probe.ProbeError):
        make(tmp_path).probe("t", key, size, can_read_library=True)


def test_index_fault_falls_back_to_upload(tmp_path):
    def boom(_key):
        raise RuntimeError("index down")
    probe = make(tmp_path, resolve_local=boom, peers_with=lambda key: ["n"])
    assert probe.probe("t", KEY, 5, can_read_library=True)["tier"] == "mesh"
    probe = make(tmp_path, resolve_local=boom)
    assert probe.probe("t", KEY, 5, can_read_library=True) == {"status": "upload"}


def test_latency_contract_budget_and_no_hashing_on_request_path(tmp_path, monkeypatch):
    """Deterministic: fake clock, fake receivers' indexes, zero hash/read calls."""
    hashed = []
    monkeypatch.setattr(fingerprint, "quick_hash", lambda p: hashed.append(p) or KEY)
    calls = []
    def slow(name):
        def stage(_key):
            calls.append(name)
            return None
        return stage
    clock = Clock(step=0.2)             # each clock read costs 200 ms of fake time
    probe = make(tmp_path, clock=clock, resolve_local=slow("library"), peers_with=slow("mesh"),
                 keys=FakeKeys())
    answer = probe.probe("t", KEY, 5, can_read_library=True)
    assert answer == {"status": "upload"}                # gave up inside the budget
    assert len(calls) <= 1 and not hashed                # never ran every tier, never hashed
    fast = make(tmp_path, clock=Clock(0.0), resolve_local=slow("library"),
                peers_with=lambda key: ["n"], keys=FakeKeys())
    assert fast.probe("t", KEY, 5, can_read_library=True)["tier"] == "mesh"
    assert not hashed and fast.keys.calls == 0


def test_for_server_wires_sources_and_rebuilds_on_change(tmp_path):
    mesh = SimpleNamespace(resolve_local=lambda key: None, peers_with=lambda key: ["n"])
    server = SimpleNamespace(mesh_files=mesh, library_browser=None, uploads=None)
    first = upload_probe.for_server(server)
    assert upload_probe.for_server(server) is first
    assert first.probe("t", KEY, 5, can_read_library=True)["tier"] == "mesh"
    server.mesh_files = None
    assert upload_probe.for_server(server) is not first


def test_manager_reusable_lists_only_the_owners_live_finished_uploads(tmp_path):
    manager = portal_uploads.UploadManager(
        tmp_path / "u", disk_usage=lambda _p: SimpleNamespace(free=10 * 1024 ** 3))
    def add(upload_id, owner, size, *, done=True, cancelled=False):
        manager._uploads[upload_id] = portal_uploads._Upload(
            upload_id, hashlib.sha256(owner.encode()).hexdigest(), "a.mkv", ".mkv", size,
            tmp_path / "p", complete_path=tmp_path / "f" if done else None, cancelled=cancelled)
    add("a" * 32, "alice", 10)
    add("b" * 32, "alice", 10, done=False)
    add("c" * 32, "alice", 10, cancelled=True)
    add("d" * 32, "bob", 10)
    add("e" * 32, "alice", 11)
    assert manager.reusable("alice", 10) == [("a" * 32, tmp_path / "f")]
    assert manager.reusable("", 10) == [] and manager.reusable("alice", "10") == []


def test_warm_failure_logs_coded_diagnostic(tmp_path, monkeypatch):
    import error_log

    logged = []
    monkeypatch.setattr(error_log, "log_throttled",
                        lambda key, msg, *, code, interval=60.0: logged.append((key, code)))

    class BrokenKeys:
        def get(self, _path):
            raise OSError("disk error")

    probe = make(tmp_path, keys=BrokenKeys())
    probe.warm(tmp_path / "missing.mkv")
    assert logged == [("upload.warm", "upload.warm_failed")]
