"""Ring1 core product invariants; no I/O, devices, network or sleeps."""
from collections import OrderedDict
from dataclasses import replace
from itertools import permutations, product
import json
from pathlib import Path, PurePosixPath
import sys
import time
from types import SimpleNamespace
from threading import Lock, RLock
from urllib.parse import urlsplit

import pytest

import cast_intent as ci
from cast_real_worker import RealWorker
import cast_agent_client as agent_ipc
from cast_agent_port import RealAgentReceiverPort
import cast_agent_protocol as agent_proto
import early_cast_policy
from federated_search import FederatedSearch, merge
import find_film_tmdb
import find_lookup
import find_query
import find_schema as fs
import link_acquisition as links
import mp4_index
import playback_state
import portal_uploads
import update_admission
from magnet_cache import Cache
import mesh_cast_planner as planner
from mesh_visibility import Seen, TargetEntry
from portal_upload_activity import room_queue_receipts, room_transfers, upload_summary
from queue_metadata import portal_queue_id

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import update_handoff as handoff


def _intent(sequence, kind=ci.CAST_NOW, target="tv", session="new"):
    return ci.Intent("room", kind, f"cmd-{sequence}", target, session, 1, sequence)


def test_cast_latest_intent_wins_every_delivery_order():
    commands = [_intent(1, session="old"), _intent(2, ci.STOP), _intent(3)]
    for order in permutations(commands):
        reducer = ci.IntentReducer()
        for command in order:
            reducer.propose(command)
        assert reducer.pending_for("room", "tv") == commands[-1]
        assert not reducer.dispatched(commands[0])
        assert not reducer.dispatched(commands[1])
        assert reducer.dispatched(commands[2])
        assert not reducer.dispatched(commands[2])
        assert reducer.settled(commands[2])
        assert reducer.propose(commands[0]).action == ci.STALE


def test_ambiguous_receiver_send_blocks_replacement_but_not_other_target():
    reducer = ci.IntentReducer()
    old, newer, other = _intent(1, session="old"), _intent(2), _intent(1, target="speaker")
    reducer.propose(old)
    assert reducer.dispatched(old)
    assert reducer.settled(old, outcome=ci.UNCERTAIN)
    reducer.propose(newer)
    assert not reducer.dispatched(newer)
    assert not reducer.settled(old)
    assert reducer.uncertain_for("room", "tv") == old
    reducer.propose(other)
    assert reducer.dispatched(other)
    assert reducer.settled(other)
    assert reducer.reconcile(old, outcome=ci.FAILED)
    assert reducer.dispatched(newer)
    assert not reducer.settled(old)
    assert reducer.settled(newer)


def test_cast_term_fence_coalescing_failure_and_capacity_are_bounded():
    reducer = ci.IntentReducer(max_targets=1)
    cast = ci.Intent("room", ci.CAST_NOW, "c", "tv", "s1", 2, 5)
    assert reducer.propose(cast).action == ci.DISPATCH
    # A lower term is stale even with a higher sequence.
    assert reducer.propose(ci.Intent("room", ci.CAST_NOW, "o", "tv", "s0", 1, 9)).action == ci.STALE
    # A control from another session generation cannot cancel the preparation.
    assert reducer.propose(ci.Intent("room", ci.SEEK, "x", "tv", "old", 2, 6)).action == ci.BLOCKED
    assert reducer.pending_for("room", "tv") == cast
    assert reducer.dispatched(cast)
    first = ci.Intent("room", ci.VOLUME, "v1", "tv", "s1", 2, 7)
    second = ci.Intent("room", ci.VOLUME, "v2", "tv", "s1", 2, 8)
    assert reducer.propose(first).action == ci.DISPATCH
    assert reducer.propose(second).action == ci.COALESCE
    assert reducer.pending_for("room", "tv") == second
    # A known-failed cast drops queued controls and fences later controls.
    assert reducer.settled(cast, outcome=ci.FAILED)
    assert reducer.pending_for("room", "tv") is None
    assert reducer.propose(ci.Intent("room", ci.SEEK, "z", "tv", "s1", 2, 9)).action == ci.BLOCKED
    # A second target is refused rather than growing state without bound.
    assert reducer.propose(_intent(1, target="speaker")).action == ci.CAPACITY
    with pytest.raises(ValueError):
        ci.IntentReducer(max_targets=0)


def _upload(**overrides):
    return SimpleNamespace(**{
        "upload_id": "private-handle", "name": "fixture.mp4", "client": "private-client",
        "size": 100, "received": 100, "committed": 100,
        "complete_path": PurePosixPath("/private/fixture.mp4"),
        "media_catalogued": True, "directory_synced": True, "receipt_saved": True,
        "cast_submitted": False, "storage_only": False, "early_cast": "idle",
        "cancelled": False, "dispatch_pending": False, "queue_only": True,
        "audio_only": False, "created_at": 10, "last_at": 20, "batch_total": 0,
        **overrides,
    })


def test_upload_readiness_requires_exact_received_and_durable_bytes():
    for received, committed in product((99, 100, 101), repeat=2):
        up = _upload(received=received, committed=committed)
        summary = upload_summary(up, 20)
        assert summary["committed"] == min(received, committed)
        ready = received == committed == 100
        assert summary["complete"] is ready
        assert (room_transfers([up], {}, 20, 60)[0]["stage"] == "awaiting_acceptance") is ready
        up.cast_submitted = True
        key = portal_queue_id(str(up.complete_path))
        assert bool(room_queue_receipts([up], {key})) is ready


def test_upload_acceptance_and_receipt_require_all_storage_facts():
    for indexed, synced, has_path, saved in product((False, True), repeat=4):
        up = _upload(media_catalogued=indexed, directory_synced=synced,
                     complete_path=PurePosixPath("/private/fixture.mp4") if has_path else None,
                     receipt_saved=saved)
        stage = room_transfers([up], {}, 20, 60)[0]["stage"]
        assert (stage == "awaiting_acceptance") is (indexed and synced and has_path)
        up.cast_submitted = True
        key = portal_queue_id(str(up.complete_path))
        assert bool(room_queue_receipts([up], {key})) is (indexed and synced and has_path and saved)
        up.storage_only = True
        assert upload_summary(up, 20)["complete"] is (indexed and synced and has_path and saved)


def test_find_title_evidence_and_swarm_evidence_are_distinct():
    for title, rank in (("Example Film", 2), ("Example Film 2024", 1),
                        ("Exampl Film", 1), ("Example Film trailer", 0),
                        ("News about Example Film", 0)):
        assert find_query.title_identity_rank("Example Film", title) == rank
    now = 2000.0
    rows = [
        fs.normalise_result({"key": "unmeasured", "seeders": 9999,
                             "seed_provenance": "catalogue"}, now=now),
        fs.normalise_result({"key": "fresh", "seeders": 3, "seed_provenance": "observed",
                             "seeders_observed_at": now - 1}, now=now),
        fs.normalise_result({"key": "stale", "seeders": 1000, "seed_provenance": "observed",
                             "seeders_observed_at": 1}, now=now),
        fs.normalise_result({"key": "zero", "seeders": 0, "seed_provenance": "observed",
                             "seeders_observed_at": now}, now=now),
    ]
    assert [row.key for row in fs.order_results(rows, now=now)] == [
        "fresh", "zero", "stale", "unmeasured"]
    assert [row.availability for row in rows] == ["unknown", "available", "stale", "unavailable"]
    assert rows[0].seeders is None


@pytest.mark.parametrize("apple_up,film", [(True, "partial"), (False, "unavailable")])
def test_find_wholly_unreadable_reply_is_a_failed_source(apple_up, film):
    """#9062: a well-shaped reply nobody can read must not count as a successful search."""
    def fetch(url):
        if "action=query" in url:
            return {"query": {"pages": {"1": {"entityterms": ["not", "an", "object"]}}}}
        if url.startswith("https://api.tvmaze.com/"):
            return []
        if apple_up and url.startswith("https://itunes.apple.com/"):
            return {"results": []}
        raise OSError("down")

    found = find_lookup.live_candidates("jaws", fetch, lambda: False, time.monotonic() + 8)
    assert found.coverage["film"] == film and found.coverage["show"] == "searched"


@pytest.mark.parametrize("key,reply,titles,film", [
    ("0" * 32, "hit", ["Example Returns"], "partial"),
    ("0" * 32, "malformed", [], "unavailable"),
    ("0" * 32, "offline", [], "unavailable"),
    ("", "hit", [], "unavailable"),
])
def test_find_tmdb_titles_need_the_host_key_and_survive_a_dead_catalogue(
        key, reply, titles, film):
    """#9336: independent, key-gated title discovery over a fixed host; metadata only."""
    asked = []

    def get(url, **_kwargs):
        asked.append(urlsplit(url))
        if reply == "offline":
            raise OSError("offline")
        hit = {"id": 1, "adult": False, "title": "Example Returns", "release_date": "2020-01-01"}
        return json.dumps({"results": [hit] if reply == "hit" else None}).encode()

    def catalogue_down(_url):
        raise OSError("down")

    def tmdb_films(name, stopped, deadline):
        return find_film_tmdb.search_titles(name, key, get, stopped, deadline)

    found = find_lookup.live_candidates("Example Returns", catalogue_down, lambda: False,
                                        time.monotonic() + 8, extra_films=tmdb_films)
    assert [(u.scheme, u.netloc, u.path) for u in asked] == (
        [("https", "api.themoviedb.org", "/3/search/movie")] if key else [])
    assert [row["title"] for row in found] == titles
    assert all(set(row) == {"kind", "title", "year", "provider"} for row in found)
    assert found.coverage["film"] == film


def test_find_cache_is_policy_scoped_isolated_and_expires_at_boundary():
    clock = [10.0]
    cache = Cache(ttl=5, size=2, clock=lambda: clock[0])
    key = ("example film", "archive-only")
    row = {"id": "a" * 40, "title": "Example Film"}
    cache.put(key, [row])
    row["title"] = "changed by producer"
    result = cache.get(key)
    assert result[0]["title"] == "Example Film"
    result[0]["title"] = "changed by consumer"
    assert cache.lookup("a" * 40)["title"] == "Example Film"
    assert cache.get(("example film", "webtorrent-only")) is None
    clock[0] = 14.999
    assert cache.get(key)
    clock[0] = 15.0
    assert cache.get(key) is None
    assert cache.lookup("a" * 40) is None
    cache.put(key, [])
    assert cache.get(key) is None


def test_replacement_cast_is_not_cancelled_by_old_session_controls():
    reducer = ci.IntentReducer()
    old = _intent(1, session="old")
    replacement = _intent(2)
    reducer.propose(old)
    assert reducer.dispatched(old)
    assert reducer.settled(old)
    reducer.propose(replacement)
    for sequence, kind in enumerate((ci.SEEK, ci.VOLUME), 3):
        assert reducer.propose(_intent(sequence, kind, session="old")).action == ci.BLOCKED
        assert reducer.preparation_is_current(replacement)
    assert reducer.dispatched(replacement)
    assert reducer.settled(replacement)
    seek = _intent(5, ci.SEEK)
    assert reducer.propose(seek).action == ci.DISPATCH
    assert reducer.dispatched(seek)


@pytest.mark.parametrize("byte_range,length,received,cancelled,complete,status", [
    ("invalid", 2, 0, False, False, 400),
    ("bytes 0-1/11", 2, 0, False, False, 400),
    ("bytes 0-1/10", 1, 0, False, False, 400),
    ("bytes 0-1/10", 2, 2, False, False, 409),
    ("bytes 3-4/10", 2, 2, False, False, 409),
    ("bytes 0-1/10", 2, 0, True, False, 404),
    ("bytes 0-1/10", 2, 0, False, True, 409),
    ("bytes 3-2/10", 0, 3, False, False, 400),
    ("bytes 9-10/10", 2, 9, False, False, 400),
])
def test_invalid_upload_chunk_never_opens_file_or_reads_body(
        byte_range, length, received, cancelled, complete, status):
    class Unreadable:
        def read(self, _length):
            pytest.fail("invalid upload consumed request body")

    class NoDisk:
        def __fspath__(self):
            pytest.fail("invalid upload accessed disk")

    upload = SimpleNamespace(size=10, received=received, lock=Lock(),
                             cancelled=cancelled, complete_path="done" if complete else None,
                             partial_path=NoDisk())
    manager = SimpleNamespace(_get=lambda owner, uid: upload)
    with pytest.raises(portal_uploads.UploadError) as error:
        portal_uploads.UploadManager.append(manager, "owner", "upload", byte_range,
                                           length, Unreadable())
    assert error.value.status == status
    assert upload.received == received


def test_mp4_index_maps_and_verified_sparse_reads_agree():
    for boxes, expected in (
        ([("ftyp", 0, 8), ("moov", 8, 8), ("mdat", 16, 1024)], "faststart"),
        ([("ftyp", 0, 8), ("mdat", 8, 1024), ("moov", 1032, 8)], "tail"),
    ):
        size = sum(length for _, _, length in boxes)
        plan = mp4_index.plan(boxes, size)
        assert plan.kind == expected
        headers = {offset: length.to_bytes(4, "big") + kind.encode()
                   for kind, offset, length in boxes}
        reads = []

        def read(offset, length, reads=reads, headers=headers):
            reads.append((offset, length))
            return headers.get(offset)

        found = mp4_index.discover_index(read, size)
        assert found == mp4_index.IndexDiscovery("index", plan.moov_offset, plan.moov_size)
        assert reads == [(offset, 8) for _, offset, _ in boxes if offset <= plan.moov_offset]
        headers.pop(plan.moov_offset)
        assert mp4_index.discover_index(read, size) == mp4_index.IndexDiscovery(
            "need_header", plan.moov_offset, 8)


def test_mp4_uuid_header_cannot_be_smaller_than_its_required_bytes():
    for uuid_size in (8, 16, 23, 24, 32):
        boxes = [("uuid", 0, uuid_size), ("mdat", uuid_size, 8),
                 ("moov", uuid_size + 8, 8)]
        plan = mp4_index.plan(boxes, uuid_size + 16)
        headers = {offset: length.to_bytes(4, "big") + kind.encode()
                   for kind, offset, length in boxes}
        result = mp4_index.discover_index(
            lambda offset, length, headers=headers: headers.get(offset), uuid_size + 16)
        assert (plan.kind == "tail") is (uuid_size >= 24)
        assert (result.state == "index") is (uuid_size >= 24)


def test_oversized_upload_chunk_is_refused_before_the_body_is_read():
    length = portal_uploads.CHUNK_SIZE + 1
    manager = SimpleNamespace(_get=lambda owner, uid: SimpleNamespace(size=length))
    with pytest.raises(portal_uploads.UploadError) as error:
        portal_uploads.UploadManager.append(manager, "owner", "upload",
                                            f"bytes 0-{length - 1}/{length}", length, None)
    assert error.value.status == 400


def _box(size, kind=b"free"):
    return size.to_bytes(4, "big") + kind


@pytest.mark.parametrize("headers,state", [
    ({0: _box(16)[:7]}, "unusable"),
    ({0: _box(7)}, "unusable"),
    ({0: _box(65)}, "unusable"),
    ({0: _box(1), 8: (65).to_bytes(8, "big")}, "unusable"),
    ({0: _box(1), 8: (15).to_bytes(8, "big")}, "unusable"),
    ({0: _box(1), 8: b"short"}, "unusable"),
    ({0: _box(1, b"moov"), 8: (64).to_bytes(8, "big")}, "index"),
    ({0: _box(0)}, "unusable"),
])
def test_mp4_malformed_headers_never_name_an_index(headers, state):
    assert mp4_index.discover_index(lambda offset, _length: headers.get(offset), 64).state == state


def test_mp4_box_map_must_tile_the_file_with_one_bounded_index():
    # The gap and overlap maps have valid box counts, sizes and total length.
    assert mp4_index.plan(
        [("moov", 0, 8), ("free", 8, 8), ("mdat", 16, 8)], 24,
    ).kind == "faststart"
    huge = mp4_index.MAX_MOOV_BYTES + 1
    for boxes, size in (
        ([("moov", 0, 8), ("free", 9, 8), ("mdat", 16, 8)], 24),
        ([("moov", 0, 8), ("free", 7, 8), ("mdat", 16, 8)], 24),
        ([("moov", 0, 8), ("mdat", 16, 8)], 24),
        ([("moov", 0, 16), ("mdat", 8, 16)], 24),
        ([("moov", 0, 8), ("moov", 8, 8), ("mdat", 16, 8)], 24),
        ([("moov", 0, 8), ("mdat", 8, 8), ("mdat", 16, 8)], 24),
        ([("moov", 0, huge), ("mdat", huge, 8)], huge + 8),
        ([("moov", 0, 8), ("mdat", 8, 8)], 24),
    ):
        assert mp4_index.plan(boxes, size) == mp4_index.UNUSABLE


def test_find_incomplete_addon_answer_preserves_identity_and_says_so():
    rows = links.MagnetSearchResults([{"id": "a" * 40, "title": "Example Film", "kind": "film"}])
    rows.complete = False   # one addon did not answer
    def lookup(name):
        return [{"kind": "film", "title": name}]
    result = links.magnet_discovery_response(lambda: rows, "Example Film", None,
                                             lookup, lambda: False)
    assert result["results"] == rows
    assert result["work"]["title"] == "Example Film"
    assert result["title_matches"] == {"a" * 40: 2}
    assert result["incomplete"] is True and "discovery_error" not in result
    rows.complete = True
    assert "incomplete" not in links.magnet_discovery_response(lambda: rows, "Example Film", None, lookup, lambda: False)


@pytest.mark.parametrize("status", [400, 403, 429, 503])
def test_find_errors_never_hide_admission_or_invent_availability(status, monkeypatch):
    def search():
        raise links.LinkError(status, "fixture error")

    def lookup(name):
        return [{"kind": "film", "title": name}]

    if status in (429, 503):
        result = links.magnet_discovery_response(search, "Example Film", None,
                                                 lookup, lambda: False)
        assert result["work"]["title"] == "Example Film"
        assert result["results"] == [] and result["discovery_error"]
    else:
        with pytest.raises(links.LinkError) as error:
            links.magnet_discovery_response(search, "Example Film", None, lookup, lambda: False)
        assert error.value.status == status


def test_find_revocation_after_discovery_discards_results():
    revoked = False

    def search():
        nonlocal revoked
        revoked = True
        return [{"id": "a" * 40, "title": "Example Film"}]

    with pytest.raises(links.LinkError) as error:
        links.magnet_discovery_response(search, "Example Film", None, None, lambda: revoked)
    assert error.value.status == 403


def _verified_delivery():
    """Only persistence and owner lookup are simulated; execute production finalisation."""
    upload = _upload(lock=Lock(), recovered_final_digest=None, media_validated=True,
                     queue_only=True, receipt_saved=False, dispatch_queue_only=None,
                     cast_submitted=False, guest_upload=False)
    manager = object.__new__(portal_uploads.UploadManager)
    manager._get = lambda owner, uid: upload
    manager._clock = lambda: 20.0
    return manager, upload


@pytest.mark.parametrize("queue_only", [False, True])
def test_accepted_upload_receipt_failure_is_repaired_without_redispatch(queue_only):
    manager, upload = _verified_delivery()
    upload.queue_only = queue_only
    attempts, saved = [], []

    def checkpoint(item):
        attempts.append((item.cast_submitted, item.dispatch_queue_only))
        if len(attempts) == 1:
            raise OSError("fixture receipt write failed")
        saved.append(attempts[-1])

    manager._write_metadata = checkpoint
    args = ("owner", "upload")
    path, name, dispatch = manager.finalize(*args)
    assert (path, name, dispatch) == (upload.complete_path, upload.name, True)
    with pytest.raises(portal_uploads.UploadError) as pending:
        manager.finalize(*args)
    assert pending.value.status == 409
    with pytest.raises(portal_uploads.UploadError) as receipt_failure:
        manager.finish_dispatch(*args, accepted=True)
    assert receipt_failure.value.status == 507
    assert upload.cast_submitted and not upload.dispatch_pending and not upload.receipt_saved
    assert manager.finalize(*args) == (path, name, False)
    assert upload.receipt_saved and saved == [(True, queue_only)]
    assert manager.finalize(*args) == (path, name, False)
    manager.finish_dispatch(*args, accepted=True)
    assert attempts == [(True, queue_only), (True, queue_only)]


def test_rejected_upload_dispatch_can_retry_but_accepted_action_cannot_change():
    manager, upload = _verified_delivery()
    upload.queue_only = False
    receipts = []
    manager._write_metadata = lambda item: receipts.append(item.dispatch_queue_only)
    args = ("owner", "upload")
    assert manager.finalize(*args)[2]
    manager.finish_dispatch(*args, accepted=False)
    assert not upload.cast_submitted and not upload.dispatch_pending
    assert upload.dispatch_queue_only is None and receipts == []
    assert manager.finalize(*args, queue_only=True)[2]
    manager.finish_dispatch(*args, accepted=True)
    assert receipts == [True]
    with pytest.raises(portal_uploads.UploadError) as mismatch:
        manager.finalize(*args, queue_only=False)
    assert mismatch.value.status == 409
    assert manager.finalize(*args, queue_only=True)[2] is False


def test_revoked_upload_receipt_is_not_published():
    manager, upload = _verified_delivery()
    removed = []
    manager._remove_metadata = removed.append

    def checkpoint(item):
        item.cancelled = True

    manager._write_metadata = checkpoint
    args = ("owner", "upload")
    assert manager.finalize(*args)[2]
    with pytest.raises(portal_uploads.UploadError) as revoked:
        manager.finish_dispatch(*args, accepted=True)
    assert revoked.value.status == 404
    assert not upload.receipt_saved
    assert removed == [upload.upload_id]


def _link_room(*, fail_save=False):
    """Actual room admission and journal transaction, with no native worker."""
    room = object.__new__(links.LinkJobs)
    room._lock = RLock()
    room._jobs = OrderedDict()
    room._requests = OrderedDict()
    room._closed = False
    room._journal_error = False
    room._worker = None
    room._revision = 0
    room.owner_active = lambda owner: owner in {"owner", "guest"}
    room.provider = SimpleNamespace(capabilities=lambda: {"magnet": True, "youtube": True})
    records, scheduled = [], []

    def save(jobs):
        if fail_save:
            raise OSError("fixture journal write failed")
        records.append(tuple((job.id, job.source, job.stage) for job in jobs))

    room._journal = SimpleNamespace(save=save)
    room._start_worker = scheduled.append
    return room, records, scheduled


def test_link_aliases_join_one_durable_admission_and_request_conflicts_fail(monkeypatch):
    monkeypatch.setattr(links, "_MAGNET_CACHE", Cache())
    room, records, scheduled = _link_room()
    digest = "a" * 40
    url = "magnet:?xt=urn:btih:" + digest
    alias = url.upper().replace("MAGNET:", "magnet:").replace("XT=", "xt=") + "&dn=Fixture"
    receipt = room.submit("owner", url, "request-one")
    assert room.submit("owner", alias, "request-one") == receipt
    assert room.submit("guest", alias, "request-two") == receipt
    assert room.submit("guest", url, "request-two") == receipt
    assert len(records) == len(scheduled) == len(room._jobs) == 1
    assert records[0] == ((receipt, links.Source("magnet", digest), "pending"),)
    assert scheduled[0].id == receipt
    with pytest.raises(links.LinkError) as conflict:
        room.submit("owner", "magnet:?xt=urn:btih:" + "b" * 40, "request-one")
    assert conflict.value.status == 409
    assert len(records) == len(scheduled) == 1


def test_link_replay_identifier_is_scoped_to_its_owner(monkeypatch):
    monkeypatch.setattr(links, "_MAGNET_CACHE", Cache())
    room, records, scheduled = _link_room()
    first = room.submit("owner", "magnet:?xt=urn:btih:" + "a" * 40, "request-one")
    second = room.submit("guest", "magnet:?xt=urn:btih:" + "b" * 40, "request-one")
    assert first != second
    assert len(records) == len(scheduled) == len(room._jobs) == 2
    assert room.submit("owner", "magnet:?xt=urn:btih:" + "a" * 40, "request-one") == first


def test_link_journal_failure_never_schedules_or_leaves_replay_alias(monkeypatch):
    monkeypatch.setattr(links, "_MAGNET_CACHE", Cache())
    room, records, scheduled = _link_room(fail_save=True)
    for request in ("request-one", "request-two"):
        with pytest.raises(links.LinkError) as error:
            room.submit("owner", "magnet:?xt=urn:btih:" + "a" * 40, request)
        assert error.value.status == 503
        assert not room._jobs and not room._requests
        assert not records and not scheduled
        assert room._journal_error


def test_link_submission_checks_authority_and_worker_before_admission(monkeypatch):
    monkeypatch.setattr(links, "_MAGNET_CACHE", Cache())
    room, records, scheduled = _link_room()
    room.provider.capabilities = lambda: {"magnet": False, "youtube": True}
    url = "magnet:?xt=urn:btih:" + "a" * 40
    for owner, status in (("revoked", 401), ("owner", 503)):
        with pytest.raises(links.LinkError) as error:
            room.submit(owner, url, "request-one")
        assert error.value.status == status
    assert not room._jobs and not room._requests and not records and not scheduled


def test_idle_update_reservation_never_interrupts_admitted_work():
    gate = update_admission.Admission()
    events = []

    @gate.wrap(lambda: "fenced")
    def operation(*, fail=False):
        events.append("entered")
        assert not gate.reserve(lambda: False)
        if fail:
            raise RuntimeError("fixture operation failed")
        return "finished"

    assert operation() == "finished"
    with pytest.raises(RuntimeError, match="fixture operation failed"):
        operation(fail=True)
    assert gate.reserve(lambda: False)
    assert operation() == "fenced"
    assert events == ["entered", "entered"]
    assert not gate.reserve(lambda: False)
    gate.release()
    assert operation() == "finished"


def test_update_reservation_requires_idle_proof_from_every_service(monkeypatch):
    gate = update_admission.Admission()

    class Service:
        def __init__(self):
            self.busy = False

        def activity(self):
            return self.busy

    playback, transfers = Service(), Service()
    gate.register_probe(playback.activity)
    gate.register_probe(transfers.activity)
    work = gate.wrap(lambda: "fenced")(lambda: "admitted")
    for service in (playback, transfers):
        for state in (True, None, 0, "", "unknown"):
            service.busy = state
            assert not gate.reserve(lambda: False)
            assert work() == "admitted"
        service.busy = False

    def unavailable():
        raise OSError("fixture activity unavailable")

    diagnostics = []
    monkeypatch.setattr(update_admission, "_write_diagnostic",
                        lambda *args, **kwargs: diagnostics.append(kwargs["code"]) or False)
    assert not gate.reserve(unavailable)
    assert gate.diagnostic_failed
    assert diagnostics == ["runtime.background_job_failed"]
    assert work() == "admitted"
    assert gate.reserve(lambda: False)
    assert work() == "fenced"
    gate.release()
    assert work() == "admitted"


def test_prepared_update_identity_is_invalidated_by_baseline_change_or_uncertainty():
    baseline = ["previous-source"]
    candidate = "prepared-source"

    def current():
        return baseline[0]

    prepared = update_admission.prepared_key(candidate, current)
    assert prepared == update_admission.prepared_key(candidate, current)
    baseline[0] = "new-source"
    assert prepared != update_admission.prepared_key(candidate, current)
    assert prepared != update_admission.prepared_key("different-candidate", current)

    def unreadable():
        raise OSError("fixture unreadable baseline")

    assert update_admission.prepared_key(candidate, unreadable) != prepared
    assert (update_admission.prepared_key(candidate, unreadable)
            != update_admission.prepared_key(candidate, unreadable))


def test_receiver_identity_and_playback_confirmation_are_separate():
    owned = "https://example.invalid/owned/index.m3u8"
    title = "Fixture"
    for state, exact_id, exact_title in product(
            ("PLAYING", "PAUSED", "BUFFERING", "IDLE"), (False, True), (False, True)):
        info = {"player_state": state, "content_id": owned if exact_id else owned + "?other",
                "title": title if exact_title else "Unrelated work"}
        expected = exact_id and exact_title and state in {"PLAYING", "PAUSED", "BUFFERING"}
        assert playback_state.direct_owned_matches(info, title, owned) is expected
        assert playback_state.hls_session_matches(info, owned, title) is expected
        assert playback_state.hls_start_confirmed(info, owned, title) is (
            expected and state in {"PLAYING", "PAUSED"})
    assert not playback_state.hls_start_confirmed(None, owned, title)


def test_progressive_upload_admission_respects_rate_and_buffer_boundaries():
    mib = early_cast_policy.MIB
    size = 128 * mib
    floor = 16 * mib
    cap = 64 * mib
    # 8 Mbit/s media = 1 MB/s; at 16/128 MiB buffered, the remaining
    # fraction is 7/8 and the safety margin is 1.5.
    assert not early_cast_policy.decide(floor - 1, size, 10**8, 8_000_000).start
    assert not early_cast_policy.decide(floor, size, 1_312_499, 8_000_000).start
    assert early_cast_policy.decide(floor, size, 1_312_500, 8_000_000).start
    assert not early_cast_policy.decide(cap, size, 499_999, 8_000_000).start
    assert early_cast_policy.decide(cap, size, 500_000, 8_000_000).start
    for rate in (None, 0, float("inf"), float("nan")):
        assert not early_cast_policy.decide(cap, size, rate, 8_000_000).start
    assert not early_cast_policy.decide(size, size, 10**8, 8_000_000).start


def test_source_clock_resume_and_queue_advance_preserve_playback_intent():
    assert playback_state.absolute_encoded_position(100, 10, 200, 2) == 120
    assert playback_state.absolute_encoded_position(190, 10, 200, 2) == 200
    assert playback_state.absolute_encoded_position(100, None, 200, 2) is None
    assert playback_state.start_offset(None, 120) == 120
    assert playback_state.start_offset(0, 120) == 0
    assert not playback_state.playback_ended("PLAYING", "IDLE", has_session=True, busy=True)
    assert not playback_state.playback_ended("PLAYING", "IDLE", has_session=False, busy=False)
    assert playback_state.playback_ended("PLAYING", "IDLE", has_session=True, busy=False)
    assert playback_state.next_media("removed", ["successor", "other"],
                                    repeat_current=False, auto_next=True, successor="successor") == "successor"
    assert playback_state.next_media("removed", ["other"],
                                    repeat_current=False, auto_next=True, successor="successor") is None


@pytest.mark.parametrize("fps,expected", [
    (float("inf"), 1.0), (float("nan"), 1.0), (5e-324, 1.0),
    pytest.param(10**1000, 1.0, id="overflowing-integer"),
    (25, 0.04), (0.5, 2.0), (None, 1.0), (0, 1.0), ("bad", 1.0),
])
def test_frame_step_never_uses_nonfinite_or_zero_interval(fps, expected):
    assert playback_state.frame_step_delta(fps) == expected


def _handoff_evidence():
    return handoff.Evidence(10, "lease", "candidate", "worker", 1, "receiver",
                            "http://fixture.invalid/media", 30.0, 100.0,
                            sources_live=2, sources_required=2)


@pytest.mark.parametrize("field,value,reason", [
    ("contiguous_buffer_s", float("inf"), "buffer_uncertain"),
    ("contiguous_buffer_s", float("nan"), "buffer_uncertain"),
    ("contiguous_buffer_s", True, "buffer_uncertain"),
    ("contiguous_buffer_s", -1, "buffer_uncertain"),
    ("expires_at", float("inf"), "clock_or_budget_uncertain"),
    ("expires_at", float("nan"), "clock_or_budget_uncertain"),
    ("process_id", True, "identity_uncertain"),
    ("source_lease", "", "identity_uncertain"),
    ("epoch", -1, "identity_uncertain"),
    ("sources_live", float("nan"), "source_state_uncertain"),
    ("sources_required", 0, "source_state_uncertain"),
    ("uploads_in_progress", False, "source_state_uncertain"),
])
def test_handoff_malformed_evidence_never_authorises_restart(field, value, reason):
    good = _handoff_evidence()
    bad = replace(good, **{field: value})
    assert handoff.prepare(handoff.Handoff(), bad, 1, 20).state == handoff.ABORTED
    prepared = handoff.prepare(handoff.Handoff(), good, 1, 20)
    ready = handoff.ready(prepared, good, 2)
    for transition, state in ((handoff.ready, prepared), (handoff.ready, ready),
                              (handoff.commit, ready)):
        result = transition(state, bad, 3)
        assert result.state == handoff.ABORTED and result.reason == reason
        assert result.rollback_required


def test_handoff_revalidates_ready_and_never_weakens_quorum_or_extends_deadline():
    good = _handoff_evidence()
    prepared = handoff.prepare(handoff.Handoff(), good, 1, 20)
    ready = handoff.ready(prepared, replace(good, expires_at=200), 2)
    assert ready.state == handoff.READY and ready.bound.expires_at == 100
    weakened = replace(good, sources_required=1)
    assert handoff.commit(ready, weakened, 3).reason == "source_quorum_changed"
    assert handoff.ready(ready, replace(good, sources_live=1), 3).reason == "source_quorum_lost"
    assert handoff.ready(ready, replace(good, contiguous_buffer_s=5), 3).reason == "buffer_short"
    assert handoff.commit(ready, good, 1.5).reason == "clock_regressed"
    assert handoff.commit(ready, replace(good, expires_at=200), 100).reason == "evidence_expired"
    assert handoff.commit(ready, good, 3).state == handoff.COMMITTED
    for invalid in (float("nan"), float("inf"), True, -1):
        assert handoff.prepare(handoff.Handoff(), good, invalid, 20).state == handoff.ABORTED
        assert handoff.prepare(handoff.Handoff(), good, 1, invalid).state == handoff.ABORTED
        assert handoff.commit(ready, good, invalid).state == handoff.ABORTED


def test_real_worker_readback_never_reuses_missing_clock_evidence():
    url = "http://fixture.invalid/movie.m3u8"
    values = {"position": 10.0, "duration": 120.0}
    info = {"content_id": url, "receiver_session_id": "app",
            "media_session_id": 7, "player_state": "PLAYING"}
    port = SimpleNamespace(_require_reserved_target=lambda: None,
                           external_info=lambda: dict(info),
                           observe=lambda *_: None,
                           position=lambda: values["position"],
                           duration=lambda: values["duration"])
    worker = RealWorker(port, "12345678123442348234123456789abc")
    worker.row.update(state="playing", generation=1, stream_url=url)
    worker.identity = (url, "app", 7)
    for bad in (None, float("nan"), float("inf"), -1, True, "120", 10**1000):
        values.update(position=10.0, duration=120.0)
        worker._readback()
        assert worker.row["position"] == 10.0 and worker.row["duration"] == 120.0
        values.update(position=bad, duration=bad)
        worker._readback()
        assert "position" not in worker.row and "duration" not in worker.row


def test_real_worker_observation_fences_reservation_lost_during_readback():
    from cast_agent_protocol import ProtocolError

    url = "http://fixture.invalid/movie.m3u8"
    info = {"content_id": url, "receiver_session_id": "app",
            "media_session_id": 7, "player_state": "PAUSED"}
    owned = True

    def require():
        if not owned:
            raise PermissionError("lost reservation")

    def read():
        nonlocal owned
        owned = False
        return info

    port = SimpleNamespace(_require_reserved_target=require, external_info=read,
                           observe=lambda *_: None, position=lambda: 30.0,
                           duration=lambda: 120.0)
    worker = RealWorker(port, "12345678123442348234123456789abc")
    worker.row.update(state="playing", generation=1, stream_url=url, position=10.0)
    worker.identity = (url, "app", 7)
    before = worker.row.copy()
    with pytest.raises(ProtocolError):
        worker._observe()
    assert worker.fenced and worker.row == before
    owned = True
    with pytest.raises(ProtocolError):
        worker._observe()


def _reattach_fixture(monkeypatch):
    from copy import deepcopy

    hello = {"proto": agent_proto.PROTO_VERSION, "min": agent_proto.MIN_SUPPORTED,
             "max": agent_proto.MAX_SUPPORTED, "build": "fixture", "agent_pid": 10,
             "started_at": 1.0, "seq": 4, "generation_fence": True}
    row = {"session": "s1", "receiver": "cast:" + "a" * 32, "state": "playing",
           "generation": 1, "stream_url": "http://fixture.invalid/media.m3u8",
           "position": 10.0, "duration": 120.0}
    checkpoint = {"agent": deepcopy(hello), "seq": 4, "receiver": row["receiver"],
                  "session": "s1", "generation": 1, "stream_url": row["stream_url"]}
    observations, commands = [], []

    def observe(*args, **kwargs):
        observations.append(True)
        return agent_ipc._observation(hello, {"seq": 4, "sessions": [deepcopy(row)]})

    def dispatch(command, args, **kwargs):
        commands.append(command)
        if command == "stop":
            row["state"] = "ended"
            return deepcopy(row)
        raise agent_ipc.AgentUnavailable("acknowledgement lost")

    monkeypatch.setattr(agent_ipc, "observe_sessions", observe)
    monkeypatch.setattr(agent_ipc, "session_command", dispatch)
    return checkpoint, row, observations, commands


@pytest.mark.parametrize("damage", ["closed", "lost-ack", "ended", "confirmed-stop"])
def test_reattach_cannot_export_uncertain_or_terminal_checkpoint(monkeypatch, damage):
    checkpoint, row, observations, commands = _reattach_fixture(monkeypatch)
    port = RealAgentReceiverPort(checkpoint)
    prior = port.checkpoint()
    assert prior == checkpoint and not commands
    if damage == "closed":
        port.close()
    elif damage == "lost-ack":
        assert not port.pause() and port.uncertain
    elif damage == "ended":
        row["state"] = "ended"
        assert port.refresh() is None and port.uncertain
    else:
        assert port.stop()
    sent = commands[:]
    with pytest.raises(agent_ipc.AgentUnavailable):
        port.checkpoint()
    assert not port.pause() and not port.resume() and not port.stop()
    assert commands == sent
    assert prior == checkpoint  # historical evidence is not silently rewritten


@pytest.mark.parametrize("field,value", [
    ("agent_pid", True), ("started_at", float("nan")), ("proto", "1"),
    ("build", ""), ("generation_fence", "true"),
])
def test_malformed_reattach_identity_fails_before_ipc(monkeypatch, field, value):
    checkpoint, _row, observations, commands = _reattach_fixture(monkeypatch)
    checkpoint["agent"][field] = value
    with pytest.raises(agent_ipc.AgentUnavailable):
        RealAgentReceiverPort(checkpoint)
    assert not observations and not commands


@pytest.mark.parametrize("damage,code", [
    ({"lease_approved": False}, "lease_unverified"),
    ({"can_reach_source": False}, "source_unreachable"),
    ({"spare_streams": 0}, "resource_exhausted"),
    ({"observed_age_ms": planner.MAX_AGE_MS + 1}, "target_unreachable"),
])
def test_cast_planner_never_keeps_a_route_that_lost_its_facts(damage, code):
    matrix = {"tv": TargetEntry("tv", "TV", ("cast",), (), ("h264",),
                                (Seen("a", "ready", 0),), "ready")}
    request = planner.Request("tv", "a", "seekable_media", "h264", "s1", "room")
    node = planner.Capacity("a", 0, frozenset({"h264"}), frozenset(), frozenset(),
                            1, True, True, True, 2)
    current = planner.select(request, matrix, (node,))
    assert current == planner.Plan("a", "tv", "direct", "a", "s1") and current.requires_preflight
    refused = planner.select(request, matrix, (replace(node, **damage),), current=current)
    assert isinstance(refused, planner.NoRoute) and refused.code == code
    renewed = planner.select(replace(request, current_session="s2"), matrix, (node,), current=current)
    assert renewed.session_id == "s2"
    both = {"tv": replace(matrix["tv"], seen_by=(Seen("a", "ready", 0), Seen("b", "ready", 0)))}
    moved = planner.select(request, both, (replace(node, **damage), replace(node, node_id="b")),
                           current=current)
    assert moved.processing_node_id == "b"


def _federation(status, body):
    # Boundary methods only: no runtime, threads or peers.
    service = object.__new__(FederatedSearch)
    service.fetch = lambda _origin, _path, _query: (status, body)
    return service


def test_find_federation_bounds_and_validates_each_peer_reply():
    good = [{"content_key": str(n), "kind": "video", "title": "Film"} for n in range(3)]
    hostile = [{"content_key": "x", "kind": "video", "title": "Film", "copies": []}]
    rows = _federation(200, {"entries": hostile + good})._ask("peer", "film", 2)
    assert rows == [{**good[0], "origin_id": "peer"}]
    for status, body in ((503, {"entries": good}), (200, None), (200, {"entries": "x"})):
        assert _federation(status, body)._ask("peer", "film", 2) is None


def test_find_federation_merges_copies_without_promoting_offline_or_paging_backwards():
    row = {"content_key": "k", "title": "Film"}
    rows = merge([], [{**row, "content_key": "gone", "origin_id": "off"},
                      {**row, "origin_id": "off"}, {**row, "origin_id": "on"},
                      {**row, "origin_id": "on"}], {"on": {"state": "fresh"}})
    assert [r["content_key"] for r in rows] == ["k", "gone"]
    assert [(c["origin"], c["online"]) for c in rows[0]["copies"]] == [("on", True), ("off", False)]
    service = _federation(200, {})
    first = service._page(rows, 1, None, [], False, "film")
    assert service._page(rows, 1, "LTE=", [], False, "film")["groups"] == first["groups"]
    assert service._page(rows, 1, first["next"], [], False, "film")["groups"] != first["groups"]
    assert service._page(rows, 1, None, ["off"], False, "film")["partial"] is True
