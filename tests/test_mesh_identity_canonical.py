import json
import pytest
import mesh_service as ms

GOOD = "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize("bad", [
    "+" + GOOD[1:], "0x" + GOOD[2:], GOOD[:10] + "_" + GOOD[11:], " " + GOOD[1:],
])
def test_non_canonical_stored_identity_is_regenerated(tmp_path, bad):
    p = tmp_path / "id.json"
    p.write_text(json.dumps({"node_id": bad}))
    got = ms.load_identity(p)
    assert got != bad.lower()
    assert len(got) == 32 and all(c in "0123456789abcdef" for c in got)


def test_upper_case_hex_is_normalised(tmp_path):
    p = tmp_path / "id.json"
    p.write_text(json.dumps({"node_id": GOOD.upper()}))
    assert ms.load_identity(p) == GOOD
