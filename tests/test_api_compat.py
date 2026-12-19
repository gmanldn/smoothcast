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
