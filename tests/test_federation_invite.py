"""Hermetic native invitation contract and shared egress boundary."""
from __future__ import annotations

from dataclasses import replace
import socket

import pytest

from federation_invite import (
    InvalidInvitation, Invitation, encode_invitation, parse_invitation,
    resolve_invitation,
)

INVITE = Invitation("a" * 32, "George's Room & café", "8.8.8.8", "SHA256:" + "A" * 43)


def test_roundtrip_and_no_pin_field():
    uri = encode_invitation(INVITE)
    assert parse_invitation(uri) == INVITE
    assert "%26" in uri and "%C3%A9" in uri
    assert "pin=" not in uri
    assert INVITE.name not in repr(INVITE)


@pytest.mark.parametrize("host", ["8.8.8.8", "2001:4860:4860::8888", "room.example.org"])
def test_supported_hosts(host):
    invite = replace(INVITE, host=host)
    assert parse_invitation(encode_invitation(invite)) == invite


@pytest.mark.parametrize("host", [
    "", "127.0.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "::1",
    "fe80::1%eth0", "224.0.0.1", "0.0.0.0", "::", "localhost", "host.local",
    "user@host.example.org", "a.example.org/path", "a.example.org:6666", "a..example.org",
    "-a.example.org", "a-.example.org", "a.example.org.", "0177.0.0.1", "0x7f000001",
    "12345", "a.example.org\n", "a.例子.org", "[2001:4860:4860::8888]",
])
def test_bad_hosts_rejected(host):
    with pytest.raises(InvalidInvitation):
        encode_invitation(replace(INVITE, host=host))


@pytest.mark.parametrize("name", ["", "  ", "a\n", "a\x00", "a\u202e", "a" * 129])
def test_invalid_names(name):
    with pytest.raises(InvalidInvitation):
        encode_invitation(replace(INVITE, name=name))


@pytest.mark.parametrize("fingerprint", ["", "MD5:00", "SHA256:" + "A" * 42,
                                        "SHA256:" + "A" * 42 + "B", "SHA256:" + "A" * 43 + "="])
def test_invalid_fingerprint(fingerprint):
    with pytest.raises(InvalidInvitation):
        encode_invitation(replace(INVITE, fingerprint=fingerprint))


@pytest.mark.parametrize("mutate", [
    lambda s: s.replace("smoothcast://join?", "https://join?"),
    lambda s: s.replace("smoothcast://join?", "smoothcast://user@join?"),
    lambda s: s.replace("port=6666", "port=22"),
    lambda s: s.replace("port=6666", "port=06666"),
    lambda s: s.replace("v=1", "v=2"),
    lambda s: s.replace("name=", "unknown="),
    lambda s: s + "&pin=00000000",
    lambda s: s + "&port=6666",
    lambda s: s + "#secret",
    lambda s: s + "&",
    lambda s: s.replace("%26", "%ZZ"),
    lambda s: s.replace("%26", "%FF"),
    lambda s: s.replace("%20", "+"),
    lambda s: s.replace("%C3", "%c3"),
    lambda s: s.replace("room_id=" + "a" * 32, "room_id=" + "A" * 32),
])
def test_ambiguous_or_unsafe_uri_rejected(mutate):
    with pytest.raises(InvalidInvitation) as exc:
        parse_invitation(mutate(encode_invitation(INVITE)))
    assert INVITE.name not in str(exc.value)


def test_resolution_uses_existing_public_only_egress():
    import egress

    def fake(*answers):
        def resolver(host, port, type=0):
            assert host == "room.example.org" and port == 6666
            return [(socket.AF_INET, type, 6, "", (address, port)) for address in answers]
        return resolver

    invite = replace(INVITE, host="room.example.org")
    target = resolve_invitation(invite, resolver=fake("8.8.8.8"))
    assert target.addresses == ("8.8.8.8",) and target.port == 6666
    for bad in ("127.0.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1"):
        with pytest.raises(egress.EgressDenied):
            resolve_invitation(invite, resolver=fake("8.8.8.8", bad))
    with pytest.raises(egress.EgressDenied):
        resolve_invitation(invite)
