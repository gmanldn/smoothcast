"""Cached seed evidence must remain measured, finite and current."""
import pytest

from find_schema import FRESH_SECONDS, expire_seeds

NOW = 1_000_000.0


@pytest.mark.parametrize("patch", [
    {"seeders_observed_at": NOW + 1}, {"seeders_observed_at": None},
    {"seeders_observed_at": float("inf")}, {"seeders_observed_at": float("nan")},
    {"seeders_observed_at": 10 ** 1000}, {"seeders_observed_at": True},
    {"seeders_observed_at": "invalid"}, {"seeders": True}, {"seeders": -1},
    {"seeders": 5.0}, {"seeders_observed_at": NOW - FRESH_SECONDS - 1},
])
def test_unusable_measurements_are_unknown(patch):
    row = {"id": "a" * 40, "title": "Open film", "seeders": 19,
           "seeders_observed_at": NOW, "seed_provenance": "observed", **patch}
    clean = expire_seeds(row, NOW)
    assert clean == {**row, "seeders": None, "seeders_observed_at": None,
                     "seed_provenance": "unknown"}
    assert clean is not row


@pytest.mark.parametrize("label", ["provider", "catalogue", "dht", "unknown"])
def test_unmeasured_counts_keep_only_provenance(label):
    row = {"seeders": 19, "seeders_observed_at": NOW, "seed_provenance": label}
    assert expire_seeds(row, NOW) == {"seeders": None, "seeders_observed_at": None,
                                     "seed_provenance": label}


@pytest.mark.parametrize("count", [0, 19])
def test_valid_boundary_is_preserved(count):
    row = {"seeders": count, "seeders_observed_at": NOW - FRESH_SECONDS,
           "seed_provenance": "observed"}
    assert expire_seeds(row, NOW) == row


def test_sparse_metadata_is_not_modified():
    row = {"id": "a" * 40}
    assert expire_seeds(row, NOW) is row
