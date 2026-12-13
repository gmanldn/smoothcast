"""Mix undo/redo history (#6852): boundaries, one-drag-one-edit, branching, bounds, stale revisions."""
import pytest

from mix_history import MAX_STATE_BYTES, MixHistory
from mix_projects import ProjectError

P, R = "p1", 3


def eq(db):
    return {"mix": {"eq": db}}


def test_empty_history_has_disabled_boundaries():
    h = MixHistory()
    assert h.next_undo(P, R) is None and h.next_redo(P, R) is None
    assert h.undo(P, R) == {"status": "empty"} and h.redo(P, R) == {"status": "empty"}


def test_undo_redo_restore_exact_states_and_name_the_next_action():
    h = MixHistory()
    h.record(P, R, "Raise bass", eq(0), eq(3))
    h.record(P, R, "Raise treble", eq(3), eq(5))
    assert h.next_undo(P, R) == "Raise treble"
    assert h.undo(P, R)["state"] == eq(3)
    assert h.next_redo(P, R) == "Raise treble" and h.next_undo(P, R) == "Raise bass"
    assert h.undo(P, R)["state"] == eq(0)
    assert h.redo(P, R)["state"] == eq(3) and h.redo(P, R)["state"] == eq(5)


def test_new_edit_after_undo_clears_redo():
    h = MixHistory()
    h.record(P, R, "a", eq(0), eq(1))
    h.undo(P, R)
    h.record(P, R, "b", eq(0), eq(2))
    assert h.next_redo(P, R) is None


def test_one_drag_is_one_edit_and_a_cancelled_gesture_leaves_nothing():
    h = MixHistory()
    h.begin(P, R, "Drag EQ", eq(0))
    assert h.commit(P, R, eq(7)) is True
    assert h.undo(P, R)["state"] == eq(0) and h.undo(P, R)["status"] == "empty"
    h.begin(P, R, "Drag EQ", eq(7))
    h.cancel(P, R)
    assert h.commit(P, R, eq(9)) is False        # nothing was begun: the cancelled drag recorded nothing
    assert h.next_undo(P, R) is None and h.next_redo(P, R) == "Drag EQ"  # only the first, undone, edit exists


def test_a_no_op_edit_is_not_recorded():
    h = MixHistory()
    assert h.record(P, R, "same", eq(1), eq(1)) is False and h.next_undo(P, R) is None


def test_other_clients_save_makes_this_history_stale_but_own_save_does_not():
    h = MixHistory()
    h.record(P, R, "a", eq(0), eq(1))
    h.committed(P, R + 1)                       # our own save
    assert h.next_undo(P, R + 1) == "a"
    assert h.next_undo(P, R + 5) is None        # someone else advanced it: stale entries dropped
    assert h.undo(P, R + 5) == {"status": "empty"}


def test_history_is_bounded_per_project_and_across_projects():
    h = MixHistory(limit=3, projects=2)
    for i in range(10):
        h.record(P, R, f"e{i}", eq(i), eq(i + 1))
    labels = []
    while (r := h.undo(P, R))["status"] == "ok":
        labels.append(r["label"])
    assert labels == ["e9", "e8", "e7"]         # oldest seven were dropped
    for name in ("a", "b", "c"):
        h.record(name, 1, name, eq(0), eq(1))
    assert h.next_undo("a", 1) is None and h.next_undo("c", 1) == "c"


def test_only_mix_subtitle_presentation_can_be_undone():
    h = MixHistory()
    for bad in ({"transport": {"playing": True}}, {"share": {"to": "x"}}, {"publish": {}}, [], None):
        with pytest.raises(ProjectError) as e:
            h.record(P, R, "bad", bad, eq(1))
        assert e.value.code == "history_state_invalid"


def test_oversized_or_non_plain_state_is_rejected():
    h = MixHistory()
    with pytest.raises(ProjectError) as e:
        h.record(P, R, "big", eq(0), {"mix": {"blob": "x" * (MAX_STATE_BYTES + 1)}})
    assert e.value.code == "history_state_too_large"
    with pytest.raises(ProjectError):
        h.record(P, R, "nan", eq(0), {"mix": {"v": float("nan")}})


def test_returned_state_is_a_copy():
    h = MixHistory()
    h.record(P, R, "a", eq(0), eq(1))
    out = h.undo(P, R)["state"]
    out["mix"]["eq"] = 99
    assert h.redo(P, R)["state"] == eq(1) and h.undo(P, R)["state"] == eq(0)
