"""Guards for the room's mDNS host-name helpers (src/mdns_names.py)."""
from __future__ import annotations

import socket

import pytest

import mdns_names
from mdns_names import FRIENDLY_NAME_MAX, _dns_label, friendly_name, valid_friendly_name


def test_limit_is_the_documented_32():
    assert FRIENDLY_NAME_MAX == 32


@pytest.mark.parametrize("raw,label", [
    ("  Living Room TV ", "living-room-tv"),
    ("a__b!!c", "a-b-c"),
    ("a---b", "a-b"),
    ("--edge--", "edge"),
    ("ÜBER", "ber"),
    ("", ""),
    ("!!!", ""),
    ("ABC123", "abc123"),
])
def test_dns_label_lowercases_collapses_and_trims(raw, label):
    assert _dns_label(raw) == label


def test_dns_label_truncates_to_32_and_retrims_a_trailing_dash():
    assert _dns_label("a" * 40) == "a" * 32
    assert _dns_label("a" * 31 + "-b") == "a" * 31
    assert len(_dns_label("x" * 31 + "y")) == 32


def test_friendly_name_prefixes_and_uses_only_the_first_host_label():
    assert friendly_name("Kitchen.local") == "smoothcast-kitchen"
    assert friendly_name("MyBox") == "smoothcast-mybox"


def test_friendly_name_keeps_an_existing_smoothcast_prefix():
    assert friendly_name("smoothcast-lounge") == "smoothcast-lounge"
    assert friendly_name("SmoothCast") == "smoothcast"


@pytest.mark.parametrize("raw", ["", "!!!", ".local", None])
def test_friendly_name_falls_back_for_empty_or_unusable_hosts(raw, monkeypatch):
    monkeypatch.setattr(socket, "gethostname", lambda: "")
    assert friendly_name(raw) == "smoothcast"


def test_friendly_name_without_argument_uses_the_system_hostname(monkeypatch):
    monkeypatch.setattr(socket, "gethostname", lambda: "Attic.example.org")
    assert friendly_name() == "smoothcast-attic"


def test_explicit_empty_hostname_does_not_consult_the_system(monkeypatch):
    monkeypatch.setattr(socket, "gethostname", lambda: "attic")
    assert friendly_name("") == "smoothcast"


def test_friendly_name_is_always_a_valid_label_and_within_the_limit():
    for host in ("x" * 80, "a b c", "Ünï.local", "smoothcast" + "z" * 50, "-" * 5 + "q"):
        out = friendly_name(host)
        assert len(out) <= FRIENDLY_NAME_MAX
        assert valid_friendly_name(out), out


@pytest.mark.parametrize("value", ["a", "abc", "a-b", "a1", "1a", "x" * 32, "smoothcast-tv"])
def test_valid_names_are_accepted(value):
    assert valid_friendly_name(value) is True


@pytest.mark.parametrize("value", ["", "x" * 33, "-a", "a-", "A", "a_b", "a b", "a.b", "é", "a\n"])
def test_invalid_names_are_refused(value):
    assert valid_friendly_name(value) is False
