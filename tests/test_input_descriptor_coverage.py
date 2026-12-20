from input_descriptor_coverage import coverage_report


def test_undescribed_gaps_are_explicit():
    r = coverage_report()
    assert r["undescribed"] == []
    assert "rtsp" in r["described"] and "cdda" in r["described"]
    assert set(r["supported"]) == {"http", "https"}


def test_no_scheme_is_both_described_and_undescribed():
    r = coverage_report()
    assert not set(r["described"]) & set(r["undescribed"])


def test_no_scheme_claims_parity_without_hardware_evidence():
    from input_descriptor_coverage import evidence_kind, parity_claimed
    r = coverage_report()
    for scheme, kind in r["evidence"].items():
        assert kind in {"simulated", "hardware", "none"}
        assert parity_claimed(scheme) == (kind == "hardware")
    assert not any(parity_claimed(s) for s in r["described"])
    assert evidence_kind("unknown-scheme") == "none"
