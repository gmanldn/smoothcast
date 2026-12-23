"""A huge integer in an app-written state file is one bad value, not a crash (#6264)."""
import json
import os
import time

import known_nodes
import restart_intent

HUGE = 10 ** 400
GOOD_FP = "a" * 32


def test_known_nodes_keeps_good_rows_when_one_timestamp_is_huge(tmp_path):
    path = tmp_path / "known.json"
    path.write_text(json.dumps({"version": known_nodes.VERSION, "nodes": {
        "bad-node": {"fp": GOOD_FP, "first_seen": HUGE, "name": "bad"},
        "good-node": {"fp": GOOD_FP, "first_seen": 5, "name": "good"}}}))
    known = known_nodes.Known(path)
    assert set(known.nodes) == {"good-node"}
    assert path.exists()


def test_restart_intent_with_a_huge_expiry_is_refused_not_raised(tmp_path):
    path = tmp_path / restart_intent.NAME
    path.write_text(json.dumps({"nonce": "n", "pid": 7, "state": "requested", "expires": HUGE}))
    os.chmod(path, 0o600)
    assert restart_intent.grant(tmp_path, 7, now=time.time()) is False
