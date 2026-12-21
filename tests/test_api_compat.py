"""#8240: base-to-head semantic OpenAPI diff with negative controls."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import api_compat

BASE = {"paths": {"/api/room/access": {"post": {
    "security": [{"session": []}],
    "requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Req"}}}},
    "responses": {"200": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Res"}}}}}}}},
    "components": {"schemas": {
        "Req": {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}, "mode": {"enum": ["a", "b"]}}},
        "Res": {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}, "queue_revision": {"type": "integer"}}}}}}


def head(mutate):
    doc = copy.deepcopy(BASE)
    mutate(doc["components"]["schemas"], doc["paths"]["/api/room/access"]["post"])
    return doc


def kinds(doc):
    return {k for _, k, _ in api_compat.compare(BASE, doc)}


def test_identical_documents_are_compatible():
    assert api_compat.compare(BASE, copy.deepcopy(BASE)) == []


def test_additive_optional_field_and_path_are_accepted():
    def add(s, op):
        s["Res"]["properties"]["extra"] = {"type": "string"}
        s["Req"]["properties"]["opt"] = {"type": "string"}
    doc = head(add)
    doc["paths"]["/api/new"] = {"get": {}}
    found = api_compat.compare(BASE, doc)
    assert found and not api_compat.breaking(found)


@pytest.mark.parametrize("mutate,kind", [
    (lambda s, o: s["Req"]["required"].append("mode"), "field-now-required"),
    (lambda s, o: s["Req"]["properties"].__setitem__("new", {}) or s["Req"]["required"].append("new"), "required-field-added"),
    (lambda s, o: s["Res"]["properties"].pop("queue_revision"), "field-removed"),
    (lambda s, o: s["Res"]["properties"]["queue_revision"].update(type="string"), "type-changed"),
    (lambda s, o: s["Req"]["properties"]["mode"].update(enum=["a"]), "enum-narrowed"),
    (lambda s, o: s["Res"].update(required=[]), "guaranteed-field-now-optional"),
    (lambda s, o: o.update(security=[]), "security-changed"),
    (lambda s, o: o["responses"].pop("200"), "response-removed"),
])
def test_breaking_changes_are_rejected(mutate, kind):
    assert kind in kinds(head(mutate))


def test_removed_path_and_method_are_breaking():
    gone = copy.deepcopy(BASE)
    gone["paths"] = {}
    assert "path-removed" in {k for _, k, _ in api_compat.compare(BASE, gone)}
    gone["paths"] = {"/api/room/access": {}}
    assert "method-removed" in {k for _, k, _ in api_compat.compare(BASE, gone)}


def test_absent_or_empty_base_cannot_pass():
    for bad in (None, {}, {"paths": {}}):
        with pytest.raises(ValueError):
            api_compat.compare(bad, BASE)


def test_cli_exit_codes_and_real_spec_is_self_compatible(tmp_path, capsys):
    spec = ROOT / "docs" / "api" / "openapi.json"
    assert api_compat.main(["x", str(spec), str(spec)]) == 0
    broken = tmp_path / "h.json"
    doc = json.loads(spec.read_text(encoding="utf-8"))
    doc["paths"].pop("/api/network")
    broken.write_text(json.dumps(doc), encoding="utf-8")
    assert api_compat.main(["x", str(spec), str(broken)]) == 1


def _repo(tmp_path, base_doc, head_doc, waivers=None):
    import subprocess

    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / "docs" / "api").mkdir(parents=True)
    spec = tmp_path / "docs" / "api" / "openapi.json"
    spec.write_text(json.dumps(base_doc))
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    git("tag", "base")
    spec.write_text(json.dumps(head_doc))
    if waivers is not None:
        (tmp_path / "docs" / "api" / "compat-waivers.json").write_text(json.dumps(waivers))
    return str(tmp_path)


def test_base_ref_mode_and_waivers(tmp_path):
    doc = json.loads(Path("docs/api/openapi.json").read_text())
    broken = copy.deepcopy(doc)
    first = sorted(broken["paths"])[0]
    del broken["paths"][first]
    repo = _repo(tmp_path, doc, broken)
    assert api_compat.run_ref("base", None, repo) == 1
    waiver = [{"kind": "path-removed", "location": first, "reason": "intentional", "ticket": "#1", "expires": "2999-01-01"}]
    (tmp_path / "docs" / "api" / "compat-waivers.json").write_text(json.dumps(waiver))
    assert api_compat.run_ref("base", None, repo) == 0
    (tmp_path / "docs" / "api" / "compat-waivers.json").write_text(json.dumps([{"kind": "path-removed", "location": first}]))
    assert api_compat.run_ref("base", None, repo) == 2


def test_base_ref_missing_spec_is_refused(tmp_path):
    repo = _repo(tmp_path, {"paths": {}}, {"paths": {}})
    assert api_compat.run_ref("base", None, repo) == 2


# Old-consumer fixture: OpenAPI fragment and request/response recorded from an older
# generation. It is frozen here, never regenerated from head (#8240 slice 3).
OLD_RENAME = {"paths": {"/api/room/rename": {"post": {
    "security": [{"session": []}, {"csrf": []}],
    "requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/RoomName"}}}},
    "responses": {"4XX": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}}}}},
    "components": {"schemas": {
        "RoomName": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}}},
        "Error": {"type": "object", "properties": {"error": {"type": "string"}, "ok": {"const": False}}}}}}
OLD_REQUEST = {"name": "Lounge"}
OLD_ERROR = {"ok": False, "error": "too long"}


def _shape_ok(schema, sample):
    """Minimal old-decoder check: every required field present, every known field type-compatible."""
    types = {"string": str, "boolean": bool, "integer": int, "object": dict}
    props = schema.get("properties", {})
    if any(name not in sample for name in schema.get("required", [])):
        return False
    return all(
        name not in props or "type" not in props[name] or isinstance(value, types[props[name]["type"]])
        for name, value in sample.items()
    )


def test_old_consumer_fixture_still_valid_against_current_spec():
    current = json.loads((ROOT / "docs" / "api" / "openapi.json").read_text(encoding="utf-8"))
    assert api_compat.breaking(api_compat.compare(OLD_RENAME, current)) == []
    schemas = current["components"]["schemas"]
    assert _shape_ok(schemas["RoomName"], OLD_REQUEST)
    assert _shape_ok(schemas["Error"], OLD_ERROR)


def test_old_consumer_fixture_fails_when_field_removed():
    current = json.loads((ROOT / "docs" / "api" / "openapi.json").read_text(encoding="utf-8"))
    del current["components"]["schemas"]["RoomName"]["properties"]["name"]
    assert ("breaking", "field-removed", "POST /api/room/rename request.name") in api_compat.compare(OLD_RENAME, current)


def test_committed_waiver_file_is_valid_and_empty():
    text = (ROOT / "docs" / "api" / "compat-waivers.json").read_text(encoding="utf-8")
    assert api_compat.load_waivers(text) == set()


_WAIVER = {"kind": "field-removed", "location": "POST /api/x request.a", "reason": "r", "ticket": "#1"}


def test_waiver_needs_a_valid_expiry_and_stops_excusing_after_it():
    import datetime
    import pytest
    day = datetime.date(2026, 12, 20)
    entry = {**_WAIVER, "expires": "2026-12-20"}
    key = (_WAIVER["kind"], _WAIVER["location"])
    assert api_compat.load_waivers(json.dumps([entry]), today=day) == {key}                      # through its last day
    assert api_compat.load_waivers(json.dumps([entry]), today=day + datetime.timedelta(days=1)) == set()
    for bad in (_WAIVER, {**_WAIVER, "expires": "soon"}, {**_WAIVER, "expires": ""}):
        with pytest.raises(ValueError):
            api_compat.load_waivers(json.dumps([bad]), today=day)
    found = [("breaking", _WAIVER["kind"], _WAIVER["location"])]
    assert api_compat.unwaived(found, api_compat.load_waivers(json.dumps([entry]), today=day)) == []
    expired = api_compat.load_waivers(json.dumps([entry]), today=day + datetime.timedelta(days=1))
    assert api_compat.unwaived(found, expired) == found                                            # blocks again


def _with_param(doc, **param):
    doc = copy.deepcopy(doc)
    doc["paths"]["/api/room/access"]["post"]["parameters"] = [dict(name="room", **param)]
    return doc


def test_parameter_semantics_are_diffed():
    base = _with_param(BASE, **{"in": "query", "schema": {"type": "string"}})
    cases = {
        "parameter-removed": copy.deepcopy(BASE),
        "parameter-now-required": _with_param(BASE, **{"in": "query", "required": True, "schema": {"type": "string"}}),
        "type-changed": _with_param(BASE, **{"in": "query", "schema": {"type": "integer"}}),
    }
    for kind, doc in cases.items():
        assert kind in {k for _, k, _ in api_compat.compare(base, doc)}, kind
    added = {(s, k) for s, k, _ in api_compat.compare(BASE, base)}
    assert added == {("additive", "parameter-added")}
    required = {k for _, k, _ in api_compat.compare(BASE, _with_param(BASE, **{"in": "query", "required": True, "schema": {}}))}
    assert "required-parameter-added" in required
    assert api_compat.compare(base, copy.deepcopy(base)) == []
