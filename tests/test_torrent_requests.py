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
