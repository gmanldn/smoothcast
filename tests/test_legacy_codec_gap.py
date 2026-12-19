from legacy_codec_gap import (ALIAS, AVAILABLE, FORMATS, MISSING, OUT_OF_SCOPE_FFMPEG,
                              classify, gaps, summary)


def _row(rows, kind, name):
    return next(r for r in rows if r.kind == kind and r.name == name)


def test_empty_inventory_is_all_missing_never_pass():
    rows = classify([], [])
    assert len(rows) == len(FORMATS)
    assert summary(rows)[MISSING] == len(FORMATS)
    assert gaps(rows) == rows


def test_primary_name_available():
    rows = classify(["rv40"], ["asf"])
    assert _row(rows, "codec", "rv40").status == AVAILABLE
    assert _row(rows, "container", "asf").status == AVAILABLE


def test_alias_reported_separately_from_missing():
    rows = classify([], ["mod"])
    assert _row(rows, "container", "libopenmpt").status == ALIAS
    assert _row(rows, "container", "libopenmpt") not in gaps(rows)


def test_kinds_do_not_cross_match():
    rows = classify(["asf"], ["rv40"])
    assert _row(rows, "container", "asf").status == MISSING
    assert _row(rows, "codec", "rv40").status == MISSING


def test_names_unique_per_kind_and_midi_out_of_scope():
    keys = [(f.kind, f.name) for f in FORMATS]
    assert len(keys) == len(set(keys))
    assert "midi" in OUT_OF_SCOPE_FFMPEG
    assert all(f.name not in OUT_OF_SCOPE_FFMPEG for f in FORMATS)
