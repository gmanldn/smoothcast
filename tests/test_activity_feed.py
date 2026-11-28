from activity_feed import ActivityFeed


def snap(**kw):
    base = {"title": "Film", "state": "PLAYING", "recovery": {"stage": "ok"}, "transfers": []}
    base.update(kw)
    return base


def texts(f):
    return [x["text"] for x in f.snapshot()]


def test_unchanged_snapshot_adds_nothing():
    f = ActivityFeed()
    f.observe(snap())
    n = len(f.snapshot())
    f.observe(snap())
    assert len(f.snapshot()) == n and n == 2


def test_progress_updates_one_row_in_place():
    f = ActivityFeed()
    for r in (10, 50, 90):
        f.observe(snap(transfers=[{"id": "a", "title": "Big", "stage": "receiving", "received": r, "size": 100}]))
    rows = [t for t in texts(f) if "Big" in t]
    assert rows == ["Receiving “Big” 90%"]


def test_recovery_lifecycle_and_privacy():
    f = ActivityFeed()
    f.observe(snap())
    f.observe(snap(recovery={"stage": "recovering", "title": "Recovering playback", "detail": "restart 1 of 2"}))
    assert any("restart 1 of 2" in x for x in texts(f))
    f.observe(snap(recovery={"stage": "ok"}))
    assert texts(f)[-1] == "Playback recovered"
    levels = {x["level"] for x in f.snapshot()}
    assert "ok" in levels


def test_bounded_and_since_cursor():
    f = ActivityFeed(limit=5)
    for i in range(20):
        f.note(f"cmd {i}")
    s = f.snapshot()
    assert len(s) == 5 and f.snapshot(since=s[-1]["seq"]) == []
    assert all("key" not in x for x in s)


def test_text_is_clamped():
    f = ActivityFeed()
    f.note("x\n" * 200)
    assert len(f.snapshot()[0]["text"]) <= 140
