"""Pin the public-address classification for special-purpose ranges (#588).

``is_public_address`` leans on the interpreter's ``is_global`` tables, which differ
between Python releases. This table fixes the answer for documentation, benchmarking,
discard, SRv6, ORCHID, Teredo, SIIT and similar ranges so an interpreter upgrade or an
edit cannot silently make a non-public destination reachable by link acquisition.
"""
from __future__ import annotations

import link_egress as eg
import pytest

NOT_PUBLIC = [
    "0.1.2.3", "100.64.0.1", "169.254.1.1", "192.0.2.1", "198.18.0.1", "198.19.255.255",
    "198.51.100.1", "203.0.113.5", "240.0.0.1", "255.255.255.255", "224.0.0.1",
    "2001:db8::1", "2001:db8:ffff::1", "2001::1", "2001:10::1", "5f00::1", "100::1",
    "fec0::1", "fe80::1", "fc00::1", "ff02::1", "::1", "::", "64:ff9b::808:808", "64:ff9b:1::1",
    "2002:808:808::", "::ffff:0:8.8.8.8", "::ffff:10.0.0.1", "::ffff:127.0.0.1", "::ffff:169.254.169.254",
    "1.1.1.1%eth0", "8.8.8.8/32", "", None, 8, b"8.8.8.8",
]
PUBLIC = ["8.8.8.8", "1.1.1.1", "93.184.216.34", "2606:4700::1111", "2620:4f:8000::1", "::ffff:8.8.8.8"]


@pytest.mark.parametrize("address", NOT_PUBLIC, ids=repr)
def test_special_purpose_and_malformed_addresses_are_never_public(address):
    assert eg.is_public_address(address) is False


@pytest.mark.parametrize("address", PUBLIC)
def test_ordinary_global_addresses_remain_public(address):
    assert eg.is_public_address(address) is True
