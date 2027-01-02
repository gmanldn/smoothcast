"""Field-by-field evidence merge for the external metadata cache."""
from __future__ import annotations

import json
import re
import unicodedata

TIMED_FIELDS = ("runtime", "description", "genres", "artist", "album", "artwork")


# What a record of each kind can usefully gain from another computer. Catalogue running
# time is left out: it also feeds duration estimates, which stay local evidence.
SHARED_FIELDS = {
    "film": ("description", "genres", "artwork"), "series": ("description", "genres", "artwork"),
    "episode": ("description", "genres", "artwork"), "music": ("genres", "artist", "album", "artwork"),
}


def own_fact(record, key):
    """A fact this computer looked up itself, not one another computer supplied."""
    return record.get(key) if key not in record.get("mesh_fields", {}) else None


def missing_fields(record):
    """Empty fields worth asking for; a locally expired one waits for a local refresh."""
    return tuple(key for key in SHARED_FIELDS[record["kind"]]
                 if record[key] in (None, [], "") and key not in record.get("expired_fields", ()))


def fill_gaps(previous, fields, validate):
    """Add peer facts where *previous* has none; never replace, never touch the identity.

    ``mesh_fields`` keeps each fact's original expiry and marks it as another computer's
    word: own evidence replaces it at any age, and it is never offered onward.
    """
    wanted = [key for key in missing_fields(previous) if key in fields]
    if not wanted:
        return None
    filled = dict(previous, provenance=dict(previous["provenance"]))
    times, ranks = dict(previous["field_observed_at"]), dict(previous["field_confidence"])
    mesh = dict(previous.get("mesh_fields", {}))
    for key in wanted:
        fact = fields[key]
        filled[key], filled["provenance"][key] = fact["value"], fact["source"]
        times[key], ranks[key] = fact["observed_at"], fact["confidence"]
        mesh[key] = int(fact["expires_at"])
    validated = validate(filled)
    if validated is None or any(validated[key] != fields[key]["value"] for key in wanted):
        return None
    validated.update(field_observed_at=times, field_confidence=ranks, mesh_fields=mesh)
    return validated


def search_text(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold())) if isinstance(value, str) else ""


def visible_search_match(record, tokens):
    """Reject FTS hits that match only fields expired since the last index write."""
    def folded(value):
        return "".join(ch for ch in unicodedata.normalize("NFD", search_text(value))
                       if not unicodedata.combining(ch))
    fields = [record.get(key) for key in ("title", "artist", "album", "description",
                                         "provider", "imdb_id")]
    fields += record["genres"]
    fields.append(str(record["provider_id"] or ""))
    words = [word for field in fields for word in folded(field).split()]
    return all(any(word.startswith(folded(token)) for word in words) for token in tokens)


def same_edition(previous, incoming):
    if any(previous.get(key) != incoming.get(key) for key in (
            "identity_id", "kind", "provider", "provider_id", "season", "episode")):
        return False
    if search_text(previous["title"]) != search_text(incoming["title"]):
        return False
    return not any(previous.get(key) is not None and incoming.get(key) is not None
                   and previous[key] != incoming[key]
                   for key in ("year", "imdb_id", "collection_id"))


def seed_field_evidence(record, stamp):
    record["field_observed_at"] = {
        key: stamp for key in TIMED_FIELDS if record[key] not in (None, [], "")
    }
    record["field_confidence"] = {
        key: record["confidence"] for key in record["field_observed_at"]
    }
    return record


def _field_rank(record, key):
    stamp = record["field_observed_at"].get(key)
    if stamp is None:
        return None
    # Values have passed the canonical validator. This final total-order key
    # resolves otherwise indistinguishable evidence, not factual accuracy.
    tie = json.dumps([record[key], record["provenance"].get(key)],
                     ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return record["field_confidence"][key], stamp, tie


def merge_sparse_record(previous, incoming, validate, *, advance_identity):
    """Rank live descriptive evidence independently of the identity record.

    Confidence here is the validated source's identity-match confidence, not
    a separately measured probability of the field being factually correct.
    """
    if not same_edition(previous, incoming):
        return incoming if advance_identity else None
    merged = dict(incoming if advance_identity else previous)
    provenance = dict(merged["provenance"])
    times, confidence = {}, {}
    mesh = dict(previous.get("mesh_fields", {}))
    improved = False
    if advance_identity:
        for key in ("year", "imdb_id", "collection_id"):
            if incoming[key] is None and previous[key] is not None:
                merged[key] = previous[key]
                provenance.pop(key, None)
                if key in previous["provenance"]:
                    provenance[key] = previous["provenance"][key]
    for key in TIMED_FIELDS:
        old_rank = _field_rank(previous, key)
        new_rank = _field_rank(incoming, key)
        use_new = new_rank is not None and (old_rank is None or key in mesh or new_rank > old_rank)
        if use_new:
            mesh.pop(key, None)
        chosen = incoming if use_new else previous
        rank = new_rank if use_new else old_rank
        merged[key] = chosen[key]
        provenance.pop(key, None)
        if rank is not None:
            confidence[key], times[key] = rank[:2]
            if key in chosen["provenance"]:
                provenance[key] = chosen["provenance"][key]
        improved = improved or use_new
    if not advance_identity and not improved:
        return None
    merged["provenance"] = provenance
    validated = validate(merged)
    if validated is None:
        return incoming if advance_identity else None
    validated["field_observed_at"] = times
    validated["field_confidence"] = confidence
    if mesh:
        validated["mesh_fields"] = mesh
    return validated
