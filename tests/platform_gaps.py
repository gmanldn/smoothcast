"""Known per-platform test gaps for the native portable-suite jobs (issue #258).

Every entry is a test that fails on that OS in CI for the stated reason. They are
skipped *there only* (never on Linux), by exact test id so passing tests keep
running. This file is the register: fix the cause, then delete the entry.
tests/test_platform_gaps.py checks that every entry still names a real test and
that Linux never skips anything. A reason starting "PRODUCT BUG" is a defect in
SmoothCast itself, not in the test.
"""
from __future__ import annotations

# platform -> {test id relative to tests/: reason}
GAPS: dict[str, dict[str, str]] = {
    "darwin": {},
    "win32": {
        'test_glob_special_names.py::test_backup_list_ignores_a_pattern_sibling[lib*]':
            'Windows filenames cannot contain * or ?.',
        'test_glob_special_names.py::test_backup_list_ignores_a_pattern_sibling[lib?x]':
            'Windows filenames cannot contain * or ?.',
        'test_glob_special_names.py::test_backup_retention_and_restore_match_names_literally[lib*]':
            'Windows filenames cannot contain * or ?.',
        'test_glob_special_names.py::test_backup_retention_and_restore_match_names_literally[lib?x]':
            'Windows filenames cannot contain * or ?.',
        'test_glob_special_names.py::test_mesh_cache_forget_removes_quarantined_copies[c*]':
            'Windows filenames cannot contain * or ?.',
        'test_glob_special_names.py::test_mesh_cache_quarantine_is_bounded[c*]':
            'Windows filenames cannot contain * or ?.',
        'test_glob_special_names.py::test_migration_removes_stale_temporaries_of_a_pattern_named_target[t*]':
            'Windows filenames cannot contain * or ?.',
        'test_house_history_boundaries.py::test_timestamps_too_close_to_the_calendar_end_are_skipped_whatever_the_offset':
            'Windows time functions reject dates near the calendar end (OSError 22).',
        'test_installer_git_guards.py::test_the_marker_records_the_tip_and_its_utc_commit_time':
            'time.tzset is POSIX-only.',
        'test_playlist_line_boundaries_load.py::test_file_name_starting_or_ending_with_an_unusual_separator_is_kept[\\x0b]':
            'Windows filenames cannot contain control characters.',
        'test_playlist_line_boundaries_load.py::test_file_name_starting_or_ending_with_an_unusual_separator_is_kept[\\x0c]':
            'Windows filenames cannot contain control characters.',
        'test_playlist_line_boundaries_load.py::test_file_name_starting_or_ending_with_an_unusual_separator_is_kept[\\x1c]':
            'Windows filenames cannot contain control characters.',
        'test_playlist_line_boundaries_load.py::test_saved_playlist_round_trips_a_file_name_with_an_unusual_separator[\\x0b]':
            'Windows filenames cannot contain control characters.',
        'test_playlist_line_boundaries_load.py::test_saved_playlist_round_trips_a_file_name_with_an_unusual_separator[\\x0c]':
            'Windows filenames cannot contain control characters.',
        'test_playlist_line_boundaries_load.py::test_saved_playlist_round_trips_a_file_name_with_an_unusual_separator[\\x1c]':
            'Windows filenames cannot contain control characters.',
        'test_portal_event_stream_client_gone.py::test_streams_of_a_vanished_client_are_released_within_a_deadline[orderly-fin]':
            'socket.MSG_DONTWAIT is POSIX-only.',
        'test_portal_event_stream_client_gone.py::test_streams_of_a_vanished_client_are_released_within_a_deadline[reset]':
            'socket.MSG_DONTWAIT is POSIX-only.',
        'test_portal_local_segments.py::test_tamper_and_symlink_rejected':
            'Creating symlinks needs privilege on Windows.',
        'test_qualify_workflow_gatekeeper.py::test_privileged_dispatch_authenticates_trusted_actor[agent-agent-gmanldn-none-false-false-0]':
            'The workflow step runs under bash, which Windows lacks.',
        'test_qualify_workflow_gatekeeper.py::test_privileged_dispatch_authenticates_trusted_actor[gmanldn-gmanldn-gmanldn-fix-false-false-0]':
            'The workflow step runs under bash, which Windows lacks.',
        'test_qualify_workflow_gatekeeper.py::test_privileged_dispatch_authenticates_trusted_actor[gmanldn-gmanldn-gmanldn-infra_retry-false-true-0]':
            'The workflow step runs under bash, which Windows lacks.',
        'test_queue_successor.py::test_a_cycle_in_the_memory_terminates_without_a_successor':
            'signal.SIGALRM is POSIX-only.',
        'test_radio_podcasts.py::test_an_offsetless_pubdate_is_utc_whatever_the_host_zone':
            'time.tzset is POSIX-only.',
        'test_receiver_memory_edges.py::test_the_state_directory_is_private':
            'Windows does not expose POSIX directory mode bits.',
        'test_reliability_metrics_guards.py::test_legacy_migration_copies_once_keeps_the_source_and_never_overwrites':
            'Windows does not expose POSIX directory mode bits.',
        'test_sqlite_backup_uri_paths.py::test_backup_then_restore_in_uri_like_folder[q?x=1]':
            'Windows filenames cannot contain ?.',
        'test_sqlite_backup_uri_paths.py::test_verify_reads_the_named_file[q?x=1]':
            'Windows filenames cannot contain ?.',
        'test_sqlite_maintenance_uri_paths.py::test_maintains_database_in_uri_like_folder[q?x=1]':
            'Windows filenames cannot contain ?.',
        'test_streamer_terminate_all.py::TerminateAllTests::test_stubborn_child_is_group_killed_and_reaped':
            'POSIX process groups do not exist on Windows.',
        'test_watch_history_boundaries.py::test_saved_position_prefers_the_positions_map_and_fingerprint_is_nanosecond':
            'Windows file timestamps are not nanosecond-exact.',
        "test_reliability_metrics.py::test_store_uses_private_posix_mode":
            "Windows does not expose POSIX 0600 file mode bits; privacy and redaction checks still run.",
    },
}
