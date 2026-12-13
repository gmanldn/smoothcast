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


def module_harness(tree):
    """Module-level string constants: shared node preludes such as ``DOM = r\"\"\"...\"\"\"``."""
    return "\n".join(n.value.value for n in tree.body
                     if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
                     and isinstance(n.value.value, str))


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


def _node_fed(tree):
    """Functions whose slices can reach a node run.

    A function runs node when it touches ``subprocess``; slices reach node through a function
    that runs it, calls one, or is called by one (``_node`` calling ``_script``). A test that
    only asserts on source text never feeds node, so a helper absent from its slice cannot
    raise a ReferenceError.
    """
    funcs = [f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))]
    calls = {f.name: {n.func.id for n in ast.walk(f)
                      if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)} for f in funcs}
    runners = {f.name for f in funcs
               if any(isinstance(n, ast.Name) and n.id == "subprocess" for n in ast.walk(f))}
    fed, grew = set(runners), True
    while grew:
        callers = {name for name, called in calls.items() if called & fed}
        callees = set().union(*(calls.get(name, set()) for name in fed & runners | callers & fed))
        new = fed | callers | (callees & calls.keys())
        grew, fed = new != fed, new
    return fed


def find_gaps(source, script=SCRIPT, filename="<test>"):
    helpers = page_helpers(script)
    gaps = []
    tree = ast.parse(source)
    fed, shared = _node_fed(tree), module_harness(tree)
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) or func.name not in fed:
            continue
        texts = slices_in(func, script)
        if not texts:
            continue
        for name in missing_helpers(texts, harness_strings(func) + "\n" + shared, helpers):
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
    "test_portal_queue_first.py::test_room_heading_and_rename_controls_follow_host_permission::ago",
    "test_portal_queue_first.py::test_room_heading_and_rename_controls_follow_host_permission::describe",
    "test_portal_queue_first.py::test_room_heading_and_rename_controls_follow_host_permission::initials",
    "test_portal_queue_first.py::test_room_heading_and_rename_controls_follow_host_permission::loadMagnetSettings",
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
    "test_room_name.py::test_live_room_label_updates_join_title_without_rebuilding::ago",
    "test_room_name.py::test_live_room_label_updates_join_title_without_rebuilding::describe",
    "test_room_name.py::test_live_room_label_updates_join_title_without_rebuilding::initials",
    "test_room_name.py::test_live_room_label_updates_join_title_without_rebuilding::loadHostSettings",
    "test_room_name.py::test_live_room_label_updates_join_title_without_rebuilding::loadMagnetSettings",
    "test_portal_stale_tab.py::test_acknowledged_settings_and_cleared_link_do_not_block_rollover::loadHostSettings",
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
    subprocess.run(["node", "-"], input=harness + helpers + post)
'''


def test_guard_flags_a_helper_missing_from_the_slice():
    gaps = find_gaps(FAKE_TEST, FAKE_SCRIPT, "test_fake.py")
    assert gaps == ["test_fake.py::test_x::retryAfterSeconds"]
    assert "retryAfterSeconds()" in explain(gaps[0]) and "test_fake.py" in explain(gaps[0])


def test_guard_follows_slices_through_node_helpers_and_ignores_source_text_checks():
    via_helper = """
def _script():
    return SCRIPT[SCRIPT.index("function waitCopy"):SCRIPT.index("async function post")]

def _node(checks):
    subprocess.run(["node", "-"], input=_script() + checks)
"""
    assert find_gaps(via_helper, FAKE_SCRIPT, "t.py") == ["t.py::_script::retryAfterSeconds"]
    text_only = """
def test_copy():
    assert "retryAfterSeconds" in SCRIPT[SCRIPT.index("function waitCopy"):SCRIPT.index("async function post")]
"""
    assert find_gaps(text_only, FAKE_SCRIPT, "t.py") == []


def test_guard_accepts_slice_that_includes_or_stubs_the_helper():
    included = FAKE_TEST.replace('"function waitCopy"', '"function retryAfterSeconds"')
    assert find_gaps(included, FAKE_SCRIPT, "t.py") == []
    stubbed = FAKE_TEST.replace(
        '"function showUpdateNotice(){}"',
        '"function retryAfterSeconds(){}"')
    assert find_gaps(stubbed, FAKE_SCRIPT, "t.py") == []
