from torrent_deadlines import DemandBook, peer_depth, MAX_DEPTH, MIN_DEPTH


def test_earliest_deadline_first_deduped_across_readers():
    book = DemandBook()
    book.demand("a", [5, 6], 10.0, 0)
    book.demand("b", [6, 7], 1.0, 0)
    assert book.next_pieces(lambda p: False, 10) == [6, 7, 5]
    assert book.next_pieces(lambda p: p == 6, 2) == [7, 5]


def test_seek_drops_stale_demands_and_refuses_old_generation():
    book = DemandBook()
    book.demand("a", [1, 2], 1.0, 0)
    book.demand("b", [3], 5.0, 0)
    gen = book.seek("a")
    assert book.demand("a", [9], 1.0, 0) == 0
    assert book.demand("a", [40], 2.0, gen) == 1
    assert book.next_pieces(lambda p: False, 10) == [40, 3]


def test_repeated_seeks_leave_only_latest_position():
    book = DemandBook()
    for n in range(50):
        book.demand("a", range(n, n + 4), 1.0, book.generation("a"))
        gen = book.seek("a")
    book.demand("a", [99], 1.0, gen)
    assert book.pending() == 1


def test_cap_displaces_only_later_deadlines_no_starvation():
    book = DemandBook(limit=2)
    book.demand("bg", [1, 2], 100.0, 0)
    assert book.demand("play", [9], 1.0, 0) == 1
    assert book.pending() == 2 and book.next_pieces(lambda p: False, 1) == [9]
    assert book.demand("bg", [3], 200.0, 0) == 0


def test_earlier_deadline_tightens_existing_demand():
    book = DemandBook()
    book.demand("a", [1], 9.0, 0)
    book.demand("b", [2], 5.0, 0)
    book.demand("a", [1], 1.0, 0)
    assert book.next_pieces(lambda p: False, 2) == [1, 2]


def test_peer_depth_adapts_and_is_bounded():
    assert peer_depth(0, 0.1) == MIN_DEPTH
    assert peer_depth(10**9, 0.1, stalled=True) == MIN_DEPTH
    assert peer_depth(10**9, 1.0) == MAX_DEPTH
    assert peer_depth(1_000_000, 0.1) < peer_depth(8_000_000, 0.1)
