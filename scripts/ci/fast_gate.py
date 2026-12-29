"""The fast develop merge gate: lint, static code-quality checks, a small early-warning test set.

Everything else (full regression, impact-selected tests, native builds, package
qualification) belongs to promotion CI. The gate is bounded and shares nothing
with a promotion run: its hosted check has its own short deadline and concurrency
group, and nothing here reads reservation or CI_BLOCKED state.
"""
from __future__ import annotations

from typing import Mapping

# Maintained list: add a guard when a drift or deterministic offline regression reddens
# develop after merge, and drop one when it stops being cheap. Tests use source text,
# ASTs, lint baselines, or synthetic inputs only; the whole set runs in seconds.
# agent.py ship runs exactly these. Keep them in name order, one to a line with its reason
# above it: two fixes that each append a guard cannot be applied one without the other.
EARLY_WARNING_TESTS = tuple("tests/" + name for name in (
    # #7813: immutable paired CodeQL security pins and grouped updates.
    "test_actions_sha_pinning.py",
    # #7571: agent guide context limits must fail before integration.
    "test_agent_context.py",
    # #5134: unknown source clocks must never trigger a track-change rewind.
    "test_av_track_choice.py",
    # #7619: deterministic assembled-page branding and placement contract.
    "test_brand_tagline.py",
    "test_broad_except_ratchet.py",
    "test_browser_suite_registry.py",
    "test_complexity_budget.py",
    # #10426: a helper added to the Find page must not break the filter journey unseen.
    "test_find_screen_bugs.py",
    # #7385/#7388: these deterministic guards caught real candidate regressions.
    "test_fixed_sleep_ratchet.py",
    # #10370: keep the GTK deletion manifest in sync with every new GUI-source test.
    "test_gtk_deletion_manifest.py",
    # #10429: an installer edit must not strand an anchor in the GTK packaging plan.
    "test_gtk_packaging_plan.py",
    # #7385/#7388: these deterministic guards caught real candidate regressions.
    "test_guest_copy_plain_words.py",
    # #703: platform encoder ports stay explicit and fake-testable.
    "test_hw_port.py",
    # #10372: catch daemon startup import-budget regressions before broader CI work.
    "test_import_budget.py",
    # #6365/#6368: a SQLite import cycle escaped to develop qualification.
    "test_import_cycles.py",
    "test_installed_artifact_contract.py",
    # #6226: measured output, peak and clip state must follow the current window.
    "test_live_levels.py",
    # #5067: local media handover must preserve the current clock and intent.
    "test_local_soundtrack_switch_5030.py",
    # #7259/#7075: synthetic offline updater validation caught stale memoized ancestry.
    "test_managed_fetch.py",
    # #6365/#6368: a SQLite import cycle escaped to develop qualification.
    "test_module_import_graph.py",
    "test_mypy_gate_paths.py",
    # #701: keep user-state app-directory literals inside paths.py.
    "test_no_hardcoded_paths.py",
    "test_no_raw_replace.py",
    "test_no_silent_swallow.py",
    "test_no_source_text_tests.py",
    "test_openapi_contract.py",
    # #10388: keep authenticated demo-badge markup checks ahead of promotion CI.
    "test_portal_demo_badge.py",
    # #7851: the Projects pane help copy drifted from its static page contract on merge.
    "test_portal_mix_projects_ui.py",
    # #10375: catch page-JavaScript helper-slice regressions before the full portal suite.
    "test_portal_transfer_journey.py",
    # #7558: preserve the immutable changed-test inventory used by PR admission.
    "test_pr_test_retention.py",
    # #10435: a changed media-check seam must not strand the byte-cap stand-in.
    "test_prefetch_loop.py",
    # #10436: reworded Magnet help must still name the addons, not reviewed films alone.
    "test_queue_matrix_links.py",
    "test_raw_threads.py",
    # #10100: a source edit must not silently strand a curated reliability mutation.
    "test_reliability_mutation_anchors.py",
    "test_request_path_file_openers_ratchet.py",
    # A generated HLS URL, not cached receiver state, establishes LOAD ownership.
    "test_ring1_cast_load_identity.py",
    # #8460: compact offline matrix for cast, upload and Find.
    "test_ring1_core_functionality.py",
    # #7781: exact episode artwork survives a failed preferred rendition.
    "test_ring1_episode_art.py",
    # #7598: host identity and same-origin recovery, without a network.
    "test_ring1_host_identity.py",
    # #7440: virtual-clock identity polling and registry retention.
    "test_ring1_identity_contract.py",
    # #7447: synthetic torrent discovery, validation and queue delivery.
    "test_ring1_mock_torrent.py",
    # #7789: typed native-player queue identity and exact completion evidence.
    "test_ring1_native_youtube.py",
    # #7786: owned and mesh video use catalogue artwork ahead of cached stills.
    "test_ring1_owned_art.py",
    # #7550: independent acquisition permissions and real queue control behavior.
    "test_ring1_queue_actions.py",
    # #7795: exact video enrichment, artwork access and compact queue renderer.
    "test_ring1_youtube_queue_metadata.py",
    # #7788: committed link placement and official YouTube recovery.
    "test_ring1_youtube_queue_recovery.py",
    # Held-rule ratchets and the Windows portability lint: static, and each was reached
    # only after merge when it was left out (B023 hit, Windows-only breakage).
    "test_ruff_baselines.py",
    "test_settings_key_literals.py",
    # #9223: a new skipped test must say which platform, tool or hardware it needs.
    "test_skip_ratchet.py",
    # #6365/#6368: a SQLite import cycle escaped to develop qualification.
    "test_sqlite_inventory.py",
    "test_store.py",
    "test_sync_pyproject.py",
    # #5833: pure-AST weak-test ratchet over the test files; new weak tests fail ship.
    "test_weak_test_guard.py",
    # Held-rule ratchets and the Windows portability lint: static, and each was reached
    # only after merge when it was left out (B023 hit, Windows-only breakage).
    "test_windows_portability_lint.py",
))
# A ceiling, not a count: adding a guard leaves this line alone. Raise it only with a measured
# time for the whole set, because every ship runs all of it.
MAX_EARLY_WARNING_TESTS = 60
# #8882: the quick guards any src/ change can break. Ship runs them first, in one
# process: as separate files they queued for test slots and a busy host ran none.
SOURCE_GUARDS = tuple("tests/" + name for name in (
    "test_raw_threads.py", "test_no_raw_replace.py", "test_request_path_file_openers_ratchet.py",
    "test_no_hardcoded_paths.py", "test_windows_portability_lint.py",
    "test_broad_except_ratchet.py", "test_settings_key_literals.py"))
REQUIRED_HOSTED_CHECKS = ("Fresh develop and release identity",)
REQUIRED_CHECK_MAX_MINUTES = 5
_PROMOTION_WORDS = ("qualify", "promot", "reserv", "ci_blocked")


def ship_order(selected: list[str], changed: list[str], guards=EARLY_WARNING_TESTS) -> list[str]:
    """Stable schedule: author-edited tests, Ring1, then other impacted tests.

    Selection, cache validity and evidence are separate concerns. Do not
    drop, add or mark any test passed here, even under a tight budget.
    """
    own, early = set(changed), set(guards)
    return sorted(selected, key=lambda name: 0 if name in own else 1 if name in early else 2)


def gate_problems(workflow: Mapping, job_id: str = "fresh-base") -> list[str]:
    """Why a required-check workflow could be slowed or blocked by promotion. Pure."""
    problems = []
    triggers = workflow.get("on", workflow.get(True)) or {}
    if "workflow_run" in triggers:
        problems.append("required check is triggered by another workflow's run")
    group = str((workflow.get("concurrency") or {}).get("group", "")).lower()
    if any(word in group for word in _PROMOTION_WORDS):
        problems.append(f"shares promotion concurrency group {group!r}")
    job = (workflow.get("jobs") or {}).get(job_id)
    if not isinstance(job, dict):
        return problems + [f"required job {job_id!r} missing"]
    if "needs" in job:
        problems.append("required job waits for other jobs")
    minutes = job.get("timeout-minutes")
    if not isinstance(minutes, int) or minutes > REQUIRED_CHECK_MAX_MINUTES:
        problems.append(f"required job is not bounded to {REQUIRED_CHECK_MAX_MINUTES} minutes")
    if any(word in str(job).lower() for word in ("promote_test", "qualify-test", "ci_blocked")):
        problems.append("required job consults promotion state")
    return problems
