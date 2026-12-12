"""Deeply nested stored JSON must be treated as garbage, not crash (#418)."""
import os

import known_nodes
import restart_intent

DEEP = "[" * 200000


def test_known_nodes_quarantines_a_deeply_nested_file(tmp_path):
    path = tmp_path / "known_nodes.json"
    path.write_text(DEEP, encoding="utf-8")
    known = known_nodes.Known(path)
    assert known.nodes == {}
    assert not path.exists() and list(tmp_path.glob("known_nodes.json.bad*"))


def test_known_nodes_deep_nodes_value_is_not_fatal(tmp_path):
    path = tmp_path / "known_nodes.json"
    path.write_text('{"version":1,"nodes":' + DEEP, encoding="utf-8")
    assert known_nodes.Known(path).nodes == {}


def test_restart_intent_deeply_nested_file_is_no_intent(tmp_path):
    path = tmp_path / restart_intent.NAME
    path.write_text(DEEP, encoding="utf-8")
    if os.name == "posix":
        path.chmod(0o600)
    assert restart_intent.pending(tmp_path, os.getpid()) is False
    assert restart_intent.consume(tmp_path) is False
