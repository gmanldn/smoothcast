"""Project branding validation and preview (#6853)."""
import pytest

from mix_branding import MAX_ARTWORK_BYTES, MAX_TITLE, preview, validate, with_branding
from mix_projects import ProjectError

LIB = {"art1": {"type": "image/png", "size": 1000}, "big": {"type": "image/png", "size": MAX_ARTWORK_BYTES + 1},
       "vid": {"type": "video/mp4", "size": 10}, "zero": {"type": "image/png", "size": 0}}


def code(fn, *a):
    with pytest.raises(ProjectError) as e:
        fn(*a)
    return e.value.code


def test_valid_branding_is_normalised():
    assert validate({"title": "  Movie   night ", "artwork": "art1"}, LIB) == {"title": "Movie night", "artwork": "art1"}
    assert validate(None, LIB) == {"title": "", "artwork": ""}


@pytest.mark.parametrize("bad,expected", [
    ({"title": "x" * (MAX_TITLE + 1)}, "title_too_long"),
    ({"title": "<script>alert(1)</script>"}, "title_unsafe"),
    ({"title": "a\x00b"}, "title_unsafe"),
    ({"title": 5}, "title_invalid"),
    ({"artwork": "../../etc/passwd"}, "artwork_invalid"),
    ({"artwork": "/home/me/pic.png"}, "artwork_invalid"),
    ({"artwork": "https://x.test/a.png"}, "artwork_invalid"),
    ({"artwork": "other-room-asset"}, "artwork_missing"),
    ({"artwork": "vid"}, "artwork_type"),
    ({"artwork": "big"}, "artwork_size"),
    ({"artwork": "zero"}, "artwork_size"),
    ({"title": "ok", "extra": 1}, "branding_invalid"),
    ("title", "branding_invalid"),
])
def test_rejects_unsafe_or_unavailable_input_with_a_typed_code(bad, expected):
    assert code(validate, bad, LIB) == expected


def test_preview_shows_exactly_what_publishes_and_never_a_path():
    p = preview({"title": "Tom & Jerry", "artwork": "art1"}, LIB)
    assert p == {"title_html": "Tom &amp; Jerry", "title": "Tom & Jerry", "artwork": "art1", "empty": False}
    assert preview({}, LIB)["empty"] is True


def test_set_clear_and_restore_leave_other_presentation_keys_alone():
    base = {"layout": "wide"}
    set_ = with_branding(base, {"title": "A"}, LIB)
    assert set_ == {"layout": "wide", "branding": {"title": "A", "artwork": ""}}
    assert with_branding(set_, {}, LIB) == base                      # cleared
    assert with_branding(set_, set_["branding"], LIB) == set_        # restore is idempotent
    assert "branding" not in base                                    # input not mutated
