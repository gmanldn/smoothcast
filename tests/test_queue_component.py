from queue_component import QueueComponent


def test_component_owns_live_queue_metadata():
    paths = ["a", "b"]
    component = QueueComponent(paths)
    assert component.paths is paths
    assert component.durations == {} and component.selected_index is None
    component.durations["a"] = 42.0
    component.selected_index = 1
    assert (component.paths, component.durations, component.selected_index) == (
        ["a", "b"], {"a": 42.0}, 1)


def test_add_skips_duplicates_and_keeps_list_identity():
    q: list[str] = ["a"]
    c = QueueComponent(q)
    assert c.add(["a", "b", "b", "c"]) == ["b", "c"] and q == ["a", "b", "c"] and c.paths is q


def test_remove_moves_selection_like_the_window_did():
    q = ["a", "b", "c"]
    c = QueueComponent(q)
    assert c.remove(0, 2) == ("a", 1)        # selection shifts up with its file
    assert c.remove(1, 1) == ("c", 0)        # removing the selected row picks a neighbour
    assert c.remove(0, 0) == ("b", None) and q == []


def test_remove_out_of_range_changes_nothing():
    q = ["a"]
    assert QueueComponent(q).remove(5, 0) == (None, 0) and QueueComponent(q).remove(-1, 0) == (None, 0) and q == ["a"]


def test_clear_and_reselect():
    q = ["a", "b"]
    c = QueueComponent(q)
    assert c.reselect(1) == 1 and c.reselect(2) is None and c.reselect(None) is None
    c.clear()
    assert q == [] and c.reselect(0) is None


def test_move_keeps_selection_on_same_path():
    q = ["a", "b", "c"]
    sel = QueueComponent(q).move(0, 2, 0)
    assert q == ["b", "c", "a"] and sel == 2
    assert QueueComponent(q).move(1, 0, None) is None and q == ["c", "b", "a"]


def test_headless_scenario_and_no_gtk_import():
    import pathlib
    import queue_component

    src = pathlib.Path(queue_component.__file__).read_text(encoding="utf-8")
    assert "gi" not in [ln.split()[1] for ln in src.splitlines() if ln.startswith(("import ", "from "))]
    q: list[str] = []
    c = QueueComponent(q)
    assert c.add(["a", "b", "b", "c"]) == ["a", "b", "c"]
    sel = c.move(2, 0, 1)  # c to front; selected "b" follows
    assert q == ["c", "a", "b"] and sel == 2
    removed, sel = c.remove(0, sel)
    assert removed == "c" and q == ["a", "b"] and sel == 1
    c.clear()
    assert q == [] and c.reselect(sel) is None


def test_total_duration_sums_known_and_flags_unknown():
    from queue_component import QueueComponent
    durations = {"a": 60.0, "b": 0.0, "c": 30.0}
    assert QueueComponent.total_duration(durations, ["a", "c"]) == (90.0, True)
    assert QueueComponent.total_duration(durations, ["a", "b", "z"]) == (60.0, False)
    assert QueueComponent.total_duration({}, []) == (0, True)


def test_prune_records_drops_unqueued_but_keeps_the_named_extra():
    from queue_component import QueueComponent
    records = {"a": 1, "b": 2, "c": 3}
    QueueComponent.prune_records(records, {"a"}, keep="b")
    assert records == {"a": 1, "b": 2}
    QueueComponent.prune_records(records, {"a"})
    assert records == {"a": 1}


def test_advance_revision_bumps_only_on_ordered_change():
    from queue_component import QueueComponent
    snap, rev = QueueComponent.advance_revision(None, 0, ("a", "b"))
    assert (snap, rev) == (("a", "b"), 1)
    assert QueueComponent.advance_revision(snap, rev, ("a", "b")) == (("a", "b"), 1)
    assert QueueComponent.advance_revision(snap, rev, ("b", "a")) == (("b", "a"), 2)
