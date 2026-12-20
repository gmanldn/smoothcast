"""Accessible queue labels stay useful as position and playback change."""

import queue_row_accessibility


def test_queue_row_label_announces_title_position_and_playback_state():
    assert queue_row_accessibility.label("Safe title", 2, 4, False) == "Safe title, 2 of 4, Queued"
    assert queue_row_accessibility.label("Safe title", 1, 4, True) == "Safe title, 1 of 4, Now playing"


def test_queue_row_label_uses_only_the_supplied_display_title():
    private_path = "/home/alice/Private/Film.mkv"
    assert queue_row_accessibility.label("Film", 1, 1, False) == "Film, 1 of 1, Queued"
    assert private_path not in queue_row_accessibility.label("Film", 1, 1, False)
