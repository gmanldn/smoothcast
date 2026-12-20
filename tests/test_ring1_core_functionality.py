"""Ring1 core product invariants; no I/O, devices, network or sleeps."""
from itertools import permutations, product
from pathlib import PurePosixPath
from types import SimpleNamespace
from threading import Lock

import pytest

import cast_intent as ci
import find_query
import find_schema as fs
import link_acquisition as links
import mp4_index
import portal_uploads
from magnet_cache import Cache
from portal_upload_activity import room_queue_receipts, room_transfers, upload_summary
from queue_metadata import portal_queue_id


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

        def read(offset, length):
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
        result = mp4_index.discover_index(lambda offset, length: headers.get(offset),
                                         uuid_size + 16)
        assert (plan.kind == "tail") is (uuid_size >= 24)
        assert (result.state == "index") is (uuid_size >= 24)


def test_find_partial_catalogue_preserves_identity_and_source_coverage():
    rows = links.MagnetSearchResults(
        [{"id": "a" * 40, "title": "Example Film", "kind": "film"}],
        unavailable_sources=("archive", "unknown"), partial_sources=("webtorrent",))
    lookup = lambda name: [{"kind": "film", "title": name}]
    result = links.magnet_discovery_response(lambda: rows, "Example Film", None,
                                             lookup, lambda: False)
    assert result["results"] == rows
    assert result["work"]["title"] == "Example Film"
    assert result["title_matches"] == {"a" * 40: 2}
    assert result["unavailable_sources"] == ["archive"]
    assert result["partial_sources"] == ["webtorrent"]
    assert "discovery_error" not in result


@pytest.mark.parametrize("status", [400, 403, 429, 503])
def test_find_errors_never_hide_admission_or_invent_availability(status):
    def search():
        raise links.LinkError(status, "fixture error")

    def lookup(name):
        return [{"kind": "film", "title": name}]

    if status == 503:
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
