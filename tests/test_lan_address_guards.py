"""Guards for the shared LAN-address predicate (src/lan_address.py)."""
from __future__ import annotations

import ipaddress

import pytest

from lan_address import is_lan_address, is_wrapper_or_metadata

LAN = ["127.0.0.1", "::1", "10.1.2.3", "172.16.0.1", "172.31.255.255", "192.168.1.5",
       "169.254.1.1", "fe80::1", "fd12:3456::1", "::ffff:192.168.1.5", "fe80::1%eth0"]
NOT_LAN = ["8.8.8.8", "172.32.0.1", "1.1.1.1", "2001:4860:4860::8888", "0.0.0.0", "::",
           "224.0.0.1", "ff02::1", "169.254.169.254", "169.254.170.2", "100.100.100.200",
           "fd00:ec2::254", "::ffff:169.254.169.254", "::ffff:8.8.8.8",
           "64:ff9b::c0a8:105", "64:ff9b:1::1", "2002:c0a8:105::1", "2001:0:4136:e378::1",
           "example.com", "", "localhost", "not an ip", "192.168.1"]


@pytest.mark.parametrize("value", LAN)
def test_private_loopback_and_link_local_literals_are_lan(value):
    assert is_lan_address(value) is True


@pytest.mark.parametrize("value", NOT_LAN)
def test_public_metadata_wrapper_unspecified_multicast_and_names_are_not_lan(value):
    assert is_lan_address(value) is False


@pytest.mark.parametrize("value", [None, 5, b"127.0.0.1", ["127.0.0.1"], ipaddress.ip_address("127.0.0.1")])
def test_non_strings_are_never_lan(value):
    assert is_lan_address(value) is False


def test_ipv4_only_mode_refuses_every_colon_form_and_keeps_dotted_quads():
    assert is_lan_address("192.168.1.5", ipv6=False) is True
    assert is_lan_address("127.0.0.1", ipv6=False) is True
    for value in ("::1", "fe80::1", "fd12:3456::1", "::ffff:192.168.1.5"):
        assert is_lan_address(value, ipv6=False) is False


def test_zone_id_is_dropped_only_at_the_first_percent():
    assert is_lan_address("fe80::1%eth0%x") is True
    assert is_lan_address("%eth0") is False


def test_mapped_metadata_address_is_unwrapped_before_the_metadata_check():
    assert is_wrapper_or_metadata(ipaddress.ip_address("169.254.169.254")) is True
    assert is_lan_address("::ffff:169.254.169.254") is False


@pytest.mark.parametrize("value", ["169.254.169.254", "fd00:ec2::254", "100.100.100.200",
                                   "169.254.170.2", "2002::1", "2001:0:1::1",
                                   "64:ff9b::1", "64:ff9b:1::1"])
def test_wrapper_or_metadata_flags_each_listed_family(value):
    assert is_wrapper_or_metadata(ipaddress.ip_address(value)) is True


@pytest.mark.parametrize("value", ["10.0.0.1", "8.8.8.8", "fe80::1", "fd12::1", "2001:db8::1"])
def test_wrapper_or_metadata_leaves_ordinary_addresses_alone(value):
    assert is_wrapper_or_metadata(ipaddress.ip_address(value)) is False
