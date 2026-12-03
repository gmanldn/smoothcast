"""Hermetic SSRF matrix for the URL-level egress policy (#2890, #702)."""
from __future__ import annotations

import socket

import egress
import pytest

PUB = "93.184.216.34"


def fake(*answers):
    def resolver(host, port, type=0):
        return [(socket.AF_INET, type, 6, "", (a, port)) for a in answers]
    return resolver


DENIED_ALWAYS = [
    "https://169.254.169.254/latest/meta-data", "https://[fd00:ec2::254]/", "https://100.100.100.200/",
    "https://[::ffff:169.254.169.254]/", "https://0.0.0.0/", "https://224.0.0.1/", "https://[::]/",
    "https://[64:ff9b::7f00:1]/", "https://[2002:7f00:1::]/",
]
LAN_ONLY = ["https://10.0.0.5/", "https://192.168.1.2/", "https://172.16.0.1/",
            "https://[fd12::1]/", "https://[fe80::1%25eth0]/", "https://169.254.1.1/", "https://[::ffff:10.0.0.1]/"]
LOOPBACK = ["https://127.0.0.1/", "https://[::1]/", "https://[::ffff:127.0.0.1]/"]
MALFORMED = ["", None, 5, "ftp://93.184.216.34/", "file:///etc/passwd", "gopher://93.184.216.34/",
             "https://user@93.184.216.34/", "https://u:p@93.184.216.34/", "https://93.184.216.34@10.0.0.1/",
             "https://93.184.216.34:0/", "https://93.184.216.34:99999/", "https://93.184.216.34\\@10.0.0.1/",
             "https://93.184.216.34/ x", "https:///path", "https://93.184.216.34/\n", "https://" + "a" * 3000]


def test_public_literal_allowed_with_default_port():
    t = egress.check_url(f"https://{PUB}/a")
    assert t == egress.Target("https", PUB, 443, (PUB,))
    assert egress.check_url(f"http://{PUB}:8080/", schemes=("http",)).port == 8080


@pytest.mark.parametrize("url", DENIED_ALWAYS)
def test_never_allowed_even_with_lan_and_loopback(url):
    for kw in ({}, {"allow_lan": True, "allow_loopback": True}):
        with pytest.raises(egress.EgressDenied):
            egress.check_url(url, **kw)


@pytest.mark.parametrize("url", LAN_ONLY)
def test_private_ranges_need_allow_lan(url):
    with pytest.raises(egress.EgressDenied):
        egress.check_url(url)
    with pytest.raises(egress.EgressDenied):
        egress.check_url(url, allow_loopback=True)
    assert egress.check_url(url, allow_lan=True)


@pytest.mark.parametrize("url", LOOPBACK)
def test_loopback_needs_its_own_flag(url):
    with pytest.raises(egress.EgressDenied):
        egress.check_url(url, allow_lan=True)
    assert egress.check_url(url, allow_loopback=True)


@pytest.mark.parametrize("url", MALFORMED)
def test_malformed_schemes_userinfo_and_ports_refused(url):
    with pytest.raises(egress.EgressDenied):
        egress.check_url(url, allow_lan=True, allow_loopback=True, schemes=("https",))


def test_lan_only_mode_refuses_public_and_cgnat():
    for url in (f"https://{PUB}/", "https://100.64.0.1/"):
        with pytest.raises(egress.EgressDenied):
            egress.check_url(url, allow_lan=True, allow_loopback=True, allow_public=False)


def test_scheme_allowlist_and_port_allowlist():
    with pytest.raises(egress.EgressDenied):
        egress.check_url(f"http://{PUB}/")
    with pytest.raises(egress.EgressDenied):
        egress.check_url(f"https://{PUB}:22/", ports=frozenset({443}))
    assert egress.check_url(f"https://{PUB}/", ports=frozenset({443}))


def test_names_need_a_resolver_and_every_answer_must_pass():
    with pytest.raises(egress.EgressDenied):
        egress.check_url("https://example.test/")
    assert egress.check_url("https://example.test/", resolver=fake(PUB)).addresses == (PUB,)
    for bad in ("10.0.0.1", "127.0.0.1", "169.254.169.254"):       # rebinding / mixed answers
        with pytest.raises(egress.EgressDenied):
            egress.check_url("https://example.test/", resolver=fake(PUB, bad))


def test_resolver_failure_and_empty_answer_fail_closed():
    def boom(*a, **k):
        raise socket.gaierror("nope")
    for resolver in (boom, fake()):
        with pytest.raises(egress.EgressDenied):
            egress.check_url("https://example.test/", resolver=resolver)


def test_redirect_hops_are_rechecked():
    base = f"https://{PUB}/start"
    assert egress.check_redirect(base, "/next", 1).host == PUB
    for loc in ("https://169.254.169.254/", "http://" + PUB + "/", "https://10.0.0.1/", "https://[::1]/",
                "//10.0.0.1/x", "", None):
        with pytest.raises(egress.EgressDenied):
            egress.check_redirect(base, loc, 1)
    with pytest.raises(egress.EgressDenied):
        egress.check_redirect(base, "/next", egress.MAX_REDIRECTS + 1)


# -- shared LAN predicate (lan_guard / mesh_model delegate here) -----------

BAD_LAN = ("169.254.169.254", "::ffff:169.254.169.254", "fd00:ec2::254", "100.100.100.200",
           "169.254.170.2", "64:ff9b::a00:1", "64:ff9b::c0a8:1", "64:ff9b:1::1",
           "2002:c0a8:101::1", "2001:0:4136:e378:8000:63bf:3fff:fdd2", "0.0.0.0", "::",
           "224.0.0.1", "ff02::1", "8.8.8.8", "1.2.3", "", None, 7)


def test_shared_lan_predicate_denies_metadata_and_wrappers():
    import lan_guard
    import mesh_model
    for bad in BAD_LAN:
        assert not egress.is_lan_address(bad), bad
        assert not lan_guard.is_lan_address(bad), bad
        assert not mesh_model.is_lan_address(bad), bad


def test_shared_lan_predicate_keeps_legitimate_lan():
    import lan_guard
    import mesh_model
    for ok in ("127.0.0.1", "10.1.2.3", "172.16.0.9", "192.168.1.50", "169.254.3.4"):
        assert egress.is_lan_address(ok) and lan_guard.is_lan_address(ok) and mesh_model.is_lan_address(ok)
    for ok in ("::1", "fe80::1%eth0", "fd12:3456::1", "::ffff:192.168.0.2"):
        assert egress.is_lan_address(ok) and lan_guard.is_lan_address(ok)
        assert not mesh_model.is_lan_address(ok)  # mesh wire format is dotted IPv4 only
    assert not egress.is_lan_address("::1", ipv6=False)


def test_mesh_fetchers_refuse_non_lan_peers():
    import mesh_files
    import mesh_library
    files = mesh_files.MeshFiles(lambda _k: None, lambda _k: [], lambda _k: None)
    fetcher = mesh_library.PeerFetcher()
    for url in ("http://169.254.169.254/mesh/file/x", "http://[64:ff9b::a00:1]:80/", "http://8.8.8.8/",
                "https://192.168.1.5/", "http://user@192.168.1.5/", "http://peer.local/"):
        with pytest.raises(OSError):
            files._open(url, "k", None, False)
        fetcher.set_peers([{"id": "p", "url": url}])
        with pytest.raises(OSError):
            fetcher("p", "/mesh/library", {})
