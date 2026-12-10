"""Disposable-cache self-repair decisions (#5156). Pure, no I/O."""
import cache_repair as cr

OK = dict(kind="thumbnail", identity="id1", generation=2)


def rec(**kw):
    return cr.Record(**{**OK, **kw})


def test_verified_record_is_served_and_never_repaired():
    assert cr.decide(rec(), cr.Check("ok")).action == "serve"


def test_corrupt_missing_truncated_invalidate_only_this_record_and_regenerate():
    for status in ("missing", "truncated", "corrupt"):
        d = cr.decide(rec(), cr.Check(status), now=100.0)
        assert d.action == "regenerate" and d.invalidate is True
        assert d.serve_stale is False


def test_active_readers_defer_invalidation_but_never_serve_bad_bytes():
    d = cr.decide(rec(readers=2), cr.Check("corrupt"), now=0.0)
    assert d.action == "defer" and d.invalidate is False and d.serve_stale is False


def test_stale_generation_or_identity_mismatch_is_not_acted_on():
    assert cr.decide(rec(), cr.Check("corrupt", generation=1), current_generation=2).action == "ignore"
    assert cr.decide(rec(), cr.Check("corrupt", identity="other")).action == "ignore"


def test_protected_files_are_never_invalidated():
    for protected in ("original", "upload", "active_generation"):
        d = cr.decide(rec(protected=protected), cr.Check("corrupt"))
        assert d.action == "ignore" and d.invalidate is False


def test_retry_is_bounded_with_backoff_and_then_gives_up():
    d = cr.decide(rec(attempts=1, last_attempt=100.0), cr.Check("corrupt"), now=101.0)
    assert d.action == "wait" and d.retry_at > 101.0
    d = cr.decide(rec(attempts=1, last_attempt=100.0), cr.Check("corrupt"), now=100.0 + 10_000)
    assert d.action == "regenerate"
    d = cr.decide(rec(attempts=cr.MAX_ATTEMPTS), cr.Check("corrupt"), now=1e9)
    assert d.action == "give_up" and d.serve_stale is False


def test_fetch_only_from_independently_authorised_peer_for_same_identity():
    d = cr.decide(rec(), cr.Check("corrupt"), peers=[cr.Peer("p", authorised=False, identity="id1")])
    assert d.action == "regenerate"
    d = cr.decide(rec(), cr.Check("corrupt"), peers=[cr.Peer("p", authorised=True, identity="other")])
    assert d.action == "regenerate"
    d = cr.decide(rec(), cr.Check("corrupt"), peers=[cr.Peer("p", authorised=True, identity="id1")])
    assert d.action == "fetch" and d.peer == "p"


def test_exhausted_storage_does_not_regenerate_or_loop():
    d = cr.decide(rec(), cr.Check("corrupt"), storage_ok=False, now=5.0)
    assert d.action == "wait" and d.invalidate is True and d.retry_at > 5.0


def test_repairs_coalesce_per_record_key():
    reg = cr.Inflight()
    assert reg.begin(rec()) is True
    assert reg.begin(rec()) is False
    assert reg.begin(rec(generation=3)) is True
    reg.end(rec())
    assert reg.begin(rec()) is True


def test_unknown_status_is_treated_as_corrupt_never_valid():
    assert cr.decide(rec(), cr.Check("???")).action == "regenerate"
    assert cr.decide(rec(), None).action == "regenerate"
