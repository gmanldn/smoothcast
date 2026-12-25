"""Guest-parity ratchet (#7615): the host-only API surface is an explicit, reviewed list.

Every admitted participant may operate shared room controls; only moderation, credential,
room-policy and machine-administration routes may need ``room:host``. A route that becomes
host-only (or stops being) must be justified here, so guest parity cannot erode silently.
"""
from __future__ import annotations

import sys
from pathlib import Path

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
    ("/api/settings/magnets", "get"): "host tracker policy; split from shared media controls pending (#7615)",
    ("/api/settings/magnets", "post"): "host tracker policy; split from shared media controls pending (#7615)",
    ("/api/settings/tmdb", "get"): "optional TMDB key: write-only credential, only its yes/no state is readable",
    ("/api/settings/tmdb", "post"): "optional TMDB key: write-only credential set by the host",
    ("/api/settings/torznab", "get"): "owner's own indexer setup: machine administration",
    ("/api/settings/torznab", "post"): "write-only indexer credential and its connection test (#9585)",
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
