"""Guest-parity ratchet (#7615): the host-only API surface is an explicit, reviewed list.

Every admitted participant may operate shared room controls; only moderation, credential,
room-policy and machine-administration routes may need ``room:host``. A route that becomes
host-only (or stops being) must be justified here, so guest parity cannot erode silently.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import api_spec

# (path, method): why a guest may not call it.
# POST /api/settings left this list in #9361: guests may write the Audio keys, so the
# route needs room:write and the handler refuses every other key to non-hosts
# (covered by test_settings_host_dispatch and test_portal).
HOST_ONLY = {
    ("/api/export", "get"): "exports the host's private queue, history and preferences files",
    ("/api/import", "post"): "writes host state files",
    ("/api/room/access", "post"): "moderation: kick, sign out, revoke, lock, PIN rotation",
    ("/api/room/rename", "post"): "room policy: rename is a host-session control",
    ("/api/settings", "get"): "machine settings mix shared media controls and administration (#7615 split pending)",
    ("/api/settings/magnets", "get"): "host addons and indexers (addresses and keys) and tracker policy (#7615, #9462, #10479)",
    ("/api/settings/magnets", "post"): "host addons and indexers (addresses and keys) and tracker policy (#7615, #9462, #10479)",
    ("/api/settings/tmdb", "get"): "optional TMDB key: write-only credential, only its yes/no state is readable",
    ("/api/settings/tmdb", "post"): "optional TMDB key: write-only credential set by the host",
    ("/api/settings/servers", "post"): "the home media servers' addresses and sign-ins; guests only list the films",
    ("/api/flows", "get"): "peer addresses of recent media flows",
    ("/api/survey", "post"): "host survey submission for this machine",
}


def test_host_only_routes_are_exactly_the_reviewed_list():
    actual = {key for key, cap in api_spec.ROUTE_CAPABILITIES.items() if cap == "room:host"}
    assert actual == set(HOST_ONLY), (
        "host-only route set changed: add/remove it in HOST_ONLY with a reason "
        f"(new: {sorted(actual - set(HOST_ONLY))}, dropped: {sorted(set(HOST_ONLY) - actual)})")


def test_every_other_route_names_a_shared_capability_or_is_public():
    for key, cap in api_spec.ROUTE_CAPABILITIES.items():
        if key not in HOST_ONLY:
            assert cap is None or not cap.endswith(":host"), key


# Host actions behind POST /api/update. The route itself is shared; each of these refuses a
# guest in its own handler.
HOST_ONLY_ACTIONS = {
    "link_setup": "installs the link worker on this machine",
    "diagnostics": "host paths and logs",
    "diagnostics_preview": "host paths and logs",
    "browse": "names of files on the host",
    "folders": "which host folders the room can see",
    "console": "the host's log",
    "signal": "machine and network readings",
    "threads": "process internals",
    "failures": "the host's error notices",
    "store_notice": "the host's set-aside files",
    "plex_move": "changes what everybody in the house has watched",
}
# Shared: sorts the names the browser sends and reads nothing on the host.
SHARED_ACTIONS = {"playback", "music_order"}
HOST_ONLY_PLAYBACK = {
    "recent_open": "opens a file from the host's history",
    "recents_clear": "clears the host's history",
    "history_clear": "clears the host's history",
    "favourites_clear": "clears the host's favourites",
    "favourite_toggle": "changes the host's favourites",
    "bookmark_clear": "deletes everyone's bookmarks",
    "receiver_pin_toggle": "receiver choice belongs to the host",
    "screenshot": "writes a file on the host",
    "playlist_load": "reads a file on the host; allowing it is an owner choice",
    "playlist_save": "writes a file on the host",
    "benchmark_input": "measures the host",
    "report_link": "names the host's installed version",
}


def _playback_operations() -> set[str]:
    """Every operation the playback route answers, read from its dispatcher."""
    import portal_host_playback as playback
    tree = ast.parse(Path(playback.__file__).read_text(encoding="utf-8"))
    run, = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_run"]
    names = set(playback.OWNER_CALLS)
    for node in ast.walk(run):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "op":
            names |= {leaf.value for leaf in ast.walk(node.comparators[0])
                      if isinstance(leaf, ast.Constant) and isinstance(leaf.value, str)}
    return names


def test_every_playback_operation_is_shared_or_host_only_with_a_reason():
    import portal_host_playback as playback
    assert not playback.GUEST_OPS & set(HOST_ONLY_PLAYBACK)
    assert _playback_operations() == playback.GUEST_OPS | set(HOST_ONLY_PLAYBACK)


@pytest.mark.parametrize("who", ["guest", "host", "signed_out"])
def test_each_playback_operation_as_each_person(who, monkeypatch):
    import portal_host_playback as playback
    from portal_errors import PortalRequestError
    monkeypatch.setattr(playback, "_run", lambda _w, op, _payload: {"ran": op})
    window = SimpleNamespace(_portal=SimpleNamespace(server=SimpleNamespace(
        session_key_is_host=lambda _key: who == "host")))
    allowed = set()
    for op in _playback_operations():
        payload = {"op": op} if who == "signed_out" else {"op": op, "_portal_auth_key": "k"}
        try:
            assert playback.apply(window, payload)["ran"] == op
            allowed.add(op)
        except PortalRequestError as refused:
            assert refused.status == 403, op
    assert allowed == {"guest": playback.GUEST_OPS, "host": _playback_operations(), "signed_out": set()}[who]


def test_every_host_action_is_shared_or_host_only_with_a_reason():
    import portal_host_maintenance as maintenance
    assert set(maintenance.ACTIONS) == set(HOST_ONLY_ACTIONS) | SHARED_ACTIONS


@pytest.mark.parametrize("action", sorted(HOST_ONLY_ACTIONS))
def test_each_host_action_refuses_a_guest_before_doing_anything(action):
    import portal_host_maintenance as maintenance
    errors = []

    def touched(*_args, **_kwargs):
        raise AssertionError(f"a guest reached the owner through {action}")
    handler = SimpleNamespace(
        server=SimpleNamespace(session_key_is_host=lambda _key: False, session_is_host=lambda _token: False,
                               _session_key=lambda _token: "k", dispatch=touched),
        _body_cache={"action": action, "op": "state"}, _cookie_token=lambda: "t",
        _authorized=lambda *a, **k: True, _throttle=lambda *a, **k: False,
        _send=touched, _error=lambda status, *a, **k: errors.append(status))
    getattr(maintenance, maintenance.ACTIONS[action])(handler)
    assert errors == [403], action
