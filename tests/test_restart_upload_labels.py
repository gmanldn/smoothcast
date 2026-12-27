"""After a restart the portal's first published status names restored uploads (#9687)."""
import headless_owner
import headless_portal
import headless_state
import room_checkpoint
import sc_core_steps


def test_first_publish_after_restore_carries_the_saved_names(tmp_path):
    upload = tmp_path / "9f3c1a0b7d.mp4"
    upload.write_bytes(b"x")
    saved = tmp_path / "queue.json"
    room_checkpoint.write_checkpoint(saved, [str(upload)], display_names={str(upload): "Holiday.mp4"})
    owner = headless_owner.HeadlessOwner()
    checkpoint = sc_core_steps.ProfileCheckpoint(headless_state.QueueCheckpoint(owner, saved))
    checkpoint.owned = True
    checkpoint.restore()

    checkpoint.save()  # a save before the portal exists must not drop the labels
    assert dict(room_checkpoint.load_checkpoint(saved).display_names) == {str(upload): "Holiday.mp4"}

    hosted = headless_portal.serve(
        owner, {"SMOOTHCAST_PORTAL_BIND": "127.0.0.1", "SMOOTHCAST_TEST_CONTEXT": "1"},
        checkpoint.restored_names)
    try:  # deliberately before bind_portal, which does not publish again
        assert [row["title"] for row in hosted.host._portal_status.read()["queue"]] == ["Holiday"]
    finally:
        hosted.close()


def test_a_core_that_does_not_own_the_profile_hands_out_no_names(tmp_path):
    inner = headless_state.QueueCheckpoint(headless_owner.HeadlessOwner(), tmp_path / "queue.json")
    inner._recovered_names = {"a": "A"}
    assert sc_core_steps.ProfileCheckpoint(inner).restored_names == {}
