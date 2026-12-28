import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import guest_url as gu


def test_safe_direct_urls_canonicalise():
    assert gu.validate("https://Example.com/a/b.mp3?x=1#frag")[0] == "https://example.com/a/b.mp3?x=1"
    assert gu.validate("http://cdn.example.org:8080/v.mp4")[0] == "http://cdn.example.org:8080/v.mp4"


@pytest.mark.parametrize("bad", [
    "", "   ", "file:///etc/passwd", "ftp://example.com/x", "javascript:alert(1)",
    "http://user:pw@example.com/x", "http://localhost/x", "http://127.0.0.1/x",
    "http://169.254.169.254/latest", "http://10.0.0.5/x", "http://192.168.1.2/x",
    "http://[::1]/x", "http://2130706433/x", "http://0x7f.1/x", "http://printer.local/x",
    "http://example.com:22/x", "http://example.com/a b", "https://x" + "a" * 3000 + ".com",
    "http://metadata.google.internal/x", "http://example.com\\@evil/x"])
def test_hostile_urls_rejected(bad):
    assert gu.validate(bad)[0] is None


def test_rebinding_caught_at_playback():
    assert gu.revalidate_resolved("https://example.com/a.mp4", ["93.184.216.34"]) == (True, "")
    assert not gu.revalidate_resolved("https://example.com/a.mp4", ["127.0.0.1"])[0]
    assert not gu.revalidate_resolved("https://example.com/a.mp4", [])[0]
    assert not gu.revalidate_resolved("http://10.0.0.1/a", ["93.184.216.34"])[0]


def test_summary_hides_query_and_credentials():
    s = gu.summary("https://example.com/" + "p" * 80 + "?token=SECRET")
    assert "SECRET" not in s and s.startswith("example.com/") and s.endswith("…")


@pytest.mark.parametrize("address", ["64:ff9b::7f00:1", "2002:7f00:1::1", "::ffff:10.0.0.1", "2001:0:4136:e378:8000:63bf:3fff:fdd2"])
def test_wrapped_private_addresses_follow_the_shared_egress_policy(address):
    import guest_url
    assert guest_url.validate(f"http://[{address}]/x.mp4")[0] is None
    assert guest_url.revalidate_resolved("http://example.com/x.mp4", [address])[0] is False


def test_guest_url_and_link_egress_agree_on_public_addresses():
    import guest_url
    import ipaddress
    import link_egress
    for text in ("8.8.8.8", "1.1.1.1", "10.0.0.1", "127.0.0.1", "169.254.169.254", "100.64.0.1", "2606:4700::1111", "fc00::1", "::1"):
        assert guest_url._addr_ok(ipaddress.ip_address(text)) is link_egress.is_public_address(text)


def test_redirect_bounds_match_the_egress_policy():
    import link_egress
    assert gu.MAX_BYTES == link_egress.MAX_TUNNEL_BYTES
    ok = ["8.8.8.8"]
    assert gu.redirect_target("https://a.example/x", "/y.mp3", 0, ok) == ("https://a.example/y.mp3", "")
    assert gu.redirect_target("https://a.example/x", "/y", gu.MAX_REDIRECTS, ok)[0] is None
    assert gu.redirect_target("https://a.example/x", "http://b.example/y", 0, ok)[0] is None
    assert gu.redirect_target("http://a.example/x", "http://127.0.0.1/y", 0, ok)[0] is None
    assert gu.redirect_target("http://a.example/x", "http://b.example/y", 0, ["10.0.0.1"])[0] is None
    assert gu.redirect_target("http://a.example/x", "file:///etc/passwd", 0, ok)[0] is None


@pytest.mark.parametrize("url", [
    "http://１２７.０.０.１/x.mp4",      # full-width digits -> 127.0.0.1
    "http://127。0。0。1/x.mp4",                     # ideographic full stops
    "http://１０.０.０.１/x.mp4",            # -> 10.0.0.1
    "http://ⓛⓞⓒⓐⓛⓗⓞⓢⓣ/x.mp4",   # enclosed letters -> localhost
    "http://tv.ｌｏｃａｌ/x.mp4",            # full-width .local
    "http://127.0.0.1%2e/x.mp4",                                 # percent-encoded host text
    "http://⓪⓪⓪⓪/x.mp4",                     # -> numeric IPv4 trick
])
def test_compatibility_form_hosts_cannot_bypass_the_address_policy(url):
    assert gu.validate(url)[0] is None


def test_internationalised_domains_validate_to_their_ascii_form():
    canon, why = gu.validate("https://münchen.example/a.mp4")
    assert why == "" and canon == "https://xn--mnchen-3ya.example/a.mp4"
    assert gu.validate("https://ｅｘａｍｐｌｅ.com/a")[0] == "https://example.com/a"
    assert gu.validate("http://[fe80::1%25eth0]/x")[0] is None


def test_idna_mapped_host_is_lowercased_and_loses_a_trailing_dot():
    assert gu.validate("https://MÜNCHEN.Example/a")[0] == "https://xn--mnchen-3ya.example/a"
    assert gu.validate("https://münchen.example。/a")[0] == "https://xn--mnchen-3ya.example/a"


def test_hosts_that_cannot_be_idna_encoded_are_refused():
    assert gu.validate("https://" + "ü" * 64 + ".example/a")[0] is None
    assert gu.validate("https://a..ü.example/a")[0] is None
