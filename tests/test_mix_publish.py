"""Project publication (#6856): confirmation, staleness, idempotence, truthful failure, withdrawal."""
import pytest

from mix_projects import ProjectError
from mix_publish import Publications, preview

PROJECT = {"id": "p", "name": "Night", "revision": 3, "media": ["m1"],
           "presentation": {"branding": {"title": "Movie night", "artwork": "art"}}}


def code(fn, *a, **k):
    with pytest.raises(ProjectError) as e:
        fn(*a, **k)
    return e.value.code


def test_preview_is_the_exact_release_and_audience_is_the_room_only():
    p = preview(PROJECT, "room", "en")
    assert p == {"project": "p", "revision": 3, "name": "Night", "title": "Movie night", "artwork": "art",
                 "subtitle": "en", "audience": "room", "media": ["m1"]}
    assert code(preview, PROJECT, "public", None) == "audience_invalid"
    assert preview({**PROJECT, "presentation": {}}, "room", None)["title"] == "Night"


def test_requires_host_confirmation_and_a_matching_revision():
    pub, shown = Publications(), preview(PROJECT, "room", None)
    assert code(pub.begin, "r", shown, 3, False, True) == "host_only"
    assert code(pub.begin, "r", shown, 3, True, False) == "not_confirmed"
    assert code(pub.begin, "r", shown, 4, True, True) == "stale_revision"
    assert pub.status("p") == {"state": "unpublished"}


def test_publish_once_and_retry_is_idempotent():
    pub, shown = Publications(), preview(PROJECT, "room", None)
    a = pub.begin("r1", shown, 3, True, True)
    assert a["state"] == "pending"
    assert pub.begin("r1", shown, 3, True, True)["duplicate"] is True
    assert pub.begin("r2", shown, 3, True, True)["state"] == "pending"   # new request, same pending revision
    pub.finish("p", "catalogue-9")
    again = pub.begin("r3", shown, 3, True, True)
    assert again == {"state": "published", "revision": 3, "item": "catalogue-9"}   # no second item


def test_failure_is_truthful_and_can_be_retried():
    pub, shown = Publications(), preview(PROJECT, "room", None)
    pub.begin("r1", shown, 3, True, True)
    out = pub.finish("p", None, "disk_full")
    assert out["state"] == "failed" and out["item"] is None and out["error"] == "disk_full"
    assert pub.begin("r2", shown, 3, True, True)["state"] == "pending"


def test_withdraw_removes_the_listing_only():
    pub, shown = Publications(), preview(PROJECT, "room", None)
    pub.begin("r", shown, 3, True, True)
    assert code(pub.withdraw, "p") == "not_published"
    pub.finish("p", "catalogue-9")
    assert pub.withdraw("p") == {"state": "withdrawn", "withdrawn_item": "catalogue-9"}
    assert pub.status("p")["item"] is None and code(pub.withdraw, "p") == "not_published"
    assert PROJECT["media"] == ["m1"]
