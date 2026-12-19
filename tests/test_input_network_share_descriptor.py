from src.input_network_share_descriptor import describe_network_share as d


def test_ok_smb_and_nfs():
    r = d("smb://nas/media/film.mkv", consent=True)
    assert r.ok and r.descriptor.port == 445 and r.descriptor.needs_credentials
    assert not r.descriptor.persist_secret
    n = d("nfs://nas:2050/export/a.mp3", consent=True)
    assert n.ok and n.descriptor.port == 2050 and not n.descriptor.needs_credentials


def test_consent_required():
    assert not d("smb://nas/media/a.mkv").ok
    assert "consent" in d("nfs://nas/x/y").reason


def test_credentials_rejected_and_not_echoed():
    for loc in ("smb://u:secretpw@nas/s/a", "smb://u@nas/s/a"):
        r = d(loc, consent=True)
        assert not r.ok and "secretpw" not in r.reason


def test_invalid_inputs():
    for loc in ("", "http://nas/a", "smb:///s/a", "smb://nas", "smb://nas/s/../a", "smb://nas/s?x=1", "smb://nas:bad/s"):
        assert not d(loc, consent=True).ok


def test_redacted_has_no_secret():
    assert d("smb://nas/s/a", consent=True).descriptor.redacted() == "smb://nas:445/s/a"
