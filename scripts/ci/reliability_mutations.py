"""Prove critical regression tests kill deliberately broken safety checks.

Run python scripts/ci/reliability_mutations.py from a Git checkout with the
test dependencies installed. Only a disposable detached worktree is mutated.
This is a bounded diagnostic, not a substitute for exact-SHA qualification.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

import process_budget
import pytest_permit


@dataclass(frozen=True)
class Mutation:
    name: str
    path: str
    before: str
    after: str
    test: str


MUTATIONS = (
    Mutation("audio-headless-stale-config", "src/cast_receiver_port.py",
             "cfg = {**self._cfg, **live}",
             "cfg = dict(self._cfg)",
             "tests/test_cast_receiver_port_switch.py::test_live_room_audio_settings_reach_each_new_headless_encoder"),
    Mutation("audio-compressor-preset-ignored", "src/settings.py",
             "            return dialogue_compressor.settings_for(self.compressor_preset)",
             "            return None",
             "tests/test_audio_compressor_routing.py::test_catalogued_compressor_presets_select_real_dsp_and_keep_legacy_default"),
    Mutation("audio-source-change-keeps-stale-meter", "src/live_levels.py",
             "        self.meter.reset()  # a prior source/chain/track must never appear live\n",
             "",
             "tests/test_live_levels.py::test_dynamics_and_output_never_survive_source_or_chain_change"),
    Mutation("audio-peak-hold-refreshes-clip-latch", "src/live_levels.py",
             "if max(peak_l, peak_r) >= CLIP_DB:",
             "if max(self._peak_l, self._peak_r) >= CLIP_DB:",
             "tests/test_live_levels.py::test_held_peak_does_not_refresh_clip_latch_on_quiet_windows"),
    Mutation("audio-net-gain-reversed", "src/live_levels.py",
             "round(out_rms - in_rms, 1)",
             "round(in_rms - out_rms, 1)",
             "tests/test_live_levels.py::test_dynamics_are_aligned_measured_fields_not_invented_compressor_reduction"),
    Mutation("audio-limiter-not-last", "src/audio_chain.py",
             "return chain + [LIMITER] if chain and limiter else chain",
             "return [LIMITER] + chain if chain and limiter else chain",
             "tests/test_audio_chain.py::test_every_stage_appears_in_the_documented_order_with_the_limiter_last"),
    Mutation("audio-neutral-chain-emits-limiter", "src/audio_chain.py",
             "return chain + [LIMITER] if chain and limiter else chain",
             "return chain + [LIMITER] if limiter else chain",
             "tests/test_audio_chain.py::test_neutral_settings_emit_no_filter_at_all"),
    Mutation("rendition-cleanup-no-retry", "src/portal_local_rendition_cache.py",
             "for delay in (.025, .05, .1, .2, .4, .8, None):",
             "for delay in (None,):",
             "tests/test_rendition_cleanup.py::test_cancelled_output_cleanup_is_bounded_and_does_not_hold_cache_lock"),
    Mutation("rendition-cleanup-holds-mutex", "src/portal_local_rendition_cache.py",
             "                    _discard_unpublished(path.parent)",
             "                    with self._lock:\n                        _discard_unpublished(path.parent)",
             "tests/test_rendition_cleanup.py::test_cancelled_output_cleanup_is_bounded_and_does_not_hold_cache_lock"),
    Mutation("rendition-cleanup-releases-pending", "src/portal_local_rendition_cache.py",
             "                if not published and path is not None and path.parent.parent == self._root:",
             "                self._pending = None\n                if not published and path is not None and path.parent.parent == self._root:",
             "tests/test_rendition_cleanup.py::test_cancelled_output_cleanup_is_bounded_and_does_not_hold_cache_lock"),
    Mutation("rendition-cleanup-hides-failure", "src/portal_local_rendition_cache.py",
             '    error_log.log_throttled("local-rendition-cleanup",\n                            error_log.site_tag("rendition_cleanup") + "Unpublished local rendition cleanup failed",\n                            code="runtime.background_job_failed")',
             "    return",
             "tests/test_rendition_cleanup.py::test_cancelled_output_cleanup_is_bounded_and_does_not_hold_cache_lock"),
    Mutation("queue-stale-revision", "src/room_store.py",
             "if (key in self._seen or key in self._durable_seen\n                or (expected_revision is not None and expected_revision != self.revision)):",
             "if (key in self._seen or key in self._durable_seen):",
             "tests/test_room_store.py::test_headless_bulk_queue_edits_preserve_order_and_revision_fence"),
    Mutation("mesh-stale-generation", "src/mesh_acquisition_assignment.py",
             "if assignment is not None and assignment != (job.node, job.generation):",
             "if False:",
             "tests/test_mesh_acquisition_transfer.py::test_superseded_transfer_cannot_enqueue_or_revoke_new_worker"),
    Mutation("metadata-sidecar-forgets-fields", "src/media_index.py",
             "merged = _supplement_facts(self._read_sidecar(key), clean)",
             "merged = clean",
             "tests/test_media_probe_facts.py::test_content_evidence_accumulates_across_partial_and_finite_probes"),
    Mutation("metadata-summary-hides-sidecar", "src/media_index.py",
             "return _supplement_facts(summary.facts, sidecar) if summary is not None else sidecar",
             "return summary.facts if summary is not None else sidecar",
             "tests/test_media_probe_facts.py::test_content_evidence_accumulates_across_partial_and_finite_probes"),
    Mutation("metadata-weaker-field-wins", "src/media_probe_facts.py",
             "result = {**supplementary, **preferred}",
             "result = {**preferred, **supplementary}",
             "tests/test_media_probe_facts.py::test_content_evidence_accumulates_across_partial_and_finite_probes"),
    Mutation("metadata-track-type-ignored", "src/media_probe_facts.py",
             "other is not None and row[\"codec_type\"] == other[\"codec_type\"]",
             "other is not None",
             "tests/test_media_probe_facts.py::test_track_merge_requires_unambiguous_compatible_absolute_index"),
    Mutation("metadata-track-codec-ignored", "src/media_probe_facts.py",
             "or row[\"codec_name\"] == other[\"codec_name\"]",
             "or True",
             "tests/test_media_probe_facts.py::test_track_merge_requires_unambiguous_compatible_absolute_index"),
    Mutation("metadata-local-partial-is-terminal", "src/local_probe_harvest.py",
             "if ((summary is None or finite)\n                            and media_probe_facts.merge(known, facts) == known):",
             "if media_probe_facts.merge(known, facts) == known:",
             "tests/test_local_probe_harvest.py::test_partial_probe_can_upgrade_to_finite_timeline_without_rehashing_duplicates"),
    Mutation("metadata-rich-observation-ignored", "src/local_probe_harvest.py",
             "and media_probe_facts.merge(known, facts) == known):",
             "and True):",
             "tests/test_local_probe_harvest.py::test_richer_probe_updates_recognised_media_without_rehash"),
    Mutation("metadata-rehash-unchanged-content", "src/local_probe_harvest.py",
             "key = recent[0] if recent is not None else self.key_of(path)",
             "key = self.key_of(path)",
             "tests/test_local_probe_harvest.py::test_richer_probe_updates_recognised_media_without_rehash"),
    Mutation("metadata-novel-finite-overwrites-timeline", "src/local_probe_harvest.py",
             "if summary is not None and previous is None:",
             "if summary is not None:",
             "tests/test_local_probe_harvest.py::test_novel_finite_probe_preserves_established_timeline"),
    Mutation("metadata-local-prehash-identity-ignored", "src/local_probe_harvest.py",
             "if file_identity(path) != identity:\n                    return",
             "if False:\n                    return",
             "tests/test_local_probe_harvest.py::test_replaced_file_does_not_inherit_probe"),
    Mutation("metadata-local-posthash-identity-ignored", "src/local_probe_harvest.py",
             "if key is None or file_identity(path) != identity:",
             "if key is None:",
             "tests/test_local_probe_harvest.py::test_file_replaced_during_hash_cannot_inherit_probe"),
    Mutation("metadata-expired-harvest-reservation", "src/external_media_harvest.py",
             "done=lambda: self._release(token)",
             "done=lambda: None",
             "tests/test_external_media_harvest.py::test_expired_receiver_harvest_releases_reservation_and_preserves_pending"),
    Mutation("metadata-stale-harvest-completion", "src/external_media_harvest.py",
             "if self._active is token:",
             "if True:",
             "tests/test_external_media_harvest.py::test_expired_receiver_harvest_releases_reservation_and_preserves_pending"),
    Mutation("metadata-known-sample-strands-backlog", "src/external_media_harvest.py",
             "                self._recent.move_to_end(record)\n            else:",
             "                self._recent.move_to_end(record)\n                return\n            else:",
             "tests/test_external_media_harvest.py::test_known_receiver_sample_retries_unsaved_backlog_without_duplicate_write"),
    Mutation("metadata-provider-alias-conflict-overwritten", "src/external_metadata_cache.py",
             "if existing and existing[0] != identity_id:",
             "if False:",
             "tests/test_external_metadata_cache.py::test_conflicting_provider_id_cannot_own_an_existing_exact_alias"),
    Mutation("metadata-stale-v1-overwrites-v2", "src/external_metadata_cache.py",
             "WHERE external_metadata_v2.metadata_revision<excluded.metadata_revision",
             "WHERE 1=1 OR external_metadata_v2.metadata_revision<excluded.metadata_revision",
             "tests/test_external_metadata_cache.py::test_stale_v1_write_cannot_replace_v2_identity"),
    Mutation("metadata-legacy-alias-ignores-title", "src/external_metadata_cache.py",
             'if (merge.search_text(record.get("title")) != merge.search_text(name)\n                    or record.get("year") != first):',
             'if record.get("year") != first:',
             "tests/test_external_metadata_cache.py::test_legacy_promotion_requires_query_title_and_year"),
    Mutation("metadata-receiver-app-session-ignored", "src/headless_external.py",
             "            or current.get(\"receiver_session_id\") != previous.get(\"receiver_session_id\")\n",
             "",
             "tests/test_headless_external.py::test_sparse_metadata_stays_with_receiver_application_session"),
    Mutation("metadata-lookup-app-session-ignored", "src/external_duration_observation.py",
             "bool(title_enabled), finite_hint, app_session)",
             "bool(title_enabled), finite_hint, None)",
             "tests/test_external_duration_observation.py::test_receiver_application_session_fences_queued_duration_result"),
    Mutation("metadata-remake-without-duration-ignored", "src/media_knowledge.py",
             "                        if bare and key != bare:\n                            releases.add(key)\n                        seconds = facts.get(\"duration\")",
             "                        seconds = facts.get(\"duration\")",
             "tests/test_media_knowledge.py::test_metadata_only_remake_blocks_bare_title_runtime_until_evidence_expires"),
    Mutation("metadata-same-runtime-remake", "src/media_knowledge.py",
             "if len(releases) > 1 or len(candidates) > 1:",
             "if len(candidates) > 1:",
             "tests/test_media_knowledge.py::test_bare_title_success_is_persisted_and_remakes_rejected"),
    Mutation("artwork-conflicting-poster", "src/portal_catalogue_art.py",
             "if len(urls) > 1 or cancelled():",
             "if cancelled():",
             "tests/test_portal_catalogue_art.py::test_almost_famous_bare_title_art_and_runtime_use_unique_release"),
    Mutation("runway-ignore-cold-evidence", "src/stream_runway.py",
             "if warm is not True or any(", "if any(",
             "tests/test_stream_runway.py::test_unproven_evidence_is_unknown"),
    Mutation("runway-faster-leg", "src/stream_runway.py",
             "min(source_bps, target_bps)", "max(source_bps, target_bps)",
             "tests/test_stream_runway.py::test_measured_bottleneck"),
    Mutation("runway-round-down", "src/stream_runway.py",
             "(size_bytes * shortfall + bitrate_bps - 1)", "(size_bytes * shortfall)",
             "tests/test_stream_runway.py::test_round_up_without_float_loss"),
    Mutation("update-unknown-local-idle", "src/update_admission.py",
             "busy() is False", "not busy()",
             "tests/test_update_admission.py::test_only_explicit_false_allows_idle_reservation"),
    Mutation("update-unknown-peer-idle", "src/update_admission.py",
             "probe() is False", "not probe()",
             "tests/test_update_admission.py::test_only_explicit_false_allows_idle_reservation"),
    Mutation("mesh-idle-overpoll", "src/mesh_acquisition_activity.py",
             "row.due = now + (REPEAT_SECONDS if row.rows else IDLE_REPEAT_SECONDS)",
             "row.due = now + REPEAT_SECONDS",
             "tests/test_mesh_acquisition_activity.py::test_confirmed_idle_peers_halve_status_rpc_traffic"),
    Mutation("mesh-digest-rehash", "src/mesh_state.py",
             "if cached is None or cached[0] != self.version:",
             "if True:",
             "tests/test_mesh_state.py::test_digest_hash_cost_is_once_per_unchanged_state"),
    Mutation("mesh-digest-stale", "src/mesh_state.py",
             "if cached is None or cached[0] != self.version:",
             "if cached is None:",
             "tests/test_mesh_state.py::test_digest_hash_cache_tracks_authoritative_state_mutations"),
    Mutation("developer-enrollment-root-identity", "scripts/publish_telemetry.py",
             "return install_store.database_path(root)",
             "return install_store.database_path(root.parent)",
             "tests/test_publish_telemetry.py::test_enrollment_is_not_inherited_by_a_different_root_or_account"),
    Mutation("developer-enrollment-marker-required", "src/developer_command_telemetry.py",
             "return not marker.is_symlink() and marker.is_file()",
             "return not marker.is_symlink()",
             "tests/test_publish_telemetry.py::test_enrollment_survives_clean_reinstall_and_managed_generations"),
    Mutation("screen-odd-dimensions", "src/portal_media.py",
             "BROWSER_VIDEO_SCALE = \"scale='max(2,trunc(min(1280,iw)/2)*2)':'max(2,round(ih*ow/iw/2)*2)'\"",
             "BROWSER_VIDEO_SCALE = \"scale='min(1280,iw)':-2\"",
             "tests/test_screen_transcode_output.py::test_fragmented_mp4_decodes_odd_and_even_sources"),
    Mutation("screen-width-cap", "src/portal_media.py",
             "BROWSER_VIDEO_SCALE = \"scale='max(2,trunc(min(1280,iw)/2)*2)':'max(2,round(ih*ow/iw/2)*2)'\"",
             "BROWSER_VIDEO_SCALE = \"scale='max(2,trunc(iw/2)*2)':'max(2,round(ih*ow/iw/2)*2)'\"",
             "tests/test_screen_transcode_output.py::test_fragmented_mp4_decodes_odd_and_even_sources"),
    Mutation("update-active-transfer-ignored", "src/update_admission.py",
             "if self._reserved or self._active:",
             "if self._reserved:",
             "tests/test_update_admission_concurrency.py::test_one_completed_transfer_does_not_hide_another_active_transfer"),
    Mutation("update-competing-reservation", "src/update_admission.py",
             "if self._reserved or self._active:",
             "if self._active:",
             "tests/test_update_admission_concurrency.py::test_pending_probe_fences_work_and_competing_reservations"),
    Mutation("update-admit-during-reservation", "src/update_admission.py",
             "admitted = not self._reserved",
             "admitted = True",
             "tests/test_update_admission_concurrency.py::test_pending_probe_fences_work_and_competing_reservations"),
    Mutation("update-refusal-strands-fence", "src/update_admission.py",
             "if not admitted:\n                self.release()",
             "if False:\n                self.release()",
             "tests/test_update_admission_concurrency.py::test_pending_probe_fences_work_and_competing_reservations"),
    Mutation("update-clear-all-active-transfers", "src/update_admission.py",
             "self._active -= 1",
             "self._active = 0",
             "tests/test_update_admission_concurrency.py::test_one_completed_transfer_does_not_hide_another_active_transfer"),
    Mutation("update-leak-active-after-exception", "src/update_admission.py",
             "self._active -= 1",
             "self._active += 0",
             "tests/test_update_admission_concurrency.py::test_raising_transfer_releases_active_admission"),
    Mutation("update-any-peer-idle", "src/update_admission.py",
             "all(probe() is False for probe in probes if probe is not None)",
             "any(probe() is False for probe in probes if probe is not None)",
             "tests/test_update_admission_concurrency.py::test_all_live_probes_must_agree_and_retired_probe_is_not_retained"),
    Mutation("update-retain-retired-peer", "src/update_admission.py",
             "self._probes.append(weakref.WeakMethod(probe))",
             "self._probes.append(lambda: probe)",
             "tests/test_update_admission_concurrency.py::test_all_live_probes_must_agree_and_retired_probe_is_not_retained"),
    Mutation("mesh-route-ignore-lease", "src/mesh_cast_planner.py",
             "if not cap.lease_approved:",
             "if False:",
             "tests/test_mesh_route_contract.py::test_ineligible_sticky_route_fails_over_or_refuses"),
    Mutation("mesh-route-ignore-source", "src/mesh_cast_planner.py",
             "if not cap.can_reach_source:",
             "if False:",
             "tests/test_mesh_route_contract.py::test_ineligible_sticky_route_fails_over_or_refuses"),
    Mutation("mesh-route-ignore-capacity", "src/mesh_cast_planner.py",
             "if cap.spare_streams == 0:",
             "if False:",
             "tests/test_mesh_route_contract.py::test_ineligible_sticky_route_fails_over_or_refuses"),
    Mutation("mesh-route-ignore-age", "src/mesh_cast_planner.py",
             "if cap is None or cap.observed_age_ms > MAX_AGE_MS:",
             "if cap is None:",
             "tests/test_mesh_route_contract.py::test_ineligible_sticky_route_fails_over_or_refuses"),
    Mutation("mesh-route-reject-fresh-boundary", "src/mesh_cast_planner.py",
             "cap.observed_age_ms > MAX_AGE_MS",
             "cap.observed_age_ms >= MAX_AGE_MS",
             "tests/test_mesh_route_contract.py::test_independent_freshness_boundaries_and_preflight"),
    Mutation("mesh-route-bypass-preflight", "src/mesh_cast_planner.py",
             "requires_preflight: bool = True",
             "requires_preflight: bool = False",
             "tests/test_mesh_route_contract.py::test_independent_freshness_boundaries_and_preflight"),
    Mutation("mesh-route-retain-ineligible", "src/mesh_cast_planner.py",
             "if any(item[4] == current for item in eligible):",
             "if True:",
             "tests/test_mesh_route_contract.py::test_ineligible_sticky_route_fails_over_or_refuses"),
    Mutation("mesh-route-unmeasured-transcode", "src/mesh_cast_planner.py",
             "if req.codec in cap.codecs_transcode and (local or cap.link_measured):",
             "if req.codec in cap.codecs_transcode:",
             "tests/test_mesh_route_contract.py::test_remote_processing_requires_measured_link_but_local_does_not"),
    Mutation("mesh-route-unmeasured-live", "src/mesh_cast_planner.py",
             "and (local or cap.link_measured) else None)",
             "else None)",
             "tests/test_mesh_route_contract.py::test_remote_processing_requires_measured_link_but_local_does_not"),
    Mutation("mesh-route-latency-before-cost", "src/mesh_cast_planner.py",
             "key=lambda item: item[:4]",
             "key=lambda item: (item[2], item[0], item[1], item[3])",
             "tests/test_mesh_route_contract.py::test_route_preference_is_cost_then_latency_then_id_with_stickiness"),
    Mutation("mesh-route-reversed-tie", "src/mesh_cast_planner.py",
             "key=lambda item: item[:4]",
             "key=lambda item: (item[0], item[1], item[2], -ord(item[3][0]))",
             "tests/test_mesh_route_contract.py::test_route_preference_is_cost_then_latency_then_id_with_stickiness"),
    Mutation("cast-cleanup-sends-remote-stop", "src/cast_receiver_port.py",
             "session.stop(self._device, send_stop=send_stop)",
             "session.stop(self._device, send_stop=True)",
             "tests/test_cast_receiver_port_switch.py::test_failed_initial_start_retires_candidate_without_remote_stop"),
    Mutation("upload-receipt-no-path", "src/portal_upload_activity.py",
             "path is None or upload.cancelled or not upload.cast_submitted",
             "upload.cancelled or not upload.cast_submitted",
             "tests/test_upload_receipt_contract.py::test_receipt_requires_each_fact_and_exact_identity"),
    Mutation("upload-receipt-cancelled", "src/portal_upload_activity.py",
             "path is None or upload.cancelled or not upload.cast_submitted",
             "path is None or not upload.cast_submitted",
             "tests/test_upload_receipt_contract.py::test_receipt_requires_each_fact_and_exact_identity"),
    Mutation("upload-receipt-unaccepted", "src/portal_upload_activity.py",
             "path is None or upload.cancelled or not upload.cast_submitted",
             "path is None or upload.cancelled",
             "tests/test_upload_receipt_contract.py::test_receipt_requires_each_fact_and_exact_identity"),
    Mutation("upload-receipt-unsaved", "src/portal_upload_activity.py",
             "or not upload.receipt_saved or not upload.media_catalogued",
             "or not upload.media_catalogued",
             "tests/test_upload_receipt_contract.py::test_receipt_requires_each_fact_and_exact_identity"),
    Mutation("upload-receipt-uncatalogued", "src/portal_upload_activity.py",
             "or not upload.receipt_saved or not upload.media_catalogued",
             "or not upload.receipt_saved",
             "tests/test_upload_receipt_contract.py::test_receipt_requires_each_fact_and_exact_identity"),
    Mutation("upload-receipt-unsynced", "src/portal_upload_activity.py",
             "or not upload.directory_synced or upload.committed != upload.size\n",
             "or upload.committed != upload.size\n",
             "tests/test_upload_receipt_contract.py::test_receipt_requires_each_fact_and_exact_identity"),
    Mutation("upload-receipt-incomplete", "src/portal_upload_activity.py",
             "or not upload.directory_synced or upload.committed != upload.size\n",
             "or not upload.directory_synced\n",
             "tests/test_upload_receipt_contract.py::test_receipt_requires_each_fact_and_exact_identity"),
    Mutation("upload-receipt-wrong-identity", "src/portal_upload_activity.py",
             "if queue_id in queue_ids:",
             "if True:",
             "tests/test_upload_receipt_contract.py::test_receipt_requires_each_fact_and_exact_identity"),
    Mutation("upload-completion-uncommitted", "src/portal_upload_activity.py",
             "received == durable == upload.size",
             "received == upload.size",
             "tests/test_upload_receipt_contract.py::test_storage_completion_requires_every_durable_fact"),
    Mutation("upload-completion-no-path", "src/portal_upload_activity.py",
             "and upload.complete_path is not None and upload.media_catalogued",
             "and upload.media_catalogued",
             "tests/test_upload_receipt_contract.py::test_storage_completion_requires_every_durable_fact"),
    Mutation("upload-completion-uncatalogued", "src/portal_upload_activity.py",
             "and upload.complete_path is not None and upload.media_catalogued",
             "and upload.complete_path is not None",
             "tests/test_upload_receipt_contract.py::test_storage_completion_requires_every_durable_fact"),
    Mutation("upload-completion-unsynced", "src/portal_upload_activity.py",
             "and upload.directory_synced\n                and",
             "and",
             "tests/test_upload_receipt_contract.py::test_storage_completion_requires_every_durable_fact"),
    Mutation("upload-completion-unsaved", "src/portal_upload_activity.py",
             "and (not upload.storage_only or upload.receipt_saved)",
             "and True",
             "tests/test_upload_receipt_contract.py::test_storage_completion_requires_every_durable_fact"),
    Mutation("upload-summary-overclaim-offset", "src/portal_upload_activity.py",
             "committed = min(received, durable)",
             "committed = durable",
             "tests/test_upload_receipt_contract.py::test_summary_never_reports_more_durable_bytes_than_received"),
    Mutation("upload-room-expire-pending-receipt", "src/portal_upload_activity.py",
             "and not receipt_pending and not upload.dispatch_pending:",
             "and not upload.dispatch_pending:",
             "tests/test_upload_receipt_contract.py::test_pending_receipt_outlives_ttl_without_leaking_private_identity"),
    Mutation("upload-room-expose-private-id", "src/portal_upload_activity.py",
             "return hashlib.sha256((\"room-transfer:\" + upload_id).encode()).hexdigest()[:24]",
             "return upload_id",
             "tests/test_upload_receipt_contract.py::test_pending_receipt_outlives_ttl_without_leaking_private_identity"),
    Mutation("upload-room-expose-storage-only", "src/portal_upload_activity.py",
             "if upload.cancelled or upload.storage_only or (upload.cast_submitted and upload.receipt_saved):",
             "if upload.cancelled or (upload.cast_submitted and upload.receipt_saved):",
             "tests/test_upload_receipt_contract.py::test_pending_receipt_outlives_ttl_without_leaking_private_identity"),
    Mutation("upload-room-premature-acceptance-unsynced", "src/portal_upload_activity.py",
             "and upload.complete_path is not None and upload.directory_synced\n                       and upload.media_catalogued)",
             "and upload.complete_path is not None\n                       and upload.media_catalogued)",
             "tests/test_upload_receipt_contract.py::test_room_row_not_awaiting_acceptance_before_durable_facts"),
    Mutation("upload-room-premature-acceptance-uncatalogued", "src/portal_upload_activity.py",
             "and upload.complete_path is not None and upload.directory_synced\n                       and upload.media_catalogued)",
             "and upload.complete_path is not None and upload.directory_synced)",
             "tests/test_upload_receipt_contract.py::test_room_row_not_awaiting_acceptance_before_durable_facts"),
    Mutation("upload-room-overclaim-offset", "src/portal_upload_activity.py",
             "\"committed\": min(received, upload.committed),",
             "\"committed\": upload.committed,",
             "tests/test_upload_receipt_contract.py::test_pending_receipt_outlives_ttl_without_leaking_private_identity"),
    Mutation("mesh-progress-trust-contradictory-total", "src/mesh_acquisition_assignment.py",
             "job.total = total if total >= job.received else 0", "job.total = total",
             "tests/test_mesh_progress_contract.py::test_late_report_cannot_contradict_accepted_bytes"),
    Mutation("mesh-progress-reject-exact-total", "src/mesh_acquisition_assignment.py",
             "total >= job.received", "total > job.received",
             "tests/test_mesh_progress_contract.py::test_late_report_cannot_contradict_accepted_bytes"),
    Mutation("mesh-progress-regress-received", "src/mesh_acquisition_assignment.py",
             "job.received = max(job.received, received)", "job.received = received",
             "tests/test_mesh_progress_contract.py::test_late_report_cannot_contradict_accepted_bytes"),
    Mutation("mesh-progress-fabricate-total", "src/mesh_acquisition_assignment.py",
             "job.total = total if total >= job.received else 0", "job.total = max(total, job.received)",
             "tests/test_mesh_progress_contract.py::test_late_report_cannot_contradict_accepted_bytes"),
)


def select_mutations(names):
    """Explicit names only; default to the entire curated catalogue."""
    catalogue = {mutation.name: mutation for mutation in MUTATIONS}
    if len(catalogue) != len(MUTATIONS):
        raise ValueError("duplicate mutation name in catalogue")
    if not names:
        return MUTATIONS
    if len(set(names)) != len(names) or any(name not in catalogue for name in names):
        raise ValueError("unknown or duplicate mutation selection")
    return tuple(catalogue[name] for name in names)


def mutated(source: str, mutation: Mutation) -> str:
    if mutation.before == mutation.after or source.count(mutation.before) != 1:
        raise ValueError(f"{mutation.name}: mutation anchor absent, ambiguous or unchanged")
    result = source.replace(mutation.before, mutation.after, 1)
    compile(result, mutation.path, "exec")
    return result


def evidence(report: Path, selector: str | None = None) -> dict[tuple[str, str], str]:
    """Only complete, distinct test cases count. A broken test is not a kill."""
    root = ET.parse(report).getroot()
    cases = {}
    if selector is not None:
        path, separator, function = selector.partition("::")
        if not separator or not function.isidentifier() or not path.startswith("tests/"):
            raise ValueError("expected a specific test function selector")
        module = Path(path).with_suffix("")
        classes = {".".join(module.parts), module.name}
    for case in root.iter("testcase"):
        key = (case.attrib["classname"], case.attrib["name"])
        if selector is not None and (key[0] not in classes or not (
                key[1] == function or key[1].startswith(function + "[") and key[1].endswith("]"))):
            raise ValueError("report contains an unselected test case")
        if key in cases:
            raise ValueError("duplicate case")
        outcomes = [child for child in case if child.tag in {"failure", "error", "skipped"}]
        if not outcomes:
            cases[key] = "passed"
        elif len(outcomes) == 1 and outcomes[0].tag == "failure":
            message = outcomes[0].get("message", "")
            cases[key] = ("assertion" if message.startswith(("assert ", "AssertionError", "Failed: DID NOT RAISE"))
                          else "invalid")
        else:
            cases[key] = "invalid"
    if not cases:
        raise ValueError("no executed cases")
    return cases


def verdict(baseline_code, baseline, mutant_code, mutant):
    if (baseline_code != 0 or not baseline or set(baseline.values()) != {"passed"}
            or set(baseline) != set(mutant) or "invalid" in mutant.values()):
        return "invalid"
    if mutant_code == 1 and "assertion" in mutant.values() and set(mutant.values()) <= {"passed", "assertion"}:
        return "killed"
    if mutant_code == 0 and set(mutant.values()) == {"passed"}:
        return "survived"
    return "invalid"


@contextmanager
def _host_permit(tree, test):
    """Queue for the host test permit here, so queueing never spends a case's run timeout."""
    if pytest_permit.skip_reason() is not None:
        yield {}
        return
    slots = process_budget.default_slots()
    weight = 1 + (pytest_permit.daemon_extra() if pytest_permit.daemon_files([test], tree) else 0)
    with process_budget.acquire(slots, pytest_permit.wait_seconds(), weight=min(weight, slots)):
        yield {pytest_permit.HELD: "1"}


def _pytest(tree, test, report):
    env = os.environ.copy()
    for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONPATH"):
        env.pop(key, None)
    try:
        import pytest
    except ImportError:
        pytest_root = None
    else:
        pytest_root = str(Path(pytest.__file__).resolve().parent.parent)
    python_path = [str(tree / path) for path in ("src", "tests")]
    if pytest_root is not None:
        # Tests isolate HOME, which can hide a user-site pytest from child Python.
        # Pass only the package root for this interpreter, never inherited paths.
        python_path.append(pytest_root)
    env.update(SMOOTHCAST_TEST_CONTEXT="1", PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join(python_path))
    # Avoid inherited xdist/last-failed options and cached bytecode.
    with _host_permit(tree, test) as held:
        proc = subprocess.run(
            [sys.executable, "-m", "scripts.ci.mutation_pytest", "-o", "addopts=", "-q", test,
             "--junitxml", str(report)], cwd=tree, env={**env, **held}, timeout=180, check=False)
    return proc.returncode, evidence(report, test)


def run(root: Path, mutations=MUTATIONS) -> int:
    if not mutations or len({m.name for m in mutations}) != len(mutations):
        raise ValueError("expected nonempty unique mutations")
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    print(f"Mutation source: {sha}", flush=True)
    with tempfile.TemporaryDirectory(prefix="smoothcast-mutation-") as tmp:
        scratch = Path(tmp)
        tree = scratch / "tree"
        subprocess.run(["git", "worktree", "add", "--detach", str(tree), sha],
                       cwd=root, check=True, timeout=120)
        results = {}
        try:
            for mutation in mutations:
                print(f"{mutation.name}: {mutation.test}", flush=True)
                path = tree / mutation.path
                original = None
                try:
                    original = path.read_bytes()
                    source = mutated(original.decode("utf-8"), mutation)
                    baseline_code, baseline = _pytest(tree, mutation.test, scratch / "baseline.xml")
                    if baseline_code != 0 or set(baseline.values()) != {"passed"}:
                        results[mutation.name] = "invalid"
                        continue
                    path.write_bytes(source.encode("utf-8"))
                    mutant_code, mutant = _pytest(tree, mutation.test, scratch / "mutant.xml")
                    results[mutation.name] = verdict(baseline_code, baseline, mutant_code, mutant)
                except (OSError, ValueError, KeyError, ET.ParseError, SyntaxError, subprocess.SubprocessError,
                        process_budget.BudgetWaitExceeded) as exc:
                    print(f"{mutation.name}: invalid evidence: {exc}", flush=True)
                    results[mutation.name] = "invalid"
                finally:
                    if original is not None:
                        path.write_bytes(original)
                    for report in ("baseline.xml", "mutant.xml"):
                        (scratch / report).unlink(missing_ok=True)
            for name, result in results.items():
                print(f"{name}: {result}")
            print(f"Mutation score: {sum(v == 'killed' for v in results.values())}/{len(mutations)}")
            return 0 if len(results) == len(mutations) and all(v == "killed" for v in results.values()) else 1
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(tree)],
                           cwd=root, check=True, timeout=120)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", action="append", help="Exact mutation name; repeat for a subset")
    args = parser.parse_args()
    try:
        selected = select_mutations(args.only)
    except ValueError as exc:
        parser.error(str(exc))
    raise SystemExit(run(Path(__file__).resolve().parents[2], selected))
