"""Update-button snapshot renderers survive hostile runner/identity values (#3987).

The runner snapshot and the applied-identity record cross a process and file
boundary before reaching the web/desktop update button. Wrong-typed, huge or
non-finite values must degrade to a safe state, never raise into the request
handler. Pure functions: no network, GTK or filesystem beyond a temp dir.
"""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_update_details
import portal_update_install
import portal_update_status
import update_button_state

HOSTILE = [None, 0, -1, 10**400, float("nan"), float("inf"), True, "", "x" * 200_000,
           [], {}, [[]] * 3, {"a": {"b": []}}, ("a",), b"x", "\ud800", "a\x00b", object()]
KEYS = ["state", "message", "tip", "target_version", "candidate_label", "restart_scope",
        "restart_pending", "downloaded", "downloading", "installed", "incoming", "reason",
        "detail", "checked_at", "progress", "version", "commit", "error"]
STATES = ["available", "failed", "blocked", "updating", "restarting", "waiting", "checking", "idle"]


@pytest.mark.parametrize("key", KEYS)
def test_snapshot_renderers_never_raise_on_hostile_values(key):
    for value in HOSTILE:
        for state in STATES:
            snap = {"state": state, key: value}
            if key == "state":
                snap["state"] = value
            view = update_button_state.button_state(snap)
            assert view.state in update_button_state.STATES
            assert isinstance(view.token, str) and len(view.token) <= 160
            assert isinstance(portal_update_status.home_status(snap, can_start=True), dict)
            portal_update_details.details(snap, identity=value, can_start=True)
            portal_update_details.details({"state": state}, identity={key: value}, can_start=False)
            portal_update_status.reconcile_install_status({key: value}, snap)


@pytest.mark.parametrize("cfg", [None, [], "x", 5, {"update_channel": [1]},
                                 {"update_channel": 10**400}, {"check_release_updates": {}},
                                 {"auto_update_installed": "yes", "update_staged": [[]] * 50}])
def test_install_status_tolerates_hostile_config(cfg):
    with tempfile.TemporaryDirectory() as root:
        result = portal_update_install.install_status(cfg, Path(root))
    assert isinstance(result, dict) and "settings" in result
