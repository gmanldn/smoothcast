"""Pure convergence tests for compatible, already validated catalogue fields."""
from itertools import permutations

import external_metadata_merge as merge


def evidence(stamp=100, confidence=0.99, source="Apple", **facts):
    record = dict.fromkeys(merge.TIMED_FIELDS)
    record.update(genres=[], identity_id="apple:movie:1", kind="film", provider="Apple",
                  provider_id=1, title="Example", year=2020, season=None, episode=None,
                  imdb_id=None, collection_id=None, confidence=confidence)
    record.update(facts)
    record["provenance"] = {key: source for key in merge.TIMED_FIELDS
                            if record[key] not in (None, [], "")}
    return merge.seed_field_evidence(record, stamp)


def fold(records, *, advance_identity=True):
    result = records[0]
    for incoming in records[1:]:
        result = merge.merge_sparse_record(result, incoming, dict,
                                           advance_identity=advance_identity) or result
    return result


def projection(record):
    return ({key: record[key] for key in merge.TIMED_FIELDS},
            record["field_observed_at"], record["field_confidence"], record["provenance"])


def test_equal_rank_conflicting_fields_converge_in_all_receipt_orders():
    records = (evidence(description="Alpha", runtime=7200),
               evidence(description="Zulu", genres=["Drama"]),
               evidence(runtime=5400, genres=["Comedy"], source="TVmaze"))
    expected = projection(fold(records))
    assert expected[0]["description"] == "Zulu"
    assert expected[0]["runtime"] == 7200
    assert expected[0]["genres"] == ["Drama"]
    for order in permutations(records):
        assert projection(fold(order)) == expected
        assert projection(fold(order, advance_identity=False)) == expected


def test_identical_field_values_with_conflicting_provenance_converge_and_replay():
    a = evidence(runtime=5400, source="Apple")
    b = evidence(runtime=5400, source="Wikidata")
    expected = projection(fold((a, b)))
    assert expected[3]["runtime"] == "Wikidata"
    assert projection(fold((b, a))) == expected
    assert projection(fold((a, b, a, b))) == expected
    assert merge.merge_sparse_record(b, b, dict, advance_identity=False) is None


def test_confidence_and_freshness_dominate_deterministic_tie_break():
    strong = evidence(stamp=100, description="Alpha", confidence=0.99)
    weak = evidence(stamp=200, description="Zulu", confidence=0.93, runtime=5400)
    fresh = evidence(stamp=300, description="Beta", confidence=0.99)
    for order in permutations((strong, weak, fresh)):
        result = fold(order)
        assert result["description"] == "Beta"
        assert result["field_observed_at"]["description"] == 300
        assert result["runtime"] == 5400
        assert result["field_confidence"]["runtime"] == 0.93


def test_incompatible_edition_cannot_contribute_to_current_identity():
    current = evidence(description="Current")
    other = evidence(year=1990, runtime=5400)
    assert merge.merge_sparse_record(current, other, dict, advance_identity=False) is None
    assert merge.merge_sparse_record(current, other, dict, advance_identity=True) == other
