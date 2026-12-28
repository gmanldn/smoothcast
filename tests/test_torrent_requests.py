from src.torrent_requests import DUP_AFTER_S, RequestBook, fill_order


def depth(_peer):
    return 2


def test_duplicate_only_after_delay_and_capped():
    b = RequestBook()
    assert b.request("x", "a", 0.0)
    assert b.duplicates(["x"], ["a", "b"], DUP_AFTER_S - 0.1, depth) == []
    assert b.duplicates(["x"], ["a", "b", "c"], DUP_AFTER_S, depth) == [("x", "b")]
    assert b.request("x", "b", 1.0)
    assert not b.request("x", "c", 1.0)
    assert b.duplicates(["x"], ["c"], 9.0, depth) == []


def test_duplicate_respects_peer_depth():
    b = RequestBook()
    for blk in "pq":
        b.request(blk, "b", 0.0)
    b.request("x", "a", 0.0)
    assert b.duplicates(["x"], ["b"], 5.0, depth) == []


def test_winner_cancels_loser_and_honoured_cancel_costs_nothing():
    b = RequestBook(block_bytes=100)
    b.request("x", "a", 0.0)
    b.request("x", "b", 1.0)
    assert b.complete("x", "b") == ["a"]
    b.cancelled("x", "a")
    assert b.complete("x", "a") == []
    assert b.duplicate_bytes == 0


def test_peer_ignoring_cancel_counts_duplicate_bytes():
    b = RequestBook(block_bytes=100)
    b.request("x", "a", 0.0)
    b.request("x", "b", 1.0)
    assert b.complete("x", "a") == ["b"]
    assert b.complete("x", "b") == []
    assert b.duplicate_bytes == 100
    assert b.copies("x") == 0


def test_stalled_peer_orphans_only_sole_copies():
    b = RequestBook()
    b.request("x", "a", 0.0)
    b.request("y", "a", 0.0)
    b.request("y", "b", 0.0)
    assert b.drop_peer("a") == ["x"]
    assert b.copies("y") == 1 and b.outstanding("a") == 0


def test_fill_finishes_started_then_rarest():
    avail = {0: 5, 1: 1, 2: 3, 3: 0, 4: 2, 5: 9}
    have = {5}.__contains__
    assert fill_order(have, avail, {2: 1, 0: 4, 3: 1, 5: 1}, 10) == [2, 0, 1, 4]
    assert fill_order(have, avail, {}, 2) == [1, 4]
    assert fill_order(have, avail, {}, 0) == []


def test_unsolicited_response_does_not_erase_legitimate_requests():
    b = RequestBook()
    assert b.request("x", "a", 0.0)
    assert b.request("x", "b", 1.0)
    assert b.complete("x", "intruder") == []
    assert b.copies("x") == 2
    assert b.complete("x", "a") == ["b"]


def test_seek_cancellation_cannot_consume_new_generation_request():
    b = RequestBook(block_bytes=100)
    assert b.request("x", "a", 0.0)
    assert b.request("other-reader", "a", 0.0)
    assert b.cancel_blocks(["x", "x", "unknown"]) == [("x", "a")]
    assert b.copies("other-reader") == 1
    assert not b.request("x", "a", 1.0)
    assert b.request("x", "b", 1.0)
    assert b.complete("x", "a") == []
    assert b.duplicate_bytes == 100 and b.copies("x") == 1
    assert b.complete("x", "b") == []
    assert b.copies("x") == 0


def test_cancel_tombstones_share_a_hard_request_budget():
    b = RequestBook(max_tracked=2)
    assert b.request("x", "a", 0.0)
    assert b.request("y", "b", 0.0)
    assert b.cancel_blocks(["x", "y"]) == [("x", "a"), ("y", "b")]
    assert not b.request("z", "c", 1.0)
    b.cancelled("x", "a")
    b.cancelled("x", "a")
    assert b.request("z", "c", 1.0)
    assert not b.request("w", "d", 1.0)
    assert b.drop_peer("b") == []
    assert b.request("w", "d", 2.0)
    assert b.drop_peer("c") == ["z"]
    assert b.request("q", "e", 3.0)


def test_duplicate_plan_respects_cancel_fences_and_global_capacity():
    b = RequestBook(max_tracked=4)
    assert b.request("x", "a", 0.0)
    assert b.cancel_blocks(["x"]) == [("x", "a")]
    assert b.request("x", "b", 0.0)
    assert b.request("y", "a", 0.0)
    assert b.duplicates(["x", "x", "y"], ["a", "a", "c"], 2.0, depth) == [("x", "c")]
    assert b.request("x", "c", 2.0)
    assert b.duplicates(["y"], ["b"], 3.0, depth) == []


def test_repeated_seeks_do_not_grow_pending_state_unboundedly():
    b = RequestBook(max_tracked=8)
    for generation in range(100):
        for block in range(8):
            assert b.request((generation, block), "peer", 0.0)
        retired = b.cancel_blocks((generation, block) for block in range(8))
        assert len(retired) == 8
        assert not b.request("overflow", "peer", 1.0)
        assert b.drop_peer("peer") == []
    assert b.request("new", "peer", 2.0)


def test_scarce_pieces_are_not_starved_by_common_ones_and_ties_are_stable():
    avail = {p: 8 for p in range(20)}
    avail[17] = 1
    avail[3] = 1
    order = fill_order(lambda _p: False, avail, {}, 3)
    assert order[:2] == [3, 17]
    assert order == fill_order(lambda _p: False, avail, {}, 3)
    assert fill_order(lambda _p: False, {9: 0}, {9: 2}, 5) == []
