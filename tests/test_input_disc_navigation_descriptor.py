from src.input_disc_navigation_descriptor import describe_disc_navigation as d


def test_ok_dvd_and_bluray():
    r = d("DVD", 2, 5, 3, consent=True)
    assert r.ok and r.navigation.label() == "dvd title 2 chapter 5 angle 3"
    assert d("bluray", consent=True).navigation.has_angles


def test_audio_cd_is_track_only():
    r = d("cdda", 7, consent=True)
    assert r.ok and r.navigation.label() == "cdda track 7" and not r.navigation.has_chapters
    assert not d("cdda", 1, 2, consent=True).ok


def test_consent_and_encryption_gates():
    assert "consent" in d("dvd").reason
    assert "encrypted" in d("dvd", encrypted=True, consent=True).reason


def test_range_and_type_rejected():
    for args in ((0, 1, 1), (100, 1, 1), (1, 0, 1), (1, 1, 10), (True, 1, 1), ("1", 1, 1), (1.0, 1, 1)):
        assert not d("dvd", *args, consent=True).ok


def test_unsupported_kind():
    for k in ("", None, "hddvd", "../dvd"):
        assert not d(k, consent=True).ok


def test_dvdsimple_uses_dvd_model_and_still_needs_consent():
    from input_disc_navigation_descriptor import describe_disc_navigation as d
    assert d("dvdsimple", 2, 3, consent=True).navigation.label() == "dvdsimple title 2 chapter 3 angle 1"
    assert not d("dvdsimple").ok and not d("dvdsimple", consent=True, encrypted=True).ok
