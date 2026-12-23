"""Local source choice is independent of the television and remote timeline."""
import json
import shutil
import subprocess

import pytest

import portal_local_preview as local


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
@pytest.mark.parametrize("state,chosen,items,expected", [
    ({"active": False}, None, ["a", "b"], ["a", 0]),
    ({"active": True, "queue_playing_id": "b", "position": 42}, None, ["a", "b"], ["b", 42]),
    ({"active": True, "queue_playing_id": "b", "position": 42, "external_view": True}, None, ["a", "b"], ["a", 0]),
    ({"active": True, "queue_playing_id": "b", "position": 42, "external": True}, None, ["a", "b"], ["a", 0]),
    ({"active": True, "queue_playing_id": "b", "position": 42, "state": "EXTERNAL"}, None, ["a", "b"], ["a", 0]),
    ({"active": True, "queue_playing_id": "b", "position": 42, "preparing": True}, None, ["a", "b"], ["a", 0]),
    ({"active": True, "queue_playing_id": "missing", "position": 42}, None, ["a", "b"], ["a", 0]),
    ({"active": True, "queue_playing_id": "b", "position": 42}, "a", ["a", "b"], ["a", 0]),
    ({"active": True, "queue_playing_id": "b", "position": 42}, "b", ["a", "b"], ["b", 0]),
    ({"active": True, "queue_playing_id": "b", "position": 42}, "gone", ["a", "b"], ["b", 42]),
    ({"active": True, "queue_playing_id": "b", "position": 42, "external_view": True}, "b", ["a", "b"], ["b", 0]),
    ({"active": True, "external_view": True}, "b", [], None),
    (None, "b", ["a", "b"], None),
])
def test_local_select_never_inherits_an_unrelated_receiver_source(state, chosen, items, expected):
    start = local.SCRIPT.index("function select(s){")
    end = local.SCRIPT.index("const validGeneration=", start)
    rows = [{"id": item, "title": item, "kind": "video"} for item in items]
    script = (
        f"const playlist={json.dumps(rows)};const chosenLocal={json.dumps(chosen)};\n"
        + local.SCRIPT[start:end]
        + f"const row=select({json.dumps(state)});console.log(JSON.stringify(row?[row.id,row.position]:null));"
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected
