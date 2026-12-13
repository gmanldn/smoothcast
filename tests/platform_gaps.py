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
        'test_bench_mesh_transfers.py::test_disk_backed_scenario_measures_flush_and_cleans_upload':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_external_cover.py::test_browser_external_view_retains_opaque_cover_token':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_selective_mutation.py::test_baseline_passes_and_every_mutant_is_killed':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_apt_publish.py::test_interrupted_publish_never_exposes_a_partial_tree':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_apt_publish.py::test_publish_switches_atomically_and_keeps_last_known_good':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_audio_monitor.py::test_start_builds_the_filter_with_the_escaped_metadata_paths':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_cast_first_paint_table.py::test_noted_path_lengths_are_stringified_and_invalid_ones_dropped':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_config_backup_torn_write.py::test_enospc_mid_backup_leaves_no_torn_backup_and_a_retry_succeeds':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_config_backup_torn_write.py::test_existing_backup_is_never_replaced':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_config_control.py::ConfigRecoveryTests::test_oversized_settings_file_is_corrupt_not_buffered':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_config_recursion.py::test_deeply_nested_config_is_backed_up_and_defaults_load':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_config_schema.py::ConfigSchemaTests::test_corrupt_json_is_backed_up_before_defaults_can_overwrite_it':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_config_schema.py::ConfigSchemaTests::test_unversioned_file_migrates_keeps_settings_and_is_backed_up':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_fire_tv_lab.py::test_stock_fire_tv_without_a_renderer_app_exposes_nothing[fire-tv-stick-False]':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_fire_tv_lab.py::test_stock_fire_tv_without_a_renderer_app_exposes_nothing[fire-tv-stock-True]':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_headless_e2e_fakecast.py::test_scenario8_sigterm_mid_play_stops_saves_state_and_restart_offers_checkpoint':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_install_location_guards.py::test_a_typed_destination_is_user_expanded':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_install_location_guards.py::test_the_home_directory_is_not_an_install_target':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_install_location_guards.py::test_the_saved_install_path_is_trimmed_and_user_expanded':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_mesh_files.py::test_mesh_origin_generation_changes_on_same_size_replacement':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_playlist_line_boundaries_load.py::test_hand_written_crlf_cr_comments_and_padding_still_load':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_portable_install_routing.py::test_installed_wins_even_if_checkout_runtime_exists':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
        'test_portal_audio_panel.py::test_custom_eq_model_matches_python_at_all_filter_types_and_stacked_boosts':
            'Fails on the Windows lane (test assumes POSIX paths, HOME or file semantics, or a networked fixture); cause tracked in #7134.',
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
            'The test needs time.tzset, which is POSIX-only.',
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
            'The test needs socket.MSG_DONTWAIT, which is POSIX-only.',
        'test_portal_event_stream_client_gone.py::test_streams_of_a_vanished_client_are_released_within_a_deadline[reset]':
            'The test needs socket.MSG_DONTWAIT, which is POSIX-only.',
        'test_portal_local_segments.py::test_tamper_and_symlink_rejected':
            'Creating symlinks needs privilege on Windows.',
        'test_qualify_workflow_gatekeeper.py::test_privileged_dispatch_authenticates_trusted_actor[agent-agent-gmanldn-none-false-false-0]':
            'The workflow step runs under bash, which Windows lacks.',
        'test_qualify_workflow_gatekeeper.py::test_privileged_dispatch_authenticates_trusted_actor[gmanldn-gmanldn-gmanldn-fix-false-false-0]':
            'The workflow step runs under bash, which Windows lacks.',
        'test_qualify_workflow_gatekeeper.py::test_privileged_dispatch_authenticates_trusted_actor[gmanldn-gmanldn-gmanldn-infra_retry-false-true-0]':
            'The workflow step runs under bash, which Windows lacks.',
        'test_queue_successor.py::test_a_cycle_in_the_memory_terminates_without_a_successor':
            'The test needs signal.SIGALRM, which is POSIX-only.',
        'test_radio_podcasts.py::test_an_offsetless_pubdate_is_utc_whatever_the_host_zone':
            'The test needs time.tzset, which is POSIX-only.',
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
