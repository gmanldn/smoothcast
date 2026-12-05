"""Drift guard: node tests that slice page JS must include every helper the slice calls.

Many tests build their node input as ``script[script.index("A"):script.index("B")]``.
When the page grows a new top-level helper that such a slice calls, the slice misses
it and the node run dies with a ReferenceError (see retryAfterSeconds in
test_portal_transfer_journey.py). This pure-Python guard scans each test file with
``ast``, evaluates every constant-marker slice of the page script, and asserts that
each top-level page helper called inside the slices is defined by the slices or by
a stub in the same function's string literals (the node harness).

Not covered: slices whose markers are not string constants, ``.split(...)[n]``
slices, and tests that load JS from other files. A call to a helper only reachable
through the slice at runtime (for example via a callback name) is not seen either.
"""
import ast
import re
from pathlib import Path

import pytest

import portal

TESTS = Path(__file__).parent
SCRIPT = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]

_FUNC_DEF = re.compile(r"^(?:async )?function (\w+)", re.M)
_ARROW_DEF = re.compile(
    r"^(?:const|let|var) (\w+)\s*=\s*(?:async\s*)?(?:\(|\w+\s*=>|function)", re.M)


def page_helpers(script):
    """Names of top-level functions the page defines."""
    return set(_FUNC_DEF.findall(script)) | set(_ARROW_DEF.findall(script))


def _is_marker_call(node, method):
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == method and len(node.args) == 1
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str))


def _bound(node, script):
    """Resolve ``script.index("m")`` / ``script.find("m")`` to an offset, else None."""
    if node is None:
        return None
    for method in ("index", "find"):
        if _is_marker_call(node, method):
            try:
                return getattr(script, method)(node.args[0].value)
            except ValueError:  # marker belongs to some other source text
                return False
    return False


def slices_in(func, script):
    """Text of every constant-marker slice of ``script`` inside an AST function."""
    out = []
    for node in ast.walk(func):
        if not (isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice)):
            continue
        lo, hi = _bound(node.slice.lower, script), _bound(node.slice.upper, script)
        if lo is False or hi is False or (lo is None and hi is None):
            continue
        if (lo is not None and lo < 0) or (hi is not None and hi < 0):
            continue
        out.append(script[lo:hi])
    return out


def harness_strings(func):
    return "\n".join(n.value for n in ast.walk(func)
                     if isinstance(n, ast.Constant) and isinstance(n.value, str))


def _defined(name, text):
    return bool(re.search(
        rf"(?:function\*?\s+|class\s+|(?:const|let|var)\s+){name}\b|"
        rf"(?<![\w$.]){name}\s*=(?!=)|[,]\s*{name}\s*=(?!=)|[({{,]\s*{name}\s*[,)]", text))


def missing_helpers(slice_texts, harness, helpers):
    """Page helpers called inside the slices but defined nowhere in slices/harness."""
    combined = "\n".join(slice_texts) + "\n" + harness
    called = set()
    for text in slice_texts:
        called |= set(re.findall(r"(?<![\w$.])(\w+)\s*\(", text))
    return sorted(n for n in called & helpers if not _defined(n, combined))


def find_gaps(source, script=SCRIPT, filename="<test>"):
    helpers = page_helpers(script)
    gaps = []
    for func in ast.walk(ast.parse(source)):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        texts = slices_in(func, script)
        if not texts:
            continue
        for name in missing_helpers(texts, harness_strings(func), helpers):
            gaps.append(f"{filename}::{func.name}::{name}")
    return sorted(set(gaps))


def _slicing_test_files():
    return sorted(p for p in TESTS.glob("test_*.py")
                  if p.name != Path(__file__).name
                  and "subprocess" in (t := p.read_text(encoding="utf-8")) and ".index(" in t)


# Known gaps: helpers a slice calls inside function bodies the test never runs.
# Ratchet: only NEW (file::test::helper) entries fail; do not add to this set,
# add the helper to the slice or declare a stub in the harness instead.
KNOWN_GAPS = {
    "test_find_portal.py::test_find_section_is_labelled_and_announces_results::chooseQueueUpload",
    "test_find_portal.py::test_find_section_is_labelled_and_announces_results::post",
    "test_find_portal.py::test_find_section_is_labelled_and_announces_results::refresh",
    "test_find_portal.py::test_find_section_is_labelled_and_announces_results::reloadForChangedBuild",
    "test_find_portal.py::test_find_section_is_labelled_and_announces_results::updateLinkControls",
    "test_portal.py::test_play_now_timeout_unblocks_controls_and_prioritises_stop::announceQueueMove",
    "test_portal.py::test_play_now_timeout_unblocks_controls_and_prioritises_stop::retryAfterSeconds",
    "test_portal.py::test_play_now_timeout_unblocks_controls_and_prioritises_stop::showUpdateNotice",
    "test_portal.py::test_play_now_timeout_unblocks_controls_and_prioritises_stop::waitCopy",
    "test_portal.py::test_up_next_render_preserves_focus_and_labels_queue_actions::clock",
    "test_portal_host_welcome.py::test_join_copy_survives_room_renders_for_the_owner_only::ago",
    "test_portal_host_welcome.py::test_join_copy_survives_room_renders_for_the_owner_only::describe",
    "test_portal_host_welcome.py::test_join_copy_survives_room_renders_for_the_owner_only::initials",
    "test_portal_host_welcome.py::test_join_copy_survives_room_renders_for_the_owner_only::loadHostSettings",
    "test_portal_host_welcome.py::test_join_copy_survives_room_renders_for_the_owner_only::loadMagnetSettings",
    # test_portal_live_external.py::test_transport_is_optimistic_...: the slice of applyStatus
    # is never executed. The test only asserts substrings of it (and of SCRIPT) in Python, no
    # node run, so the helpers it mentions cannot be "missing" at runtime and a harness would
    # have nothing to stub.
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::acceptRoomSnapshot",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::applyAccentPreset",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::clearLiveSnapshotMarker",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::clock",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::liveView",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::matchingBuild",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::mediaKindLabel",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::monitorText",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::noteRecovery",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::nowPlayingTitle",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::playbackFeedback",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::projectPosition",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::renderExternalCast",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::renderExtraTransport",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::renderLibraryCopies",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::renderLinkJobs",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::renderNetworkActivity",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::renderPeers",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::renderPlaybackToggle",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::renderQueueDestination",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::renderRecoveryStrip",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::renderRoom",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::renderRoomTransfers",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::renderSharedQueue",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::renderStreamHealth",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::showJoinedRoom",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::syncMediaSession",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::syncScrubPreview",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::trackPlayhead",
    "test_portal_live_external.py::test_transport_is_optimistic_and_external_gates_reach_every_entry_point::upNextStart",
    "test_portal_queue_first.py::test_destination_and_link_controls_without_receiver_or_provider::clock",
    "test_portal_queue_first.py::test_destination_and_link_controls_without_receiver_or_provider::monitorText",
    "test_portal_queue_first.py::test_destination_and_link_controls_without_receiver_or_provider::renderGlanceQueue",
    "test_portal_queue_first.py::test_destination_and_link_controls_without_receiver_or_provider::renderQueue",
    "test_portal_queue_first.py::test_room_heading_and_rename_controls_follow_host_permission::ago",
    "test_portal_queue_first.py::test_room_heading_and_rename_controls_follow_host_permission::describe",
    "test_portal_queue_first.py::test_room_heading_and_rename_controls_follow_host_permission::initials",
    "test_portal_queue_first.py::test_room_heading_and_rename_controls_follow_host_permission::loadMagnetSettings",
    "test_portal_room_panel.py::test_room_sits_right_of_queue_on_wide_screens_and_no_extra_poll::ago",
    "test_portal_room_panel.py::test_room_sits_right_of_queue_on_wide_screens_and_no_extra_poll::describe",
    "test_portal_room_panel.py::test_room_sits_right_of_queue_on_wide_screens_and_no_extra_poll::initials",
    "test_portal_room_panel.py::test_room_sits_right_of_queue_on_wide_screens_and_no_extra_poll::makeRoomCard",
    "test_portal_room_panel.py::test_room_sits_right_of_queue_on_wide_screens_and_no_extra_poll::roomHints",
    "test_portal_room_panel.py::test_room_sits_right_of_queue_on_wide_screens_and_no_extra_poll::setText",
    "test_portal_transfer_journey.py::test_browser_range_source_rejects_out_of_bounds_and_expired_session::retryAfterSeconds",
    "test_portal_transfer_journey.py::test_browser_range_source_serves_only_requested_file_bytes::retryAfterSeconds",
    "test_portal_transfer_journey.py::test_real_browser_progress_code_reports_only_acknowledged_bytes::clock",
    "test_portal_transfer_journey.py::test_status_poll_applies_queue_snapshot_during_transport_command::expireSession",
    "test_portal_transfer_journey.py::test_status_poll_applies_queue_snapshot_during_transport_command::rejoinAfterRestart",
    "test_portal_transfer_journey.py::test_status_poll_applies_queue_snapshot_during_transport_command::rejoinName",
    "test_portal_transfer_journey.py::test_status_poll_applies_queue_snapshot_during_transport_command::reloadForChangedBuild",
    "test_portal_transfer_journey.py::test_status_poll_applies_queue_snapshot_during_transport_command::retryAfterSeconds",
    "test_portal_transfer_journey.py::test_status_poll_applies_queue_snapshot_during_transport_command::setRoomLive",
    "test_portal_transfer_journey.py::test_upload_stage_reset_gracefully_handles_minimal_status_dom::clock",
    "test_queue_cancel_transferring.py::_script::fileUnits",
    "test_queue_cancel_transferring.py::_script::meterTransfer",
    "test_queue_cancel_transferring.py::_script::post",
    "test_queue_cancel_transferring.py::_script::refresh",
    "test_queue_cancel_transferring.py::_script::transferLine",
    "test_room_name.py::test_live_room_label_updates_join_title_without_rebuilding::ago",
    "test_room_name.py::test_live_room_label_updates_join_title_without_rebuilding::describe",
    "test_room_name.py::test_live_room_label_updates_join_title_without_rebuilding::initials",
    "test_room_name.py::test_live_room_label_updates_join_title_without_rebuilding::loadHostSettings",
    "test_room_name.py::test_live_room_label_updates_join_title_without_rebuilding::loadMagnetSettings",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::acceptRoomSnapshot",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::announceQueueMove",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::applyAccentPreset",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::expireSession",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::matchingBuild",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::mediaKindLabel",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::nowPlayingTitle",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::paintPlayhead",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::playheadPosition",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::post",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::projectPosition",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::rejoinAfterRestart",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::rejoinName",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::reloadForChangedBuild",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::renderLibraryCopies",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::renderLinkJobs",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::renderPlaybackToggle",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::renderQueue",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::retryAfterSeconds",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::schedulePlayhead",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::scheduleRefresh",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::showJoinedName",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::showJoinedRoom",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::showUpdateNotice",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::stopPlayhead",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::syncRemoteWakeLock",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::trackPlayhead",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::upNextStart",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::updateLinkControls",
    "test_transfer_live_stats.py::test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns::waitCopy",
}


def explain(gap):
    path, test, helper = gap.split("::")
    return (f"{path}::{test}: node slice of the page JS calls {helper}() but neither "
            f"defines nor stubs it; extend the slice or add a stub to the harness")


@pytest.mark.parametrize("path", _slicing_test_files(), ids=lambda p: p.name)
def test_node_slices_include_every_helper_they_call(path):
    gaps = [g for g in find_gaps(path.read_text(encoding="utf-8"), filename=path.name)
            if g not in KNOWN_GAPS]
    assert not gaps, "node slice is missing helper(s):\n" + "\n".join(map(explain, gaps))


# --- the guard itself must fail when a helper goes missing -------------------

FAKE_SCRIPT = (
    "function retryAfterSeconds(h){return 1}\n"
    "function waitCopy(n){return retryAfterSeconds(n)}\n"
    "function showUpdateNotice(){}\n"
    "async function post(p){return waitCopy(p)}\n"
    "let csrf=1;\n"
)
FAKE_TEST = '''
def test_x():
    helpers = SCRIPT[SCRIPT.index("function waitCopy"):SCRIPT.index("async function post")]
    post = SCRIPT[SCRIPT.index("async function post"):SCRIPT.index("let csrf")]
    harness = "function showUpdateNotice(){}"
'''


def test_guard_flags_a_helper_missing_from_the_slice():
    gaps = find_gaps(FAKE_TEST, FAKE_SCRIPT, "test_fake.py")
    assert gaps == ["test_fake.py::test_x::retryAfterSeconds"]
    assert "retryAfterSeconds()" in explain(gaps[0]) and "test_fake.py" in explain(gaps[0])


def test_guard_accepts_slice_that_includes_or_stubs_the_helper():
    included = FAKE_TEST.replace('"function waitCopy"', '"function retryAfterSeconds"')
    assert find_gaps(included, FAKE_SCRIPT, "t.py") == []
    stubbed = FAKE_TEST.replace(
        '"function showUpdateNotice(){}"',
        '"function retryAfterSeconds(){}"')
    assert find_gaps(stubbed, FAKE_SCRIPT, "t.py") == []
