import variant_pick as vp


def v(id, **kw):
    base = {"id": id, "title": "Alien", "year": 1979, "edition": "theatrical", "lang": "en",
            "height": 1080, "hdr": False, "codec": "h264", "available": True, "sha": id}
    base.update(kw)
    return base


def ids(groups):
    return sorted(sorted(i["id"] for i in g) for g in groups)


def test_same_work_and_edition_group_but_cuts_and_remakes_stay_apart():
    items = [v("a"), v("b", height=720, lang="fr"), v("c", edition="director"),
             v("d", title="Aliens", year=1986), v("e", year=2019)]
    assert ids(vp.group(items)) == [["a", "b"], ["c"], ["d"], ["e"]]


def test_title_is_normalised_but_uncertain_metadata_never_merges():
    assert ids(vp.group([v("a", title="Alien"), v("b", title=" alien ")])) == [["a", "b"]]
    for key in ("title", "year", "edition"):
        assert ids(vp.group([v("a", **{key: None}), v("b", **{key: None})])) == [["a"], ["b"]]
    assert vp.group([None, "x"]) == [] and vp.group(None) == []


def test_recommend_language_then_playable_then_quality_and_skips_unavailable():
    items = [v("hi", height=2160, codec="hevc"), v("fr", lang="fr", height=2160),
             v("lo", height=720), v("mid"), v("gone", available=False, height=4320)]
    caps = {"codecs": {"h264"}}
    assert vp.recommend(items, lang="en", caps=caps)["id"] == "mid"
    assert vp.recommend(items, lang="fr", caps=caps)["id"] == "fr"
    assert vp.recommend(items, lang="en", caps={"codecs": {"h264", "hevc"}})["id"] == "hi"
    assert vp.recommend([v("gone", available=False)], lang="en") is None
    assert vp.recommend([v("x", codec="hevc")], lang="en", caps={"codecs": {"h264"}}) is None


def test_hdr_only_when_supported_and_max_height_respected():
    items = [v("hdr", hdr=True, height=2160), v("sdr")]
    assert vp.recommend(items, caps={"hdr": False})["id"] == "sdr"
    assert vp.recommend(items, caps={"hdr": True})["id"] == "hdr"
    assert vp.recommend(items, caps={"hdr": True, "max_height": 1080})["id"] == "sdr"


def test_explicit_selection_is_never_substituted():
    items = [v("a"), v("b", available=False, codec="hevc")]
    assert vp.recommend(items, explicit="b", caps={"codecs": {"h264"}})["id"] == "b"
    assert vp.recommend(items, explicit="zzz") is None


def test_ties_are_deterministic_and_input_not_mutated():
    items = [v("b"), v("a")]
    snap = [dict(i) for i in items]
    assert vp.recommend(items)["id"] == "a"
    assert items == snap
