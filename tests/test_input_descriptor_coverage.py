from input_descriptor_coverage import coverage_report


def test_undescribed_gaps_are_explicit():
    r = coverage_report()
    assert r["undescribed"] == ["dvdsimple"]
    assert "rtsp" in r["described"] and "cdda" in r["described"]
    assert set(r["supported"]) == {"http", "https"}


def test_no_scheme_is_both_described_and_undescribed():
    r = coverage_report()
    assert not set(r["described"]) & set(r["undescribed"])
