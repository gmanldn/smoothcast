"""Field-by-field evidence merge for the external metadata cache."""
from __future__ import annotations

import re

TIMED_FIELDS = ("runtime", "description", "genres", "artist", "album", "artwork")


def search_text(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold())) if isinstance(value, str) else ""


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
    improved = False
    if advance_identity:
        for key in ("year", "imdb_id", "collection_id"):
            if incoming[key] is None and previous[key] is not None:
                merged[key] = previous[key]
                provenance.pop(key, None)
                if key in previous["provenance"]:
                    provenance[key] = previous["provenance"][key]
    for key in TIMED_FIELDS:
        old_time = previous["field_observed_at"].get(key)
        new_time = incoming["field_observed_at"].get(key)
        old_rank = (previous["field_confidence"][key], old_time) if old_time is not None else None
        new_rank = (incoming["field_confidence"][key], new_time) if new_time is not None else None
        use_new = (new_rank is not None and
                   (old_rank is None or new_rank > old_rank or
                    (advance_identity and new_rank == old_rank)))
        chosen = incoming if use_new else previous
        rank = new_rank if use_new else old_rank
        merged[key] = chosen[key]
        provenance.pop(key, None)
        if rank is not None:
            confidence[key], times[key] = rank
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
    return validated
