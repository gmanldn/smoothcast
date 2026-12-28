"""Replay, rollback and expiry gate for a staged APT repository (#5167). Pure text; no apt, no keys."""
from datetime import datetime, timedelta, timezone

import pytest

from scripts.ci.apt_admission import AdmissionError, admit

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)


def release(date=NOW, valid=7, suite="test"):
    from email.utils import format_datetime
    return (f"Origin: SmoothCast\nSuite: {suite}\nCodename: {suite}\n"
            f"Date: {format_datetime(date, usegmt=True)}\n"
            f"Valid-Until: {format_datetime(date + timedelta(days=valid), usegmt=True)}\nSHA256:\n")


def packages(version):
    return f"Package: smoothcast\nVersion: {version}\nArchitecture: amd64\n"


def test_first_publication_and_normal_upgrade_are_admitted():
    assert admit(None, (release(), packages("2.8.1")), now=NOW) == "2.8.1"
    later = NOW + timedelta(hours=1)
    assert admit((release(), packages("2.8.1")), (release(later), packages("2.8.2")), now=later) == "2.8.2"


@pytest.mark.parametrize("new_date,version,why", [
    (-1, "2.8.2", "replay"),            # older metadata than last known good
    (0, "2.8.2", "replay"),             # identical date cannot supersede
    (1, "2.8.0", "downgrade"),
    (1, "2.10", "version"),             # not strict MAJOR.MINOR.PATCH
])
def test_replay_downgrade_and_malformed_version_are_refused(new_date, version, why):
    old = (release(), packages("2.8.1"))
    when = NOW + timedelta(hours=new_date)
    with pytest.raises(AdmissionError, match=why):
        admit(old, (release(when), packages(version)), now=NOW + timedelta(hours=2))


def test_same_version_with_newer_metadata_is_a_refresh():
    later = NOW + timedelta(days=1)
    assert admit((release(), packages("2.8.1")), (release(later), packages("2.8.1")), now=later) == "2.8.1"


def test_expired_future_wrong_suite_and_multi_package_are_refused():
    with pytest.raises(AdmissionError, match="expired"):
        admit(None, (release(), packages("2.8.1")), now=NOW + timedelta(days=8))
    with pytest.raises(AdmissionError, match="future"):
        admit(None, (release(NOW + timedelta(days=1)), packages("2.8.1")), now=NOW)
    with pytest.raises(AdmissionError, match="suite"):
        admit((release(), packages("2.8.1")), (release(NOW + timedelta(hours=1), suite="stable"), packages("2.8.2")),
              now=NOW + timedelta(hours=2))
    with pytest.raises(AdmissionError, match="exactly one"):
        admit(None, (release(), packages("2.8.1") + "\n" + packages("2.8.2")), now=NOW)


def test_unparseable_metadata_is_refused():
    with pytest.raises(AdmissionError):
        admit(None, ("Date: yesterday\nValid-Until: tomorrow\nSuite: test\n", packages("2.8.1")), now=NOW)
