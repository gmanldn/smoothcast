"""A wrongly typed scopes value in the saved trust file costs one peer's scopes, not start-up (#5056)."""
import json

import node_trust


def _trust(tmp_path, peers):
    path = tmp_path / "trust.json"
    path.write_text(json.dumps({"peers": peers}))
    return node_trust.Trust("own", path)


def test_a_non_list_scopes_value_does_not_stop_startup_or_other_peers(tmp_path):
    trust = _trust(tmp_path, {
        "a": {"name": "A", "endpoint": "x", "scopes": 5},
        "b": {"name": "B", "endpoint": "y", "scopes": ["media_read"]},
        "c": {"name": "C", "endpoint": "z", "scopes": "media_read"},
        "d": {"name": "D", "endpoint": "w"}})
    assert set(trust.peers) == {"a", "b", "c", "d"}
    assert trust.peers["a"]["scopes"] == []
    assert trust.peers["b"]["scopes"] == ["media_read"]
    assert trust.peers["c"]["scopes"] == []
