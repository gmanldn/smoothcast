"""Extra branch coverage for the browser-to-mesh transfer session contract (#569)."""
from __future__ import annotations

import itertools

import pytest

from src import transfer_session as T

PEERS = [{"id": "a", "online": True, "load": 0.5}, {"id": "b", "online": True, "load": 0.1},
         {"id": "off", "online": False}]
SHA = "a" * 64


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def tr():
    clock = Clock()
    n = itertools.count(1)
    x = T.Transfers(clock, rng=lambda: f"{next(n):032x}")
    x.clock_obj = clock
    return x


def body(**kw):
    d = {"intent": "queue", "client_op_id": "op1", "name": "Movie.mkv", "size": 100}
    d.update(kw)
    return d


def made(tr, owner="o", **kw):
    st, v = tr.create(owner, body(**kw), PEERS)
    assert st == 201, v
    return v["id"]


def test_default_rng_is_unique_hex():
    t = T.Transfers(Clock())
    a, b = t.rng(), t.rng()
    assert a != b and len(a) == 32 and int(a, 16) >= 0


@pytest.mark.parametrize("name,expected", [
    ("a/b\\c.txt", "c.txt"), ("..hidden", "hidden"), ("  x \x00y.mp4 ", "x y.mp4"),
    ("bad\x07name\n", "badname"), ("a" * 300, "a" * 200), ("dir/", None), ("...", None),
    ("", None), (None, None), (5, None), (b"x", None),
])
def test_safe_name(name, expected):
    assert T.safe_name(name) == expected


def test_err_includes_extra_fields():
    assert T.err(409, "c", "m", n=1) == (409, {"error": "c", "message": "m", "n": 1})


@pytest.mark.parametrize("host,origin,lan,expected", [
    ("h:1", None, True, None), ("h:1", "", True, None), ("h:1", "null", True, None),
    ("h:1", "http://h:1", True, None), ("h:1", "https://h:1/", True, None),
    ("h:1", "http://evil", True, "cross_origin"), ("h:1", "http://h:1", False, "lan_only"),
    (None, "http://h", True, "cross_origin"), (None, None, True, None),
])
def test_guard(host, origin, lan, expected):
    r = T.guard(host, origin, lan)
    assert (r[1]["error"] if r else None) == expected
    if r:
        assert r[0] == 403


@pytest.mark.parametrize("owner,b", [
    ("o", None), ("o", []), ("", body()), (None, body()),
    ("o", body(intent="delete")), ("o", body(client_op_id="bad id!")),
    ("o", body(client_op_id="x" * 65)), ("o", body(client_op_id=7)),
    ("o", body(name="..")), ("o", body(name=None)),
    ("o", body(media_type="video")), ("o", body(media_type=5)),
    ("o", body(digest="XYZ")), ("o", body(digest=5)), ("o", body(digest="A" * 64)),
])
def test_create_rejects_malformed_requests(tr, owner, b):
    st, v = tr.create(owner, b, PEERS)
    assert (st, v["error"]) == (400, "bad_request")
    assert tr.s == {}


@pytest.mark.parametrize("size", [0, -1, True, 1.5, "10", None])
def test_create_rejects_bad_size(tr, size):
    assert tr.create("o", body(size=size), PEERS)[1]["error"] == "bad_size"


def test_create_size_limits(tr):
    assert tr.create("o", body(size=T.MAX_FILE + 1), PEERS)[0] == 413
    assert tr.create("o", body(size=T.MAX_FILE), PEERS)[0] == 201


def test_create_mime_is_lowercased_and_digest_accepted(tr):
    st, v = tr.create("o", body(media_type="Video/MP4", digest=SHA), PEERS)
    assert st == 201
    assert tr.s[v["id"]]["mime"] == "video/mp4"


def test_view_shape_and_capabilities(tr):
    st, v = tr.create("o", body(early_stream=True), PEERS)
    assert v["capabilities"] == ["resume", "early_stream"]
    assert v["upload"] == f"/api/transfers/{v['id']}/data" and v["chunk_size"] == T.CHUNK
    assert v["target"] == {"node": "b", "room": None} and v["route"] == "direct"
    st, v2 = tr.create("o", body(client_op_id="op2"), PEERS)
    assert v2["capabilities"] == ["resume"]
    assert set(v) == {"version", "id", "state", "intent", "name", "size", "received_bytes", "durable_bytes",
                      "route", "target", "upload", "chunk_size", "max_concurrency", "expires_at",
                      "capabilities", "error"}


def test_idempotent_create_and_op_reuse_conflict(tr):
    first = tr.create("o", body(), PEERS)
    again = tr.create("o", body(), PEERS)
    assert again == (200, first[1])
    st, v = tr.create("o", body(size=101), PEERS)
    assert (st, v["error"]) == (409, "op_reused")
    # the same op id from another owner is independent
    assert tr.create("p", body(), PEERS)[0] == 201


def test_prior_op_for_vanished_session_creates_a_new_one(tr):
    first = tr.create("o", body(), PEERS)[1]["id"]
    del tr.s[first]
    st, v = tr.create("o", body(), PEERS)
    assert st == 201 and v["id"] != first


@pytest.mark.parametrize("b,peers,status,code", [
    (dict(intent="copy"), PEERS, 400, "target_required"),
    (dict(intent="copy", target={"room": "x"}), PEERS, 400, "target_required"),
    (dict(target={"node": "zzz"}), PEERS, 404, "unknown_target"),
    (dict(target={"node": "off"}), PEERS, 409, "target_offline"),
    (dict(), [{"id": "off", "online": False}], 409, "target_offline"),
    (dict(), [], 409, "target_offline"),
])
def test_create_target_errors(tr, b, peers, status, code):
    st, v = tr.create("o", body(**b), peers)
    assert (st, v["error"]) == (status, code)


def test_target_offline_message_depends_on_explicit_choice(tr):
    explicit = tr.create("o", body(target={"node": "off"}), PEERS)[1]["message"]
    implicit = tr.create("o", body(), [])[1]["message"]
    assert explicit != implicit


def test_explicit_target_with_room_and_non_dict_target(tr):
    st, v = tr.create("o", body(target={"node": "a", "room": "lounge"}), PEERS)
    assert v["target"] == {"node": "a", "room": "lounge"}
    st, v = tr.create("o", body(client_op_id="op2", target="a"), PEERS)
    assert (st, v["target"]["node"]) == (201, "b")


def test_per_owner_and_global_active_limits(tr):
    for i in range(T.MAX_PER_OWNER):
        assert tr.create("o", body(client_op_id=f"op{i}"), PEERS)[0] == 201
    st, v = tr.create("o", body(client_op_id="more"), PEERS)
    assert (st, v["error"]) == (429, "too_many_transfers")
    # a finished transfer frees a slot
    tr.cancel("o", next(iter(tr.s)))
    assert tr.create("o", body(client_op_id="more"), PEERS)[0] == 201
    for i in range(T.MAX_ACTIVE):
        tr.create(f"u{i}", body(client_op_id="x"), PEERS)
    active = [x for x in tr.s.values() if x["state"] not in T.TERMINAL]
    assert len(active) == T.MAX_ACTIVE
    assert tr.create("late", body(), PEERS)[1]["error"] == "too_many_transfers"


def test_pending_bytes_budget(tr):
    assert tr.create("a", body(size=T.MAX_FILE, client_op_id="1"), PEERS)[0] == 201
    assert tr.create("b", body(size=T.MAX_FILE, client_op_id="2"), PEERS)[0] == 201
    st, v = tr.create("c", body(size=1, client_op_id="3"), PEERS)
    assert (st, v["error"]) == (507, "no_space")


def test_durable_bytes_release_pending_budget(tr):
    a = tr.create("a", body(size=T.MAX_FILE, client_op_id="1"), PEERS)[1]["id"]
    tr.create("b", body(size=T.MAX_FILE, client_op_id="2"), PEERS)
    assert tr.create("c", body(size=1, client_op_id="3"), PEERS)[0] == 507
    tr.put_chunk("a", a, 0, 1)
    tr.mark_durable(a, 1)
    assert tr.create("c", body(size=1, client_op_id="3"), PEERS)[0] == 201


def test_unknown_and_foreign_transfers_look_identical(tr):
    tid = made(tr)
    for call in (tr.get, tr.resume, tr.finalise, tr.cancel, tr.source_changed):
        assert call("intruder", tid)[1]["error"] == "unknown_transfer"
        assert call("o", "nope")[0] == 404
    assert tr.put_chunk("intruder", tid, 0, 1)[0] == 404


def test_put_chunk_validation_order(tr):
    tid = made(tr)
    for off, ln in [(-1, 1), (0, 0), (0, -5), (True, 1), (0, True), ("0", 1), (0, None), (0.5, 1)]:
        assert tr.put_chunk("o", tid, off, ln)[1]["error"] == "bad_range", (off, ln)
    st, v = tr.put_chunk("o", tid, 0, T.CHUNK + 1)
    assert (st, v["error"], v["chunk_size"]) == (413, "chunk_too_large", T.CHUNK)
    st, v = tr.put_chunk("o", tid, 5, 1)
    assert (st, v["error"], v["received_bytes"]) == (409, "offset_mismatch", 0)
    st, v = tr.put_chunk("o", tid, 0, 101)
    assert (st, v["error"], v["size"]) == (416, "past_end", 100)
    assert tr.s[tid]["received_bytes"] == 0


def test_put_chunk_progress_buffering_and_not_accepting(tr):
    tid = made(tr)
    st, v = tr.put_chunk("o", tid, 0, 40)
    assert (st, v["state"], v["received_bytes"]) == (200, "transferring", 40)
    st, v = tr.put_chunk("o", tid, 40, 60)
    assert v["state"] == "buffering"
    st, v = tr.put_chunk("o", tid, 100, 1)
    assert (st, v["error"], v["state"]) == (409, "not_accepting", "buffering")


def test_put_chunk_extends_idle_deadline(tr):
    tid = made(tr)
    tr.clock_obj.t += 100
    st, v = tr.put_chunk("o", tid, 0, 1)
    assert v["expires_at"] == tr.clock_obj.t + T.IDLE_TTL_S


def test_idle_expiry_fails_session_with_410(tr):
    tid = made(tr)
    tr.clock_obj.t += T.IDLE_TTL_S - 1
    assert tr.get("o", tid)[0] == 200
    tr.clock_obj.t += 1
    st, v = tr.get("o", tid)
    assert (st, v["error"]) == (410, "expired")
    assert tr.s[tid]["state"] == "failed"
    assert tr.put_chunk("o", tid, 0, 1)[0] == 410
    assert tr.cancel("o", tid)[0] == 410


def test_terminal_sessions_do_not_expire_again(tr):
    tid = made(tr)
    tr.cancel("o", tid)
    tr.clock_obj.t += 10 * T.IDLE_TTL_S
    assert tr.get("o", tid)[1]["state"] == "cancelled"


def test_mark_durable_clamps_is_monotonic_and_ignores_junk(tr):
    tid = made(tr)
    tr.put_chunk("o", tid, 0, 50)
    tr.mark_durable(tid, 999)
    assert tr.s[tid]["durable_bytes"] == 50
    tr.mark_durable(tid, 10)
    assert tr.s[tid]["durable_bytes"] == 50
    tr.mark_durable(tid, True)
    tr.mark_durable(tid, "70")
    tr.mark_durable("missing", 5)
    assert tr.s[tid]["durable_bytes"] == 50
    tr.cancel("o", tid)
    tr.mark_durable(tid, 50)  # terminal: untouched
    assert tr.s[tid]["durable_bytes"] == 50


def test_resume_rewinds_to_durable_offset(tr):
    tid = made(tr)
    tr.put_chunk("o", tid, 0, 60)
    tr.mark_durable(tid, 20)
    st, v = tr.resume("o", tid)
    assert (v["received_bytes"], v["state"]) == (20, "transferring")
    tr.resume("o", tid)
    tr.mark_durable(tid, 0)
    tr.s[tid]["durable_bytes"] = 0
    assert tr.resume("o", tid)[1]["state"] == "negotiating"


def test_resume_after_unflushed_final_chunk_reopens_upload(tr):
    tid = made(tr)
    tr.put_chunk("o", tid, 0, 100)
    assert tr.s[tid]["state"] == "buffering"
    tr.mark_durable(tid, 30)
    v = tr.resume("o", tid)[1]
    assert (v["received_bytes"], v["state"]) == (30, "transferring")
    assert tr.put_chunk("o", tid, 30, 70)[1]["state"] == "buffering"


def test_resume_when_fully_durable_stays_buffering(tr):
    tid = made(tr)
    tr.put_chunk("o", tid, 0, 100)
    tr.mark_durable(tid, 100)
    v = tr.resume("o", tid)[1]
    assert (v["received_bytes"], v["state"]) == (100, "buffering")


def test_resume_leaves_ready_and_terminal_states_alone(tr):
    tid = made(tr)
    tr.put_chunk("o", tid, 0, 100)
    tr.finalise("o", tid)
    v = tr.resume("o", tid)[1]
    assert (v["state"], v["received_bytes"]) == ("ready", 100)


def test_finalise_paths(tr):
    tid = made(tr)
    st, v = tr.finalise("o", tid)
    assert (st, v["error"], v["received_bytes"]) == (409, "incomplete", 0)
    tr.put_chunk("o", tid, 0, 100)
    st, v = tr.finalise("o", tid)
    assert (st, v["state"], v["durable_bytes"]) == (200, "ready", 100)
    assert tr.finalise("o", tid)[1]["state"] == "ready"  # idempotent
    tr.advance(tid, "playing")
    assert tr.finalise("o", tid)[1]["state"] == "playing"
    tr.advance(tid, "completed")
    assert tr.finalise("o", tid)[1]["state"] == "completed"


def test_finalise_digest_verification(tr):
    tid = made(tr, digest=SHA)
    tr.put_chunk("o", tid, 0, 100)
    st, v = tr.finalise("o", tid, "b" * 64)
    assert (st, v["error"]) == (422, "digest_mismatch")
    assert tr.s[tid]["state"] == "failed" and tr.s[tid]["error"] == "digest_mismatch"
    assert tr.finalise("o", tid, SHA)[1]["error"] == "incomplete"
    ok = made(tr, client_op_id="op2", digest=SHA)
    tr.put_chunk("o", ok, 0, 100)
    assert tr.finalise("o", ok)[1]["error"] == "digest_mismatch"  # missing digest counts as mismatch
    ok2 = made(tr, client_op_id="op3", digest=SHA)
    tr.put_chunk("o", ok2, 0, 100)
    assert tr.finalise("o", ok2, SHA)[0] == 200


def test_advance_only_moves_forward(tr):
    tid = made(tr)
    assert tr.advance(tid, "playing") is False  # not ready yet
    tr.put_chunk("o", tid, 0, 100)
    tr.finalise("o", tid)
    assert tr.advance(tid, "ready") is False
    assert tr.advance(tid, "bogus") is False
    assert tr.advance("missing", "playing") is False
    assert tr.advance(tid, "playing") is True
    assert tr.advance(tid, "playing") is False
    assert tr.advance(tid, "completed") is True
    assert tr.advance(tid, "completed") is False


def test_ready_can_complete_without_playing(tr):
    tid = made(tr)
    tr.put_chunk("o", tid, 0, 100)
    tr.finalise("o", tid)
    assert tr.advance(tid, "completed") is True


def test_source_changed_fails_live_and_keeps_terminal_state(tr):
    tid = made(tr)
    st, v = tr.source_changed("o", tid)
    assert (st, v["error"]) == (409, "source_changed")
    assert tr.s[tid]["state"] == "failed" and tr.s[tid]["error"] == "source_changed"
    done = made(tr, client_op_id="op2")
    tr.cancel("o", done)
    assert tr.source_changed("o", done)[0] == 409
    assert tr.s[done]["state"] == "cancelled"


def test_cancel_semantics(tr):
    tid = made(tr)
    assert tr.cancel("o", tid) == (204, {})
    assert tr.cancel("o", tid) == (204, {})  # idempotent
    other = made(tr, client_op_id="op2")
    tr.source_changed("o", other)
    st, v = tr.cancel("o", other)
    assert (st, v["error"], v["state"]) == (409, "already_finished", "failed")
    done = made(tr, client_op_id="op3")
    tr.put_chunk("o", done, 0, 100)
    tr.finalise("o", done)
    tr.advance(done, "completed")
    assert tr.cancel("o", done)[1]["error"] == "already_finished"


def test_cancel_ready_session(tr):
    tid = made(tr)
    tr.put_chunk("o", tid, 0, 100)
    tr.finalise("o", tid)
    assert tr.cancel("o", tid)[0] == 204
    assert tr.s[tid]["state"] == "cancelled"
    assert tr.put_chunk("o", tid, 100, 1)[1]["error"] == "not_accepting"


def test_target_lost_reroutes_fails_and_ignores_others(tr):
    fresh = made(tr, "o1", client_op_id="1", target={"node": "a"})
    partial = made(tr, "o2", client_op_id="2", target={"node": "a"})
    durable = made(tr, "o3", client_op_id="3", target={"node": "a"})
    copy = made(tr, "o4", client_op_id="4", intent="copy", target={"node": "a"})
    elsewhere = made(tr, "o5", client_op_id="5", target={"node": "b"})
    gone = made(tr, "o6", client_op_id="6", target={"node": "a"})
    tr.cancel("o6", gone)
    tr.put_chunk("o2", partial, 0, 10)
    tr.put_chunk("o3", durable, 0, 10)
    tr.mark_durable(durable, 10)
    tr.put_chunk("o4", copy, 0, 10)
    tr.mark_durable(copy, 10)
    out = dict(tr.target_lost("a", PEERS))
    assert out == {fresh: "rerouted:b", partial: "failed", durable: "rerouted:b", copy: "failed"}
    assert tr.s[fresh]["route"] == "direct" and tr.s[fresh]["target"]["node"] == "b"
    assert tr.s[durable]["route"] == "relay"
    assert tr.s[partial]["error"] == "target_lost" and tr.s[copy]["state"] == "failed"
    assert tr.s[elsewhere]["target"]["node"] == "b" and tr.s[gone]["state"] == "cancelled"


def test_target_lost_with_no_alternative_fails_even_fresh_sessions(tr):
    tid = made(tr, target={"node": "a"})
    only_a = [{"id": "a", "online": True}, {"id": "off", "online": False}]
    assert tr.target_lost("a", only_a) == [(tid, "failed")]
    assert tr.s[tid]["state"] == "failed"
    assert tr.target_lost("a", only_a) == []


def test_pick_prefers_least_load_then_id_and_honours_want_and_avoid():
    peers = [{"id": "z", "online": True}, {"id": "m", "online": True}, {"id": "q", "online": True, "load": 0.2}]
    assert T.Transfers._pick(peers)["id"] == "m"  # ties on load 0.0 break by id
    assert T.Transfers._pick(peers, avoid="m")["id"] == "z"
    assert T.Transfers._pick(peers, want="q")["id"] == "q"
    assert T.Transfers._pick(peers, want="q", avoid="q") is None
    assert T.Transfers._pick([{"id": "x", "online": False}], want="x") is None
    assert T.Transfers._pick([]) is None
