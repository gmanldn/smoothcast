"""No network: strict candidate format, expiry and explicit sharing boundaries."""
import json

import pytest

from external_metadata_cache import TTL, clean_record
from external_metadata_exchange import MAX_WIRE_BYTES, build_offer, parse_offer
from external_metadata_merge import seed_field_evidence

NOW = 1_800_000_000
ID = "apple:movie:123"


def record():
    value = clean_record({"kind": "film", "title": "Example", "year": 2020,
                          "provider": "Apple", "provider_id": 123, "confidence": 0.99,
                          "match_basis": "exact_title_year_unique", "runtime": 5400,
                          "description": "Public synopsis.", "genres": ["Drama"]})
    stamp = NOW - 100
    return seed_field_evidence(dict(value, observed_at=stamp, expires_at=stamp + TTL), stamp)


def offer(value=None, fields=frozenset({"runtime", "description"}), allowed=True):
    return build_offer(record() if value is None else value, ID, authorised=allowed,
                       eligible_fields=fields, now=NOW)


def parse(body, *, local=None, now=NOW, allowed=True):
    return parse_offer(body, ID, record() if local is None else local, authorised=allowed, now=now)


def test_public_offer_is_selective_and_preserves_original_evidence():
    value = record()
    value.update(receiver="Private TV", session_id="private-session", position=400,
                 room="private room", history=["private title"], source_url="https://secret.invalid")
    body = offer(value, frozenset({"runtime"}))
    doc = json.loads(body)
    assert set(doc) == {"version", "identity_id", "fields"}
    assert doc["fields"] == {"runtime": {"value": 5400, "source": "Apple", "confidence": 0.99,
                                       "observed_at": NOW - 100, "expires_at": NOW - 100 + TTL}}
    assert parse(body, now=NOW + 20) == doc["fields"]
    assert offer(value, frozenset()) is None
    assert b"private" not in body


def test_exact_identity_and_permission_required_at_both_boundaries():
    body = offer()
    assert offer(allowed=False) is None
    assert offer(allowed=1) is None
    assert parse(body, allowed=False) is None
    assert parse(body, local=dict(record(), provider_id=124, identity_id="apple:movie:124")) is None
    assert build_offer(record(), "apple:movie:124", authorised=True,
                       eligible_fields=frozenset({"runtime"}), now=NOW) is None
    assert parse(body, local={}) is None


def test_supplemental_field_cannot_outlive_identity_or_reset_expiry():
    value = record()
    value["field_observed_at"]["runtime"] = NOW - 10
    body = offer(value, frozenset({"runtime"}))
    assert parse(body)["runtime"]["expires_at"] == value["expires_at"]
    assert parse(body, now=value["expires_at"]) is None
    value["field_observed_at"]["runtime"] = NOW + 1
    assert offer(value, frozenset({"runtime"})) is None
    value["field_observed_at"]["runtime"] = NOW - TTL
    assert offer(value, frozenset({"runtime"})) is None


@pytest.mark.parametrize("update", [
    {"confidence": True}, {"confidence": 1.1}, {"confidence": float("nan")},
    {"observed_at": NOW + 1}, {"expires_at": NOW + TTL + 1}, {"expires_at": NOW},
    {"source": "receiver"}, {"value": 10**400}, {"value": []}, {"private": "x"},
])
def test_untrusted_field_evidence_is_rejected(update):
    doc = json.loads(offer())
    doc["fields"]["runtime"].update(update)
    assert parse(json.dumps(doc).encode()) is None


def test_unknown_fields_versions_duplicates_and_oversize_are_rejected():
    body = offer()
    doc = json.loads(body)
    assert parse(json.dumps(dict(doc, version=True)).encode()) is None
    assert parse(json.dumps(dict(doc, version=2)).encode()) is None
    assert parse(json.dumps(dict(doc, session="private")).encode()) is None
    doc["fields"]["position"] = doc["fields"]["runtime"]
    assert parse(json.dumps(doc).encode()) is None
    assert parse(body.replace(b'"version":1', b'"version":1,"version":1')) is None
    assert parse(b" " * MAX_WIRE_BYTES + body) is None
    assert parse(b"[" * 2000) is None
    assert parse(b"\xff") is None


def test_only_canonical_public_values_and_approved_artwork_can_be_offered():
    value = record()
    value["artwork"] = "https://evil.invalid/private.jpg"
    value["provenance"]["artwork"] = "Apple"
    value["field_observed_at"]["artwork"] = NOW
    value["field_confidence"]["artwork"] = 0.99
    assert offer(value, frozenset({"artwork"})) is None
    doc = json.loads(offer())
    doc["fields"]["description"]["value"] = "https://secret.invalid/private?token=123"
    assert parse(json.dumps(doc).encode()) is None


def test_multilingual_evidence_is_preserved_in_compact_utf8():
    value = record()
    value["description"] = "Un récit à Paris. 日本語の物語。 " * 12
    value["description"] = value["description"].strip()
    body = offer(value, frozenset({"description"}))
    assert value["description"].encode("utf-8") in body
    assert parse(body)["description"]["value"] == value["description"]
    assert len(body) <= MAX_WIRE_BYTES


def test_budget_selects_complete_fields_without_rewriting_evidence(monkeypatch):
    import external_metadata_exchange as exchange

    fields = frozenset({"runtime", "description", "genres"})
    full = offer(fields=fields)
    runtime = offer(fields=frozenset({"runtime"}))
    description = offer(fields=frozenset({"description"}))
    genres = offer(fields=frozenset({"genres"}))
    budget = max(map(len, (runtime, description, genres)))
    assert budget < len(full)
    monkeypatch.setattr(exchange, "MAX_WIRE_BYTES", budget)
    partial = offer(fields=fields)
    assert partial == offer(fields=frozenset(reversed(sorted(fields))))
    assert len(partial) <= budget
    offered = parse(partial)
    assert offered == json.loads(runtime)["fields"]
    missing = fields - offered.keys()
    for key in missing:
        remainder = offer(fields=frozenset({key}))
        assert parse(remainder)[key] == json.loads(full)["fields"][key]
    monkeypatch.setattr(exchange, "MAX_WIRE_BYTES", 1)
    assert offer(fields=fields) is None
