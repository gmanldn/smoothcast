"""#8443: the federated-room contract is inert, default-off, deny-by-default and keeps the LAN guards."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

import federation_contract as fc

ROOT = Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_federation_is_off_by_default_and_needs_a_valid_room_name():
    cfg = fc.FederationConfig()
    assert not cfg.enabled and not cfg.listener_allowed
    assert not fc.FederationConfig(enabled=True).listener_allowed
    assert fc.FederationConfig(enabled=True, room_name="Flat 4").listener_allowed
    with pytest.raises(ValueError):
        fc.FederationConfig(port=22)


def test_the_contract_module_is_inert_it_imports_no_network_or_process_api():
    tree = ast.parse((ROOT / "src" / "federation_contract.py").read_text())
    names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert not names & {"socket", "ssl", "subprocess", "asyncio", "http", "urllib3", "requests", "os", "threading"}


def test_no_other_source_file_imports_the_federation_contract_yet():
    users = [p.name for p in (ROOT / "src").glob("*.py")
             if p.name != "federation_contract.py" and "federation_contract" in p.read_text()]
    assert users == [], "wiring arrives in #8444-#8446 behind their own review"


def test_capabilities_are_default_deny_and_never_include_a_forbidden_one():
    for role, caps in fc.CAPABILITIES.items():
        assert not caps & fc.FORBIDDEN, role
        assert all(fc.allowed(role, c) for c in caps)
    assert not fc.allowed("owner", "queue.read") and not fc.allowed("stranger", "presence")
    for cap in fc.FORBIDDEN:
        assert not fc.allowed(fc.ROLE_SITE, cap) and not fc.allowed(fc.ROLE_GUEST, cap)
    assert "room.sync" not in fc.CAPABILITIES[fc.ROLE_GUEST]  # a guest is not a site


def test_lan_only_services_are_never_a_capability():
    assert not {c.split(".")[0] for caps in fc.CAPABILITIES.values() for c in caps} & fc.LAN_ONLY_SERVICES


def test_pin_is_exactly_eight_zero_padded_digits_from_the_csprng():
    assert fc.new_pin(lambda n: 7) == "00000007" and fc.new_pin(lambda n: n - 1) == "99999999"
    assert len({fc.new_pin() for _ in range(50)}) > 40
    assert all(len(fc.new_pin()) == 8 and fc.new_pin().isdigit() for _ in range(20))
    assert fc.new_room_id().startswith("r_") and fc.new_room_id() != fc.new_room_id()


def test_pin_is_single_use_expires_and_is_closed_until_rotated():
    clock = Clock()
    gate = fc.PinGate(clock=clock)
    assert gate.check("a", "00000000") == "closed"
    pin = gate.rotate()
    assert gate.check("a", pin) == "ok" and gate.check("a", pin) == "closed"
    pin = gate.rotate()
    clock.t += fc.PIN_TTL_S + 1
    assert gate.check("a", pin) == "expired" and gate.check("a", pin) == "closed"


def test_a_source_is_throttled_and_never_learns_the_right_pin_while_throttled():
    gate = fc.PinGate(clock=Clock())
    pin = gate.rotate()
    wrong = "00000000" if pin != "00000000" else "11111111"
    assert [gate.check("a", wrong) for _ in range(fc.SOURCE_FAILS)] == ["wrong"] * fc.SOURCE_FAILS
    assert gate.check("a", pin) == "throttled"
    assert gate.check("b", pin) == "ok"


def test_guessing_across_many_sources_burns_the_pin():
    gate = fc.PinGate(clock=Clock())
    pin = gate.rotate()
    wrong = "00000000" if pin != "00000000" else "11111111"
    for i in range(fc.ROOM_FAILS):
        assert gate.check(f"s{i}", wrong) == "wrong"
    assert gate.check("fresh", pin) == "closed"
    assert gate.rotate() != "" and gate.check("fresh", gate.pin) == "ok"


def test_failures_age_out_of_the_window():
    clock = Clock()
    gate = fc.PinGate(clock=clock)
    pin = gate.rotate()
    wrong = "00000000" if pin != "00000000" else "11111111"
    for _ in range(fc.SOURCE_FAILS):
        gate.check("a", wrong)
    clock.t += fc.FAIL_WINDOW_S + 1
    assert gate.check("a", pin) == "ok"


KEY = "A" * 43


def test_invite_round_trips_carries_endpoint_and_key_and_never_the_pin_by_default():
    link = fc.format_invite(fc.Invite("home.example.org", 6666, "Flat 4", KEY))
    assert link == f"smoothcast-federation://home.example.org:6666/v1?room=Flat%204&fp={KEY}"
    assert fc.parse_invite(link) == fc.Invite("home.example.org", 6666, "Flat 4", KEY)
    with_pin = fc.format_invite(fc.Invite("93.184.216.34", 6666, "Flat 4", KEY, "12345678"))
    assert with_pin.endswith("#pin=12345678") and "12345678" not in with_pin.split("#")[0]
    assert fc.without_secret(fc.parse_invite(with_pin)).pin is None


@pytest.mark.parametrize("link", [
    "smoothcast-federation://home.example.org:6666/v1?room=Flat",                       # no pinned key
    f"smoothcast-federation://home.example.org:6666/v1?room=A&fp={KEY}&x=1",            # extra field
    f"smoothcast-federation://home.example.org:22/v1?room=A&fp={KEY}",                  # wrong port
    f"smoothcast-federation://u:p@home.example.org:6666/v1?room=A&fp={KEY}",            # credentials
    f"smoothcast-federation://192.168.1.5:6666/v1?room=A&fp={KEY}",                     # private address (SSRF)
    f"smoothcast-federation://127.0.0.1:6666/v1?room=A&fp={KEY}",
    f"smoothcast-federation://localhost:6666/v1?room=A&fp={KEY}",
    f"smoothcast-federation://home.example.org:6666/v2?room=A&fp={KEY}",                # unknown version
    f"smoothcast-federation://home.example.org:6666/v1?room=A&fp={KEY}#pin=1234",       # short PIN
    f"https://home.example.org:6666/v1?room=A&fp={KEY}",                                # wrong scheme
    f"smoothcast-federation://home.example.org:6666/v1?room=%3Cb%3E&fp={KEY}",          # markup in name
])
def test_hostile_or_name_only_invites_are_refused(link):
    with pytest.raises(ValueError):
        fc.parse_invite(link)


def test_diagnostics_redact_every_pin():
    assert "12345678" not in fc.redact("join pin=12345678 failed for 87654321")


def test_the_lan_only_guards_are_preserved_and_the_exception_is_documented():
    vision = (ROOT / "docs" / "VISION.md").read_text()
    assert "Never reachable from outside the home." in vision
    assert "docs/FEDERATION.md" in vision or "FEDERATION.md" in vision
    doc = (ROOT / "docs" / "FEDERATION.md").read_text()
    for needle in ("Default stays LAN-only", "TCP 6666", "no shell", "pinned host key", "8-digit", "threat model",
                   "#8444", "#8445", "#8446", "#8447", "#8448"):
        assert needle.lower() in doc.lower(), needle
